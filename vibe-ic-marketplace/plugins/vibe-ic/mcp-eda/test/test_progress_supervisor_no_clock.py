#!/usr/bin/env python3
"""mcp-eda tool work has no clock: it is stopped only on a stall, or on a DECLARED budget.

Owner rule 2026-11-20 (vibe-ic#2051, leader ruling 4). `dockerExec` used to give
every EDA tool a 300 s - 3600 s clock (container `timeout -k 10 N`), so the same
call answered on a fast host and "timed out" on a slow one. Tool calls now go
through `lib/progress_supervisor.mjs` (the JS mirror of `programs/_watchdog.py`):
output growth or CPU advance of the tool's process tree is progress; nothing
moving for the stall grace is a stall; a caller's explicit budget is the only
clock, and both say NOT_MEASURED. Host children only (bash/sleep); no docker, no EDA.
"""
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

MCP_ROOT = Path(__file__).resolve().parents[1]
LIB = MCP_ROOT / "src" / "lib" / "progress_supervisor.mjs"
INDEX_JS = MCP_ROOT / "src" / "index.js"
NODE = shutil.which("node")

sys.path.insert(0, str(MCP_ROOT.parents[0] / "programs"))
import _progress_run as _pr  # noqa: E402


def _node(body):
    js = f"import * as S from {json.dumps(LIB.as_uri())};\n" + body
    r = _pr.run([NODE, "--input-type=module", "-e", js], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_a_progressing_tool_is_never_stopped():
    got = _node("""
const r = await S.runSupervised("bash", ["-c", "for i in $(seq 10); do echo t$i; sleep 0.2; done"],
  {pollMs: 50, stallGraceMs: 600});
console.log(JSON.stringify({o: r.outcome, s: r.status, n: (r.stdout.match(/t/g)||[]).length}));
""")
    assert got == {"o": "natural", "s": 0, "n": 10}


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_a_silent_cpu_bound_tool_is_progress_not_a_stall():
    got = _node("""
const r = await S.runSupervised("bash", ["-c", "end=$((SECONDS+2)); while [ $SECONDS -lt $end ]; do :; done"],
  {pollMs: 100, stallGraceMs: 800});
console.log(JSON.stringify({o: r.outcome, s: r.status}));
""")
    assert got == {"o": "natural", "s": 0}


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_a_still_tool_is_stopped_as_a_stall_and_says_not_measured():
    got = _node("""
const r = await S.runSupervised("bash", ["-c", "sleep 60 & wait"], {pollMs: 50, stallGraceMs: 500});
console.log(JSON.stringify({o: r.outcome, ms: r.elapsedMs, note: S.stopNote(r, {stallGraceMs: 500})}));
""")
    assert got["o"] == "stalled" and got["ms"] < 30_000
    assert "NOT_MEASURED" in got["note"]


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_only_a_declared_budget_is_a_clock():
    got = _node("""
const r = await S.runSupervised("bash", ["-c", "while :; do echo x; sleep 0.05; done"],
  {pollMs: 50, budgetMs: 400});
console.log(JSON.stringify({o: r.outcome, note: S.stopNote(r, {budgetMs: 400})}));
""")
    assert got["o"] == "budget" and "DECLARED BUDGET" in got["note"]


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_tree_ticks_sums_the_whole_tree_and_handles_spaces_in_comm():
    got = _node("""
const z = " 0 0 0 0 0 0 0 0 0";
const lines = [
  "10 (bash) S 1 10 10 0 -1 0 0 0 0 0 5 5 1 1" + z,
  "11 (my tool) R 10 10 10 0 -1 0 0 0 0 0 7 3 0 0" + z,
  "12 (other) R 1 12 12 0 -1 0 0 0 0 0 99 99 0 0" + z];
console.log(JSON.stringify([S.treeTicks(lines, 10), S.treeTicks(lines, 99),
  S.treeTicks(lines, 10, {pidsOnly: true}).sort()]));
""")
    assert got == [22, None, [10, 11]]


def test_tool_call_sites_carry_no_chosen_clock():
    src = INDEX_JS.read_text()
    for site in ("const mres = await dockerExec(magicCmd);",
                 "const drcRes = await dockerExec(drcCmd);",
                 "const lvsRes = await dockerExec(lvsCmd);",
                 "const ls = await dockerExec(lsCmd);"):
        assert site in src, site
    assert "Math.min(Math.max(timeout_sec * 1000, 60000), 3600000)" not in src
    assert not re.search(r"function dockerExec\(cmd, timeoutMs = \d", src)
    assert "_runPyProgram(programRelPath, args, timeoutMs" not in src
    for chosen in ("timeout: 1800000", "timeout: 600000"):
        assert chosen not in src, chosen
