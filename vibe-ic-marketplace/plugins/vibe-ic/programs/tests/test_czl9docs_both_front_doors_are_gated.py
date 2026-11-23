"""Both public Phase-1 input forms must carry declared ports through to L9."""
from __future__ import annotations

import json
import subprocess
import sys

import pytest
from pathlib import Path

PROGRAMS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROGRAMS))

_RUNNER = PROGRAMS / "phase1_one_shot_runner.py"

_PORTFUL = ("Implement a framed serial receiver.\n"
            "\n"
            " - input  clk\n"
            " - input  rx\n"
            " - output cmd_out (4 bits)\n"
            " - output frame_done\n"
            "\n"
            "`cmd_out` must be valid in the same clock cycle that\n"
            "`frame_done` asserts.\n")
_PORTLESS = ("Each frame is one start bit, an 8-bit payload and one stop\n"
             "bit. Frames are separated by three idle periods.\n")


def _stage(root: Path, mode: str, text: str) -> Path:
    proj = root / mode
    if mode == "docs":
        (proj / "input" / "docs").mkdir(parents=True)
        (proj / "input" / "docs" / "spec.md").write_text(text)
    else:
        (proj / "input").mkdir(parents=True)
        (proj / "input" / "phase1_prompt.md").write_text(text)
    # owner route rule 2026-09-28 (ICROUTE)
    from _route_fixture import stage_owner_route
    stage_owner_route(proj, "ic")
    return proj


def _run(proj: Path, mode: str):
    return subprocess.run(
        [sys.executable, str(_RUNNER), str(proj), "--ic-name", "dut",
         "--mode", mode, "--route", "ic"],
        capture_output=True, text=True, timeout=600)


@pytest.mark.parametrize("mode", ("docs", "prompt"))
def test_each_input_form_carries_declared_ports_to_l9(tmp_path, mode):
    project = _stage(tmp_path, mode, _PORTFUL)
    result = _run(project, mode)
    diagnostic = result.stdout + result.stderr
    assert result.returncode == 0, diagnostic
    l9 = project / "phase1/generated_docs/L9_INTEGRATION_SPEC.json"
    assert l9.is_file(), diagnostic
    ports = json.loads(l9.read_text())["top_ports"]
    assert {port["name"] for port in ports} == {
        "clk", "rx", "cmd_out", "frame_done",
    }


@pytest.mark.parametrize("mode", ("docs", "prompt"))
def test_a_portless_input_is_allowed_through_by_both_doors(tmp_path, mode):
    project = _stage(tmp_path, mode, _PORTLESS)
    result = _run(project, mode)
    assert result.returncode == 0, result.stdout + result.stderr
    l9 = project / "phase1/generated_docs/L9_INTEGRATION_SPEC.json"
    assert l9.is_file()
    assert not json.loads(l9.read_text()).get("top_ports")
