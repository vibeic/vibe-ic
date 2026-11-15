"""The RTL generation step states what the producer chain reported.

`deterministic_emit_chain.try_emit_ex` returns, beside an accepted emit, what
the chain refused: a declared obligation no producer supports, an emit it
would not stand behind, a producer that raised. The step handed over after
any of these with the same sentence as for a prompt no producer recognised,
and `flow_phase_attribution.phase2_solving` read `rejected_emitters` and
`rejected_rules`, which the step no longer wrote.
"""
from __future__ import annotations

import sys
from pathlib import Path

PROGRAMS = Path(__file__).resolve().parents[1]
if str(PROGRAMS) not in sys.path:
    sys.path.insert(0, str(PROGRAMS))

import canonical_primitive_synth as primitive  # noqa: E402
import deterministic_emit_chain as chain  # noqa: E402
import design_one_shot_runner as runner  # noqa: E402
import flow_phase_attribution as attribution  # noqa: E402

_SPEC = ("Implement a module named majority_three with inputs a, b, c and output y. "
         "y is 1 when at least two inputs are 1.")
_OBLIGATION = "Use only 2-input NAND gates."
_PLAIN = "No deterministic producer completed this design. Invoke `spec-to-rtl`."


def _project(root: Path, text: str) -> Path:
    source = root / "phase1" / "input_doc"
    source.mkdir(parents=True)
    (source / "design_description.txt").write_text(text)
    return root


def _report(result) -> dict:
    return {"steps": [{"name": result.name, "status": result.status,
                       "detail": result.detail, "extras": result.extras}]}


def test_an_unsupported_declared_obligation_is_stated_by_the_step(tmp_path):
    """Through the real chain: the input declares a gate basis no producer builds."""
    project = _project(tmp_path, f"{_SPEC} {_OBLIGATION}")
    result = runner.step_rtl_gen(project, "unknown")
    assert result.status == "PASS_WITH_WAIVERS" and result.extras["fallback_skill"] == "spec-to-rtl"
    marker = "DECLARED_LOGIC_OBLIGATION_UNSUPPORTED"
    # the quoted clause ends its own sentence: one full stop, not two
    assert (f"No deterministic producer completed this design. The producer chain reported "
            f"{marker}: logic_basis: {_OBLIGATION} Invoke `spec-to-rtl`.") in result.detail
    assert result.extras["rejected_emitters"] == [marker]
    assert result.extras["rejected_rules"] == [f"logic_basis: {_OBLIGATION}"]
    assert not list((project / "phase2" / "stage1" / "rtl").glob("*"))

    solving = attribution.phase2_solving(_report(result), None)
    assert solving["solved_by"] == "AI_BACKUP" and solving["actor"] == "spec-to-rtl"
    assert solving["rejected"] == [{"attempt": 1, "emitters": [marker],
                                    "rules": [f"logic_basis: {_OBLIGATION}"],
                                    "detail": result.detail[:300]}]
    assert solving["emitter_absent_reason"].startswith(
        f"the producer chain reported {marker} and accepted no emit; ")


def test_every_refused_producer_and_reason_is_stated_once(tmp_path, monkeypatch):
    refused = [("first_producer", ["rule-b: second reason", "rule-a: first reason"]),
               ("second_producer", ["emitter raised (ValueError): stated", "rule-a: first reason"])]
    monkeypatch.setattr(chain, "try_emit_ex", lambda *args, **kwargs: (None, None, list(refused)))
    result = runner.step_rtl_gen(_project(tmp_path, _SPEC), "unknown")
    assert result.status == "PASS_WITH_WAIVERS"
    assert ("No deterministic producer completed this design."
            " The producer chain reported first_producer: rule-b: second reason; rule-a: first reason."
            " The producer chain reported second_producer: emitter raised (ValueError): stated;"
            " rule-a: first reason. Invoke `spec-to-rtl`.") in result.detail
    assert result.extras["rejected_emitters"] == ["first_producer", "second_producer"]
    assert result.extras["rejected_rules"] == ["emitter raised (ValueError): stated",
                                               "rule-a: first reason", "rule-b: second reason"]
    solving = attribution.phase2_solving(_report(result), None)
    assert solving["rejected"][0]["emitters"] == ["first_producer", "second_producer"]
    assert "first_producer, second_producer and accepted no emit" in solving["emitter_absent_reason"]


def test_a_prompt_no_producer_recognises_keeps_the_plain_hand_over(tmp_path, monkeypatch):
    monkeypatch.setattr(chain, "try_emit_ex", lambda *args, **kwargs: (None, None, []))
    monkeypatch.setattr(primitive, "detect_shape", lambda text: None)
    result = runner.step_rtl_gen(_project(tmp_path, _SPEC), "unknown")
    assert result.status == "PASS_WITH_WAIVERS"
    assert result.detail.startswith(_PLAIN + " Read this tree's authoring skill at ")
    assert "rejected_emitters" not in result.extras and "rejected_rules" not in result.extras
    solving = attribution.phase2_solving(_report(result), None)
    assert solving["rejected"] == []
    assert solving["emitter_absent_reason"].startswith("no deterministic emitter fired; ")
