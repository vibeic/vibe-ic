"""Author-facing craft must not borrow another evaluation's answer authority."""
import json
from pathlib import Path

import pytest

import _lesson_digest


PLUGIN = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def lessons(tmp_path_factory):
    destination = tmp_path_factory.mktemp("lessons")
    assert _lesson_digest.render_lesson_digest(destination) > 0
    return (destination / "lessons.md").read_text()


def section(text, heading_fragment):
    return next(part for part in text.split("### Skill:")[1:]
                if heading_fragment in part.splitlines()[0])


def test_pipeline_advice_retains_alignment_without_a_named_answer(lessons):
    advice = section(lessons, "multi-stage pipeline")
    assert "Count the data stages" in advice
    assert "RTLLM" not in advice
    assert "multi_pipe_8bit" not in advice


def test_signed_division_advice_uses_source_not_prior_oracle(lessons):
    advice = section(lessons, "signed integer divider")
    assert "C-truncated" in advice and "DIVIDEND" in advice
    for authority in ("hidden TB", "dataset TB", "dataset's reference",
                      "host-PASS", "shipped reference's signed bug"):
        assert authority not in advice, authority


@pytest.mark.parametrize("heading", [
    "clock-divider output initial polarity",
    "triangle/sawtooth waveforms",
    "transparent passthrough",
    "protocol byte-LANE verbs",
])
def test_waveform_and_mapping_choices_do_not_come_from_tb_answers(lessons, heading):
    advice = section(lessons, heading)
    assert "spec" in advice.lower() or "source" in advice.lower()
    for authority in ("TB's expected", "only one the TB checks", "TB checks"):
        assert authority not in advice, authority


def test_sampling_advice_does_not_recover_hidden_driver_schedule(lessons):
    advice = section(lessons, "non-uniform stimulus stream")
    for authority in ("60 ns", "70 ns", "TB only checks", "TB's windows",
                      "reading the TB's stimulus timing"):
        assert authority not in advice, authority
    assert "input" in advice.lower()


@pytest.mark.parametrize("prompt,forbidden", [
    ("APB MMIO register file interrupt STATE readonly W1C address decode existing buggy RTL",
     ("what the TB exercises", "graded testbenches")),
    ("AXI stream registered stage fixed poll ready valid pipeline",
     ("poll RVALID a fixed number of edges later",)),
    ("whitebox harness delivery hierarchical parameter observer alias output identifier",
     ("ONE FLAT module", "inert observer net", "crashes every test")),
    ("ready valid request acknowledge transfer handshake",
     ("one full clock", "edge-based checker")),
])
def test_db_renderer_keeps_craft_without_unprovided_checker_authority(tmp_path, prompt, forbidden):
    assert _lesson_digest.render_ic_expert_db_digest(tmp_path, prompt, k=20) > 0
    advice = (tmp_path / "ic_expert_db.md").read_text()
    for authority in forbidden:
        assert authority not in advice, authority
    database = json.loads((PLUGIN / "agents/ic_expert_db/ic_expert_db.json").read_text())
    assert len(database["entries"]) >= 100
    assert sum(len(entry["lessons"]) for entry in database["entries"]) >= 200


def test_direct_authoring_skill_has_no_prior_benchmark_score():
    authoring = (PLUGIN / "skills/spec-to-rtl/SKILL.md").read_text()
    assert "runner's expected path" in authoring
    for prior_score in ("RTLLM 37/50", "0/50", "0/8"):
        assert prior_score not in authoring


def test_pulse_history_advice_does_not_force_a_previous_case_reset_choice(lessons):
    advice = section(lessons, "pulse / edge detector")
    for authority in ("baseline IS a legitimate leading zero", "Do NOT add a third",
                      "reference testbench failed", "making the output combinational matched"):
        assert authority not in advice, authority


def test_digest_header_does_not_certify_its_own_source_purity(lessons):
    header = lessons.split("\n### Skill:", 1)[0]
    assert "so reading them preserves blindness" not in header
    assert "current" in header.lower() and "input" in header.lower()


def test_digest_does_not_carry_a_previous_oracle_adoption_tier(lessons):
    assert "VERIFIED blind-absorbable" not in lessons
    assert "real CVDP oracle" not in lessons
