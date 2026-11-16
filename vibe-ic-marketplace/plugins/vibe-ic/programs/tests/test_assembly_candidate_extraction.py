"""Assembly row69 uses the native routed-State extractor, without parent RTL."""
import json
import os
import re
import shutil
from pathlib import Path

import pytest
import flow_engine as engine

NAME='candidate_parasitic_extraction'
DEF='''VERSION 5.8 ;
DIVIDERCHAR "/" ;
BUSBITCHARS "[]" ;
DESIGN assembly_fixture ;
UNITS DISTANCE MICRONS 1000 ;
DIEAREA ( 0 0 ) ( 100000 100000 ) ;
PINS 2 ;
- a + NET link + DIRECTION INPUT + USE SIGNAL
 + PORT + LAYER met2 ( -140 -140 ) ( 140 140 ) + FIXED ( 10000 10000 ) N ;
- z + NET link + DIRECTION OUTPUT + USE SIGNAL
 + PORT + LAYER met2 ( -140 -140 ) ( 140 140 ) + FIXED ( 90000 10000 ) N ;
END PINS
NETS 1 ;
- link ( PIN a ) ( PIN z ) + ROUTED met2 ( 10000 10000 ) ( 90000 * ) ;
END NETS
END DESIGN
'''


def project(root):
    docs=root/'phase1/generated_docs'
    docs.mkdir(parents=True)
    (docs/'L1_DATASHEET.json').write_text(json.dumps({'fields':{
        'assembly_only':True,'has_digital':False,'has_analog':False}}))
    return root


def invoke(project,target='ip_hardmacro'):
    return engine.run(project,route={'delivery_target':target,'entry_step':NAME,
        'verify_through':NAME},from_name=NAME,to_name=NAME,keep_temp=True)


def test_assembly_profile_is_connected_without_changing_other_routes():
    row=next(r for r in engine.read_json(engine.TABLE)['steps'] if r['name']==NAME)
    tool=engine.choose_tool(row['tool'],{'assembly_only':True,'analog_physical':False,'digital_physical':False})
    assert tool.get('adapter')=='physical_state'
    assert tool['steps']==['OpenROAD.RCX']
    digital=engine.choose_tool(row['tool'],{'assembly_only':False,'analog_physical':False,'digital_physical':True})
    assert digital['kind']=='native_report' and digital['from']=='post_route_timing_repair'
    analog=engine.choose_tool(row['tool'],{'assembly_only':False,'analog_physical':True,'digital_physical':False})
    assert analog['adapter']=='analog'


def test_assembly_without_native_products_is_honestly_unmeasured(tmp_path):
    report=invoke(project(tmp_path))
    assert report['selected_names']==[NAME]
    row=report['steps'][0]
    assert row['status']=='NOT_MEASURED'
    assert not row['tool_ran']
    assert 'State' in row['detail']


@pytest.mark.skipif(not shutil.which('openroad'),reason='native OpenROAD unavailable')
@pytest.mark.parametrize('target',['ip_hardmacro','shippable_gds'])
@pytest.mark.parametrize('condition',['valid','malformed','missing_def','missing_models'])
def test_native_assembly_rcx_uses_captured_def_and_all_pdk_rulesets(tmp_path,condition,target):
    from flow_config import create_native_flow
    from librelane.state import State,DesignFormat
    from librelane.common import Path as NativePath
    p=project(tmp_path)
    def_file=p/'routed.def'
    def_file.write_text('VERSION not_a_def ;' if condition=='malformed' else DEF)
    config=create_native_flow('Classic',{'DESIGN_NAME':'assembly_fixture','PDK':'sky130A',
        'VERILOG_FILES':[]},design_dir=str(p),pdk_root=os.environ['PDK_ROOT']).config
    if condition=='missing_models':
        config=config.copy(RCX_RULESETS={})
    native=p/'steps/routed_candidate_physical_checks/native_fixture'
    native.mkdir(parents=True)
    (native/'config.json').write_text(config.dumps())
    views={} if condition=='missing_def' else {DesignFormat.DEF:NativePath(str(def_file))}
    (native/'state_out.json').write_text(State(views).dumps())
    report=invoke(p,target)
    assert report['selected_names']==[NAME]
    row=report['steps'][0]
    expected={'valid':'PASS','malformed':'FAIL','missing_def':'NOT_MEASURED','missing_models':'NOT_MEASURED'}[condition]
    assert row['status']==expected,row
    assert row['tool_ran']==(condition not in {'missing_def','missing_models'})
    if condition=='missing_models':
        assert 'RCX_RULESETS' in row['detail']
        assert not row['native_steps']
        return
    native_step=next(s for s in row['native_steps'] if s['name']=='OpenROAD.RCX')
    assert native_step['status']==expected
    if condition=='valid':
        assert native_step['exit_code']==0
        states=list((p/'reports/native').rglob('openroad_rcx/state_out.json'))
        assert len(states)==1
        output=json.loads(states[0].read_text())['spef']
        assert set(output)==set(config['RCX_RULESETS'])
        for path in output.values():
            text=Path(path).read_text()
            assert float(re.search(r'(?m)^\*D_NET \S+ (\S+)',text)[1])>0
            assert float(text.split('*RES\n',1)[1].splitlines()[0].split()[-1])>0
    assert not (p/'phase2').exists()


@pytest.mark.parametrize('status,ran,code',[('PASS',True,0),('FAIL',True,1),('NOT_MEASURED',False,None)])
def test_supplied_state_preserves_native_status_and_reports(tmp_path,monkeypatch,status,ran,code):
    import flow_native_adapters as adapters
    import flow_native_analog_die as native
    state,config=object(),{'PDK':'declared','RCX_RULESETS':{'nom_*':'declared.rules'}}
    def no_recovery(*args):
        pytest.fail('An in-flight native State must not be replaced by a stored State')
    monkeypatch.setattr(native,'_earlier_state',no_recovery)
    def execute(project,directory,tool,route,captured,settings):
        assert captured is state and settings is config
        return {'status':status,'native_ran':ran,'exit_code':code,'metrics':{'native':7},
                'outputs':['raw-native.log'],'tool_seconds':2,'detail':'native result',
                'native_steps':[{'name':'OpenROAD.RCX','ran':ran,'exit_code':code,'status':status}]}
    monkeypatch.setattr(native,'_native',execute)
    directory=tmp_path/'step';directory.mkdir()
    result=adapters.physical_state(tmp_path,directory,{'step':NAME,'steps':['OpenROAD.RCX']},
        adapters.Commands(directory),{'delivery_target':'ip_hardmacro'},state=state,config=config)
    assert engine.evaluate(engine.ToolResult(**result),[])==status
    assert result['reports']==['raw-native.log'] and result['metrics']=={'native':7}
    assert result['tool_seconds']==2
