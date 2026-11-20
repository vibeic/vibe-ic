"""Guard: no NEW numeric wall-clock limit on tool work (vibe-ic#2051, owner 2026-11-20).

Every host is different: one finishes a proof in 30 minutes, another needs
half a day. A clock the plugin picks turns host speed into a result. Tool
work is supervised by forward progress (`_watchdog`, `_progress_run`,
`_container_exec.run_in_container_supervised`, `run_docker_supervised`); a
budget exists only when the user's project declares one.

This test scans `programs/*.py` for the spellings of a numeric clock
(`timeout=<n>`, `.wait(timeout=<n>)`, coreutils `timeout -k`, yosys
`sat -timeout <n>`, an sby/EQY deck `timeout <n>` line) and fails on any
occurrence that is not in `wall_clock_allowlist.json`. The allow-list is the
audit's table of what remains: short probes (class P: docker inspect/cp,
`command -v`, `--version`, `cat`/`ls`, git, network fetch), wrapper defaults
that are a stall grace or recorded budget (class C), and declared-budget
paths. A new tool launch must use the supervised primitives instead; a new
short probe is added to the allow-list with its class, deliberately.
"""
from __future__ import annotations

import collections
import json
import re
from pathlib import Path

PROGRAMS = Path(__file__).resolve().parents[1]
ALLOW = Path(__file__).with_name("wall_clock_allowlist.json")
PATTERN = re.compile(r"""(?x)
    \btimeout\s*=\s*\d
  | \bwait\(\s*timeout\s*=\s*\d
  | \btimeout\s+-k\b
  | ["']timeout["']\s*,\s*["']-k["']
  | \bsat\s+-timeout\s+\d
  | (?:^|\\n|["'])\s*(?:\w+:\s*)?timeout\s+\d+\s*(?:\\n|["'])
""")


def scan():
    hits = collections.Counter()
    for path in sorted(PROGRAMS.glob("*.py")):
        for line in path.read_text(errors="replace").splitlines():
            text = line.strip()
            if text.startswith("#") or not PATTERN.search(line):
                continue
            hits[(path.name, text)] += 1
    return hits


def test_no_new_numeric_wall_clock_on_tool_work():
    allowed = collections.Counter()
    for row in json.loads(ALLOW.read_text())["allowed"]:
        allowed[(row["file"], row["line"])] += row.get("count", 1)
    extra = {key: n - allowed[key] for key, n in scan().items() if n > allowed[key]}
    assert not extra, (
        "New numeric wall-clock limit(s) on tool work (vibe-ic#2051). Supervise the tool "
        "by progress (_progress_run.run / _watchdog.run_host_supervised / "
        "_container_exec.run_in_container_supervised) and let only a project-declared "
        "budget stop it; a genuine short probe goes into wall_clock_allowlist.json "
        "with its class.\n" + "\n".join(f"  {f}: {t}" for (f, t) in sorted(extra)))


def test_the_allow_list_is_not_stale():
    """An entry whose line is gone must be removed, so the list stays the audit."""
    hits = scan()
    rows = json.loads(ALLOW.read_text())["allowed"]
    stale = [r for r in rows if (r["file"], r["line"]) not in hits]
    assert not stale, "stale allow-list entries: " + json.dumps(stale[:10], indent=1)
