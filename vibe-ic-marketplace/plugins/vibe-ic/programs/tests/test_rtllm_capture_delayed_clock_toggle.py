"""RTLLM capture: deterministic NBA repair for delay-driven oscillators."""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import rtl_hygiene_lint as lint
from _hostpaths import require_repo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import _progress_run as _pr  # noqa: E402


_BLOCKING_FIXTURE_PARTS = (
    "vibe-ic-marketplace", "plugins", "vibe-ic", "programs", "tests",
    "fixtures", "real_benchmark", "delay_driven_output_oscillator.v",
)
TASK_NEAR_MISS = """
module task_source(output reg y, output reg unrelated_wave);
  initial y = 0;
  initial begin
    forever #5 unrelated_wave = ~unrelated_wave;
  end
  task toggle_y;
    #5 y = ~y;
  endtask
  initial unrelated_wave = 0;
endmodule
"""
DISABLED_PREPROCESSOR_NEAR_MISS = """
module guarded_task_source(output reg y);
`ifdef NEVER
  initial begin
    forever begin
`endif
  initial y = 0;
  task toggle_y;
    #5 y = ~y;
  endtask
endmodule
"""
MACRO_EVENT_CONTROL_NEAR_MISS = r"""
`define EVENT @(posedge trigger)
module macro_event_source(output reg wave);
  reg trigger;
  initial begin trigger = 0; wave = 0; end
  always #1 trigger = ~trigger;
  always `EVENT #5 wave = ~wave;
endmodule
"""


def _blocking_fixture() -> str:
    """Read the checked-in benchmark-derived oscillator through hostpaths."""
    return require_repo(*_BLOCKING_FIXTURE_PARTS).read_text()


def _hits(text: str, path: str = "oscillator.v"):
    return lint.rule_delayed_blocking_clock_toggle(
        lint.strip_comments(text), path)


def test_detects_narrow_no_input_delayed_self_toggle():
    hits = _hits(_blocking_fixture())
    assert [(h.rule, h.symbol) for h in hits] == [
        ("delayed-blocking-clock-toggle", "wave")]


def test_rule_is_wired_into_lint_file(tmp_path):
    rtl = tmp_path / "oscillator.v"
    rtl.write_text(_blocking_fixture())
    assert any(f.rule == "delayed-blocking-clock-toggle"
               for f in lint.lint_file(rtl))
