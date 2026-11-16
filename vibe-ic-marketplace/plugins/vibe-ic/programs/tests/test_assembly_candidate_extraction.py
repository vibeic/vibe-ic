"""Assembly row69 uses the native routed-State extractor, without parent RTL."""
import json
import os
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


def invoke(project):
    return engine.run(project,route={'delivery_target':'ip_hardmacro','entry_step':NAME,
        'verify_through':NAME},from_name=NAME,to_name=NAME,keep_temp=True)


def test_assembly_profile_is_connected_without_changing_other_routes():
    row=next(r for r in engine.read_json(engine.TABLE)['steps'] if r['name']==NAME)
    tool=engine.choose_tool(row['tool'],{'assembly_only':True,'analog_physical':False,'digital_physical':False})
    assert tool.get('adapter')=='physical_state'
    assert tool['steps']==['OpenROAD.RCX']
    digital=engine.choose_tool(row['tool'],{'assembly_only':False,'analog_physical':False,'digital_physical':True})
    assert digital=={'kind':'native_report','from':'post_route_timing_repair'}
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
@pytest.mark.parametrize('broken',[False,True])
def test_native_assembly_rcx_uses_captured_def_and_all_pdk_rulesets(tmp_path,broken):
    from flow_config import create_native_flow
    from librelane.state import State,DesignFormat
    from librelane.common import Path as NativePath
    p=project(tmp_path)
    def_file=p/'routed.def'
    def_file.write_text('VERSION not_a_def ;' if broken else DEF)
    config=create_native_flow('Classic',{'DESIGN_NAME':'assembly_fixture','PDK':'sky130A',
        'VERILOG_FILES':[]},design_dir=str(p),pdk_root=os.environ['PDK_ROOT']).config
    native=p/'steps/routed_candidate_physical_checks/native_fixture'
    native.mkdir(parents=True)
    (native/'config.json').write_text(config.dumps())
    (native/'state_out.json').write_text(State({DesignFormat.DEF:NativePath(str(def_file))}).dumps())
    report=invoke(p)
    assert report['selected_names']==[NAME]
    row=report['steps'][0]
    assert row['status']==('FAIL' if broken else 'PASS'),row
    assert row['tool_ran']
    native_step=next(s for s in row['native_steps'] if s['name']=='OpenROAD.RCX')
    assert native_step['exit_code']!=0 if broken else native_step['exit_code']==0
    if not broken:
        states=list((p/'reports/native').rglob('openroad_rcx/state_out.json'))
        assert len(states)==1
        output=json.loads(states[0].read_text())['spef']
        assert set(output)==set(config['RCX_RULESETS'])
        for path in output.values():
            text=Path(path).read_text()
            assert '*D_NET' in text and '*RES' in text and '*CAP' in text
    assert not (p/'phase2').exists()
