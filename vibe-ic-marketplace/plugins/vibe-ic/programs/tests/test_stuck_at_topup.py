import json
import random
import shutil

import pytest

import flow_atpg
import stuck_at_topup as topup

LIBERTY = '''library(tiny) {
cell(AND4) {
pin(A) { direction:input; } pin(B) { direction:input; } pin(C) { direction:input; } pin(D) { direction:input; }
pin(Z) { direction:output; function:"A B C D"; }
}
cell(AND2) {
pin(A) { direction:input; } pin(B) { direction:input; }
pin(Z) { direction:output; function:"(A*B)"; }
}
cell(OR2) {
pin(A) { direction:input; } pin(B) { direction:input; }
pin(Z) { direction:output; function:"A+B"; }
}
cell(INV) {
pin(I) { direction:input; }
pin(ZN) { direction:output; function:"I'"; }
}
cell(SDFFRN) {
ff(IQ,IQN) { clocked_on:"CLK"; next_state:"((SE*SI)+(!SE*D))"; clear:"!RN"; }
pin(CLK) { direction:input; } pin(RN) { direction:input; }
pin(SE) { direction:input; } pin(SI) { direction:input; } pin(D) { direction:input; }
pin(Q) { direction:output; function:"IQ"; }
}
}
'''

# Eight scan cells; w = AND of all eight cell outputs (two AND4 and an AND2): a test needs all eight
# loaded at 1. r = a | (a & b): the AND2 input b can never be observed (redundant).
NETLIST = '''module top(clk, rst_n, se, si, a, b, w, r, so);
input clk;
input rst_n;
input se;
input si;
input a;
input b;
output w;
output r;
output so;
wire q0, q1, q2, q3, q4, q5, q6, q7, n0, n1, ab, nb;
SDFFRN f0 (.CLK(clk), .RN(rst_n), .SE(se), .SI(si), .D(a), .Q(q0));
SDFFRN f1 (.CLK(clk), .RN(rst_n), .SE(se), .SI(q0), .D(q0), .Q(q1));
SDFFRN f2 (.CLK(clk), .RN(rst_n), .SE(se), .SI(q1), .D(q1), .Q(q2));
SDFFRN f3 (.CLK(clk), .RN(rst_n), .SE(se), .SI(q2), .D(q2), .Q(q3));
SDFFRN f4 (.CLK(clk), .RN(rst_n), .SE(se), .SI(q3), .D(q3), .Q(q4));
SDFFRN f5 (.CLK(clk), .RN(rst_n), .SE(se), .SI(q4), .D(nb), .Q(q5));
SDFFRN f6 (.CLK(clk), .RN(rst_n), .SE(se), .SI(q5), .D(q5), .Q(q6));
SDFFRN f7 (.CLK(clk), .RN(rst_n), .SE(se), .SI(q6), .D(q6), .Q(q7));
AND4 g0 (.A(q0), .B(q1), .C(q2), .D(q3), .Z(n0));
AND4 g1 (.A(q4), .B(q5), .C(q6), .D(q7), .Z(n1));
AND2 g2 (.A(n0), .B(n1), .Z(w));
AND2 g3 (.A(a), .B(b), .Z(ab));
OR2 g4 (.A(a), .B(ab), .Z(r));
INV g5 (.I(b), .ZN(nb));
assign so = q7;
endmodule
'''

CELLS = [f"f{index}" for index in range(8)]
OUTPUTS = ["w", "r", "so"]


def _reference(pi, load):
    """The fixture's behaviour written out by hand (independent of the program's model)."""
    q = [load[cell] for cell in CELLS]
    d = [pi["a"], q[0], q[1], q[2], q[3], 1 - pi["b"], q[5], q[6]]
    observed = {"w": int(all(q)), "r": pi["a"] | (pi["a"] & pi["b"]), "so": q[7]}
    observed.update({f"{cell}.d": bit for cell, bit in zip(CELLS, d)})
    return observed


def _document(vectors):
    inputs = [{"name": name, "polarity": "input", "from": 0, "to": 0, "ordinal": index}
              for index, name in enumerate(["rst_n", "a", "b", *CELLS])]
    order = OUTPUTS + [f"\\{cell}.d" for cell in CELLS]
    outputs = [{"name": name, "polarity": "output", "from": 0, "to": 0, "ordinal": index}
               for index, name in enumerate(order)]
    rows = []
    for pi, load in vectors:
        observed = _reference(pi, load)
        golden = sum(observed[name.lstrip("\\")] << index for index, name in enumerate(order))
        rows.append({"vector": [["+", value] for value in [1, pi["a"], pi["b"], *[load[c] for c in CELLS]]],
                     "coverage": {"sa0": [], "sa1": []}, "goldenOutput": f"{golden:x}"})
    return {"inputs": inputs, "outputs": outputs, "coverageList": rows}


def _random_vectors(count, seed=7):
    rng = random.Random(seed)
    # half the cells kept at 0, as random vectors that miss the eight-input AND do
    return [({"a": rng.getrandbits(1), "b": rng.getrandbits(1)},
             {cell: (rng.getrandbits(1) if index % 2 else 0) for index, cell in enumerate(CELLS)})
            for _ in range(count)]


@pytest.fixture
def liberty(tmp_path):
    pytest.importorskip("libparse")
    path = tmp_path / "tiny.lib"
    path.write_text(LIBERTY)
    return [str(path)]


FIXED = {"se": 0, "si": 0, "rst_n": 1}


@pytest.mark.parametrize("text,table", [
    ("A B", lambda a, b: a & b), ("(A*B)'", lambda a, b: 1 - (a & b)), ("!A+B", lambda a, b: (1 - a) | b),
    ("A^B", lambda a, b: a ^ b), ("!(A|B)", lambda a, b: 1 - (a | b)), ("1", lambda a, b: 1)])
def test_liberty_function_syntax(text, table):
    names, fn = topup._compile(text, ["A", "B"])
    for a in (0, 1):
        for b in (0, 1):
            env = {"A": a, "B": b}
            assert fn(1, *[env[name] for name in names]) == table(a, b)


def test_function_reading_an_unknown_pin_is_refused():
    with pytest.raises(ValueError):
        topup._compile("A & X", ["A", "B"])


def test_without_an_image_solver_nothing_is_changed(liberty, tmp_path, monkeypatch):
    monkeypatch.setattr(topup, "sat_solver", lambda: None)
    _, report = topup.topup(NETLIST, "top", liberty, _document(_random_vectors(6)), clock="clk",
                            fixed=FIXED, work=tmp_path)
    assert report["status"] == "NOT_MEASURED" and "kissat" in report["detail"]


@pytest.mark.skipif(not (shutil.which("kissat") or shutil.which("cadical")), reason="no image SAT solver")
def test_topup_adds_tests_for_random_resistant_faults(liberty, tmp_path):
    document = _document(_random_vectors(6))
    updated, report = topup.topup(NETLIST, "top", liberty, document, clock="clk", fixed=FIXED, work=tmp_path)
    assert report["status"] == "PASS", report
    assert report["golden_mismatches"] == 0 and report["aborted"] == 0
    assert report["newly_detected"] > 0 and report["kept_vectors"] >= 1
    assert updated["coverageList"][:6] == document["coverageList"]
    # every appended vector keeps the held inputs and carries the hand-written reference response
    model = topup.Model(NETLIST, "top", topup.liberty_cells(liberty), "clk")
    rows, _, outputs = topup.read_tv(updated, model, set(CELLS))
    for pi, load, observed in rows[6:]:
        assert pi["rst_n"] == 1
        assert observed == {name: bit for name, bit in _reference(pi, load).items() if name in observed}
    assert any(all(load.values()) for _, load, _ in rows[6:])          # the eight-input AND is now excited
    # the redundant AND2 input has no test; nothing is claimed for it
    assert {"g3.B sa0", "g3.B sa1"} <= set(report["untestable_faults"])
    assert report["left_undetected_by_frame_model"] == []


def test_golden_mismatch_leaves_faults_vectors_untouched(liberty, tmp_path, monkeypatch):
    monkeypatch.setattr(topup, "sat_solver", lambda: "solver")
    document = _document(_random_vectors(4))
    row = document["coverageList"][0]
    row["goldenOutput"] = f"{int(row['goldenOutput'], 16) ^ 1:x}"
    updated, report = topup.topup(NETLIST, "top", liberty, document, clock="clk", fixed=FIXED, work=tmp_path)
    assert updated is None and report["status"] == "NOT_MEASURED" and report["golden_mismatches"] == 1


def test_held_input_that_faults_vectors_move_is_refused(liberty, tmp_path, monkeypatch):
    monkeypatch.setattr(topup, "sat_solver", lambda: "solver")
    document = _document(_random_vectors(4))
    document["coverageList"][1]["vector"][0] = ["+", 0]
    updated, report = topup.topup(NETLIST, "top", liberty, document, clock="clk", fixed=FIXED, work=tmp_path)
    assert updated is None and "rst_n" in report["detail"]


@pytest.mark.parametrize("reset_in_capture,held", [("held: the reset reaches asynchronous pins f0.RN", True),
                                                   ("free: the reset reaches no asynchronous pin", False)])
def test_step_hook_holds_the_reset_only_where_fault_held_it(tmp_path, monkeypatch, reset_in_capture, held):
    source = tmp_path / "phase2/stage2/dft/tv.json"
    source.parent.mkdir(parents=True)
    source.write_text(json.dumps({"coverageList": ["fault"]}))
    netlist = tmp_path / "top.nl.v"
    netlist.write_text("module top(); endmodule\n")
    seen = {}

    def fake(text, top, libraries, document, *, clock, fixed, work):
        seen.update(fixed=fixed, clock=clock, top=top)
        return {"coverageList": ["fault", "topup"]}, {"kept_vectors": 1, "fault_vectors": 1, "targeted": 2,
                                                      "newly_detected": 1, "untestable_under_frame_constraints": 1,
                                                      "aborted": 0}
    monkeypatch.setattr(topup, "topup", fake)
    monkeypatch.setattr(flow_atpg, "_atpg_libraries", lambda config, nl: ("tiny.lib",))
    metrics = {}
    detail = flow_atpg._deterministic_topup(
        tmp_path, tmp_path / "step", {"nl": str(netlist)}, {"DESIGN_NAME": "top"},
        {"scan_enable": "se", "scan_in": "si"}, 0, {"signal": "rst_n", "shift_value": 1},
        {"reset_in_capture": reset_in_capture}, "clk", metrics)
    expected = {"se": 0, "si": 0, **({"rst_n": 1} if held else {})}
    assert seen["fixed"] == expected and seen["clock"] == "clk"
    assert json.loads(source.read_text())["coverageList"] == ["fault", "topup"]
    assert json.loads((tmp_path / "step/stuck_at_topup/fault_tv.json").read_text())["coverageList"] == ["fault"]
    assert metrics["stuck_at_topup_vectors"] == 1 and "1 vectors appended" in detail
