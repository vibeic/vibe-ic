"""Step 73 default screen: held (never excited) sites and the OpenSTA slack rule per fault class."""
import json
import re
from pathlib import Path

import pytest

import production_test_fault_grade as grader
import sdd_sta_screen as screen


def _cycle(period, events):
    return {"period": f"{period}ns", "pins": [{"name": name, "events": [{"time": f"{t}ns", "event": e} for t, e in items]}
                                             for name, items in events.items()]}


def _program():
    """Three 80 ns shift cycles, two 40 ns capture cycles, three shift cycles; rst held high."""
    shift = lambda: _cycle(80, {"clk": [(0, "D"), (40, "U"), (60, "D")], "se": [(0, "U")], "si": [(5, "D")],
                                "rst": [(0, "U")], "tm": [(0, "D")], "so": [(30, "L")]})
    capture = lambda: _cycle(40, {"clk": [(0, "D"), (20, "U"), (30, "D")], "se": [(0, "D")], "si": [(5, "U")],
                                  "rst": [(0, "U")], "tm": [(0, "D")], "so": [(10, "H")]})
    signals = [{"name": n, "role": "In"} for n in ("clk", "se", "si", "rst", "tm")] + [{"name": "so", "role": "Out"}]
    return {"signals": signals, "cycles": [shift(), shift(), shift(), capture(), capture(), shift(), shift(), shift()]}


SCAN = {"controls": {"clock": "clk", "scan_enable": "se"}, "shift_value": 1}


def test_held_ports_are_inputs_driven_at_one_level():
    native = _program()
    assert grader.held_ports(native) == {"rst": 1, "tm": 0}
    native["cycles"][4]["pins"][3]["events"][0]["event"] = "N"   # rst once driven unknown
    assert grader.held_ports(native) == {"tm": 0}


def test_scan_enable_mode_times_the_tightest_change_to_the_next_edge():
    modes = screen._tester_constraints(_program(), SCAN, "rst")
    assert set(modes) == {"capture", "shift", "scan_enable"}
    enable = "[get_ports [list {se}]]"
    assert f"set_case_analysis 0 {enable}" in modes["capture"]
    assert f"set_case_analysis 1 {enable}" in modes["shift"]
    # se falls at 240 ns (capture edge at 260) and rises at 320 ns (shift edge at 360): a 20 ns
    # window on the 40 ns capture clock is an input delay of 20 ns.
    assert f"set_input_delay -clock tester -max 20 {enable}" in modes["scan_enable"]
    assert not any(line.startswith("set_case_analysis") and line.endswith(enable) for line in modes["scan_enable"])
    assert [line for line in modes["scan_enable"] if not line.endswith(enable)] == \
        [line for line in modes["capture"] if not line.endswith(enable)]


LIBERTY = {
    "BUF": {"outputs": {"Z"}, "reads": {"Z": {"I"}}, "inouts": set(), "constant_outputs": {}, "sequential": False},
    "INV": {"outputs": {"ZN"}, "reads": {"ZN": {"I"}}, "inouts": set(), "constant_outputs": {}, "sequential": False},
    "AND2": {"outputs": {"Z"}, "reads": {"Z": {"A1", "A2"}}, "inouts": set(), "constant_outputs": {},
             "sequential": False},
    "TIEL": {"outputs": {"ZN"}, "reads": {"ZN": set()}, "inouts": set(), "constant_outputs": {"ZN": 0},
             "sequential": False},
    "DFF": {"outputs": {"Q"}, "reads": {"Q": {"D", "CLK", "RN"}}, "inouts": set(), "constant_outputs": {},
            "sequential": True, "asynchronous_inputs": {"RN"}, "clock_inputs": {"CLK"}},
    # A bidirectional pad: supply pins are inouts the netlist leaves unconnected.
    "PADIO": {"outputs": {"PAD", "Y", "VDD"}, "reads": {"PAD": {"A", "OE"}, "Y": {"PAD", "IE"}, "VDD": {"A", "OE", "IE"}},
              "inouts": {"PAD", "VDD"}, "constant_outputs": {}, "sequential": False},
}
NETLIST = """module top (rst, tm, a, clk, y);
input rst;
input tm;
input a;
input clk;
output y;
wire n1, n2, n3, n4, n5, n6, q;
BUF b1 (.I(rst), .Z(n1));
INV i1 (.I(n1), .ZN(n3));
AND2 g1 (.A1(n1), .A2(a), .Z(n2));
TIEL t1 (.ZN(n4));
AND2 g2 (.A1(n4), .A2(tm), .Z(n5));
DFF f1 (.D(n2), .CLK(clk), .RN(n3), .Q(q));
BUF b2 (.I(q), .Z(n6));
assign y = n5;
endmodule
"""


def test_held_sites_follow_held_inputs_and_ties_through_combinational_cells():
    held = grader.held_sites(NETLIST, "top", LIBERTY, {"rst": 1, "tm": 0})
    _, sites = grader.fault_sites(NETLIST, "top")
    assert sorted(set(sites) & held) == sorted([
        "rst", "tm", "y", "b1.I", "b1.Z", "i1.I", "i1.ZN", "g1.A1", "t1.ZN", "g2.A1", "g2.A2", "g2.Z", "f1.RN"])
    # Not held: toggling inputs, their fanout and every sequential output.
    assert not held & {"a", "clk", "g1.A2", "g1.Z", "f1.D", "f1.Q", "b2.I", "b2.Z"}
    # A second driver that is not held, or a cell without Liberty facts on the net, voids it.
    multi = NETLIST.replace("TIEL t1 (.ZN(n4));", "TIEL t1 (.ZN(n4));\nBUF b3 (.I(a), .Z(n1));")
    assert "g1.A1" not in grader.held_sites(multi, "top", LIBERTY, {"rst": 1, "tm": 0})
    blind = NETLIST.replace("TIEL t1 (.ZN(n4));", "TIEL t1 (.ZN(n4));\nMYSTERY m1 (.X(n1));")
    assert not grader.held_sites(blind, "top", LIBERTY, {"rst": 1, "tm": 0}) & {"b1.Z", "i1.ZN", "f1.RN"}
    assert grader.held_sites(NETLIST, "top", LIBERTY, {}) >= {"t1.ZN", "g2.A1"}
    # A tied-off output pad keeps its port constant; an input pad passes a held port through.
    pads = NETLIST.replace("output y;", "output y;\noutput miso;").replace("module top (rst,", "module top (miso, rst,")
    pads = pads.replace("TIEL t1 (.ZN(n4));", "TIEL t1 (.ZN(n4));\nPADIO p1 (.A(n4), .OE(n4), .IE(n4), .PAD(miso));\n"
                        "PADIO p2 (.A(n4), .OE(n4), .IE(a), .PAD(rst), .Y(n7));\nPADIO p3 (.A(a), .OE(n4), .IE(n4), .PAD(miso2));")
    held = grader.held_sites(pads, "top", LIBERTY, {"rst": 1, "tm": 0})
    assert {"miso", "p1.PAD", "p2.PAD"} <= held and not held & {"p2.Y", "p3.PAD"}
    assert "g2.Z" not in grader.held_sites(NETLIST, "top", LIBERTY, {})


SITES = ["d1.D", "d2.D", "d3.D", "d4.D", "se1.SE", "rn1.RN", "ck1.CLK", "si1.SI", "held.Z"]
CLASSES = {
    "d1.D": "data", "d2.D": "data", "d3.D": "data", "d4.D": "data", "si1.SI": "scan_path", "held.Z": "data",
    "se1.SE": "control", "rn1.RN": "control", "ck1.CLK": "clock"}
SLACKS = {  # mode -> pin -> OpenSTA result
    "capture": {"d1/D": "10.0", "d2/D": "4.4", "d3/D": "UNRESOLVED", "d4/D": "NO_PATH", "se1/SE": "50.0",
                "si1/SI": "60.0", "rn1/RN": "NO_PATH", "held/Z": "NO_PATH"},
    "shift": {"d1/D": "30.0", "d2/D": "40.0", "d3/D": "30.0", "d4/D": "NO_PATH", "se1/SE": "50.0",
              "si1/SI": "70.0", "rn1/RN": "NO_PATH", "held/Z": "NO_PATH"},
    "scan_enable": {"se1/SE": "19.5", "rn1/RN": "NO_PATH"},
}


def _fake_sta(monkeypatch, tmp_path, slacks=SLACKS):
    asked = {}

    def run(command, **_):
        script = Path(command[-1]).read_text()
        mode = re.search(r"sta-(\w+)\.tcl", command[-1])[1]
        pins = re.search(r"set sites \[list (.*)\]", script)[1].replace("{", "").replace("}", "").split()
        asked[mode] = pins
        out = re.search(r"set out \[open \{(.*?)\} w\]", script)[1]
        Path(out).write_text("".join(f"{pin}\t{slacks[mode][pin]}\n" for pin in pins))

    monkeypatch.setattr(screen.subprocess, "run", run)
    monkeypatch.setattr(screen, "_tester_constraints", lambda *_: {mode: [] for mode in ("capture", "shift", "scan_enable")})
    monkeypatch.setattr(screen, "fill_sdf_triples", lambda text, _mtm: text)
    sdf = tmp_path / "chip.sdf"
    sdf.write_text("(DELAYFILE)")
    return asked, {"path": sdf, "mtm": "TYPICAL"}


def _classes(reasons=None):
    return {site: {"class": kind, "reason": (reasons or {}).get(site, "functional fanout")}
            for site, kind in CLASSES.items()}


def test_slack_rule_per_class(monkeypatch, tmp_path):
    asked, sdf = _fake_sta(monkeypatch, tmp_path)
    classes = _classes({"rn1.RN": "reaches an asynchronous set or reset pin"})
    ids, slack = screen.screened_faults(tmp_path, "net.v", "top", [], {}, SITES, classes, {"held.Z"}, sdf, 4000,
                                        SCAN, "rst")
    index = {site: i for i, site in enumerate(SITES)}
    # d1, si1 and se1 clear 4.692 ns in every required mode.
    assert sorted(ids) == sorted(f for s in ("d1.D", "si1.SI", "se1.SE") for f in (2 * index[s], 2 * index[s] + 1))
    assert slack == {"d1.D": {"capture": 10.0, "shift": 30.0}, "si1.SI": {"capture": 60.0, "shift": 70.0},
                     "se1.SE": {"capture": 50.0, "shift": 50.0, "scan_enable": 19.5}}
    # d2 (4.4 ns < 4 ns + 0.692 ns reserve), d3 (unresolved in one mode) and d4 (no path) are simulated.
    # Clock, asynchronous-reaching and excluded sites are never timed; scan enable times only scan-enable sites.
    assert asked["scan_enable"] == ["se1/SE"]
    assert not {"ck1/CLK", "rn1/RN", "held/Z"} & {pin for pins in asked.values() for pin in pins}


@pytest.mark.parametrize("slack, clears", [("4.600", False), ("4.692", False), ("4.693", True)])
def test_observed_reserve_keeps_the_boundary_in_simulation(tmp_path, monkeypatch, slack, clears):
    assert screen._RESERVE_NS == 0.692
    assert "Observed" in screen._RESERVE_BASIS
    slacks = {mode: dict(pins) for mode, pins in SLACKS.items()}
    slacks["capture"]["d1/D"] = slack
    _, sdf = _fake_sta(monkeypatch, tmp_path, slacks)
    ids, measured = screen.screened_faults(tmp_path, "net.v", "top", [], {}, SITES, _classes(), set(), sdf,
                                           4000, SCAN, "rst")
    assert (0 in ids, 1 in ids, "d1.D" in measured) == (clears,) * 3


def test_a_defect_larger_than_the_slack_is_never_screened(monkeypatch, tmp_path):
    _, sdf = _fake_sta(monkeypatch, tmp_path)
    ids, slack = screen.screened_faults(tmp_path, "net.v", "top", [], {}, SITES, _classes(), set(), sdf, 30000,
                                        SCAN, "rst")
    # Only slacks above 30.692 ns in every mode survive: si1 (70 ns). d1 has 10 ns at capture.
    assert slack == {"si1.SI": {"capture": 60.0, "shift": 70.0}}
    ids, slack = screen.screened_faults(tmp_path, "net.v", "top", [], {}, SITES, _classes(), set(), sdf, 70000,
                                        SCAN, "rst")
    assert ids == [] and slack == {}


def test_screen_and_not_excited_faults_stay_undetected_in_the_population(monkeypatch, tmp_path):
    _, sdf = _fake_sta(monkeypatch, tmp_path)
    monkeypatch.setattr(grader, "held_sites", lambda *_: {"held.Z", "rn1.RN"})
    monkeypatch.setattr(grader, "held_ports", lambda _: {})
    # The program holds this observable branch, but the design does not tie it.
    design = NETLIST.replace("assign y = n5;", "BUF held (.I(tm), .Z(y));")
    quiet, ids, slack = grader.small_delay_screen(tmp_path, design, "net.v", "top", LIBERTY, [], {}, SITES,
                                                  _classes(), ["rn1.RN"], sdf, 4000, SCAN, "rst")
    index = {site: i for i, site in enumerate(SITES)}
    # A held site is not excited, never slack-screened; rn1 is unmodeled and left to the grade.
    assert quiet == [2 * index["held.Z"], 2 * index["held.Z"] + 1]
    assert "held.Z" not in slack and not set(quiet) & set(ids)
    booked = grader.book_not_excited({}, quiet, source="held by the program")
    assert booked["not_excited_fault_ids"] == quiet and booked["not_excited"]["sources"][0]["faults"] == 2
    report = {"model": "transition", "faults": 2 * len(SITES), "sta_screened_fault_ids": ids,
              "not_excited_fault_ids": quiet}
    skipped = {*ids, *quiet}
    spans = list(grader._unscreened_spans(0, 2 * len(SITES) - 1, skipped))
    records = [(0, [(str(f), "1" if f == 2 else "0", "1" if f == 2 else "0", "0", "1", "2", "1" if f == 2 else "0")
                    for f in range(first, last + 1)]) for first, last in spans]
    grade = grader._fault_report(report, SITES, {"rows": 1, "times_ps": [10], "preload_cycles": 1,
                                               "readback_strobes": 1}, "2", False, spans, records, [], "vvp",
                                 tmp_path / "grade.vvp")
    assert grade["status"] == "PASS" and grade["faults"] == 18 and grade["detected"] == 1
    assert grade["undetected"] == 17 and grade["fault_coverage_pct"] == 100 / 18
    # Counting rule: a screened or not-excited fault is NOT DETECTED in the original denominator. It is never moved
    # to an undetectable or excluded class (a port the test holds is a test limit, not a design property).
    names = {grader.transition_fault_name(SITES, f) for f in skipped}
    assert names <= set(grade["classes"]["undetected"])
    assert all(not names & set(members) for kind, members in grade["classes"].items() if kind != "undetected")
    assert grade["detected"] + grade["possibly_detected"] + grade["undetected"] == grade["faults"] == 2 * len(SITES)


@pytest.mark.parametrize("target", [None, 2.0, 10.0])
def test_a_missed_floor_simulates_every_fault(monkeypatch, tmp_path, target):
    import flow_atpg

    grade_dir = tmp_path / "serial/sdd_fault_grade"
    grade_dir.mkdir(parents=True)
    (grade_dir / "production_test_grade.json").write_text(json.dumps(
        {"pattern_set": str(tmp_path / "expanded.json"), "sta_screened_fault_ids": [3], "not_excited_fault_ids": []}))
    monkeypatch.setattr(flow_atpg, "coverage_target", lambda *_: target)
    calls = []

    def regrade(expanded, work, **options):
        calls.append((expanded, work, options["sta_screen"]))
        work.mkdir()
        return {"production_test_transition_coverage_lower": 4.0}, [{"status": "PASS"}], "all simulated"

    monkeypatch.setattr(flow_atpg, "_grade_production_set", regrade)
    graded = {"production_test_transition_coverage_lower": 3.0}
    missed = flow_atpg._screen_misses_floor(tmp_path, graded, grade_dir)
    assert missed is (target == 10.0)
    if missed:
        result = flow_atpg._unscreened_small_delay(grade_dir, None, {"sta_screen": True})
        assert calls == [(tmp_path / "expanded.json", grade_dir.resolve(), False)]
        assert (tmp_path / "serial/sdd_fault_grade_screened/production_test_grade.json").is_file()
        assert result[2].startswith("The static screen left")
        refused = flow_atpg._unscreened_small_delay(grade_dir, object(), {"sta_screen": True})
        assert refused[1][0]["status"] == "NOT_MEASURED" and "VIBEIC_SDD_SHARD_SCREEN=off" in refused[2]
        assert "tool option" not in refused[2]  # only a switch the user can set
    (grade_dir / "production_test_grade.json").write_text(json.dumps({"sta_screened_fault_ids": []}))
    assert flow_atpg._screen_misses_floor(tmp_path, graded, grade_dir) is False


def test_only_the_screen_triggers_the_full_grade(monkeypatch, tmp_path):
    """The monitored not-excited control books faults with or without the screen, so its booking
    alone never reruns the grade; a held booking or a slack-screened fault does."""
    import flow_atpg

    monkeypatch.setattr(flow_atpg, "coverage_target", lambda *_: 10.0)
    graded = {"production_test_transition_coverage_lower": 3.0}
    grade_dir = tmp_path / "sdd_fault_grade"
    grade_dir.mkdir()

    def booked(*sources):
        report = {"sta_screened_fault_ids": []}
        for source, ids in sources:
            grader.book_not_excited(report, ids, source=source)
        (grade_dir / "production_test_grade.json").write_text(json.dumps(report))
        return flow_atpg._screen_misses_floor(tmp_path, graded, grade_dir)

    assert booked(("monitored fault-free control", [4, 5])) is False
    assert booked(("monitored fault-free control", [4, 5]), (grader.HELD_SOURCE, [])) is False
    assert booked(("monitored fault-free control", [4, 5]), (grader.HELD_SOURCE, [6])) is True


def test_step_73_screens_by_default(monkeypatch, tmp_path):
    import flow_atpg
    import flow_native_adapters

    seen = []
    monkeypatch.setattr(flow_native_adapters.tempfile, "current_run", lambda *_args, **_kwargs: tmp_path / "run")
    monkeypatch.setattr(flow_atpg, "small_delay", lambda *_, **options: seen.append(options) or {})
    (tmp_path / "run/out").mkdir(parents=True)
    for tool, expected in (({}, True), ({"sta_screen": True}, True), ({"sta_screen": False}, False)):
        flow_native_adapters.execute(tmp_path, tmp_path / "out", {"adapter": "small_delay_atpg", **tool}, "ic",
                                     state={}, config={})
        assert seen[-1]["sta_screen"] is expected


def test_report_states_the_counts_by_basis():
    import sdd_report

    text = "\n".join(sdd_report.descriptions({"sdd_native_sta_screen": {
        "screened_faults": 5, "not_excited_faults": 2, "simulated_faults": 7}}))
    assert "STA screen: screened=5, not excited=2, simulated=7" in text


def test_only_a_constant_output_may_stay_unconstrained():
    listed = "Warning: There is 1 unconstrained endpoint.\n  spi_miso\nStartpoint: f1 (rising edge-triggered)\n"
    assert not screen._incomplete(listed, {"spi_miso"})   # a tied-off pad output lies on no site's path
    assert screen._incomplete(listed, set())
    assert screen._incomplete("Warning: There are 2 unconstrained endpoints.\n  spi_miso\n  y\n", {"spi_miso"})
    assert screen._incomplete("Error: unknown port\n", {"spi_miso"})
    assert screen._incomplete("Warning: missing set_input_delay on a\n", set())
    assert not screen._incomplete("Startpoint: f1\nslack (MET)\n", set())


def test_unproven_no_path_and_missing_scan_enable_mode_never_screen(monkeypatch, tmp_path):
    slacks = {mode: dict(pins) for mode, pins in SLACKS.items()}
    slacks["capture"]["si1/SI"] = "NO_PATH"
    _, sdf = _fake_sta(monkeypatch, tmp_path, slacks)
    monkeypatch.setattr(screen, "_tester_constraints", lambda *_: {"shift": [], "capture": []})
    ids, slack = screen.screened_faults(tmp_path, "net.v", "top", [], {}, SITES, _classes(), set(), sdf,
                                        4000, SCAN, "rst")
    assert ids == [0, 1] and set(slack) == {"d1.D"}


def test_boundary_intervals_constrain_both_modes():
    native = _program()
    # Last shift launch at 200 ns. Capture now starts at 210 ns, first edge at 230 ns.
    native["cycles"][2]["period"] = "50ns"
    for cycle in native["cycles"][:3] + native["cycles"][5:]:
        cycle["pins"][0]["events"][2]["time"] = "45ns"
    constraints = screen._tester_constraints(native, SCAN, "rst")
    assert all("-period 30" in lines[0] for lines in constraints.values())


def test_structural_exclusions_never_held_or_slack_screened(monkeypatch, tmp_path):
    sites = ["t1.ZN", "b2.Z", "y"]
    classes = {s: {"class": "data", "reason": "functional fanout"} for s in sites}
    monkeypatch.setattr(grader, "held_ports", lambda _: {})
    asked, sdf = _fake_sta(monkeypatch, tmp_path, {mode: {"y": "10"} for mode in ("shift", "capture")})
    netlist = NETLIST.replace("assign y = n5;", "assign y = a;")
    for held in ({"t1.ZN", "b2.Z"}, set()):
        monkeypatch.setattr(grader, "held_sites", lambda *_: held)
        quiet, ids, _ = grader.small_delay_screen(tmp_path, netlist, "net.v", "top", LIBERTY, [], {}, sites,
                                                 classes, [], sdf, 4000, SCAN, "rst")
        assert quiet == [] and ids == [4, 5]
        assert asked == {"capture": ["y"], "shift": ["y"]}


@pytest.mark.parametrize("screened,expected", [([], False), ([3], True)])
def test_compaction_replays_the_witness_screen(monkeypatch, tmp_path, screened, expected):
    import flow_atpg
    import sdd_pattern_select
    from types import SimpleNamespace

    (tmp_path / "input").mkdir()
    (tmp_path / "input/sdd_observations.json").write_text('{"loc_witnesses":"pool.json"}')
    (tmp_path / "pool.json").write_text(json.dumps({"screened": screened}))
    (tmp_path / "stil_roundtrip.json").write_text('{"readback_patterns":2}')
    seen = []

    def serial(project, candidate, **kwargs):
        decoded = candidate / "serial/native_transition_serial_readback/native_stil_expanded.json"
        decoded.parent.mkdir(parents=True)
        decoded.write_text("{}")
        return "", []

    def grade(decoded, work, **options):
        seen.append(options["sta_screen"])
        work.mkdir()
        (work / "production_test_grade.json").write_text("{}")
        return {}, [], ""

    def compact(source, replay, *, pattern_count):
        replay([1])
        return SimpleNamespace(patterns=[1])

    monkeypatch.setattr(flow_atpg, "_serial_stil", serial)
    monkeypatch.setattr(flow_atpg, "_grade_production_set", grade)
    monkeypatch.setattr(sdd_pattern_select, "compact", compact)
    options = {"config": {}, "state": {}, "parallel_scan": True, "sta_screen": True}
    selected, _ = flow_atpg._compact_small_delay(tmp_path, tmp_path, tmp_path / "expanded.json", {}, options)
    assert selected and seen == [expected] and options["sta_screen"]


def test_screen_counts_use_fault_polarities_and_the_least_timed_slack():
    result = grader._screen_counts(SITES, _classes(), [0, 1, 14], [8], {
        "d1.D": {"capture": 10, "shift": 30}, "si1.SI": {"capture": 60, "shift": 70}})
    assert result["screened_faults_by_class"] == {"clock": 0, "data": 2, "control": 0, "scan_path": 1}
    assert result["held_faults_by_class"] == {"clock": 0, "data": 0, "control": 1, "scan_path": 0}
    assert result["minimum_screened_slack_ns"] == 10
    assert grader._screen_counts(SITES, None, [], [], {})["minimum_screened_slack_ns"] is None
