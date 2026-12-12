"""Selection reads Phase 1's structured outputs, without extra operator input."""
import json

import pytest

import flow_engine as engine


@pytest.fixture
def table():
    return engine.read_json(engine.TABLE)


def layer(project, code, fields, wrapped=True):
    path = project / 'phase1/generated_docs' / (code + '_STRUCTURED.json')
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({'fields': fields} if wrapped else fields))
    return path


def profile(project, **fields):
    path = project / 'reports/ic_class.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(fields))


def features(project, table, target='ip_hardmacro'):
    return engine.design_features(project, {'delivery_target': target}, table)


def test_converter_class_and_power_domains_select_actual_analog_and_mixed_rows(tmp_path, table):
    profile(tmp_path, has_analog=True, is_data_converter=True, is_mixed_signal=False, is_pure_analog=False)
    layer(tmp_path, 'L21', {'power_domains': [{'name': 'core'}, {'name': 'io'}]}, wrapped=False)
    actual = features(tmp_path, table)
    assert actual['has_analog'] and actual['has_digital'] and actual['mixed']
    assert actual['has_power_intent']
    route = {'delivery_target': 'ip_hardmacro', 'entry_step': 'D1', 'verify_through': '37.5ip'}
    selected = {r['name'] for r in engine.select_steps(table, route, actual, None, None)}
    assert {'analog_specifications', 'mixed_signal_signoff', 'power_intent_and_domain_rules'} <= selected


@pytest.fixture
def macro_power():
    source = 'l21_macro_supply_rail_synth'
    common = dict(power_net='VPWR', ground_net='VGND', derived_by=source)
    pins = [('VPWR', 'POWER'), ('VGND', 'GROUND')]
    domains = [dict(common, name=rail, voltage_v=None,
                    derived_from=dict(declared_by_macros=['ram'], macro_lef_pin_use=use))
               for rail, use in pins]
    domains[1].update(is_power_domain=False, voltage_v=0)
    return dict(power_domains=domains, hard_macro_supplies=[
        dict(master='ram', pin=rail, rail=rail, use=use, derived_by=source) for rail, use in pins])


@pytest.mark.parametrize('case', [
    'macro_pin_bindings', 'independent_supply', 'declared_domain', 'declared_sequence',
    'explicit_intent', 'short', 'damaged', 'explicit_domain', 'switchable', 'damaged_mode',
    'single_voltage', 'bound_pair', 'extra_rail', 'missing_ground_binding', 'wrong_polarity',
    'power_rails', 'conflicting_polarity', 'unresolved', 'gap', 'gap_first', 'gap_last',
    'untyped', 'mode_conflict', 'no_source', 'short_source', 'duplicate_pin', 'unknown_strategy',
])
def test_macro_pin_bindings_do_not_supply_power_strategy(tmp_path, table, macro_power, case):
    fields = macro_power
    domains, pins = fields['power_domains'], fields['hard_macro_supplies']
    if case == 'independent_supply':
        domains.append(dict(domains[0], name='VIO', power_net='VIO'))
    elif case == 'declared_domain':
        domains[0].pop('derived_by')
    elif case == 'declared_sequence':
        fields['power_sequence'] = {'chip_inputs_driven': 'held_low_while_any_supply_off'}
    elif case == 'explicit_intent':
        fields['power_intent_present'] = True
    elif case == 'short':
        domains.pop()
    elif case == 'damaged':
        domains[0]['power_net'] = ['VPWR']
    elif case == 'explicit_domain':
        domains[0]['is_power_domain'] = True
    elif case == 'switchable':
        domains[0]['switchable'] = True
    elif case == 'damaged_mode':
        domains[0]['voltage_by_mode'] = [None]
    elif case in ('single_voltage', 'mode_conflict'):
        domains[0].update(voltage_v=1.2, voltage_by_mode=[{'voltage_v': 1.2 if case == 'single_voltage' else 0.8}])
    elif case == 'wrong_polarity':
        domains[1]['derived_from']['macro_lef_pin_use'] = 'POWER'
    elif case == 'bound_pair':
        pins.reverse()
    elif case == 'extra_rail':
        pins.append(dict(pins[0], pin='VIO', rail='VIO'))
    elif case == 'missing_ground_binding':
        pins.pop()
    elif case in ('power_rails', 'conflicting_polarity'):
        fields['power_rails'] = [dict(name='VIO' if case == 'power_rails' else 'VGND', kind='POWER')]
    elif case == 'unresolved':
        fields['declared_field_refusals'] = [dict(field='power_sequence', reason='DECLARED_FIELD_UNRESOLVED')]
    elif case == 'gap':
        pins[1]['integration_gap'] = True
    elif case in ('gap_first', 'gap_last'):
        pins.insert(0 if case == 'gap_first' else 2, dict(pins[1], integration_gap=True))
    elif case in ('untyped', 'no_source'):
        for row in domains:
            row.pop('derived_from')
        if case == 'untyped':
            fields.pop('hard_macro_supplies')
    elif case == 'short_source':
        domains[1]['derived_from'].pop('macro_lef_pin_use')
    elif case == 'duplicate_pin':
        pins.append(dict(pins[1]))
    elif case == 'unknown_strategy':
        fields['retention_cells'] = ['retain']
    layer(tmp_path, 'L21', fields)
    route = {'delivery_target': 'shippable_gds', 'entry_step': 'D1', 'verify_through': '38'}
    actual = engine.design_features(tmp_path, route, table)
    expected = case not in ('macro_pin_bindings', 'single_voltage', 'bound_pair')
    assert actual['has_power_intent'] is expected
    selected = engine.select_steps(table, route, actual, None, None)
    for name in ('power_intent_and_domain_rules', 'power_aware_state_transitions',
                 'implemented_power_intent_consistency'):
        assert (name in {row['name'] for row in selected}) is expected


@pytest.mark.parametrize('case', ['complete', 'no_map', 'shorted', 'wrong_master', 'missing_pin',
                                  'ground_mode', 'split_master', 'partial_master', 'split_missing'])
def test_macro_supply_bindings_cover_the_declaring_masters(tmp_path, table, macro_power, case):
    fields = macro_power
    domains, pins = fields['power_domains'], fields['hard_macro_supplies']
    for row in domains:
        row['derived_from']['declared_by_macros'].append('rom')
    pins.extend([dict(pin, master='rom') for pin in pins])
    if case == 'no_map':
        fields.pop('hard_macro_supplies')
    elif case == 'shorted':
        pins[1]['pin'] = 'VPWR'
    elif case == 'wrong_master':
        pins[1]['master'] = 'other'
    elif case == 'missing_pin':
        pins.pop()
    elif case == 'ground_mode':
        domains[1]['voltage_by_mode'] = [{'voltage_v': 1.1}]
    elif case == 'partial_master':
        domains[1]['derived_from']['declared_by_macros'].pop()
        pins.pop()
    elif case in ('split_master', 'split_missing'):
        pins[1:3] = []
        for row, master in zip(domains, ('ram', 'rom')):
            if case == 'split_master':
                row['derived_from']['declared_by_macros'] = [master]
            else:
                row['derived_from'].pop('declared_by_macros')
    layer(tmp_path, 'L21', fields)
    assert features(tmp_path, table)['has_power_intent'] is (case != 'complete')


@pytest.mark.parametrize('wrapped', [False, True])
def test_layer_aliases_and_exact_source_path(tmp_path, table, wrapped):
    path = layer(tmp_path, 'L23', {'security_requirements_present': True}, wrapped=wrapped)
    sources = {}
    actual = engine.design_features(tmp_path, {'delivery_target': 'ip_hardmacro'}, table, sources=sources)
    assert actual['requires_security'] is True
    assert sources['requires_security'] == str(path.relative_to(tmp_path)) + '#/' + ('fields/' if wrapped else '') + 'security_requirements_present'


@pytest.mark.parametrize('fields,dft,scan', [
    ({'dft_present': True}, True, False),
    ({'dft_present': False, 'scan_chains': [{'name': 'chain'}]}, True, True),
    ({'bist_mbist': [{'name': 'memory_test'}]}, True, False),
    ({'dft_present': None, 'dft_intent_status': 'PLANNED_UNMEASURED'}, True, False),
    ({'dft_present': False, 'scan_chains': [], 'jtag_tap': None}, False, False),
])
def test_dft_and_scan_follow_distinct_structured_obligations(tmp_path, table, fields, dft, scan):
    layer(tmp_path, 'L20', fields)
    actual = features(tmp_path, table)
    assert actual['requires_dft'] is dft
    assert actual['requires_scan'] is scan


def test_digital_class_and_electrical_specs_never_enable_analog(tmp_path, table):
    profile(tmp_path, has_analog=False, is_pure_digital=False, is_data_converter=False)
    layer(tmp_path, 'L5', {'analog_blocks_detected': False, 'analog_blocks': [],
        'electrical_specs': [{'supply_v': 1.2}], 'notes': 'Analog and mixed-signal reference information.'}, wrapped=False)
    actual = features(tmp_path, table)
    assert not actual['has_analog'] and not actual['mixed']
    assert actual['has_digital']


def test_l5_without_class_report_is_still_a_structured_analog_source(tmp_path, table):
    layer(tmp_path, 'L5', {'analog_blocks_detected': True}, wrapped=False)
    assert features(tmp_path, table)['has_analog'] is True


def test_pure_analog_class_disables_the_digital_entry_default(tmp_path, table):
    profile(tmp_path, has_analog=True, is_pure_analog=True, is_mixed_signal=False, is_data_converter=False)
    actual = features(tmp_path, table)
    assert actual['has_analog'] and not actual['has_digital'] and not actual['mixed']


@pytest.mark.parametrize('macro_fields,expected', [
    ({'submodules': [{'name': 'logic_unit'}], 'memories': [{'kind': 'ram'}]}, False),
    ({'hard_macros': [{'name': 'storage'}]}, True),
    ({'macros': {'storage': {'lef': 'storage.lef'}}}, True),
])
def test_module_or_memory_presence_does_not_claim_hard_macros(tmp_path, table, macro_fields, expected):
    layer(tmp_path, 'L9', macro_fields, wrapped=False)
    assert features(tmp_path, table)['uses_macros'] is expected


@pytest.mark.parametrize('package,expected', [(None, False), ({'pdk': 'process'}, False),
                                            ({'package_type': 'NOT_DETERMINED'}, False),
                                            ({'package_type': 'QFN'}, True)])
def test_package_requires_an_actual_package_type(tmp_path, table, package, expected):
    layer(tmp_path, 'L1', {'package_info': package}, wrapped=False)
    actual = features(tmp_path, table)
    assert actual['package_declared'] is expected
    assert actual['package_interface'] is expected
    assert actual['package_model_required'] is expected


def test_empty_and_unstated_fields_are_not_obligations(tmp_path, table):
    layer(tmp_path, 'L20', {'dft_present': False, 'scan_chains': [], 'bist_mbist': []})
    layer(tmp_path, 'L21', {'power_domains': [], 'upf_path': None})
    layer(tmp_path, 'L23', {'security_requirements_present': None, 'key_handling': {}, 'secure_boot': None})
    layer(tmp_path, 'L24', {'signoff_requirements': [
        {'check': name, 'stated': False} for name in ('IR_drop', 'EM', 'SI')]})
    layer(tmp_path, 'L25', {'aging_margin': None, 'em_budget': None, 'unmeasured_obligations': []})
    actual = features(tmp_path, table, target='rtl')
    for name in ('has_analog', 'mixed', 'has_power_intent', 'requires_dft', 'requires_scan',
                 'requires_security', 'uses_macros', 'package_declared', 'requires_aging',
                 'requires_ir', 'requires_em', 'requires_si'):
        assert actual[name] is False, name


def test_unmeasured_reliability_obligations_still_select_work(tmp_path, table):
    layer(tmp_path, 'L25', {'unmeasured_obligations': [{'subject': 'aging', 'status': 'NOT_MEASURED'}]})
    assert features(tmp_path, table)['requires_aging'] is True


def test_not_selected_reports_structured_values_and_their_sources(tmp_path, table):
    profile(tmp_path, has_analog=False)
    route = {'delivery_target': 'ip_hardmacro', 'entry_step': 'mixed_signal_signoff',
             'verify_through': 'mixed_signal_signoff'}
    report = engine.run(tmp_path, table=table, route=route)
    assert report['selected'] == 0
    assert report['features']['has_analog'] is False
    assert report['feature_sources']['has_analog'] == 'reports/ic_class.json#/has_analog'
    omitted = next(row for row in report['not_selected'] if row['name'] == 'mixed_signal_signoff')
    assert omitted['features'] == {'mixed': False}
    assert omitted['feature_sources']['mixed'] == 'Derived from has_digital and has_analog'
