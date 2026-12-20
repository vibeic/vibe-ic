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
cell(TIEH) { pin(Z) { direction:output; function:"1"; } }
cell(TBUF) {
pin(A) { direction:input; } pin(EN) { direction:input; }
pin(Z) { direction:output; function:"A"; three_state:"!EN"; }
}
cell(BIPAD) {
pin(A) { direction:input; } pin(OE) { direction:input; } pin(IE) { direction:input; }
pin(PAD) { direction:inout; function:"A"; three_state:"!OE"; }
pin(Y) { direction:output; function:"(IE*PAD)"; }
pin(DVDD) { direction:inout; }
}
cell(LATCH) {
latch(IQ,IQN) { enable:"E"; data_in:"D"; }
pin(E) { direction:input; } pin(D) { direction:input; }
pin(Q) { direction:output; function:"IQ"; }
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


def _variant(old, new):
    assert old in NETLIST
    return NETLIST.replace(old, new)


def _run(liberty, tmp_path, netlist=NETLIST, document=None, **kwargs):
    document = _document(_random_vectors(6)) if document is None else document
    return document, *topup.topup(netlist, "top", liberty, document, clock="clk", fixed=FIXED, work=tmp_path,
                                  **kwargs)


needs_solver = pytest.mark.skipif(not (shutil.which("kissat") or shutil.which("cadical")),
                                  reason="no image SAT solver")


# --- refusals of the whole design: Fault's vectors are returned untouched
@pytest.mark.parametrize("netlist,reason", [
    (_variant("INV g5 (.I(b), .ZN(nb));", "INV g5 (.I(b), .ZN(nb));\nLATCH l0 (.E(a), .D(b), .Q());"), "latch"),
    (_variant("INV g5 (.I(b), .ZN(nb));", "INV g5 (.I(b), .ZN(nb));\nNOLIB u0 (.A(a), .Z());"), "no Liberty"),
    (_variant("INV g5 (.I(b), .ZN(nb));",
              "INV g5 (.I(b), .ZN(nb));\nSDFFRN f8 (.CLK(clk), .RN(rst_n), .SE(se), .SI(q7), .D(a), .Q(q8));"),
     "TVInfo ports")])
def test_unsupported_design_leaves_faults_vectors_untouched(liberty, tmp_path, monkeypatch, netlist, reason):
    monkeypatch.setattr(topup, "sat_solver", lambda: "solver")
    _, updated, report = _run(liberty, tmp_path, netlist)
    assert updated is None and report["status"] == "NOT_MEASURED" and reason in report["detail"]


# --- refusals per source: faults that read it are undecided, never targeted, never claimed untestable
@pytest.mark.parametrize("netlist,source", [
    (_variant("AND2 g2 (.A(n0), .B(n1), .Z(w));", "TBUF t0 (.A(n0), .EN(a), .Z(w));"), "three-state driver t0"),
    (_variant("AND2 g2 (.A(n0), .B(n1), .Z(w));", "AND2 g2 (.A(n0), .B(1'bx), .Z(w));"), "constant 1'bx at g2.B"),
    (_variant("AND2 g2 (.A(n0), .B(n1), .Z(w));", "AND2 g2 (.A(n0), .B(open), .Z(w));"), "undriven net open"),
    (_variant("AND2 g2 (.A(n0), .B(n1), .Z(w));", "AND2 g2 (.A(n0), .Z(w));"), "unconnected input g2.B")])
def test_unknown_source_makes_its_cone_undecided(liberty, tmp_path, monkeypatch, netlist, source):
    asked = []

    def solve(solver, clauses, count, work):
        asked.append(count)
        return "UNKNOWN", "not asked"
    monkeypatch.setattr(topup, "sat_solver", lambda: "solver")
    monkeypatch.setattr(topup, "solve", solve)
    document, updated, report = _run(liberty, tmp_path, netlist)
    assert report["status"] == "PASS", report
    assert source in report["unknown_sources"] and report["undecided_faults_by_source"][source] > 0
    assert "w" in report["observation_points_unknown"] and report["golden_mismatches"] == 0
    undecided = set(report["undecided_faults"])
    assert {"g0.A sa0", "f0.Q sa0"} <= undecided            # observable only through w
    assert not undecided & set(report["untestable_faults"])
    assert not undecided & set(report["left_undetected_by_frame_model"])
    if source.startswith("three-state"):
        assert report["refused_cells"] == {"t0": "three-state enable not constant in the capture frame"}
    assert updated["coverageList"] == document["coverageList"]   # nothing was found worth appending


@needs_solver
@pytest.mark.parametrize("netlist", [
    _variant("AND2 g2 (.A(n0), .B(n1), .Z(w));",
             "AND2 g2 (.A(n0), .B(n1), .Z(wi));\nTIEH h0 (.Z(on));\nTBUF t0 (.A(wi), .EN(on), .Z(w));"),
    _variant("AND2 g2 (.A(n0), .B(n1), .Z(w));",
             "AND2 g2 (.A(n0), .B(n1), .Z(wi));\nBIPAD p0 (.A(wi), .OE(1'b1), .IE(1'b0), .PAD(w));"),
    _variant("AND2 g2 (.A(n0), .B(n1), .Z(w));",
             "AND2 g2 (.A(n0), .B(n1), .Z(wi));\nINV g6 (.I(se), .ZN(sen));\n"
             "TBUF t0 (.A(wi), .EN(sen), .Z(w));")])
def test_three_state_driver_with_a_constant_enable_is_a_buffer(liberty, tmp_path, netlist):
    """Enable from a tie cell, a netlist constant (a pad's output enable), or the held scan enable."""
    _, updated, report = _run(liberty, tmp_path, netlist)
    assert report["status"] == "PASS", report
    assert report["refused_cells"] == {} and set(report["three_state_directions"].values()) == {"drives"}
    assert report["undecided_unknown_source"] == 0 and report["golden_mismatches"] == 0
    rows, _, _ = topup.read_tv(updated, topup.Model(netlist, "top", topup.liberty_cells(liberty), "clk",
                                                    fixed=FIXED), set(CELLS))
    assert any(all(load.values()) for _, load, _ in rows[6:])


def test_netlist_constants_are_values_not_free_inputs(liberty):
    netlist = _variant("AND2 g2 (.A(n0), .B(n1), .Z(w));", "AND2 g2 (.A(n0), .B(1'b1), .Z(w));")
    model = topup.Model(netlist, "top", topup.liberty_cells(liberty), "clk", fixed=FIXED)
    pi = {name: 0 for name in model.inputs}
    pi["rst_n"] = 1
    value, _ = model.good(pi, {cell: 1 for cell in CELLS}, 1)
    assert value[model.net["w"]] == 1 and not model.unknown


# --- solver answers
@pytest.mark.parametrize("answer", ["unknown", "crash", "bad model"])
def test_solver_unknown_or_crash_leaves_the_fault_undecided(liberty, tmp_path, monkeypatch, answer):
    import subprocess

    class Done:
        returncode = {"unknown": 0, "bad model": 10}.get(answer, -11)
        stdout = "v -1 0\n" if answer == "bad model" else ""
        stderr = ""

    def run(argv, **kwargs):
        if answer == "crash" and "-q" in argv:
            raise OSError("solver binary vanished")
        return Done()
    monkeypatch.setattr(topup, "sat_solver", lambda: "/nowhere/kissat")
    monkeypatch.setattr(subprocess, "run", run)
    document, updated, report = _run(liberty, tmp_path)
    # only faults that constant propagation alone shows unobservable are untestable; the rest stay open
    model = topup.Model(NETLIST, "top", topup.liberty_cells(liberty), "clk", fixed=FIXED)
    folded = {topup._fault_name(model, fault) for fault in range(2 * len(model.sites))
              if topup.miter(model, fault, {**FIXED, "clk": 0}) is None}
    assert report["status"] == "PASS" and set(report["untestable_faults"]) <= folded
    assert "g3.B sa0" not in report["untestable_faults"]        # the redundancy needs the solver
    assert report["aborted"] == report["targeted"] - report["untestable_under_frame_constraints"] > 0
    assert report["kept_vectors"] == 0 and updated["coverageList"] == document["coverageList"]


# --- Fault's TVInfo
@pytest.mark.parametrize("damage,word", [
    (lambda doc: doc.update(coverageList=[]), "no vectors"),
    (lambda doc: doc["coverageList"][2].update(goldenOutput="zz"), "unreadable"),
    (lambda doc: doc["coverageList"][2].pop("vector"), "unreadable"),
    (lambda doc: doc.update(inputs=doc["inputs"][:-1]), "do not match"),          # stale: another netlist
    (lambda doc: doc["outputs"].append({"name": "gone", "from": 0, "to": 0}), "do not match")])
def test_zero_damaged_or_stale_tvinfo_is_refused(liberty, tmp_path, monkeypatch, damage, word):
    monkeypatch.setattr(topup, "sat_solver", lambda: "solver")
    document = _document(_random_vectors(6))
    damage(document)
    _, updated, report = _run(liberty, tmp_path, document=document)
    assert updated is None and report["status"] == "NOT_MEASURED" and word in report["detail"]


@needs_solver
def test_same_inputs_same_vectors_under_any_hash_seed(liberty, tmp_path):
    import os
    import subprocess
    import sys

    tv = tmp_path / "tv.json"
    tv.write_text(json.dumps(_document(_random_vectors(6))))
    script = ("import json, sys, stuck_at_topup as t\n"
              f"new, rep = t.topup(open({str(tmp_path / 'nl.v')!r}).read(), 'top', {liberty!r}, "
              f"json.load(open({str(tv)!r})), clock='clk', fixed={FIXED!r}, work={str(tmp_path)!r})\n"
              "print(json.dumps(new, sort_keys=False))\n")
    (tmp_path / "nl.v").write_text(NETLIST)
    outputs = []
    for seed in ("1", "4242"):
        env = {**os.environ, "PYTHONHASHSEED": seed,
               "PYTHONPATH": os.pathsep.join([os.path.dirname(topup.__file__), *sys.path])}
        outputs.append(subprocess.run([sys.executable, "-c", script], env=env, capture_output=True,
                                      text=True, check=True).stdout)
    assert outputs[0] == outputs[1] and json.loads(outputs[0])["coverageList"][6:]


@needs_solver
def test_solver_name_and_version_are_recorded(liberty, tmp_path):
    _, _, report = _run(liberty, tmp_path)
    assert report["solver"] in ("kissat", "cadical") and report["solver_version"]
    assert not report["solver_version"].startswith("unknown")


# --- the Step 74 hook
def _hook_project(tmp_path):
    source = tmp_path / "phase2/stage2/dft/tv.json"
    source.parent.mkdir(parents=True)
    source.write_bytes(b'{"coverageList": ["fault"]}  \n')          # bytes Fault wrote, kept exactly
    coverage = tmp_path / "reports/phase2/dft/coverage.json"
    coverage.parent.mkdir(parents=True)
    coverage.write_bytes(b'{"coverage_pct": 76.1, "bypassed_inputs": ["se=0", "si=0"]}\n')
    netlist = tmp_path / "top.nl.v"
    netlist.write_text("module top(a);\ninput a;\nendmodule\n")
    return source, coverage, {"nl": str(netlist)}


def _hook(tmp_path, data):
    return flow_atpg._deterministic_topup(
        tmp_path, tmp_path / "step", {"nl": str(tmp_path / "top.nl.v")}, {"DESIGN_NAME": "top"},
        {"scan_enable": "se", "scan_in": "si"}, 0, {"signal": "rst_n", "shift_value": 1}, data, "clk")


REPORT = {"status": "PASS", "kept_vectors": 1, "fault_vectors": 1, "targeted": 2, "newly_detected": 1,
          "untestable_under_frame_constraints": 1, "aborted": 0, "undecided_unknown_source": 0}


@pytest.fixture
def hook(tmp_path, monkeypatch):
    source, coverage, _ = _hook_project(tmp_path)
    seen = {}

    def fake(text, top, libraries, document, *, clock, fixed, work, input_ports=None):
        seen.update(fixed=fixed, clock=clock, top=top, document=document)
        return {"coverageList": ["fault", "topup"]}, dict(REPORT)

    def replay(project, folder, state, config, document, rows):
        seen["replayed"] = rows
        return {"verdict": "PASS", "good_machine_errors": 0, "vector_count": len(rows)}
    monkeypatch.setattr(topup, "topup", fake)
    monkeypatch.setattr(flow_atpg, "_native_topup_replay", replay)
    monkeypatch.setattr(flow_atpg, "_atpg_libraries", lambda config, nl: ("tiny.lib",))
    return source, coverage, seen, monkeypatch


MISSED = {"stuck_at_ge_target": False, "reset_in_capture": "held: the reset reaches asynchronous pins f0.RN"}


@pytest.mark.parametrize("reset_in_capture,held", [("held: the reset reaches asynchronous pins f0.RN", True),
                                                   ("free: the reset reaches no asynchronous pin", False)])
def test_step_hook_holds_the_reset_only_where_fault_held_it(tmp_path, hook, reset_in_capture, held):
    source, coverage, seen, _ = hook
    original, cov = source.read_bytes(), coverage.read_bytes()
    detail = _hook(tmp_path, {**MISSED, "reset_in_capture": reset_in_capture})
    assert seen["fixed"] == {"se": 0, "si": 0, **({"rst_n": 1} if held else {})} and seen["clock"] == "clk"
    assert seen["replayed"] == ["topup"]                       # only the appended rows, before publishing
    assert json.loads(source.read_text())["coverageList"] == ["fault", "topup"]
    assert (tmp_path / "step/stuck_at_topup/fault_tv.json").read_bytes() == original
    assert coverage.read_bytes() == cov                       # Step 74's coverage record is Fault's
    assert "1 vectors appended" in detail and "0 mismatches" in detail


@pytest.mark.parametrize("data", [{"stuck_at_ge_target": True}, {"stuck_at_ge_target": None}, {}])
def test_step_hook_runs_only_when_a_declared_target_is_missed(tmp_path, hook, data):
    source, _, seen, _ = hook
    original = source.read_bytes()
    assert _hook(tmp_path, data) == ""
    assert source.read_bytes() == original and not seen and not (tmp_path / "step").exists()


def _assert_untouched(tmp_path, source, coverage, original, cov, detail):
    assert source.read_bytes() == original and coverage.read_bytes() == cov
    assert not (tmp_path / "step/stuck_at_topup/fault_tv.json").exists()
    assert detail.startswith("Deterministic top-up not applied")
    report = json.loads((tmp_path / "step/stuck_at_topup/stuck_at_topup.json").read_text())
    assert report["status"] in ("NOT_MEASURED", "NOT_APPLIED") and not report.get("applied")
    return report


@pytest.mark.parametrize("replayed", [
    {"verdict": "FAIL", "good_machine_errors": 3, "vector_count": 1},
    {"verdict": "PASS", "good_machine_errors": 0, "vector_count": 0},
    {"verdict": "NOT_MEASURED", "detail": "no replay results"}])
def test_step_hook_publishes_nothing_the_native_replay_does_not_reproduce(tmp_path, hook, replayed):
    source, coverage, _, monkeypatch = hook
    original, cov = source.read_bytes(), coverage.read_bytes()
    monkeypatch.setattr(flow_atpg, "_native_topup_replay", lambda *args: replayed)
    report = _assert_untouched(tmp_path, source, coverage, original, cov, _hook(tmp_path, MISSED))
    assert report["status"] == "NOT_APPLIED" and report["native_replay"] == replayed


@pytest.mark.parametrize("where", ["topup", "replay", "libraries", "publish"])
def test_step_hook_exception_leaves_step_74_unchanged(tmp_path, hook, where):
    source, coverage, _, monkeypatch = hook
    original, cov = source.read_bytes(), coverage.read_bytes()

    def boom(*args, **kwargs):
        raise RuntimeError("injected")
    if where == "topup":
        monkeypatch.setattr(topup, "topup", boom)
    elif where == "replay":
        monkeypatch.setattr(flow_atpg, "_native_topup_replay", boom)
    elif where == "libraries":
        monkeypatch.setattr(flow_atpg, "_atpg_libraries", boom)
    else:
        monkeypatch.setattr(flow_atpg.os, "replace", boom)
    report = _assert_untouched(tmp_path, source, coverage, original, cov, _hook(tmp_path, MISSED))
    assert "injected" in report["detail"]


# --- redundancy proof (AEC-Q100-007 TYPE 1) on the unconstrained frame
# r = a | (a & b): the AND2's b pin is redundant. Each other block has a fault that a one-capture frame with
# every input free misses or mis-models, and that must stay in the denominator:
#   fr: reset-only. Its clear, data and scan data all come from rn = rst_n & y, and its output is seen only at
#       unload, so a capture edge cannot tell RN sa1 or y sa1 apart; a reset pulse with no clock edge (load 1,
#       clear, unload) can.
#   fs: scan-enable-only. fs.SI is seen only when se moves to 1.
#   p0: pad-only. pa reaches nothing but the pad output; the pad's OE and its tie are read by no function.
#   fg: gated clock. en decides when fg captures.
REDUNDANCY_NETLIST = '''module top(clk, rst_n, se, si, a, b, x, y, en, r, p);
input clk;
input rst_n;
input se;
input si;
input a;
input b;
input x;
input y;
input en;
output r;
output p;
wire ab, rn, dr, qr, qs, pa, on, gclk, qg;
AND2 g3 (.A(a), .B(b), .Z(ab));
OR2 g4 (.A(a), .B(ab), .Z(r));
AND2 ga (.A(rst_n), .B(y), .Z(rn));
AND2 gd (.A(rn), .B(x), .Z(dr));
SDFFRN fr (.CLK(clk), .RN(rn), .SE(se), .SI(dr), .D(dr), .Q(qr));
SDFFRN fs (.CLK(clk), .RN(rst_n), .SE(se), .SI(si), .D(x), .Q(qs));
AND2 gp (.A(a), .B(x), .Z(pa));
TIEH h0 (.Z(on));
BIPAD p0 (.A(pa), .OE(on), .IE(on), .PAD(p));
AND2 gg (.A(clk), .B(en), .Z(gclk));
SDFFRN fg (.CLK(gclk), .RN(rst_n), .SE(se), .SI(qs), .D(b), .Q(qg));
endmodule
'''
REFUSED = {"fr.RN sa1": "asynchronous", "ga.B sa1": "asynchronous", "rst_n sa1": "asynchronous",
           "p0.OE sa0": "no Liberty function", "h0.Z sa0": "no Liberty function",
           "gg.B sa0": "clock pin", "clk sa0": "clock pin", "fg.CLK sa1": "clock pin"}


def _prove(liberty, tmp_path, faults, netlist=REDUNDANCY_NETLIST):
    return topup.redundancy_proof(netlist, "top", liberty, faults, work=tmp_path)


def test_faults_outside_the_frame_model_stay_in(liberty, tmp_path, monkeypatch):
    asked = []
    monkeypatch.setattr(topup, "sat_solver", lambda: "/nowhere/kissat")
    monkeypatch.setattr(topup, "solver_version", lambda solver: "stub")
    monkeypatch.setattr(topup, "solve", lambda *args: asked.append(args) or ("UNSAT", None))
    report = _prove(liberty, tmp_path, sorted(REFUSED))
    assert report["status"] == "PASS" and report["redundant"] == {} and not asked
    assert {fault: next(word for word in REFUSED.values() if word in why)
            for fault, why in report["refused"].items()} == REFUSED


def _satisfiable(clauses, count):
    """Exhaustive check of a toy CNF (independent of the image's solver)."""
    assert count <= 20
    return any(all(any(((row >> (abs(lit) - 1)) & 1) == (lit > 0) for lit in clause) for clause in clauses)
               for row in range(1 << count) if row & 1)


def test_reset_only_fault_would_pass_a_clocked_frame_alone(liberty):
    """Why the asynchronous refusal is needed: the clocked miter of fr.RN sa1 has no solution, yet a reset
    pulse with no clock edge detects it."""
    model = topup.Model(REDUNDANCY_NETLIST, "top", topup.liberty_cells(liberty), None, fixed={})
    index = {site: position for position, site in enumerate(model.sites)}
    clauses, count, _, _ = topup.miter(model, 2 * index["fr.RN"] + 1, {})
    assert not _satisfiable(clauses, count)
    clauses, count, _, _ = topup.miter(model, 2 * index["g3.A"] + 1, {})     # the check itself can say SAT
    assert _satisfiable(clauses, count)


@pytest.mark.parametrize("answer", ["UNKNOWN", "missing"])
def test_no_solver_answer_excludes_nothing(liberty, tmp_path, monkeypatch, answer):
    if answer == "missing":
        monkeypatch.setattr(topup, "sat_solver", lambda: None)
    else:
        monkeypatch.setattr(topup, "sat_solver", lambda: "/nowhere/kissat")
        monkeypatch.setattr(topup, "solver_version", lambda solver: "stub")
        monkeypatch.setattr(topup, "solve", lambda *args: ("UNKNOWN", "kissat exited -9"))
    report = _prove(liberty, tmp_path, ["g3.B sa0", "g3.B sa1"])
    assert report["redundant"] == {}
    assert report["status"] == ("NOT_MEASURED" if answer == "missing" else "PASS")
    if answer == "UNKNOWN":
        assert set(report["refused"]) == {"g3.B sa0", "g3.B sa1"}


def test_unknown_source_excludes_nothing(liberty, tmp_path, monkeypatch):
    monkeypatch.setattr(topup, "sat_solver", lambda: "/nowhere/kissat")
    monkeypatch.setattr(topup, "solver_version", lambda solver: "stub")
    monkeypatch.setattr(topup, "solve", lambda *args: ("UNSAT", None))
    netlist = REDUNDANCY_NETLIST.replace(".A(a), .B(ab), .Z(r)", ".A(open), .B(ab), .Z(r)")
    report = _prove(liberty, tmp_path, ["g3.B sa0", "g4.B sa0"], netlist)
    assert report["redundant"] == {} and all("unknown source" in why for why in report["refused"].values())


def test_unsupported_design_excludes_nothing(liberty, tmp_path, monkeypatch):
    monkeypatch.setattr(topup, "sat_solver", lambda: "/nowhere/kissat")
    monkeypatch.setattr(topup, "solver_version", lambda solver: "stub")
    netlist = REDUNDANCY_NETLIST.replace("endmodule", "LATCH l0 (.E(a), .D(b), .Q());\nendmodule")
    report = _prove(liberty, tmp_path, ["g3.B sa0"], netlist)
    assert report["status"] == "NOT_MEASURED" and report["redundant"] == {} and "latch" in report["detail"]


def _solver(monkeypatch, which):
    """The image's solver, or the exhaustive toy check standing in for it (runs anywhere)."""
    if which == "image":
        if not (shutil.which("kissat") or shutil.which("cadical")):
            pytest.skip("no image SAT solver")
        return
    monkeypatch.setattr(topup, "sat_solver", lambda: "kissat")
    monkeypatch.setattr(topup, "solver_version", lambda solver: "exhaustive")
    monkeypatch.setattr(topup, "solve", lambda solver, clauses, count, work:
                        ("SAT", {}) if _satisfiable(clauses, count) else ("UNSAT", None))


@pytest.mark.parametrize("which", ["image", "exhaustive"])
def test_redundant_faults_are_proven_and_testable_ones_are_not(liberty, tmp_path, monkeypatch, which):
    _solver(monkeypatch, which)
    testable = ["g3.A sa1", "g3.Z sa1", "fs.SI sa0", "fs.SI sa1", "gp.A sa0", "gp.Z sa1", "p sa0", "fs.SE sa1"]
    redundant = ["g3.B sa0", "g3.B sa1", "g3.A sa0", "g3.Z sa0", "g4.B sa0"]
    report = _prove(liberty, tmp_path, redundant + testable)
    assert report["status"] == "PASS" and report["solver"] in ("kissat", "cadical") and report["solver_version"]
    assert sorted(report["redundant"]) == sorted(redundant), report
    assert report["testable"] == len(testable) and report["refused"] == {}


@pytest.mark.parametrize("which", ["image", "exhaustive"])
def test_a_constant_pad_output_is_proven_tied(liberty, tmp_path, monkeypatch, which):
    _solver(monkeypatch, which)
    netlist = REDUNDANCY_NETLIST.replace(".A(pa), .OE(on)", ".A(1'b0), .OE(on)")
    report = _prove(liberty, tmp_path, ["p sa0", "p sa1", "p0.PAD sa0"], netlist)
    assert sorted(report["redundant"]) == ["p sa0", "p0.PAD sa0"] and report["testable"] == 1


# --- the proof reads only a netlist the Model reads in full. Each statement below gives ab a second reader,
# output yo, that the Model would skip: g3's faults, seen at yo (a = b = 1 -> yo = 1), would come out redundant.
def _with_reader(statement):
    netlist = REDUNDANCY_NETLIST.replace("module top(clk,", "module top(yo, clk,")
    return netlist.replace("output p;", "output p;\noutput yo;").replace("endmodule", statement + "\nendmodule")


READER_FAULTS = ["g3.Z sa0", "g3.Z sa1", "g3.B sa0", "g3.B sa1"]


@pytest.mark.parametrize("statement", ["assign yo = ab & a;", "assign yo = ~ab;", "assign yo = {ab};",
                                       "wire yw = ab & a;\nassign yo = yw;",
                                       "AND2 #() gx (.A(ab), .B(a), .Z(yo));"])
def test_a_statement_the_model_does_not_read_excludes_nothing(liberty, tmp_path, monkeypatch, statement):
    _solver(monkeypatch, "exhaustive")
    report = _prove(liberty, tmp_path, READER_FAULTS, _with_reader(statement))
    assert report["status"] == "NOT_MEASURED" and report["redundant"] == {}
    assert "netlist statement not modelled" in report["detail"]


def test_a_plain_assign_reader_is_read(liberty, tmp_path, monkeypatch):
    _solver(monkeypatch, "exhaustive")
    report = _prove(liberty, tmp_path, READER_FAULTS, _with_reader("// yo follows ab\nassign yo = ab; /* kept */"))
    assert report["status"] == "PASS" and report["redundant"] == {} and report["testable"] == 4


def test_cells_inside_a_block_comment_are_not_modelled(liberty, tmp_path, monkeypatch):
    """gy reads ab and the undriven net n, so g3's faults read an unknown source and stay in. Modelled, the
    commented cells would tie n to 0, block gy and make the faults redundant."""
    _solver(monkeypatch, "exhaustive")
    netlist = _with_reader("AND2 gy (.A(ab), .B(n), .Z(yo));\n/*\nTIEH t9 (.Z(m));\nINV i9 (.I(m), .ZN(n));\n*/")
    report = _prove(liberty, tmp_path, READER_FAULTS, netlist)
    assert report["status"] == "PASS" and report["redundant"] == {}
    assert "g3.B sa1" in report["refused"] and all("unknown source" in why for why in report["refused"].values())


@pytest.mark.parametrize("expr", ["~ab", "ab & a", "ab"])
def test_named_pin_reader_must_be_a_model_bit(liberty, tmp_path, monkeypatch, expr):
    _solver(monkeypatch, "exhaustive")
    report = _prove(liberty, tmp_path, READER_FAULTS, _with_reader(f"AND2 gx (.A({expr}), .B(a), .Z(yo));"))
    assert report["redundant"] == {}
    if expr == "ab":
        assert report["status"] == "PASS" and report["testable"] == 4
    else:
        assert report["status"] == "NOT_MEASURED"


@pytest.mark.parametrize("expr", ["ab", "ab[00]", "ab[1]", "ab[0]"])
@pytest.mark.parametrize("reader", ["assign yo = {};", "AND2 gx (.A({}), .B(a), .Z(yo));"])
def test_vector_reader_requires_an_exact_bit(liberty, tmp_path, monkeypatch, reader, expr):
    _solver(monkeypatch, "exhaustive")
    text = _with_reader(reader.format(expr)).replace("wire ab,", "wire [0:0] ab;\nwire")
    text = text.replace(".Z(ab)", ".Z(ab[0])").replace(".B(ab)", ".B(ab[0])")
    report = _prove(liberty, tmp_path, READER_FAULTS, text)
    assert report["redundant"] == {}
    if expr == "ab[0]":
        assert report["status"] == "PASS" and report["testable"] == 4
    else:
        assert report["status"] == "NOT_MEASURED"
