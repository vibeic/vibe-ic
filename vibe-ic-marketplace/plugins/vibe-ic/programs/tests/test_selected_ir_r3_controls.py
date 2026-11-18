"""R3 review counterexamples at the native boundary; no electrical limits invented."""
import gzip
import json
import subprocess
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip('librelane')
import flow_engine as engine
import flow_ir_corners as ir
import sim_activity_dump
import test_selected_ir_review_controls as prior
from librelane.config import Config
from librelane.state import State
from librelane.steps import StepException
from librelane_plugins.librelane_plugin_vibeic import ir_drop
from librelane_plugins.librelane_plugin_vibeic.transient import transient_findings


@pytest.mark.parametrize('complete', [False, True])
@pytest.mark.parametrize('percent,expected', [(1., 'NOT_MEASURED'), (5., 'FAIL')])
def test_scope_flag_never_promotes_selected_acceptance(tmp_path, monkeypatch, complete, percent, expected):
    metrics = {'ir__drop__worst__pct': 1., 'vibeic__ir_dynamic__drop__worst__pct': percent,
               'vibeic__ir_selected__drop__worst__pct': percent,
               'vibeic__ir_selected__coverage_complete': int(complete),
               'vibeic__droop_timing__covered': 1, 'droop_aware_timing_covered': 1,
               'vibeic__droop_timing__pad_floor_v': .98}
    native = engine.ToolResult(True, 0, metrics, native_steps=[{
        'name': 'VibeIC.TransientIRCorners', 'status': 'PASS', 'ran': True, 'exit_code': 0}])
    monkeypatch.setattr(engine.NativeChain, 'execute', lambda *a, **k: native)
    monkeypatch.setattr(ir.Flow, 'factory', SimpleNamespace(get=lambda _: SimpleNamespace(gating_config_vars=[])))
    docs = tmp_path/'phase1/generated_docs'
    docs.mkdir(parents=True)
    (docs/'L1.json').write_text(json.dumps({'ir__drop__dynamic__worst__pct': {'max': 3.}}))
    row = next(x for x in engine.read_json(engine.TABLE)['steps'] if x['name'] == 'candidate_ir_drop')
    tool = next(x['tool'] for x in row['tool']['profiles'] if x['when'] == 'otherwise')
    result = ir.execute(tmp_path, tmp_path/'native', tool, {'delivery_target': 'ip_hardmacro'},
                        state=object(), config={'DESIGN_NAME': 'test'})
    finished = engine.finish_step(tmp_path, row, tool, engine.ToolResult(**result), {}, {'always': True}, elapsed=0)
    assert finished['status'] == expected
    assert 'ir__drop__dynamic__worst__pct' not in result['metrics']
    assert 'droop_aware_timing_covered' not in result['metrics']
    assert 'timing covers every instance' not in result['detail']
    assert result['metrics']['dynamic_model'] == 'selected_window_observation'


def test_actual_short_trace_selection_is_still_only_scope_metadata(tmp_path):
    wave = tmp_path/'short.vcd'
    wave.write_text(prior.HEADER + '#0\n0!\n#1\n1!\n#2\n0!\n#3\n')
    env, info = prior.rank.rank_inputs(wave, 'dut', 1, tmp_path, context_periods=10,
                                      activity=prior.activity(wave, 3))
    (tmp_path/'probes.tsv').write_text('begin_tick\tend_tick\ttotal_w\n0\t1\t.01\n1\t2\t.01\n2\t3\t.01\n# complete 3\n')
    (tmp_path/'selected.tsv').write_text('0\t1\n1\t2\n2\t3\n')
    selection = prior.rank.selected_activity(info, tmp_path)
    assert selection['coverage_complete'] is True
    metrics = {'vibeic__ir_selected__coverage_complete': 1,
               'vibeic__ir_dynamic__drop__worst__net:VDD': .01}
    found = ir.droop_timing_coverage({'slow': {'voltage': 1., 'metrics': metrics}}, .97, ['slow'], {}, False)
    assert found['slow']['state'] == 'NOT_MEASURED'


@pytest.mark.parametrize('damage', ['after_done', 'duplicate', 'empty_ref', 'overflow_drop',
                                   'overflow_cap', 'overflow_static', 'overflow_ratio'])
def test_ordered_finite_complete_native_solves_only(damage):
    text = ''.join(prior.supplied(i) for i in range(3))
    if damage == 'after_done':
        text = text.replace('Worst dynamic IR drop : 0.0100 V\n=== VIBEIC_TRANSIENT_WINDOW_DONE 2\n',
                            '=== VIBEIC_TRANSIENT_WINDOW_DONE 2\nWorst dynamic IR drop : 0.0100 V\n')
    elif damage == 'duplicate':
        text = text.replace('Worst dynamic IR drop : 0.0100 V\n',
                            'Worst dynamic IR drop : 0.0100 V\nWorst dynamic IR drop : 0.0500 V\n')
    elif damage == 'empty_ref':
        text = text.replace('Worst dynamic IR drop : 0.0200 V\n', '')
    elif damage == 'overflow_drop':
        text = text.replace('Worst dynamic IR drop : 0.0100 V', 'Worst dynamic IR drop : 1e999 V')
    elif damage == 'overflow_cap':
        text = text.replace('1.00e-09 F', '1e999 F')
    else:
        line = 'Worst static IR drop : 1e999 V\n' if damage == 'overflow_static' else 'Dynamic/static ratio : 1e999\n'
        text = text.replace('Worst dynamic IR drop : 0.0100 V\n', 'Worst dynamic IR drop : 0.0100 V\n'+line)
    doc = prior.findings(text)
    assert doc['verdict'] == 'NOT_MEASURED'
    assert not doc.get('per_net') and 'worst_dynamic_drop_v' not in doc


@pytest.mark.parametrize('contents', ['<testsuites>', '<testsuites><testcase>',
    '<testsuites><testcase><properties><property name="sim_time_unit" value="ns"/>'
    '<property name="sim_time_stop" value="e"/></properties></testcase></testsuites>'])
def test_cut_or_invalid_simulator_junit_has_no_endpoint(tmp_path, contents):
    junit = tmp_path/'results.xml'
    junit.write_text(contents)
    assert sim_activity_dump.completion_record('', junit)['simulation_end_s'] is None


@pytest.fixture
def native_step(tmp_path, monkeypatch):
    import dynamic_ir_vectored_emit as dyn
    import psm_activity_current as current
    wave, _ = prior.inputs(tmp_path)
    manifest = tmp_path/'activity.json'
    manifest.write_text(json.dumps({**prior.activity(wave), 'vcd': str(wave)}))
    monkeypatch.setattr(dyn, 'derive_period_ns', lambda *a: (1, 'sdc_create_clock'))
    monkeypatch.setattr(current, 'pg_current_cells', lambda *a: {})
    monkeypatch.setattr(current, 'window_power_tcl', lambda *a, **k: ('', {'duration_s': '2.1e-8', 'windows': 2100}))
    monkeypatch.setattr(ir_drop.WindowPowerRank, '__init__', lambda *a, **k: None)
    monkeypatch.setattr(ir_drop.WindowPowerRank, 'start', lambda *a, **k: None)
    monkeypatch.setattr(prior.rank, 'selected_activity', lambda *a: {**prior.contract(),
        'coverage_complete': True, 'windows': [dict(w, vcd=str(wave)) for w in prior.contract()['windows']]})
    step = object.__new__(ir_drop.WindowedTransientIR)
    step.config = Config({'LIB': {}, 'VDD_NETS': ['VDD'], 'GND_NETS': [],
        'VIBEIC_ACTIVITY_MANIFEST': str(manifest), 'VIBEIC_DECAP_CAP': Decimal('1e-9'),
        'DESIGN_DIR': str(tmp_path), 'DEFAULT_CORNER': 'nominal'})
    step.step_dir = str(tmp_path)
    step.toolbox = SimpleNamespace(filter_views=lambda *a: ['selected.lib'], get_lib_voltage=lambda *a: Decimal('1'))
    step.extract_env = lambda kwargs: (kwargs, {})
    state = State.load({'spef': {'nominal': str(tmp_path/'selected.spef')}}, validate_path=False)
    return step, state, manifest


def test_selected_step_never_emits_full_metrics_even_with_scope_flag(native_step, monkeypatch, tmp_path):
    step, state, _ = native_step
    def native(*args, **kwargs):
        (tmp_path/'transient_ir.rpt').write_text(''.join(prior.supplied(i) for i in range(3)))
        return {}, {}
    monkeypatch.setattr(ir_drop.OpenROADStep, 'run', native)
    _, metrics = step.run(state)
    assert not any(k.startswith('vibeic__ir_dynamic__drop__') for k in metrics)
    doc = json.loads((tmp_path/'transient_ir.json').read_text())
    assert doc['verdict'] == 'OBSERVED' and doc['coverage_complete'] is True
    assert doc['selected_observation']['worst_dynamic_drop_v'] == .01


@pytest.mark.parametrize('manifest_value', [[], None, 1, 'activity'])
def test_non_object_manifest_yields_no_selected_number(native_step, monkeypatch, tmp_path, manifest_value):
    step, state, manifest = native_step
    manifest.write_text(json.dumps(manifest_value))
    def native(*args, **kwargs):
        (tmp_path/'transient_ir.rpt').write_text('')
        return {}, {}
    monkeypatch.setattr(ir_drop.OpenROADStep, 'run', native)
    _, metrics = step.run(state)
    doc = json.loads((tmp_path/'transient_ir.json').read_text())
    assert doc['verdict'] == 'NOT_MEASURED'
    assert not any('__drop__worst' in k and 'bound' not in k for k in metrics)


def test_cut_gzip_vcd_yields_no_selected_number_or_partial_trace(native_step, monkeypatch, tmp_path):
    step, state, manifest = native_step
    activity = json.loads(manifest.read_text())
    compressed = tmp_path/'trace.vcd.gz'
    trace = Path(activity['vcd']).read_bytes() + b'$comment ' + b'x' * (128 * 1024) + b' $end\n'
    compressed.write_bytes(gzip.compress(trace)[:-6])
    manifest.write_text(json.dumps(dict(activity, vcd=str(compressed))))

    def native(*a, env, **k):
        assert env['_VIBEIC_BOUND_ONLY'] == '1'
        assert '_VIBEIC_ACTIVITY_WINDOW_SETTINGS' not in env
        (tmp_path/'transient_ir.rpt').write_text('')
        return {}, {}

    monkeypatch.setattr(ir_drop.OpenROADStep, 'run', native)
    _, metrics = step.run(state)
    doc = json.loads((tmp_path/'transient_ir.json').read_text())
    assert doc['verdict'] == 'NOT_MEASURED'
    assert doc['selected_observation']['per_net'] == {}
    assert 'worst_dynamic_drop_v' not in doc['selected_observation']
    assert not any('__drop__worst' in k and 'bound' not in k for k in metrics)
    assert not list(tmp_path.glob('activity.vcd*'))
    assert not (tmp_path/'activity-current.json').exists()


@pytest.mark.parametrize('code', [137, 143, -9, -15])
@pytest.mark.parametrize('wrapped', [False, True])
def test_aborted_native_solve_is_not_an_electrical_fail(native_step, monkeypatch, code, wrapped):
    step, state, _ = native_step
    def native(*args, **kwargs):
        error = subprocess.CalledProcessError(code, ['openroad'])
        if wrapped:
            raise ir_drop.StepError('native solve aborted', underlying_error=error)
        raise error
    monkeypatch.setattr(ir_drop.OpenROADStep, 'run', native)
    with pytest.raises(StepException, match='NOT_MEASURED'):
        step.run(state)


def test_aborted_ranking_is_not_an_electrical_fail(native_step, monkeypatch):
    step, state, _ = native_step
    def abort(*a, **k):
        raise ir_drop.StepError('OpenROAD process killed by signal 9 before final window completed')
    monkeypatch.setattr(ir_drop.WindowPowerRank, 'start', abort)
    with pytest.raises(StepException, match='NOT_MEASURED'):
        step.run(state)


def test_valid_simulator_endpoints_are_preserved(tmp_path):
    assert sim_activity_dump.completion_record('VIBEIC_ACTIVITY_END_S=2e-8')['simulation_end_s'] == '2E-8'
    junit = tmp_path/'results.xml'
    junit.write_text('<testsuites><testcase><properties>'
        '<property name="sim_time_unit" value="ns"/><property name="sim_time_stop" value="20"/>'
        '</properties></testcase></testsuites>')
    assert Decimal(sim_activity_dump.completion_record('', junit)['simulation_end_s']) == Decimal('2e-8')


def test_real_native_failure_is_not_hidden(native_step, monkeypatch):
    step, state, _ = native_step
    def native(*args, **kwargs):
        raise subprocess.CalledProcessError(1, ['openroad'])
    monkeypatch.setattr(ir_drop.OpenROADStep, 'run', native)
    with pytest.raises(subprocess.CalledProcessError) as exc:
        step.run(state)
    assert exc.value.returncode == 1


def test_legacy_profile_keeps_main_operating_interval(native_step, monkeypatch, tmp_path):
    import psm_activity_current as current
    import psm_activity_interval as interval
    import psm_pg_current as pg
    from librelane_plugins.librelane_plugin_vibeic.native_capacitance import NativeCapacitance
    step, state, _ = native_step
    step.windowed = False
    declared = {'basis': 'declared reset', 'begin_tick': 1, 'end_tick': 256}
    monkeypatch.setattr(current, 'pg_current_cells', lambda *a: {'x': {'library': 'a'}})
    monkeypatch.setattr(NativeCapacitance, '__init__', lambda *a, **k: None)
    monkeypatch.setattr(NativeCapacitance, 'start', lambda *a, **k: None)
    def replay(directory, library, activity, instance):
        if not activity.get('analysis_interval'):
            raise pg.UnknownActivityInput('declared reset required')
    monkeypatch.setattr(pg, 'replay_inputs', replay)
    monkeypatch.setattr(interval, 'after_initial_reset', lambda p, a, d: dict(a, analysis_interval=declared))
    def profile(*a, **k):
        return '', {'duration_s': '2.1e-8', 'windows': 2100,
                    'model': 'OpenSTA Liberty power per VCD time window'}
    monkeypatch.setattr(current, 'window_power_tcl', profile)
    supplies = {'VDD': {'mean': 'native-mean.tcl'}}
    monkeypatch.setattr(pg, 'characterize_currents', lambda *a, **k: supplies)
    monkeypatch.setattr(pg, 'merge_current_tcl', lambda *a: ('', {}))
    def native(*a, **k):
        text = prior.supplied(0).split('\n', 1)[1].split('=== VIBEIC_TRANSIENT_WINDOW_DONE')[0]
        (tmp_path/'transient_ir.rpt').write_text(text)
        return {}, {}
    monkeypatch.setattr(ir_drop.OpenROADStep, 'run', native)
    step.run(state)
    profile = json.loads((tmp_path/'activity-current.json').read_text())
    doc = json.loads((tmp_path/'transient_ir.json').read_text())
    assert profile['analysis_interval'] == declared
    assert profile['per_supply'] == supplies
    assert profile['model'] == ('OpenSTA Liberty window power with native per-supply '
                                'SPICE charge for multi-supply cells')
    assert doc['period_source'] == 'input-declared operating VCD interval'
