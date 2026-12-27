import json
from types import SimpleNamespace

import pytest

pytest.importorskip('librelane')
from librelane.state import DesignFormat
from librelane.steps import StepError, StepException

import flow_engine as engine
import flow_ic_checks as checks
import latchup_esd_spacing_check as geometry


def test_geometry_reads_actual_lef_classes_without_receipts(tmp_path):
    lef = tmp_path / 'cells.lef'
    lef.write_text('VERSION 5.8 ;\nUNITS DATABASE MICRONS 1000 ; END UNITS\n'
                   'MACRO logic\n CLASS CORE ;\n SIZE 4 BY 4 ;\nEND logic\nEND LIBRARY\n')
    (tmp_path / 'config.json').write_text(json.dumps({'CELL_LEFS': [str(lef)]}))
    context = geometry.current_lef_context(tmp_path, tmp_path, tmp_path / 'unit.def')
    assert geometry._checked_lef_roles(context, tmp_path / 'unit.def')['logic'] == 'CORE'
    lef.write_text(lef.read_text().replace('CLASS CORE', 'CLASS PAD'))
    assert geometry._checked_lef_roles(context, tmp_path / 'unit.def')['logic'] == 'PAD'


def test_geometry_uses_native_default_core_class(tmp_path):
    lef = tmp_path / 'cells.lef'
    lef.write_text('VERSION 5.8 ;\nUNITS DATABASE MICRONS 1000 ; END UNITS\n'
                   'MACRO logic\n SIZE 4 BY 4 ;\nEND logic\nEND LIBRARY\n')
    (tmp_path / 'config.json').write_text(json.dumps({'CELL_LEFS': [str(lef)]}))
    context = geometry.current_lef_context(tmp_path, tmp_path, tmp_path / 'unit.def')
    assert geometry._checked_lef_roles(context, tmp_path / 'unit.def')['logic'] == 'CORE'


@pytest.mark.parametrize('change', ['none', 'no_taps', 'unknown_class'])
def test_native_perc_reads_supplied_lefs_and_keeps_geometry_verdicts(tmp_path, change):
    lef = tmp_path / 'cells.lef'
    lef.write_text('VERSION 5.8 ;\nUNITS DATABASE MICRONS 1000 ; END UNITS\n'
                   'MACRO logic\n CLASS CORE ;\n SIZE 4 BY 4 ;\nEND logic\n'
                   'MACRO well_tie\n CLASS CORE WELLTAP ;\n SIZE 4 BY 4 ;\nEND well_tie\n'
                   'END LIBRARY\n')
    if change == 'unknown_class':
        lef.write_text(lef.read_text().replace(
            'MACRO logic\n CLASS CORE ;\n SIZE 4 BY 4 ;\nEND logic\n', ''))
    rows = [f'- logic_{i} logic + PLACED ( {(i % 20) * 4000} {(i // 20) * 4000} ) N ;'
            for i in range(100)]
    if change != 'no_taps':
        rows += [row.replace('- logic_', '- tie_').replace(' logic +', ' well_tie +')
                 for row in list(rows)]
    physical = tmp_path / 'current.def'
    physical.write_text('VERSION 5.8 ;\nDESIGN unit ;\nUNITS DISTANCE MICRONS 1000 ;\n'
        f'DIEAREA ( 0 0 ) ( 250000 250000 ) ;\nCOMPONENTS {len(rows)} ;\n'
        + '\n'.join(rows) + '\nEND COMPONENTS\nEND DESIGN\n')
    step = SimpleNamespace(config={'CELL_LEFS': [str(lef)], 'WELLTAP_CELL': 'well_tie',
                                   'FP_TAPCELL_DIST': 30}, step_dir=tmp_path)
    row = next(row for row in engine.read_json(engine.TABLE)['steps']
               if row['name'] == 'final_perc_esd_and_latch_up')
    tool = engine.choose_tool(row['tool'], {'ic': True, 'analog_physical': False, 'digital_physical': True, 'parent_checks_pad_esd': False})
    assert 'VibeIC.ElectricalRules' in tool['steps']
    assert 'VibeIC.PercGeometry' in tool['steps']
    if change == 'no_taps':
        with pytest.raises(StepError, match='conclusive'):
            checks.PercGeometry.run(step, {DesignFormat.DEF: str(physical)})
        assert json.loads((tmp_path / 'perc_geometry.json').read_text())['any_conclusive_gap']
    elif change == 'unknown_class':
        with pytest.raises(StepException, match='NOT_MEASURED'):
            checks.PercGeometry.run(step, {DesignFormat.DEF: str(physical)})
    else:
        _, metrics = checks.PercGeometry.run(step, {DesignFormat.DEF: str(physical)})
        assert metrics['perc_conclusive_geometry_gaps'] == 0
        assert metrics['perc_tap_count'] == 100
        assert metrics['perc_logic_count'] == 100
        assert 'final_perc_latchup_errors' not in metrics
        report = json.loads((tmp_path / 'perc_geometry.json').read_text())
        assert report['spacing']['status'] == 'SPACING_OK_NECESSARY_NOT_SUFFICIENT'
        assert report['foundry_data_residual']


def test_omitted_macro_class_uses_core_for_native_perc(tmp_path):
    lef = tmp_path / 'cell.lef'
    lef.write_text('VERSION 5.8 ;\nUNITS DATABASE MICRONS 1000 ; END UNITS\n'
                   'MACRO logic\n SIZE 4 BY 4 ;\nEND logic\nEND LIBRARY\n')
    rows = [f'- logic_{i} logic + PLACED ( {(i % 20) * 4000} {(i // 20) * 4000} ) N ;'
            for i in range(100)]
    physical = tmp_path / 'current.def'
    physical.write_text('VERSION 5.8 ;\nDESIGN unit ;\nUNITS DISTANCE MICRONS 1000 ;\n'
        'DIEAREA ( 0 0 ) ( 250000 250000 ) ;\nCOMPONENTS 100 ;\n'
        + '\n'.join(rows) + '\nEND COMPONENTS\nEND DESIGN\n')
    step = SimpleNamespace(config={'CELL_LEFS': [str(lef)], 'WELLTAP_CELL': 'well_tie',
                                   'FP_TAPCELL_DIST': 30}, step_dir=tmp_path)
    with pytest.raises(StepError, match='conclusive'):
        checks.PercGeometry.run(step, {DesignFormat.DEF: str(physical)})


@pytest.mark.parametrize(('classes', 'reason'), [
    (['BLOCK'], 'MACRO_INTERNAL_TAP_SPACING_UNMEASURED'),
    (['BLOCK', 'CORE'], 'LEF_CLASS_UNDETERMINED'),
    (['BLOCK BLACKBOX'], 'LEF_CLASS_UNDETERMINED'),
    (['BLOCK SOFT'], 'LEF_CLASS_UNDETERMINED'),
    (['CORE'], 'LEF_CLASS_UNDETERMINED'),
    (['missing'], 'LEF_UNAVAILABLE'),
    ([], 'LEF_CLASS_UNDETERMINED'),
])
def test_native_perc_scopes_configured_macro_lefs(tmp_path, classes, reason):
    lefs = []
    for index, cls in enumerate(classes):
        lef = tmp_path / f'macro_{index}.lef'
        if cls != 'missing':
            lef.write_text(f'VERSION 5.8 ;\nMACRO hard_ip\n CLASS {cls} ;\n'
                           ' SIZE 20 BY 20 ;\nEND hard_ip\nEND LIBRARY\n')
        lefs.append(str(lef))
    # Production LibreLane supplies typed Macro values.
    macros = {'hard_ip': SimpleNamespace(lef=lefs)} if lefs else {}
    physical = tmp_path / 'current.def'
    physical.write_text('VERSION 5.8 ;\nDESIGN unit ;\nUNITS DISTANCE MICRONS 1000 ;\n'
                        'DIEAREA ( 0 0 ) ( 250000 250000 ) ;\nCOMPONENTS 1 ;\n'
                        '- u_ip hard_ip + FIXED ( 10000 10000 ) N ;\n'
                        'END COMPONENTS\nEND DESIGN\n')
    step = SimpleNamespace(config={'MACROS': macros}, step_dir=tmp_path)
    if classes == ['BLOCK']:
        # The DEF cannot show a macro's own taps; the row's native latch-up rules read them in the GDS.
        metrics = checks.PercGeometry.run(step, {DesignFormat.DEF: str(physical)})[1]
        assert metrics['perc_conclusive_geometry_gaps'] == 0 and metrics['perc_logic_count'] == 0
        assert 'final_perc_latchup_errors' not in metrics
    else:
        with pytest.raises(StepException, match='NOT_MEASURED'):
            checks.PercGeometry.run(step, {DesignFormat.DEF: str(physical)})
    report = json.loads((tmp_path / 'perc_geometry.json').read_text())
    spacing = report['spacing']
    assert spacing['reason'] == reason
    assert not report['any_conclusive_gap']
    if classes == ['missing']:
        assert spacing['status'] == 'INCOMPLETE'
        assert [entry['path'] for entry in spacing['unavailable_macro_lefs']] == lefs
        assert spacing['unknown_masters'] == ['hard_ip']
        return
    assert (spacing['n_std'], spacing['n_tap']) == (0, 0)
    if classes == ['BLOCK']:
        assert spacing['status'] == 'INCOMPLETE'
        assert spacing['lef_noncore_masters'] == ['hard_ip']
        assert spacing['macro_masters'] == ['hard_ip']
        assert 'unknown_masters' not in spacing
    else:
        assert spacing['status'] == 'UNDECIDED'
        assert spacing['unknown_masters'] == ['hard_ip']



def test_native_perc_macro_reason_does_not_defer_unmeasured_core(tmp_path):
    cells = tmp_path / "cells.lef"
    cells.write_text("VERSION 5.8 ;\nMACRO logic\n CLASS CORE ;\n SIZE 4 BY 4 ;\nEND logic\n"
                     "MACRO well_tie\n CLASS CORE WELLTAP ;\n SIZE 4 BY 4 ;\nEND well_tie\nEND LIBRARY\n")
    macro = tmp_path / "macro.lef"
    macro.write_text("VERSION 5.8 ;\nMACRO hard_ip\n CLASS BLOCK ;\n SIZE 20 BY 20 ;\nEND hard_ip\nEND LIBRARY\n")
    physical = tmp_path / "mixed.def"
    physical.write_text("VERSION 5.8 ;\nDESIGN unit ;\nUNITS DISTANCE MICRONS 1000 ;\n"
                        "DIEAREA ( 0 0 ) ( 250000 250000 ) ;\nCOMPONENTS 3 ;\n"
                        "- c0 logic + PLACED ( 110000 10000 ) N ;\n"
                        "- t0 well_tie + PLACED ( 10000 10000 ) N ;\n"
                        "- u_ip hard_ip + FIXED ( 40000 40000 ) N ;\n"
                        "END COMPONENTS\nEND DESIGN\n")
    step = SimpleNamespace(config={"CELL_LEFS": [str(cells)], "WELLTAP_CELL": "well_tie",
                                   "FP_TAPCELL_DIST": 30,
                                   "MACROS": {"hard_ip": SimpleNamespace(lef=[str(macro)])}},
                           step_dir=tmp_path)
    with pytest.raises(StepException, match="NOT_MEASURED"):
        checks.PercGeometry.run(step, {DesignFormat.DEF: str(physical)})
    spacing = json.loads((tmp_path / "perc_geometry.json").read_text())["spacing"]
    assert spacing["reason"] == "MACRO_INTERNAL_TAP_SPACING_UNMEASURED"
    assert spacing["n_std"] == spacing["n_tap"] == 1
    assert spacing["macro_masters"] == ["hard_ip"]


def test_native_perc_keeps_untapped_region_with_missing_macro_lef(tmp_path):
    cells = tmp_path / 'cells.lef'
    cells.write_text('VERSION 5.8 ;\n'
                     'MACRO logic\n CLASS CORE ;\n SIZE 4 BY 4 ;\nEND logic\n'
                     'MACRO well_tie\n CLASS CORE WELLTAP ;\n SIZE 4 BY 4 ;\nEND well_tie\n'
                     'END LIBRARY\n')
    macro = tmp_path / 'ip.lef'
    physical = tmp_path / 'mixed.def'
    logic = ''.join(f'- c{i} logic + PLACED ( 110000 {10000 + i * 1000} ) N ;\n'
                    for i in range(50))
    physical.write_text('VERSION 5.8 ;\nDESIGN unit ;\nUNITS DISTANCE MICRONS 1000 ;\n'
                        'DIEAREA ( 0 0 ) ( 250000 250000 ) ;\nCOMPONENTS 52 ;\n'
                        + logic + '- t0 well_tie + PLACED ( 10000 10000 ) N ;\n'
                        '- u_ip hard_ip + FIXED ( 40000 40000 ) N ;\n'
                        'END COMPONENTS\nEND DESIGN\n')
    step = SimpleNamespace(config={'CELL_LEFS': [str(cells)], 'WELLTAP_CELL': 'well_tie',
                                   'FP_TAPCELL_DIST': 30,
                                   'MACROS': {'hard_ip': {'lef': [str(macro)]}}},
                           step_dir=tmp_path)

    with pytest.raises(StepError, match='conclusive'):
        checks.PercGeometry.run(step, {DesignFormat.DEF: str(physical)})
    report = json.loads((tmp_path / 'perc_geometry.json').read_text())
    spacing = report['spacing']
    assert report['any_conclusive_gap']
    assert (spacing['status'], spacing['reason']) == ('WELLTAP_SPACING_GAP', 'UNTAPPED_REGION')
    assert (spacing['n_std'], spacing['n_tap']) == (50, 1)
    assert [entry['path'] for entry in spacing['unavailable_macro_lefs']] == [str(macro)]
    assert spacing['unknown_masters'] == ['hard_ip']


def test_a_placed_macro_does_not_replace_the_latchup_measurement():
    """With the geometry screen done and no native latch-up count, the row stays unmeasured; a count fails it."""
    row = next(row for row in engine.read_json(engine.TABLE)['steps']
               if row['name'] == 'final_perc_esd_and_latch_up')
    check = [item for item in row['checks'] if item['metric'] == 'final_perc_latchup_errors']
    features = {'physical': True, 'requires_perc': True}
    screen = {'perc_conclusive_geometry_gaps': 0}
    assert engine.measure(check, screen, {}, features)[0]['status'] == 'NOT_MEASURED'
    assert engine.measure(check, {**screen, 'final_perc_latchup_errors': 2}, {}, features)[0]['status'] == 'FAIL'
