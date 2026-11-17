"""One power script for every arm: step 77's own OpenSTA script, re-run per corner and without activity."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import flow_activity
import flow_power_basis as fpb

CORNERS = ["nom_tt_025C_5v00", "nom_ss_125C_4v50", "max_ff_n40C_5v50"]


@pytest.fixture(autouse=True)
def sdc_reader(monkeypatch):
    monkeypatch.setattr(flow_activity, "_read_sdc",
                        lambda path, env: ["set ::env(_TCL_ENV_IN) " + fpb._word(env),
                                           "set ::env(_SDC_IN) " + fpb._word(path), "read_current_sdc"])


def config():
    return {"DEFAULT_CORNER": CORNERS[0], "STA_CORNERS": CORNERS,
            "LIB": {"*_tt_025C_5v00": ["/pdk/tt.lib"], "*_ss_125C_4v50": ["/pdk/ss.lib"], "*_ff_n40C_5v50": ["/pdk/ff.lib"]},
            "PAD_LIBS": {"*_tt_025C_5v00": ["/pdk/io_tt.lib"], "*_ss_125C_4v50": ["/pdk/io_ss.lib"]}}


def chip_spec(tmp_path):
    spefs = {f"{rc}_*": f"/work/project/rcx/{rc}/chip.{rc}.spef" for rc in ("nom", "min", "max")}
    states = tmp_path / "steps/rcx"
    states.mkdir(parents=True)
    (states / "state_out.json").write_text(json.dumps({"spef": spefs, "nl": "/work/project/chip.nl.v"}))
    corners = {c: {"liberty": fpb.corner_libraries(config(), c), "spef": fpb._by_corner(spefs, c)[0]} for c in CORNERS}
    return {"top": "chip", "netlist": "/work/project/chip.nl.v",
            "sdc": {"file": "/work/project/chip.sdc", "env": "/work/project/fill/_env.tcl"},
            "corners": corners, "nominal": CORNERS[0],
            "activity": {"vcd": "/scratch/runs/r/activity/case.vcd", "scope": "case/dut",
                         "source": {"netlist": "/scratch/runs/r/core.nl.v", "top": "core", "instance": "u_core",
                                    "sdc": {"file": "/scratch/runs/r/base.sdc", "env": "/scratch/runs/r/_env.tcl"}}}}


def test_step77_script_round_trips_and_keeps_its_corner_mapping(tmp_path):
    spec = chip_spec(tmp_path)
    tcl = tmp_path / "power.tcl"
    tcl.write_text(fpb.script(spec, CORNERS[0]))
    parsed = fpb.from_step77(tcl, config(), tmp_path / "steps")
    assert fpb.script(parsed, CORNERS[0]) == tcl.read_text()
    assert parsed["activity"]["source"]["instance"] == "u_core"
    assert parsed["corners"]["max_ff_n40C_5v50"] == {"liberty": ["/pdk/ff.lib"], "spef": "/work/project/rcx/max/chip.max.spef"}
    assert parsed["corners"]["nom_ss_125C_4v50"]["liberty"] == ["/pdk/ss.lib", "/pdk/io_ss.lib"]


def test_vectorless_drops_only_the_activity_and_corners_swap_views(tmp_path):
    spec = chip_spec(tmp_path)
    nominal, vectorless = fpb.script(spec, CORNERS[0]), fpb.script(spec, CORNERS[0], vectorless=True)
    assert "read_vcd" not in vectorless and "set_power_activity" not in vectorless
    assert 'POWER_ANALYSIS_MODE: vectorless_sdc' in vectorless and 'POWER_ANALYSIS_MODE: vector_vcd' in nominal
    assert vectorless.count("read_verilog") == 1 and "read_spef {/work/project/rcx/nom/chip.nom.spef}" in vectorless
    worst = fpb.script(spec, "max_ff_n40C_5v50")
    assert "read_liberty {/pdk/ff.lib}" in worst and "/pdk/tt.lib" not in worst
    assert "read_spef {/work/project/rcx/max/chip.max.spef}" in worst


def report(total, mode):
    return (f"POWER_ANALYSIS_MODE: {mode}\n"
            "Group                  Internal  Switching    Leakage      Total\n"
            f"Sequential           1.0e-03 1.0e-06 1.0e-08 {total / 4:.9e}\n"
            f"Clock                2.0e-03 1.0e-03 1.0e-07 {total / 2:.9e}\n"
            f"Total                3.0e-03 1.0e-03 2.0e-07 {total:.9e}\n")


def test_measure_reports_headline_vectorless_and_worst_named_by_corner(tmp_path):
    spec = chip_spec(tmp_path)
    spec["activity"]["scenario"] = "/work/project/phase2/stage1/sim/tb/case.v"
    totals = {"nom_tt_025C_5v00": 5e-3, "nom_ss_125C_4v50": 4e-3, "max_ff_n40C_5v50": 7e-3}

    def run(argv):
        text = Path(argv[-1]).read_text()
        corner = Path(argv[-1]).name.split(".")[0]
        if "vectorless" in text.splitlines()[-4]:
            return SimpleNamespace(returncode=0, stdout=report(9e-3, "vectorless_sdc"), stderr="")
        return SimpleNamespace(returncode=0, stdout=report(totals[corner], "vector_vcd"), stderr="")

    out = fpb.measure(spec, tmp_path / "out", run)
    assert out["headline"]["corner"] == CORNERS[0] and out["headline"]["total_w"] == pytest.approx(5e-3)
    assert out["headline"]["activity"] == "vcd:case (case/dut scope)"
    assert out["vectorless"]["activity"] == "vectorless" and out["vectorless"]["total_w"] == pytest.approx(9e-3)
    assert out["worst"]["corner"] == "max_ff_n40C_5v50" and out["worst"]["total_w"] == pytest.approx(7e-3)
    assert out["headline"]["groups"]["Clock"]["total_w"] == pytest.approx(2.5e-3)
    assert json.loads((tmp_path / "out/power_basis.json").read_text())["worst"]["corner"] == "max_ff_n40C_5v50"


def test_failed_corner_is_reported_not_dropped(tmp_path):
    spec = chip_spec(tmp_path)
    run = lambda argv: SimpleNamespace(returncode=1 if "max_ff" in argv[-1] else 0, stdout=report(5e-3, "vector_vcd"), stderr="")
    out = fpb.measure(spec, tmp_path / "out", run)
    assert [c["status"] for c in out["cells"] if c["corner"] == "max_ff_n40C_5v50"] == ["FAIL"]
    assert out["worst"]["corner"] != "max_ff_n40C_5v50"


def test_arm_without_activity_has_vectorless_only_and_a_reason(tmp_path):
    spec = chip_spec(tmp_path)
    spec.pop("activity")
    spec["activity_reason"] = "core instance u_core is absent from the final netlist"
    run = lambda argv: SimpleNamespace(returncode=0, stdout=report(9e-3, "vectorless_sdc"), stderr="")
    out = fpb.measure(spec, tmp_path / "out", run)
    assert out["headline"] is None and out["worst"] is None and out["vectorless"]["total_w"] == pytest.approx(9e-3)
    assert out["reason"] == spec["activity_reason"]


def test_librelane_chip_without_the_core_instance_gets_no_activity(tmp_path):
    run = tmp_path / "run"
    (run / "final/nl").mkdir(parents=True)
    (run / "final/spef/nom").mkdir(parents=True)
    (run / "final/spef/nom/chip.nom.spef").write_text("")
    (run / "final/nl/chip.nl.v").write_text("module chip; wire \\core_i.c[0] ; endmodule\n")
    (run / "resolved.json").write_text(json.dumps({**config(), "DESIGN_NAME": "chip"}))
    spec = fpb.from_librelane(run, chip_spec(tmp_path))
    assert "activity" not in spec and "u_core" in spec["activity_reason"]
    assert spec["corners"][CORNERS[0]]["spef"].endswith("chip.nom.spef") and spec["sdc"] == {"file": str(run / "final/sdc/chip.sdc")}


def test_inputs_naming_another_images_store_are_relocated_to_this_image(tmp_path, monkeypatch):
    pdk = tmp_path / "pdk"
    (pdk / "gf180mcuD/libs.ref/sc/lib").mkdir(parents=True)
    (pdk / "gf180mcuD/libs.ref/sc/lib/tt.lib").write_text("library (tt) {}\n")
    monkeypatch.setenv("PDK_ROOT", str(pdk))
    sdc = tmp_path / "chip.sdc"
    sdc.write_text("foreach f [list /nix/store/0000-vibeic-pdks/gf180mcuD/libs.ref/sc/lib/tt.lib] {}\n")
    moved = Path(fpb.relocate(sdc, tmp_path / "out"))
    assert moved != sdc and str(pdk / "gf180mcuD/libs.ref/sc/lib/tt.lib") in moved.read_text()
    assert sdc.read_text().startswith("foreach f [list /nix/store/0000")  # the arm's own file is untouched
    plain = tmp_path / "plain.sdc"
    plain.write_text("create_clock -period 10 [get_ports clk]\n")
    assert fpb.relocate(plain, tmp_path / "out") == str(plain)
