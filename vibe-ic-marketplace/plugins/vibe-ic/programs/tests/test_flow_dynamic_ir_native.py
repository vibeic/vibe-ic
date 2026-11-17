import json
from pathlib import Path

import pytest

pytest.importorskip('librelane')

import flow_engine as engine
import flow_ir_corners as ir


@pytest.fixture
def native_result(tmp_path, monkeypatch):
    calls = []
    result = engine.ToolResult(True, 0, {'ir__drop__worst__pct': 1.0}, native_steps=[
        {'name': 'VibeIC.IRDropCorners', 'ran': True, 'exit_code': 0, 'status': 'PASS'},
        {'name': 'VibeIC.TransientIRCorners', 'ran': True, 'exit_code': 0, 'status': 'PASS'}])

    def run(chain, directory, tool):
        calls.append((chain.state, chain.config, tool))
        return result

    monkeypatch.setattr(engine.NativeChain, 'execute', run)
    monkeypatch.setattr(ir.Toolbox, 'filter_views', lambda self, config, views: ['selected.lib'])
    monkeypatch.setattr(ir.Toolbox, 'get_lib_voltage', lambda self, path: 1.8)
    state = object()
    config = {'DESIGN_NAME': 'unit', 'DEFAULT_CORNER': 'nominal', 'LIB': {'nominal': ['selected.lib']}}
    tool = {'adapter': 'ir_drop', 'steps': ['VibeIC.IRDropCorners', 'VibeIC.TransientIRCorners']}
    return result, calls, state, config, tool


def execute(tmp_path, native_result):
    _, _, state, config, tool = native_result
    return ir.execute(tmp_path, tmp_path / 'native', tool, {'delivery_target': 'ip_hardmacro'},
                      state=state, config=config)


def declared(result, bound):
    """The row's checks when the documents do or do not declare a dynamic IR bound."""
    row = next(row for row in engine.read_json(engine.TABLE)['steps'] if row['name'] == 'candidate_ir_drop')
    item = row['observations'][0]
    assert item['native_metrics'] == ['ir__drop__dynamic__worst__pct']
    checks = [{'metric': 'ir__drop__worst__pct', 'operator': '<=', 'limit': 5.0}]
    if bound is not None:
        checks.append({**item, 'metric': item['native_metrics'][0], 'limit': {'max': bound}})
    measured = engine.measure(checks, result['metrics'], {}, {'always': True})
    return engine.evaluate(engine.ToolResult(**result), measured)


def test_missing_dynamic_data_leaves_the_static_verdict_unless_dynamic_ir_is_declared(tmp_path, native_result):
    native, calls, state, config, _ = native_result
    native.native_steps[-1].update(status='NOT_MEASURED', detail='Exact native solver reason.')
    result = execute(tmp_path, native_result)
    assert calls[0][0] is state
    assert calls[0][1] == config
    assert result['metrics']['ir__drop__static__worst__pct'] == 1.0
    assert 'Dynamic IR not measured: Exact native solver reason.' in result['detail']
    assert [row['name'] for row in result['native_steps']] == ['VibeIC.IRDropCorners']
    assert declared(result, None) == 'PASS'
    assert declared(result, 3.0) == 'NOT_MEASURED'


@pytest.mark.parametrize('scaled', [0, 1])
@pytest.mark.parametrize('percentage', [2.0, 6.0])
def test_the_verdict_stands_on_the_static_drop_and_dynamic_ir_on_its_declared_bound(
        tmp_path, native_result, percentage, scaled):
    native, _, _, _, _ = native_result
    native.metrics.update({'vibeic__ir_dynamic__drop__worst__pct': percentage,
                           'vibeic__ir_dynamic__scaled_static_bound': scaled})
    result = execute(tmp_path, native_result)
    measured, bound = 'ir__drop__dynamic__worst__pct', 'ir__drop__scaled_static_bound__worst__pct'
    assert result['metrics'][bound if scaled else measured] == percentage
    assert (measured if scaled else bound) not in result['metrics']
    assert result['metrics']['ir__drop__worst__pct'] == 1.0  # the static drop, whatever the dynamic figure
    assert ('reported, not compared' in result['detail']) is bool(scaled)
    assert result['metrics']['dynamic_model'] == ('scaled_static_bound' if scaled else 'transient')
    assert declared(result, None) == 'PASS'
    # A declared bound needs a real transient figure: the scaled bound cannot stand in for it.
    assert declared(result, 3.0) == ('NOT_MEASURED' if scaled else 'PASS' if percentage <= 3 else 'FAIL')


def test_a_failed_transient_tool_stays_a_failure(tmp_path, native_result):
    native, _, _, _, _ = native_result
    native.native_steps[-1].update(status='FAIL', exit_code=1)
    result = execute(tmp_path, native_result)
    assert result['native_steps'][-1]['status'] == 'FAIL'
    assert declared(result, None) == 'FAIL'


def test_selected_static_and_dynamic_tools_use_background_job_path():
    row = next(row for row in engine.read_json(engine.TABLE)['steps'] if row['name'] == 'candidate_ir_drop')
    tool = next(profile['tool'] for profile in row['tool']['profiles'] if profile['when'] == 'otherwise')
    assert tool['adapter'] == 'ir_drop'
    assert tool['parallel'] is True
    assert tool['steps'] == ['VibeIC.IRDropCorners', 'VibeIC.TransientIRCorners']


def test_native_transient_missing_net_result_stays_unmeasured(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from librelane.state import DesignFormat
    from librelane.steps import StepException
    from librelane_plugins.librelane_plugin_vibeic import ir_drop as native
    import dynamic_ir_vectored_emit as dynamic

    step = object.__new__(native.TransientIR)
    step.config = {'LIB': {}, 'VDD_NETS': ['supply'], 'GND_NETS': ['ground']}
    step.step_dir = str(tmp_path)
    step.toolbox = SimpleNamespace(filter_views=lambda *args: ['selected.lib'],
                                   get_lib_voltage=lambda *args: 1.8)
    step.extract_env = lambda kwargs: (kwargs, {})
    step.err = lambda text: None
    monkeypatch.setattr(native.OpenROADStep, 'run', lambda *args, **kwargs: ({}, {}))
    monkeypatch.setattr(dynamic, 'derive_period_ns', lambda path: (20, 'sdc_create_clock'))
    (tmp_path / 'transient_ir.rpt').write_text('No dynamic solve output.\n')
    # Without a gate-level trace there is no dynamic measurement to miss: it is NOT_MEASURED
    # with that reason, and no dynamic figure is published.
    _, metrics = step.run({DesignFormat.SPEF: {'nominal': 'selected.spef'}})
    record = json.loads((tmp_path / 'transient_ir.json').read_text())
    assert record['verdict'] == 'NOT_MEASURED' and 'no gate-level trace' in record['reason']
    assert not any(key.startswith('vibeic__ir_dynamic__drop__worst') for key in metrics)


@pytest.mark.parametrize('declared_vdd', [None, ['supply_from_tool']])
def test_native_report_names_supply_nets_when_config_uses_tool_defaults(tmp_path, monkeypatch, declared_vdd):
    from types import SimpleNamespace
    from librelane.state import DesignFormat
    from librelane_plugins.librelane_plugin_vibeic import ir_drop as native
    import dynamic_ir_vectored_emit as dynamic

    step = object.__new__(native.TransientIR)
    step.config = {'LIB': {}, 'VDD_NETS': declared_vdd, 'GND_NETS': None}
    step.step_dir = str(tmp_path)
    step.toolbox = SimpleNamespace(filter_views=lambda *args: ['selected.lib'],
                                   get_lib_voltage=lambda *args: 1.8)
    step.extract_env = lambda kwargs: (kwargs, {})
    step.err = lambda text: None
    monkeypatch.setattr(native.OpenROADStep, 'run', lambda *args, **kwargs: ({}, {}))
    monkeypatch.setattr(dynamic, 'derive_period_ns', lambda path: (20, 'sdc_create_clock'))
    fixture = Path(__file__).parent / 'fixtures/librelane_irdrop/transient_quasi_static.rpt'
    report = fixture.read_text().replace('VDD', 'supply_from_tool').replace('VSS', 'ground_from_tool')
    (tmp_path / 'transient_ir.rpt').write_text(report)
    _, metrics = step.run({DesignFormat.SPEF: {'nominal': 'selected.spef'}})
    # A quasi-static vectorless solve is a static drop times a constant, not dynamic IR:
    # without a trace nothing is published as dynamic, whatever nets the tool named.
    assert not any(key.startswith('vibeic__ir_dynamic__drop__worst') for key in metrics)
    assert metrics['vibeic__ir_dynamic__scaled_static_bound'] == 0
    record = json.loads((tmp_path / 'transient_ir.json').read_text())
    assert record['verdict'] == 'NOT_MEASURED' and record['per_net'] == {}
