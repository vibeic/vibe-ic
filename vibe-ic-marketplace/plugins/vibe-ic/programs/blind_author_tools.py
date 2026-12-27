"""Stage the plugin runtime for an author without private host/test assets.

The caller mounts this directory, the current input and the work directory.
The source checkout, benchmark datasets and host result storage stay outside
that mount. This does not sandbox an actor running directly on the host.
"""
from pathlib import Path
import shutil


_PRIVATE_DIRS = {"tests", "test", "calibration", "benchmark", "node_modules",
                 "__pycache__", ".pytest_cache", ".git"}
_HOST_FILES = {
    "cvdp_complete_census_baseline.json", "published_record_staleness_baseline.json",
    "execution_backend_policy.json", "execution_analog_contracts.json",
    "execution_modes_portfolio.json", "verify_fail_triage.py",
    "tb_vcs_only_construct_detect.py", "tb_vcs_only_construct_remediate.py",
    "verilator_timing_fallback_check.py", "blindness_audit.py",
    "eda_image_preflight.py", "harness_verdict_forgery_gate.py",
}


def stage(destination: Path, source: Path = Path(__file__).resolve().parents[1]) -> Path:
    destination, source = Path(destination), Path(source)
    if (destination.resolve().is_relative_to(source.resolve())
            or source.resolve().is_relative_to(destination.resolve())):
        raise ValueError("Author support output must be outside the plugin source")
    # This is the caller-owned runtime output, rebuilt on context refresh so
    # stale private files cannot survive a later, narrower source selection.
    if destination.is_symlink():
        destination.unlink()
    elif destination.exists():
        shutil.rmtree(destination)
    destination.mkdir(parents=True, exist_ok=False)
    def ignore(directory, names):
        return {name for name in names if name in _PRIVATE_DIRS or name in _HOST_FILES
                or name.startswith("benchmark_") or (Path(directory) / name).is_symlink()}
    # Copy only runtime roots. Nothing under host benchmark/history is inspected.
    for name in ("programs", "agents", "skills", "flow", "schemas", "templates", ".claude-plugin"):
        root = source / name
        if root.is_dir() and not root.is_symlink():
            shutil.copytree(root, destination / name, ignore=ignore, dirs_exist_ok=True)
    return destination


# The dispatcher already owns which task schema/role is issued and which
# project artifacts it requires.  Validate those same fields at delivery;
# a worklist filename is not authority to assign a diagnostic row to AI.
_ACTOR_TASKS = {
    "vibeic.benchmark.ai_backup_task.v1": (
        "AI_BACKUP", ("read_prompt_from", "prompt_sha256", "public_original_input",
                      "input_authority", "initial_output_manifest", "rtl_conventions",
                      "completion_record_contract", "required_top_module_note"),
        ("write_rtl_to", "completion_record_path")),
    "vibeic.benchmark.ai_review_task.v3": (
        "AI_REVIEW", ("prompt_path", "prompt_sha256", "public_original_input",
                      "candidate_snapshot", "rtl_sha256", "program_routing",
                      "program_verification", "program_review_obligations",
                      "rtl_conventions", "review_requirements"),
        ("review_path", "challenge_path")),
    "vibeic.benchmark.ai_repair_task.v2": (
        "AI_REPAIR", ("prompt_path", "prompt_sha256", "public_original_input", "review_path",
                      "reviewed_rtl_sha256", "repair_record_requirements",
                      "verified_challenge", "challenge_result", "rtl_conventions",
                      "required_next"),
        ("write_rtl_to", "repair_record_path")),
}


def _required_review_context(task: dict, source: Path) -> list[dict]:
    """Read the already-bound native window's declared reviewer support."""
    import hashlib
    import json

    invocation = task["program_verification"].get("runner_invocation")
    if invocation is None:
        return []
    binding = invocation.get("native_gate_evidence")
    report = Path(task["project"]) / "reports/flow_engine.json"
    if not isinstance(binding, dict) or not report.is_file() or report.resolve() != report:
        raise ValueError("review assignment lacks the declared native window binding")
    data = report.read_bytes()
    if hashlib.sha256(data).hexdigest() != binding.get("window_sha256"):
        raise ValueError("review assignment native window changed")
    window = json.loads(data)
    rows = window.get("steps")
    if (not isinstance(rows, list) or window.get("selected") != len(rows)
            or window.get("run") != len(rows)):
        raise ValueError("review assignment native window is incomplete")
    required = []
    for row in rows:
        entries = row.get("review_skills")
        if not isinstance(entries, list):
            raise ValueError("native row omitted its declared review_skills")
        for item in entries:
            if not isinstance(item, dict) or set(item) != {"skill", "captured_rules"}:
                raise ValueError("malformed native reviewer support")
            relative = Path(item["skill"])
            path = source / relative
            if (relative.is_absolute() or len(relative.parts) < 2
                    or relative.parts[0] not in {"skills", "agents"} or ".." in relative.parts
                    or path.resolve() != path or not path.is_file()):
                raise ValueError("required native reviewer skill unavailable")
            raw = path.read_bytes()
            captured = item["captured_rules"]
            if (not isinstance(captured, list)
                    or any(not isinstance(rule, dict) or set(rule) != {"line", "heading", "lead"}
                           or type(rule["line"]) is not int or rule["line"] <= 0
                           or not isinstance(rule["heading"], str) or not isinstance(rule["lead"], str)
                           for rule in captured)):
                raise ValueError("malformed captured reviewer rules")
            from flow_engine import captured_review_rules
            if captured != captured_review_rules(path):
                raise ValueError("declared captured reviewer rules changed")
            # The selected native window already binds these captured rules;
            # preserve them exactly and bind the actual staged source file.
            entry = {"relative_path": relative.as_posix(),
                     "sha256": hashlib.sha256(raw).hexdigest(),
                     "captured_rules": captured}
            if entry not in required:
                required.append(entry)
    return required


def _assignment_material(task: dict, source: Path) -> dict:
    """Describe the existing ordinary RTL handoff, without selecting an actor.

    A source pointer is relative to the exact staged author runtime; it is
    not a host pathname or a claim that the agent has read the skill.
    """
    import hashlib
    import re

    if task.get("model_request") is not None:
        raise ValueError("simulation-model delivery has a separate task contract")
    spec = _ACTOR_TASKS.get(task.get("schema"))
    if spec is None:
        raise ValueError("not an ordinary executable RTL actor task")
    role, inputs, outputs = spec
    for field in (*inputs, *outputs):
        if field not in task or (field != "required_top_module_note" and (task[field] is None or task[field] == "")):
            raise ValueError(f"{role} assignment is missing {field}")
    project = Path(task.get("project") or "")
    run = Path(task.get("actor_run_root") or "")
    if (not project.is_absolute() or project.resolve() != project
            or not run.is_absolute() or run.resolve() != run):
        raise ValueError("actor assignment project/run identity is missing or invalid")
    prompt_field = "read_prompt_from" if role == "AI_BACKUP" else "prompt_path"
    if task[prompt_field] != str(project / "input/phase1_prompt.md"):
        raise ValueError("actor assignment prompt is outside its issued project")
    for field in outputs:
        path = task[field]
        if (not isinstance(path, str) or not Path(path).is_absolute()
                or Path(path).resolve() != Path(path)):
            raise ValueError(f"{role} invalid output artifact: {field}")
    if role in ("AI_BACKUP", "AI_REPAIR") and task["write_rtl_to"] != str(project / "phase2/stage1/rtl"):
        raise ValueError("actor assignment RTL output differs from its issued project")
    if role == "AI_BACKUP" and task["completion_record_path"] != str(project / "phase2/stage1/ai_backup_author.json"):
        raise ValueError("actor assignment completion output differs from its issued project")
    if role == "AI_REVIEW" and (not Path(task["review_path"]).is_relative_to(run / "ai_reviews")
            or not Path(task["challenge_path"]).is_relative_to(run / "ai_verification_challenges")
            or Path(task["challenge_path"]).name != "challenge_tb.sv"):
        raise ValueError("actor assignment review/challenge output differs from its issued run")
    if role == "AI_REPAIR" and (not Path(task["repair_record_path"]).is_relative_to(run / "ai_repairs")
            or not Path(task["review_path"]).is_relative_to(run / "ai_reviews")):
        raise ValueError("actor assignment repair output differs from its issued run")
    if role == "AI_REPAIR" and task.get("status") not in (
            "AI_SEMANTIC_REPAIR_REQUIRED", "PROGRAM_GATE_INELIGIBLE"):
        raise ValueError("repair worklist diagnostic is not an actor assignment")
    skills = task.get("declared_skills")
    primary = task.get("skill")
    if (not isinstance(skills, list) or not skills or skills[0] != primary
            or any(not isinstance(s, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", s)
                   for s in skills) or len(set(skills)) != len(skills)):
        raise ValueError(f"{role} assignment is missing its declared primary skill")
    if role == "AI_REVIEW" and skills != ["rtl-review"]:
        raise ValueError("review task cannot be assigned an author skill")
    if role == "AI_REPAIR" and skills != ["rtl-repair"]:
        raise ValueError("repair task cannot be assigned another role")
    if role == "AI_BACKUP":
        from task_nature_route import NATURE_ENTRY
        declared = [entry.get("plugin_entry", {}).get("ai_backup") for entry in NATURE_ENTRY.values()]
        if task.get("handoff_source") == "rtl_gen_waive":
            # The canonical dispatcher verifies its actual WAIVE selection at
            # issuance. This pre-turn check also requires the immutable task
            # digest, not a newly reclassified arbitrary skill.
            if len(skills) != 1:
                raise ValueError("author WAIVE requires exactly its issued fallback")
        elif skills not in declared and skills != ["testbench-gen"]:
            raise ValueError("author skills do not match an existing declared RTL route or Step-4 fallback")
    required = [primary]
    handoff = task.get("reference_model_handoff")
    if handoff is None and str(task.get("required_next", "")).startswith(
            "Step 4 requires a usable reference model:"):
        raise ValueError("reference-model assignment omitted its required handoff")
    if handoff is not None:
        if (not isinstance(handoff, dict)
                or handoff.get("schema") != "vibeic.professional.reference_model_handoff.v1"
                or handoff.get("status") != "REQUIRED"
                or handoff.get("fallback_skill") != "testbench-gen"):
            raise ValueError("invalid required reference-model handoff")
        project = Path(task["project"]).resolve()
        path = Path(handoff.get("artifact_path") or "")
        if not path.is_absolute() or path.resolve() != path or not path.is_relative_to(project):
            raise ValueError("required reference-model artifact is outside the project")
        parts = path.relative_to(project).parts
        if (len(parts) != 5 or parts[:3] != ("phase2", "stage1", "sim_professional")
                or not re.fullmatch(r"[A-Za-z_]\w*", parts[3])
                or parts[4] != "expert_reference_tb.py"):
            raise ValueError("required reference-model artifact is not the producer's declared output")
        import json
        report = project / "reports/phase2/gates/professional_tb.json"
        if not report.is_file() or report.resolve() != report:
            raise ValueError("reference-model assignment lacks its actual producer report")
        produced = json.loads(report.read_text(encoding="utf-8"))
        if (produced.get("reference_model_handoff") != handoff
                or produced.get("out_dir") != str(path.parent)):
            raise ValueError("required reference-model artifact differs from the actual producer report")
        expected = ("Step 4 requires a usable reference model: author or correct "
                    f"{path} from the visible input, then run "
                    "--resume to re-measure the same bytes and submit a fresh AI review; "
                    "an independent semantic PASS does not discharge a required "
                    "in-scope gate failure")
        if task.get("required_next") != expected:
            raise ValueError("reference-model assignment omitted its exact required next action")
        if "testbench-gen" not in required:
            required.append("testbench-gen")
    review_context = _required_review_context(task, source) if role == "AI_REVIEW" else []
    artifacts = {}
    for skill in required:
        rel = f"skills/{skill}/SKILL.md"
        path = source / rel
        if not path.is_file() or path.resolve() != path or not path.read_bytes().strip():
            raise ValueError(f"{role} required skill unavailable: {skill}")
        artifacts[skill] = {"relative_path": rel, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
    conventions = source / "flow/rtl_conventions.json"
    if not conventions.is_file() or conventions.resolve() != conventions:
        raise ValueError("required register convention source unavailable")
    return {"role": role, "primary_skill": primary, "declared_skills": list(skills),
            "rtl_conventions_sha256": hashlib.sha256(conventions.read_bytes()).hexdigest(),
            "required_skills": artifacts, "required_task_inputs": list(inputs),
            "required_task_outputs": list(outputs),
            "task_input_bindings": {"prompt_sha256": task["prompt_sha256"],
                                    "source_sha256": task["public_original_input"].get("source_sha256"),
                                    **({"rtl_sha256": task["rtl_sha256"],
                                        "obligations_sha256": task["program_review_obligations"]["sha256"]}
                                       if role == "AI_REVIEW" else {}),
                                    **({"reviewed_rtl_sha256": task["reviewed_rtl_sha256"]}
                                       if role == "AI_REPAIR" else {})},
            "task_artifact_bindings": {"project": str(project), "run": str(run),
                                       prompt_field: task[prompt_field],
                                       **{field: task[field] for field in outputs}},
            "reference_model_required": handoff is not None,
            "required_native_review_context": review_context}


def bind_actor_assignment(task: dict, source: Path = Path(__file__).resolve().parents[1]) -> dict:
    """Attach an ordinary role's complete inventory when the Program issues it."""
    result = dict(task)
    result["actor_assignment"] = _assignment_material(result, Path(source).resolve())
    return result


def require_actor_assignment(task: dict, staged_runtime: Path) -> dict:
    """Actual pre-turn check: no missing role/context/artifact may be delivered."""
    material = _assignment_material(task, Path(staged_runtime).resolve())
    if material["role"] == "AI_BACKUP":
        import hashlib
        import json
        claimed = task.get("task_sha256")
        # Existing author task digest already binds the original immutable
        # issuance; a pre-turn check must not silently reissue a changed task.
        actual = hashlib.sha256(json.dumps({k: v for k, v in task.items() if k != "task_sha256"},
                                           sort_keys=True).encode("utf-8")).hexdigest()
        if claimed != actual:
            raise ValueError("author task differs from its immutable issued record")
    if task.get("actor_assignment") != material:
        raise ValueError("actor assignment differs from the issued role/context inventory")
    return material


# The existing skill owns its portable actor instructions as one marked
# content block. The Program forwards the entire block; no line ranges,
# per-version excerpt selector or transport-owned copy.
def _portable_skill_body(path: Path) -> list[str]:
    import re

    text = path.read_text(encoding="utf-8")
    begin = "<!-- vibeic-portable-actor-context -->"
    end = "<!-- /vibeic-portable-actor-context -->"
    if text.count(begin) != 1 or text.count(end) != 1:
        raise ValueError("required portable skill block is missing or ambiguous")
    before, body = text.split(begin, 1)
    if end in before or end not in body:
        raise ValueError("required portable skill block is malformed")
    body, _ = body.split(end, 1)
    if "<!--" in body or not body.strip():
        raise ValueError("required portable skill block is empty or malformed")
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]|(?:^|[\s\"'=(])/[A-Za-z0-9_.-]+(?:/|\b)|(?:https?|file|ssh|ftp)://", body, re.I):
        raise ValueError("required portable skill block contains unsafe host/source paths")
    return [part.strip() for part in re.split(r"\n\s*\n", body.strip()) if part.strip()]


# Existing professional reference-model output contract; native JUnit remains authority.
_REFERENCE_MODEL_AUTHORING_CONTRACT = {'artifact_filename': 'expert_reference_tb.py',
 'artifact_kind': 'persistent Python cocotb reference testbench',
 'do_not_edit_generated_testbench': True,
 'source_authority': 'Derive expected behavior independently from the complete supplied '
                     'source. Observe the candidate DUT; its observed values are not the '
                     'expected-value oracle.',
 'self_checking_test': {'decorator': '@cocotb.test()',
                        'coroutine_observes_dut': True,
                        'real_assertion_against_source_derived_expectation': True,
                        'passing_check_marker': 'PROFESSIONAL_TB PASS',
                        'marker_only_is_not_a_test': True,
                        'forbidden_placeholder': 'TestSkip'},
 'actual_native_junit': {'authority': 'existing native runner JUnit',
                         'tests': {'operator': '>', 'value': 0},
                         'passed': {'operator': '>', 'value': 0},
                         'failures': {'operator': '==', 'value': 0},
                         'errors': {'operator': '==', 'value': 0},
                         'marker_alone_credits_no_case': True},
 'delivery': 'Return complete Python source through the issued reference-model-output artifact '
             'alias. Do not access the filesystem or assert an unmeasured native result. The '
             'coordinator runs the existing native verification and JUnit decides.'}


def portable_actor_context(task: dict, staged_runtime: Path) -> dict:
    """Return the complete approved portable role context; not an actor launch.

    The tool-free consumer forwards this whole object, not its own selection
    of excerpts. Unknown role/source content requires a separate source
    review rather than silently removing a required skill.
    """
    import copy
    import hashlib
    import json

    runtime = Path(staged_runtime).resolve()
    material = require_actor_assignment(task, runtime)
    if material["role"] == "AI_REPAIR":
        raise ValueError("tool-free repair needs a separately supported immutable-parent transport")
    required_skills = dict(material["required_skills"])
    for entry in material["required_native_review_context"]:
        rel = Path(entry["relative_path"])
        # Only explicitly approved portable SKILL bodies can travel to a
        # tool-free actor. Other captured sources are required for a mounted
        # actor and must never disappear from a stripped packet.
        if len(rel.parts) != 3 or rel.name != "SKILL.md" or entry["captured_rules"]:
            raise ValueError("native reviewer context has no approved portable projection")
        required_skills[rel.parts[1]] = {"relative_path": rel.as_posix(), "sha256": entry["sha256"]}
    guidance = {
        skill: _portable_skill_body(runtime / artifact["relative_path"])
        for skill, artifact in required_skills.items()}
    path = runtime / "flow/rtl_conventions.json"
    if not path.is_file() or path.resolve() != path:
        raise ValueError("required portable convention context unavailable")
    source = json.loads(path.read_text(encoding="utf-8"))["register_initial_value"]
    keys = ("rows", "startup_mechanism", "disclosure", "physical_delivery",
            "authority_boundary", "review", "precedence")
    convention = {k: source[k] for k in keys}
    if not source["authority"].endswith("Original design input has priority."):
        raise ValueError("unexpected register convention authority")
    convention["authority"] = "Original design input has priority."
    convention["class_conventions"] = {
        name: {k: v for k, v in values.items() if k != "source"}
        for name, values in source["class_conventions"].items()}
    return {"role": material["role"], "primary_skill": material["primary_skill"],
            "declared_skills": material["declared_skills"], "skill_instructions": guidance,
            "register_initial_value": convention,
            "rtl_conventions": task["rtl_conventions"],
            **({"required_top_module_note": task["required_top_module_note"]}
               if material["role"] == "AI_BACKUP" else {}),
            "required_task_outputs": material["required_task_outputs"],
            "reference_model_required": material["reference_model_required"],
            **({"reference_model_authoring_contract": copy.deepcopy(_REFERENCE_MODEL_AUTHORING_CONTRACT)}
               if material["reference_model_required"] else {}),
            "execution_boundary": ("Use the supplied original source and current role inputs only. "
                                   "Native validation and filesystem actions belong to the coordinator; "
                                   "do not claim unmeasured execution.")}


def portable_review_obligations(task: dict) -> dict:
    """The outgoing, identity-free projection of the existing obligation list."""
    ob = task["program_review_obligations"]
    return {"schema": ob["schema"], "policy": ob["policy"],
            "obligation_count": ob["obligation_count"],
            "obligations": [{"obligation_id": f"obligation-{i:03d}",
                             **{k: v for k, v in item.items() if k != "id"}}
                            for i, item in enumerate(ob["obligations"], 1)]}


def require_portable_actor_packet(task: dict, packet: dict, staged_runtime: Path, *,
                                  expected_review_requirements=None, expected_native=None,
                                  expected_delivery=None) -> None:
    """Before a tool-free turn, ensure the delivered packet has the issued role.

    The existing transport still owns exact input/candidate bindings and
    path/alias projection. This rejects omitted canonical context and role
    envelopes before invocation, not after a candidate is graded.
    """
    context = portable_actor_context(task, staged_runtime)
    role = "source-only-author" if context["role"] == "AI_BACKUP" else "independent-current-candidate-review"
    fields = {"role", "source", "instructions", "delivery_contract"}
    if role != "source-only-author":
        fields |= {"candidate", "native"}
    if set(packet) != fields:
        raise ValueError("outgoing actor packet contains an unissued envelope field")
    if (not isinstance(expected_delivery, dict)
            or packet.get("delivery_contract") != expected_delivery):
        raise ValueError("outgoing actor delivery contract is not the canonical transport projection")
    if packet.get("role") != role or packet.get("instructions", {}).get("actor_context") != context:
        raise ValueError("outgoing actor packet is missing its complete canonical role context")
    source = packet.get("source")
    if (not isinstance(source, dict) or set(source) != {"prompt", "original_files"}
            or not isinstance(source.get("prompt"), str)
            or not source["prompt"].strip() or not isinstance(source.get("original_files"), list)
            or not isinstance(packet.get("delivery_contract"), dict)):
        raise ValueError("outgoing actor packet is missing source or delivery contract")
    import hashlib
    def digest(text):
        if type(text) is not str:
            raise ValueError("outgoing actor content is not text")
        return hashlib.sha256(text.encode("utf-8")).hexdigest()
    if digest(source["prompt"]) != task["prompt_sha256"]:
        raise ValueError("outgoing prompt differs from the issued source")
    expected_files = task["public_original_input"]["files"]
    actual_files = source["original_files"]
    if (len(actual_files) != len(expected_files)
            or any(type(a) is not dict or set(a) != {"name", "text"} or a.get("name") != e["relative_path"]
                   or digest(a.get("text")) != e["sha256"]
                   or len(a["text"].encode("utf-8")) != e["bytes"]
                   for a, e in zip(actual_files, expected_files))):
        raise ValueError("outgoing original files differ from the issued source")
    instructions = packet["instructions"]
    required = ("completion_record_contract", "required_top_module") if role == "source-only-author" else (
        "program_routing", "program_review_obligations", "review_requirements")
    expected_fields = {"actor_context", *required}
    if role == "source-only-author":
        expected_fields.add("skill")
    if context["reference_model_required"]:
        expected_fields.add("reference_model_handoff")
        if "reference_model_handoff" not in instructions:
            raise ValueError("outgoing actor packet omitted the required reference-model artifact")
    if set(instructions) != expected_fields:
        raise ValueError("outgoing actor packet has missing or unissued role envelope fields")
    if any(field not in instructions or (field != "required_top_module" and not instructions[field])
           for field in required):
        raise ValueError("outgoing actor packet is missing a required role envelope")
    if role == "source-only-author":
        if (instructions["skill"] != task["skill"]
                or instructions["completion_record_contract"] != task["completion_record_contract"]
                or instructions["required_top_module"] != task.get("required_top_module")
                or "candidate" in packet):
            raise ValueError("outgoing author role differs from the issued output or source scope")
    else:
        candidate = packet.get("candidate")
        paths = task["candidate_snapshot"]["source_rtl_paths"]
        if (not isinstance(candidate, list) or len(candidate) != 1 or len(paths) != 1
                or type(candidate[0]) is not dict or set(candidate[0]) != {"name", "text"}
                or candidate[0].get("name") != Path(paths[0]).name
                or digest(candidate[0].get("text")) != task["rtl_sha256"]
                or "native" not in packet):
            raise ValueError("outgoing reviewer packet differs from the issued candidate/native scope")
        if (not isinstance(expected_review_requirements, dict)
                or not isinstance(expected_native, list)
                or instructions["review_requirements"] != expected_review_requirements
                or packet["native"] != expected_native):
            raise ValueError("outgoing review/native evidence differs from canonical transport projection")
        if (instructions["program_routing"] != task["program_routing"]
                or instructions["program_review_obligations"] != portable_review_obligations(task)):
            raise ValueError("outgoing reviewer obligations or routing differ from the issued task")
    model = instructions.get("reference_model_handoff")
    if context["reference_model_required"]:
        if (not isinstance(model, dict) or set(model) != {"schema", "status", "fallback_skill", "artifact_alias", "authoring_contract"}
                or model.get("schema") != task["reference_model_handoff"]["schema"]
                or model.get("fallback_skill") != task["reference_model_handoff"]["fallback_skill"]
                or model.get("status") != "REQUIRED"
                or model.get("artifact_alias") != "reference-model-output"
                or model.get("authoring_contract") != context["reference_model_authoring_contract"]):
            raise ValueError("outgoing actor packet omitted the required reference-model artifact")
    elif model is not None:
        raise ValueError("outgoing actor packet contains an unissued reference-model artifact")
