import json
import shutil
import subprocess

import pytest

from psm_native_pg_characterization import characterize


@pytest.mark.skipif(not shutil.which("ngspice"), reason="native ngspice required")
def test_independent_supply_source_currents_are_not_a_total_power_split(tmp_path):
    native = tmp_path / "native"
    native.mkdir()
    cells = native / "cells.spice"
    cells.write_text(".subckt CELL P1 P2 G\nR1 P1 G 1000\nR2 P2 G 2000\n.ends\n")
    (native / "models.spice").write_text(".temp 25\n")
    (native / "terminals.tsv").write_text(
        "unit\tCELL\tP1\tPOWER\tcore\nunit\tCELL\tP2\tPOWER\tio\nunit\tCELL\tG\tGROUND\tground\n")
    (native / "config.json").write_text(json.dumps({"CELL_SPICE_MODELS": [str(cells)]}))
    library = tmp_path / "native.lib"
    library.write_text('''library(test) {
voltage_map(P1,1.8); voltage_map(P2,3.3); voltage_map(G,0);
cell(CELL) {
pg_pin(P1) {voltage_name: P1; pg_type: primary_power;}
pg_pin(P2) {voltage_name: P2; pg_type: primary_power;}
pg_pin(G) {voltage_name: G; pg_type: primary_ground;}
}
}''')
    waveform = tmp_path / "activity.vcd"
    waveform.write_text('''$timescale 1ps $end
$scope module unit $end
$scope module dut $end
$var wire 1 ! unused $end
$upscope $end
$upscope $end
$enddefinitions $end
#0
0!
#10
''')
    output = tmp_path / "result"

    def run(command, *, log_to):
        with open(log_to, "w") as log:
            subprocess.run(command, cwd=output, stdout=log, stderr=subprocess.STDOUT, check=True)

    result = characterize(native, library, {"vcd": str(waveform), "scope": "unit/dut"},
                          "unit", output, run)
    pins = {row["pin"]: row for row in result["supplies"]}
    assert pins["P1"]["current_into_cell_a"] == pytest.approx(1.8 / 1000)
    assert pins["P2"]["current_into_cell_a"] == pytest.approx(3.3 / 2000)
    assert pins["G"]["current_into_cell_a"] == pytest.approx(-1.8 / 1000 - 3.3 / 2000)
    assert pins["P1"]["power_into_cell_w"] == pytest.approx(1.8 ** 2 / 1000)
    assert pins["P2"]["power_into_cell_w"] == pytest.approx(3.3 ** 2 / 2000)
