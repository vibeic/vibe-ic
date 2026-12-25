"""Source-syntax implementation counts must survive Program First authoring."""
from dataclasses import asdict
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import _specrtl_common as common
import deterministic_emit_chain as chain
import design_one_shot_runner as runner
import spec_artifact_registry as registry

SPEC = """Implement a module named parity_cell.
 - input a
 - input b
 - output parity
The output parity is 1 exactly when the input bits differ.
"""


@pytest.mark.parametrize(("clause", "family", "count"), [
    ("The circuit uses two always blocks to compute parity.", "always_family", 2),
    ("Use exactly one always block.", "always_family", 1),
    ("The module shall contain 3 always_comb blocks.", "always_comb", 3),
    ("Implementation:\nThe design uses\n four always blocks.", "always_family", 4),
    ("The module parity_cell must use zero initial blocks.", "initial", 0),
    ("Exactly two final blocks are required.", "final", 2),
    ("- Use exactly two always blocks.", "always_family", 2),
    ("## Implementation\n- Use exactly two always blocks.", "always_family", 2),
    ("Architecture\nUse exactly two always blocks.", "always_family", 2),
    ("The module must contain no initial blocks.", "initial", 0),
    ("The implementation must use exactly one `always_comb` block.", "always_comb", 1),
])
def test_exact_counts_keep_source_span_and_owner(clause, family, count):
    text = SPEC + clause
    contract = common.emission_spec_contract(text, top="parity_cell")
    row, = common.unsupported_logic_obligations(contract)
    assert (row.kind, row.family, row.count, row.module) == (
        "source_process_count", (family,), count, "parity_cell")
    assert text[slice(*row.source_span)] == row.source_sentence
    assert common.logic_obligations_from_records([asdict(row)], text) == [row]
    assert registry.generate(text, "parity_cell") == (None, None)
    kind, rtl, rejected = chain.try_emit_ex(text, top="parity_cell", check=False)
    assert kind is rtl is None
    assert rejected[0][0] == common.DECLARED_LOGIC_OBLIGATION_UNSUPPORTED


@pytest.mark.parametrize("clause", [
    "The module may use two always blocks.",
    "Use two always blocks. This requirement is withdrawn.",
    "The module must use two always blocks. The two always blocks are no longer required.",
    "The module uses two always blocks as an example.",
    "Use two always blocks (recommended, not mandatory).",
    "The module uses two always blocks at most.",
    "The module uses two always blocks at minimum.",
    "The module uses two always blocks for the reference model.",
    "The module uses two always blocks in the previous release.",
    "The module uses two always blocks for illustration only.",
    "Example. Use two always blocks.",
    "Use two always blocks or use three always blocks.",
    "Use two always blocks (or equivalent).",
    "The module uses two always blocks for the testbench.",
    "The old implementation used two always blocks.",
    "Two always blocks are not required.",
    "The module does not use two always blocks.",
    "The module uses two always blocks or three always blocks.",
    "The module uses two always blocks, or three always blocks.",
    "The module uses two always blocks (optional).",
    "The module uses two always blocks in the previous implementation.",
    "```text\nExample. Use two always blocks.\n```",
    "For example, use two always blocks.",
    "For module unrelated, use two always blocks.",
    "The module unrelated uses two always blocks.",
    '"Use two always blocks."',
    "// Use two always blocks.",
    "> Use two always blocks.",
    "The signal may be updated in an always block.",
])
def test_nonmandatory_or_foreign_process_prose_is_not_a_requirement(clause):
    contract = common.emission_spec_contract(SPEC + clause, top="parity_cell")
    assert not [r for r in contract.logic_obligations if r.kind == "source_process_count"]


def test_conflicting_exact_counts_survive_and_handoff():
    text = SPEC + "Use two always blocks. Use three always blocks."
    obligations = common.unsupported_logic_obligations(common.emission_spec_contract(text))
    assert [r.count for r in obligations] == [2, 3]
    assert chain.try_emit_ex(text, top="parity_cell", check=False)[1] is None


def test_derived_interface_cannot_erase_source_count():
    text = SPEC + "The circuit uses two always blocks."
    interface = json.dumps({"top_module": "parity_cell", "logic_obligations": []})
    rows = common.unsupported_logic_obligations(common.emission_spec_contract(
        text, interface, "parity_cell"))
    assert [row.count for row in rows] == [2]


@pytest.mark.parametrize("mode", ["original", "structured"])
def test_public_step_hands_off_before_any_generator(tmp_path, monkeypatch, mode):
    source = tmp_path / "input" / "phase1_prompt.md"
    source.parent.mkdir()
    source.write_text(SPEC + "The circuit uses two always blocks.")
    monkeypatch.setattr(runner._pl, "rtl_input", lambda project: mode)
    monkeypatch.setattr(runner, "_lookup_class",
                        lambda _: {"rtl_gen": "unexpected_class_generator.py"})
    def forbidden(*args, **kwargs):
        pytest.fail("generation was attempted despite an unsupported implementation count")
    monkeypatch.setattr(chain, "try_emit_ex", forbidden)
    monkeypatch.setattr(runner, "_typed_rtl_dispatch", forbidden)
    monkeypatch.setattr(runner.subprocess, "run", forbidden)
    result = runner.step_rtl_gen(tmp_path, "neutral_logic")
    assert result.status == "PASS_WITH_WAIVERS"
    assert result.extras["fallback_skill"] == "spec-to-rtl"
    assert result.extras["rejected_emitters"] == [common.DECLARED_LOGIC_OBLIGATION_UNSUPPORTED]
    assert not list(runner._pl.rtl_dir(tmp_path).glob("*"))


def test_structured_typed_obligation_handoff(tmp_path, monkeypatch):
    source = tmp_path / "input" / "phase1_prompt.md"
    source.parent.mkdir()
    clause = "Use two always blocks."
    source.write_text(SPEC + clause)
    row = {"kind": "source_process_count", "family": ["always_family"], "count": 2,
           "source_sentence": clause, "source_span": [len(SPEC), len(SPEC + clause)], "module": "parity_cell"}
    (source.parent / "rtl_spec.json").write_text(json.dumps(
        {"module": "parity_cell", "logic_obligations": [row]}))
    monkeypatch.setattr(runner._pl, "rtl_input", lambda project: "structured")
    monkeypatch.setattr(runner, "_lookup_class",
                        lambda _: {"rtl_gen": "unexpected_class_generator.py"})
    monkeypatch.setattr(runner, "_typed_rtl_dispatch", lambda *a: pytest.fail("typed emission"))
    monkeypatch.setattr(chain, "try_emit_ex", lambda *a: pytest.fail("chain emission"))
    result = runner.step_rtl_gen(tmp_path, "neutral_logic")
    assert result.status == "PASS_WITH_WAIVERS"
    assert result.extras["fallback_skill"] == "spec-to-rtl"
    assert not list(runner._pl.rtl_dir(tmp_path).glob("*"))


def test_unrestricted_generation_is_not_disabled():
    text = """Implement a module named sum_bit.
 - input a
 - input b
 - output sum
 - output cout
The module should implement a half adder. A half adder adds two bits
(with no carry-in) and produces a sum and carry-out.
"""
    # Exercise the real producer chain without running an EDA/compiler tool.
    baseline = chain.try_emit_ex(text, top="sum_bit", check=False)
    assert baseline[0] == "arithmetic" and baseline[1] and not baseline[2]
    optional = chain.try_emit_ex(text + "The module may use two always blocks.",
                                 top="sum_bit", check=False)
    assert optional == baseline
    required = chain.try_emit_ex(text + "The module uses two always blocks.",
                                 top="sum_bit", check=False)
    assert required[:2] == (None, None)
    assert required[2][0][0] == common.DECLARED_LOGIC_OBLIGATION_UNSUPPORTED

def test_coordinated_counts_preserved():
    text = SPEC + "Use two always blocks and one initial block."
    rows = common.unsupported_logic_obligations(common.emission_spec_contract(text))
    assert [(r.family, r.count) for r in rows] == [(("always_family",), 2), (("initial",), 1)]
    assert all(common.logic_obligations_from_records([asdict(r)], text) == [r] for r in rows)
    withdrawn = common.emission_spec_contract(text + " This requirement is withdrawn.")
    assert not common.unsupported_logic_obligations(withdrawn)


@pytest.mark.parametrize("clause,module", [
    ("Use two always blocks.", "foreign"),
    ("The module may use two always blocks.", "parity_cell"),
    ("Two always blocks are not required.", "parity_cell"),
    ("Use two always blocks.", "parity_cell"),
])
def test_derived_fake_or_foreign_rows_cannot_override_source(tmp_path, monkeypatch, clause, module):
    source = tmp_path / "input" / "phase1_prompt.md"
    source.parent.mkdir()
    source.write_text(SPEC)
    row = {"kind": "source_process_count", "family": ["always_family"], "count": 2,
           "source_sentence": clause, "source_span": [0, len(clause)], "module": module}
    declaration = {"module": "parity_cell", "logic_obligations": [row]}
    (source.parent / "rtl_spec.json").write_text(json.dumps(declaration))
    monkeypatch.setattr(runner._pl, "rtl_input", lambda project: "structured")
    assert runner._source_process_generation_refusals(tmp_path, SPEC) == []
    contract = common.emission_spec_contract(SPEC, json.dumps(declaration), "parity_cell")
    assert not common.unsupported_logic_obligations(contract)


def test_explicit_withdrawal_only_removes_matching_count():
    text = SPEC + ("Use two always blocks and one initial block. "
                   "The two always blocks are no longer required.")
    rows = common.unsupported_logic_obligations(common.emission_spec_contract(text))
    assert [(row.family, row.count) for row in rows] == [(("initial",), 1)]


@pytest.mark.parametrize("with_prose", [False, True])
def test_operator_typed_input_is_distinct_from_derived_projection(tmp_path, monkeypatch, with_prose):
    target = tmp_path / "input" / "rtl_spec.json"
    target.parent.mkdir()
    if with_prose:
        (target.parent / "phase1_prompt.md").write_text(SPEC)
    clause = "Use two always blocks."
    row = {"kind": "source_process_count", "family": ["always_family"], "count": 2,
           "source_sentence": clause, "source_span": [0, len(clause)], "module": "parity_cell"}
    target.write_text(json.dumps({"module": "parity_cell",
                                  "inputs": [{"name": "a"}], "outputs": [{"name": "parity"}],
                                  "rows": [{"in": "0", "out": "0"}], "default": "1",
                                  "logic_obligations": [row]}))
    monkeypatch.setattr(runner._pl, "rtl_input", lambda project: "structured")
    monkeypatch.setattr(runner, "_lookup_class",
                        lambda _: {"rtl_gen": "unexpected_class_generator.py"})
    monkeypatch.setattr(runner, "_typed_rtl_dispatch", lambda *a: pytest.fail("typed emission"))
    monkeypatch.setattr(chain, "try_emit_ex", lambda *a: pytest.fail("chain emission"))
    result = runner.step_rtl_gen(tmp_path, "neutral_logic")
    assert result.status == "PASS_WITH_WAIVERS"
    assert result.extras["fallback_skill"] == "spec-to-rtl"
    assert result.extras["rejected_emitters"] == [common.DECLARED_LOGIC_OBLIGATION_UNSUPPORTED]
    assert not list(runner._pl.rtl_dir(tmp_path).glob("*"))

@pytest.mark.parametrize("withdrawal", [
    "> This requirement is withdrawn.",
    "```text\nThis requirement is withdrawn.\n```",
    "Example. This requirement is withdrawn.",
    '"This requirement is withdrawn."',
])
def test_inactive_withdrawal_does_not_erase_real_requirement(withdrawal):
    text = SPEC + "Use two always blocks.\n" + withdrawal
    rows = common.unsupported_logic_obligations(common.emission_spec_contract(text))
    assert [(r.family, r.count) for r in rows] == [(("always_family",), 2)]
