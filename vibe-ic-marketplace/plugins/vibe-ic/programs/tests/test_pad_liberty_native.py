from pathlib import Path

import io_pad_chip_top_gen as pads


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
