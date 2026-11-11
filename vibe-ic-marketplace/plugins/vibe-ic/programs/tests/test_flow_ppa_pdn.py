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


def test_existing_level_two_budget_contains_native_electrical_combinations(tmp_path):
    from flow_ppa_variants import native_candidates
    candidates=native_candidates(tmp_path,{},context(tmp_path),level=2,
        activity={'steps':['OpenROAD.GeneratePDN','Vibeic.PostRouteSizing'],
                  'em_worst_utilization_pct':664.63})
    assert candidates[0]==('reference',{}) and len(candidates)<=24
    coupled=[settings for name,settings in candidates if name.startswith('electrical_')]
    assert len(coupled)==6
    assert {item['VIBEIC_PRR_SLEW_MARGIN_PCT'] for item in coupled}=={20,40}
    assert all('MAX_TRANSITION_CONSTRAINT' not in item and 'em_violations' not in item for item in coupled)


def test_capacity_proposals_never_override_document_pinned_geometry(tmp_path):
    import json
    from flow_ppa_variants import native_candidates
    docs=tmp_path/'phase1/generated_docs';docs.mkdir(parents=True)
    (docs/'L19_CONSTRAINTS_PDK.json').write_text(json.dumps({'fields':{
        'constraint_declarations':[{'kind':'flow_setting','token':'PDN_VWIDTH','value':1.6}]}}))
    candidates=native_candidates(tmp_path,{},context(tmp_path),level=2,
        activity={'steps':['OpenROAD.GeneratePDN'],'em_worst_utilization_pct':664.63})
    assert all('PDN_VWIDTH' not in settings for _,settings in candidates)


def test_native_fanout_counter_is_not_waived_by_electrical_repair_search(tmp_path):
    from flow_ppa_variants import native_candidates
    candidates=native_candidates(tmp_path,{},context(tmp_path),level=2,
        activity={'steps':['OpenROAD.GeneratePDN','Vibeic.PostRouteSizing'],
                  'em_worst_utilization_pct':664.63,'fanout_violations':1,
                  'cts_preclustering':True})
    coupled=[settings for name,settings in candidates if name.startswith('electrical_')]
    assert len(candidates)==24 and len(coupled)==12
    assert {item['CTS_SINK_CLUSTERING_SIZE'] for item in coupled}=={2,8}
    assert all('MAX_FANOUT_CONSTRAINT' not in item for item in coupled)


def test_native_activity_uses_final_fanout_not_an_earlier_repaired_count():
    from flow_explore import native_activity
    rows=[{'native_metrics':{'design__max_fanout_violation__count':10}},
          {'native_metrics':{'design__max_fanout_violation__count':0}}]
    assert native_activity(rows)['fanout_violations']==0


def test_compact_mapping_uses_native_repair_families_within_level_two_budget(tmp_path):
    from flow_ppa_variants import native_candidates

    resolved = {**context(tmp_path), 'SYNTH_STRATEGY': 'AREA 0', 'FP_CORE_UTIL': 30,
                'CTS_MAX_CAP': .2, 'CTS_MAX_SLEW': 3,
                'EXTRA_EXCLUDED_CELLS': ['operator_pattern', '*_1']}
    activity = {'steps': ['Yosys.Synthesis', 'OpenROAD.Floorplan', 'OpenROAD.GeneratePDN',
                          'Vibeic.PostRouteSizing', 'OpenROAD.CTS'],
                'em_worst_utilization_pct': 102, 'fanout_violations': 1, 'cts_preclustering': True}
    first = dict(native_candidates(tmp_path, {}, resolved, level=1, activity=activity))
    assert first['synthesis_area_2'] == {'SYNTH_STRATEGY': 'AREA 2'}
    candidates = dict(native_candidates(tmp_path, {}, resolved, level=2, activity=activity))
    assert len(candidates) <= 24
    repair = candidates['electrical_1_2_2']
    assert candidates['compact_electrical_1_2'] == {
        **repair, 'SYNTH_STRATEGY': 'AREA 2', 'FP_CORE_UTIL': 35,
        'EXTRA_EXCLUDED_CELLS': ['operator_pattern']}
    assert candidates['compact_recover_power']['VIBEIC_PRR_RECOVER_POWER_PCT'] == 100
    assert candidates['compact_native_clock']['CTS_MAX_CAP'] == 0
    assert candidates['compact_native_clock']['CTS_MAX_SLEW'] == 0
    assert 'CTS_SINK_CLUSTERING_SIZE' not in candidates['compact_native_clock']
    fixed = native_candidates(tmp_path, {}, {**resolved, 'DIE_AREA': [0, 0, 100, 100]},
                              level=2, activity=activity)
    assert all('FP_CORE_UTIL' not in settings for _, settings in fixed)

    import json
    docs = tmp_path / 'phase1/generated_docs'
    docs.mkdir(parents=True)
    (docs / 'L19_CONSTRAINTS_PDK.json').write_text(json.dumps({'fields': {
        'constraint_declarations': [{'kind': 'flow_setting', 'token': key, 'value': resolved[key]}
                                    for key in ('FP_CORE_UTIL', 'SYNTH_STRATEGY', 'EXTRA_EXCLUDED_CELLS')]}}))
    pinned = native_candidates(tmp_path, {}, resolved, level=2, activity=activity)
    assert all(not (settings.keys() & {'FP_CORE_UTIL', 'SYNTH_STRATEGY', 'EXTRA_EXCLUDED_CELLS'})
               for _, settings in pinned)

    (docs / 'L19_CONSTRAINTS_PDK.json').write_text(json.dumps({'fields': {
        'constraint_declarations': [
            {'kind': 'flow_setting', 'token': 'FP_CORE_UTIL', 'value': '30-32%', 'scope': 'gf180mcu'},
            {'kind': 'flow_setting', 'token': 'FP_CORE_UTIL', 'value': '35-45%', 'scope': 'sky130'},
        ]}}))
    ranged = dict(native_candidates(tmp_path, {}, {**resolved, 'PDK': 'gf180mcuD'},
                                    level=2, activity=activity))
    assert ranged['compact_electrical_1_2']['FP_CORE_UTIL'] == 32
    assert 'VIBEIC_PRR_SLEW_MARGIN_PCT' not in ranged['compact_electrical_1_1']
    (docs / 'L19_CONSTRAINTS_PDK.json').write_text(json.dumps({'fields': {
        'constraint_declarations': [{'kind': 'flow_setting', 'token': 'CTS_MAX_CAP', 'value': .2}]}}))
    clock_pinned = dict(native_candidates(tmp_path, {}, resolved, level=2, activity=activity))
    assert 'compact_native_clock' not in clock_pinned
