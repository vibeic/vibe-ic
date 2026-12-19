"""The generated bench loads native state, captures, and unloads real flops."""
import json
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from _atpg_declared_fixture import atpg_features

pytest.importorskip("librelane")
from librelane.state import DesignFormat
from librelane.steps import StepError, StepException
from librelane_plugins.librelane_plugin_vibeic import TestPatternReplay as ReplayStep

import atpg_pattern_replay as replay
from flow_chip_inputs import _identifier


def _fixture(tmp_path, monkeypatch, *, escaped=False, ascending=False, collision=False, omitted_controls=False):
    # Row-98 pattern-replay fixture: pin OpenSTIL tools without the serial scan mode,
    # so the serial STIL path (tested in test_serial_scan_stil) does not depend on PATH.
    import serial_scan_stil
    monkeypatch.setattr(serial_scan_stil, "scan_tools_capable",
                        lambda: (False, "the image's openstil-write has no scan-protocol mode"))
    data = "data.bits" if escaped else "data"
    result = "result.value" if escaped else "__vibeic_atpg_words" if collision else "result"
    left, right = (0, 1) if ascending else (1, 0)
    a0, a1 = f"{_identifier(data)}[{right}]", f"{_identifier(data)}[{left}]"
    netlist = tmp_path / "unit.v"
    netlist.write_text(f'''module replay_unit(input clk, input rst,
input scan_enable, input scan_in, input [{left}:{right}] {_identifier(data)},
output [{left}:{right}] {_identifier(result)}, output scan_out);
wire q0,q1;
native_scan_ff f0(.CLK(clk),.SE(scan_enable),.SI(scan_in),.D(rst?1'b0:({a0}^q1)),.Q(q0));
native_scan_ff f1(.CLK(clk),.SE(scan_enable),.SI(q0),.D(rst?1'b0:({a1}|q0)),.Q(q1));
assign {_identifier(result)}={{{{q1^{a0}}},{{q0&{a1}}}}};
assign scan_out=q1;
endmodule
''')
    model = tmp_path / "cells.v"
    model.write_text('''module native_scan_ff(input CLK,SE,SI,D,output reg Q);
always @(posedge CLK) Q <= SE ? SI : D;
endmodule
''')
    cut = tmp_path / "phase2/stage2/dft"
    cut.mkdir(parents=True)
    (cut / "cut_netlist.v").write_text(f'''module replay_unit(clk,rst,scan_enable,scan_in,{_identifier(data)},f0,f1,{_identifier(result)},scan_out,\\f0.d ,\\f1.d );
input clk;
input rst;
input scan_enable;
input scan_in;
input [{left}:{right}] {_identifier(data)};
input f0;
input f1;
output [{left}:{right}] {_identifier(result)};
output scan_out;
output \\f0.d ;
output \\f1.d ;
wire n0;
wire n_hi;
assign n0={a0}^f1;
assign n_hi=f1^{a0};
assign \\f0.d =rst?1'b0:n0;
assign \\f1.d =rst?1'b0:({a1}|f0);
assign {_identifier(result)}={{{{n_hi}},{{f0&{a1}}}}};
assign scan_out=f1;
endmodule
''')
    inputs = [("rst", 0, 0), ("scan_enable", 0, 0), ("scan_in", 0, 0),
              (data, left, right), ("f0", 0, 0), ("f1", 0, 0)]
    outputs = [(result, left, right), ("scan_out", 0, 0), ("\\f0.d", 0, 0), ("\\f1.d", 0, 0)]
    vectors = [([0, 0, 0, 2, 1, 0], "11"),
               ([0, 0, 0, 1, 0, 1], "4"),
               ([0, 0, 0, 3, 1, 1], "15")]
    if omitted_controls:
        inputs = [port for index, port in enumerate(inputs) if index not in (1, 2)]
        vectors = [([value for index, value in enumerate(row) if index not in (1, 2)], golden)
                   for row, golden in vectors]
        coverage = tmp_path / "reports/phase2/dft"
        coverage.mkdir(parents=True)
        (coverage / "coverage.json").write_text(json.dumps({
            "bypassed_inputs": ["scan_enable=0", "scan_in=0"]}))
    def ports(values, polarity):
        return [{"name": name, "from": first, "to": last, "polarity": polarity, "ordinal": index}
                for index, (name, first, last) in enumerate(values)]
    tv = {"inputs": ports(inputs, "input"), "outputs": ports(outputs, "output"),
          "coverageList": [{"vector": [["+", value] for value in values], "goldenOutput": golden,
                            "coverage": {"sa0": [], "sa1": []}} for values, golden in vectors]}
    (cut / "tv.json").write_text(json.dumps(tv))
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L20_DFT_SCAN_TOPOLOGY.json").write_text(json.dumps({"fields": {
        "scan_chains": [{"scan_in": "scan_in", "scan_out": "scan_out", "scan_enable": "scan_enable", "clock": "clk"}],
        "test_mode": {"reset": {"signal": "rst", "shift_value": 0}}}}))
    monkeypatch.setattr(replay, "_native_chain", lambda *args: replay.NativeChain(("f0", "f1"), {}))
    config = {"DESIGN_NAME": "replay_unit", "CLOCK_PERIOD": 10, "CELL_VERILOG_MODELS": [str(model)]}
    return {"nl": str(netlist), "odb": str(tmp_path / "native.odb")}, config, cut / "tv.json"


def _run(manifest, state, directory):
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Native Icarus is required")
    step = SimpleNamespace(id=ReplayStep.id, step_dir=str(directory),
        config={"VIBEIC_PATTERN_MANIFEST": str(manifest)}, _run=ReplayStep._run)
    return ReplayStep.run(step, {DesignFormat.NETLIST: state["nl"]})[1]


@pytest.mark.parametrize("options", [
    {}, {"ascending": True}, {"escaped": True}, {"collision": True}, {"omitted_controls": True},
])
def test_all_native_vectors_load_capture_and_unload_the_real_scan_cells(tmp_path, monkeypatch, options):
    state, config, _ = _fixture(tmp_path, monkeypatch, **options)
    manifest = replay.prepare_stuck_at_replay(tmp_path, tmp_path / "patterns", state=state, config=config)
    metrics = _run(manifest, state, tmp_path / "simulate")
    assert metrics["final_pattern_good_machine_errors"] == 0
    assert metrics["vibeic__pattern_replay__vector__count"] == 3
    assert json.loads(manifest.read_text())["cases"][0]["vector_count"] == 3


def test_wrong_native_good_machine_response_is_a_native_failure(tmp_path, monkeypatch):
    state, config, source = _fixture(tmp_path, monkeypatch)
    tv = json.loads(source.read_text())
    tv["coverageList"][0]["goldenOutput"] = "10"
    source.write_text(json.dumps(tv))
    manifest = replay.prepare_stuck_at_replay(tmp_path, tmp_path / "patterns", state=state, config=config)
    with pytest.raises(StepError, match="pattern replay verdict FAIL"):
        _run(manifest, state, tmp_path / "simulate")


def test_reversing_the_native_scan_order_fails_on_the_real_interface(tmp_path, monkeypatch):
    state, config, _ = _fixture(tmp_path, monkeypatch)
    monkeypatch.setattr(replay, "_native_chain", lambda *args: replay.NativeChain(("f1", "f0"), {}))
    manifest = replay.prepare_stuck_at_replay(tmp_path, tmp_path / "patterns", state=state, config=config)
    with pytest.raises(StepError, match="pattern replay verdict FAIL"):
        _run(manifest, state, tmp_path / "simulate")


def test_bench_consumes_the_written_pattern_file(tmp_path, monkeypatch):
    state, config, _ = _fixture(tmp_path, monkeypatch)
    manifest = replay.prepare_stuck_at_replay(tmp_path, tmp_path / "patterns", state=state, config=config)
    pattern = Path(json.loads(manifest.read_text())["cases"][0]["pattern"])
    rows = pattern.read_text().splitlines()
    rows[0] = ("0" if rows[0][0] == "1" else "1") + rows[0][1:]
    pattern.write_text("\n".join(rows) + "\n")
    with pytest.raises(StepError, match="pattern replay verdict FAIL"):
        _run(manifest, state, tmp_path / "simulate")


@pytest.mark.parametrize("change", ["shift_mode", "scan_input", "missing_response", "empty", "negative", "unsupported_limbs", "overflow"])
def test_unusable_native_vector_input_stays_unmeasured(tmp_path, monkeypatch, change):
    state, config, source = _fixture(tmp_path, monkeypatch)
    tv = json.loads(source.read_text())
    if change in ("shift_mode", "scan_input"):
        tv["coverageList"][0]["vector"][1 if change == "shift_mode" else 2] = ["+", 1]
    elif change == "missing_response":
        del tv["coverageList"][0]["goldenOutput"]
    elif change == "empty":
        tv["coverageList"] = []
    else:
        tv["coverageList"][0]["vector"][3] = {"negative": ["-", 1], "unsupported_limbs": ["+", 0, 1],
                                              "overflow": ["+", 4]}[change]
    source.write_text(json.dumps(tv))
    with pytest.raises(StepException, match="NOT_MEASURED"):
        replay.prepare_stuck_at_replay(tmp_path, tmp_path / "patterns", state=state, config=config)
    assert not (tmp_path / "patterns/pattern_replay.json").exists()


def test_omitted_controls_require_the_native_bypass_values(tmp_path, monkeypatch):
    state, config, _ = _fixture(tmp_path, monkeypatch, omitted_controls=True)
    (tmp_path / "reports/phase2/dft/coverage.json").write_text(json.dumps({"bypassed_inputs": ["scan_enable=1", "scan_in=0"]}))
    with pytest.raises(StepException, match="native zero-valued bypass"):
        replay.prepare_stuck_at_replay(tmp_path, tmp_path / "patterns", state=state, config=config)


def test_no_cut_state_pair_is_not_filled_with_zero(tmp_path, monkeypatch):
    state, config, source = _fixture(tmp_path, monkeypatch)
    cut = source.with_name("cut_netlist.v")
    cut.write_text(cut.read_text().replace("output \\f1.d ;\n", ""))
    with pytest.raises(StepException, match="cut-state ports"):
        replay.prepare_stuck_at_replay(tmp_path, tmp_path / "patterns", state=state, config=config)


def _native_loc_report(tmp_path, monkeypatch, kind="tdf"):
    if not shutil.which("yosys"):
        pytest.skip("Native Yosys is required")
    import path_delay_fault_atpg_run as pdf
    import transition_fault_atpg_run as tdf

    state, config, _ = _fixture(tmp_path, monkeypatch)
    netlist = Path(state["nl"])
    netlist.write_text("`timescale 1ns/1ps\n" + netlist.read_text().replace("endmodule", '''realtime last_functional_edge;
integer functional_edges=0;
always @(posedge clk) begin
  if(scan_enable) functional_edges=0;
  else begin
    if(functional_edges==1 && $realtime-last_functional_edge!=10)
      $fatal(1,"LOC launch/capture spacing differs from CLOCK_PERIOD");
    last_functional_edge=$realtime;
    functional_edges=functional_edges+1;
  end
end
endmodule'''))
    cut_relative = "phase2/stage2/dft/cut_netlist.v"
    top, inputs, outputs, pairs = tdf.parse_cut_ports((tmp_path / cut_relative).read_text())
    metadata = tdf._loc_model_ports(inputs, outputs, pairs)
    controls = {"rst": 0, "scan_enable": 0, "scan_in": 0, "clk": 0}
    (tmp_path / "models").mkdir()
    if kind == "tdf":
        (tmp_path / "miter.v").write_text(tdf.build_loc_miter(top, inputs, outputs, pairs))
        # This site reaches only result[1], never a state D or result[0].
        faults = [("n_hi", "STR", "1'b0", "1'b0"), ("n_hi", "STF", "1'b1", "1'b1")]
        batch = tdf._build_batch_script(cut_relative, "miter.v", top, faults,
            [name for name, _ in inputs], model_directory="models",
            show_signals=tdf._loc_model_signals(metadata), capture_controls=controls)
        script = batch.script
        for relative, contents in batch.selection_files.items():
            path = tmp_path / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(contents)
        entries = [{"net": net, "kind": edge, "path": f"models/{index:06d}.json"}
                   for index, (net, edge, _, _) in enumerate(faults)]
    else:
        (tmp_path / "miter.v").write_text(pdf.build_pdf_miter(top, inputs, outputs, pairs,
            "f1", "f0", False, 0, False, "pdf_0_nr"))
        script = pdf._build_pdf_batch(cut_relative, "miter.v", [("0", "nr", "pdf_0_nr")],
            [name for name, _ in inputs], model_directory="models",
            show_signals=tdf._loc_model_signals(metadata), capture_controls=controls)
        entries = [{"idx": "0", "variant": "nr", "path": "models/0.json"}]
    monkeypatch.setattr(tdf._CE, "no_container_route", lambda: True)
    source = tmp_path / "native.ys"
    source.write_text(tdf._local_script(tmp_path, script))
    process = subprocess.run(["yosys", "-Q", "-T", "-s", str(source)],
                             capture_output=True, text=True, cwd=tmp_path)
    assert process.returncode == 0, process.stdout + process.stderr
    assert process.stdout.count("model found: FAIL") == len(entries), process.stdout
    assert all((tmp_path / entry["path"]).is_file() for entry in entries)
    metadata.update(capture_controls=controls, models=entries, missing_models=[])
    return state, config, {"native_two_pattern_models": metadata}


@pytest.mark.parametrize("kind,case_id,count", [("tdf", "transition", 2), ("pdf", "path_delay", 1)])
def test_native_yosys_loc_models_replay_real_scan_bus_ports_at_the_original_period(tmp_path, monkeypatch, kind, case_id, count):
    state, config, report = _native_loc_report(tmp_path, monkeypatch, kind)
    manifest = replay.prepare_two_pattern_replay(tmp_path, tmp_path / "patterns", state=state,
        config=config, report=report, model_name=case_id)
    metrics = _run(manifest, state, tmp_path / "simulate")
    assert metrics["final_pattern_good_machine_errors"] == 0
    assert metrics["vibeic__pattern_replay__vector__count"] == count
    case = json.loads(manifest.read_text())["cases"][0]
    assert case["id"] == case_id
    assert case["vector_count"] == count


def test_wrong_native_launch_response_fails_before_capture(tmp_path, monkeypatch):
    state, config, report = _native_loc_report(tmp_path, monkeypatch)
    path = tmp_path / report["native_two_pattern_models"]["models"][0]["path"]
    model = json.loads(path.read_text())
    signal = next(item for item in model["signal"] if item["name"].lstrip("\\") == "result_f1")
    signal["data"][0] = ("0" if signal["data"][0][0] == "1" else "1") + signal["data"][0][1:]
    path.write_text(json.dumps(model))
    manifest = replay.prepare_two_pattern_replay(tmp_path, tmp_path / "patterns", state=state,
        config=config, report=report, model_name="transition")
    with pytest.raises(StepError, match="pattern replay verdict FAIL"):
        _run(manifest, state, tmp_path / "simulate")


@pytest.mark.parametrize("change", ["missing_model", "empty", "unknown", "clock", "scan_enable", "held_state", "state_identity"])
def test_incomplete_or_incompatible_native_loc_models_stay_unmeasured(tmp_path, monkeypatch, change):
    state, config, report = _native_loc_report(tmp_path, monkeypatch)
    metadata = report["native_two_pattern_models"]
    if change == "missing_model":
        metadata["missing_models"] = [metadata["models"].pop()]
    elif change == "empty":
        metadata["models"] = []
    elif change == "held_state":
        metadata["models"][0]["variant"] = "r"
    elif change == "state_identity":
        metadata["scan_state"][0]["input"] = "another_instance"
    else:
        path = tmp_path / metadata["models"][0]["path"]
        model = json.loads(path.read_text())
        name = {"unknown": "sf0_q", "clock": "clk", "scan_enable": "scan_enable"}[change]
        signal = next(item for item in model["signal"] if item["name"].lstrip("\\") == name)
        signal["wave"] = "x4" if change == "unknown" else "14"
        path.write_text(json.dumps(model))
    with pytest.raises(StepException, match="NOT_MEASURED"):
        replay.prepare_two_pattern_replay(tmp_path, tmp_path / "patterns", state=state,
            config=config, report=report, model_name="transition")
    assert not (tmp_path / "patterns/pattern_replay.json").exists()


@pytest.mark.parametrize("wrong_netlist", [False, True])
def test_final_row_generates_and_replays_native_patterns_despite_a_diagnostic_manifest(
        tmp_path, monkeypatch, wrong_netlist):
    import flow_atpg
    import flow_engine as engine

    state, config, _ = _fixture(tmp_path, monkeypatch)
    reports = tmp_path / "reports/phase2/dft"
    reports.mkdir(parents=True)
    (reports / "coverage.json").write_text(json.dumps({"atpg_exit": 0, "coverage_measured": True}))
    bench = tmp_path / "unrelated.v"
    bench.write_text('module diagnostic; initial begin $display("VIBEIC_PATTERN_REPLAY PASS unrelated 999"); $finish; end endmodule\n')
    supplied = tmp_path / "diagnostic.json"
    supplied.write_text(json.dumps({"cases": [{"id": "unrelated", "module": "diagnostic",
        "pattern": str(tmp_path / "phase2/stage2/dft/tv.json"), "testbench": str(bench)}]}))
    config["VIBEIC_PATTERN_MANIFEST"] = str(supplied)
    if wrong_netlist:
        netlist = Path(state["nl"])
        original = netlist.read_text()
        changed = original.replace(".D(rst?1'b0:(data[1]|q0))", ".D(1'b0)")
        assert changed != original
        netlist.write_text(changed)
    result = flow_atpg.final_patterns(tmp_path, tmp_path / "row", state=state, config=config)
    native = engine.ToolResult(**result)
    table = engine.read_json(engine.TABLE)
    row = next(row for row in table["steps"] if row["name"] == "final_test_pattern_replay")
    features = atpg_features(tmp_path, table, "requires_dft")
    checks = engine.measure(row["checks"], native.metrics, {}, features)
    assert engine.evaluate(native, checks) == ("FAIL" if wrong_netlist else "PASS")
    if wrong_netlist:
        assert native.metrics["final_pattern_good_machine_errors"] > 0
    else:
        assert native.metrics["vibeic__pattern_replay__vector__count"] == 3
        assert native.metrics["final_pattern_good_machine_errors"] == 0
    assert str(supplied) not in native.reports


def test_native_cut_port_order_does_not_change_name_bound_loc_replay(tmp_path, monkeypatch):
    state, config, report = _native_loc_report(tmp_path, monkeypatch)
    metadata = report["native_two_pattern_models"]
    metadata["primary_inputs"].reverse()
    metadata["primary_outputs"].reverse()
    metadata["primary_output_signals"].reverse()
    manifest = replay.prepare_two_pattern_replay(tmp_path, tmp_path / "patterns", state=state,
        config=config, report=report, model_name="transition")
    metrics = _run(manifest, state, tmp_path / "simulate")
    assert metrics["final_pattern_good_machine_errors"] == 0
    assert metrics["vibeic__pattern_replay__vector__count"] == 2


@pytest.mark.parametrize("active_output", [False, True], ids=["pg_only", "inactive_pg_definition"])
def test_empty_pg_model_exemption_uses_active_output_ports(tmp_path, monkeypatch, active_output):
    state, config, vectors = _fixture(tmp_path, monkeypatch)
    netlist = Path(state["nl"])
    netlist.write_text(netlist.read_text().replace("endmodule", """wire physical_power,physical_ground,unused_value;
functional_logic physical_helper(.RAIL(physical_power),.RETURN(physical_ground)"""
        + (",.Y(unused_value)" if active_output else "") + ");\nendmodule"))
    model = Path(config["CELL_VERILOG_MODELS"][0])
    helper = "module functional_logic(inout RAIL,RETURN); endmodule\n"
    if active_output:
        helper = ("`ifdef SYNTHESIS\n" + helper + "`else\n"
                  "(* blackbox *) module functional_logic(inout RAIL,RETURN,output Y); endmodule\n"
                  "`endif\n")
    model.write_text(model.read_text() + helper)
    # The neutral fixture supplies chain metadata; the separate ODB control measures these native roles.
    monkeypatch.setattr(replay, "_native_chain", lambda *args: SimpleNamespace(
        cells=("f0", "f1"), supplies={}, pg_only_masters=frozenset({"functional_logic"})))
    paths = [netlist, model, vectors, vectors.parent / "cut_netlist.v",
             tmp_path / "phase1/generated_docs/L20_DFT_SCAN_TOPOLOGY.json"]
    before = {path: path.read_bytes() for path in paths}
    try:
        compiled = subprocess.run(["iverilog", "-g2012", "-DFUNCTIONAL", "-t", "null",
            "-s", config["DESIGN_NAME"], str(netlist), str(model)],
            cwd=tmp_path, capture_output=True, text=True)
        assert compiled.returncode == 0, compiled.stdout + compiled.stderr
        if active_output:
            with pytest.raises(StepException, match="NOT_MEASURED"):
                replay.prepare_stuck_at_replay(tmp_path, tmp_path / "patterns", state=state, config=config)
            assert not (tmp_path / "patterns/pattern_replay.json").exists()
        else:
            manifest = replay.prepare_stuck_at_replay(
                tmp_path, tmp_path / "patterns", state=state, config=config)
            metrics = _run(manifest, state, tmp_path / "simulate")
            assert metrics["vibeic__pattern_replay__vector__count"] == 3
            assert metrics["final_pattern_good_machine_errors"] == 0
    finally:
        assert all(path.read_bytes() == contents for path, contents in before.items())


def test_empty_pg_model_exemption_uses_replay_netlist_macro(tmp_path, monkeypatch):
    state, config, vectors = _fixture(tmp_path, monkeypatch)
    netlist = Path(state["nl"])
    source = netlist.read_text().replace("wire q0,q1;", "wire q0,q1;\nwire missing_value;")
    source = source.replace("assign result=", "assign result=(data==2'b00)?{missing_value,missing_value}:")
    source = source.replace("endmodule", """wire physical_power,physical_ground;
functional_logic physical_helper(.RAIL(physical_power),.RETURN(physical_ground),.Y(missing_value));
endmodule""")
    netlist.write_text("`define FROM_REPLAY_NETLIST\n" + source)
    model = Path(config["CELL_VERILOG_MODELS"][0])
    model.write_text(model.read_text() + """`ifdef FROM_REPLAY_NETLIST
(* blackbox *) module functional_logic(inout RAIL,RETURN,output Y); endmodule
`else
module functional_logic(inout RAIL,RETURN); endmodule
`endif
""")
    monkeypatch.setattr(replay, "_native_chain", lambda *args: SimpleNamespace(
        cells=("f0", "f1"), supplies={}, pg_only_masters=frozenset({"functional_logic"})))
    paths = [netlist, model, vectors, vectors.parent / "cut_netlist.v",
             tmp_path / "phase1/generated_docs/L20_DFT_SCAN_TOPOLOGY.json"]
    before = {path: path.read_bytes() for path in paths}
    try:
        compiled = subprocess.run(["iverilog", "-g2012", "-DFUNCTIONAL", "-t", "null",
            "-s", config["DESIGN_NAME"], str(netlist), str(model)],
            cwd=tmp_path, capture_output=True, text=True)
        assert compiled.returncode == 0, compiled.stdout + compiled.stderr
        try:
            manifest = replay.prepare_stuck_at_replay(
                tmp_path, tmp_path / "patterns", state=state, config=config)
        except StepException as error:
            assert "NOT_MEASURED" in str(error)
        else:
            metrics = _run(manifest, state, tmp_path / "simulate")
            assert metrics["vibeic__pattern_replay__vector__count"] == 3
            assert metrics["final_pattern_good_machine_errors"] == 0
            result = json.loads((tmp_path / "simulate/pattern_replay_results.json").read_text())
            run = result["runs"][0]
            assert run["compile_rc"] == run["sim_rc"] == 0
            assert "ATPG_REPLAY vectors=3 checked_bits=15 errors=0" in Path(run["stdout"]).read_text()
            pytest.fail("PG exemption inspected a different active model from native replay")
        assert not (tmp_path / "patterns/pattern_replay.json").exists()
    finally:
        assert all(path.read_bytes() == contents for path, contents in before.items())


def test_two_pattern_replay_reads_the_cut_its_models_were_generated_on(tmp_path, monkeypatch):
    # Row 35 generates transition models on its own cut before the flow writes the canonical one:
    # the replay refused with "needs the native cut-state port identities" (spm-dft v1.46.60).
    import atpg_pattern_replay as replay
    import transition_fault_atpg_run as tdf
    metadata = {"format": "yosys_wavejson", "models": [{"path": "m.json"}]}
    with pytest.raises(StepException, match="cut-state port identities"):
        replay._two_pattern_vectors(tmp_path, None, metadata)
    recorded = tmp_path / "reports/native/row/transition/atpg/cut_netlist.v"
    recorded.parent.mkdir(parents=True)
    recorded.write_text("RECORDED CUT")
    read = []

    def parse(text):
        read.append(text)
        raise RuntimeError("cut read")
    monkeypatch.setattr(tdf, "parse_cut_ports", parse)
    with pytest.raises(RuntimeError, match="cut read"):
        replay._two_pattern_vectors(tmp_path, None, {**metadata, "cut_netlist": str(recorded.relative_to(tmp_path))})
    assert read == ["RECORDED CUT"]
    for bad in ("../outside/cut_netlist.v", str(recorded), 7):
        with pytest.raises(StepException, match="unusable native cut view"):
            replay._two_pattern_vectors(tmp_path, None, {**metadata, "cut_netlist": bad})
    with pytest.raises(StepException, match="cut-state port identities"):
        replay._two_pattern_vectors(tmp_path, None, {**metadata, "cut_netlist": "reports/missing/cut_netlist.v"})


@pytest.mark.parametrize("final", [False, True])
@pytest.mark.parametrize("missing", ["odb", "sdc"])
def test_missing_replay_input_precedes_transition_generation(tmp_path, monkeypatch, final, missing):
    import flow_atpg

    chain = replay._native_chain
    state, config, _ = _fixture(tmp_path, monkeypatch)
    if missing == "odb":
        monkeypatch.setattr(replay, "_native_chain", chain)
    else:
        state["sdc"] = str(tmp_path / "absent.sdc")
    monkeypatch.setattr(flow_atpg, "transition", lambda *a, **kw: pytest.fail("started SAT"))
    if final:
        doc = tmp_path / "phase1/generated_docs/L20_DFT_SCAN_TOPOLOGY.json"
        data = json.loads(doc.read_text())
        data["fields"]["fault_models"] = ["transition"]
        doc.write_text(json.dumps(data))
        _, steps, _ = flow_atpg._native_pattern_manifest(tmp_path, tmp_path / "final", state=state, config=config)
    else:
        sdf = tmp_path / "nom.sdf"
        sdf.write_text("(DELAYFILE)")
        state["sdf"] = {"nom_tt": str(sdf)}
        config["DEFAULT_CORNER"] = "nom_tt"
        _, steps, _ = flow_atpg._native_small_delay(tmp_path, tmp_path / "sdd", state=state, config=config, margin_ns=4)
    step, = steps
    assert step["status"] == "NOT_MEASURED" and not step["ran"]
    assert missing.upper() in step["detail"]


def test_missing_sdf_producer_precedes_transition_generation(tmp_path, monkeypatch):
    import flow_atpg

    state, config, _ = _fixture(tmp_path, monkeypatch)
    sdf = tmp_path / "steps/sta/core__nom_tt.sdf"
    sdf.parent.mkdir(parents=True)
    sdf.write_text("(DELAYFILE)")
    state["sdf"] = {"nom_tt": str(sdf)}
    config["DEFAULT_CORNER"] = "nom_tt"
    monkeypatch.setattr("sdf_gate_sim.gf180_timing_families", lambda cells: {"gf180mcu_fd_sc_mcu7t5v0"})
    monkeypatch.setattr(flow_atpg, "transition", lambda *a, **kw: pytest.fail("started SAT"))
    _, steps, detail = flow_atpg._native_small_delay(tmp_path, tmp_path / "sdd", state=state, config=config, margin_ns=4)
    assert steps[0]["status"] == "NOT_MEASURED" and not steps[0]["ran"]
    assert "result.json" in detail
