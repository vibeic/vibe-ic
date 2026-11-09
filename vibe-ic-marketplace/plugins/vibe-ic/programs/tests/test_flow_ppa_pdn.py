from pathlib import Path

from flow_ppa_pdn import capacity_options


def context(tmp_path):
    lef=tmp_path/'native.lef';lef.write_text('MANUFACTURINGGRID 0.005 ;\n')
    return {'TECH_LEFS':{'*':str(lef)},'DEFAULT_CORNER':'nominal','VDD_PIN':'P','GND_PIN':'G',
        'PDN_VWIDTH':1.6,'PDN_HWIDTH':1.6,'PDN_VSPACING':1.7,'PDN_HSPACING':1.7,
        'PDN_VPITCH':153.6,'PDN_HPITCH':153.18,'PDN_CFG':None,
        'PDN_CORE_RING_CONNECT_TO_PADS':False}


def test_grid_proposals_are_derived_from_native_overload_and_native_grid(tmp_path):
    options,_=capacity_options(context(tmp_path),{'steps':['OpenROAD.GeneratePDN'],
        'em_worst_utilization_pct':664.63})
    assert options==[None,{'PDN_VWIDTH':1.6,'PDN_VPITCH':19.2,'PDN_HPITCH':19.15},
        {'PDN_VWIDTH':3.2,'PDN_VPITCH':19.2,'PDN_HPITCH':19.15},
        {'PDN_VWIDTH':1.6,'PDN_VPITCH':9.6,'PDN_HPITCH':9.575}]
    assert all(not any('limit' in key.lower() for key in (point or {})) for point in options)


def test_grid_proposal_keeps_custom_and_pad_connected_ownership(tmp_path):
    config=context(tmp_path);activity={'steps':['OpenROAD.GeneratePDN'],'em_worst_utilization_pct':200}
    assert capacity_options({**config,'PDN_CFG':'operator.tcl'},activity)[0]==[]
    assert capacity_options({**config,'PDN_CORE_RING_CONNECT_TO_PADS':True},activity)[0]==[]


def test_grid_proposals_require_measured_overload_and_tool_context(tmp_path):
    config=context(tmp_path)
    assert capacity_options(config,{'steps':['OpenROAD.GeneratePDN']})[0]==[]
    assert capacity_options(config,{'steps':['OpenROAD.GeneratePDN'],'em_worst_utilization_pct':100})[0]==[]
    assert capacity_options(config,{'steps':[],'em_worst_utilization_pct':200})[0]==[]


def test_native_activity_reads_worst_measured_em_value_only():
    from flow_explore import native_activity
    measured={'name':'em','native_metrics':{'em_worst_utilization_pct':664.63},'native_steps':[]}
    assert native_activity([measured])['em_worst_utilization_pct']==664.63
    assert 'em_worst_utilization_pct' not in native_activity([{'native_metrics':{}}])
