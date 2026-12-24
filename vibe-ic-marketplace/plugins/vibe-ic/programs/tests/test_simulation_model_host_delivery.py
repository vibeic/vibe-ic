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

def test_neutral_own_image_and_integrity(tmp_path):
    image=os.environ.get("VIBEIC_SIMULATION_MODEL_TEST_IMAGE")
    if not image:
        pytest.skip("set VIBEIC_SIMULATION_MODEL_TEST_IMAGE to own pinned native image")
    assert native.IMAGE.fullmatch(image)
    control=PROGRAMS/"simulation_model_delivery_native_control.py"
    completed=subprocess.run([sys.executable,str(control),str(PROGRAMS),str(tmp_path),image],
                             capture_output=True,text=True,timeout=180)
    assert completed.returncode==0,completed.stdout+completed.stderr
    result=tmp_path/"positive-run"/"simulation-model-delivery"; task=tmp_path/"positive"
    raw=(result/"model-behavior-receipt.json").read_bytes(); r=json.loads(raw)
    arguments=dict(image=image,expected_request=r["request_sha256"],expected_review=r["review_sha256"],
                   expected_receipt=native.digest(raw),expected_invocation=r["invocation_id"])
    match=integrity.verify(task,result,**arguments)
    assert match["status"]=="INTEGRITY_MATCH_ONLY"
    assert match["product_acceptance"]=="NOT_QUALIFIED_BY_THIS_TOOL"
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
