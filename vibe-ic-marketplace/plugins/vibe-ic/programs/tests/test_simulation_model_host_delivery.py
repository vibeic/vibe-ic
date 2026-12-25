"""General neutral simulation-model diagnostics and host integrity controls."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

PROGRAMS = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(PROGRAMS))
import simulation_model_delivery as native
import simulation_model_host_integrity as integrity
import simulation_model_delivery_native_control as control

def test_command_keeps_acceptance_at_actual_host():
    command = (PROGRAMS.parent / "commands/vibe-ic-simulation-model.md").read_text()
    assert command.startswith("---\nname: vibe-ic-simulation-model\n")
    for text in ("real separate-agent delegation tool", "INTEGRITY_MATCH_ONLY",
                 "NOT_MEASURED", "DIAGNOSTIC ONLY", "109"):
        assert text in command

def test_actual_model_ancestry_required():
    challenge=b'S_01 .scope module, "challenge" "challenge" 3 1;\n'
    model=b'S_02 .scope module, "model" "model" 3 2, 4 1 0, S_01;\n'
    assert native.active_dut(challenge+model,"challenge","model")
    assert not native.active_dut(challenge,"challenge","model")
    assert not native.active_dut(challenge+model.replace(b"S_01;",b"S_99;"),"challenge","model")

def test_path_symlink_rejected(tmp_path):
    real=tmp_path/"real"; real.mkdir()
    link=tmp_path/"link"; link.symlink_to(real,target_is_directory=True)
    with pytest.raises(ValueError):
        native.deny_link_path(link/"input.txt")

def test_native_control_uses_runtime_resources_without_machine_specific_cores():
    assert control.resource_options({},affinity={7,9})=={"cpus":"7","memory":None}
    assert control.resource_options({"VIBEIC_SIMULATION_MODEL_TEST_CPUS":"2-3",
        "VIBEIC_SIMULATION_MODEL_TEST_MEMORY":"512m"},affinity={7,9})=={
        "cpus":"2-3","memory":"512m"}
    assert control.resource_options({},affinity=set())=={"cpus":None,"memory":None}

@pytest.mark.parametrize("mask", [0o077, 0o002])
def test_scratch_input_permissions_are_local_to_readonly_bind(tmp_path, mask):
    # A child process sets its own creation mask, not the test process's.
    script = """
import sys
from pathlib import Path
import tempfile
sys.path.insert(0, sys.argv[1])
import simulation_model_delivery as m
with tempfile.TemporaryDirectory(dir=sys.argv[2]) as scratch:
    outer = Path(scratch)
    sibling = outer / "private"
    sibling.write_bytes(b"private")
    sibling.chmod(0o600)
    stage = outer / "inputs"
    files = {("model", "fixture.sv"): b"candidate",
             ("model", "params.vh"): b"header",
             ("negative", "fixture.sv"): b"mutant",
             ("challenge", "fixture.sv"): b"challenge"}
    m._stage_inputs(stage, files, b"observer")
    mode = lambda p: p.stat().st_mode & 0o777
    assert mode(outer) == 0o700 and mode(sibling) == 0o600
    assert sibling.read_bytes() == b"private"
    for directory in [stage, stage/"model", stage/"negative", stage/"challenge"]:
        assert mode(directory) == 0o755
    for (group, name), data in files.items():
        path = stage / group / name
        assert mode(path) == 0o644 and path.read_bytes() == data
    observer = stage/"vibeic_time_observer.sv"
    assert mode(observer) == 0o644 and observer.read_bytes() == b"observer"
    after = outer/"after"
    after.write_bytes(b"private")
    assert mode(after) == 0o666 & ~int(sys.argv[3], 8)
assert not outer.exists()
"""
    subprocess.run([sys.executable, "-c", script, str(PROGRAMS),
                    str(tmp_path), oct(mask)], check=True, umask=mask)


@pytest.mark.parametrize("mask", [0o077, 0o002])
def test_neutral_own_image_and_integrity(tmp_path, mask):
    image=os.environ.get("VIBEIC_SIMULATION_MODEL_TEST_IMAGE")
    if not image:
        pytest.skip("set VIBEIC_SIMULATION_MODEL_TEST_IMAGE to own pinned native image")
    assert native.IMAGE.fullmatch(image)
    control=PROGRAMS/"simulation_model_delivery_native_control.py"
    completed=subprocess.run([sys.executable,str(control),str(PROGRAMS),str(tmp_path),image],
                             capture_output=True,text=True,timeout=180,umask=mask)
    assert completed.returncode==0,completed.stdout+completed.stderr
    result=tmp_path/"positive-run"/"simulation-model-delivery"; task=tmp_path/"positive"
    # Original reviewed data and persisted receipts still obey the caller mask.
    for path in (task/"model", result/"inputs"/"model"):
        assert path.stat().st_mode & 0o777 == 0o777 & ~mask
        assert (path/"transient_probe.v").stat().st_mode & 0o777 == 0o666 & ~mask
    raw=(result/"model-behavior-receipt.json").read_bytes(); r=json.loads(raw)
    arguments=dict(image=image,expected_request=r["request_sha256"],expected_review=r["review_sha256"],
                   expected_receipt=native.digest(raw),expected_invocation=r["invocation_id"])
    match=integrity.verify(task,result,**arguments)
    assert match["status"]=="INTEGRITY_MATCH_ONLY"
    assert match["product_acceptance"]=="NOT_QUALIFIED_BY_THIS_TOOL"
    # A normal benchmark host may transport exact reviewed text, but this
    # helper cannot establish actor identity or publish a score.
    source_path=tmp_path/"original-staged-prompt.txt"
    source_path.write_bytes((task/"source.txt").read_bytes())
    transport=dict(source_path=source_path,**arguments)
    completion=integrity.benchmark_completion(task,result,**transport)
    assert completion["completion"].encode()==(task/"model/transient_probe.v").read_bytes()
    assert completion["status"]=="INTEGRITY_MATCH_ONLY"
    assert completion["product_acceptance"]=="NOT_QUALIFIED_BY_THIS_TOOL"
    assert completion["hardware_qualification"]=="NOT_MEASURED"
    # The in-process host uses its actual returned receipt bytes, but the
    # independently expected hashes of the actual consumed request/review
    # must still match; coordinated changes to the files cannot be accepted.
    byte_transport = {**transport,
        "expected_receipt": (result/"model-behavior-receipt.json").read_bytes()}
    assert integrity.benchmark_completion(task,result,**byte_transport)["completion"]==completion["completion"]
    with pytest.raises(ValueError,match="host-observed current native result differs"):
        integrity.benchmark_completion(task,result,**{**byte_transport,
            "expected_receipt":byte_transport["expected_receipt"]+b" "})
    request_path=task/"request.json"
    review_file=task/"review.json"
    request_old=request_path.read_bytes()
    review_old=review_file.read_bytes()
    archived_request=result/"request.json"
    archived_review=result/"review.json"
    changed_request=request_old+b" "
    changed_review=json.loads(review_old)
    changed_review["request_sha256"]=native.digest(changed_request)
    changed_review=(json.dumps(changed_review)+"\n").encode()
    try:
        request_path.write_bytes(changed_request)
        review_file.write_bytes(changed_review)
        archived_request.write_bytes(changed_request)
        archived_review.write_bytes(changed_review)
        with pytest.raises(ValueError,match="host-observed request or actual reviewer response differs"):
            integrity.benchmark_completion(task,result,**byte_transport)
    finally:
        request_path.write_bytes(request_old)
        review_file.write_bytes(review_old)
        archived_request.write_bytes(request_old)
        archived_review.write_bytes(review_old)
    assert not (tmp_path/"responses").exists()
    original=source_path.read_bytes()
    source_path.write_bytes(original+b" Also deliver hardware.")
    with pytest.raises(ValueError,match="staged original"):
        integrity.benchmark_completion(task,result,**transport)
    source_path.write_bytes(original)
    with pytest.raises((OSError,ValueError)):
        integrity.benchmark_completion(task,tmp_path/"not-run",**transport)
    with pytest.raises(ValueError):
        integrity.benchmark_completion(task,result,**{**transport,"expected_review":"0"*64})
    with pytest.raises(ValueError):
        integrity.benchmark_completion(task,result,**{**transport,"expected_invocation":"other-session"})
    reviewed_candidate=task/"model/transient_probe.v"
    saved_candidate=reviewed_candidate.read_bytes()
    reviewed_candidate.write_bytes(saved_candidate+b"// changed")
    try:
        with pytest.raises(ValueError,match="changed model"):
            integrity.benchmark_completion(task,result,**transport)
    finally:
        reviewed_candidate.write_bytes(saved_candidate)
    # The actual native wrong-width result cannot be transported under its
    # own bindings, nor can it be substituted for the current positive result.
    bad_task=tmp_path/"wrong-width"
    bad_result=tmp_path/"wrong-width-run"/"simulation-model-delivery"
    bad_raw=(bad_result/"model-behavior-receipt.json").read_bytes()
    bad=native.load_json(bad_raw)
    with pytest.raises(ValueError):
        integrity.benchmark_completion(bad_task,bad_result,source_path=source_path,
            image=image,expected_request=bad["request_sha256"],expected_review=bad["review_sha256"],
            expected_receipt=native.digest(bad_raw),expected_invocation=bad["invocation_id"])
    with pytest.raises(ValueError):
        integrity.benchmark_completion(bad_task,result,**transport)
    for key,change in (("expected_invocation","different"),("expected_review","0"*64)):
        with pytest.raises(ValueError):
            integrity.verify(task,result,**{**arguments,key:change})
    for name in ("model-run.log","model-elaboration.vvp","inputs/model/transient_probe.v"):
        path=result/name; original=path.read_bytes()
        try:
            path.write_bytes(original+b"tampered")
            with pytest.raises(ValueError):
                integrity.verify(task,result,**arguments)
        finally:
            path.write_bytes(original)
    foreign=result/"hardware-pass.json"; foreign.write_text("{}")
    with pytest.raises(ValueError):
        integrity.verify(task,result,**arguments)


def test_benchmark_host_wiring_stops_before_scoring_or_hardware():
    command=(PROGRAMS.parent/"commands/vibe-ic-benchmark.md").read_text()
    assert "/vibe-ic-simulation-model" in command
    assert "simulation_model_behavior" in command
    assert "existing AI backup author" in command
    assert "mixed/ambiguous task" in command
    assert "No Flow109 step" in command
    assert "NOT_MEASURED" in command
    import task_nature_route as route
    source="Generate synthesizable Verilog for a combinational AND gate."
    accepted=route.route_decision_receipt(source,nature="spec_generation",
        requested_evidence="lint_validated",delivery_target="rtl")
    assert accepted


def test_native_model_scope_cannot_erase_original_physical_delivery(tmp_path):
    import json
    import simulation_model_delivery as native

    model = b"`timescale 1ns/1ps\nmodule fixture(output reg tick=0); initial repeat(5) #7 tick=~tick; endmodule\n"
    image = "example.invalid/approved@sha256:" + "a" * 64
    source = b"Provide only a simulation model. Output starts low. No hardware qualification requested."
    def make(text):
        (tmp_path / "source.txt").write_bytes(text)
        request = dict(schema=native.SCHEMA, target="simulation_model",
            hardware_qualification="not_requested", source_sha256=native.digest(text),
            scope_excerpt="Provide only a simulation model.", horizon_ps=3000,
            model_top="fixture", challenge_top="challenge", image=image)
        request_bytes = json.dumps(request).encode()
        (tmp_path / "request.json").write_bytes(request_bytes)
        files = {}
        for group, filename, body in (
            ("model", "fixture.sv", model),
            ("negative", "fixture.sv", model.replace(b"#7", b"#8")),
            ("challenge", "challenge.sv", b"module challenge; endmodule\n")):
            native.write(tmp_path/group/filename, body)
            files[group] = {filename: native.digest(body)}
        review = dict(schema=native.SCHEMA, request_sha256=native.digest(request_bytes),
            source_sha256=native.digest(text),
            scope_decision="explicit_simulation_model_only_no_hardware_obligations",
            coverage_decision="finite_horizon_challenges_cover_obligations",
            obligations=[dict(source_excerpt="Output starts low.", challenge_observation="Observe low initial output", witness="initial_level")],
            negative_control_reason="A deliberately wrong interval", files=files)
        (tmp_path / "review.json").write_text(json.dumps(review))
    # Admission only: no claim of actual independent reviewer or native proof.
    make(source)
    native.admit(tmp_path, image=image)
    # An ambiguous route-family mention is not a positive physical floor.
    # The actual full-source reviewer owns any unresolved scope question.
    for suffix in (b" Do not deliver GDSII.", b" Output is a model, not GDSII.",
                   b" Do not generate a hardmacro."):
        make(source + suffix)
        native.admit(tmp_path, image=image)
    for suffix in (b" Deliver GDSII.", b" Deliver a tapeout-ready GDS.",
                   b" Final output must be a hardmacro.", b" Deliver a foundry handoff package."):
        make(source + suffix)
        with pytest.raises(ValueError, match="physical delivery"):
            native.admit(tmp_path, image=image)
