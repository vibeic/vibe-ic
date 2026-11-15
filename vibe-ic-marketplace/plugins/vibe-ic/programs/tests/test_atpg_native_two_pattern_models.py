"""Native SAT models retain scan state and both good LOC frames for replay."""

import json
from pathlib import Path
import shutil
import subprocess

import pytest

import path_delay_fault_atpg_run as pdf
import transition_fault_atpg_run as tdf


INPUTS = [("a", ""), ("mode", "")]
OUTPUTS = [("y", "")]
PAIRS = [("ff0", "ff0", "\\ff0.d"), ("ff1", "ff1", "\\ff1.d")]
FAULTS = [("n0", "STR", "1'b0", "1'b0"), ("n0", "STF", "1'b1", "1'b1")]


def test_model_port_contract_retains_exact_instances_and_good_frames():
    ports = tdf._loc_model_ports([("\\a[3]", "[7:4]")], [("\\y.out", "[0:3]")],
                                 [("ff.0", "\\ff.0", "\\ff.0.d")])
    assert ports["primary_inputs"] == [{"name": "a[3]", "range": "[7:4]"}]
    assert ports["primary_outputs"] == [{"name": "y.out", "range": "[0:3]"}]
    assert ports["scan_state"] == [{"instance": "ff.0", "input": "ff.0", "output": "ff.0.d",
                                     "initial": "sff_0_q", "launch": "sff_0_f1d", "capture": "sff_0_g2d"}]
    assert ports["primary_output_signals"] == [{"port": "y.out", "range": "[0:3]",
                                                "launch": "y.out_f1", "capture": "y.out_g2"}]
    assert set(tdf._loc_model_signals(ports)) == {
        "a[3]", "sff_0_q", "sff_0_f1d", "sff_0_g2d", "y.out_f1", "y.out_g2"}


def test_transition_batch_exports_each_query_without_replacing_its_native_constraints():
    ports = tdf._loc_model_ports(INPUTS, OUTPUTS, PAIRS)
    batch = tdf._build_batch_script("flat.v", "miter.v", "core", FAULTS, ["a", "mode"],
        model_directory="phase2/stage2/dft/tdf/models-one",
        show_signals=tdf._loc_model_signals(ports), capture_controls={"mode": 0})
    script = batch.script
    proves = [line for line in script.splitlines() if line.startswith("sat -prove")]
    assert len(proves) == 2
    for index, line in enumerate(proves):
        assert f"-dump_json /work/phase2/stage2/dft/tdf/models-one/{index:06d}.json" in line
        assert "-set mode 0" in line
        assert all(f"-show {signal}" in line for signal in tdf._loc_model_signals(ports))
        assert "-show sff0_fbd" not in line
    assert list(batch.selection_files.values()) == ["miter/fb.n0\n"]
    assert script.count("cutpoint @__vibeic_tdf_site") == 2
    assert "-set fb.n0 1'b0" in proves[0]
    assert "-set fb.n0 1'b1" in proves[1]
    assert "-set f1.n0 1'b0" in proves[0]
    assert "-set f1.n0 1'b1" in proves[1]


def test_pdf_exports_only_full_loc_non_robust_models():
    ports = tdf._loc_model_ports(INPUTS, OUTPUTS, PAIRS)
    script = pdf._build_pdf_batch("flat.v", "miters.v", [("4", "nr", "pdf_4_nr"), ("4", "r", "pdf_4_r")],
        ["a", "mode"], model_directory="phase2/stage2/dft/pdf/models-one",
        show_signals=tdf._loc_model_signals(ports), capture_controls={"mode": 0})
    proves = [line for line in script.splitlines() if line.startswith("sat -prove")]
    assert "-dump_json /work/phase2/stage2/dft/pdf/models-one/4.json" in proves[0]
    assert "-dump_json" not in proves[1]
    assert all("-set mode 0" in line for line in proves)
    assert all(f"-show {signal}" in proves[0] for signal in tdf._loc_model_signals(ports))


def test_legacy_batch_callers_do_not_gain_constraints_or_export_flags():
    tdf_script = tdf._build_batch_script("flat.v", "miter.v", "core", FAULTS, ["a"]).script
    pdf_script = pdf._build_pdf_batch("flat.v", "miters.v", [("0", "nr", "pdf_0_nr")], ["a"])
    for script in (tdf_script, pdf_script):
        assert "-dump_json" not in script
        assert "-set mode" not in script


def test_missing_models_are_not_reported_as_exported_and_new_runs_have_distinct_output_dirs(tmp_path):
    directory = tmp_path / "phase2/stage2/dft/tdf"
    directory.mkdir(parents=True)
    first = tdf._native_model_directory(tmp_path, directory)
    second = tdf._native_model_directory(tmp_path, directory)
    assert first != second
    (tmp_path / first / "000000.json").write_text('{"signal": []}')
    entries = [{"net": "n0", "kind": "STR", "path": first + "/000000.json"},
               {"net": "n0", "kind": "STF", "path": first + "/000001.json"}]
    assert tdf._native_model_files(tmp_path, entries) == {
        "models": [entries[0]], "missing_models": [entries[1]]}


@pytest.mark.parametrize("value,expected", [("capture_mode=0", ("capture_mode", 0)),
                                          ("shift=1", ("shift", 1)),
                                          ("\\control.mode=0", ("\\control.mode", 0))])
def test_capture_controls_use_explicit_native_levels(value, expected):
    assert tdf._capture_control(value) == expected


@pytest.mark.parametrize("value", ["capture_mode", "=0", "capture_mode=2", "capture_mode=0.0",
                                  "capture mode=0", "capture;delete=0", "capture\ndelete=0",
                                  "\\capture;delete=0", '\\capture"mode=0', "\\capture#mode=0"])
def test_invalid_capture_control_arguments_refuse(value):
    with pytest.raises(tdf.argparse.ArgumentTypeError):
        tdf._capture_control(value)


@pytest.mark.skipif(shutil.which("yosys") is None, reason="Native Yosys is required")
@pytest.mark.parametrize("kind", ["tdf", "pdf"])
def test_native_yosys_dump_contains_complete_good_loc_frames(tmp_path, monkeypatch, kind):
    (tmp_path / "flat.v").write_text('''module core(a, mode, ff0, ff1, y, \\ff0.d , \\ff1.d );
input a;
input mode;
input ff0;
input ff1;
output y;
output \\ff0.d ;
output \\ff1.d ;
wire n0;
assign n0=a ^ ff0;
assign \\ff0.d =n0;
assign \\ff1.d =ff0 | mode;
assign y=ff1 ^ a;
endmodule
''')
    ports = tdf._loc_model_ports(INPUTS, OUTPUTS, PAIRS)
    (tmp_path / "models").mkdir()
    if kind == "tdf":
        (tmp_path / "miter.v").write_text(tdf.build_loc_miter("core", INPUTS, OUTPUTS, PAIRS))
        batch = tdf._build_batch_script("flat.v", "miter.v", "core", FAULTS, ["a", "mode"],
            model_directory="models", show_signals=tdf._loc_model_signals(ports), capture_controls={"mode": 0})
        script = batch.script
        for relative, contents in batch.selection_files.items():
            path = tmp_path / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(contents)
        filenames = ["000000.json", "000001.json"]
    else:
        (tmp_path / "miter.v").write_text(pdf.build_pdf_miter("core", INPUTS, OUTPUTS, PAIRS,
            "ff0", "ff1", False, 0, False, "pdf_0_nr"))
        script = pdf._build_pdf_batch("flat.v", "miter.v", [("0", "nr", "pdf_0_nr")], ["a", "mode"],
            model_directory="models", show_signals=tdf._loc_model_signals(ports), capture_controls={"mode": 0})
        filenames = ["0.json"]
    monkeypatch.setattr(tdf._CE, "no_container_route", lambda: True)
    source = tmp_path / "native.ys"
    source.write_text(tdf._local_script(tmp_path, script))
    process = subprocess.run(["yosys", "-Q", "-T", "-s", str(source)],
                             capture_output=True, text=True, cwd=tmp_path)
    assert process.returncode == 0, process.stdout + process.stderr
    for filename in filenames:
        model = json.loads((tmp_path / "models" / filename).read_text())
        names = {signal["name"].lstrip("\\") for signal in model["signal"] if isinstance(signal, dict)}
        assert set(tdf._loc_model_signals(ports)) <= names


@pytest.mark.skipif(shutil.which("yosys") is None, reason="Native Yosys is required")
def test_native_transition_miter_detects_a_difference_only_in_a_bus_high_bit(tmp_path):
    source = tmp_path / "bus.v"
    source.write_text('module core(output [1:0] y); assign y=2\'b10; endmodule\n'
                      'module core_f(output [1:0] y); assign y=2\'b00; endmodule\n' +
                      tdf.build_loc_miter("core", [], [("y", "[1:0]")], []))
    model = tmp_path / "model.json"
    process = subprocess.run(["yosys", "-Q", "-T", "-p",
        f"read_verilog {source}; prep -top miter -flatten; sat -prove trig 0 -show y_g2 -dump_json {model}"],
        capture_output=True, text=True, cwd=tmp_path)
    assert process.returncode == 0, process.stdout + process.stderr
    assert "model found: FAIL" in process.stdout
    signal = next(item for item in json.loads(model.read_text())["signal"] if item["name"] == "y_g2")
    assert signal["data"][0] == "10"
