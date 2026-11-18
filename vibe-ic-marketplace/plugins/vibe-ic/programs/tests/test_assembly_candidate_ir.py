"""Synthetic PG-grid controls for the native assembly IR adapter, not chip signoff."""
import json
import os
import shutil
import subprocess

import pytest
import flow_engine as engine
from test_assembly_candidate_power import SPEF

NAME='candidate_ir_drop'


def project(root):
    docs=root/'phase1/generated_docs';docs.mkdir(parents=True)
    (docs/'L1_DATASHEET.json').write_text(json.dumps({'fields':{
        'assembly_only':True,'has_digital':False,'has_analog':False,'requires_ir':True}}))
    return root


def invoke(project,target='ip_hardmacro'):
    return engine.run(project,route={'delivery_target':target,'entry_step':NAME,'verify_through':NAME},
        from_name=NAME,to_name=NAME,keep_temp=True)


def native_inputs(p,condition='valid',corners=None):
    import odb
    from flow_config import create_native_flow
    from librelane.common import Toolbox,Path as NativePath
    from librelane.state import State,DesignFormat
    sdc=p/'constraints.sdc';sdc.write_text('create_clock -name clk -period 10 [get_ports a]\n')
    config=create_native_flow('Classic',{'DESIGN_NAME':'assembly_ir','PDK':'sky130A','VERILOG_FILES':[],
        'PNR_SDC_FILE':str(sdc),'SIGNOFF_SDC_FILE':str(sdc)},design_dir=str(p),pdk_root=os.environ['PDK_ROOT']).config
    if corners is not None:config=config.copy(STA_CORNERS=corners)
    toolbox=Toolbox(str(p/'toolbox'))
    lefs=[*toolbox.filter_views(config,config['TECH_LEFS']),*config['CELL_LEFS']]
    db=odb.dbDatabase.create()
    for lef in lefs:odb.read_lef(db,str(lef))
    master=next(m for lib in db.getLibs() for m in lib.getMasters() if m.getName()=='sky130_fd_sc_hd__inv_1')
    units=db.getTech().getDbUnitsPerMicron()
    nets={}
    for name in ['VPWR','VGND']:
        boxes=[b for pin in master.findMTerm(name).getMPins() for b in pin.getGeometry() if b.getTechLayer().getName()=='met1']
        box=boxes[0]
        nets[name]={'y':10000+(box.yMin()+box.yMax())//2,'width':box.yMax()-box.yMin()}
    defs=['VERSION 5.8 ;','DIVIDERCHAR "/" ;','BUSBITCHARS "[]" ;','DESIGN assembly_ir ;',
        f'UNITS DISTANCE MICRONS {units} ;','DIEAREA ( 0 0 ) ( 1000000 30000 ) ;',
        'COMPONENTS 1 ;','- u0 sky130_fd_sc_hd__inv_1 + PLACED ( 900000 10000 ) N ;','END COMPONENTS','PINS 4 ;']
    for name,geometry in nets.items():
        use='POWER' if name=='VPWR' else 'GROUND';y=geometry['y']
        defs.append(f'- {name} + NET {name} + DIRECTION INOUT + USE {use} + PORT + LAYER met1 ( -240 -240 ) ( 240 240 ) + FIXED ( 1000 {y} ) N ;')
    defs+=['- a + NET a + DIRECTION INPUT + USE SIGNAL + PORT + LAYER met2 ( -140 -140 ) ( 140 140 ) + FIXED ( 1000 20000 ) N ;',
        '- z + NET z + DIRECTION OUTPUT + USE SIGNAL + PORT + LAYER met2 ( -140 -140 ) ( 140 140 ) + FIXED ( 990000 20000 ) N ;','END PINS',
        'NETS 2 ;','- a ( PIN a ) ( u0 A ) ;','- z ( u0 Y ) ( PIN z ) ;','END NETS','SPECIALNETS 2 ;']
    for name,geometry in nets.items():
        use='POWER' if name=='VPWR' else 'GROUND';y=geometry['y'];width=geometry['width']
        defs.append(f'- {name} ( PIN {name} ) + USE {use} + ROUTED met1 {width} ( 0 {y} ) ( 1000000 * ) ;')
    defs+=['END SPECIALNETS','END DESIGN']
    layout=p/'grid.def';layout.write_text('\n'.join(defs)+'\n')
    database=p/'grid.odb';script=p/'grid.tcl'
    script.write_text('set exit_on_error 1\n'+'\n'.join('read_lef '+str(lef) for lef in lefs)+f'\nread_def {layout}\n'
        'add_global_connection -net VPWR -pin_pattern {^(VPWR|VPB)$} -power\n'
        'add_global_connection -net VGND -pin_pattern {^(VGND|VNB)$} -ground\n'
        f'global_connect\nwrite_db {database}\nexit\n')
    run=subprocess.run(['openroad','-exit',str(script)],capture_output=True,text=True)
    (p/'grid-build.log').write_text(run.stdout+run.stderr);assert run.returncode==0,run.stdout+run.stderr
    if condition=='bad_odb':database.write_text('invalid ODB')
    chip=p/'work/flow/chip';chip.mkdir(parents=True)
    (chip/'config.json').write_text(json.dumps({'DESIGN_NAME':'assembly_ir'}))
    (chip/'preparation.json').write_text(json.dumps({'pads':{name:{'is_supply_pad':True,'grid_net':name,'port':name} for name in nets}}))
    spefs={}
    for key in config['RCX_RULESETS']:
        path=p/(key.strip('*_')+'.spef');path.write_text(SPEF.replace('assembly_power','assembly_ir').replace('0.001','0.010'))
        spefs[key]=NativePath(str(path))
    views={DesignFormat.ODB:NativePath(str(database)),DesignFormat.SPEF:spefs,DesignFormat.SDC:NativePath(str(sdc))}
    if condition=='missing_odb':views.pop(DesignFormat.ODB)
    if condition=='missing_spef':views.pop(DesignFormat.SPEF)
    native=p/'steps/candidate_power_analysis/native_fixture';native.mkdir(parents=True)
    (native/'config.json').write_text(config.dumps());(native/'state_out.json').write_text(State(views).dumps())
    return config


def test_assembly_ir_profile_uses_existing_every_corner_adapter():
    row=next(r for r in engine.read_json(engine.TABLE)['steps'] if r['name']==NAME)
    tool=engine.choose_tool(row['tool'],{'assembly_only':True,'analog_physical':False,'digital_physical':False})
    assert tool.get('adapter')=='ir_drop'
    assert tool['steps']==['VibeIC.IRDropCorners','VibeIC.TransientIRCorners']


def test_missing_state_is_unmeasured_with_actual_input_reason(tmp_path):
    row=invoke(project(tmp_path))['steps'][0]
    assert row['status']=='NOT_MEASURED' and not row['tool_ran']
    assert 'State' in row['detail']


def test_unreadable_captured_state_is_unmeasured_before_native_execution(tmp_path):
    p=project(tmp_path)
    native=p/'steps/candidate_power_analysis/native_fixture';native.mkdir(parents=True)
    (native/'state_out.json').write_text('{not JSON')
    (native/'config.json').write_text('{}')
    row=invoke(p)['steps'][0]
    assert row['status']=='NOT_MEASURED' and not row['tool_ran']
    assert 'Expecting property name' in row['detail']


@pytest.mark.skipif(not shutil.which('openroad'),reason='native OpenROAD unavailable')
@pytest.mark.parametrize('target',['ip_hardmacro','shippable_gds'])
@pytest.mark.parametrize('condition',['valid','declared_fail','declared_pass','dynamic_bound','bad_odb','missing_odb','missing_spef','missing_corners'])
def test_native_pg_grid_reaches_ir_solver_on_a_cold_window(tmp_path,target,condition):
    p=project(tmp_path)
    corners=None if condition=='valid' else [] if condition=='missing_corners' else ['nom_tt_025C_1v80']
    config=native_inputs(p,condition,corners)
    docs=p/'phase1/generated_docs/L19_CONSTRAINTS_PDK.json'
    limits=({'ir__drop__worst__pct':0} if condition=='declared_fail' else
            {'ir__drop__worst__pct':100} if condition=='declared_pass' else
            {'ir__drop__dynamic__worst__pct':{'max':100}} if condition=='dynamic_bound' else {})
    if limits:docs.write_text(json.dumps({'fields':limits}))
    report=invoke(p,target);assert report['selected_names']==[NAME]
    row=report['steps'][0]
    expected=('NOT_MEASURED' if condition.startswith('missing_') or condition=='dynamic_bound' else
              'FAIL' if condition in {'bad_odb','declared_fail'} else 'PASS')
    assert row['status']==expected,row
    if condition.startswith('missing_'):
        assert not row['tool_ran'];return
    assert row['tool_ran']
    native=next(s for s in row['native_steps'] if s['name']=='VibeIC.IRDropCorners')
    assert native['exit_code']==(1 if condition=='bad_odb' else 0)
    if condition=='bad_odb':return
    drops={key.removeprefix('ir__drop__worst__pct__corner:'):value for key,value in row['native_metrics'].items() if key.startswith('ir__drop__worst__pct__corner:')}
    assert set(drops)==set(config['STA_CORNERS'])
    assert all(value>0 for value in drops.values())
    assert 'dynamic_model' not in row['native_metrics']
    assert row['native_metrics']['vibeic__ir_dynamic__corner__count'] == 0
    assert 'Dynamic IR not measured' in row['detail']
    assert 'ir__drop__dynamic__worst__pct' not in row['native_metrics']
    if condition in {'declared_fail','declared_pass'}:
        checks=[c for c in row['metrics'] if c.get('metric')=='ir__drop__worst__pct']
        assert checks and checks[0]['status']==('FAIL' if condition=='declared_fail' else 'PASS')
    assert not (p/'phase2').exists()
