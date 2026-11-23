"""Closed-world admission for the program-first typed RTL dispatch.

The program publishes only when every declared obligation (port order,
direction, width, signedness, parameters, reset/clock attributes and any other
typed field) is preserved exactly by the producer; otherwise it hands off to
the AI author with no RTL. When no producer family applies, step_rtl_gen is
byte-identical to the path without the dispatch.
"""
import dataclasses
import json
import os
import sys
from pathlib import Path

import pytest

PROGRAMS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROGRAMS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import design_one_shot_runner as p2  # noqa: E402
import deterministic_rtl_dispatcher as dispatcher  # noqa: E402
import _path_layout as _pl  # noqa: E402
from test_phase2_program_first_dispatch import FSM_SPEC, VEC_SPEC  # noqa: E402

SPEC = "input/rtl_spec.json"
OPERATOR = "phase1/input_doc/design.md"
L8 = "phase1/generated_docs/L8_RTL_CONSTANTS.json"
L9 = "phase1/generated_docs/L9_INTEGRATION_SPEC.json"
NAND = "Use only NAND gates."
NAND_ROW = {"kind": "logic_basis", "family": ["nand"],
            "source_span": [0, len(NAND)], "source_sentence": NAND}
SEQ = {k: v for k, v in FSM_SPEC.items() if k not in ("state_in", "next_state_out")}
SEQ = {**SEQ, "kind": "moore_seq", "reset": {"name": "rst", "mode": "sync", "polarity": "high", "to": "A"}}
BULLETS = "Implement a module named chip_top.\n - input in (32 bits)\n - output out (32 bits)\n"


def _ports(*rows):
    return [dict(name=n, direction=d, width=w) for n, d, w in rows]


IN_OUT = _ports(("in", "input", 32), ("out", "output", 32))
OUT_IN = _ports(("out", "output", 32), ("in", "input", 32))


def _project(root, files):
    project = Path(root) / "demo"
    project.mkdir(parents=True, exist_ok=True)
    for rel, body in files.items():
        path = project / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body if isinstance(body, bytes) else
                         (body if isinstance(body, str) else json.dumps(body)).encode())
    return project


def _run(project):
    return p2.step_rtl_gen(project, "__neutral_logic__")


def _handoff(project, family):
    result = _run(project)
    assert result.status == "PASS_WITH_WAIVERS", result.detail
    assert family in result.extras.get("rejected_emitters", []), result.detail
    assert "deterministic_generator" not in result.extras
    assert not list(project.rglob("*.sv")) and not list(project.rglob("*.v"))
    return result.detail


def _published(project):
    result = _run(project)
    assert result.status == "PASS", result.detail
    assert result.extras["program_first"] is True
    return Path(result.output_files[0]).read_text()


# -- Round 2 (v2) finding 1: positional order, signedness, parameters --------

@pytest.mark.parametrize("files", [
    {OPERATOR: "module chip_top(output [31:0] out, input [31:0] in);\n", L9: {"top_module": "chip_top", "top_ports": OUT_IN}},
    {L9: {"top_ports": OUT_IN}},
    {OPERATOR: "module chip_top(output [31:0] out, input [31:0] in);\n"},
    {OPERATOR: "Implement a module named chip_top.\n - output out (32 bits)\n - input in (32 bits)\n"},
], ids=["ansi-and-l9", "l9-only", "ansi-only", "bullets"])
def test_positional_order_is_never_sorted(tmp_path, files):
    detail = _handoff(_project(tmp_path, {SPEC: VEC_SPEC, **files}), "vector_op")
    assert "differs from the emitted header" in detail


@pytest.mark.parametrize("operator", [
    "module chip_top(input signed [31:0] in, output signed [31:0] out);\n",
    "module chip_top #(parameter TAG=7) (input [31:0] in, output [31:0] out);\n",
    "module chip_top(input [WIDTH-1:0] in, output [31:0] out);\n",
    "module chip_top(input [31:0] in, // data\n output [31:0] out);\n",
    "module chip_top(in, out);\n input [31:0] in;\n output [31:0] out;\nendmodule\n",
], ids=["signed", "parameter", "symbolic-range", "comment", "non-ansi"])
def test_operator_header_outside_closed_grammar_hands_off(tmp_path, operator):
    detail = _handoff(_project(tmp_path, {SPEC: VEC_SPEC, OPERATOR: operator}), "vector_op")
    assert "closed ANSI port grammar" in detail


@pytest.mark.parametrize("l9", [
    {"top_ports": [dict(p, signed=True) for p in IN_OUT]},
    {"top_ports": IN_OUT, "parameters": {"N": 32}},
    {"top_ports": [{"name": "in", "direction": "input"}, IN_OUT[1]]},
    {"top_ports": IN_OUT, "dtop_top_level": {"ports": IN_OUT}},
], ids=["signed", "parameters", "missing-width", "other-port-key"])
def test_l9_field_outside_closed_schema_hands_off(tmp_path, l9):
    _handoff(_project(tmp_path, {SPEC: VEC_SPEC, L9: l9}), "vector_op")


@pytest.mark.parametrize("spec", [
    {**VEC_SPEC, "signed": True},
    {**VEC_SPEC, "parameters": {"N": 32}},
    {**VEC_SPEC, "inputs": [{"name": "in", "width": 32, "signed": True}]},
    {**VEC_SPEC, "chunk": 8.0},
    {**VEC_SPEC, "inputs": [{"name": "in", "width": True}]},
    {**FSM_SPEC, "state_outputs": {"done": ["D"]}},
    {**SEQ, "reset": {**SEQ["reset"], "to": ["A"]}},
    {**SEQ, "reset": {**SEQ["reset"], "to": {"A": 1}}},
], ids=["spec-signed", "spec-parameters", "port-signed", "float-chunk", "bool-width", "fsm-extra",
        "reset-to-list", "reset-to-dict"])
def test_spec_field_outside_closed_schema_hands_off(tmp_path, spec):
    family = dispatcher.project_family(spec)
    _handoff(_project(tmp_path, {SPEC: spec}), family)


@pytest.mark.parametrize("operator", [
    BULLETS + "1. output valid (1 bit)\n",
    "Implement a module named chip_top.\n1) input in (32 bits)\n2) output out (32 bits)\n",
], ids=["numbered-extra-port", "numbered-only"])
def test_numbered_port_line_hands_off(tmp_path, operator):
    detail = _handoff(_project(tmp_path, {SPEC: VEC_SPEC, OPERATOR: operator}), "vector_op")
    assert "closed bullet grammar" in detail


@pytest.mark.parametrize("operator", [
    "module chip_top(input [31:0] in, output [31:0] out);\n",
    "module chip_top (\n  input wire [31:0] in,\n  output reg [31:0] out\n);\n",
    BULLETS,
], ids=["ansi", "ansi-net-kinds", "bullets"])
def test_matching_interface_publishes_the_exact_header(tmp_path, operator):
    l9 = {"top_module": "chip_top", "top_ports": IN_OUT}
    rtl = _published(_project(tmp_path, {SPEC: VEC_SPEC, OPERATOR: operator, L9: l9}))
    assert dispatcher.declared_headers(rtl) == [("chip_top", [("in", "input", 32), ("out", "output", 32)])]
    assert "assign out = {in[7:0], in[15:8], in[23:16], in[31:24]};" in rtl


def test_typed_producer_runtime_failure_is_named_at_author_handoff(tmp_path, monkeypatch):
    project = _project(tmp_path, {SPEC: VEC_SPEC, OPERATOR: BULLETS})
    _, label = dispatcher._GENERATORS["vector_op"]
    calls = []

    def unavailable(spec):
        calls.append(spec)
        raise RuntimeError("injected typed producer failure")

    assert dispatcher.declared_headers(_published(project))[0][0] == VEC_SPEC["module"]
    failing = _project(tmp_path / "failing", {SPEC: VEC_SPEC, OPERATOR: BULLETS})
    monkeypatch.setitem(dispatcher._GENERATORS, "vector_op", (unavailable, label))
    detail = _handoff(failing, "vector_op")
    assert calls == [VEC_SPEC]
    assert "RuntimeError: injected typed producer failure" in detail
    assert "Invoke `spec-to-rtl`" in detail


def test_fsm_bullets_in_emitted_order_publish(tmp_path):
    operator = ("Implement a module named chip_top.\n - input in\n - input state (2 bits)\n"
                " - output next_state (2 bits)\n - output out\n")
    rtl = _published(_project(tmp_path, {SPEC: FSM_SPEC, OPERATOR: operator}))
    assert dispatcher.declared_headers(rtl)[0][1] == [
        ("in", "input", 1), ("state", "input", 2), ("next_state", "output", 2), ("out", "output", 1)]


# -- Round 2 (v2) finding 2: non-applicable input is byte-identical ----------

def _snapshot(project, result):
    data = dataclasses.asdict(result)
    data.pop("duration_s", None)
    data = {k: v for k, v in data.items() if "duration" not in k and "elapsed" not in k}
    files = {str(path.relative_to(project)): (os.readlink(path) if path.is_symlink() else path.read_bytes())
             for path in sorted(project.rglob("*")) if path.is_symlink() or path.is_file()}
    return json.dumps(data, sort_keys=True, default=str), files


NON_APPLICABLE = {
    "json-null": {SPEC: "null"},
    "json-object": {SPEC: "{}"},
    "json-array": {SPEC: "[]"},
    "empty-bytes": {SPEC: b""},
    "truncated": {SPEC: '{"module": "chip_top", "op": "rev'},
    "unrelated": {SPEC: {"module": "chip_top", "description": "a complex datapath"}},
    "unknown-generator": {SPEC: {**VEC_SPEC, "generator": "no_such_generator"}},
    "gate-netlist": {SPEC: {"module": "chip_top", "inputs": ["a"], "outputs": ["y"],
                            "gates": [{"op": "not", "out": "y", "in": ["a"]}]}},
    "yaml-null": {"input/rtl_spec.yaml": "~\n"},
    "nan-unrelated": {SPEC: '{"module": "chip_top", "value": NaN}'},
    "with-operator": {SPEC: "null", OPERATOR: BULLETS + NAND + "\n"},
}


@pytest.mark.parametrize("files", list(NON_APPLICABLE.values()), ids=list(NON_APPLICABLE))
@pytest.mark.parametrize("linked_root", [False, True], ids=["resolved", "linked-root"])
def test_non_applicable_input_is_byte_identical(tmp_path, monkeypatch, files, linked_root):
    def run(arm, dispatch_enabled):
        real = tmp_path / arm / "real"
        real.mkdir(parents=True)
        root = real
        if linked_root:
            (tmp_path / arm / "link").symlink_to(real, target_is_directory=True)
            root = tmp_path / arm / "link"
        project = _project(root, files)
        with monkeypatch.context() as patch:
            if not dispatch_enabled:
                patch.setattr(p2, "_typed_rtl_dispatch", lambda *_: (None, []))
            patch.setattr(dispatcher, "project_candidate",
                          lambda *_: pytest.fail("producer admission reached on non-applicable input"))
            result = _run(project)
        snap = _snapshot(project, result)
        return snap[0].replace(str(project), "<P>"), {k: v for k, v in snap[1].items()}

    assert run("main", False) == run("head", True)


def test_symlinked_spec_file_keeps_main_refusal(tmp_path, monkeypatch):
    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps(VEC_SPEC))
    results = []
    for arm, enabled in (("main", False), ("head", True)):
        project = _project(tmp_path / arm, {})
        (project / "input").mkdir()
        (project / SPEC).symlink_to(outside)
        with monkeypatch.context() as patch:
            if not enabled:
                patch.setattr(p2, "_typed_rtl_dispatch", lambda *_: (None, []))
            result = _run(project)
        results.append((result.status, result.detail.replace(str(project), "<P>")))
        assert not list(project.rglob("*.sv"))
    assert results[0] == results[1] and results[0][0] == "NOT_MEASURED"


def test_applicable_spec_through_linked_project_root_publishes(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    (tmp_path / "link").symlink_to(real, target_is_directory=True)
    assert "assign out" in _published(_project(tmp_path / "link", {SPEC: VEC_SPEC}))


# -- Round 1 and round 2 (first review) findings ------------------------------

@pytest.mark.parametrize("files", [
    {L9: {"top_module": "chip_top", "clocks": [{"name": "clk", "edge": "negedge"}]}},
    {L8: {"clock_domains": [{"name": "clk", "edge": "negedge"}]}},
    {OPERATOR: "Implement a module named chip_top.\n - input clk\n - input rst\n - input in\n - output out\n"
               "The state register updates on the falling edge of the clock.\n"},
    {L8: {"resets": [{"name": "rst", "mode": "sync", "polarity": "low", "to": "A"}]}},
], ids=["l9-negedge", "l8-negedge", "prose-falling-edge", "l8-reset-polarity"])
def test_fsm_clock_and_reset_obligations_hand_off(tmp_path, files):
    _handoff(_project(tmp_path, {SPEC: SEQ, **files}), "fsm_table")


def test_fsm_stated_posedge_publishes(tmp_path):
    operator = ("Implement a module named chip_top.\n - input clk\n - input rst\n - input in\n - output out\n"
                "All sequential logic is triggered on the positive edge of the clock.\n")
    assert "always @(posedge clk)" in _published(_project(tmp_path, {SPEC: SEQ, OPERATOR: operator}))


@pytest.mark.parametrize("with_l9", [False, True])
def test_operator_width_conflict_hands_off(tmp_path, with_l9):
    operator = ("Implement a module named chip_top.\n - input in (24 bits)\n - output out (24 bits)\n"
                "Reverse the three bytes of the input.\n")
    files = {SPEC: VEC_SPEC, OPERATOR: operator, **({L9: {"top_ports": IN_OUT}} if with_l9 else {})}
    assert "differs from the emitted header" in _handoff(_project(tmp_path, files), "vector_op")


@pytest.mark.parametrize("files", [
    {OPERATOR: BULLETS + NAND + "\n"},
    {OPERATOR: BULLETS + NAND + "\n", L9: {"top_ports": IN_OUT, "logic_obligations": []}},
    {L9: {"top_module": "chip_top", "logic_obligations": [NAND_ROW]}},
    {"phase1/generated_docs/L2_FRS.json": {"logic_obligations": [NAND_ROW]}},
], ids=["prose", "prose-empty-l9", "l9", "other-layer"])
def test_logic_obligations_hand_off(tmp_path, files):
    _handoff(_project(tmp_path, {SPEC: VEC_SPEC, **files}), "vector_op")


def test_spec_logic_obligation_hands_off(tmp_path):
    _handoff(_project(tmp_path, {SPEC: {**VEC_SPEC, "logic_obligations": [NAND_ROW]}}), "vector_op")


@pytest.mark.parametrize("files", [
    {L9: {"top_module": "other_top"}},
    {L9: {"top_ports": [dict(IN_OUT[0], width=24), IN_OUT[1]]}},
    {SPEC: {**VEC_SPEC, "chunk": -8}},
    {SPEC: {**VEC_SPEC, "op": "concat", "parts": ["in"]}},
    {SPEC: {k: v for k, v in SEQ.items() if k != "reset"}},
    {OPERATOR: "Implement a module named chip_top using the special integration scheme."},
    {OPERATOR: "Implement a module named other_top.\n - input in (32 bits)\n - output out (32 bits)\n"},
    {OPERATOR: "| name | direction | width |\n|---|---|---|\n| in | input | 32 |\n| out | output | 32 |\n"},
    {"phase1/generated_docs/L1_DATASHEET.md": "The output is the byte-reversed input."},
], ids=["l9-top", "l9-width", "negative-chunk", "concat", "resetless-fsm", "opaque-prose",
        "other-module", "md-table", "prose-layer"])
def test_round_one_and_two_probes_hand_off(tmp_path, files):
    files = {SPEC: VEC_SPEC, **files}
    _handoff(_project(tmp_path, files), dispatcher.project_family(json.loads(json.dumps(files[SPEC]))))


@pytest.mark.parametrize("raw", [b"NaN", b"Infinity", b"-Infinity", b"1e999"])
@pytest.mark.parametrize("where", ["spec", "l9"])
def test_non_finite_json_hands_off(tmp_path, raw, where):
    if where == "spec":
        files = {SPEC: json.dumps(VEC_SPEC).encode()[:-1] + b', "chunk_note": ' + raw + b"}"}
    else:
        files = {SPEC: VEC_SPEC, L9: b'{"top_module": "chip_top", "top_ports": ' + raw + b"}"}
    assert "non-finite" in _handoff(_project(tmp_path, files), "vector_op")


@pytest.mark.parametrize("where", ["spec", "l9"])
def test_repeated_key_hands_off(tmp_path, where):
    if where == "spec":
        files = {SPEC: json.dumps(VEC_SPEC).encode()[:-1] + b', "chunk": 4}'}
    else:
        files = {SPEC: VEC_SPEC, L9: b'{"top_module": "chip_top", "top_module": "chip_top"}'}
    assert "repeated key" in _handoff(_project(tmp_path, files), "vector_op")


def test_second_nonempty_spec_hands_off(tmp_path):
    files = {SPEC: VEC_SPEC, "phase2/rtl_spec.json": {"module": "chip_top", "note": "other"}}
    _handoff(_project(tmp_path, files), "vector_op")


def test_l9_invalid_utf8_keeps_native_refusal(tmp_path):
    project = _project(tmp_path, {SPEC: VEC_SPEC, L9: b"\xff"})
    result = _run(project)
    assert result.status == "NOT_MEASURED"
    assert result.extras["refusal"] == "L9_INTERFACE_PARSE_REFUSED"
    assert not list(project.rglob("*.sv"))


def test_original_view_does_not_read_structured_spec(tmp_path):
    project = _project(tmp_path, {SPEC: VEC_SPEC, "input/phase1_prompt.md": BULLETS + NAND + "\n"})
    with _pl.rtl_input_view(project, "original"):
        result = _run(project)
    assert result.status == "PASS_WITH_WAIVERS" and "vector_op" not in result.extras.get("rejected_emitters", [])
    assert not list(project.rglob("*.sv"))


def test_retained_rtl_is_not_replaced(tmp_path):
    project = _project(tmp_path, {SPEC: VEC_SPEC, "phase2/stage1/rtl/chip_top.sv": "module chip_top; endmodule\n"})
    result = _run(project)
    assert result.status == "PASS" and "deterministic_generator" not in result.extras
    assert (project / "phase2/stage1/rtl/chip_top.sv").read_text() == "module chip_top; endmodule\n"


# -- truth_table: a typed 0/1 table is produced by its program ---------------

TT_SPEC = {"module": "chip_top", "inputs": ["a"], "outputs": ["y"],
           "rows": [{"in": "0", "out": "1"}, {"in": "1", "out": "0"}]}


def test_truth_table_spec_is_published_by_its_program(tmp_path):
    from truth_table_rtl_gen import generate
    assert _published(_project(tmp_path, {SPEC: TT_SPEC})) == generate(TT_SPEC)


@pytest.mark.parametrize("files, reason", [
    ({SPEC: {**TT_SPEC, "description": "Use only NAND gates."}}, "['description']"),
    ({SPEC: {**TT_SPEC, "logic_obligations": [NAND_ROW]}}, "DECLARED_LOGIC_OBLIGATION_UNSUPPORTED"),
    ({SPEC: {**TT_SPEC, "rows": [{"in": "0", "out": "x"}]}}, "is not a 0/1 in/out pair"),
    ({SPEC: TT_SPEC, L9: {"top_module": "chip_top",
                          "top_ports": _ports(("y", "output", 1), ("a", "input", 1))}},
     "differs from the emitted header"),
    ({SPEC: TT_SPEC, OPERATOR: "Implement a module named chip_top.\n - input a\n - output y\n" + NAND + "\n"},
     "operator logic_obligations="),
    ({SPEC: {**TT_SPEC, "inputs": ["a", "b"], "rows": [{"in": "11", "out": "1"}]}},
     "leaves 3 input combination(s) unstated and declares no default"),
], ids=["prose-field", "typed-obligation", "non-binary-row", "l9-order", "operator-obligation",
        "incomplete-no-default"])
def test_truth_table_declaring_more_than_the_table_hands_off(tmp_path, files, reason):
    assert reason in _handoff(_project(tmp_path, files), "truth_table")


def test_incomplete_truth_table_with_a_declared_default_is_published(tmp_path):
    from truth_table_rtl_gen import generate
    spec = {**TT_SPEC, "inputs": ["a", "b"], "rows": [{"in": "11", "out": "1"}], "default": "0"}
    assert _published(_project(tmp_path, {SPEC: spec})) == generate(spec)
