import json

from phase1_declared_connectivity import apply_declared_fields


def project(*rows):
    result, evidence = {}, {}
    apply_declared_fields(result,
                          {f'L9_{i}.md': '```json\n' + json.dumps(row) + '\n```\n'
                           for i, row in enumerate(rows)},
                          lambda text, offset: True,
                          {'pad_instances': list, 'macros': dict, 'ties': dict}, evidence)
    return result, evidence


def test_declared_pad_implementation_reaches_its_consuming_fields():
    declaration = {'pad_instances': [{'name': 'pad_s', 'master': 'input_pad',
                                     'connections': {'pad': 's', 'core': 's'}}],
                   'macros': {'input_pad': {'lef': 'input/pads.lef'}},
                   'ties': {'status': 'ready'}}
    result, evidence = project(declaration)
    assert result == declaration
    assert evidence['input/docs/L9_0.md'][0]['literal'] == json.dumps(declaration)


def test_unstated_fields_remain_unstated():
    assert project({'pad_order_by_side': {'south': ['s']}})[0] == {}


def test_contradictory_pad_binding_is_not_silently_selected():
    result, _ = project({'ties': {'a': 'b'}}, {'ties': {'a': 'c'}})
    assert 'ties' not in result
    assert result['declared_field_refusals'][0]['field'] == 'ties'


def test_identical_declarations_are_idempotent():
    row = {'macros': {'m': {'gds': 'input/m.gds'}}}
    assert project(row, row)[0] == row


def test_l21_supply_bindings_are_explicit_and_names_are_preserved():
    declaration = {'power_domains': [{'name': 'io_domain', 'power_net': 'io',
                                      'ground_net': 'return_pin'}],
                   'hard_macro_supplies': [{'master': 'corner', 'pin': 'g', 'rail': 'return_pin'}]}
    result, evidence = {}, {}
    apply_declared_fields(result, {'L21.md': json.dumps(declaration)}, lambda text, offset: True,
                          {'power_domains': list, 'hard_macro_supplies': list}, evidence)
    assert result == declaration
