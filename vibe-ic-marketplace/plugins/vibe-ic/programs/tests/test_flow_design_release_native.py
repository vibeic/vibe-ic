import json
from pathlib import Path

import pytest

pytest.importorskip('librelane')
from librelane.state import State, DesignFormat

import flow_engine as engine
import flow_native_adapters as adapters
from test_flow_ip_docs_native import native_release


@pytest.mark.parametrize('change,expected', [
    ('none', 'PASS'), ('wrong_top', 'FAIL'), ('hollow', 'FAIL'),
    ('missing_gds', 'NOT_MEASURED'), ('missing_netlist', 'NOT_MEASURED'),
    ('empty_netlist', 'NOT_MEASURED'), ('empty_lef', 'NOT_MEASURED')])
def test_design_release_runs_actual_programs_without_approval_or_seals(
        tmp_path, monkeypatch, change, expected):
    project, name, state, _ = native_release(tmp_path, monkeypatch)
    table = engine.read_json(engine.TABLE)
    row = next(row for row in table['steps'] if row['name'] == 'design_release')
    config = {'DESIGN_NAME': name, 'DEFAULT_CORNER': 'nominal', 'PDK': 'sky130A', 'LIB': {}}
    if change == 'wrong_top':
        config['DESIGN_NAME'] = 'different_top'
    elif change == 'hollow':
        import klayout.db as k
        k.Layout().write(str(state.get('gds')))
    elif change == 'missing_gds':
        state = State(state, overrides={DesignFormat.GDS: None})
    elif change == 'missing_netlist':
        state = State(state, overrides={DesignFormat.NETLIST: None})
    elif change in {'empty_netlist', 'empty_lef'}:
        Path(state.get('nl' if change == 'empty_netlist' else 'lef')).write_bytes(b'')
    result = engine.ToolResult(**adapters.execute(project, tmp_path / 'step', row['tool'],
        {'delivery_target': 'foundry_handoff'}, state=state, config=config))
    measurements = engine.measure(row['checks'], result.metrics, config, {'always': True}, project)
    assert engine.evaluate(result, measurements) == expected, result
    if change == 'none':
        assert result.metrics['release_document_count'] == 4
        assert [item['name'] for item in result.native_steps] == [
            'foundry_handoff_pack_gen', 'tapeout_checklist_gen', 'foundry_handoff_package_check']
        package = project / row['tool']['destination']
        assert not (project / 'input/release_approval.json').exists()
        assert not (package / 'release_manifest.json').exists()
        assert not (package / 'SHA256SUMS').exists()
        mask = json.loads((package / 'mask_spec.json').read_text())
        assert mask['design_top'] == name


def test_only_foundry_handoff_router_window_reaches_design_release(tmp_path):
    table = engine.read_json(engine.TABLE)
    for target, end in [('gds', '37'), ('shippable_gds', '37.5ic'), ('foundry_handoff', '38')]:
        route = {'delivery_target': target, 'entry_step': table['steps'][0]['name'], 'verify_through': end}
        features = engine.design_features(tmp_path, route, table)
        selected = engine.select_steps(table, route, features, None, None)
        assert ('design_release' in [row['name'] for row in selected]) == (target == 'foundry_handoff')


def test_design_release_exports_missing_lef_with_native_step(tmp_path, monkeypatch):
    project, name, state, _ = native_release(tmp_path, monkeypatch)
    lef = state.get(DesignFormat.LEF)
    state = State(state, overrides={DesignFormat.LEF: None})
    calls = []

    from librelane.steps import Step
    native_get = Step.factory.get

    class Export:
        def __init__(self, config, state_in):
            from librelane.config import Config
            assert isinstance(config, Config)
            self.state = state_in

        def start(self, **kwargs):
            calls.append('Magic.WriteLEF')
            return State(self.state, overrides={DesignFormat.LEF: lef})

    monkeypatch.setattr(Step.factory, 'get', lambda name: Export if name == 'Magic.WriteLEF' else native_get(name))
    row = next(row for row in engine.read_json(engine.TABLE)['steps'] if row['name'] == 'design_release')
    config = {'DESIGN_NAME': name, 'DEFAULT_CORNER': 'nominal', 'PDK': 'sky130A', 'LIB': {}}
    result = engine.ToolResult(**adapters.execute(project, tmp_path / 'step', row['tool'],
        {'delivery_target': 'foundry_handoff'}, state=state, config=config))
    assert calls == ['Magic.WriteLEF']
    assert result.exit_code == 0, result
    assert (project / row['tool']['destination'] / (name + '.lef')).is_file()


@pytest.mark.parametrize('new_destination', [False, True])
def test_retained_native_metrics_survive_release_json_outputs(tmp_path, monkeypatch, new_destination):
    from decimal import Decimal
    from pathlib import Path
    import foundry_handoff_pack_gen as generator

    project, name, state, _ = native_release(tmp_path, monkeypatch)
    retained = json.loads((Path(__file__).parent / 'fixtures' /
        'foundry_handoff_retained_native_metrics.json').read_text())
    native = State.loads(json.dumps({'metrics': retained['metrics']}))
    assert isinstance(native.metrics['design__die__area'], Decimal)
    assert isinstance(native.metrics['design__core__area'], Decimal)
    destination = project / 'release' if new_destination else project / 'phase3/stage4/foundry_handoff'
    args = [str(project), '--gds', str(state.get('gds')), '--top', name,
        '--json', 'selected_mask.json']
    if new_destination:
        args.extend(['--out-dir', str(destination)])
    assert generator.main(args, native_config={'PDK': 'gf180mcuD', 'LIB': {}},
        native_metrics=dict(native.metrics)) == 0
    expected = {'cell_count': retained['metrics']['design__instance__count'],
        'die_area_um2': retained['metrics']['design__die__area'],
        'core_area_um2': retained['metrics']['design__core__area']}
    mask_path = destination / 'mask_spec.json'
    selected = (destination if new_destination else project) / 'selected_mask.json'
    assert selected.read_bytes() == mask_path.read_bytes()
    mask = json.loads(mask_path.read_text(), parse_int=Decimal, parse_float=Decimal)
    for field, value in expected.items():
        assert mask[field] == value
    audit_path = destination / 'archive/project/reports/phase3/foundry_handoff_audit.json'
    audit = json.loads(audit_path.read_text(), parse_int=Decimal, parse_float=Decimal)
    for field, value in expected.items():
        assert audit['design_facts'][field] == value
    if not new_destination:
        assert (project / 'reports/phase3/foundry_handoff_audit.json').read_bytes() == audit_path.read_bytes()


@pytest.mark.parametrize('sdc_text,expected,reason', [
    ('set_units -time ns\ncreate_clock -name core -period 10 [get_ports {clk}]\n'
     + ''.join(f'set_input_delay 2 -clock [get_clocks {{core}}] [get_ports {{{p}}}]\n'
               for p in ('rst', *(f'x[{i}]' for i in range(32)), 'y')), 'PASS', None),
    ('set_units -time ns\ncreate_clock -name core -period 10 [get_ports {clk}]\n',
     'NOT_MEASURED', 'without one declared SDC input arrival'),
    ('set_units -time ns\ncreate_clock -name core -period 10 [get_ports {clk}]\n'
     'create_clock -name aux -period 20 [get_ports {rst}]\n', 'NOT_MEASURED', 'port clocks')])
def test_a_declared_seed_whose_pattern_is_refused_is_not_measured(tmp_path, monkeypatch, sdc_text, expected, reason):
    import _step5_trace_fixture as step5
    project, name, state, _ = native_release(tmp_path, monkeypatch)
    step5.plant(project)
    sdc = tmp_path / 'signoff.sdc'
    sdc.write_text(sdc_text)
    from librelane.common import Path as StatePath
    state = State(state, overrides={DesignFormat.SDC: StatePath(str(sdc))})
    row = next(row for row in engine.read_json(engine.TABLE)['steps'] if row['name'] == 'design_release')
    config = {'DESIGN_NAME': name, 'DEFAULT_CORNER': 'nominal', 'PDK': 'sky130A', 'LIB': {}}
    result = engine.ToolResult(**adapters.execute(project, tmp_path / 'step', row['tool'],
        {'delivery_target': 'foundry_handoff'}, state=state, config=config))
    measurements = engine.measure(row['checks'], result.metrics, config, {'always': True}, project)
    assert engine.evaluate(result, measurements) == expected, result
    patterns = [item for item in result.native_steps if item['name'] == 'ate_pattern_gen']
    if reason is None:
        assert patterns == []
    else:
        assert patterns[0]['status'] == 'NOT_MEASURED' and reason in patterns[0]['detail']
        assert patterns[0]['detail'].startswith('ATE patterns for 0 of 1 declared L10 seeds')


@pytest.mark.parametrize('text', ['{"test_cases": [', '{"test_cases": "case_3"}'])
def test_an_unreadable_l10_is_not_measured_rather_than_no_seeds(tmp_path, monkeypatch, text):
    project, name, state, _ = native_release(tmp_path, monkeypatch)
    docs = project / 'phase1/generated_docs'
    docs.mkdir(parents=True, exist_ok=True)
    (docs / 'L10_TEST_CASES.json').write_text(text)
    row = next(row for row in engine.read_json(engine.TABLE)['steps'] if row['name'] == 'design_release')
    config = {'DESIGN_NAME': name, 'DEFAULT_CORNER': 'nominal', 'PDK': 'sky130A', 'LIB': {}}
    result = engine.ToolResult(**adapters.execute(project, tmp_path / 'step', row['tool'],
        {'delivery_target': 'foundry_handoff'}, state=state, config=config))
    measurements = engine.measure(row['checks'], result.metrics, config, {'always': True}, project)
    assert engine.evaluate(result, measurements) == 'NOT_MEASURED', result
    patterns = [item for item in result.native_steps if item['name'] == 'ate_pattern_gen']
    assert patterns and patterns[0]['detail'].startswith('The declared ATE pattern seeds are not known')


@pytest.mark.parametrize('verdict,expected', [(None, 'NOT_MEASURED'), ('FAIL', 'FAIL')])
def test_declared_seeds_without_a_functional_record_run_the_producer(tmp_path, monkeypatch, verdict, expected):
    """The native flow runs no full-stack functional producer before release; the
    release runs it once, on the route's own top, and reports its verdict."""
    import full_stack_functional_tb as fsf
    project, name, state, _ = native_release(tmp_path, monkeypatch)
    docs = project / 'phase1/generated_docs'
    docs.mkdir(parents=True, exist_ok=True)
    (docs / 'L10_TEST_CASES.json').write_text(json.dumps({'test_cases': [{'id': 'case_3'}]}))
    routes = []
    real = fsf.generate
    def generate(project, *args, route=None, **kwargs):
        routes.append(route)
        rec = real(project, route=route)
        if verdict:
            rec.update(verdict=verdict, reason='a case disagreed with its oracle')
        return rec
    monkeypatch.setattr(fsf, 'generate', generate)
    row = next(row for row in engine.read_json(engine.TABLE)['steps'] if row['name'] == 'design_release')
    config = {'DESIGN_NAME': name, 'DEFAULT_CORNER': 'nominal', 'PDK': 'sky130A', 'LIB': {}}
    result = engine.ToolResult(**adapters.execute(project, tmp_path / 'step', row['tool'],
        {'delivery_target': 'foundry_handoff'}, state=state, config=config))
    measurements = engine.measure(row['checks'], result.metrics, config, {'always': True}, project)
    assert engine.evaluate(result, measurements) == expected, result
    assert routes == ['DIE']
    produced = next(item for item in result.native_steps if item['name'] == fsf.PROGRAM)
    assert produced['status'] == (verdict or 'NOT_MEASURED')
    if verdict is None:
        assert 'native chip preparation' in produced['detail']
    assert fsf.record_path(project).is_file()
    patterns = next(item for item in result.native_steps if item['name'] == 'ate_pattern_gen')
    assert patterns['detail'].startswith('ATE patterns for 0 of 1 declared L10 seeds')


def test_the_chip_top_models_come_from_the_declared_native_pdk_models(tmp_path):
    import foundry_handoff_pack_gen as generator
    cells = tmp_path / 'cells.v'
    cells.write_text('module TIE(output Z); assign Z = 1\'b0; endmodule\n')
    pads = tmp_path / 'pads_blackbox.v'
    pads.write_text('module PAD(input PAD, output Y); endmodule\n')
    resolve = generator._declared_model_resolver(
        {'CELL_VERILOG_MODELS': [str(cells)], 'PAD_VERILOG_MODELS': [str(pads)]})
    files, why = resolve(tmp_path, {'TIE'}, None)
    assert files == {str(cells): cells.read_text()}, why
    files, why = resolve(tmp_path, {'TIE', 'PAD'}, None)
    assert set(files) == {str(cells), str(pads)}, why
    files, why = resolve(tmp_path, {'TIE', 'UNKNOWN'}, None)
    assert files is None and 'UNKNOWN' in why
    assert generator._declared_model_resolver({})(tmp_path, {'TIE'}, None)[0] is None


@pytest.mark.parametrize('verdict', ['FAIL', 'PASS'])
def test_an_existing_functional_record_still_gives_the_release_its_verdict(tmp_path, monkeypatch, verdict):
    """The final test-pattern replay (row 98) may produce the functional record
    before the release; the release does not produce it again but still reports
    its verdict, so a failed functional case FAILs the release as on main."""
    import full_stack_functional_tb as fsf
    project, name, state, _ = native_release(tmp_path, monkeypatch)
    docs = project / 'phase1/generated_docs'
    docs.mkdir(parents=True, exist_ok=True)
    (docs / 'L10_TEST_CASES.json').write_text(json.dumps({'test_cases': [{'id': 'case_3'}]}))
    fsf.record_path(project).parent.mkdir(parents=True, exist_ok=True)
    fsf.record_path(project).write_text(json.dumps({'verdict': verdict, 'reason': 'recorded by row 98'}))
    monkeypatch.setattr(fsf, 'generate', lambda *a, **k: pytest.fail('the record was produced again'))
    row = next(row for row in engine.read_json(engine.TABLE)['steps'] if row['name'] == 'design_release')
    config = {'DESIGN_NAME': name, 'DEFAULT_CORNER': 'nominal', 'PDK': 'sky130A', 'LIB': {}}
    result = engine.ToolResult(**adapters.execute(project, tmp_path / 'step', row['tool'],
        {'delivery_target': 'foundry_handoff'}, state=state, config=config))
    produced = next(item for item in result.native_steps if item['name'] == fsf.PROGRAM)
    assert produced['status'] == verdict and produced['detail'] == 'recorded by row 98'
    if verdict == 'FAIL':
        measurements = engine.measure(row['checks'], result.metrics, config, {'always': True}, project)
        assert engine.evaluate(result, measurements) == 'FAIL', result
