"""Synthetic NL/SPEF controls for native power, not chip/mission qualification."""
import json
import os
import shutil
from pathlib import Path

import pytest
import flow_engine as engine
from _signoff_declared import declare_signoff_inputs

NAME='candidate_power_analysis'
NL='module assembly_power(input a, output z); sky130_fd_sc_hd__inv_1 u0 (.A(a), .Y(z)); endmodule\n'
SPEF='''*SPEF "IEEE 1481-1998"
*DESIGN "assembly_power"
*DATE "fixture"
*VENDOR "fixture"
*PROGRAM "fixture"
*VERSION "1"
*DESIGN_FLOW "NAME_SCOPE LOCAL" "PIN_CAP NONE"
*DIVIDER /
*DELIMITER :
*BUS_DELIMITER []
*T_UNIT 1 NS
*C_UNIT 1 PF
*R_UNIT 1 OHM
*L_UNIT 1 HENRY
*PORTS
a I
z O
*D_NET a 0.001
*CONN
*P a I
*I u0:A I
*CAP
1 u0:A 0.001
*RES
1 a u0:A 1
*END
*D_NET z 0.001
*CONN
*I u0:Y O
*P z O
*CAP
1 z 0.001
*RES
1 u0:Y z 1
*END
'''


def project(root,limit=None):
    docs=root/'phase1/generated_docs';docs.mkdir(parents=True)
    fields={'assembly_only':True,'has_digital':False,'has_analog':False}
    if limit is not None:
        fields.update(power_budget_mw=limit,pdk_target='sky130A')
    (docs/'L1_DATASHEET.json').write_text(json.dumps({'fields':fields}))
    return root


def invoke(project,target='ip_hardmacro'):
    return engine.run(project,route={'delivery_target':target,'entry_step':NAME,'verify_through':NAME},
        from_name=NAME,to_name=NAME,keep_temp=True)


def test_assembly_power_profile_runs_native_and_keeps_document_reader():
    row=next(r for r in engine.read_json(engine.TABLE)['steps'] if r['name']==NAME)
    tool=engine.choose_tool(row['tool'],{'assembly_only':True,'analog_physical':False,'digital_physical':False})
    assert tool.get('adapter')=='physical_state'
    assert tool['steps']==['OpenROAD.STAPostPNR']
    assert tool['check_readers']==['flow_power.declared_checks']


def test_no_state_reports_unmeasured_power(tmp_path):
    report=invoke(project(tmp_path))
    row=report['steps'][0]
    assert row['status']=='NOT_MEASURED' and not row['tool_ran']
    assert 'State' in row['detail']
    assert 'extraction' not in row['detail']


@pytest.mark.skipif(not shutil.which('openroad'),reason='native OpenROAD unavailable')
@pytest.mark.parametrize('target',['ip_hardmacro','shippable_gds'])
@pytest.mark.parametrize('condition',['valid','bad_nl','missing_spef','missing_corners','declared_fail','declared_pass'])
def test_native_power_uses_all_corners_and_original_declared_limit(tmp_path,target,condition):
    from flow_config import create_native_flow
    from librelane.state import State,DesignFormat
    from librelane.common import Path as NativePath
    limit=0 if condition=='declared_fail' else 100 if condition=='declared_pass' else None
    p=project(tmp_path,limit)
    declare_signoff_inputs(p)
    netlist=p/'routed.v';netlist.write_text('not a Verilog module' if condition=='bad_nl' else NL)
    sdc=p/'constraints.sdc';sdc.write_text('create_clock -name virtual -period 10\nset_input_delay 0 -clock virtual [get_ports a]\nset_output_delay 0 -clock virtual [get_ports z]\n')
    config=create_native_flow('Classic',{'DESIGN_NAME':'assembly_power','PDK':'sky130A',
        'VERILOG_FILES':[],'SIGNOFF_SDC_FILE':str(sdc)},design_dir=str(p),pdk_root=os.environ['PDK_ROOT']).config
    if condition=='missing_corners':config=config.copy(STA_CORNERS=[])
    views={DesignFormat.NETLIST:NativePath(str(netlist))}
    if condition!='missing_spef':
        corners={}
        for key in config['RCX_RULESETS']:
            path=p/(key.strip('*_')+'.spef');path.write_text(SPEF)
            corners[key]=NativePath(str(path))
        views[DesignFormat.SPEF]=corners
    native=p/'steps/candidate_parasitic_extraction/native_fixture';native.mkdir(parents=True)
    (native/'config.json').write_text(config.dumps())
    (native/'state_out.json').write_text(State(views).dumps())
    report=invoke(p,target);assert report['selected_names']==[NAME]
    row=report['steps'][0]
    expected='NOT_MEASURED' if condition.startswith('missing_') else 'FAIL' if condition in {'bad_nl','declared_fail'} else 'PASS'
    assert row['status']==expected,row
    if condition.startswith('missing_'):
        assert not row['tool_ran'];return
    assert row['tool_ran']
    native_step=next(s for s in row['native_steps'] if s['name']=='OpenROAD.STAPostPNR')
    assert native_step['exit_code']==(1 if condition=='bad_nl' else 0)
    if condition=='bad_nl':return
    # The native step records its resolved config after timeable_config.
    native_config = json.loads((Path(native_step['reports']) / 'config.json').read_text())
    timed_corners = set(native_config['STA_CORNERS'])
    prefix = 'power__total__corner:'
    powers = {key.removeprefix(prefix): value for key, value in row['native_metrics'].items()
              if key.startswith(prefix)}
    assert timed_corners and set(powers) == timed_corners
    assert all(value > 0 for value in powers.values())
    if limit is not None:
        checks = [c for c in row['metrics'] if c.get('metric', '').startswith(prefix)]
        assert {c['metric'].removeprefix(prefix) for c in checks} == timed_corners
        assert all(c['limit'] == {'max': limit / 1000} for c in checks)
        assert all(c['status'] == ('FAIL' if limit == 0 else 'PASS') for c in checks)
    assert not (p/'phase2').exists()
