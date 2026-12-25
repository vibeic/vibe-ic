"""Source-neutral archive transport controls; no model/benchmark acceptance."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import benchmark_dispatch as dispatch

MODEL = b"`timescale 1ns/1ps\nmodule fixture(output reg tick=0); initial repeat(5) #7 tick=~tick; endmodule\n"
HARDWARE = b"module and_gate(input a,b, output y); assign y=a&b; endmodule\n"


def test_model_archive_does_not_enter_hardware_tree(tmp_path):
    run = tmp_path / "run"
    project = run / "projects" / "fixture"
    source = run / "simulation_models" / "fixture" / "model" / "fixture.sv"
    source.parent.mkdir(parents=True)
    source.write_bytes(MODEL)
    got = {"completion": MODEL.decode(), "ok": True}
    record = dispatch._archive_candidate(
        "fixture", project, got, run, "AI_BACKUP", model_source=source)
    assert dispatch._validate_candidate_snapshot(record, "fixture") == []
    assert Path(record["rtl_paths"][0]).read_bytes() == MODEL
    assert Path(record["rtl_paths"][0]).parent.name == "model"
    assert not project.exists()
    assert not any(p.name in {"phase2", "phase3", "reports", "rtl"} for p in run.rglob("*"))
    assert not (run / "responses").exists()
    with pytest.raises(ValueError, match="exact isolated source"):
        dispatch._archive_candidate(
            "fixture", project, {"completion": MODEL.decode() + "// changed"},
            run, "AI_BACKUP", model_source=source)


def test_model_archive_rejects_foreign_or_linked_source(tmp_path):
    run = tmp_path / "run"
    project = run / "projects" / "fixture"
    foreign = run / "projects" / "fixture" / "phase2" / "stage1" / "rtl" / "fixture.sv"
    foreign.parent.mkdir(parents=True)
    foreign.write_bytes(MODEL)
    target = run / "simulation_models" / "fixture" / "model" / "fixture.sv"
    target.parent.mkdir(parents=True)
    got = {"completion": MODEL.decode(), "ok": True}
    with pytest.raises(ValueError, match="exact isolated source"):
        dispatch._archive_candidate("fixture", project, got, run, "AI_BACKUP",
                                    model_source=foreign)
    target.symlink_to(foreign)
    with pytest.raises(ValueError, match="symlink"):
        dispatch._archive_candidate("fixture", project, got, run, "AI_BACKUP",
                                    model_source=target)


def test_ordinary_rtl_archive_unchanged(tmp_path):
    run = tmp_path / "run"
    project = run / "projects" / "ordinary"
    src = project / "phase2" / "stage1" / "rtl" / "and_gate.v"
    src.parent.mkdir(parents=True)
    src.write_bytes(HARDWARE)
    rec = dispatch._archive_candidate("ordinary", project,
        {"completion": HARDWARE.decode(), "ok": True}, run, "PROGRAM")
    assert dispatch._validate_candidate_snapshot(rec, "ordinary") == []
    assert Path(rec["rtl_paths"][0]).parent.name == "rtl"
    assert Path(rec["rtl_paths"][0]).read_bytes() == HARDWARE
    assert rec["source_rtl_paths"] == [str(src)]
    assert not (run / "simulation_models").exists()



@pytest.mark.parametrize("bench,supported", [("rtllm", True), ("verilogeval-human", False)])
def test_model_route_uses_existing_author_worklist_not_hardware_runner(tmp_path, monkeypatch, bench, supported):
    import json
    import hashlib
    import simulation_model_delivery as native

    dataset = tmp_path / "dataset"
    dataset.mkdir()
    run = tmp_path / "run"
    prompt = "Provide only a simulation model. Output tick starts at zero and toggles five times at 7ns intervals within 90ns."
    if supported:
        (dataset / "generic_fixture").mkdir()
        (dataset / "generic_fixture" / "design_description.txt").write_text(prompt)
    else:
        (dataset / "generic_fixture_prompt.txt").write_text(prompt)
    image = "example.invalid/approved@sha256:" + "a" * 64
    monkeypatch.setenv("VIBEIC_SIMULATION_MODEL_IMAGE", image)
    calls = []
    monkeypatch.setattr(dispatch._RunnerBudget, "run",
                        lambda *_a, **_kw: calls.append(1))
    dispatch.cmd_solve(bench, str(dataset), str(run))
    route, = dispatch._read_jsonl(run / dispatch._ROUTE_WORKLIST)
    original = Path(route["prompt_path"]).read_bytes()
    nature = "spec_generation"
    response = {
        "schema": dispatch._AI_ROUTE_SCHEMA,
        "id": route["id"], "task_sha256": route["task_sha256"],
        "prompt_sha256": route["prompt_sha256"],
        "source_sha256": route["public_original_input"].get("source_sha256"),
        "routing_contract_sha256": route["routing_contract_sha256"],
        "disposition": "OVERRIDE",
        "author": {"kind": "AI", "model": "synthetic-route-unit-control"},
        "blind": {"oracle_accessed": False},
        "rationale": "This neutral control explicitly requests a finite simulation model only.",
        "prompt_evidence": [{"excerpt": "Provide only a simulation model.",
                             "supports": "Source explicitly requests simulation-model spec_generation."}],
        "semantic_decision": {"nature": nature, "delivery_target": "simulation_model",
            "requested_evidence": "simulation_model_behavior",
            "model_request": dict(schema=native.SCHEMA,target="simulation_model",
                hardware_qualification="not_requested",source_sha256=hashlib.sha256(original).hexdigest(),
                scope_excerpt="Provide only a simulation model.",horizon_ps=90000,
                model_top="fixture",challenge_top="challenge",image=image)},
    }
    path = Path(route["response_path"]); path.parent.mkdir(parents=True); path.write_text(json.dumps(response))
    decision, reasons = dispatch._validate_ai_route(route, run, benchmark=bench, dataset=dataset)
    if not supported:
        assert decision is None and any("unsupported for this response protocol" in r for r in reasons)
        # A mutable run-config relabel cannot convert a sealed Shape-C task
        # into the verified direct-text Shape-B protocol.
        config_path = run / ".bench_config.json"
        original_config = config_path.read_bytes()
        forged = json.loads(original_config)
        forged.update(bench="rtllm", format="rtllm")
        config_path.write_text(json.dumps(forged))
        forged_decision, forged_reasons = dispatch._validate_ai_route(route, run, benchmark=bench, dataset=dataset)
        assert forged_decision is None and any("unsupported for this response protocol" in r for r in forged_reasons)
        config_path.write_bytes(original_config)
        dispatch.cmd_resume(bench, str(dataset), str(run))
        assert not calls
        assert not dispatch._read_jsonl(run / dispatch._BACKUP_WORKLIST)
        assert not (Path(route["project"]) / "phase2").exists()
        return
    assert decision is not None, reasons
    dispatch.cmd_resume(bench, str(dataset), str(run))
    backup, = dispatch._read_jsonl(run / dispatch._BACKUP_WORKLIST)
    assert backup["model_request"] == response["semantic_decision"]["model_request"]
    assert "simulation_models" in Path(backup["write_rtl_to"]).parts
    assert not calls
    assert not (Path(route["project"]) / "phase2").exists()
    model_dir = Path(backup["write_rtl_to"]); model_dir.mkdir(parents=True)
    model = model_dir / "fixture.sv"; model.write_bytes(MODEL)
    author = {"schema": "vibeic.benchmark.ai_backup_record.v1",
        "id": backup["id"], "task_sha256": backup["task_sha256"],
        "prompt_sha256": backup["prompt_sha256"],
        "source_sha256": backup["public_original_input"].get("source_sha256"),
        "output_manifest": dispatch._backup_output_manifest(Path(backup["project"]), model_root=model_dir),
        "rtl_sha256": hashlib.sha256(MODEL).hexdigest(),
        "author": {"kind": "AI", "model": "synthetic-neutral-author"},
        "oracle_accessed": False, "rationale": "Neutral synthetic fixture authors the exact isolated model source only.",
        "disposition": "CHANGED"}
    Path(backup["completion_record_path"]).write_text(json.dumps(author))
    completion, reasons = dispatch._validate_backup_completion(backup, run)
    assert completion is not None, reasons
    dispatch.cmd_resume(bench, str(dataset), str(run))
    review, = dispatch._read_jsonl(run / dispatch._REVIEW_WORKLIST)
    assert review["model_request"] == backup["model_request"]
    assert Path(review["candidate_snapshot"]["rtl_paths"][0]).read_bytes() == MODEL
    assert dispatch._model_admission_for_task(review) == review["model_request"]
    config_path = run / ".bench_config.json"
    original_config = config_path.read_bytes()
    forged = json.loads(original_config)
    forged.update(bench="verilogeval-human", format="verilogeval")
    config_path.write_text(json.dumps(forged))
    try:
        with pytest.raises(ValueError, match="unsupported for this response protocol"):
            dispatch._model_admission_for_task(review)
    finally:
        config_path.write_bytes(original_config)
    assert not calls
    assert not (run / "responses" / f"{backup['id']}.json").exists()


def test_ordinary_hardware_text_is_not_model_scope():
    import hashlib
    import simulation_model_delivery as native
    image = "example.invalid/approved@sha256:" + "a" * 64
    for source in ("Generate synthesizable Verilog for an AND gate.",
                   "Implement a circuit, not a simulation-only model."):
        data = source.encode()
        request = dict(schema=native.SCHEMA,target="simulation_model",
            hardware_qualification="not_requested",source_sha256=hashlib.sha256(data).hexdigest(),
            scope_excerpt=source,horizon_ps=90000,model_top="fixture",challenge_top="challenge",image=image)
        with pytest.raises(ValueError, match="does not explicitly request|explicitly requests synthesis"):
            native.validate_request(data, request, image=image)


def test_explicit_mixed_synthesis_scope_rejected():
    import hashlib
    import simulation_model_delivery as native
    image = "example.invalid/approved@sha256:" + "a" * 64
    excerpt = "Provide only a simulation model."
    for suffix in (" Also synthesize it.", " It must be synthesizable.",
                   " Generate synthesizable RTL.", " Implement it on FPGA."):
        source = (excerpt + suffix).encode()
        request = dict(schema=native.SCHEMA,target="simulation_model",
            hardware_qualification="not_requested",source_sha256=hashlib.sha256(source).hexdigest(),
            scope_excerpt=excerpt,horizon_ps=90000,model_top="fixture",challenge_top="challenge",image=image)
        with pytest.raises(ValueError, match="explicitly requests synthesis or FPGA"):
            native.validate_request(source, request, image=image)
    for suffix in (" No synthesizable or hardware design is requested.",
                   " Model a synthesizable circuit only in simulation.",
                   " Do not synthesize it."):
        source=(excerpt+suffix).encode()
        request.update(source_sha256=hashlib.sha256(source).hexdigest())
        native.validate_request(source,request,image=image)


@pytest.mark.parametrize("source,excerpt", [
    ("Provide a simulation-only model. Do not use FPGA, but generate synthesizable RTL.", "Provide a simulation-only model."),
    ("Provide a simulation-only model. No synthesis is requested for the model, but perform synthesis for the controller.", "Provide a simulation-only model."),
    ("Do not provide only a simulation model. Build the actual circuit.", "Do not provide only a simulation model."),
    ("Provide a simulation-only model. Do not provide only a simulation model. Build the actual circuit.", "Provide a simulation-only model."),
])
def test_model_scope_negation_cannot_erase_affirmative_hardware(source, excerpt):
    import hashlib
    import simulation_model_delivery as native
    image = "example.invalid/approved@sha256:" + "a" * 64
    data = source.encode()
    request = dict(schema=native.SCHEMA,target="simulation_model",
        hardware_qualification="not_requested",source_sha256=hashlib.sha256(data).hexdigest(),
        scope_excerpt=excerpt,horizon_ps=90000,model_top="fixture",challenge_top="challenge",image=image)
    with pytest.raises(ValueError, match="explicitly requests synthesis|does not explicitly request"):
        native.validate_request(data, request, image=image)


def test_negation_of_hardware_is_not_negation_of_model():
    import hashlib
    import simulation_model_delivery as native
    image = "example.invalid/approved@sha256:" + "a" * 64
    excerpt = "Provide a simulation-only model."
    for suffix in (" Do not use FPGA, but observe simulated output.",
                   " No synthesis is requested for the simulation-only model.",
                   " Do not generate synthesizable RTL.",
                   " Do not perform synthesis.",
                   " Do not implement it on FPGA."):
        data=(excerpt+suffix).encode()
        request = dict(schema=native.SCHEMA,target="simulation_model",
            hardware_qualification="not_requested",source_sha256=hashlib.sha256(data).hexdigest(),
            scope_excerpt=excerpt,horizon_ps=90000,model_top="fixture",challenge_top="challenge",image=image)
        native.validate_request(data,request,image=image)


def test_canonical_semantic_scope_preserves_standalone_and_explicit_floors():
    """Synthetic interface control, not evidence of a genuine route/reviewer."""
    import simulation_model_delivery as native
    image = "example.invalid/approved@sha256:" + "a" * 64
    source = ("Create module fixture. Input ports: none. Output port pulse. "
              "Initially pulse is zero. Toggle pulse every 11 ns.")
    def request_for(text):
        raw=text.encode()
        req=dict(schema=native.SCHEMA,target="simulation_model",
            hardware_qualification="not_requested",source_sha256=native.digest(raw),
            scope_excerpt=text,horizon_ps=100000,model_top="fixture",
            challenge_top="challenge",image=image)
        scope=dict(delivery_target="simulation_model",requested_evidence="simulation_model_behavior",model_request=req)
        return raw,req,scope
    raw,req,scope=request_for(source)
    with pytest.raises(ValueError,match="does not explicitly request"):
        native.validate_request(raw,req,image=image)
    # Only the existing canonical authenticated caller may supply this
    # context in production; native acceptance here remains diagnostic.
    assert native.validate_request(raw,req,image=image,model_scope=scope)==req
    with pytest.raises(ValueError,match="does not explicitly request"):
        native.validate_request(raw,req,image=image,model_scope={**scope,"delivery_target":"rtl"})
    for text in (source+" Deliver GDSII.", source+" Generate synthesizable RTL.",
                 "Do not provide only a simulation model. "+source,
                 source+" Do not use FPGA, but generate synthesizable RTL."):
        raw,req,scope=request_for(text)
        with pytest.raises(ValueError):
            native.validate_request(raw,req,image=image,model_scope=scope)
