"""An explicit reset statement against immutable supplied RTL: agree, oppose, unclear."""
import pytest

from _specrtl_common import explicit_signal_conflicts, extract_spec_contract
from spec_review_lint import explicit_conflict_review, lint_spec, validate_spec_clarification

FROZEN = "The supplied RTL is authoritative and must not be modified.\n\n"
HEAD = "module tally(input clk, input clr, input d, output reg q);\n"
ASYNC = HEAD + "  always @(posedge clk or posedge clr)\n    if (clr) q <= 1'b0;\n    else q <= d;\nendmodule\n"
SYNC = HEAD + "  always @(posedge clk) begin\n    if (clr) q <= 1'b0;\n    else q <= d;\n  end\nendmodule\n"
LOW = HEAD + "  always_ff @(posedge clk, negedge clr)\n    if (!clr) q <= 1'b0;\n    else q <= d;\nendmodule\n"


def readings(sources):
    review = explicit_conflict_review(sources)
    checked = validate_spec_clarification(review, sources)
    assert checked["status"] == "SPEC_CLARIFICATION_REQUIRED", checked
    return [[r["supports"].rsplit(": ")[-1] for r in q["readings"]] for q in checked["requests"]]


@pytest.mark.parametrize("claim,rtl,expected", [
    ("synchronous", ASYNC, ["synchronous", "asynchronous"]),
    ("asynchronous", SYNC, ["asynchronous", "synchronous"]),
    ("active-high", LOW, ["active-high", "active-low"]),
])
def test_opposing_authorities_ask_one_question(claim, rtl, expected):
    prose = f"Reset signal clr is {claim}.\n\n{FROZEN}"
    assert readings({"request.md": prose, "tally.sv": rtl}) == [expected]
    for whole in (prose + "```verilog\n" + rtl + "```\n", prose + rtl):
        assert readings({"request.md": whole}) == [expected]
        row, = explicit_signal_conflicts(whole)
        assert row["module"] == "tally" and all(r["excerpt"] in whole for r in row["readings"])
        assert getattr(extract_spec_contract(whole, confirm=False), row["field"]) is None
        assert any(f.code == "explicit-signal-conflict" for f in lint_spec(whole))


@pytest.mark.parametrize("claim,rtl", [
    ("asynchronous and active-high", ASYNC), ("synchronous and active-high", SYNC),
    ("asynchronous and active-low", LOW),
])
def test_agreeing_sources_ask_nothing(claim, rtl):
    assert explicit_conflict_review({"a": f"Reset clr is {claim}.\n\n{FROZEN}", "b": rtl}) is None


@pytest.mark.parametrize("sentence", [
    "Do not modify the provided module.", "Keep the given RTL unchanged.", "The existing code is read-only.",
    "Module tally must not be changed.", "`tally.sv` must remain unchanged.", "- Do not alter the supplied Verilog code.",
    "The supplied RTL is authoritative and immutable.",
])
def test_recognized_immutability(sentence):
    assert readings({"a": f"Reset clr is synchronous.\n\n{sentence}\n", "b": ASYNC})


@pytest.mark.parametrize("sentence", [
    "", "Modify the supplied RTL to meet the requirement.", "Do not modify the module interface.",
    "Do not modify the supplied RTL unless the reset requires it.", "Do not modify module other.",
    "The supplied RTL is a starting point.", "For example: do not modify the supplied RTL.",
    "> Do not modify the supplied RTL.", "# Example\nDo not modify the supplied RTL.",
    "The testbench must not be modified.", "Do not modify the ports of the supplied RTL.",
    "The legacy RTL must not be modified.", "The supplied RTL is authoritative for port names.",
])
def test_rtl_that_may_change_is_not_a_second_authority(sentence):
    assert explicit_conflict_review({"a": f"Reset clr is synchronous.\n\n{sentence}\n", "b": ASYNC}) is None


@pytest.mark.parametrize("rtl", [
    ASYNC.replace("  always", "`ifdef USE_ASYNC\n  always").replace("endmodule", "`endif\nendmodule"),
    ASYNC.replace("  always", "  if (MODE) always"),
    ASYNC.replace("endmodule", "  reg p;\n  always @(posedge clk) if (clr) p <= 0; else p <= d;\nendmodule"),
    ASYNC.replace("if (clr)", "if (!clr)"),
    ASYNC.replace("if (clr)", "if (d)"),
    ASYNC.replace("  always", "  // always").replace("    if", "    // if").replace("    else", "    // else"),
    HEAD.replace("clr", "rst") + "  always @(posedge clk or posedge rst) if (rst) q <= 0; else q <= d;\nendmodule\n",
    HEAD + "  // TODO\nendmodule\n",
    ASYNC + ASYNC.replace("tally", "other"),
    ASYNC + SYNC,
])
def test_unproven_rtl_meaning_or_owner_asks_nothing(rtl):
    assert explicit_conflict_review({"a": "Reset clr is synchronous.\n\n" + FROZEN, "b": rtl}) is None


@pytest.mark.parametrize("rtl", [
    SYNC.replace("endmodule", "  cell_ff u(.r(clr));\nendmodule"),
    SYNC.replace("endmodule", "  wire local_clr = clr & d;\nendmodule"),
    SYNC.replace("if (clr)", "if (clr | d)"),
])
def test_another_reset_path_does_not_prove_a_synchronous_module(rtl):
    assert explicit_conflict_review({"a": "Reset clr is asynchronous.\n\n" + FROZEN, "b": rtl}) is None


def test_named_scopes_and_other_signals_stay_apart():
    other = ASYNC.replace("tally", "other")
    prose = "# Module tally\nReset clr is synchronous.\n\n" + FROZEN
    assert readings({"a": prose, "b": ASYNC, "c": other}) == [["synchronous", "asynchronous"]]
    assert explicit_conflict_review({"a": prose, "b": SYNC, "c": other}) is None
    assert explicit_conflict_review({"a": "Reset aux is synchronous.\n\n" + FROZEN, "b": ASYNC}) is None
    assert explicit_conflict_review({"a": "Reset clr is not synchronous.\n\n" + FROZEN, "b": ASYNC}) is None
    assert explicit_conflict_review({"a": "If scanning, reset clr is synchronous.\n\n" + FROZEN, "b": ASYNC}) is None


@pytest.mark.parametrize("contract", ["original", "structured"])
@pytest.mark.parametrize("rtl,asked", [(ASYNC, True), (SYNC, False)])
def test_supplied_rtl_is_not_staged_over_an_opposing_requirement(tmp_path, monkeypatch, contract, rtl, asked):
    import benchmark_io_adapter as adapter
    import design_one_shot_runner as owner
    import flow_engine_frontend as frontend
    prompt = "Complete module tally.\nReset signal clr is synchronous.\n\n" + FROZEN
    adapter._stage_public_original("neutral", prompt, {"rtl/tally.sv": rtl}, tmp_path)
    for name, text in {"input/phase1_prompt.md": prompt, "input/docs/request.md": prompt,
                       "input/rtl/tally.sv": rtl}.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    plans = []
    monkeypatch.setattr(frontend, "finish_frontend", lambda project, plan, *rest: plans.append(plan))
    route = {"entry_step": "1", "verify_through": "1", "input_contract": contract, "top_name": "tally"}
    frontend.rtl_owner(tmp_path, route)
    row, = [row for row in plans[0] if row.name == "rtl_gen"]
    staged = list(owner._pl.rtl_dir(tmp_path).rglob("*.sv"))
    assert ("spec_clarification" in row.extras) is asked and bool(staged) is not asked, row
    if asked:
        # The author's own file is kept, whichever reading was selected.
        target = owner._pl.rtl_dir(tmp_path) / "tally.sv"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(SYNC)
        frontend.rtl_owner(tmp_path, route)
        row, = [row for row in plans[1] if row.name == "rtl_gen"]
        assert row.status == "PASS" and target.read_text() == SYNC
