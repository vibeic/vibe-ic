"""Phase 1 reruns consume the currently admitted document set."""
import json
from pathlib import Path
import subprocess
import sys

import phase1_doc_one_shot_runner as owner

SPEC = (Path(__file__).parent / "fixtures/phase1_spec_tables/peripheral_spec.md").read_text()
ENTRY = Path(owner.__file__).with_name("vibe_ic_one_shot_runner.py")


def _project(tmp_path):
    docs = tmp_path / "input/docs"
    docs.mkdir(parents=True)
    (docs / "spec.md").write_text(SPEC)
    (docs / "initial_timing.sv").write_text(
        "package initial_timing;\nlocalparam integer HALF_PERIOD_NS = 17;\nendpackage\n")
    return docs


def test_force_ingest_retires_derivative_but_preserves_its_bytes(tmp_path):
    docs = _project(tmp_path)
    assert "initial_timing.sv" in owner.extract_text_pipeline(tmp_path, force=True)
    active = tmp_path / "phase1/input_doc"
    original = (active / "initial_timing.txt").read_bytes()
    (docs / "initial_timing.sv").rename(tmp_path / "initial_timing.sv")
    assert set(owner.extract_text_pipeline(tmp_path, force=True)) == {"spec.md"}
    assert not (active / "initial_timing.txt").exists()
    assert (active / "spec.txt").is_file()
    assert any(path.read_bytes() == original
               for path in (tmp_path / "phase1/archive").rglob("initial_timing.txt"))


def _run(project):
    step = "requirements_and_delivery_route"
    return subprocess.run([sys.executable, str(ENTRY), str(project), "--mode", "docs",
                           "--delivery-target", "shippable_gds", "--from", step,
                           "--to", step, "--ppa-level", "0"],
                          capture_output=True, text=True)


def test_public_rerun_replaces_retained_l19_before_guard(tmp_path):
    docs = _project(tmp_path)
    l19 = tmp_path / "phase1/generated_docs/L19_CONSTRAINTS_PDK.json"
    l19.parent.mkdir(parents=True)
    l19.write_text(json.dumps({"fields": {"documents_consulted": [
        {"file": "input/docs/initial_timing.sv"}]}}))
    # A source change can happen between runs. The retained L19 is generated evidence.
    (docs / "initial_timing.sv").rename(tmp_path / "initial_timing.sv")
    trial = _run(tmp_path)
    assert trial.returncode == 0, trial.stdout + trial.stderr
    assert "initial_timing.sv" not in l19.read_text()


def test_guard_still_rejects_current_forbidden_implementation_provenance(tmp_path):
    path = tmp_path / "phase1/generated_docs/L19_CONSTRAINTS_PDK.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"fields": {"file": "phase2/stage1/rtl/head.v"}}))
    assert owner._scan_generated_docs_for_oracle_leak(tmp_path)
