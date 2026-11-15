from pathlib import Path

import pytest

import io_pad_chip_top_gen as pads
from programs.tests._native_liberty_fixture import library


def test_pad_roles_use_physical_pin_not_nested_test_cell(tmp_path: Path):
    library = tmp_path / 'pads.lib'
    library.write_text('''library (pads) {
  cell (pad) {
    pin (PAD) {
      direction : inout;
      is_pad : true;
    }
    pin (CORE) {
      direction : output;
      function : "PAD";
      related_power_pin : VPWR;
    }
    test_cell () {
      pin (CORE) {
        direction : output;
      }
    }
  }
}
''')
    cells, conflicts = pads.merge_liberty_pad_cells([library])
    assert conflicts == {}
    assert cells['pad']['CORE']['related_power_pin'] == 'VPWR'
    assert cells['pad']['CORE']['function'] == 'PAD'
    faces = pads.PR.pad_cell_faces(cells['pad'], 'input', core_power_pins=['VPWR'])
    assert faces.refused == ''
    assert (faces.terminal, faces.core_pin) == ('PAD', 'CORE')


@pytest.mark.parametrize('time_unit,cap_unit', [('badns', 'pf'), ('1ns', 'banana')])
def test_timing_model_rejects_unusable_units(tmp_path: Path, time_unit, cap_unit):
    path = tmp_path / 'pads.lib'
    path.write_text(f'''library (pads) {{
  time_unit : "{time_unit}";
  capacitive_load_unit (1, {cap_unit});
  cell (pad) {{ }}
}}''')
    with pytest.raises(pads.Refusal) as error:
        pads._timing_model_record(path, tmp_path)
    assert error.value.rule == 'IO_TIMING_MODEL_UNIT_UNDECLARED'


@pytest.mark.parametrize('declarations,expected,basis', [
    ('nom_voltage : broken;', None, None),
    ('voltage_map(VDD, broken); nom_voltage : 1.8;', 1.8, 'nom_voltage'),
    ('voltage_map(VDD, 2.5); nom_voltage : broken;', 2.5, 'voltage_map(VDD)'),
])
def test_core_voltage_keeps_unusable_number_fallback(declarations, expected, basis):
    voltage, reason = pads.core_rail_voltage(library('library(core) {\n' + declarations.replace('; ', ';\n') + '\n}'), 'VDD')
    assert voltage == expected
    if basis is not None:
        assert reason == basis
    else:
        assert 'states no nom_voltage' in reason
