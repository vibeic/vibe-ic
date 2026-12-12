"""Executable counterexamples from the dynamic-IR r2 review (supplied tool outputs)."""
import hashlib
import inspect
import json
import os
import shutil
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

pytest.importorskip('librelane')
import flow_engine as engine
import flow_ir_corners as ir
import psm_window_select as rank
from librelane.steps import StepException
from librelane_plugins.librelane_plugin_vibeic.transient import transient_findings
from psm_activity_interval import rebase

HEADER = ('$timescale 1ns $end\n$scope module dut $end\n$var wire 1 ! bit1 $end\n'
          '$upscope $end\n$enddefinitions $end\n')


def activity(wave, end=256):
    return {'status': 'PASS', 'scope_verified': True, 'scope': 'dut',
            'vcd_sha256': hashlib.sha256(wave.read_bytes()).hexdigest(),
            'simulation_end_s': str(end * 1e-9)}


def inputs(tmp_path, record=None, quiet=False):
    wave = tmp_path / 'trace.vcd'
    wave.write_text(HEADER + '#0\n0!\n' + ('' if quiet else ''.join(
        f'#{tick}\n{int(i % 2 == 0)}!\n' for i, tick in enumerate((25, 70, 120, 220)))) + '#256\n')
    record = activity(wave) if record is None else record
    extra = {'activity': record} if 'activity' in inspect.signature(rank.rank_inputs).parameters else {}
    return wave, rank.rank_inputs(wave, 'dut', 1, tmp_path, context_periods=10, **extra)


def selection(tmp_path, quiet=False):
    wave, (_, info) = inputs(tmp_path, quiet=quiet)
    (tmp_path / 'probes.tsv').write_text('begin_tick\tend_tick\ttotal_w\n'
        '25\t26\t0.05\n70\t71\t0.045\n120\t121\t0.040\n# complete 3\n')
    (tmp_path / 'selected.tsv').write_text('25\t26\n70\t71\n120\t121\n')
    return info


def contract():
    return {'timescale': '1ns', 'end_tick': 256, 'coverage_complete': False,
            'windows': [{'index': i, 'begin_tick': a, 'end_tick': b, 'transitions': 1}
                        for i, (a, b) in enumerate(((15, 36), (60, 81), (110, 131)))]}


def supplied(i, drop=.010):
    return (f'=== VIBEIC_TRANSIENT_WINDOW {i} 21\n=== VIBEIC_TRANSIENT_REF VDD\n'
            f'Capacitance model: quasi-static\nWorst dynamic IR drop : {drop*2:.4f} V\n'
            f'=== VIBEIC_TRANSIENT_NET VDD\nOn-die capacitance: 1.00e-09 F\n'
            f'Worst dynamic IR drop : {drop:.4f} V\n'
            f'=== VIBEIC_TRANSIENT_WINDOW_DONE {i}\n')


def findings(text, selected=None):
    extra = {'selection': contract() if selected is None else selected}
    if 'selection' not in inspect.signature(transient_findings).parameters:
        extra = {}
    return transient_findings(text, ['VDD'], 1., 1., 'selected native-power windows', 1e-9, **extra)


def test_actual_ranker_misses_weak_rail_load(tmp_path):
    """Keep the reviewer's premise executable; selection is not coverage."""
    _, (env, info) = inputs(tmp_path)
    shim = tmp_path / 'native.tcl'
    shim.write_text('''rename source real_source
proc source {f} {if {![string match /unused/* $f]} {uplevel 1 [list real_source $f]}}
namespace eval sta {
 proc network_leaf_instances {} {return dummy}
 proc cmd_scene {} {return 0}
 proc instance_power {args} {return {0 0 0 0.010}}
 proc design_power {args} {
  lassign $::sample lo hi
  set watts 0.001
  foreach {tick power} {25 0.050 70 0.045 120 0.040 220 0.004} {
   if {$lo <= $tick && $tick < $hi} {set watts [expr {$watts+$power/($hi-$lo)}]}
  }
  return [list 0 0 0 $watts]
 }
}
proc get_full_name {x} {return $x}
proc read_current_odb {} {}
proc read_spef {args} {}
proc read_vcd {args} {set ::sample [list [lindex $args 3] [lindex $args 5]]}
set ::env(SCRIPTS_DIR) /unused
set ::env(CURRENT_SPEF_DEFAULT_CORNER) unused
source [lindex $argv 0]
''')
    script = Path(ir.__file__).parent / 'librelane_plugins/librelane_plugin_vibeic/ir_window_rank.tcl'
    shim.write_text(shim.read_text().replace('source [lindex $argv 0]', 'source {' + str(script) + '}'))
    command = (['openroad', '-no_init', '-exit'] if shutil.which('openroad') else ['tclsh'])
    subprocess.run([*command, str(shim)], env={**os.environ, **env}, check=True)
    result = rank.selected_activity(info, tmp_path)
    assert [(w['begin_tick'], w['end_tick']) for w in result['windows']] == [(15, 36), (60, 81), (110, 131)]
    assert not any(w['begin_tick'] <= 220 <= w['end_tick'] for w in result['windows'])


@pytest.mark.parametrize('percent,expected', [(1., 'NOT_MEASURED'), (5., 'FAIL')])
def test_selected_result_cannot_pass_full_trace_limit(tmp_path, monkeypatch, percent, expected):
    # The review's original 3% limit: strong rail 10mV, weak rail omitted 50mV, at1V.
    native = engine.ToolResult(True, 0, {'ir__drop__worst__pct': 1.,
        'vibeic__ir_dynamic__drop__worst__pct': percent,
        'vibeic__ir_selected__drop__worst__pct': percent,
        'vibeic__droop_timing__covered': 1, 'droop_aware_timing_covered': 1,
        'vibeic__droop_timing__pad_floor_v': .98,
        'vibeic__ir_selected__coverage_complete': 0}, native_steps=[{
            'name': 'VibeIC.TransientIRCorners', 'status': 'PASS', 'ran': True, 'exit_code': 0}])
    monkeypatch.setattr(engine.NativeChain, 'execute', lambda *a, **k: native)
    monkeypatch.setattr(ir.Flow, 'factory', SimpleNamespace(get=lambda _: SimpleNamespace(gating_config_vars=[])))
    monkeypatch.setattr(engine, 'document_value', lambda *a, **k: {'max': 3.})
    result = ir.execute(tmp_path, tmp_path / 'row', {}, {'delivery_target': 'ip_hardmacro'},
                        state=object(), config={'DESIGN_NAME': 'test'})
    checks = [{'metric': 'ir__drop__dynamic__worst__pct', 'operator': 'within_declared_bounds', 'limit': {'max': 3.}}]
    if hasattr(ir, 'selected_limit_checks'):
        checks += ir.selected_limit_checks(tmp_path, config={}, metrics=result['metrics'])
    assert engine.evaluate(engine.ToolResult(**result), engine.measure(checks, result['metrics'], {}, {'always': True})) == expected
    assert 'ir__drop__dynamic__worst__pct' not in result['metrics']
    assert 'droop_aware_timing_covered' not in result['metrics']
    assert 'vibeic__droop_timing__pad_floor_v' not in result['metrics']
    assert 'would cover' not in result['detail']
    assert 'Mean basis: native OpenSTA full-trace instance_power' in result['detail']


def test_selected_windows_do_not_claim_timing_coverage():
    metrics = {'vibeic__ir_dynamic__drop__worst__net:VDD': .010,
               'vibeic__ir_selected__drop__worst__net:VDD': .010,
               'vibeic__ir_selected__coverage_complete': 0}
    row = ir.droop_timing_coverage({'slow': {'voltage': 1., 'metrics': metrics}}, .97, ['slow'], {}, False)['slow']
    assert row['state'] == 'NOT_MEASURED'
    assert 'unselected windows not solved' in row['reason']


@pytest.mark.parametrize('static,complete,expected', [(1., False, 'PASS'), (6., False, 'FAIL'), (1., True, 'PASS')])
def test_static_bound_and_complete_trace_paths_remain_available(tmp_path, monkeypatch, static, complete, expected):
    metrics = {'ir__drop__worst__pct': static, 'vibeic__ir_dynamic_bound__drop__worst__pct': 4.}
    if complete:
        # The legacy full-profile path is independent of selected-window scope metadata.
        metrics['vibeic__ir_dynamic__drop__worst__pct'] = 1.
    else:
        metrics.update(vibeic__ir_selected__coverage_complete=0, vibeic__ir_selected__drop__worst__pct=1.)
    native = engine.ToolResult(True, 0, metrics, native_steps=[{
        'name': 'VibeIC.TransientIRCorners', 'status': 'PASS', 'ran': True, 'exit_code': 0}])
    monkeypatch.setattr(engine.NativeChain, 'execute', lambda *a, **k: native)
    monkeypatch.setattr(ir.Flow, 'factory', SimpleNamespace(get=lambda _: SimpleNamespace(gating_config_vars=[])))
    result = ir.execute(tmp_path, tmp_path/'row', {}, {'delivery_target': 'ip_hardmacro'},
                        state=object(), config={'DESIGN_NAME': 'test'})
    checks = [{'metric': 'ir__drop__worst__pct', 'operator': '<=', 'limit': 5.}]
    if complete:
        checks.append({'metric': 'ir__drop__dynamic__worst__pct', 'operator': 'within_declared_bounds', 'limit': {'max': 3.}})
    assert result['metrics']['ir__drop__dynamic_vectorless_bound__worst__pct'] == 4.
    assert engine.evaluate(engine.ToolResult(**result), engine.measure(checks,result['metrics'],{}, {'always':True})) == expected


@pytest.mark.parametrize('probes', ['', 'garbage', 'begin_tick\tend_tick\ttotal_w\n0\t128\t',
    'begin_tick\tend_tick\ttotal_w\n25\t26\tnan\n# complete 1\n'])
def test_invalid_or_cut_probe_output_is_rejected(tmp_path, probes):
    info = selection(tmp_path)
    (tmp_path / 'probes.tsv').write_text(probes)
    with pytest.raises((ValueError, StepException)):
        rank.selected_activity(info, tmp_path)


@pytest.mark.parametrize('selected', ['29\t28\n', '25\t26\n', '25\t26\n25\t26\n120\t121\n',
    '25\t26\n70\t71\n200\t201\n'])
def test_invalid_selected_ids_or_periods_are_rejected(tmp_path, selected):
    info = selection(tmp_path)
    (tmp_path / 'selected.tsv').write_text(selected)
    with pytest.raises((ValueError, StepException)):
        rank.selected_activity(info, tmp_path)


@pytest.mark.parametrize('change', ['missing', 'hash', 'end'])
def test_activity_completion_and_hash_are_required(tmp_path, change):
    wave, _ = inputs(tmp_path)
    record = activity(wave)
    if change == 'missing': record = {}
    elif change == 'hash': record['vcd_sha256'] = '0' * 64
    else: record['simulation_end_s'] = '0.000001'
    with pytest.raises((ValueError, StepException)):
        inputs(tmp_path, record)


def test_quiet_window_is_not_a_dynamic_measurement(tmp_path):
    info = selection(tmp_path, quiet=True)
    with pytest.raises((ValueError, StepException)):
        rank.selected_activity(info, tmp_path)


def test_rebase_does_not_extend_eof_into_a_requested_endpoint(tmp_path):
    wave = tmp_path / 'short.vcd'
    wave.write_text(HEADER + '#0\n0!\n#3\n')
    with pytest.raises((ValueError, StepException)):
        rebase(wave, 0, 256, tmp_path / 'extended.vcd')


@pytest.mark.parametrize('damage', ['missing', 'after_marker', 'empty', 'period', 'duplicate', 'unknown', 'wrong_period', 'no_done'])
def test_incomplete_native_window_set_has_no_dynamic_number(damage):
    text = ''.join(supplied(i) for i in range(3))
    if damage == 'missing': text = text[:text.index('=== VIBEIC_TRANSIENT_WINDOW 2')]
    elif damage == 'after_marker': text = text[:text.index('=== VIBEIC_TRANSIENT_REF', text.index('=== VIBEIC_TRANSIENT_WINDOW 2'))]
    elif damage == 'empty': text = ''
    elif damage == 'period': text = text.replace('WINDOW 2 21', 'WINDOW 2 e')
    elif damage == 'duplicate': text += supplied(2)
    elif damage == 'unknown': text = text.replace('WINDOW 2 21', 'WINDOW 7 21')
    elif damage == 'wrong_period': text = text.replace('WINDOW 2 21', 'WINDOW 2 22')
    else: text = text.replace('=== VIBEIC_TRANSIENT_WINDOW_DONE 2\n', '')
    doc = findings(text)
    assert doc['verdict'] == 'NOT_MEASURED'
    assert not doc.get('per_net') and 'worst_dynamic_drop_v' not in doc


def test_complete_supplied_solves_keep_actual_selected_maximum():
    doc = findings(supplied(0, .0176) + supplied(1, .00996) + supplied(2, .010))
    assert doc['verdict'] == 'MEASURED'
    assert doc['worst_dynamic_drop_v'] == pytest.approx(.0176)
    assert doc['per_net']['VDD']['window_index'] == 0


def test_supplied_zero_activity_solve_has_no_dynamic_number():
    selected = contract()
    selected['windows'] = [dict(selected['windows'][0], transitions=0)]
    doc = findings(supplied(0, 0), selected)
    assert doc['verdict'] == 'NOT_MEASURED'
    assert not doc.get('per_net') and 'worst_dynamic_drop_v' not in doc


def test_invalid_vector_input_does_not_prevent_available_independent_bound(tmp_path, monkeypatch):
    from decimal import Decimal
    from librelane.config import Config
    from librelane.state import State
    from librelane_plugins.librelane_plugin_vibeic import ir_drop
    import dynamic_ir_vectored_emit as dyn
    import psm_activity_current

    wave, _ = inputs(tmp_path)
    record = {**activity(wave), 'vcd': str(wave), 'vcd_sha256': '0' * 64}
    manifest = tmp_path/'activity.json'
    manifest.write_text(json.dumps(record))
    calls = []
    def malformed_rank(*args, **kwargs):
        raise ValueError('incomplete native probes')
    monkeypatch.setattr(ir_drop.WindowPowerRank, '__init__', lambda *a, **k: None)
    monkeypatch.setattr(ir_drop.WindowPowerRank, 'start', malformed_rank)
    monkeypatch.setattr(psm_activity_current, 'pg_current_cells', lambda *a: {})
    monkeypatch.setattr(dyn, 'derive_period_ns', lambda *a: (24, 'sdc_create_clock'))
    def native(self, state, *, env, **kwargs):
        calls.append(env)
        assert env['_VIBEIC_BOUND_ONLY'] == '1'
        assert env['_VIBEIC_BOUND_PERIOD'] == '24'
        assert '_VIBEIC_ACTIVITY_WINDOW_SETTINGS' not in env
        (tmp_path/'transient_ir.rpt').write_text('')
        (tmp_path/'transient_ir_bound.rpt').write_text('=== VIBEIC_TRANSIENT_BOUND VDD\n'
            'On-die capacitance: 1.00e-09 F\nWorst dynamic IR drop : 0.2000 V\n')
        return {}, {}
    monkeypatch.setattr(ir_drop.OpenROADStep, 'run', native)
    step = object.__new__(ir_drop.WindowedTransientIR)
    step.config = Config({'LIB': {}, 'VDD_NETS': ['VDD'], 'GND_NETS': [],
        'VIBEIC_ACTIVITY_MANIFEST': str(manifest), 'VIBEIC_DECAP_CAP': Decimal('1e-9'),
        'DESIGN_DIR': str(tmp_path), 'DEFAULT_CORNER': 'nominal'})
    step.step_dir = str(tmp_path)
    step.toolbox = SimpleNamespace(filter_views=lambda *a: ['selected.lib'], get_lib_voltage=lambda *a: Decimal('5'))
    step.extract_env = lambda kwargs: (kwargs, {})
    state = State.load({'spef': {'nominal': str(tmp_path/'selected.spef')}}, validate_path=False)
    _, metrics = step.run(state)
    assert len(calls) == 1
    assert metrics['vibeic__ir_dynamic_bound__drop__worst'] == Decimal('.2')
    assert not any('__drop__worst' in key and 'bound' not in key for key in metrics)
    doc = json.loads((tmp_path/'transient_ir.json').read_text())
    assert doc['verdict'] == 'NOT_MEASURED'
    assert doc['vectorless_bound']['worst_drop_v'] == .2


@pytest.mark.parametrize('drop,expected', [(.010, 'NOT_MEASURED'), (.050, 'FAIL')])
def test_genuine_net_violation_is_not_masked_by_another_scaled_net(tmp_path, monkeypatch, drop, expected):
    import flow_power_basis
    text = ''
    for index in range(3):
        body = supplied(index, drop).replace(f'=== VIBEIC_TRANSIENT_WINDOW_DONE {index}\n', '')
        body += ('=== VIBEIC_TRANSIENT_REF VSS\nCapacitance model: quasi-static\n'
                 'Worst dynamic IR drop : 0.0700 V\n=== VIBEIC_TRANSIENT_NET VSS\n'
                 'On-die capacitance: 1.00e-09 F\nWorst dynamic IR drop : 0.0700 V\n'
                 f'=== VIBEIC_TRANSIENT_WINDOW_DONE {index}\n')
        text += body
    extra = {'selection': contract()} if 'selection' in inspect.signature(transient_findings).parameters else {}
    doc = transient_findings(text, ['VDD','VSS'], 1., 1., 'selected windows', 1e-9, **extra)
    assert doc['scaled_static_bound']  # The other rail has no resolved capacitance effect.
    assert doc['per_net']['VDD']['decap']['genuine']
    genuine = max(row['dynamic_drop_v'] for row in doc['per_net'].values() if row['decap']['genuine'])
    assert doc.get('genuine_selected_drop_v', genuine) == pytest.approx(drop)
    emitted = {'vibeic__ir_selected__coverage_complete': 0,
        'vibeic__ir_selected__drop__worst': doc['worst_dynamic_drop_v'],
        'vibeic__ir_selected__genuine_drop__worst': genuine,
        'vibeic__ir_selected__scaled_static_bound': 1, 'vibeic__ir_dynamic__scaled_static_bound': 1}
    monkeypatch.setattr(ir, 'every_corner', lambda *a, **k: {'nom_tt': {'voltage': 1., 'metrics': emitted}})
    monkeypatch.setattr(ir, 'declared_supply_minimum', lambda *a: (None, 'not declared'))
    monkeypatch.setattr(flow_power_basis, 'corner_libraries', lambda *a: ['one.lib'])
    step = object.__new__(ir.TransientIRCorners)
    step.config = {'STA_CORNERS': ['nom_tt'], 'DEFAULT_CORNER': 'nom_tt'}
    step.toolbox = SimpleNamespace(get_lib_voltage=lambda *a: 1.)
    step.step_dir = str(tmp_path)
    _, metrics = step.run(object())
    metrics.setdefault('vibeic__ir_selected__coverage_complete', 0)
    native = engine.ToolResult(True, 0, {'ir__drop__worst__pct': 1., **metrics}, native_steps=[{
        'name': 'VibeIC.TransientIRCorners', 'status': 'PASS', 'ran': True, 'exit_code': 0}])
    monkeypatch.setattr(engine.NativeChain, 'execute', lambda *a, **k: native)
    monkeypatch.setattr(ir.Flow, 'factory', SimpleNamespace(get=lambda _: SimpleNamespace(gating_config_vars=[])))
    monkeypatch.setattr(engine, 'document_value', lambda *a, **k: {'max': 3.})
    result = ir.execute(tmp_path, tmp_path/'row', {}, {'delivery_target': 'ip_hardmacro'},
                        state=object(), config={'DESIGN_NAME': 'test'})
    checks = [{'metric': 'ir__drop__dynamic__worst__pct', 'operator': 'within_declared_bounds', 'limit': {'max':3.}}]
    if hasattr(ir, 'selected_limit_checks'):
        checks += ir.selected_limit_checks(tmp_path, config={}, metrics=result['metrics'])
    assert engine.evaluate(engine.ToolResult(**result), engine.measure(checks,result['metrics'],{}, {'always':True})) == expected


@pytest.mark.parametrize('drops,expected', [
    ({'nom_tt': .01}, 'NOT_MEASURED'),
    ({'nom_tt': .05}, 'FAIL'),
    ({'nom_tt': .01, 'max_tt': .02}, 'PASS'),
])
def test_partial_corner_dynamic_ir_cannot_pass_declared_limit(tmp_path, monkeypatch, drops, expected):
    import flow_power_basis

    rows = {corner: {'voltage': 1., 'metrics': {
        'vibeic__ir_dynamic__drop__worst': drops[corner]} if corner in drops else {}}
        for corner in ('nom_tt', 'max_tt')}
    monkeypatch.setattr(ir, 'every_corner', lambda *a, **k: rows)
    monkeypatch.setattr(ir, 'declared_supply_minimum', lambda *a: (None, 'not declared'))
    monkeypatch.setattr(flow_power_basis, 'corner_libraries', lambda *a: ['one.lib'])
    step = object.__new__(ir.TransientIRCorners)
    step.config = {'STA_CORNERS': list(rows), 'DEFAULT_CORNER': 'nom_tt'}
    step.toolbox = SimpleNamespace(get_lib_voltage=lambda *a: 1.)
    step.step_dir = str(tmp_path)
    _, metrics = step.run(object())
    native = engine.ToolResult(True, 0, metrics, native_steps=[
        {'name': step.id, 'status': 'PASS', 'ran': True, 'exit_code': 0}])
    monkeypatch.setattr(engine.NativeChain, 'execute', lambda *a, **k: native)
    monkeypatch.setattr(ir.Flow, 'factory', SimpleNamespace(get=lambda _: SimpleNamespace(gating_config_vars={})))
    monkeypatch.setattr(engine, 'document_value', lambda *a, **k: {'max': 3.})
    result = ir.execute(tmp_path, tmp_path / 'row', {}, {'delivery_target': 'ip_hardmacro'},
                        state=object(), config={'DESIGN_NAME': 'test'})
    checks = [{'metric': 'ir__drop__dynamic__worst__pct',
               'operator': 'within_declared_bounds', 'limit': {'max': 3.}}]
    checks += ir.selected_limit_checks(tmp_path, config={}, metrics=result['metrics'])
    measured = engine.measure(checks, result['metrics'], {}, {'always': True})
    assert engine.evaluate(engine.ToolResult(**result), measured) == expected
