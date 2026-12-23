"""final_test_pattern_replay also replays the functional ATE patterns this flow ships."""
import gzip
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import ate_pattern_replay as R  # noqa: E402
import flow_atpg  # noqa: E402

HEADER = {"timescale": "1ps", "dut_module": "chip",
          "columns": {"drive": [{"name": "clk", "width": 1}, {"name": "a", "width": 2}],
                      "expect": [{"name": "y", "width": 1}], "bidir": []},
          "output_strobe": {"clock": "clk", "edge": "rise",
                            "ports": {"y": {"ns": 8, "trace_units": 8000}}}}


def _vec(tmp_path, rows):
    path = tmp_path / "p.vec.gz"
    path.write_bytes(gzip.compress("".join(r + "\n" for r in rows).encode(), mtime=0))
    return path


def test_each_expect_is_compared_at_its_strobe_on_the_value_the_rows_hold(tmp_path):
    vec = _vec(tmp_path, ["0 0_00 x -", "10000 1_01 x -", "12000 1_01 1 -", "15000 0_01 1 -",
                          "20000 1_10 1 -", "26000 1_10 0 -"])
    events = R.replay_events(HEADER, vec)
    applies = [e for e in events if e[2] == "A"]
    compares = [e for e in events if e[2] == "C"]
    assert [e[0] for e in applies] == [0, 20000, 24000, 30000, 40000, 52000]
    assert applies[1][3:] == ("101", "0")
    # rises at 10000 and 20000; strobes 8000 ps later, one half unit before.
    assert compares == [(2 * 18000 - 1, 1, "C", "1"), (2 * 28000 - 1, 1, "C", "0")]


def test_without_a_strobe_each_row_is_compared_settled(tmp_path):
    header = {**HEADER, "output_strobe": None}
    vec = _vec(tmp_path, ["0 0_00 x -", "5000 1_01 1 -"])
    compares = [e for e in R.replay_events(header, vec) if e[2] == "C"]
    assert compares == [(2 * 5000 - 1, 1, "C", "x"), (2 * 5001 - 1, 1, "C", "1")]


def test_the_bench_drives_the_netlist_top_by_its_columns(tmp_path):
    text = R.replay_bench(HEADER, tmp_path / "events.txt", "chip")
    assert text.startswith("`timescale 1ps/1fs\nmodule vibeic_ate_replay;")
    assert "chip dut(.clk(D[2:2]), .a(D[1:0]), .y(E[0:0]));" in text
    assert "REPLAY_RESULT checks=%0d mismatches=%0d" in text
    # A supply column the final netlist has no port for is left unconnected;
    # a missing functional column is refused.
    supplied = {**HEADER, "columns": {**HEADER["columns"], "bidir": [{"name": "VDD", "width": 1}]}}
    text = R.replay_bench(supplied, tmp_path / "events.txt", "chip", {"clk", "a", "y"})
    assert "chip dut(.clk(D[2:2]), .a(D[1:0]), .y(E[0:0]));" in text
    import pytest
    with pytest.raises(ValueError, match="no port 'a'"):
        R.replay_bench(HEADER, tmp_path / "events.txt", "chip", {"clk", "y"})


def _final(monkeypatch, shipped, errors=0):
    monkeypatch.setattr(flow_atpg, "_final_patterns", lambda *a, **k: {
        "metrics": ({"final_pattern_good_machine_errors": errors} if errors is not None else {}),
        "native_steps": [], "reports": [], "detail": "base."})
    monkeypatch.setattr(R, "convert", lambda *a, **k: ((None, [], None), None))
    monkeypatch.setattr(R, "run", lambda *a, **k: shipped)
    return flow_atpg.final_patterns(Path("."), Path("."), state={"nl": "n.v"}, config={})


def test_shipped_mismatches_add_to_the_good_machine_errors_and_never_relax_them(monkeypatch):
    measured = {"status": "MEASURED", "native_steps": [], "reports": [], "detail": "shipped.",
                "metrics": {"shipped_pattern_replay_mismatches": 3, "shipped_pattern_replay_checks": 9}}
    result = _final(monkeypatch, measured)
    assert result["metrics"]["final_pattern_good_machine_errors"] == 3
    assert result["metrics"]["shipped_pattern_replay_checks"] == 9
    # A known mismatch still fails when the other population is incomplete.
    assert _final(monkeypatch, measured, errors=None)["metrics"]["final_pattern_good_machine_errors"] == 3
    unmeasured = {**measured, "status": "NOT_MEASURED"}
    assert _final(monkeypatch, unmeasured, errors=2)["metrics"]["final_pattern_good_machine_errors"] == 5
    assert _final(monkeypatch, unmeasured)["metrics"]["final_pattern_good_machine_errors"] == 3
    # A zero from the completed subset does not prove the full result.
    no_mismatches = {**unmeasured, "metrics": {"shipped_pattern_replay_mismatches": 0}}
    assert "final_pattern_good_machine_errors" not in _final(monkeypatch, no_mismatches)["metrics"]
    assert _final(monkeypatch, no_mismatches, errors=2)["metrics"]["final_pattern_good_machine_errors"] == 2
    no_mismatches["status"] = "MEASURED"
    assert _final(monkeypatch, no_mismatches)["metrics"]["final_pattern_good_machine_errors"] == 0
    for bad_count in (None, "", float("nan"), False, -1):
        bad = {**measured, "metrics": {"shipped_pattern_replay_mismatches": bad_count}}
        assert "final_pattern_good_machine_errors" not in _final(monkeypatch, bad)["metrics"]
        assert _final(monkeypatch, bad, errors=2)["metrics"]["final_pattern_good_machine_errors"] == 2
        assert _final(monkeypatch, measured, errors=bad_count)["metrics"]["final_pattern_good_machine_errors"] == 3
    # No declared seed: the row is unchanged.
    none = {"status": "NONE", "metrics": {}, "native_steps": [], "reports": [], "detail": ""}
    assert _final(monkeypatch, none, errors=2)["metrics"] == {"final_pattern_good_machine_errors": 2}


def test_event_times_past_2_to_the_31_half_units_are_read_as_64_bit(tmp_path):
    # SPM IC: every corner mismatched from 1,073,736,000 ps, where a 32-bit
    # half-unit time wraps. Times are held in 64 bits.
    vec = _vec(tmp_path, ["0 0_00 x -", "1100000000 1_01 1 -"])
    applies = [e for e in R.replay_events({**HEADER, "output_strobe": None}, vec) if e[2] == "A"]
    assert applies[-1][0] == 2_200_000_000 > 2 ** 31
    text = R.replay_bench(HEADER, tmp_path / "events.txt", "chip")
    assert "reg [63:0] t;" in text
    assert not __import__("re").search(r"integer[^;]*\bt\b", text)


NETLIST = """module chip (clk, a, y, scan_en, scan_in);
  input clk; input [1:0] a; output y; input scan_en; input scan_in;
endmodule
"""


def test_inputs_that_are_no_column_take_their_declared_functional_value_or_are_not_measured(tmp_path):
    # SPM-DFT: scan enable / scan in are no pattern column; left floating every
    # compare read X. They are tied as the gate-level replay ties them (L20).
    bench = R.replay_bench(HEADER, tmp_path / "events.txt", "chip", {"clk", "a", "y", "scan_en", "scan_in"})
    tied, floating = R.tie_non_column_inputs(bench, "chip", NETLIST, {"scan_en": 0, "scan_in": 0})
    assert floating == []
    assert ".scan_en(flow_functional_" in tied and ".scan_in(flow_functional_" in tied
    assert "= 1'b0;" in tied
    # An input with no declared value is reported, never left floating silently.
    partial, floating = R.tie_non_column_inputs(bench, "chip", NETLIST, {"scan_en": 0})
    assert floating == ["scan_in"]
    assert R.tie_non_column_inputs(bench, "chip", NETLIST, None)[1] == ["scan_en", "scan_in"]


def test_replay_ties_scan_in_by_the_convention_the_patterns_were_made_with(tmp_path):
    import json
    import ate_pattern_gen as ate
    docs = tmp_path / "phase1" / "generated_docs"
    docs.mkdir(parents=True)
    (docs / "L20_DFT_SCAN_TOPOLOGY.json").write_text(json.dumps({"fields": {
        "scan_chains": [{"scan_enable": "scan_en", "scan_in": "scan_in", "scan_out": "so", "clock": "clk"}],
        "test_mode": {"functional_values": {"scan_en": 0}}}}))
    values = {name: row["level"] for name, row in ate.undriven_input_levels(tmp_path).items()}
    assert values == {"scan_in": 0, "scan_en": 0}
    bench = R.replay_bench(HEADER, tmp_path / "events.txt", "chip", {"clk", "a", "y", "scan_en", "scan_in"})
    tied, floating = R.tie_non_column_inputs(bench, "chip", NETLIST, values)
    assert floating == []
    assert ".scan_in(flow_functional_" in tied


@pytest.mark.parametrize("wants, transcript, status", [
    (["1", "0"], "REPLAY_RESULT checks=2 mismatches=0", "PASS"),
    (["1", "0"], "", "NOT_MEASURED"),
    (["1", "0"], "REPLAY_RESULT checks=2 mismatches=NaN", "NOT_MEASURED"),
    (["1", "0"], "REPLAY_RESULT checks=2 mismatches=0truncated", "NOT_MEASURED"),
    (["1", "0"], "REPLAY_RESULT checks=2 mismatches=0\nREPLAY_RESULT checks=2 mismatches=0", "NOT_MEASURED"),
    (["1", "0"], "REPLAY_RESULT checks=1 mismatches=0", "NOT_MEASURED"),
    (["1", "0"], "REPLAY_RESULT checks=1 mismatches=1", "FAIL"),
    (["1", "0"], "REPLAY_RESULT checks=3 mismatches=0", "NOT_MEASURED"),
    (["1", "0"], "REPLAY_RESULT checks=2 mismatches=3", "NOT_MEASURED"),
    (["1", "0"], "REPLAY_MISMATCH t= 1500 bit=0 want=1 got=x", "FAIL"),
    (["1", "0"], "REPLAY_MISMATCH t=1500 bit=0 want=1 got=0\nREPLAY_RESULT checks=2 mismatches=NaN", "FAIL"),
    (["1", "0"], "REPLAY_MISMATCH t=1500 bit=0 want=1 got=0\nREPLAY_RESULT checks=2 mismatches=0\n"
     "REPLAY_RESULT checks=2 mismatches=0", "FAIL"),
    (["1", "0"], "REPLAY_MISMATCH t=1500 bit=0 want=1 got=0\nREPLAY_RESULT checks=2 mismatches=0", "FAIL"),
    (["1", "0"], "REPLAY_MISMATCH t=1500 bit=1 want=1 got=0", "NOT_MEASURED"),
    (["1", "0"], "REPLAY_MISMATCH t=1500 bit=0 want=1 got=1", "NOT_MEASURED"),
    (["1", "0"], "REPLAY_MISMATCH t=1500 bit=0 want=1 got=\nREPLAY_RESULT checks=2 mismatches=0", "NOT_MEASURED"),
    (["1", "0"], "REPLAY_MISMATCH t=1500 bit=1 want=1 got=0\nREPLAY_RESULT checks=2 mismatches=0", "NOT_MEASURED"),
    (["1", "0"], "REPLAY_MISMATCH t=1500 bit=0 want=1 got=x\nREPLAY_MISMATCH t=1500 bit=1 want=\n"
     "REPLAY_RESULT checks=2 mismatches=0", "FAIL"),
])
def test_shipped_replay_requires_the_native_strobe_population(tmp_path, monkeypatch, wants, transcript, status):
    rows, out = _run_shipped_replay(tmp_path, monkeypatch, wants, transcript)
    assert [row["status"] for row in rows] == [status]
    assert out["status"] == ("NOT_MEASURED" if status == "NOT_MEASURED" else "MEASURED")
    if status == "FAIL":
        assert out["metrics"]["shipped_pattern_replay_mismatches"] == 1


def test_documents_a_pattern_that_compares_nothing_is_not_a_measured_zero(tmp_path, monkeypatch):
    # (reviewer rev-shipreplay) A bench that strobes no 0/1 expect bit (all-x
    # expects, a strobe clock that never rises, strobes before the first row)
    # reports checks=0: silence clears nothing, so that replay is NOT_MEASURED.
    rows, out = _run_shipped_replay(tmp_path, monkeypatch, ["x", "x"], "REPLAY_RESULT checks=0 mismatches=0")
    assert [(r["status"], r["detail"]) for r in rows] == [("NOT_MEASURED", "the pattern compares no output bit")]
    assert out["metrics"].get("shipped_pattern_replay_checks") == 0
    assert out["status"] != "MEASURED"


@pytest.mark.parametrize("damaged", [
    "missing-header", "wrong-header", "missing-vectors", "empty-vectors",
    "truncated-vectors", "short-vectors", "duplicated-row", "foreign-vectors",
])
def test_shipped_replay_refuses_unreadable_or_incomplete_pattern_files(tmp_path, monkeypatch, damaged):
    rows, out = _run_shipped_replay(
        tmp_path, monkeypatch, ["1", "0"], "REPLAY_RESULT checks=2 mismatches=0", damaged=damaged,
    )
    assert [row["status"] for row in rows] == ["NOT_MEASURED"]
    assert rows[0]["detail"].startswith("Cannot read emitted ATE pattern:")
    assert out["metrics"]["shipped_pattern_replay_checks"] == 0


@pytest.mark.parametrize("state,mismatches,errors", [
    ("passed", 0, None),
    ("passed", 1, 1),
    ("excluded", 0, 0),
])
def test_shipped_replay_with_another_seed_missing_its_trace(tmp_path, monkeypatch, state, mismatches, errors):
    import _step5_trace_fixture as fixture
    import ate_pattern_gen

    record = fixture.plant(tmp_path, state=state)
    trace = tmp_path / record["cases"][0]["trace"]["vcd"]
    trace.rename(tmp_path / "absent.vcd")
    other = ate_pattern_gen.emit(tmp_path, tmp_path / "patterns", [fixture.CASE])
    assert not other["patterns"]
    _, out = _run_shipped_replay(tmp_path, monkeypatch, ["1", "0"],
                                 f"REPLAY_RESULT checks=2 mismatches={mismatches}", other=other)
    assert out["metrics"]["shipped_patterns_not_converted"] == (1 if state == "passed" else 0)
    assert out["metrics"]["shipped_pattern_replay_checks"] == 2
    metrics = _final(monkeypatch, out)["metrics"]
    assert metrics.get("final_pattern_good_machine_errors") == errors


@pytest.mark.parametrize("summary", ["", "REPLAY_RESULT checks=2 mismatches=0", "REPLAY_RESULT checks=NaN mismatches=0"])
def test_shipped_replay_preserves_native_timing_violation(tmp_path, monkeypatch, summary):
    rows, out = _run_shipped_replay(
        tmp_path, monkeypatch, ["1", "0"], "Timing violation: bench.dut.u $setup at 1000\n" + summary,
    )
    assert [row["status"] for row in rows] == ["FAIL"]
    assert out["metrics"]["shipped_pattern_replay_mismatches"] == 0
    assert out["metrics"]["shipped_pattern_replay_timing_violations"] == 1
    assert _final(monkeypatch, out, errors=None)["metrics"]["final_pattern_good_machine_errors"] == 1


@pytest.mark.parametrize("model_name", ["cells.v", "cell:rev.v"])
@pytest.mark.parametrize("compile_stdout", ["", "compiler note", "compiler progress\r"])
@pytest.mark.parametrize("timing_violation", [False, True])
def test_shipped_replay_retains_compiler_skips_without_split_checks(
    tmp_path, monkeypatch, model_name, compile_stdout, timing_violation,
):
    warning = (f"{tmp_path / model_name}:5: warning: $setuphold timestamp/timecheck conditions "
               "are not currently supported; skipping this timing check.\n")
    transcript = "REPLAY_RESULT checks=2 mismatches=0\n"
    if timing_violation:
        transcript += "Timing violation: bench.dut.u $setup at 1000\n"
    rows, out = _run_shipped_replay(
        tmp_path, monkeypatch, ["1", "0"], transcript,
        compile_stdout=compile_stdout, compile_stderr=warning,
    )
    assert [row["status"] for row in rows] == ["FAIL" if timing_violation else "NOT_MEASURED"]
    assert rows[0]["skipped_conditioned_timing_checks"] == {
        "warnings": 1, "declarations": [f"{tmp_path / model_name}:5 $setuphold"],
    }
    final = _final(monkeypatch, out, errors=0)
    if timing_violation:
        assert final["metrics"]["final_pattern_good_machine_errors"] == 1
    else:
        assert "final_pattern_good_machine_errors" not in final["metrics"]


def test_shipped_replay_reports_missing_corner_under_the_pattern_name(tmp_path, monkeypatch):
    rows, out = _run_shipped_replay(tmp_path, monkeypatch, ["1", "0"], "", damaged="missing-sdf")
    assert [(row["case"], row["status"]) for row in rows] == [("t", "NOT_MEASURED")]
    assert out["status"] == "NOT_MEASURED"


def test_shipped_replay_runs_the_longest_pattern_at_every_corner_side_by_side_on_the_whole_grant(tmp_path, monkeypatch):
    import threading
    import flow_native_adapters

    corners = ("nom_tt_025C_5v00", "max_ss_125C_4v50", "min_ff_n40C_5v50")
    monkeypatch.setattr(flow_native_adapters, "container_cpus", lambda thread_budget=True: 1 if thread_budget else 3)
    together, order = threading.Barrier(3, timeout=20), []

    def on_vvp(cmd):
        order.append(Path(cmd[1]).parent.name)
        together.wait()  # breaks unless three replays run at once

    rows, out = _run_shipped_replay(tmp_path, monkeypatch, ["1", "0"], "REPLAY_RESULT checks=2 mismatches=0",
                                    short_case=True, corners=corners, on_vvp=on_vvp)
    assert order == ["t"] * 3 + ["s"] * 3
    assert [(row["case"], row["corner"]) for row in rows] == [(case, corner) for case in "st" for corner in corners]
    assert out["status"] == "MEASURED" and out["metrics"]["shipped_pattern_replay_checks"] == 12


@pytest.mark.parametrize("moved,damaged,masked", [
    (None, None, 0),
    ({"y": {"held": 4, "masked": 0}}, None, 0),
    ({"y": {"held": 1, "masked": 2}, "z": {"held": 0, "masked": 3}}, None, 5),
    ({"y": {"held": 1, "masked": 2}}, "short-vectors", None),   # an unread pattern leaves no count
])
def test_the_row_reports_how_many_compares_the_patterns_mask(tmp_path, monkeypatch, moved, damaged, masked):
    _, out = _run_shipped_replay(tmp_path, monkeypatch, ["1", "0"], "REPLAY_RESULT checks=2 mismatches=0",
                                 moved=moved, damaged=damaged)
    assert out["metrics"].get("shipped_pattern_masked_compares") == masked
    assert ("masked in the patterns after a moved input (t 5)" in out["detail"]) is bool(masked)
    assert (out["status"] == "MEASURED") is (damaged is None)


def _run_shipped_replay(tmp_path, monkeypatch, wants, transcript, *, damaged=None,
                        compile_stdout="", compile_stderr="", other=None, short_case=False,
                        corners=("nom_tt_025C_5v00",), on_vvp=lambda cmd: None, moved=None):
    import json as _json
    import types
    import flow_native_adapters

    class FakeCommands:
        def __init__(self, cwd):
            pass

        def run(self, cmd, cwd=None):
            if cmd[0] == "iverilog":
                return types.SimpleNamespace(returncode=0, stdout=compile_stdout, stderr=compile_stderr)
            on_vvp(cmd)
            out = f"SDF INFO: x.sdf:1: Putting delay: 1.000000 for index 0\n{transcript}\n"
            return types.SimpleNamespace(returncode=0, stdout=out, stderr="")

    monkeypatch.setattr(flow_native_adapters, "Commands", FakeCommands)
    (tmp_path / "cells.v").write_text("module REVBUF (A, Y); input A; output Y; buf (Y, A); endmodule\n")
    (tmp_path / "chip.v").write_text("module chip (clk, y); input clk; output y;\n"
                                     "  REVBUF u1 (.A(clk), .Y(y));\nendmodule\n")
    (tmp_path / "chip.sdf").write_text("(DELAYFILE)\n")
    vectors = ["0 0 x -", f"1000 1 {wants[0]} -", "2000 0 x -", f"3000 1 {wants[1]} -"]
    vec = _vec(tmp_path, vectors)
    header = {"case": "t", "timescale": "1ps", "dut_module": "chip",
              "vectors_file": {"path": str(vec)},
              "columns": {"drive": [{"name": "clk", "width": 1}], "expect": [{"name": "y", "width": 1}],
                          "bidir": []},
              "output_strobe": {"clock": "clk", "ports": {"y": {"trace_units": 500}}},
              **({"moved_input_response": moved} if moved else {})}
    header_path = tmp_path / "p.json"
    header_path.write_text(_json.dumps(header))
    ate = {"not_converted": [], "excluded": [], **(other or {}),
           "patterns": [{"case": "t", "path": str(header_path), "vector_count": 4}]}
    if short_case:  # listed first; "t" then runs on for more events that compare nothing
        (tmp_path / "short").mkdir()
        short = tmp_path / "short" / "p.json"
        short.write_text(_json.dumps({**header, "case": "s", "vectors_file": {
            "path": str(vec.rename(tmp_path / "short" / vec.name))}}))
        _vec(tmp_path, [*vectors, "4000 0 x -", "5000 1 x -"])
        ate["patterns"] = [{"case": "s", "path": str(short), "vector_count": 4},
                           {**ate["patterns"][0], "vector_count": 6}]
    if damaged == "missing-sdf":
        (tmp_path / "chip.sdf").rename(tmp_path / "absent.sdf")
    elif damaged == "missing-header":
        header_path.rename(tmp_path / "absent.json")
    elif damaged == "wrong-header":
        header_path.write_text(_json.dumps({**header, "case": "old"}))
    elif damaged == "missing-vectors":
        vec.rename(tmp_path / "absent.vec.gz")
    elif damaged == "empty-vectors":
        vec.write_bytes(b"")
    elif damaged == "truncated-vectors":
        vec.write_bytes(vec.read_bytes()[:-1])
    elif damaged == "short-vectors":
        _vec(tmp_path, ["0 0 x -", "1000 1 1 -"])
    elif damaged == "duplicated-row":
        _vec(tmp_path, ["0 0 x -", "1000 1 1 -", "1000 1 1 -", "2000 0 x -", "3000 1 0 -"])
    elif damaged == "foreign-vectors":
        other = tmp_path / "another.vec.gz"
        other.write_bytes(vec.read_bytes())
        header_path.write_text(_json.dumps({**header, "vectors_file": {"path": str(other)}}))
    monkeypatch.setattr(R, "_shipped_patterns", lambda *a, **k: (ate, [], None))
    project = tmp_path / "project"
    project.mkdir()
    out = R.run(project, tmp_path / "work", state={"nl": str(tmp_path / "chip.v"),
                                                   "sdf": {corner: str(tmp_path / "chip.sdf") for corner in corners}},
                config={"DESIGN_NAME": "chip", "CELL_VERILOG_MODELS": [str(tmp_path / "cells.v")]})
    return _json.loads(Path(out["reports"][0]).read_text())["rows"], out


def test_replay_bench_keeps_a_net_for_an_output_that_is_no_pattern_column():
    import sdf_gate_sim as native
    netlist = NETLIST.replace("output y;", "output y; output scan_out;")
    bench = R.replay_bench(HEADER, Path("events.txt"), "chip", {"clk", "a", "y", "scan_en", "scan_in"})
    assert ".scan_out(" not in bench
    text, sinks = native.connect_unobserved_outputs(bench, "chip", "dut", netlist)
    assert sinks == {"scan_out": "flow_unobserved_0"}
    assert ".scan_out(flow_unobserved_0)" in text and ".y(" in text


def _ordered(monkeypatch, tmp_path, ate, why=None, steps=(), state=None):
    """The row's result and the order in which conversion, grading and replay ran."""
    calls = []

    def shipped(*args):
        calls.append("convert")
        return ate, list(steps), why

    def grade(*args, **kwargs):
        calls.append("grade")
        return {"ran": True, "exit_code": 0, "metrics": {"final_pattern_good_machine_errors": 0},
                "native_steps": [{"name": "grade", "ran": True, "exit_code": 0, "status": "PASS"}],
                "reports": [], "detail": "graded."}

    monkeypatch.setattr(R, "_shipped_patterns", shipped)
    monkeypatch.setattr(flow_atpg, "_final_patterns", grade)
    result = flow_atpg.final_patterns(tmp_path, tmp_path / "row", state={"nl": "absent.v"} if state is None else state,
                                      config={"DESIGN_NAME": "chip"})
    return result, calls


GOOD = {"case": "good", "path": "good.json", "vector_count": 1}
BAD = {"case": "bad", "reason": "an input moves inside the strobe window"}


@pytest.mark.parametrize("ate,why,reason", [
    ({"patterns": [GOOD], "not_converted": [BAD], "excluded": []}, None, "1 seed(s) not converted, so not shipped"),
    ({"patterns": [], "not_converted": [BAD], "excluded": []}, None, "1 seed(s) not converted, so not shipped"),
    ({"patterns": [GOOD], "not_converted": [{**BAD, "undriven_input": "a"}], "excluded": []}, None, "1 seed(s) not converted, so not shipped"),
    (None, "the native State has no signoff SDC", "no signoff SDC"),
])
def test_a_pattern_without_vectors_stops_the_row_before_fault_grading(monkeypatch, tmp_path, ate, why, reason):
    import flow_engine

    result, calls = _ordered(monkeypatch, tmp_path, ate, why)
    assert calls == ["convert"]
    assert reason in result["detail"] and "were not started" in result["detail"]
    assert ate is None or BAD["reason"] in result["detail"]
    assert "final_pattern_good_machine_errors" not in result["metrics"]
    native = flow_engine.ToolResult(**result)
    assert flow_engine.evaluate(native, []) == "NOT_MEASURED"


def test_a_failed_functional_case_still_fails_the_row_that_stops_early(monkeypatch, tmp_path):
    import flow_engine

    failed = {"name": "functional", "ran": True, "exit_code": 1, "status": "FAIL"}
    result, calls = _ordered(monkeypatch, tmp_path, {"patterns": [], "not_converted": [BAD], "excluded": []},
                             steps=[failed])
    assert calls == ["convert"]
    assert flow_engine.evaluate(flow_engine.ToolResult(**result), []) == "FAIL"


def test_converted_or_undeclared_patterns_are_graded_and_converted_once(monkeypatch, tmp_path):
    result, calls = _ordered(monkeypatch, tmp_path, {"patterns": [GOOD], "not_converted": [], "excluded": []})
    assert calls == ["convert", "grade"] and "graded." in result["detail"]
    result, calls = _ordered(monkeypatch, tmp_path, None)
    assert calls == ["convert", "grade"] and result["metrics"] == {"final_pattern_good_machine_errors": 0}
    # Without a final netlist there is nothing to convert for: the row's own reason stands.
    assert _ordered(monkeypatch, tmp_path, None, state={})[1] == ["grade"]
