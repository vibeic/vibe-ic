import json
import shutil
import subprocess

import pytest

from psm_native_pg_characterization import characterize


def native_resistors(tmp_path, *, replay=False):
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

    if replay:
        from psm_pg_current import characterize_currents
        cells.write_text(".subckt CELL P1 P2 G A\nB1 P1 G I=v(P1,G)/(1000*(1+v(A)))\nR2 P2 G 2000\n.ends\n")
        terminals = native / "terminals.tsv"
        terminals.write_text(terminals.read_text() + "unit\tCELL\tA\tSIGNAL\tunused\n")
        library.write_text(library.read_text().replace("cell(CELL) {", "input_threshold_pct_rise:50; input_threshold_pct_fall:50; slew_lower_threshold_pct_rise:20; slew_upper_threshold_pct_rise:80; slew_lower_threshold_pct_fall:20; slew_upper_threshold_pct_fall:80; cell(CELL) {pin(A) {direction:input;related_power_pin:P1;}"))
        waveform.write_text(waveform.read_text().replace("#10", "#5000\n1!\n#10000"))
        (native / "pin-conditions.tsv").write_text("unit/A\t2e-12\t2e-12\t0\t0\n")
        if replay == "loaded":
            cells.write_text(".subckt CELL P1 P2 G A Q\nR2 P2 G 2000\nBinv INV G V=v(P1,G)-v(A,G)\nS1 P1 Q A G SW\nS2 Q G INV G SW\nCself Q G 1p\n.model SW SW(Ron=10 Roff=1e12 Vt=0.9 Vh=0)\n.ends\n")
            library.write_text(library.read_text().replace("cell(CELL) {", "cell(CELL) {pin(Q) {direction:output;related_power_pin:P1;capacitance:1;}"))
            terminals.write_text(terminals.read_text() + "unit\tCELL\tQ\tSIGNAL\tout\n")
            with (native / "pin-conditions.tsv").open('a') as stream:
                stream.write("unit/Q\t0\t0\t2e-12\t1e-12\n")
        output.mkdir()
        return characterize_currents(native, {"unit": {"library": str(library)}},
            {"vcd": str(waveform), "scope": "unit/dut"}, {"duration_s": "1e-8", "windows": 10},
            ["core", "io", "ground"], output, 1.8, run)
    return characterize(native, library, {"vcd": str(waveform), "scope": "unit/dut"},
                          "unit", output, run)


@pytest.mark.skipif(not shutil.which("ngspice"), reason="native ngspice required")
def test_independent_supply_source_currents_are_not_a_total_power_split(tmp_path):
    result = native_resistors(tmp_path)
    pins = {row["pin"]: row for row in result["supplies"]}
    assert pins["P1"]["current_into_cell_a"] == pytest.approx(1.8 / 1000)
    assert pins["P2"]["current_into_cell_a"] == pytest.approx(3.3 / 2000)
    assert pins["G"]["current_into_cell_a"] == pytest.approx(-1.8 / 1000 - 3.3 / 2000)
    assert pins["P1"]["power_into_cell_w"] == pytest.approx(1.8 ** 2 / 1000)
    assert pins["P2"]["power_into_cell_w"] == pytest.approx(3.3 ** 2 / 2000)


@pytest.mark.skipif(not shutil.which("ngspice"), reason="native ngspice required")
def test_native_activity_replay_maps_pin_charge_to_distinct_grid_files(tmp_path):
    from pathlib import Path
    files = native_resistors(tmp_path, replay=True)
    def windows(net):
        return [list(map(float, row.split()[1:])) for row in Path(files[net]['current']).read_text().splitlines()]
    core, io, ground = [windows(net) for net in ('core', 'io', 'ground')]
    assert len(core) == len(io) == len(ground) == 10
    assert core[1][2] == pytest.approx(1.8 / 1000, rel=1e-3)
    assert core[-2][2] == pytest.approx(1.8 / 2800, rel=1e-3)
    assert io[-2][2] == pytest.approx(3.3 / 2000, rel=1e-3)
    assert ground[-2][2] == pytest.approx(core[-2][2] + io[-2][2], rel=1e-3)
    assert core[0][0] == 0 and core[-1][1] == pytest.approx(1e-8)


@pytest.mark.skipif(not shutil.which("ngspice"), reason="native ngspice required")
def test_native_replay_charges_external_load_without_duplicating_intrinsic_capacitance(tmp_path):
    from pathlib import Path
    files = native_resistors(tmp_path, replay="loaded")
    windows = [list(map(float, row.split()[1:])) for row in Path(files['core']['current']).read_text().splitlines()]
    charge = sum((end - begin) * current for begin, end, current in windows)
    assert charge == pytest.approx(2e-12 * 1.8, rel=1e-3)
