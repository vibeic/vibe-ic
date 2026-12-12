"""A step's review is handed the skill its row routes to and every captured rule in it.

The IC expert reviews every tool result. `benchmark/CAPTURE_ROUTING.json` `flow_steps`
names, for each `flow/steps.json` row, the skill files that review reads; `flow_engine`
copies them, with each `## Captured rule` or `### Skill:` heading, line and first sentence, into the
step's `result.json` as `review_skills`. Routing only: no verdict depends on it.
"""
import json
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import flow_engine as engine  # noqa: E402

PLUGIN = Path(__file__).resolve().parents[2]
ROUTING = json.loads(engine.REVIEW_ROUTING.read_text())
STEP_NAMES = [row["name"] for row in engine.read_json(engine.TABLE)["steps"]]
RULE = re.compile(r"(?:#{2,3} .*Captured rule|### Skill:\s*\S)")


def rule_lines(relative):
    return [number for number, line in enumerate((PLUGIN / relative).read_text().splitlines(), 1)
            if RULE.match(line)]


def finished(tmp_path, name):
    (tmp_path / "steps" / name).mkdir(parents=True)
    row = {"name": name, "title": name, "checks": []}
    return engine.finish_step(tmp_path, row, {"kind": "adapter"}, engine.ToolResult(True, 0, {}),
                              {}, {}, elapsed=0)


def test_every_step_row_has_a_review_route_to_existing_files():
    routed = {key: value for key, value in ROUTING["flow_steps"].items() if not key.startswith("_")}
    assert sorted(routed) == sorted(STEP_NAMES)
    for name, files in routed.items():
        for relative in files:
            assert (PLUGIN / relative).is_file(), (name, relative)


@pytest.mark.parametrize("name", STEP_NAMES)
def test_a_step_result_carries_its_routed_skills_and_all_their_captured_rules(tmp_path, name):
    result = finished(tmp_path, name)

    expected = ROUTING["flow_steps"][name] or [ROUTING["default_routing"]["bucket_B_skill_file"]]
    assert [entry["skill"] for entry in result["review_skills"]] == expected
    for entry in result["review_skills"]:
        lines = rule_lines(entry["skill"])
        assert [rule["line"] for rule in entry["captured_rules"]] == lines
        assert all(rule["lead"] for rule in entry["captured_rules"])


def test_a_step_without_a_routed_skill_reads_the_default_expert_file(tmp_path):
    name = next(name for name in STEP_NAMES if not ROUTING["flow_steps"][name])
    result = finished(tmp_path, name)

    default = ROUTING["default_routing"]["bucket_B_skill_file"]
    assert [entry["skill"] for entry in result["review_skills"]] == [default]
    assert [rule["line"] for rule in result["review_skills"][0]["captured_rules"]] == rule_lines(default)


@pytest.mark.parametrize("name, heading", [
    ("structural_rtl_preflight", "Skill: port-name authority comes from the supplied interface contract"),
    ("rtl_validation_and_lint", 'Skill: fix a "mixing blocking and non-blocking" lint warning IN PLACE'),
    ("rtl_cdc_and_rdc", "Skill: carry a single-cycle event across clock domains as a HELD level"),
    ("implemented_netlist_cdc_and_rdc", "Skill: a multi-clock bridge clocks each side's logic"),
    ("analog_block_signoff", "Skill: flow signoff judgment"),
    ("signoff_aggregation", "Skill: flow signoff judgment"),
])
def test_step_review_receives_existing_relevant_craft(tmp_path, name, heading):
    result = finished(tmp_path, name)
    expected = ("skills/compliance-gate-spot-check/SKILL.md" if "signoff" in name
                else "skills/rtl-review/SKILL.md")
    craft = next(entry for entry in result["review_skills"] if entry["skill"] == expected)
    assert any(rule["heading"].startswith(heading) for rule in craft["captured_rules"])


@pytest.mark.parametrize("name, skill, heading", [
    ("candidate_signal_integrity", "skills/sta-review/SKILL.md",
     "Captured rule — Glitch noise is decided inside native timing windows"),
    ("constraint_validation", "skills/sta-review/SKILL.md",
     "Captured rule — Apply a shared SDC to the linked top"),
    ("pre_layout_timing", "skills/sta-review/SKILL.md",
     "Captured rule — Apply a shared SDC to the linked top"),
    ("analog_measurement_testbench", "skills/ams-sim/SKILL.md",
     "Captured rule — Put computed stimulus corners on a time grid"),
    ("formal_verification", "skills/formal-verify/SKILL.md",
     "Captured rule — take the program-emitted document reference"),
    ("final_test_pattern_replay", "agents/ic-expert-agent.md",
     "Skill: a zero-delay test-pattern replay applies the declared input arrival"),
    ("dft_architecture_and_insertion", "agents/ic-expert-agent.md",
     "Skill: an attached MBIST is not measured memory-fault coverage"),
    ("final_test_patterns_and_test_activity", "agents/ic-expert-agent.md",
     "Skill: without scan, the functional suite is the production pattern set"),
    ("final_test_pattern_replay", "agents/ic-expert-agent.md",
     "Skill: an all-X tester replay is first a question about the shipped vectors"),
    ("functional_simulation_and_coverage", "skills/testbench-gen/SKILL.md",
     "Captured rule — Model live register readback at the accepted read edge"),
    ("candidate_gate_level_simulation", "skills/testbench-gen/SKILL.md",
     "Captured rule — Drive serial stimulus outside the capture window"),
    ("final_sdf_gate_level_replay", "skills/testbench-gen/SKILL.md",
     "Captured rule — Drive serial stimulus outside the capture window"),
    ("final_sdf_gate_level_replay", "skills/phase3-backend-verify/SKILL.md",
     "Captured rule — confirm the SDF actually delayed the gates"),
    ("candidate_electromigration", "skills/ir-drop-triage/SKILL.md",
     "Captured rule — EM limits carry their temperature"),
    ("candidate_signal_integrity", "skills/sta-review/SKILL.md",
     "Captured rule — Qualify transient solver speedups on unchanged signal-integrity cases"),
    ("candidate_ir_drop", "skills/ir-drop-triage/SKILL.md",
     "Captured rule — a tool refusing its input is NOT_MEASURED"),
    ("candidate_signal_integrity", "skills/sta-review/SKILL.md",
     "Captured rule — glitch margins and repairs use the receiver's own levels"),
    ("functional_simulation_and_coverage", "skills/testbench-gen/SKILL.md",
     "Captured rule — a pass counter counts only where a failure reads it"),
])
def test_captured_step_lessons_reach_the_step_review(tmp_path, name, skill, heading):
    result = finished(tmp_path, name)
    craft = next(entry for entry in result["review_skills"] if entry["skill"] == skill)
    assert any(rule["heading"].startswith(heading) for rule in craft["captured_rules"])


@pytest.mark.parametrize("name", ["early_fpga_verification", "final_fpga_verification"])
def test_fpga_review_receives_existing_led_observation_craft(tmp_path, name):
    result = finished(tmp_path, name)
    assert "skills/fpga-led-probe-allocation/SKILL.md" in [
        entry["skill"] for entry in result["review_skills"]]


@pytest.mark.parametrize("heading", ["## Captured rule — wires", "### Skill: Wires"])
def test_the_rule_lead_is_the_first_sentence_of_the_rule(tmp_path, heading):
    routing = tmp_path / "benchmark/CAPTURE_ROUTING.json"
    skill = tmp_path / "skills/fixture/SKILL.md"
    routing.parent.mkdir(parents=True)
    skill.parent.mkdir(parents=True)
    routing.write_text(json.dumps({"flow_steps": {"step": ["skills/fixture/SKILL.md"]}}))
    skill.write_text(f"# Fixture\n\n{heading}\n\nRead the layer\nfirst. Then repair.\n")

    assert engine.review_skills("step", routing) == [{"skill": "skills/fixture/SKILL.md",
        "captured_rules": [{"line": 3, "heading": heading.lstrip("# "),
                            "lead": "Read the layer first."}]}]


def test_every_captured_rule_in_a_skill_reaches_a_native_step_review():
    delivered = {(entry["skill"], rule["line"])
                 for name in STEP_NAMES
                 for entry in engine.review_skills(name)
                 for rule in entry["captured_rules"]}
    captured = {(str(path.relative_to(PLUGIN)), number)
                for path in PLUGIN.glob("skills/*/SKILL.md")
                for number, line in enumerate(path.read_text().splitlines(), 1)
                if re.match(r"#{1,6}\s+.*Captured rule", line, re.IGNORECASE)}
    assert captured <= delivered, sorted(captured - delivered)


def test_every_captured_rule_has_a_step_review_or_benchmark_command_route():
    read = {entry["skill"] for name in STEP_NAMES for entry in engine.review_skills(name)}
    # Benchmark review skills are invoked by their command, not by a physical row.
    command = (PLUGIN / "commands/vibe-ic-benchmark.md").read_text()
    for topic, skill, invocation in [
        ("benchmark.verify_claim_done", "skills/benchmark-verify/SKILL.md", "`benchmark-verify` skill"),
        ("publish.figure_agreement", "skills/open-benchmark-methodology/SKILL.md",
         'Skill(skill="vibe-ic:open-benchmark-methodology")'),
    ]:
        assert ROUTING["steps"][topic]["bucket_B_skill_file"] == skill
        assert invocation in command
        read.add(skill)
    for entry, skills in ROUTING["operating_entries"].items():
        entry_file = PLUGIN / entry
        assert entry_file.is_file(), entry
        for skill in skills:
            skill_file = PLUGIN / skill
            assert skill_file.is_file(), (entry, skill)
            assert skill_file.parent.name in entry_file.read_text(), (entry, skill)
            read.add(skill)
    holders = {str(path.relative_to(PLUGIN)) for path in
               [*PLUGIN.glob("skills/*/SKILL.md"), PLUGIN / "agents/ic-expert-agent.md"]
               if rule_lines(path.relative_to(PLUGIN))}
    assert holders <= read, sorted(holders - read)


@pytest.mark.parametrize("name", ["candidate_gate_level_simulation", "final_sdf_gate_level_replay"])
def test_gls_review_receives_settled_reference_sampling_craft(tmp_path, name):
    result = finished(tmp_path, name)
    skill = next(entry for entry in result["review_skills"]
                 if entry["skill"] == "skills/testbench-gen/SKILL.md")
    assert any(rule["heading"] == "Skill: Reuse the reference model with physical propagation delays"
               for rule in skill["captured_rules"])


def test_benchmark_review_task_directs_the_agent_to_native_row_skills(tmp_path):
    from test_benchmark_program_first_ai_review import _task

    _, task, _ = _task(tmp_path)
    reading = task["program_verification"]["native_review_reading"]
    assert "reports/flow_engine.json" in reading
    assert "review_skills" in reading
    assert "captured rules" in reading
