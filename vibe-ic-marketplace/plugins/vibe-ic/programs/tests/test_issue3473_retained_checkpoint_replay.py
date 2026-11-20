"""Public historical L8 regression; this is not an accepted replay checkpoint.

The canonical front door still requires genuine independent review. These
controls exercise its actual clock producer and gate, without signing anything.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

PROGRAMS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROGRAMS))
import l8_doc_clock_freq_synth as producer
import phase1_doc_one_shot_runner as phase1

FIXTURE = Path(__file__).parent / "fixtures" / "issue3473_retained_replay"
LAYERS = ("L8_RTL_CONSTANTS", "L8_TIMING_WAVEFORM")
REPLAY_DEPENDENCIES = (
    "vibe_ic_one_shot_runner.py", "design_one_shot_runner.py",
    "phase1_doc_one_shot_runner.py", "l8_doc_clock_freq_synth.py",
    "_step_identity.py", "step_output_collector.py", "_phase1_producer_identity.py", "execution_step4.py", "ai_signed_judgement.py",
    "serial_parallel_mul_synth.py", "_cdc_netlist.py",
    "cpu_functional_oracle_waiver_check.py",
)


def load(path):
    return json.loads(path.read_text())


def project(tmp_path):
    shutil.copytree(FIXTURE / "input", tmp_path / "input")
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    for layer in LAYERS:
        shutil.copyfile(FIXTURE / "historical" / (layer + ".json"), docs / (layer + ".json"))
    return tmp_path


def gate(p):
    report = p / "gate.json"
    rc = subprocess.run([sys.executable, str(PROGRAMS / "l8_clock_period_actionability_check.py"),
                         str(p), "--json", str(report)], capture_output=True, text=True)
    return rc.returncode, load(report)


def test_resolved_clock_is_never_overwritten(tmp_path):
    p = project(tmp_path)
    for layer in LAYERS:
        path = p / "phase1/generated_docs" / (layer + ".json")
        d = load(path)
        for clock in d.get("clock_domains", []) + d.get("clocks", []):
            clock.update(period_ns=25.0, freq_mhz=40.0, freq_hz=40000000)
        path.write_text(json.dumps(d))
    producer.main([str(p), "--apply"])
    for layer in LAYERS:
        assert load(p / "phase1/generated_docs" / (layer + ".json"))["clock_domains"][0]["period_ns"] == 25.0
