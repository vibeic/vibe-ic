"""Independent review r5 (rev-adc-em) probes of the analog EM grader, adopted:
saved resistor-body currents (missing/NaN/truncated, sign, rating per device,
multi-word PDK section titles), a case with no graded wire segment (B1) and the
narrow-tile bound reading only this block's own PV PASS (F1). Every test asserts
"not PASS" (or the exact honest status) for a fail-open shape."""
import json
from pathlib import Path

import numpy as np
import pytest

import _plugin_tree  # noqa: F401
import analog_native_em as em
from test_analog_native_em import TABLE, TECH, put, grade, measured_case, transient_case  # noqa: F401
from test_analog_native_em import body_library, DEVICES

VEC = 'i(@n.xdut.xrcx.xnative.xr1.nr1[ibody])'


def grade_b(project, setting):
    aliases, known = em.material_map(TECH)
    return em.grade_case(project, setting, em.parse_process_limits(TABLE), aliases, known, block='unit',
                         rating_context=em.process_rating_context(TABLE),
                         device_ratings=em.parse_device_ratings(DEVICES))[0]


def op_with_body(measured_case, body_lines, captured):
    """OP case whose extraction holds `body_lines`; `captured` = {vector: value} added to the capture."""
    project, setting, paths = measured_case
    lib = body_library(project)
    work = paths['receipt'].parent
    post = work / 'post.sp'
    post.write_text(f'.lib {lib} res_typ\n' + post.read_text())
    raw = Path(setting['spice'])
    raw.write_text(raw.read_text().replace('.ends unit__em', body_lines + '\n.ends unit__em'))
    names = ['v(a)', 'v(b)'] + list(captured)
    values = ['0.0001', '0'] + [repr(v) for v in captured.values()]
    paths['capture'].write_text('Title: native fixture\nPlotname: Operating Point\nFlags: real\n'
                                f'No. Variables: {len(names)}\nNo. Points: 1\nVariables:\n'
                                + ''.join(f'{i} {n} {"current" if n.startswith("i(") else "voltage"}\n'
                                          for i, n in enumerate(names))
                                + 'Values:\n' + ''.join(f'{v}\n' for v in values))
    return project, setting


def not_pass(fn):
    try:
        return fn()['status'] != 'PASS'
    except (ValueError, KeyError, OSError, TypeError):
        return True


# (a) saved vector missing / NaN / truncated -------------------------------------------------

def test_a_op_saved_body_current_nan_cannot_pass(measured_case):
    project, setting = op_with_body(measured_case, 'Xr1 a b b rppd w=0.5u l=2u', {VEC: float('nan')})
    assert not_pass(lambda: grade_b(project, setting))


def test_a_one_of_two_bodies_unsaved_keeps_case_not_measured(measured_case):
    project, setting = op_with_body(measured_case, 'Xr1 a b b rppd w=0.5u l=2u\nXr2 a b b rppd w=0.5u l=2u',
                                    {VEC: 1e-5})
    result = grade_b(project, setting)
    assert result['status'] == 'NOT_MEASURED', result
    by = {r['device'].lower(): r['status'] for r in result['resistor_body_results']}
    assert by == {'xr1': 'PASS', 'xr2': 'NOT_MEASURED'}


def tran_with_body(measured_case, body_rows, stop=2.0):
    """transient_case plus a saved body column; body_rows: [(t, i_body)] aligned with the wire grid."""
    project, setting, paths, _ = transient_case(measured_case, .0001)
    work = paths['receipt'].parent
    lib = body_library(project)
    post = work / 'post.sp'
    post.write_text(f'.lib {lib} res_typ\n' + post.read_text())
    raw = Path(setting['spice'])
    raw.write_text(raw.read_text().replace('.ends unit__em', 'Xr1 a b b rppd w=0.5u l=2u\n.ends unit__em'))
    scale = .0001
    wire = {0: -scale, .1: -.8 * scale, 1: scale, 2: 3 * scale, 1.5: 2 * scale}
    rows = [[t, wire[t], 0, ib] for t, ib in body_rows]
    path = work / 'tran.raw'
    matrix = np.array(rows, dtype='<f8')
    path.write_bytes(('Title: native fixture\nPlotname: Transient Analysis\nFlags: real\nNo. Variables: 4\n'
                      f'No. Points: {len(rows)}\nVariables:\n0 time time\n1 v(a) voltage\n2 v(b) voltage\n'
                      f'3 {VEC} current\nBinary:\n').encode() + matrix.tobytes())
    return project, setting


def test_a_tran_saved_body_nan_inside_window_cannot_pass(measured_case):
    project, setting = tran_with_body(measured_case, [(0, 1e-5), (.1, 1e-5), (1, float('nan')), (2, 1e-5)])
    assert not_pass(lambda: grade_b(project, setting))


def test_c_tran_capture_ending_before_window_end_cannot_pass(measured_case):
    project, setting = tran_with_body(measured_case, [(0, 1e-5), (.1, 1e-5), (1, 1e-5), (1.5, 1e-5)])
    assert not_pass(lambda: grade_b(project, setting))


def test_tran_saved_body_honest_baseline_passes(measured_case):
    """Baseline for the two probes above: the same case, complete and finite, does PASS on the body."""
    project, setting = tran_with_body(measured_case, [(0, 1e-5), (.1, 1e-5), (1, -1e-5), (2, 1e-5)])
    result = grade_b(project, setting)
    body = result['resistor_body_results'][0]
    assert body['status'] == 'PASS' and body['current_source'] == 'simulator-saved body current', result


# (f) sign: bidirectional saved body current, average ~0, peak over the rating --------------

def test_f_bidirectional_body_current_peak_over_is_not_pass(measured_case):
    project, setting = tran_with_body(measured_case, [(0, 9e-4), (.1, -9e-4), (1, 9e-4), (2, -9e-4)])
    result = grade_b(project, setting)
    body = result['resistor_body_results'][0]
    assert body['status'] == 'NOT_MEASURED' and result['status'] != 'PASS', body


def test_f_negative_op_body_current_over_rating_fails(measured_case):
    project, setting = op_with_body(measured_case, 'Xr1 a b b rppd w=0.5u l=2u', {VEC: -7e-4})
    assert grade_b(project, setting)['status'] == 'FAIL'


# (b) wrong rating ---------------------------------------------------------------------------

@pytest.mark.parametrize('model,current,status', [('rhigh', 7e-4, 'FAIL'), ('rppd', 7e-4, 'PASS'),
                                                  ('rhigh', 5e-4, 'PASS')])
def test_b_rating_follows_the_device_type(model, current, status):
    spice = f'.subckt blk p q vss\nXb n1 n2 vss {model} w=1u l=10u\n.ends blk\n'
    got = em.resistor_body_currents(spice, em.parse_device_ratings(DEVICES), {}, [], transient=False,
                                    saved={'xb': current})
    assert got[0]['status'] == status, got
    assert got[0]['limit_mA'] == pytest.approx(0.6 if model == 'rhigh' else 1.2)


def test_b_rating_row_of_a_multiword_section_is_not_given_to_the_previous_device():
    text = DEVICES + '2.10 Some Diode\nMax. Current Density         IMDIODE      mA/μm      9.0     11 years @105°C\n'
    assert em.parse_device_ratings(text)['rhigh']['value'] == '0.6'


# (h) a case with no wire segment, only a saved body, must not PASS ---------------------------

def test_h_no_wire_segment_with_a_passing_body_is_not_pass(measured_case):
    project, setting = op_with_body(measured_case, 'Xr1 a b b rppd w=0.5u l=2u', {VEC: 1e-5})
    _, _, paths = measured_case
    raw = Path(setting['spice'])
    raw.write_text(raw.read_text().replace('R0 a b 1.0005\n', ''))
    geo = paths['geometry'].read_text().splitlines()
    paths['geometry'].write_text(geo[0] + '\n')
    paths['currents'].write_text('')
    assert not_pass(lambda: grade_b(project, setting))


# (e) F1: the PV record must be this block's own PASS row ---------------------------------------

def narrow_case(measured_case):
    project, setting, paths = measured_case
    rows = paths['geometry'].read_text().splitlines()
    row = json.loads(rows[1])
    row['width_grid'] = 20
    row['width_um'] = 20 * json.loads(rows[0])['scale_um']
    paths['geometry'].write_text(rows[0] + '\n' + json.dumps(row) + '\n')
    mapping = json.loads(paths['currents'].read_text())
    mapping.update(row)
    paths['currents'].write_text(json.dumps(mapping) + '\n')
    return project, setting


def step_result(steps, metrics_block='unit', status='PASS'):
    native = {'block': metrics_block, 'engines': {'KLayout.DRC': {'judge': 'PASS',
                                                                 'metric': {'status': 'MEASURED', 'value': 0}}}}
    return {'name': 'analog_block_physical_verification', 'status': status, 'native_steps': steps,
            'native_metrics': {'unit': {'drc': {'executed': True, 'verdict': 'PASS', 'returncode': 0,
                                                'native': native}}}}


@pytest.mark.parametrize('label,doc', [
    ('other block step only', step_result([{'name': 'A12.other', 'status': 'PASS'}])),
    ('drc record of another block', step_result([{'name': 'A12.unit', 'status': 'PASS'}], metrics_block='other')),
    ('two steps for the block, one FAIL', step_result([{'name': 'A6.unit', 'status': 'PASS'},
                                                        {'name': 'A12.unit', 'status': 'FAIL'}])),
    ('block step NOT_MEASURED', step_result([{'name': 'A12.unit', 'status': 'NOT_MEASURED'}])),
    ('bare result PASS without a drc record', {'status': 'PASS', 'metrics': {}}),
    ('bare result FAIL', {'status': 'FAIL', 'metrics': {'drc': {'native': {'block': 'unit'}}}}),
])
def test_e_narrow_tile_bound_needs_this_blocks_own_pass(measured_case, label, doc):
    project, setting = narrow_case(measured_case)
    setting['pv_receipt'] = str(put(project / 'steps/analog_block_physical_verification/result.json', doc))
    result, _ = grade(project, setting)
    assert result['status'] == 'NOT_MEASURED' and result['native_drc_bound_partitions'] == 0, (label, result)




@pytest.mark.parametrize('rating', [
    'missing', 'empty', 'duplicate', 'duplicate_nan', 'duplicate_truncated', 'duplicate_label_only',
])
@pytest.mark.parametrize('wire_voltage,status', [(0.0001, 'NOT_MEASURED'), (0.001, 'FAIL')])
def test_selected_body_model_requires_an_unambiguous_rating(measured_case, rating, wire_voltage, status):
    project, setting = op_with_body(measured_case, 'XR1 a b b rppd w=0.5u', {VEC: 0.0001})
    paths = measured_case[2]
    if wire_voltage != 0.0001:
        mapping = json.loads(paths['currents'].read_text())
        mapping.update(voltage_v=[wire_voltage, 0], current_a=wire_voltage / 1.0005)
        put(paths['currents'], json.dumps(mapping) + '\n')
        capture = paths['capture']
        capture.write_text(capture.read_text().replace('0.0001', str(wire_voltage), 1))
    rppd_row = next(line for line in DEVICES.splitlines() if 'IMRPPD' in line)
    devices = {
        'missing': '\n'.join(line for line in DEVICES.splitlines() if 'IMRPPD' not in line),
        'empty': '',
        'duplicate': DEVICES + '\n' + DEVICES,
        'duplicate_nan': DEVICES.replace(rppd_row, rppd_row + '\n' + rppd_row.replace('1.2', 'NaN')),
        'duplicate_truncated': DEVICES.replace(rppd_row, rppd_row + '\nMax. Current Density IMRPPD'),
        'duplicate_label_only': DEVICES.replace(rppd_row, rppd_row + '\nMax. Current Density'),
    }[rating]
    aliases, known = em.material_map(TECH)
    result, _ = em.grade_case(project, setting, em.parse_process_limits(TABLE), aliases, known,
                              block='unit', rating_context=em.process_rating_context(TABLE),
                              device_ratings=em.parse_device_ratings(devices))
    assert result['status'] == status
    body, = result['resistor_body_results']
    assert body['status'] == 'NOT_MEASURED'
    assert 'current_mA' not in body


@pytest.mark.parametrize('damage', ['nonfinite', 'duplicate'])
def test_unusable_optional_op_vector_preserves_wire_violation(measured_case, damage):
    project, setting, paths = measured_case
    mapping = json.loads(paths['currents'].read_text())
    mapping.update(voltage_v=[0.001, 0], current_a=0.001 / 1.0005)
    put(paths['currents'], json.dumps(mapping) + '\n')
    extra = {VEC: float('nan')} if damage == 'nonfinite' else {VEC: 0.0, VEC.upper(): 0.0007}
    op_with_body(measured_case, 'XR1 a b b rppd w=0.5u', extra)
    capture = paths['capture']
    capture.write_text(capture.read_text().replace('0.0001', '0.001'))
    result = grade_b(project, setting)
    assert result['status'] == 'FAIL'
    assert len(result['violations']) == 1
    body, = result['resistor_body_results']
    assert body['status'] == 'NOT_MEASURED'
    assert 'current_mA' not in body


def test_nonfinite_transient_body_current_preserves_other_body_violation(tmp_path):
    one, two = VEC, VEC.replace('xr1', 'xr2')
    capture = tmp_path / 'tran.raw'
    data = np.array([[0, 0.0007, 0.], [1, 0.0007, np.nan], [2, 0.0007, 0.]], dtype='<f8')
    capture.write_bytes(('Plotname: Transient Analysis\nFlags: real\nNo. Variables: 3\n'
                         'No. Points: 3\nVariables:\n0 time time\n'
                         f'1 {one} current\n2 {two} current\nBinary:\n').encode() + data.tobytes())
    native = em.NativeRaw(capture, optional_vectors={one, two})
    windows = [(0, 2), (0, 1), (1, 2)]
    stats = em.window_statistics_many(native, windows, [(one, '0', 1), (two, '0', 1)])
    assert all(window[0]['avg'] == pytest.approx(0.0007) and window[1] is None for window in stats)
    results = em.resistor_body_currents('XR1 a b b rppd w=0.5u\nXR2 c d d rppd w=0.5u\n',
                                       em.parse_device_ratings(DEVICES), {}, [], transient=True,
                                       saved={'xr1': [window[0] for window in stats], 'xr2': None})
    assert [body['status'] for body in results] == ['FAIL', 'NOT_MEASURED']


@pytest.mark.parametrize('wire_voltage,status', [(0.0001, 'NOT_MEASURED'), (0.001, 'FAIL')])
def test_model_with_two_body_elements_keeps_case_incomplete_or_failing(
        measured_case, wire_voltage, status):
    project, setting, paths = measured_case
    op_with_body(measured_case, 'XR1 a b b twobody w=0.5u', {})
    if wire_voltage != 0.0001:
        mapping = json.loads(paths['currents'].read_text())
        mapping.update(voltage_v=[wire_voltage, 0], current_a=wire_voltage / 1.0005)
        put(paths['currents'], json.dumps(mapping) + '\n')
        capture = paths['capture']
        capture.write_text(capture.read_text().replace('0.0001', str(wire_voltage)))
    result = grade_b(project, setting)
    assert result['status'] == status
    body, = result['resistor_body_results']
    assert body['status'] == 'NOT_MEASURED'
    assert 'current_mA' not in body


@pytest.mark.parametrize('damage', ['duplicate', 'truncated', 'truncated_include', 'missing_include_file'])
@pytest.mark.parametrize('wire_voltage,status', [(0.0001, 'NOT_MEASURED'), (0.001, 'FAIL')])
def test_unusable_selected_model_keeps_case_incomplete_or_failing(
        measured_case, damage, wire_voltage, status):
    project, setting, paths = measured_case
    op_with_body(measured_case, 'XR1 a b b rppd w=0.5u', {VEC: 0.0001})
    library = project / 'models/resistors_mod.lib'
    original = library.read_text()
    definition = original.split('.ends rppd', 1)[0]
    if damage == 'duplicate':
        library.write_text(original + definition + '.ends rppd\n')
    elif damage == 'truncated':
        library.write_text(definition)
    elif damage == 'truncated_include':
        library.write_text(definition + '.include\n.ends rppd\n')
    else:
        library.write_text(definition + '.include missing.sp\n.ends rppd\n')
    if wire_voltage != 0.0001:
        mapping = json.loads(paths['currents'].read_text())
        mapping.update(voltage_v=[wire_voltage, 0], current_a=wire_voltage / 1.0005)
        put(paths['currents'], json.dumps(mapping) + '\n')
        capture = paths['capture']
        capture.write_text(capture.read_text().replace('0.0001', str(wire_voltage), 1))
    result = grade_b(project, setting)
    assert result['status'] == status
    body, = result['resistor_body_results']
    assert body['status'] == 'NOT_MEASURED'
    assert 'current_mA' not in body


@pytest.mark.parametrize("damage", ["unlisted", "missing", "empty", "truncated", "duplicate", "nan", "foreign"])
@pytest.mark.parametrize("analysis", ["OP", "TRAN"])
@pytest.mark.parametrize("current", [0.0001, 0.0007])
def test_damaged_wire_mapping_does_not_erase_saved_body_fail(measured_case, analysis, damage, current):
    if analysis == "OP":
        project, setting = op_with_body(measured_case, "XR1 a b b rppd w=0.5u", {VEC: current})
    else:
        project, setting = tran_with_body(measured_case, [(t, current) for t in (0, 0.1, 1, 2)])
    overload = current == 0.0007
    assert grade_b(project, setting)["status"] == ("FAIL" if overload else "PASS")
    paths = measured_case[2]
    currents = paths["currents"]
    native = currents.read_text()
    if damage == "unlisted":
        record = json.loads(paths["receipt"].read_text())
        record["outputs"].remove(str(currents))
        put(paths["receipt"], record)
    elif damage == "missing":
        currents.rename(currents.with_suffix(".retained"))
    elif damage in ("nan", "foreign"):
        mapping = json.loads(native)
        if damage == "foreign":
            mapping["spice_resistor"] = "r_other"
        elif analysis == "OP":
            mapping["current_a"] = float("nan")
        else:
            mapping["current_statistics_a"]["avg"] = float("nan")
        put(currents, json.dumps(mapping) + "\n")
    else:
        currents.write_text({"empty": "", "truncated": native[:len(native) // 2],
                             "duplicate": native + native}[damage])

    if not overload:
        assert not_pass(lambda: grade_b(project, setting))
        return
    result = grade_b(project, setting)
    assert result["status"] == "FAIL"
    assert result["measurement_status"] == "NOT_MEASURED"
    body, = result["resistor_body_results"]
    assert body["status"] == "FAIL"
    assert body["limit_mA"] == 0.6
    assert body["current_mA"] == pytest.approx(0.7)
