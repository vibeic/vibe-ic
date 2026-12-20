"""Static reset test: document decision, design checks, good-machine expectation, native confirmation,
serial program and read-back."""
import hashlib
import json
import shutil
import subprocess

import pytest

import scan_reset_test as subject
import serial_scan_stil

FF = {"kind": "ff", "vars": ("IQ", "IQN"), "clocked_on": "CLK", "next_state": "((D&!SE)|(SE&SI))"}
ARCS = {"recovery": 0.4, "removal": 0.6}
MODELS = {
    "BUF": {"inputs": {"I"}, "outputs": {"Z": {"function": "I"}}, "state": None, "opaque": False},
    "SDFFRN": {"inputs": {"D", "SE", "SI", "CLK", "RN"}, "outputs": {"Q": {"function": "IQ"}},
               "state": {**FF, "clear": "(!RN)"}, "opaque": False, "async_arcs": ARCS, "reset_width_ns": 0.3},
    "SDFFSN": {"inputs": {"D", "SE", "SI", "CLK", "SETN"}, "outputs": {"Q": {"function": "IQ"}},
               "state": {**FF, "preset": "(!SETN)"}, "opaque": False, "async_arcs": ARCS, "reset_width_ns": 0.3},
    "DFF": {"inputs": {"D", "CLK"}, "outputs": {"Q": {"function": "IQ"}}, "state": dict(FF), "opaque": False},
    "DFFRN": {"inputs": {"D", "CLK", "RN"}, "outputs": {"Q": {"function": "IQ"}},
              "state": {**FF, "next_state": "D", "clear": "(!RN)"}, "opaque": False, "async_arcs": ARCS, "reset_width_ns": 0.3},
}
NETLIST = """module chip (clk, rst_n, se, si, a, so);
 input clk;
 input rst_n;
 input se;
 input si;
 input a;
 output so;
 BUF b0 (.I(rst_n), .Z(r1));
 SDFFRN f0 (.D(a), .SE(se), .SI(si), .CLK(clk), .RN(r1), .Q(q0));
 SDFFSN f1 (.D(q0), .SE(se), .SI(q0), .CLK(clk), .SETN(r1), .Q(q1));
 DFF f2 (.D(q1), .CLK(clk), .Q(q2));
 assign so = q1;
endmodule
"""
CONTROLS = {"clock": "clk", "scan_enable": "se", "scan_in": "si", "scan_out": "so"}
NAMES = ["se", "si", "so"]          # the test-only pins: the clock is a functional pin too
INPUTS = ["rst_n", "se", "si", "a"]
RESET = {"signal": "rst_n", "shift_value": 1}
DOCS = ("| rst_n | input | 1 | Active-low asynchronous reset. |\n\n"
        "During scan shifting, hold the reset `rst_n` at 1. Reset assertion lasts at least two system clock periods. "
        "Reset release occurs with A high, at least 100 ns before any transaction. Reset release is stable at least "
        "10 ns before and after a rising system clock edge.\n")


def _docs(tmp_path, text):
    folder = tmp_path / "input/docs"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "design.md").write_text(text)
    return tmp_path


def _decide(tmp_path, text, inputs=INPUTS):
    return subject.decide(_docs(tmp_path, text), RESET, 40.0, controls=NAMES, inputs=inputs)


@pytest.mark.parametrize("expression, values, result", [
    ("A&B|C", {"A": 1, "B": 0, "C": 1}, 1),
    ("A B", {"A": 1, "B": None}, None),
    ("A B", {"A": 0, "B": None}, 0),
    ("!A+B'", {"A": None, "B": 0}, 1),
    ("A^B&C", {"A": 1, "B": 1, "C": 0}, 0),    # XOR binds tighter than AND: (A^B)&C
    ("(A^B)", {"A": 1, "B": None}, None),
])
def test_liberty_functions_evaluate_in_three_values_with_liberty_precedence(expression, values, result):
    assert subject.evaluate(subject.parse_function(expression), values) == result


# ----------------------------------------------------------------------------- documents
def test_the_rules_the_program_reads_are_obeyed_and_quoted(tmp_path):
    record = _decide(tmp_path, DOCS)
    assert record["assert_cycles"] == 2 and record["reset"] == {"signal": "rst_n", "active": 0}
    assert record["minimum_assertion_ns"] == 80.0
    assert record["minimum_sources"] == [
        "input/docs/design.md: Reset assertion lasts at least two system clock periods."]
    assert record["polarity_sources"] == ["input/docs/design.md: | rst_n | input | 1 | Active-low asynchronous reset."]
    assert record["release_levels"] == {"a": "1"} and record["release_bindings"] == {"a": "A"}
    assert record["release_margin_ns"] == 10.0 and record["release_quiet_ns"] == 100.0
    assert record["quiet_cycles"] == 3
    classes = {item["source"].split(": ", 1)[1]: item["class"] for item in record["parsed_rules"]}
    assert classes["During scan shifting, hold the reset `rst_n` at 1."] == "shift-only hold"
    assert classes["Reset assertion lasts at least two system clock periods."] == "functional reset rule"


# Sentences the program positively reads as forbidding the pattern: no decision overrides them.
FORBIDDING = [
    "Hold rst_n at 1 during scan shifting and capture.",
    "Hold rst_n at 1 during shifting and between patterns.",
    "Keep rst_n high for the entire test, including shift.",
    "rst_n must remain deasserted for the whole production test.",
    "The reset rst_n must not be asserted while se is used for test.",
    "rst_n is driven only by the on-board power-on reset circuit; the tester never toggles it.",
    "The reset must never be asserted during test.",
    "Hold the reset inactive during capture.",
    "Keep rst_n high whenever test_mode is 1.",
    "Hold rst_n high while clk is running.",
    "The reset must stay inactive during production test.",
    "During production test the reset is held inactive by the board.",
    "The reset signal must stay deasserted while the clock runs.",
    "Tie rst_n to the supply on the final board.",
    "Never assert the reset while clk is stopped.",
    "Reset must be asserted only while the system clock runs.",
    "The reset is not used during test.",
    "After reset release, it must not be asserted again until 1 ms has passed.",
    # a heading or a test plan around it does not hide a hold of the reset in test
    "## Reset\n\nThe reset must stay high during production test.",
    "## Reset pin\n\nrst_n is tied high on the tester.",
    "## Test plan\n\nrst_n is held high during the whole test.",
    "- Hold rst_n high for the whole production test; expect so to toggle.",
    "| reset | input | 1 | Tied high during production test. |",
]


@pytest.mark.parametrize("sentence", FORBIDDING)
def test_a_positively_read_prohibition_refuses_the_test_and_is_named(tmp_path, sentence):
    record = _decide(tmp_path, DOCS + "\n" + sentence + "\n")
    last = sentence.split("\n")[-1]
    assert record["built"] is False and "assert_cycles" not in record
    assert last[:30] in record["reason"] and last[:30] in record["refusal"]
    assert [item["class"] for item in record["parsed_rules"] if last[:30] in item["source"]] == ["forbids the test"]


# Sentences the program does not read: they neither block nor permit (the IC expert's decision
# reads them), and the record does not list them as rules.
UNREAD = [
    "The reset input is connected to the power-on reset generator on the board.",
    "The functional reset is reserved for the BIST controller.",
    "Release rst_n synchronously to the falling edge of clk.",
    "Assert rst_n while clk is running.",
    "rst_n has no effect while test_mode is high.",
    "rst_n pulses shorter than 5 ns are ignored by the input filter.",
    "Upon reset release, the clock must run for 8 cycles before se is raised.",
    "During reset, se must be held high.",
    "After reset, wait 1 ms before asserting it again.",
    "The reset clears the counters only when clk is running.",
    "Reset values are not guaranteed while se is low.",
    "With se at 0, reset behaviour is undefined.",
    "The rise time of rst_n is 2 us, set by an external RC filter.",
    "The tester drives rst_n high.",
    "The tester drives rst_n once, at power-up.",
    "Check chain shifting, capture and reset before return to normal operation as specified in production_test.md.",
    "With `se` at 0, the chip must retain all functional behaviour, reset behaviour and timing requirements in the "
    "other design documents.",
    "Outputs remain low after reset release until enabled.",
    "Reset clears the counters and the configuration registers to zero.",
]


@pytest.mark.parametrize("sentence", UNREAD)
def test_a_sentence_the_program_does_not_read_neither_blocks_nor_permits(tmp_path, sentence):
    record = _decide(tmp_path, DOCS + "\n" + sentence + "\n")
    assert record["assert_cycles"] == 2, record.get("reason")
    assert not [item for item in record["parsed_rules"] if sentence[:30] in item["source"]]


def test_a_functional_power_up_rule_is_a_minimum_not_a_prohibition(tmp_path):
    record = _decide(tmp_path, DOCS.replace("Reset assertion lasts at least two system clock periods. ", "")
                     + "Hold rst_n low for at least 120 ns at power-up.\n")
    assert record["minimum_assertion_ns"] == 120.0 and record["assert_cycles"] == 3


def test_a_minimum_comes_only_from_a_sentence_about_the_reset_assertion(tmp_path):
    record = _decide(tmp_path, DOCS.replace("Reset assertion lasts at least two system clock periods. ", "")
                     + "After reset, data_out stays low for at least 2 clock periods.\n")
    assert record["built"] is False and "minimum assertion time" in record["reason"]


@pytest.mark.parametrize("text, reason", [
    ("rst_n is an active-low asynchronous reset.\n", "minimum assertion time"),
    ("Reset assertion lasts at least two clock periods.\n", "states rst_n's active level"),
    ("rst_n is an active-high reset. Reset assertion lasts at least two clock periods.\n", "not the opposite"),
])
def test_documents_without_a_level_or_a_minimum_build_no_test_and_say_why(tmp_path, text, reason):
    record = _decide(tmp_path, text)
    assert record["built"] is False and reason in record["reason"] and "assert_cycles" not in record


def test_release_conditions_bind_to_exactly_one_pin_or_refuse_with_the_words(tmp_path):
    inputs = ["rst_n", "spi_cs_n", "spi_sclk", "spi_mosi", "scan_enable", "scan_in"]
    controls = ["scan_enable", "scan_in", "scan_out"]
    base = "rst_n is an active-low reset. Reset assertion lasts at least 80 ns. "
    record = subject.decide(_docs(tmp_path, base + "Reset release occurs with CS high and SCLK low.\n"), RESET, 40.0,
                            controls=controls, inputs=inputs)
    assert record["release_levels"] == {"spi_cs_n": "1", "spi_sclk": "0"}
    assert record["release_bindings"] == {"spi_cs_n": "CS", "spi_sclk": "SCLK"}
    for words, why in (("SPI high", "'SPI' binds to 0"), ("CHIP high", "'CHIP' binds to 0")):
        record = subject.decide(_docs(tmp_path, base + f"Reset release occurs with {words}.\n"), RESET, 40.0,
                                controls=controls, inputs=inputs)
        assert record["built"] is False and why in record["reason"]
    record = subject.decide(_docs(tmp_path, base + "Reset release occurs with CS high. Release rst_n with CS low.\n"),
                            RESET, 40.0, controls=controls, inputs=inputs)
    assert record["built"] is False and "both levels" in record["reason"]


# ----------------------------------------------------------------------------- design checks and good machine
def _build(tmp_path, netlist=NETLIST, cells=("f0", "f1"), models=MODELS, text=DOCS):
    project = _docs(tmp_path, text)
    record = subject.decide(project, RESET, 40.0, controls=NAMES, inputs=INPUTS)
    return subject.build(record, project=project, netlist_text=netlist, top="chip", models=models, cells=list(cells),
                         inputs=INPUTS, clock="clk", controls=CONTROLS, capture_level=0)


def test_the_good_machine_loads_the_opposite_of_what_the_reset_forces(tmp_path):
    record = _build(tmp_path)
    assert record["built"] is True, record.get("reason")
    pattern = record["patterns"][0]
    assert pattern["load"] == {"f0": "1", "f1": "0"} and pattern["unload"] == {"f0": "L", "f1": "H"}
    # idle, two asserted cycles, the release, three quiet cycles (100 ns at 40 ns)
    assert [frame["rst_n"] for frame in pattern["frames"]] == ["1", "0", "0", "1", "1", "1", "1"]
    assert {frame["se"] for frame in pattern["frames"]} == {"0"}
    assert {frame["a"] for frame in pattern["frames"]} == {"1"}          # "release occurs with A high"
    assert (record["cells_reset_to_0"], record["cells_reset_to_1"], record["cells_unknown"]) == (1, 1, 0)
    assert (record["liberty_recovery_ns"], record["liberty_removal_ns"]) == (0.4, 0.6)


def test_a_cell_the_reset_does_not_reach_keeps_its_load_and_a_reset_reaching_none_builds_nothing(tmp_path):
    record = _build(tmp_path, cells=("f0", "f1", "f2"))
    assert record["patterns"][0]["unload"]["f2"] == "L" and record["cells_not_reset"] == 1
    untouched = NETLIST.replace(".RN(r1)", ".RN(1'b1)").replace(".SETN(r1)", ".SETN(1'b1)")
    record = _build(tmp_path, netlist=untouched)
    assert record["built"] is False and "changes no scan cell" in record["reason"]


SYNCHRONIZER = NETLIST.replace(" BUF b0 (.I(rst_n), .Z(r1));",
                               " DFFRN s0 (.D(1'b1), .CLK(clk), .RN(rst_n), .Q(m));\n"
                               " DFFRN s1 (.D(m), .CLK(clk), .RN(rst_n), .Q(r1));")
CONTROLLER = NETLIST.replace(" DFF f2 (.D(q1), .CLK(clk), .Q(q2));", " DFFRN f2 (.D(q1), .CLK(clk), .RN(r1), .Q(q2));")


@pytest.mark.parametrize("netlist, why", [
    (SYNCHRONIZER, "not combinational logic alone"),
    (CONTROLLER, "not scan cells: ['f2']"),
])
def test_a_reset_through_a_sequential_element_or_clearing_other_state_builds_no_test(tmp_path, netlist, why):
    record = _build(tmp_path, netlist=netlist)
    assert record["built"] is False and why in record["reason"]


MACRO_READER = NETLIST.replace(" BUF b0 (.I(rst_n), .Z(r1));",
                               " HARDIP m0 (.RSTN(rst_n), .CLK(clk), .Q(mq));\n BUF b0 (.I(rst_n), .Z(r1));")
MACRO_DRIVER = NETLIST.replace(" BUF b0 (.I(rst_n), .Z(r1));", " HARDIP m0 (.RSTN(rst_n), .CLK(clk), .Q(r1));")
UNDRIVEN = NETLIST.replace(" BUF b0 (.I(rst_n), .Z(r1));", "")


@pytest.mark.parametrize("netlist, why", [
    (MACRO_READER, "the reset reaches m0 (HARDIP), a cell without a Liberty model"),
    (MACRO_DRIVER, "touches m0 (HARDIP), a cell without a Liberty model"),
    (UNDRIVEN, "net r1 has no driver and is not a port"),
])
def test_a_reset_tree_with_an_unmodelled_cell_or_an_undriven_set_reset_builds_no_test(tmp_path, netlist, why):
    record = _build(tmp_path, netlist=netlist)
    assert record["built"] is False and why in record["reason"]


def test_the_recovery_and_removal_are_the_worst_over_every_declared_corner(tmp_path, monkeypatch):
    corners = {"fast.lib": {"recovery": 0.2, "removal": 0.9}, "slow.lib": {"recovery": 1.7, "removal": 0.3}}
    def per_corner(paths):
        arcs = corners.get(paths[0].name if hasattr(paths[0], "name") else str(paths[0]))
        return {"SDFFRN": {**MODELS["SDFFRN"], "async_arcs": dict(arcs) if arcs else {}}}
    monkeypatch.setattr(subject, "liberty_models", per_corner)
    config = {"LIB": {"*_fast": ["fast.lib"], "*_slow": ["slow.lib"]}, "EXTRA_LIBS": []}
    assert subject.corner_libraries(config) == ["fast.lib", "slow.lib"]
    models = subject.worst_corner_arcs({kind: dict(model) for kind, model in MODELS.items()}, ["fast.lib", "slow.lib"])
    assert models["SDFFRN"]["async_arcs"] == {"recovery": 1.7, "removal": 0.9}
    corners["slow.lib"] = {}
    models = subject.worst_corner_arcs({kind: dict(model) for kind, model in MODELS.items()}, ["fast.lib", "slow.lib"])
    assert models["SDFFRN"]["async_arcs"] == {} and models["SDFFRN"]["async_arcs_missing"] == ["slow.lib"]
    record = _build(tmp_path, models=models)
    assert record["built"] is False and "no Liberty recovery/removal arc" in record["reason"] and "slow.lib" in record["reason"]


def test_the_reset_test_is_step_74s_last_action_by_construction():
    """The record binds the final tv.json: no producer of vectors may run after it. stuck_at must
    return _with_reset_test(...) and nothing else may call the generator."""
    import ast
    import inspect

    import flow_atpg

    tree = ast.parse(inspect.getsource(flow_atpg))
    stuck_at = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "stuck_at")
    last = stuck_at.body[-1]
    assert isinstance(last, ast.Return) and isinstance(last.value, ast.Call) \
        and getattr(last.value.func, "id", None) == "_with_reset_test"
    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)]
    assert sum(getattr(node.func, "id", None) == "_with_reset_test" for node in calls) == 1
    generators = [node for node in calls if getattr(node.func, "attr", None) == "generate"
                  and getattr(node.func.value, "id", None) == "scan_reset_test"]
    wrapper = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "_with_reset_test")
    assert len(generators) == 1 and generators[0] in list(ast.walk(wrapper))


def test_the_scan_cells_must_carry_liberty_recovery_and_removal_that_fit_the_idle_cycles(tmp_path):
    bare = {**MODELS, "SDFFRN": {**MODELS["SDFFRN"], "async_arcs": {}}}
    record = _build(tmp_path, models=bare)
    assert record["built"] is False and "no Liberty recovery/removal arc" in record["reason"]
    slow = {**MODELS, "SDFFRN": {**MODELS["SDFFRN"], "async_arcs": {"recovery": 500.0, "removal": 0.1}}}
    record = _build(tmp_path, models=slow)
    assert record["built"] is False and "does not fit" in record["reason"]


AND2 = {"inputs": {"A", "B"}, "outputs": {"Z": {"function": "A&B"}}, "state": None, "opaque": False}


def test_a_set_reset_still_active_at_the_shift_levels_or_an_unpredicted_cell_builds_no_test(tmp_path):
    held = NETLIST.replace(" BUF b0 (.I(rst_n), .Z(r1));", " AND2 g0 (.A(rst_n), .B(a), .Z(r1));")
    record = _build(tmp_path, netlist=held, models={**MODELS, "AND2": AND2},
                    text=DOCS.replace("with A high", "with A low"))
    assert record["built"] is False and "not inactive" in record["reason"]
    opaque = NETLIST.replace(" BUF b0 (.I(rst_n), .Z(r1));", " OPQ g0 (.A(rst_n), .Z(r1));")
    record = _build(tmp_path, netlist=opaque, models={**MODELS, "OPQ": {"inputs": {"A"}, "outputs": {"Z": {}},
                                                                         "state": None, "opaque": True}})
    assert record["built"] is False and "g0 (OPQ)" in record["reason"]


# ----------------------------------------------------------------------------- Step 74: an addition only
DECISION = {"reset_test": {"reason": "Read every design document: no sentence forbids asserting the reset with the "
                                     "clock idle and the scan enable at its capture level."}}


def _generate(tmp_path, monkeypatch, replay=(None, {"fault_free": {"checks": 4, "mismatches": 0}}), fail=None,
              decision=DECISION, text=DOCS):
    import atpg_pattern_replay

    project = _docs(tmp_path, text)
    if decision is DECISION:
        decision = {"reset_test": {**DECISION["reset_test"], "pattern_values": _build(tmp_path)["pattern_values"]}}
        project = _docs(tmp_path, text)
    if decision is not None:
        (project / subject.DECISIONS).parent.mkdir(parents=True, exist_ok=True)
        (project / subject.DECISIONS).write_text(json.dumps(decision) if isinstance(decision, dict) else decision)
    (project / "phase2/stage2/dft").mkdir(parents=True, exist_ok=True)
    (project / subject.TV).write_text("{}")
    netlist = tmp_path / "chip.v"
    netlist.write_text(NETLIST)
    monkeypatch.setattr(atpg_pattern_replay, "_context", fail or (lambda *a: _context()))
    monkeypatch.setattr(subject, "liberty_models", lambda paths: MODELS)
    monkeypatch.setattr(subject, "native_replay", lambda *a, **k: replay)
    directory = tmp_path / "step"
    directory.mkdir(exist_ok=True)
    return subject.generate(project, directory, state={"nl": str(netlist)},
                            config={"DESIGN_NAME": "chip", "CLOCK_PERIOD": 40.0}, reset=RESET, capture_level=0,
                            libraries=()), project


def test_a_confirmed_reset_test_adds_one_passing_step(tmp_path, monkeypatch):
    (detail, step, reports), project = _generate(tmp_path, monkeypatch)
    assert step == {"name": subject.STEP_NAME, "ran": True, "exit_code": 0, "status": "PASS"}
    assert "fault-free replay 4 compares, 0 mismatches" in detail
    record = json.loads((project / subject.RECORD).read_text())
    assert record["built"] is True and record["decision"]["reason"] == DECISION["reset_test"]["reason"]
    assert record["decision"]["source"] == "plugin_output/implementation_decisions.json#/reset_test"
    assert record["pattern_values"]["clock"]["pulses"] == 0 and record["parsed_rules"]


def test_without_a_decision_no_test_is_built_and_the_pattern_values_are_listed(tmp_path, monkeypatch):
    (detail, step, reports), project = _generate(tmp_path, monkeypatch, decision=None)
    record = json.loads((project / subject.RECORD).read_text())
    assert step is None and "no reset-test implementation decision" in detail
    assert record["built"] is False and "patterns" not in record
    assert subject.program_patterns(project, ["f0", "f1"], INPUTS) == ([], None)
    values = record["pattern_values"]
    assert values["reset"] == {"signal": "rst_n", "active_level": 0, "asserted_cycles": 2, "asserted_ns": 80.0,
                               "minimum_assertion_ns": 80.0, "clock_idle_cycles_after_release": 4}
    assert values["clock"] == {"pin": "clk", "level": 0, "idle_cycles": 7, "pulses": 0}
    assert values["scan_enable"] == {"pin": "se", "level": 0, "cycles": 7, "capture_pulses": 0}
    assert values["other_inputs"] == {"a": ["1"], "si": ["0"]}


@pytest.mark.parametrize("decision", [
    {"dft": {"reason": "scan insertion"}},
    {"reset_test": {"reason": "  "}},
    {"reset_test": {}},
    {"reset_test": "yes"},
    {"reset_test": {"reason": "read", "minimum_assertion_ns": 80}},
    "{not json",
])
def test_a_decision_without_a_reason_or_unreadable_builds_no_test(tmp_path, monkeypatch, decision):
    (detail, step, reports), project = _generate(tmp_path, monkeypatch, decision=decision)
    assert step is None and json.loads((project / subject.RECORD).read_text())["built"] is False
    assert "decision" in detail


@pytest.mark.parametrize("sentence", ["## Reset\n\nThe reset must stay high during production test.",
                                      "- Hold rst_n high for the whole production test; expect so to toggle.",
                                      "| reset | input | 1 | Tied high during production test. |"])
def test_a_positively_read_prohibition_refuses_even_with_a_decision(tmp_path, monkeypatch, sentence):
    (detail, step, reports), project = _generate(tmp_path, monkeypatch, text=DOCS + "\n" + sentence + "\n")
    record = json.loads((project / subject.RECORD).read_text())
    assert step is None and record["built"] is False and "forbids the test" in detail
    assert sentence.split("\n")[-1][:30] in record["refusal"] and record["decision"]["reason"]


def test_the_decision_may_state_the_minimum_with_its_source_and_the_largest_is_used(tmp_path, monkeypatch):
    text = DOCS.replace("Reset assertion lasts at least two system clock periods. ", "")
    (detail, step, reports), project = _generate(tmp_path, monkeypatch, text=text)
    assert step is None and "minimum assertion time" in detail
    decision = {"reset_test": {**DECISION["reset_test"], "minimum_assertion_ns": 100,
                               "minimum_source": "the reset filter datasheet, section 3"}}
    (detail, step, reports), project = _generate(tmp_path, monkeypatch, text=text, decision=decision)
    record = json.loads((project / subject.RECORD).read_text())
    assert step is None and not record["built"]
    decision["reset_test"]["pattern_values"] = record["pattern_values"]
    (detail, step, reports), project = _generate(tmp_path, monkeypatch, text=text, decision=decision)
    record = json.loads((project / subject.RECORD).read_text())
    assert step is not None and record["assert_cycles"] == 3 and record["minimum_assertion_ns"] == 100.0
    assert record["minimum_sources"] == [f"{subject.DECISIONS}#/reset_test: the reset filter datasheet, section 3"]
    (detail, step, reports), project = _generate(tmp_path, monkeypatch, decision={
        "reset_test": {**decision["reset_test"], "minimum_assertion_ns": 20}})
    assert json.loads((project / subject.RECORD).read_text())["minimum_assertion_ns"] == 80.0


def test_a_native_replay_that_disagrees_drops_the_pattern_and_leaves_the_row_alone(tmp_path, monkeypatch):
    (detail, step, reports), project = _generate(
        tmp_path, monkeypatch, replay=("the native fault-free replay does not confirm", {}))
    assert step is None and detail.startswith("No reset test: the native fault-free replay")
    record = json.loads((project / subject.RECORD).read_text())
    assert record["built"] is False and "does not confirm" in record["reason"]
    assert subject.program_patterns(project, ["f0", "f1"], INPUTS) == ([], None)


def test_any_failure_of_the_generator_records_why_and_adds_no_step(tmp_path, monkeypatch):
    def broken(*args):
        raise RuntimeError("no scan chain in the database")
    (detail, step, reports), project = _generate(tmp_path, monkeypatch, fail=broken)
    assert step is None and detail == "No reset test: RuntimeError: no scan chain in the database."
    assert json.loads((project / subject.RECORD).read_text())["built"] is False


def test_a_design_without_a_documented_reset_keeps_its_program(tmp_path):
    for reset in (None, {}, {"signal": "", "shift_value": 1}):
        assert subject.generate(tmp_path, tmp_path, state={}, config={}, reset=reset, capture_level=0,
                                libraries=()) == ("", None, [])
    assert not (tmp_path / subject.RECORD).exists()


# ----------------------------------------------------------------------------- Step 98: the record
def _program_project(tmp_path, record=None):
    project = _docs(tmp_path, DOCS)
    tv = project / subject.TV
    tv.parent.mkdir(parents=True, exist_ok=True)
    tv.write_text("{}")
    record = record or _build(tmp_path)
    (project / subject.DECISIONS).parent.mkdir(parents=True, exist_ok=True)
    (project / subject.DECISIONS).write_text(json.dumps({"reset_test": {
        **DECISION["reset_test"], "pattern_values": record["pattern_values"]}}))
    record["tv_sha256"] = hashlib.sha256(tv.read_bytes()).hexdigest()
    (project / subject.RECORD).write_text(json.dumps(record))
    return project, record


def test_the_program_takes_the_recorded_pattern_in_scan_order(tmp_path):
    project, _ = _program_project(tmp_path)
    patterns, reset = subject.program_patterns(project, ["f1", "f0"], INPUTS, netlist_text=NETLIST)
    assert reset == {"signal": "rst_n", "active": 0}
    assert patterns[0]["load"] == ["0", "1"] and patterns[0]["unload"] == ["H", "L"]
    assert patterns[0]["hold"] == {"pin": "rst_n", "level": "0", "cycles": 2, "minimum_ns": 80.0, "release_frame": 3,
                                   "release_margin_ns": 10.0, "quiet_ns": 100.0, "recovery_ns": 0.4,
                                   "removal_ns": 0.6}
    expected = subject.expected(patterns, ["f1", "f0"], reset)
    assert expected[0]["unload"] == {"f1": "H", "f0": "L"}
    assert expected[0]["frames"][0]["inputs"]["rst_n"] == "0"


@pytest.mark.parametrize("case", ["damaged", "stale", "zero", "short", "never_asserted", "no_minimum",
                                  "not_a_record", "other_netlist", "never_released", "changed_input"])
def test_a_bad_reset_record_refuses_the_program(tmp_path, case):
    project, record = _program_project(tmp_path)
    path = project / subject.RECORD
    netlist = NETLIST
    if case == "damaged":
        path.write_text(path.read_text()[:-5])
    elif case == "stale":
        (project / subject.TV).write_text('{"other": 1}')
    elif case == "zero":
        path.write_text(json.dumps({**record, "patterns": []}))
    elif case == "short":
        del record["patterns"][0]["load"]["f1"]
        path.write_text(json.dumps(record))
    elif case == "never_asserted":
        for frame in record["patterns"][0]["frames"]:
            frame["rst_n"] = "1"
        path.write_text(json.dumps(record))
    elif case == "no_minimum":
        del record["minimum_assertion_ns"]
        path.write_text(json.dumps(record))
    elif case == "other_netlist":
        netlist = NETLIST + "\n"
    elif case == "changed_input":
        record["patterns"][0]["frames"][1]["a"] = "0"
        path.write_text(json.dumps(record))
    elif case == "never_released":
        record["patterns"][0]["frames"] = record["patterns"][0]["frames"][:3]
        path.write_text(json.dumps(record))
    else:
        path.write_text(json.dumps([record]))
    with pytest.raises(ValueError):
        subject.program_patterns(project, ["f0", "f1"], INPUTS, netlist_text=netlist)


def test_no_record_or_an_unbuilt_record_leaves_the_program_as_it_was(tmp_path):
    assert subject.program_patterns(tmp_path, ["f0"], ["rst_n"]) == ([], None)
    project, record = _program_project(tmp_path)
    (project / subject.RECORD).write_text(json.dumps({**record, "built": False, "reason": "x"}))
    assert subject.program_patterns(project, ["f0", "f1"], INPUTS) == ([], None)


# ----------------------------------------------------------------------------- read-back
def _cycle(pins, period="'40ns'"):
    """pins: {name: (kind, value)}; kind I (force at 8 ns), C (pulse 0/P), O (strobe at 30 ns)."""
    found = []
    for name, (kind, value) in pins.items():
        if kind == "C":
            events = ([{"event": "U", "time": "'0ns'"}, {"event": "D", "time": "'20ns'"}] if value == "P"
                      else [{"event": "D", "time": "'0ns'"}])
        elif kind == "I":
            events = [{"event": "U" if value == "1" else "D", "time": "'8ns'"}]
        else:
            events = [{"event": value, "time": "'30ns'"}]
        found.append({"name": json.dumps(name), "events": events})
    return {"period": period, "pins": found}


def _reset_program(unload=("H", "L"), declare=True):
    """Chain f0 -> f1 -> so. Load f0=1, f1=0 (f1 first), four clock-idle cycles with rst_n low in
    two, then the unload: f1 (preset) then f0 (cleared)."""
    def cycle(clk, se, si, rst, so):
        return _cycle({"clk": ("C", clk), "se": ("I", se), "si": ("I", si), "rst_n": ("I", rst),
                       "a": ("I", "0"), "so": ("O", so)})
    cycles = [cycle("0", "1", "0", "1", "X"), cycle("P", "1", "1", "1", "X"), cycle("P", "1", "0", "1", "X"),
              cycle("0", "0", "0", "1", "X"), cycle("0", "0", "0", "0", "X"), cycle("0", "0", "0", "0", "X"),
              cycle("0", "0", "0", "1", "X"),
              cycle("0", "1", "0", "1", unload[0]), cycle("P", "1", "0", "1", unload[1]),
              cycle("P", "1", "0", "1", "X")]
    native = {"signals": [{"name": json.dumps(n), "role": "Out" if n == "so" else "In"}
                          for n in ("clk", "se", "si", "rst_n", "a", "so")],
              "scan_chains": [{"name": '"c0"', "scan_in": '"si"', "scan_out": '"so"', "length": 2,
                               "clocks": ['"clk"'], "cells": ['"f0"', '"f1"']}],
              "cycles": cycles}
    if declare:
        native["asynchronous_reset"] = {"signal": "rst_n", "active": 0}
    return native


def _reset_expected():
    frame = {"inputs": {"se": "0", "si": "0", "rst_n": "0", "a": "0"}, "outputs": {}}
    return [{"load": {"f0": "1", "f1": "0"}, "unload": {"f0": "L", "f1": "H"}, "frames": [frame]}]


def test_the_read_back_takes_a_declared_reset_with_the_clock_idle_as_the_capture():
    rebuilt = serial_scan_stil.rebuild(_reset_program(), CONTROLS)
    assert [len(pattern["frames"]) for pattern in rebuilt["patterns"]] == [1]
    assert serial_scan_stil.compare(_reset_expected(), rebuilt)["errors"] == 0
    wrong = serial_scan_stil.rebuild(_reset_program(unload=("L", "L")), CONTROLS)
    assert serial_scan_stil.compare(_reset_expected(), wrong)["errors"] == 1


def test_without_the_declaration_a_reset_pulse_is_no_capture_and_the_unload_is_a_chain_check():
    rebuilt = serial_scan_stil.rebuild(_reset_program(declare=False), CONTROLS)
    assert rebuilt["patterns"] == [] and rebuilt["chain_mismatches"] == 2
    bad = _reset_program()
    bad["asynchronous_reset"] = {"signal": "clk", "active": 0}
    with pytest.raises(ValueError, match="asynchronous reset"):
        serial_scan_stil.rebuild(bad, CONTROLS)


def test_the_grader_labels_the_reset_pattern_in_its_detection_windows():
    import production_test_fault_grade as grader

    scan = {"controls": CONTROLS, "shift_value": 1}
    windows = grader._hit_windows(_reset_program(), scan)
    assert [window[1:] for window in windows] == [["chain_test", 1], ["reset_test", 1], ["unload_shift", 1]]
    assert all(window[1] != "reset_test" for window in grader._hit_windows(_reset_program(declare=False), scan))


def test_the_reset_pattern_rows_lie_in_the_not_excited_preload_walk():
    """The grader's not-excited class ORs its monitored control rows [start, end of program) with a
    walk of rows [0, end) after each scan preload. The reset pattern (clock idle, no capture edge)
    lies before `start` and inside [0, end): its rows are monitored, so a fault it excites is never
    booked not excited."""
    import production_test_fault_grade as grader

    def cycle(clk, se, si, rst):
        return _cycle({"clk": ("C", clk), "se": ("I", se), "si": ("I", si), "rst_n": ("I", rst),
                       "a": ("I", "0"), "so": ("O", "X")})
    native = _reset_program()
    # chain load (0-2), reset pattern (3-6), unload and next load (7-9), frame and capture (10-11), unload (12-13)
    native["cycles"] = [cycle("0", "1", "0", "1"), cycle("P", "1", "1", "1"), cycle("P", "1", "0", "1"),
                        cycle("0", "0", "0", "1"), cycle("0", "0", "0", "0"), cycle("0", "0", "0", "0"),
                        cycle("0", "0", "0", "1"), cycle("0", "1", "0", "1"), cycle("P", "1", "0", "1"),
                        cycle("P", "1", "1", "1"), cycle("0", "0", "0", "1"), cycle("P", "0", "0", "1"),
                        cycle("0", "1", "0", "1"), cycle("P", "1", "0", "1")]
    times = [index * 40000 for index in range(len(native["cycles"]))]
    start, end = grader._excitation_window(native, CONTROLS, 1, times)
    reset_rows = [4, 5]
    assert (start, end) == (11, 13)
    assert all(row < start and row < end for row in reset_rows)


# ----------------------------------------------------------------------------- the serial program
def _context(sdc_period="40.0"):
    from atpg_pattern_replay import NativeChain, Port, ReplayContext

    ports = tuple(Port(name, direction, 0, 0) for name, direction in (
        ("clk", "input"), ("se", "input"), ("si", "input"), ("rst_n", "input"), ("a", "input"),
        ("so", "output")))
    sdc = (f"create_clock -name core -period {sdc_period} [get_ports {{clk}}]\n"
           "set_input_delay 8.0 -clock [get_clocks {core}] -add_delay [get_ports {se si rst_n a}]\n"
           "set_output_delay 8.0 -clock [get_clocks {core}] [get_ports {so}]\n")
    return ReplayContext("chip", ports, NativeChain(("f0", "f1"), {}), CONTROLS, {"signal": "rst_n", "shift_value": 1},
                         float(sdc_period), (), sdc_text=sdc)


def _no_frame():
    from atpg_pattern_replay import Frame

    return (Frame((), ()),)


def _leading(tmp_path):
    project, _ = _program_project(tmp_path)
    return subject.program_patterns(project, ["f0", "f1"], serial_scan_stil.program_inputs(_context()))


def test_the_reset_pattern_follows_the_chain_test_in_the_writer_input(tmp_path):
    leading, _ = _leading(tmp_path)
    data, facts = serial_scan_stil.build_data(_context(), [], _no_frame(), 0, 0, leading=leading)
    records = [line for line in data.splitlines() if line[:1] in ("L", "F", "U")]
    assert records[4:] == ["L\t10", "F\t00011X", "F\t00001X", "F\t00001X"] + ["F\t00011X"] * 4 + ["U\tLH"]
    assert facts["leading_patterns"] == 1


@pytest.mark.parametrize("change, why", [
    ({"sdc": "30.0"}, "shorter than the documented"),
    ({"release_margin_ns": 200.0}, "less than the documented release margin"),
    ({"quiet_ns": 500.0}, "less than the documented quiet time"),
    ({"recovery_ns": 300.0}, "less than the scan cells' Liberty recovery"),
    ({"removal_ns": 300.0}, "less than the scan cells' Liberty removal"),
])
def test_the_serial_program_refuses_a_reset_pattern_outside_its_timing_sources(tmp_path, change, why):
    leading, _ = _leading(tmp_path)
    leading[0]["hold"].update({key: value for key, value in change.items() if key != "sdc"})
    with pytest.raises(ValueError, match=why):
        serial_scan_stil.build_data(_context(change.get("sdc", "40.0")), [], _no_frame(), 0, 0, leading=leading)


def _scan_cli():
    writer, reader = shutil.which("openstil-write"), shutil.which("openstil-read")
    if not writer or not reader:
        return None
    probe = subprocess.run([reader, "--help"], capture_output=True, text=True)
    return (writer, reader) if "--expand" in probe.stdout else None


@pytest.mark.skipif(_scan_cli() is None, reason="OpenSTIL scan writer/expanding reader not on PATH")
def test_native_writer_and_reader_carry_the_reset_pattern_with_zero_mismatches(tmp_path):
    leading, reset = _leading(tmp_path)
    data, facts = serial_scan_stil.build_data(_context(), [], _no_frame(), 0, 0, leading=leading)
    (tmp_path / "scan.data").write_text(data)
    writer, _reader = _scan_cli()
    subprocess.run([writer, "--scan", "--input", tmp_path / "scan.data", "--output", tmp_path / "s.stil"],
                   check=True, capture_output=True)
    expected = subject.expected(leading, ["f0", "f1"], reset)
    report = serial_scan_stil.measure(expected, tmp_path / "s.stil", CONTROLS, tmp_path / "rb", model="stuck_at",
                                      chain_expected=facts["chain_patterns"] * facts["cells"], reset_pulse=reset)
    assert report["measured"] is True, report.get("reason")
    assert (report["errors"], report["reset_test_patterns"]) == (0, 1), report["mismatches"]
    expansion = json.loads((tmp_path / "rb/native_stil_expanded.json").read_text())
    assert expansion["asynchronous_reset"] == reset
    without = serial_scan_stil.measure(expected, tmp_path / "s.stil", CONTROLS, tmp_path / "rb2", model="stuck_at",
                                       chain_expected=facts["chain_patterns"] * facts["cells"])
    assert without["errors"] > 0


LIBERTY = """library (tiny) {
  time_unit : "1ns" ;
  cell (BUF) { pin (I) { direction : input; } pin (Z) { direction : output; function : "I"; } }
  cell (SDFFRN) {
    ff ("IQ", "IQN") { next_state : "((D&!SE)|(SE&SI))"; clocked_on : "CLK"; clear : "(!RN)"; }
    pin (D) { direction : input; } pin (SE) { direction : input; } pin (SI) { direction : input; }
    pin (CLK) { direction : input; }
    pin (RN) { direction : input; min_pulse_width_low : 0.35; min_pulse_width_high : 200;
      timing () { timing_type : min_pulse_width; fall_constraint (scalar) { values ("0.55"); } }
      timing () { related_pin : "CLK"; timing_type : recovery_rising;
        rise_constraint (scalar) { values ("0.25"); } }
      timing () { related_pin : "CLK"; timing_type : removal_rising;
        rise_constraint (tbl) { index_1 ("0.1, 1"); values ("0.3, 0.6"); } } }
    pin (Q) { direction : output; function : "IQ"; }
  }
  cell (SDFFSN) {
    ff ("IQ", "IQN") { next_state : "((D&!SE)|(SE&SI))"; clocked_on : "CLK"; preset : "(!SETN)"; }
    pin (D) { direction : input; } pin (SE) { direction : input; } pin (SI) { direction : input; }
    pin (CLK) { direction : input; }
    pin (SETN) { direction : input; min_pulse_width_low : 0.3;
      timing () { related_pin : "CLK"; timing_type : recovery_rising;
        rise_constraint (scalar) { values ("0.4"); } }
      timing () { related_pin : "CLK"; timing_type : removal_rising;
        rise_constraint (scalar) { values ("-0.2"); } } }
    pin (Q) { direction : output; function : "IQ"; }
  }
  cell (DFF) {
    ff ("IQ", "IQN") { next_state : "D"; clocked_on : "CLK"; }
    pin (D) { direction : input; } pin (CLK) { direction : input; }
    pin (Q) { direction : output; function : "IQ"; }
  }
}
"""


def test_the_liberty_reader_gives_the_same_answer_as_the_hand_models(tmp_path):
    pytest.importorskip("libparse")
    path = tmp_path / "tiny.lib"
    path.write_text(LIBERTY)
    models = subject.liberty_models([path])
    assert models["SDFFRN"]["reset_width_ns"] == 0.55 and models["SDFFSN"]["reset_width_ns"] == 0.3
    assert models["SDFFRN"]["state"]["clear"] == "(!RN)" and models["SDFFRN"]["state"]["vars"] == ("IQ", "IQN")
    assert models["SDFFSN"]["state"]["preset"] == "(!SETN)" and models["BUF"]["outputs"]["Z"]["function"] == "I"
    assert models["SDFFRN"]["async_arcs"] == {"recovery": 0.25, "removal": 0.6}
    assert models["SDFFSN"]["async_arcs"] == {"recovery": 0.4, "removal": -0.2}
    record = _build(tmp_path, models=models)
    assert record["patterns"][0]["unload"] == {"f0": "L", "f1": "H"}
    assert (record["liberty_recovery_ns"], record["liberty_removal_ns"]) == (0.4, 0.6)


def test_decision_values_must_match_at_generation_and_grading(tmp_path, monkeypatch):
    (_, step, _), project = _generate(tmp_path, monkeypatch)
    assert step is not None
    path = project / subject.DECISIONS
    stale = json.loads(path.read_text())
    stale["reset_test"]["pattern_values"]["other_inputs"]["a"] = ["0"]
    path.unlink()
    assert subject.program_patterns(project, ["f0", "f1"], INPUTS) == ([], None)
    path.write_text(json.dumps(stale))
    assert subject.program_patterns(project, ["f0", "f1"], INPUTS) == ([], None)
    (detail, step, _), project = _generate(tmp_path, monkeypatch, decision=stale)
    assert step is None and "does not match" in detail


def test_worst_reset_pulse_across_corners_sets_assertion(tmp_path, monkeypatch):
    widths = {"fast": 0.2, "slow": 81.0}
    monkeypatch.setattr(subject, "liberty_models", lambda paths: {
        "SDFFRN": {**MODELS["SDFFRN"], "reset_width_ns": widths[paths[0]]}})
    models = subject.worst_corner_arcs({k: dict(v) for k, v in MODELS.items()}, widths)
    record = _build(tmp_path, models=models)
    assert record["built"] and record["assert_cycles"] == 3 and record["minimum_assertion_ns"] == 81
    widths["fast"] = None
    record = _build(tmp_path, models=subject.worst_corner_arcs(models, widths))
    assert not record["built"] and "minimum pulse width" in record["reason"]
