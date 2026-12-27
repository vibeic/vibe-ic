"""Ordinary RTL producer and pre-turn role admission. All inputs are neutral."""
from copy import deepcopy
from pathlib import Path
import hashlib
import json
import shutil

import pytest
import benchmark_dispatch as dispatch
import blind_author_tools as roles
import flow_engine
from test_review_envelope_contract import _task as review_task

PLUGIN = Path(__file__).resolve().parents[2]


def _backup(tmp_path, *, model=False):
    run = tmp_path / "run"
    project = run / "projects/neutral"
    prompt = project / "input/phase1_prompt.md"
    prompt.parent.mkdir(parents=True)
    prompt.write_text("Design a neutral direct register interface.\n")
    if model:
        output = project / "phase2/stage1/sim_professional/ActualTop/expert_reference_tb.py"
        report = project / "reports/phase2/gates/professional_tb.json"
        report.parent.mkdir(parents=True)
        report.write_text(json.dumps({"out_dir": str(output.parent), "reference_model_handoff": {
            "schema": "vibeic.professional.reference_model_handoff.v1",
            "status": "REQUIRED", "fallback_skill": "testbench-gen", "artifact_path": str(output)}}))
    return dispatch._make_ai_backup_task("neutral", project, ["spec-to-rtl"],
        "neutral", "ordinary author", "neutral", tmp_path / "unused", run,
        required_top="PublicTop", exit_step="4" if model else "2", input_authority="original")


def _stage_minimal(task, tmp_path):
    """Neutral staged runtime with the exact currently required source bytes."""
    root = tmp_path / "runtime"
    inventory = task["actor_assignment"]
    paths = [x["relative_path"] for x in inventory["required_skills"].values()]
    paths += [x["relative_path"] for x in inventory["required_native_review_context"]]
    paths += ["flow/rtl_conventions.json"]
    for rel in set(paths):
        dest = root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(PLUGIN / rel, dest)
    return root


def _packet(task, root):
    context = roles.portable_actor_context(task, root)
    author = context["role"] == "AI_BACKUP"
    prompt = Path(task["read_prompt_from"] if author else task["prompt_path"]).read_text()
    body = {"role": "source-only-author" if author else "independent-current-candidate-review",
            "source": {"prompt": prompt, "original_files": []},
            "instructions": {"actor_context": context}, "delivery_contract": {"return": "neutral source response"}}
    instructions = body["instructions"]
    if author:
        instructions.update(skill=task["skill"], completion_record_contract=task["completion_record_contract"],
                            required_top_module=task["required_top_module"])
    else:
        instructions.update(program_routing=task["program_routing"],
                            program_review_obligations=roles.portable_review_obligations(task),
                            review_requirements=task["review_requirements"])
        snapshot = task["candidate_snapshot"]
        body.update(candidate=[{"name": Path(snapshot["source_rtl_paths"][0]).name,
                                "text": Path(snapshot["rtl_paths"][0]).read_text()}], native=[])
    if context["reference_model_required"]:
        instructions["reference_model_handoff"] = {"schema": task["reference_model_handoff"]["schema"], "status": "REQUIRED",
            "fallback_skill": task["reference_model_handoff"]["fallback_skill"], "artifact_alias": "reference-model-output", "authoring_contract": context["reference_model_authoring_contract"]}
    return body



def _preflight(task, packet, root):
    expected = _packet(task, root)
    expected_delivery = expected["delivery_contract"]
    kwargs = {"expected_delivery": expected_delivery}
    if task["actor_assignment"]["role"] == "AI_REVIEW":
        kwargs.update(expected_review_requirements=expected["instructions"]["review_requirements"],
                      expected_native=expected["native"])
    return roles.require_portable_actor_packet(task, packet, root, **kwargs)


def _new_issue(task, root):
    task = roles.bind_actor_assignment({k: v for k, v in task.items() if k != "task_sha256"}, root)
    if task["actor_assignment"]["role"] == "AI_BACKUP":
        task["task_sha256"] = hashlib.sha256(json.dumps(task, sort_keys=True).encode()).hexdigest()
    return task


@pytest.mark.parametrize("model", [False, True])
def test_actual_backup_issuance_and_preflight(tmp_path, model):
    task = _backup(tmp_path, model=model)
    root = _stage_minimal(task, tmp_path)
    a = roles.require_actor_assignment(task, root)
    assert a["role"] == "AI_BACKUP" and a["primary_skill"] == "spec-to-rtl"
    assert a["declared_skills"] == ["spec-to-rtl"]
    assert list(a["required_skills"]) == (["spec-to-rtl", "testbench-gen"] if model else ["spec-to-rtl"])
    packet = _packet(task, root)
    _preflight(task, packet, root)
    context = packet["instructions"]["actor_context"]
    assert set(context["skill_instructions"]) == set(a["required_skills"])
    assert str(tmp_path) not in json.dumps(context)
    assert "reference_model_handoff" in packet["instructions"] if model else "reference_model_handoff" not in packet["instructions"]
    if model:
        omitted = deepcopy(packet)
        del omitted["instructions"]["reference_model_handoff"]
        with pytest.raises(ValueError, match="required reference-model artifact"):
            _preflight(task, omitted, root)
        assert "ActualTop" in task["reference_model_handoff"]["artifact_path"]


def test_actual_review_issuance_and_required_role_context(tmp_path):
    task = review_task(tmp_path)
    root = _stage_minimal(task, tmp_path)
    a = roles.require_actor_assignment(task, root)
    assert a["role"] == "AI_REVIEW" and a["primary_skill"] == "rtl-review"
    packet = _packet(task, root)
    _preflight(task, packet, root)
    for missing in ("review_requirements", "program_review_obligations", "actor_context"):
        copy = deepcopy(packet)
        del copy["instructions"][missing]
        with pytest.raises(ValueError):
            _preflight(task, copy, root)


def test_actual_repair_producer_and_mounted_role_preflight(tmp_path):
    review = review_task(tmp_path)
    project = Path(review["project"])
    row = {"schema": "vibeic.benchmark.ai_repair_task.v2", "status": "AI_SEMANTIC_REPAIR_REQUIRED",
           "id": review["id"], "project": str(project), "review_path": review["review_path"],
           "reviewed_rtl_sha256": review["rtl_sha256"], "verified_challenge": {"sha256": "neutral"},
           "challenge_result": {"status": "FAIL"}, "repair_record_requirements": {"schema": "vibeic.benchmark.ai_repair_record.v1"},
           "repair_record_path": str(tmp_path/"run/ai_repairs/neutral/repair.json"),
           "required_next": "correct the RTL and return through native gates and fresh review"}
    task = dispatch._bind_repair_assignment(row, review)
    root = _stage_minimal(task, tmp_path)
    a = roles.require_actor_assignment(task, root)
    assert a["role"] == "AI_REPAIR" and a["primary_skill"] == "rtl-repair"
    assert task["prompt_path"] == review["prompt_path"]
    assert "write_rtl_to" in a["required_task_outputs"]
    with pytest.raises(ValueError, match="tool-free repair"):
        roles.portable_actor_context(task, root)
    row["status"] = "PROGRAM_GATE_NOT_MEASURED"
    with pytest.raises(ValueError, match="diagnostic"):
        dispatch._bind_repair_assignment(row, review)


@pytest.mark.parametrize("missing", ["skill", "declared_skills", "completion_record_contract",
                                     "write_rtl_to", "actor_assignment"])
def test_missing_required_task_material_refused_before_packet(tmp_path, missing):
    task = _backup(tmp_path)
    root = _stage_minimal(task, tmp_path)
    del task[missing]
    with pytest.raises(ValueError):
        roles.require_actor_assignment(task, root)


def test_missing_or_modified_skill_and_omitted_packet_context_refused(tmp_path):
    task = _backup(tmp_path)
    root = _stage_minimal(task, tmp_path)
    packet = _packet(task, root)
    broken = deepcopy(packet)
    del broken["instructions"]["actor_context"]["skill_instructions"]["spec-to-rtl"]
    with pytest.raises(ValueError, match="complete canonical role context"):
        _preflight(task, broken, root)
    skill = root/"skills/spec-to-rtl/SKILL.md"
    skill.write_text("invalid replacement")
    with pytest.raises(ValueError, match="differs from the issued"):
        roles.require_actor_assignment(task, root)
    skill.unlink()
    with pytest.raises(ValueError, match="required skill unavailable"):
        roles.require_actor_assignment(task, root)


def test_review_active_support_cannot_be_silently_dropped(tmp_path):
    task = review_task(tmp_path)
    project = Path(task["project"])
    rel = "agents/ic-expert-agent.md"
    captured = flow_engine.captured_review_rules(PLUGIN/rel)
    report = project/"reports/flow_engine.json"
    report.parent.mkdir(parents=True, exist_ok=True)
    row = {"name": "rtl_authoring", "review_skills": [{"skill": rel, "captured_rules": captured}]}
    report.write_text(json.dumps({"selected": 1, "run": 1, "steps": [row]}))
    task["program_verification"]["runner_invocation"] = {"native_gate_evidence":
        {"window_sha256": hashlib.sha256(report.read_bytes()).hexdigest()}}
    task = roles.bind_actor_assignment(task, PLUGIN)
    root = _stage_minimal(task, tmp_path)
    a = roles.require_actor_assignment(task, root)
    assert a["required_native_review_context"][0]["relative_path"] == rel
    with pytest.raises(ValueError, match="no approved portable projection"):
        roles.portable_actor_context(task, root)
    del row["review_skills"]
    report.write_text(json.dumps({"selected": 1, "run": 1, "steps": [row]}))
    task["program_verification"]["runner_invocation"]["native_gate_evidence"]["window_sha256"] = hashlib.sha256(report.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match="omitted its declared review_skills"):
        roles.bind_actor_assignment(task, PLUGIN)


def test_current_portable_block_is_complete_and_future_content_is_automatic(tmp_path):
    task = _backup(tmp_path)
    root = _stage_minimal(task, tmp_path)
    skill = root/"skills/spec-to-rtl/SKILL.md"
    text = skill.read_text()
    new_rule = "Keep the source-defined observation boundary unchanged in every challenge."
    marker = "<!-- /vibeic-portable-actor-context -->"
    skill.write_text(text.replace(marker, new_rule + "\n\n" + marker))
    # A new producer issues against the changed canonical content; the old
    # issued role deliberately cannot be replayed against changed skill bytes.
    with pytest.raises(ValueError):
        roles.require_actor_assignment(task, root)
    task = _new_issue(task, root)
    packet = _packet(task, root)
    assert new_rule in packet["instructions"]["actor_context"]["skill_instructions"]["spec-to-rtl"]
    _preflight(task, packet, root)
    skill.write_text(skill.read_text().replace(marker, ""))
    task = _new_issue(task, root)
    with pytest.raises(ValueError, match="missing or ambiguous"):
        roles.portable_actor_context(task, root)


def test_actual_source_routing_reviewer_mounted_complete_role(tmp_path):
    task = review_task(tmp_path)
    project = Path(task["project"])
    rows = [{"name": name, "review_skills": flow_engine.review_skills(name)}
            for name in ("rtl_authoring", "rtl_validation_and_lint", "functional_simulation_and_coverage")]
    assert all(row["review_skills"] for row in rows)
    report = project/"reports/flow_engine.json"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(json.dumps({"selected": len(rows), "run": len(rows), "steps": rows}))
    task["program_verification"]["runner_invocation"] = {"native_gate_evidence":
        {"window_sha256": hashlib.sha256(report.read_bytes()).hexdigest()}}
    task = roles.bind_actor_assignment(task, PLUGIN)
    root = _stage_minimal(task, tmp_path)
    actual = roles.require_actor_assignment(task, root)
    assert {x["relative_path"] for x in actual["required_native_review_context"]} == {
        item["skill"] for row in rows for item in row["review_skills"]}
    assert any(x["captured_rules"] for x in actual["required_native_review_context"])
    with pytest.raises(ValueError, match="no approved portable projection"):
        roles.portable_actor_context(task, root)
    unavailable = root/actual["required_native_review_context"][0]["relative_path"]
    unavailable.unlink()
    with pytest.raises(ValueError, match="required native reviewer skill unavailable"):
        roles.require_actor_assignment(task, root)


def test_exact_packet_wrong_values_rejected(tmp_path):
    task = _backup(tmp_path, model=True)
    root = _stage_minimal(task, tmp_path)
    packet = _packet(task, root)
    for key, val in (("required_top_module", "WrongTop"),
                     ("completion_record_contract", {"schema": "wrong"})):
        bad = deepcopy(packet); bad["instructions"][key] = val
        with pytest.raises(ValueError):
            _preflight(task, bad, root)
    bad = deepcopy(packet); bad["source"]["prompt"] += " changed"
    with pytest.raises(ValueError, match="prompt differs"):
        _preflight(task, bad, root)
    bad = deepcopy(packet); bad["instructions"]["reference_model_handoff"]["authoring_contract"] = {"wrong": True}
    with pytest.raises(ValueError, match="required reference-model artifact"):
        _preflight(task, bad, root)
    review = review_task(tmp_path/"review")
    rr = _stage_minimal(review, tmp_path/"review")
    packet = _packet(review, rr)
    bad = deepcopy(packet); bad["candidate"][0]["text"] += " changed"
    with pytest.raises(ValueError, match="candidate/native scope"):
        _preflight(review, bad, rr)
    bad = deepcopy(packet); bad["instructions"]["program_review_obligations"]["obligation_count"] += 1
    with pytest.raises(ValueError, match="obligations or routing"):
        _preflight(review, bad, rr)


def test_in_place_model_context_mutation_cannot_change_program_authority(tmp_path):
    task = _backup(tmp_path, model=True)
    root = _stage_minimal(task, tmp_path)
    packet = _packet(task, root)
    packet["instructions"]["actor_context"]["reference_model_authoring_contract"]["artifact_filename"] = "wrong.py"
    with pytest.raises(ValueError, match="complete canonical role context"):
        _preflight(task, packet, root)
    assert roles.portable_actor_context(task, root)["reference_model_authoring_contract"]["artifact_filename"] == "expert_reference_tb.py"


def test_role_specific_producer_convention_and_top_note_not_omitted(tmp_path):
    author = _backup(tmp_path/"author")
    ar = _stage_minimal(author, tmp_path/"author")
    context = roles.portable_actor_context(author, ar)
    assert context["rtl_conventions"] == author["rtl_conventions"]
    assert context["required_top_module_note"] == author["required_top_module_note"]
    assert "LAYOUT requirement" in context["required_top_module_note"]
    reviewer = review_task(tmp_path/"reviewer")
    rr = _stage_minimal(reviewer, tmp_path/"reviewer")
    context = roles.portable_actor_context(reviewer, rr)
    assert context["rtl_conventions"] == reviewer["rtl_conventions"]
    assert "missing required startup default is blocking" in context["rtl_conventions"]
    packet = _packet(reviewer, rr)
    del packet["instructions"]["actor_context"]["rtl_conventions"]
    with pytest.raises(ValueError, match="complete canonical role context"):
        _preflight(reviewer, packet, rr)


def test_independent_seven_mutations_are_refused(tmp_path):
    author = _backup(tmp_path/"author")
    rt = _stage_minimal(author, tmp_path/"author")
    changed = deepcopy(author)
    changed["write_rtl_to"] = str(tmp_path/"foreign/phase2/stage1/rtl")
    with pytest.raises(ValueError, match="RTL output differs"):
        roles.require_actor_assignment(changed, rt)
    packet = _packet(author, rt)
    for mutation in ("history", "source_history"):
        bad = deepcopy(packet)
        if mutation == "history":
            bad["history"] = "unissued"
        else:
            bad["source"]["history"] = "unissued"
        with pytest.raises(ValueError):
            _preflight(author, bad, rt)
    bad = deepcopy(author)
    bad.update(skill="rtl-review", declared_skills=["rtl-review"])
    with pytest.raises(ValueError, match="existing declared RTL route"):
        roles.bind_actor_assignment(bad, PLUGIN)
    reviewer = review_task(tmp_path/"review")
    rr = _stage_minimal(reviewer, tmp_path/"review")
    bad = deepcopy(reviewer)
    bad.update(skill="spec-to-rtl", declared_skills=["spec-to-rtl"])
    with pytest.raises(ValueError, match="review task cannot"):
        roles.bind_actor_assignment(bad, PLUGIN)
    packet = _packet(reviewer, rr)
    for field in ("review_requirements", "native"):
        bad = deepcopy(packet)
        if field == "native":
            bad[field] = [{"arbitrary": "truthy"}]
        else:
            bad["instructions"][field] = {"arbitrary": "truthy"}
        with pytest.raises(ValueError, match="canonical transport projection"):
            _preflight(reviewer, bad, rr)


def test_existing_optimization_route_alternatives_are_not_wrongly_forbidden(tmp_path):
    from task_nature_route import NATURE_ENTRY
    skills = NATURE_ENTRY["optimization"]["plugin_entry"]["ai_backup"]
    assert skills == ["rtl-review", "synth-doctor", "ppa-predict"]
    run = tmp_path/"run"
    project = run/"projects/neutral"
    prompt = project/"input/phase1_prompt.md"
    prompt.parent.mkdir(parents=True); prompt.write_text("Improve the neutral implementation under the declared target.\n")
    task = dispatch._make_ai_backup_task("neutral", project, skills, "route_declaration",
        "ordinary source-defined optimization", "neutral", tmp_path/"unused", run, input_authority="original")
    runtime = _stage_minimal(task, tmp_path)
    assignment = roles.require_actor_assignment(task, runtime)
    assert assignment["primary_skill"] == "rtl-review" and assignment["declared_skills"] == skills
    assert list(assignment["required_skills"]) == ["rtl-review"]


def test_mounted_review_input_identity_cannot_be_rebound(tmp_path):
    task = review_task(tmp_path)
    root = _stage_minimal(task, tmp_path)
    for field in ("prompt_sha256", "rtl_sha256"):
        wrong = deepcopy(task); wrong[field] = "0" * 64
        with pytest.raises(ValueError, match="differs from the issued"):
            roles.require_actor_assignment(wrong, root)
