"""Native SS declarations and the existing Liberty-grid APIs use one meaning."""
from pathlib import Path
import json
import re
from types import SimpleNamespace

import pytest

import _plugin_tree  # noqa: F401
import spice_correlation_check as SCC
import path_spice_tool as PST
from programs.tests._native_liberty_fixture import library as native_library


FIXTURE = Path(__file__).parent / 'fixtures/step76_quoted_liberty/sky130_fd_sc_hd__buf_2__ss_100C_1v60.lib'
CELL = 'sky130_fd_sc_hd__buf_2'
FIELDS = ('cell', 'input_pin', 'output_pin', 'direction', 'timing_sense')
FORMATS = [tuple([value] * len(FIELDS)) for value in (False, True)]
FORMATS += [tuple(other if i == index else value for i in range(len(FIELDS)))
            for value, other in ((False, True), (True, False))
            for index in range(len(FIELDS))]


def liberty(*, quoted=(True,) * 5, binding=None):
    text = FIXTURE.read_text()
    if binding is not None:
        text = text.replace('pin ("A") {', 'pin ("A") {\n'
                            f' driver_waveform_rise : {binding};\n'
                            f' driver_waveform_fall : {binding};')
    for field, quote in zip(FIELDS, quoted):
        if quote:
            continue
        if field == 'cell':
            text = text.replace(f'cell ("{CELL}")', f'cell ({CELL})')
        elif field in ('input_pin', 'output_pin'):
            pin = 'A' if field == 'input_pin' else 'X'
            text = text.replace(f'pin ("{pin}")', f'pin ({pin})')
        else:
            text = re.sub(r'\b' + field + r'\s*:\s*"(\w+)";',
                          lambda match: f'{field} : {match[1]};', text)
    return text


def stage(edge='rise'):
    # The four literal selected-SS samples surrounding this midpoint.
    corners = ([.3310327, .5568049, .4888566, .7143833] if edge == 'rise'
               else [.3677327, .5037561, .5602953, .6958281])
    return {'inst': 'own_buf', 'cell': CELL, 'toggle_pin': 'A', 'out_pin': 'X',
            'input_transition': edge, 'transition': edge, 'side_inputs': {},
            'input_slew_ns': (.223607 + .629961) / 2,
            'sta_load_pf': (.0183012 + .0607646) / 2,
            'lookup_input_slew_ns': (.223607 + .629961) / 2,
            'lookup_cap_pf': (.0183012 + .0607646) / 2,
            'sta_delay_ns': sum(corners) / 4}, corners


@pytest.mark.parametrize('quoted', FORMATS,
                         ids=lambda values: '-'.join(name for name, yes in zip(FIELDS, values) if yes) or 'bare')
@pytest.mark.parametrize('edge', ['rise', 'fall'])
def test_ss_quoted_and_independently_bare_declarations_are_equivalent(quoted, edge):
    actual, corners = stage(edge)
    text = liberty(quoted=quoted, binding='"ramp"')
    derived = SCC.derive_liberty_path_tolerance([native_library(text)], [actual], actual['sta_delay_ns'])
    assert derived is not None
    assert derived == SCC.derive_liberty_path_tolerance(
        [native_library(liberty(quoted=(False,) * 5, binding='"ramp"'))], [actual], actual['sta_delay_ns'])
    uncertainty = (max(corners) - min(corners)) / 2
    assert derived['uncertainty_ns'] == pytest.approx(uncertainty)
    assert derived['tolerance_pct'] == pytest.approx(100 * uncertainty / actual['sta_delay_ns'])
    cell = next(cell for cell in native_library(text).children if cell.id == 'cell'
                and cell.args[0].strip().strip('"') == CELL)
    assert SCC.cell_interface(cell) == (['A'], ['X'])
    grid = SCC.native_reference_grid(native_library(text), actual, SCC.correlation_conditions(native_library(text)))
    assert grid == SCC.native_reference_grid(
        native_library(liberty(quoted=(False,) * 5, binding='"ramp"')), actual, SCC.correlation_conditions(native_library(text)))
    assert grid['driver_waveform'] == 'ramp'
    assert [point['weight'] for point in grid['points']] == pytest.approx([.25] * 4)
    assert [point['liberty_grid_delay_ns'] for point in grid['points']] == pytest.approx(corners)


@pytest.mark.parametrize('edge', ['rise', 'fall'])
@pytest.mark.parametrize('quoted', [False, True], ids=['bare', 'untouched-native'])
def test_ss_selects_native_default_without_inventing_a_pin_binding(edge, quoted):
    text = liberty(quoted=(quoted,) * 5)
    actual, _ = stage(edge)
    assert SCC.derive_liberty_path_tolerance([native_library(text)], [actual], actual['sta_delay_ns']) is not None
    grid = SCC.native_reference_grid(native_library(text), actual, SCC.correlation_conditions(native_library(text)))
    assert grid['driver_waveform'] is None
    assert grid['liberty_interpolated_ns'] == pytest.approx(actual['sta_delay_ns'])


@pytest.mark.parametrize('declaration', [f'cell ("{CELL})', f'cell ({CELL}")',
                                         f'cell ("{CELL}_extra")', f'cell ({CELL}_extra)'])
def test_cell_names_require_a_balanced_exact_token(declaration):
    text = FIXTURE.read_text().replace(f'cell ("{CELL}")', declaration)
    actual, _ = stage()
    if declaration in (f'cell ("{CELL})', f'cell ({CELL}")'):
        with pytest.raises(RuntimeError, match='Syntax error'):
            native_library(text)
        return
    assert not any(cell.id == 'cell' and cell.args[0].strip().strip('"') == CELL
                   for cell in native_library(text).children)
    assert SCC.derive_liberty_path_tolerance([native_library(text)], [actual], actual['sta_delay_ns']) is None


@pytest.mark.parametrize('damage', ['pin', 'direction', 'sense', 'table',
                                  'unresolved-waveform', 'malformed-waveform'])
def test_unresolved_or_malformed_reference_facts_stay_unmeasured(damage, tmp_path):
    text = liberty(binding='"ramp"')
    if damage == 'pin':
        text = text.replace('pin ("X")', 'pin ("X)')
    elif damage == 'direction':
        text = text.replace('direction : "output";', 'direction : "output;')
    elif damage == 'sense':
        text = text.replace('timing_sense : "positive_unate";', 'timing_sense : "positive_unate;')
    elif damage == 'table':
        text = text.replace('cell_rise (', 'missing_delay (')
    elif damage == 'unresolved-waveform':
        text = text.replace('driver_waveform_rise : "ramp";',
                            'driver_waveform_rise : "absent";')
    else:
        text = text.replace('driver_waveform_rise : "ramp";',
                            'driver_waveform_rise : "ramp;', 1)
    actual, _ = stage()
    calls = []
    if damage in ('pin', 'direction', 'sense', 'malformed-waveform'):
        with pytest.raises(RuntimeError, match='Syntax error'):
            native_library(text)
        assert calls == []
        return
    library = native_library(text)
    result = SCC.measure_pdk_characterisation('', {0: {'library': library, 'identity': {}}}, {}, [],
        [actual], tmp_path, SCC.correlation_conditions(library),
        reference_runner=lambda *args: calls.append(args))
    assert result['complete'] is False
    assert result['reference_cell_ns'] is None
    assert result['incomplete']
    assert calls == []


def test_double_waveform_quote_corruption_cannot_produce_a_reference(tmp_path):
    text = liberty(binding='"ramp"').replace(
        'driver_waveform_rise : "ramp";', 'driver_waveform_rise : "ramp;')
    library = native_library(text)
    actual, _ = stage()
    calls = []

    result = SCC.measure_pdk_characterisation('', {0: {'library': library, 'identity': {}}}, {}, [],
        [actual], tmp_path, SCC.correlation_conditions(library),
        reference_runner=lambda *args: calls.append(args))

    assert result['complete'] is False
    assert result['reference_cell_ns'] is None
    assert result['incomplete']
    assert calls == []


def test_native_default_runner_needs_no_global_normalized_waveform(tmp_path, monkeypatch):
    text = FIXTURE.read_text()
    start = text.index('    normalized_driver_waveform (')
    end = text.index('    library_features(', start)
    text = text[:start] + text[end:]
    own_lib = tmp_path / 'own_no_ndw.lib'
    own_lib.write_text(text)
    source = {'library': native_library(text), 'path': str(own_lib)}
    actual, _ = stage()
    request = {**actual, 'identity': {}, 'grid_input_slew_ns': actual['input_slew_ns'],
               'grid_output_load_pf': actual['sta_load_pf']}
    arm = {'clock_periods_ns': [25.9], 'cells': {'path': str(tmp_path / 'cells.spice')},
           'models': {'path': str(tmp_path / 'models_ngspice.sp')},
           'power': 'VPWR', 'ground': 'VGND', 'simulator': 'ngspice',
           'image': 'own-stopped-fixture', 'project': tmp_path, 'mounts': []}
    calls = []
    def stopped(*args):
        calls.append(args[3][0])
        return SimpleNamespace(returncode=1, stdout='OWN_FIXTURE transport stopped', stderr='')
    monkeypatch.setattr(PST, '_docker', stopped)
    result = PST._native_grid_reference(arm, tmp_path / 'reference', source, request)
    assert result['status'] == 'NOT_MEASURED'
    assert calls == ['sta']


@pytest.mark.parametrize('damage', ['pin', 'direction', 'sense', 'malformed-waveform'])
def test_native_syntax_rejection_keeps_public_correlation_unmeasured(damage, tmp_path, monkeypatch):
    text = liberty(binding='"ramp"')
    broken = {
        'pin': ('pin ("X")', 'pin ("X)'),
        'direction': ('direction : "output";', 'direction : "output;'),
        'sense': ('timing_sense : "positive_unate";', 'timing_sense : "positive_unate;'),
        'malformed-waveform': ('driver_waveform_rise : "ramp";', 'driver_waveform_rise : "ramp;'),
    }
    text = text.replace(*broken[damage], 1 if damage == 'malformed-waveform' else -1)
    path = tmp_path / 'malformed.lib'
    path.write_text(text)
    folder = tmp_path / 'timing'
    folder.mkdir()
    (folder / 'config.json').write_text(json.dumps({
        'PDK': 'fixture', 'DESIGN_NAME': 'fixture', 'VDD_PIN': 'VPWR', 'GND_PIN': 'VGND'}))
    import librelane_contract as contract
    monkeypatch.setattr(contract, 'resolve_image', lambda project: 'fixture-image')
    monkeypatch.setattr(contract, 'pdk_root_resolution', lambda *args, **kwargs: {'path': str(tmp_path)})
    monkeypatch.setattr(PST, 'native_sta_folder', lambda *args: folder)
    monkeypatch.setattr(PST, 'post_pnr_timing_inputs', lambda *args: {'liberties': [str(path)]})
    calls = []
    monkeypatch.setattr(PST, '_docker', lambda *args, **kwargs: calls.append(args))
    monkeypatch.setattr(PST, 'run_current_step30', lambda *args, **kwargs: PST.prepare_arm(
        tmp_path, 'fixture-image', folder / 'state_out.json', 'fixture',
        pdk_root=tmp_path, pdk='fixture', out_dir=tmp_path / 'native'))
    result = SCC.run_installed_pdk_path_correlation(tmp_path, str(path), sta_step_dir=folder)
    assert result['measurement'] == 'NOT_MEASURED'
    assert result['status'] == 'ERROR'
    assert 'Syntax error' in result['reason']
    assert calls == []
    report = json.loads((tmp_path / 'reports/phase3/spice_correlation.json').read_text())
    assert report['verdict'] == 'NOT_MEASURED'
    assert report['correlation_ran'] is False
