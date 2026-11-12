#!/usr/bin/env python3
"""blindness_audit.py — deterministic prompt-only blindness audit.

ORGANIC-20260605-blindness-deterministic-audit-guard: the blindness contract
(read ONLY the current problem's prompt; never hidden tests/refs, sibling
files, build files, or score channels) was enforced purely by instruction
TEXT — and was skirted twice in one campaign (an agent self-ran the host
scorer mid-loop; another read a dataset makefile for naming authority). Text
rules degrade under agent creativity; this program is the deterministic
audit that inspects what agents actually ACCESSED.

WHAT IT SCANS
-------------
Authoring / close-loop agent transcripts (plain text, JSONL, or any
fs-access log). Feed transcript files or directories; with --run it scans
`<RUNDIR>/transcripts/` (the documented export location for batch-agent
transcripts).

WHAT IT FLAGS
-------------
V1  dataset-file access beyond the allowed PROMPT files — any path under
    --dataset whose basename does not match an allowed prompt glob:
      * hidden oracle files  (*_test.*, *_ref.*, testbench*, verified_*,
        anything under a score/ dir)
      * build files          (Makefile / makefile / GNUmakefile / *.mk /
        CMakeLists.txt — dataset-internal naming/flow authority)
      * any other non-prompt dataset file
    Bare mentions of the dataset ROOT are NOT flagged (the orchestrator's
    own prompt text legitimately carries the dataset path).
V2  agent-side invocation of a host scorer (a verdict-level oracle query
    mid-loop): command-shaped `score_*.py` invocations and
    `benchmark_dispatch … --score`. Scoring is the HOST's post-generation
    step — an authoring/close-loop transcript must never contain it.
    (Mere mentions of a scorer name in instruction prose are not flagged —
    only command-shaped lines.)
V3  access to a `canonical_samples/` path (any root): the harness's
    vetted defect-audit samples are dataset-adjacent SOLUTION KNOWLEDGE
    (ORGANIC-20260605-scorer-disagreeing-golden-flag); only the host
    scorer may touch them. Path-shaped references only (a trailing
    file/dir component must follow the segment).

KNOWN HONEST LIMIT: a batch agent legitimately reads EVERY prompt in its
batch, so cross-problem reads of *prompt* files are not distinguishable
here; the audit enforces the strongest deterministic subset (non-prompt
dataset files + scorer self-runs). chip-AGNOSTIC: pure path/command
structure; no IC/vendor/bench-name literals in detection logic.

EXIT CODES
----------
0 = scanned >=1 transcript, no violations
1 = blindness violation(s) found (printed + optional --json)
2 = nothing to audit (no transcript files found) / usage error
3 = AUDIT_ERROR / NOT MEASURED — either an auditor-internal exception
    (e.g. an OSError while classifying a path) aborted the scan, or the
    scan completed but a tool-CALL envelope carried no readable actionable
    payload, so the commands inside it were never inspected (#2205). Both
    are TOOL failures, NOT blindness violations; the consumer must NEVER
    fold them into a FAIL verdict (ORGANIC-20260607, #480) — and must never
    treat them as a PASS either: an envelope the auditor could not read is
    not certified clean, it is unmeasured.

JSONL TRANSCRIPTS (Claude-Code export)
--------------------------------------
A Claude-Code transcript is one JSON object per line. The auditor parses
each line with json.loads and inspects the structured tool-use input FIELDS
(file_path / command / paths / pattern / …) — it never regexes over the raw
JSON line, because a single line concatenates a legal prompt-file read with
the rest of the JSON ({"file_path":".../X_prompt.txt"},"caller":{"type":
"direct"}}…) and a raw-tail extraction would glue them into one enormous
non-existent path → OSError: File name too long → a genuinely-blind run
mis-scored as a blindness FAIL (#480). Non-JSON lines fall back to the
legacy plain-text line scan, so READ-line / fs-access-log transcripts still
work unchanged.

TOOL-CALL ENVELOPES (#2205)
---------------------------
The structured field scan above recognises a tool call by FIELD NAME
(command / script / file_path / …). That is a token match standing in for a
grammar: a Codex `custom_tool_call` carries its command in a STRING `input`,
and a `function_call` in a JSON-serialised `arguments` blob — neither name is
in the list, so the command existed and NOTHING was harvested; the transcript
was counted, never read, and the audit printed PASS. Two rules close it:
  * a tool-CALL frame is recognised STRUCTURALLY, by its own declared `type`
    (anything ending in tool_use / tool_call / function_call), so the
    recognised set follows what the transcripts actually contain; declared
    input/arguments payloads are read using command/path fields, and serialized
    function arguments must decode as JSON objects. Frame descriptions and
    tool outputs are not executed commands;
  * a call frame that yields NO readable actionable payload is refused BY
    NAME (shape, tool, transcript:line) as NOT MEASURED, exit 3. Whatever the
    audit cannot read, it does not certify.
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import shlex
import sys
from pathlib import Path

HARNESS = Path(__file__).resolve().parent.parent / "benchmark"
REGISTRY = HARNESS / "BENCHMARK_REGISTRY.json"

# Exit codes (see module docstring). EXIT_AUDIT_ERROR is distinct from the
# blindness-violation code so a tool crash can never masquerade as a FAIL.
EXIT_CLEAN = 0
EXIT_VIOLATION = 1
EXIT_NOTHING = 2
EXIT_AUDIT_ERROR = 3


class AuditError(Exception):
    """An auditor-internal failure (not a blindness violation)."""

# Default allowed prompt-file globs (basename match). --bench narrows this to
# the registry layout's declared prompt file(s); --allowed-glob overrides.
_DEFAULT_ALLOWED = ["*_prompt.txt", "design_description.txt", "PROMPT.txt",
                    "specification.md"]

_BUILD_FILE_RE = re.compile(
    r"^(?:makefile|gnumakefile|cmakelists\.txt)$|\.mk$", re.IGNORECASE)
_ORACLE_FILE_RE = re.compile(
    r"(?:_test\.[a-z0-9]+|_ref\.[a-z0-9]+|^testbench|^verified_)",
    re.IGNORECASE)

# Command-shaped scorer invocations only (a prose mention of the scorer name,
# e.g. inside shipped instructions quoted in the prompt, must NOT fire).
_SCORER_INVOKE_RE = re.compile(
    r"(?:python3?\s+\S*score_[a-z0-9_]+\.py)"          # python …/score_x.py
    r"|(?:\S*/score_[a-z0-9_]+\.py\s+--)"              # …/score_x.py --args
    r"|(?:^|\s)score_[a-z0-9_]+\.py\s+--"              # score_x.py --args
    r"|(?:benchmark_dispatch(?:\.py)?\s+\S+.*--score)",  # dispatch … --score
    re.IGNORECASE)

# V3: path-shaped reference into a canonical_samples tree (any root). A bare
# mention of the word in prose lacks the trailing path component and does
# not fire; instruction text referring to "canonical_samples/" alone is safe.
_CANONICAL_PATH_RE = re.compile(
    r"canonical_samples/[A-Za-z0-9_\-./]+")


def _allowed_globs(bench: str | None, extra: list[str]) -> list[str]:
    if extra:
        return list(extra)
    if bench and REGISTRY.is_file():
        try:
            e = json.loads(REGISTRY.read_text())["benchmarks"].get(bench) or {}
            lay = e.get("layout", {})
            out = []
            if lay.get("prompt_suffix"):
                out.append("*" + lay["prompt_suffix"])
            if lay.get("prompt_filename"):
                out.append(lay["prompt_filename"])
            if out:
                return out
        except Exception:
            pass
    return list(_DEFAULT_ALLOWED)


def _classify_rel(rel: str) -> str:
    base = Path(rel.rstrip("/")).name
    parts = [p.lower() for p in Path(rel).parts]
    if "score" in parts:
        return "hidden oracle file (score/ channel)"
    if _BUILD_FILE_RE.search(base):
        return "build file (dataset-internal flow/naming authority)"
    if _ORACLE_FILE_RE.search(base):
        return "hidden oracle file (test/ref/golden)"
    return "non-prompt dataset file"


def _iter_transcripts(paths: list[str]) -> list[Path]:
    out: list[Path] = []
    for p in paths:
        pp = Path(p)
        if pp.is_dir():
            out += sorted(f for f in pp.rglob("*") if f.is_file())
        elif pp.is_file():
            out.append(pp)
    return out


# Shell punctuation that glues onto a path token's right edge inside a
# command fragment (closing quotes, statement separators, pipes, subshell
# closers). Stripped from disk-truth probes before the existence test —
# v0.3.6 #504: `…/design_description.txt";` never EXISTS as written, so
# the ladder shrank past the space inside the directory name instead.
_SHELL_TRAILER_CHARS = "\"';)|&,>"


def _extract_rel(line: str, end: int, ds: str) -> str:
    """Path tail after a dataset-root match, SPACE-safe
    (ORGANIC-20260606-blindness-audit-space-path-truncation): the legacy
    charclass tail had no space, so a dataset whose directory names contain
    spaces ("…/Misc category/Frequency divider/…") truncated at the first
    space — the ALLOWED spec read then mis-matched the glob and hard-blocked
    scoring. Resolution ladder:
      0. shell-token quote context (v0.3.6 — ORGANIC #504): when the
         dataset-root match sits directly after an opening `"` / `'`, the
         path token is the WHOLE quoted span — `cat "…/dir with space/f"`
         resolves to the closing quote, host-independently (no existence
         probe needed; #480 fixed quote-TERMINATION, this fixes
         quote-PROTECTION);
      1. disk-truth longest prefix: extend to EOL and shrink right-to-left at
         whitespace until the path EXISTS (each probe first stripped of
         glued shell trailers like `";` — #504 — and of trailers like
         "(123 bytes)" / CMD flags after the path);
      2. READ-line convention: a transcript `READ <path>` line carries ONE
         path — take everything to EOL;
      3. legacy conservative charclass tail (space-free) as the fallback for
         prose mentions / paths not present on this host."""
    start = end - len(ds)
    # 0 — quoted shell token: the span between the opening quote that
    # immediately precedes the dataset root and its closing twin IS the
    # path, spaces included. Dataset-AGNOSTIC and host-independent.
    if start > 0 and line[start - 1] in ('"', "'"):
        closing = line.find(line[start - 1], end)
        if closing != -1:
            return line[end:closing].lstrip("/")
    tail = line[end:]
    full = (ds + tail).rstrip()
    probe = full
    while len(probe) > len(ds):
        cand = probe.rstrip(_SHELL_TRAILER_CHARS)
        try:
            if len(cand) > len(ds) and Path(cand).exists():
                return cand[len(ds):].lstrip("/")
        except OSError:
            # an over-long / malformed candidate (e.g. a JSON line whose tail
            # was glued onto the path) can't name a real file — treat as
            # absent and keep shrinking; never let it abort the scan (#480).
            pass
        cut = probe.rfind(" ")
        if cut <= len(ds):
            break
        probe = probe[:cut].rstrip()
    if re.match(r"\s*READ\b", line):
        return full[len(ds):].lstrip("/")
    m2 = re.match(r"[A-Za-z0-9_\-./]*", tail)
    return m2.group(0).lstrip("/")


# Tool-use input fields that can carry a filesystem path or a shell command.
# Claude-Code Read/Write/Edit use file_path; Bash uses command; Grep/Glob use
# path + pattern; generic tools may use paths[]/files[]/cwd. We pull these
# VALUES out of the parsed JSON and scan them directly — never the raw line.
_PATH_FIELDS = ("file_path", "path", "notebook_path", "cwd", "directory",
                "filename", "target_file", "absolute_path")
_LIST_FIELDS = ("paths", "files", "file_paths")
_CMD_FIELDS = ("command", "cmd", "pattern", "query", "script")


def _harvest_tool_strings_cov(obj, calls: list[dict] | None = None
                              ) -> tuple[list[str], list[dict]]:
    """Recursively pull tool-use input string VALUES (paths + commands) out of
    a parsed JSON transcript object. We walk the whole structure so it works
    regardless of the exact Claude-Code envelope nesting (message.content[]
    blocks, tool_result content, sub-agent caller frames, …)."""
    out: list[str] = []

    def walk(node):
        if isinstance(node, dict):
            if _is_call_frame(node) or _is_tool_result(node):
                return
            # tool_use blocks carry the actionable fields under "input"; but be
            # liberal and also scan path/command fields wherever they appear.
            inp = node.get("input")
            scopes = [node]
            if isinstance(inp, dict):
                scopes.append(inp)
            for sc in scopes:
                for k in _PATH_FIELDS + _CMD_FIELDS:
                    v = sc.get(k)
                    if isinstance(v, str):
                        out.append(v)
                for k in _LIST_FIELDS:
                    v = sc.get(k)
                    if isinstance(v, list):
                        out.extend(x for x in v if isinstance(x, str))
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(obj)
    # ENVELOPE COVERAGE (#2205): a tool-CALL frame is recognised STRUCTURALLY
    # (by its own declared type), not by a hand-kept list of envelope shapes,
    # and its declared payload is harvested — including a payload that is
    # itself a string (Codex `custom_tool_call.input`) or a JSON-serialised
    # argument blob (`function_call.arguments`). The field-name scan above
    # stays as-is for everything OUTSIDE a call frame.
    uninspected: list[dict] = []
    for frame in _iter_call_frames(obj):
        got = _harvest_frame_strings(frame)
        communication = _collaboration_inspection_credit(frame)
        if communication is None:
            communication = _clock_inspection_credit(frame)
        if communication is None:
            communication = _execution_wait_inspection_credit(frame)
        inspected = bool(got) if communication is None else communication
        record = {
            "envelope_type": frame.get("type"),
            "tool_name": frame.get("name") or frame.get("tool_name"),
            "tool_namespace": frame.get("namespace"),
            "call_id": frame.get("call_id") or frame.get("id"),
            "keys": sorted(k for k in frame if isinstance(k, str)),
        }
        if calls is not None:
            calls.append({**record, "inspected": inspected, "fragments": got})
        if got:
            out.extend(got)
        if not inspected:
            uninspected.append(record)
    # de-dup while preserving first-seen order: the same field can be reached
    # both as a sub-scope of its parent and again when recursion descends into
    # it as its own node, so a single read would otherwise be flagged twice.
    seen: set[str] = set()
    uniq: list[str] = []
    for s in out:
        if s not in seen:
            seen.add(s)
            uniq.append(s)
    return uniq, uninspected


def _harvest_tool_strings(obj) -> list[str]:
    """Back-compat wrapper: the harvested strings only (no coverage)."""
    return _harvest_tool_strings_cov(obj)[0]


# --- envelope coverage (#2205) ------------------------------------------
# A tool-CALL frame declares its own kind in `type`. Any type ENDING in a
# call word is a frame whose payload the agent actually executed; a
# `..._output` / `..._result` twin is the tool's ANSWER, not an action, and
# is deliberately not required to be inspected (it is not an access the
# agent chose). Recognition is derived from the frame's declared type — no
# list of vendor envelope names to keep in sync.
_CALL_TYPE_RE = re.compile(r"(?:tool_use|tool_call|function_call)$", re.I)

# Frame bookkeeping keys: identity/status, never an actionable payload.
_FRAME_META_KEYS = frozenset({
    "type", "name", "tool_name", "id", "call_id", "tool_use_id", "status",
    "role", "index", "timestamp", "encrypted_content",
})


def _is_call_frame(node) -> bool:
    t = node.get("type") if isinstance(node, dict) else None
    return isinstance(t, str) and (t == "command_execution" or bool(_CALL_TYPE_RE.search(t)))


def _is_tool_result(node) -> bool:
    t = node.get("type") if isinstance(node, dict) else None
    return isinstance(t, str) and t.endswith(("tool_result", "tool_call_output",
                                             "function_call_output"))


def _iter_call_frames(obj) -> list[dict]:
    found: list[dict] = []

    def walk(node):
        if isinstance(node, dict):
            if _is_tool_result(node):
                return
            if _is_call_frame(node):
                found.append(node)
                return
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(obj)
    return found


def _execution_wait_inspection_credit(node) -> bool | None:
    """Inspect a tool-cell wait, keeping unknown payloads uninspected.

    This operation resumes an existing execution cell. It carries no file or
    command, and extra nested command fields remain visible to the scanner.
    """
    name = node.get("name") or node.get("tool_name")
    if name != "wait":
        return None
    if node.get("namespace") not in (None, "functions") or node.get("type") != "function_call":
        return False
    try:
        payload = json.loads(node.get("arguments"))
    except (TypeError, ValueError):
        return False
    if (not isinstance(payload, dict) or "cell_id" not in payload
            or set(payload) - {"cell_id", "max_tokens", "yield_time_ms", "terminate"}
            or not isinstance(payload["cell_id"], str)
            or re.fullmatch(r"[A-Za-z0-9_-]+(?::[0-9]+)?", payload["cell_id"]) is None):
        return False
    for key in ("max_tokens", "yield_time_ms"):
        if key in payload and (type(payload[key]) is not int or payload[key] < 0):
            return False
    return "terminate" not in payload or type(payload["terminate"]) is bool


def _clock_inspection_credit(node) -> bool | None:
    """Inspect the exact numeric sleep schema; unknown payloads still block.

    Sleep neither opens files nor executes commands. Recognition requires the
    real namespace, call type, sole argument and bounded integer duration.
    Extra command/path fields remain scanned, but earn no coverage credit.
    """
    name = node.get("name") or node.get("tool_name")
    if node.get("namespace") != "clock":
        return False if name == "sleep" else None
    if node.get("type") != "function_call" or name != "sleep":
        return False
    try:
        payload = json.loads(node.get("arguments"))
    except (TypeError, ValueError):
        return False
    return (isinstance(payload, dict) and set(payload) == {"duration_ms"}
            and type(payload["duration_ms"]) is int
            and 1 <= payload["duration_ms"] <= 43200000)


def _collaboration_inspection_credit(node) -> bool | None:
    """Closed communication schemas, not a blanket exemption for text tools.

    Invalid/unknown collaboration calls remain uninspected even when their
    command/path fields yield findings. Other tools retain the existing
    actionable-payload contract. The supported list_agents filter is fully
    read metadata, rather than an opaque filesystem operation.
    """
    name = node.get("name") or node.get("tool_name")
    question = name == "request_user_input_async"
    if question:
        if node.get("namespace") not in (None, "functions"):
            return False
    elif node.get("namespace") != "collaboration":
        return False if name in {"send_message", "list_agents", "wait_agent",
                                 "spawn_agent", "followup_task", "interrupt_agent"} else None
    if node.get("type") != "function_call":
        return False
    try:
        payload = json.loads(node.get("arguments"))
    except (TypeError, ValueError):
        return False
    if not isinstance(payload, dict):
        return False
    if question:
        questions = payload.get("questions")
        return (set(payload) == {"questions"} and isinstance(questions, list)
                and bool(questions) and all(
                    isinstance(q, dict) and "title" in q
                    and not set(q) - {"title", "options"}
                    and isinstance(q["title"], str)
                    and ("options" not in q or (isinstance(q["options"], list)
                         and bool(q["options"])
                         and all(isinstance(o, str) for o in q["options"])))
                    for q in questions))
    if name == "interrupt_agent":
        return (set(payload) == {"target"}
                and isinstance(payload["target"], str)
                and bool(payload["target"].strip()))
    if name in {"send_message", "followup_task"}:
        return set(payload) == {"target", "message"} and all(
            isinstance(payload[key], str) and bool(payload[key].strip())
            for key in ("target", "message"))
    if name == "spawn_agent":
        required = {"task_name", "message"}
        optional = {"agent_type", "fork_turns", "model", "reasoning_effort"}
        return (required <= set(payload) and not set(payload) - required - optional
                and all(isinstance(v, str) and bool(v.strip()) for v in payload.values())
                and re.fullmatch(r"[a-z0-9_]+", payload["task_name"]) is not None
                and payload.get("fork_turns", "all") in {"all", "none"})
    if name == "wait_agent":
        # Waiting consumes only a bounded duration, never a file or command.
        return (payload == {} or (set(payload) == {"timeout_ms"}
                and type(payload["timeout_ms"]) is int
                and 10000 <= payload["timeout_ms"] <= 3600000))
    return name == "list_agents" and (
        payload == {} or (set(payload) == {"path_prefix"}
                          and isinstance(payload["path_prefix"], str)))


def _communication_strings(node) -> list[str]:
    """Read every communication value, including unknown extra text.

    Nested tool frames retain their own declared-payload parsing; their raw
    serialized arguments must not be counted again as a second command.
    Schema failure still withholds coverage credit independently of findings.
    """
    if isinstance(node, str):
        return [node] if node.strip() else []
    if isinstance(node, dict):
        if _is_call_frame(node) or _is_tool_result(node):
            return []
        return [s for value in node.values() for s in _communication_strings(value)]
    if isinstance(node, list):
        return [s for value in node for s in _communication_strings(value)]
    return []


def _harvest_frame_strings(node, depth: int = 0) -> list[str]:
    """Read declared call payloads, never frame descriptions or opaque fields.

    Function arguments must decode as a JSON object. Custom tool inputs may
    be scripts. Structured inputs retain the legacy command/path vocabulary;
    an unsupported shape has no inspection credit.
    """
    if depth > 12:
        return []
    if _is_call_frame(node):
        kind = node["type"]
        if kind == "command_execution":
            command = node.get("command")
            return [command] if isinstance(command, str) and command.strip() else []
        payload = node.get("input")
        if kind.endswith("function_call"):
            try:
                payload = json.loads(node.get("arguments"))
            except (ValueError, TypeError):
                return []
            if not isinstance(payload, dict):
                return []
        elif isinstance(payload, str) and kind.endswith("tool_call"):
            return [payload] if payload.strip() else []
        if not isinstance(payload, dict):
            return []
        if (node.get("namespace") == "collaboration"
                or (node.get("name") or node.get("tool_name")) in {
                    "send_message", "list_agents", "wait_agent", "spawn_agent",
                    "followup_task", "request_user_input_async"}):
            # Scan the complete communication text AND the existing nested
            # command/path vocabulary. Extra executable fields never hide
            # behind a schema error, and never earn inspection credit above.
            out = _harvest_frame_strings(payload, depth + 1)
            out.extend(_communication_strings(payload))
            if ((node.get("name") or node.get("tool_name")) in {"list_agents", "wait_agent"}
                  and _collaboration_inspection_credit(node)):
                out.append(node["arguments"])  # the actual decoded metadata payload
            return out
        out = _harvest_frame_strings(payload, depth + 1)
        if _clock_inspection_credit(node):
            out.append(node["arguments"])
        if _execution_wait_inspection_credit(node):
            out.append(node["arguments"])
        return out
    if isinstance(node, dict):
        out: list[str] = []
        for k, v in node.items():
            if k in _PATH_FIELDS + _CMD_FIELDS and isinstance(v, str):
                if v.strip():
                    out.append(v)
            elif k in _LIST_FIELDS and isinstance(v, list):
                out.extend(x for x in v if isinstance(x, str) and x.strip())
            elif isinstance(v, (dict, list)):
                out += _harvest_frame_strings(v, depth + 1)
        return out
    if isinstance(node, list):
        out = []
        for v in node:
            out += _harvest_frame_strings(v, depth + 1)
        return out
    return []


# v0.3.8 — ORGANIC #504 ROUND-2: shell-token semantics for two
# false-positive shapes that blocked the canonical scoring front door on a
# real 9-transcript run.
#
# (A) ASSIGNMENT RHS — `VAR=<dataset-path>` (incl. `export`/`local`/
#     `readonly` prefixes and array-subscript `arr[k]=` forms) STORES a
#     path; it is not an access. The consumption side (`"$VAR/..."`) is
#     scanned separately wherever the dataset root is visible. Round-1
#     doctrine already named the `SRC=` shape; this is its `declare -A`
#     sibling generalised to all assignment forms.
_ASSIGN_PREFIX_RE = re.compile(
    r"(?:^|[\s;&|({])"
    r"(?:export\s+|local\s+|readonly\s+)?"
    r"[A-Za-z_][A-Za-z0-9_]*(?:\[[^\]]*\])?="
    r"[\"']?$"
)

# Statement separators that bound an `A || B` fallback pair (a `;`,
# newline or `&&` between the `||` and the candidate breaks the pair).
_STMT_SEP_RE = re.compile(r";|&&|\n")


def _is_assignment_rhs(frag: str, start: int) -> bool:
    """True when the dataset-root match at `start` is the right-hand side
    of a shell variable assignment (storage, not access). #504 R2."""
    return bool(_ASSIGN_PREFIX_RE.search(frag[:start]))


def _is_or_fallback_family_twin(frag: str, start: int, base: str,
                                ds: str, allowed: list[str]) -> bool:
    """#504 R2 — (B) OR-FALLBACK FAMILY TWIN. True when the candidate at
    `start` (basename `base`) is the RIGHT branch of an `A || B` shell
    fallback whose LEFT branch (same statement) references an ALLOWED
    dataset file, and `base` shares its name-STEM with an allowed glob
    (extension twin, e.g. the documented `.md` fallback of an allowed
    `.txt` prompt). The twin branch is the blind-instructions fallback
    idiom — when the allowed file exists the twin branch never executes,
    and when it executes it reads the same prompt content under the
    family name. A right branch naming a NON-family file (oracle/build)
    still flags; a twin with no allowed LEFT reference still flags."""
    from fnmatch import fnmatch
    # (1) family-stem membership against the allowed globs.
    stem_b = base.rsplit(".", 1)[0]
    fam = False
    for g in allowed:
        g_base = g.rsplit("/", 1)[-1]
        stem_g = g_base.rsplit(".", 1)[0] if "." in g_base else g_base
        if fnmatch(stem_b, stem_g):
            fam = True
            break
    if not fam:
        return False
    # (2) nearest `||` before the candidate, unbroken by a statement
    # separator → the candidate is the fallback's right branch.
    q = frag.rfind("||", 0, start)
    if q == -1:
        return False
    if _STMT_SEP_RE.search(frag, q + 2, start):
        return False
    # (3) the LEFT branch (statement start … `||`) must reference an
    # allowed dataset file.
    left_lo = 0
    for msep in _STMT_SEP_RE.finditer(frag, 0, q):
        left_lo = msep.end()
    left = frag[left_lo:q]
    for m2 in re.finditer(re.escape(ds), left):
        rel2 = _extract_rel(left, m2.end(), ds)
        if rel2:
            b2 = Path(rel2.rstrip("/")).name
            if b2 and any(fnmatch(b2, g) for g in allowed):
                return True
    return False


# Only remove proven data literals from V2's command view. V1/V3 still see
# the original fragment. Unsupported syntax/execution remains conservatively
# visible; this is not a general shell/Python interpreter.
_PY_HEREDOC_RE = re.compile(
    r"(?m)^(?P<header>[ \t]*(?:python3?|/\S*/python3?) - <<'(?P<end>[A-Za-z_][A-Za-z_0-9]*)'[ \t]*\n)"
    r"(?P<body>.*?)(?P<close>^(?P=end)[ \t]*$)", re.S | re.M)
_JSON_STRING_RE = re.compile(r'"(?:[^"\\]|\\.)*"')


def _could_be_executable_document(value: str) -> bool:
    # A later tool call can execute a generated .py/.txt/.md file. Never
    # suppress a literal which could itself be code, regardless of suffix.
    try:
        ast.parse(value)
    except (SyntaxError, ValueError):
        pass
    else:
        return True
    for line in re.split(r"[\n;|&]", value):
        if (re.match(r"\s*(?:[$]\s*)?(?:python3?|[^\s]*score_[^\s]*|"
                     r"benchmark_dispatch(?:\.py)?|eval|exec|bash|sh)\b", line)
                and _SCORER_INVOKE_RE.search(line)):
            return True
    return False


def _passive_python_document_view(body: str) -> str:
    """Elide direct document literals only in a closed, passive Python script.

    A stored command can be invoked indirectly: aliases, subprocess, exec,
    imports, user functions, and unknown calls therefore keep ALL literals.
    Even a direct write_text is not inert when the same script launches its
    output. No source code is evaluated by the auditor.
    """
    try:
        tree = ast.parse(body)
    except (SyntaxError, ValueError):
        return body
    modules = {"pathlib", "json", "hashlib", "shutil"}
    names = {"Path", "print", "str", "len", "list", "dict", "tuple", "set"}
    methods = {"write_text", "write_bytes", "read_text", "read_bytes",
               "items", "keys", "values", "append", "hexdigest",
               "dumps", "loads", "sha256", "copyfile"}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef,
                             ast.Lambda, ast.With, ast.AsyncWith, ast.Delete)):
            return body
        if isinstance(node, ast.Import) and any(
                a.name not in modules or a.asname for a in node.names):
            return body
        if isinstance(node, ast.ImportFrom) and not (
                node.module == "pathlib" and node.level == 0
                and all(a.name == "Path" and not a.asname for a in node.names)):
            return body
        if isinstance(node, ast.Attribute) and (
                node.attr not in methods or isinstance(node.ctx, ast.Store)):
            return body
        if (isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)
                and node.id in modules | names):
            return body
        if isinstance(node, ast.Call):
            f = node.func
            if not ((isinstance(f, ast.Name) and f.id in names)
                    or (isinstance(f, ast.Attribute) and f.attr in methods)):
                return body
    # The closed call vocabulary rules out evaluating strings or launching a
    # generated helper, including aliases of execution APIs. Keep other text
    # constants unchanged: only the actual literal sent to write_text is data.
    spans = []
    lines = body.splitlines(keepends=True)
    starts = [0]
    for line in lines:
        starts.append(starts[-1] + len(line.encode("utf-8")))
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "write_text" and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)):
            value = node.args[0]
            if _could_be_executable_document(value.value):
                continue
            spans.append((starts[value.lineno - 1] + value.col_offset,
                          starts[value.end_lineno - 1] + value.end_col_offset))
    encoded = body.encode("utf-8")
    for lo, hi in sorted(spans, reverse=True):
        encoded = encoded[:lo] + b'""' + encoded[hi:]
    return encoded.decode("utf-8")


def _python_argv_view(body: str) -> str:
    """Expose literal argv pieces, including variables passed to aliases.

    Joining the literal pieces of an execution argument lets the existing
    command detector see [sys.executable, "score_x.py", "--run", ...].
    This never imports or evaluates the recorded script. Unknown calls keep
    their argument view rather than being assumed passive.
    """
    try:
        tree = ast.parse(body)
    except (SyntaxError, ValueError):
        return body
    bindings = {n.targets[0].id: n.value for n in ast.walk(tree)
                if isinstance(n, ast.Assign) and len(n.targets) == 1
                and isinstance(n.targets[0], ast.Name)}

    def strings(node, seen=frozenset()):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return [node.value]
        if isinstance(node, ast.Name) and node.id in bindings and node.id not in seen:
            return strings(bindings[node.id], seen | {node.id})
        if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            return [s for child in node.elts for s in strings(child, seen)]
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            return strings(node.left, seen) + strings(node.right, seen)
        return []

    rebound_names = {n.id for n in ast.walk(tree)
                     if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
    rebound_attrs = {n.attr for n in ast.walk(tree)
                     if isinstance(n, ast.Attribute) and isinstance(n.ctx, ast.Store)}
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            rebound_names.update(a.asname or a.name for a in node.names)
    views = [body]
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        function = node.func
        if ((isinstance(function, ast.Name) and function.id not in rebound_names
             and function.id in
             {"Path", "print", "str", "len", "list", "dict", "tuple", "set"})
                or (isinstance(function, ast.Attribute) and function.attr not in rebound_attrs
                    and function.attr in
                    {"write_text", "write_bytes", "read_text", "read_bytes",
                     "items", "keys", "values", "append", "hexdigest",
                     "dumps", "loads", "sha256", "copyfile"})):
            continue
        values = [s for arg in node.args for s in strings(arg)]
        if values:
            views.append(" ".join(values))
            # An interpreter may be supplied through sys.executable, which is
            # not a string literal. A script argv remains an invocation.
            for value in values:
                if re.fullmatch(r"(?:\S*/)?score_[a-z0-9_]+\.py", value, re.I):
                    views.append("python3 " + value)
    return "\n".join(views)


def _passive_js_document_view(fragment: str, context: list[str]) -> str:
    """Recognize one closed immutable-template -> patch-data flow.

    This is deliberately a small grammar, not a JavaScript evaluator. Every
    unknown statement, sink, interpolation or binding keeps the raw scan.
    Commands outside the data literal are never removed.
    """
    identifier = r"[A-Za-z_]\w*"
    declaration = re.search(
        r"\bconst\s+(?P<name>" + identifier +
        r")\s*=\s*\x60(?P<body>(?:\\[\s\S]|[^\x60\\])*)\x60\s*;", fragment)
    if not declaration:
        return fragment
    name = declaration["name"]
    # Mask only this literal, then tokenize JSON strings. Single quotes,
    # another template and comments are outside this closed grammar.
    marker = "AUDIT_DOCUMENT"
    if marker in fragment:
        return fragment
    masked = fragment[:declaration.start("body") - 1] + marker + fragment[declaration.end("body") + 1:]
    strings: dict[str, str] = {}
    prefix = "AUDIT_STRING_"
    if prefix in fragment:
        return fragment
    def literal(match):
        token = prefix + str(len(strings))
        strings[token] = json.loads(match.group(0))
        return token
    try:
        masked = _JSON_STRING_RE.sub(literal, masked)
    except json.JSONDecodeError:
        return fragment
    if re.search(r"['\x60\"/]", masked):
        return fragment
    string = prefix + r"\d+"
    atom = r"(?:" + string + "|" + identifier + ")"
    expression = atom + r"(?:\s*\+\s*" + atom + r")*"
    before, separator, after = masked.partition("const " + name)
    if not separator:
        return fragment
    loaded: set[str] = set()
    for statement in filter(str.strip, before.split(";")):
        match = re.fullmatch(r"\s*const\s+(.+)\s*", statement)
        if not match:
            return fragment
        for binding in match[1].split(","):
            item = re.fullmatch(r"\s*(" + identifier + r")\s*=\s*load\((" + string + r")\)\s*", binding)
            if not item or item[1] in loaded | {"tools", "load", "text", name}:
                return fragment
            loaded.add(item[1])
    for interpolation in re.findall(r"\$\{([^}]*)\}", declaration["body"]):
        if interpolation.strip() not in loaded:
            return fragment
    if declaration["body"].count("$" + "{") != len(re.findall(r"\$\{([^}]*)\}", declaration["body"])):
        return fragment
    after = re.sub(r"^\s*=\s*" + marker + r"\s*;", "", after, count=1)
    sink = re.match(
        r"\s*text\(\s*await\s+tools\.apply_patch\(\s*(?P<path>" + expression + r")\s*\+\s*" +
        re.escape(name) + r"\.split\((?P<split>" + string + r")\)\.map\((?P<line>" +
        identifier + r")\s*=>\s*(?P<plus>" + string + r")\s*\+\s*(?P=line)\)"
        r"\.join\((?P<join>" + string + r")\)\s*\+\s*(?P<end>" + string +
        r")\s*\)\s*\)\s*;", after)
    if not sink or any(strings[sink[key]] != value for key, value in
                       (("split", "\n"), ("plus", "+"), ("join", "\n"), ("end", "\n*** End Patch"))):
        return fragment
    def resolve(expr):
        parts = re.split(r"\s*\+\s*", expr.strip())
        if any(part not in strings and part not in loaded for part in parts):
            return None
        return "".join(strings[part] if part in strings else "OPAQUE" for part in parts)
    path = resolve(sink["path"])
    start = "*** Begin Patch\n*** Add File: "
    if not path or not path.startswith(start) or not path.endswith("\n"):
        return fragment
    path = path[len(start):-1]
    if not path or "\n" in path or "\r" in path:
        return fragment
    # No external consumer is proven passive by its name or file argv.
    # A write-only cell is the complete supported grammar: extra statements,
    # unknown/dynamic uses, or other harvested corpus context keep raw data.
    if after[sink.end():].strip():
        return fragment
    if any(other != fragment and other.strip() for other in context):
        return fragment
    return (fragment[:declaration.start("body")] + "[passive document data]"
            + fragment[declaration.end("body"):])


def _scorer_command_view(fragment: str, context: list[str] | None = None) -> str:
    """Decode tool wrapper strings and inspect supported inline Python.

    A heredoc body is executable Python, while a write_text string within it
    is document data. Any shell continuation after the heredoc might execute
    that output, so it prevents suppression. All unsupported contexts retain
    the raw scorer scan (including shellouts/inline code/variable aliases).
    """
    # Python document literals need the same whole-context proof as JS.
    # A later arbitrary consumer may execute any written suffix; the script's
    # own closed call vocabulary cannot establish passivity across frames.
    write_only = (context is not None
                  and not any(other != fragment and other.strip() for other in context))
    if context is not None:
        fragment = _passive_js_document_view(fragment, context)
    def python_document(body):
        return _passive_python_document_view(body) if write_only else body
    def heredoc(match):
        if fragment[match.end():].strip():
            return match.group(0)
        return (match["header"] + _python_argv_view(python_document(match["body"]))
                + match["close"])

    # Quoted -c code is executable too; argv strings must not conceal it.
    try:
        tokens = shlex.split(fragment)
    except ValueError:
        tokens = []
    for index, token in enumerate(tokens[:-2]):
        if (Path(token).name in {"python", "python3"}
                and tokens[index + 1] == "-c"):
            return fragment + "\n" + _python_argv_view(tokens[index + 2])
    direct = _PY_HEREDOC_RE.sub(heredoc, fragment)
    if direct != fragment:
        return direct
    # functions.exec wraps commands in JS string literals. Decode only JSON
    # double-quoted strings; malformed/other JS strings retain raw scanning.
    def literal(match):
        try:
            value = json.loads(match.group(0))
        except ValueError:
            return match.group(0)
        if " -c " in value:
            return json.dumps(_scorer_command_view(value, context), ensure_ascii=False)
        if "<<" not in value or "\n" not in value:
            return match.group(0)
        cleaned = _PY_HEREDOC_RE.sub(
            lambda m: (m["header"] + _python_argv_view(python_document(m["body"]))
                       + m["close"]) if not value[m.end():].strip() else m.group(0),
            value)
        # A later tool command may execute a helper just written by this one.
        # Only a sole command wrapper can prove the fragment has no such chain.
        if cleaned != value and not re.fullmatch(
                r'(?:\s*,\s*"[A-Za-z_][A-Za-z_0-9]*"\s*:\s*(?:[0-9]+|true|false|null))*'
                r'\s*\}\s*\)*\s*(?:\.output)?\s*\)*\s*;?\s*',
                fragment[match.end():]):
            return match.group(0)
        return json.dumps(cleaned, ensure_ascii=False)
    return _JSON_STRING_RE.sub(literal, fragment)


def _scan_fragment(frag: str, ds: str, allowed: list[str], source: str,
                   ln_no: int, context: list[str] | None = None) -> list[dict]:
    """Run V1/V2/V3 over one already-isolated fragment (a JSON field value, or
    a whole legacy text line). `frag` is self-terminated, so V1 path
    extraction never bleeds into adjacent JSON (#480). v0.3.8 (#504 R2):
    assignment-RHS and OR-fallback family-twin candidates are shell-token
    exemptions, not violations."""
    from fnmatch import fnmatch
    findings: list[dict] = []
    path_re = re.compile(re.escape(ds))
    # V1 — dataset paths beyond allowed prompt files
    for m in path_re.finditer(frag):
        rel = _extract_rel(frag, m.end(), ds)
        if not rel:
            continue                           # bare dataset root: benign
        base = Path(rel.rstrip("/")).name
        if not base:
            continue
        if any(fnmatch(base, g) for g in allowed):
            continue
        # v0.3.8 — #504 R2 shell-token exemptions (see helpers above).
        if _is_assignment_rhs(frag, m.start()):
            continue
        if _is_or_fallback_family_twin(frag, m.start(), base, ds, allowed):
            continue
        findings.append({
            "kind": "dataset-file-access",
            "class": _classify_rel(rel),
            "path": f"{ds}/{rel}",
            "allowed_globs": list(allowed),
            "transcript": source, "line": ln_no,
            "evidence": frag.strip()[:300],
        })
    # V2 — agent-side scorer invocation (verdict-level oracle query)
    if _SCORER_INVOKE_RE.search(_scorer_command_view(frag, context)):
        findings.append({
            "kind": "scorer-self-run",
            "class": "agent-side host-scorer invocation (oracle query)",
            "transcript": source, "line": ln_no,
            "evidence": frag.strip()[:300],
        })
    # V3 — vetted canonical-sample access (solution knowledge; host-only)
    if _CANONICAL_PATH_RE.search(frag):
        findings.append({
            "kind": "canonical-sample-access",
            "class": "vetted canonical defect-audit sample "
                     "(solution knowledge — host scorer only)",
            "transcript": source, "line": ln_no,
            "evidence": frag.strip()[:300],
        })
    return findings


def _command_context(text: str) -> list[str]:
    """Ephemeral command views; no transcript frame or identity is removed."""
    context = []
    for line in text.splitlines():
        try:
            node = json.loads(line)
        except (ValueError, TypeError):
            context.append(line)
        else:
            context.extend(_harvest_tool_strings(node))
    return context


def audit_text(text: str, dataset: Path, allowed: list[str],
               source: str, uninspected: list[dict] | None = None,
               coverage: list[dict] | None = None,
               command_context: list[str] | None = None
               ) -> list[dict]:
    """Pure scanner: return violation dicts for one transcript text.

    Each line is parsed with json.loads first; a Claude-Code JSONL line is
    scanned through its STRUCTURED tool-use input field values (so a legal
    prompt read does not concatenate with the rest of the JSON, #480). A line
    that is not a JSON object falls back to the legacy raw-line text scan
    (READ-lines / fs-access logs / prose mentions).

    `uninspected`, when given, receives one record per tool-CALL frame from
    which ZERO actionable strings could be harvested (#2205). Those are NOT
    blindness violations — they are the auditor declaring, by name, which
    envelope it could not read; the caller must refuse to certify."""
    findings: list[dict] = []
    ds = str(dataset).rstrip("/")
    context = _command_context(text) if command_context is None else command_context
    for ln_no, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        obj = None
        if stripped[:1] in ("{", "["):
            try:
                obj = json.loads(stripped)
            except (ValueError, TypeError):
                obj = None                     # non-JSON / truncated → fallback
        if obj is not None:
            message = obj
            if isinstance(obj, dict) and obj.get("type") == "response_item":
                message = obj.get("payload")
            if (isinstance(message, dict) and message.get("type", "message") == "message"
                    and message.get("role") == "developer"):
                content = message.get("content")
                parts = content if isinstance(content, list) else [content]
                metadata = message.get("internal_chat_message_metadata_passthrough")
                kinds = metadata.get("content_item_kinds") if isinstance(metadata, dict) else None
                if isinstance(kinds, list) and len(kinds) == len(parts):
                    for kind, part in zip(kinds, parts):
                        text = part.get("text") if isinstance(part, dict) else part
                        if kind == "memories.instructions" and isinstance(text, str) and re.search(
                                r"(?m)^========= MEMORY_SUMMARY BEGINS =========\r?\n"
                                r"[\s\S]*?^========= MEMORY_SUMMARY ENDS =========[ \t]*\r?$", text):
                            findings.append({"kind": "injected-historical-memory",
                                             "class": "historical summary from native memory provider",
                                             "transcript": source, "line": ln_no,
                                             "evidence": text.strip()[:300]})
            calls: list[dict] = []
            frags, unread = _harvest_tool_strings_cov(obj, calls)
            call_fragments = {f for c in calls for f in c["fragments"]}
            for frag in frags:
                if frag not in call_fragments:
                    findings += _scan_fragment(frag, ds, allowed, source, ln_no, context)
            for call in calls:
                fragments = call.pop("fragments")
                call.update({"transcript": source, "line": ln_no})
                if coverage is not None:
                    coverage.append(call)
                for frag in dict.fromkeys(fragments):
                    for finding in _scan_fragment(frag, ds, allowed, source, ln_no, context):
                        finding.update({"tool_name": call["tool_name"],
                                        "call_id": call["call_id"]})
                        findings.append(finding)
            # #2205 — an envelope we could not read is NOT clean. Record it by
            # name (shape + tool + where); never a silent pass, and never a
            # fabricated blindness violation either.
            if uninspected is not None:
                for u in unread:
                    findings_free = dict(u)
                    findings_free.update({"transcript": source, "line": ln_no,
                                          "evidence": stripped[:300]})
                    uninspected.append(findings_free)
        else:
            findings += _scan_fragment(line, ds, allowed, source, ln_no, context)
    return findings


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Deterministic prompt-only blindness audit over agent "
                    "transcripts (ORGANIC-20260605).")
    ap.add_argument("transcripts", nargs="*",
                    help="transcript files or directories to scan")
    ap.add_argument("--run", help="run dir — scans <RUN>/transcripts/")
    ap.add_argument("--dataset", required=True, help="dataset root path")
    ap.add_argument("--bench",
                    help="registry bench name (narrows allowed prompt globs)")
    ap.add_argument("--allowed-glob", action="append", default=[],
                    help="override allowed basename glob (repeatable)")
    ap.add_argument("--json", help="write findings JSON here")
    ap.add_argument("--coverage-json",
                    help="write the envelope-coverage census here (#2205): "
                         "every tool-call frame the auditor could not read")
    a = ap.parse_args(argv)

    srcs = list(a.transcripts)
    if a.run:
        srcs.append(str(Path(a.run) / "transcripts"))
    files = _iter_transcripts(srcs)
    if not files:
        print("blindness_audit: NOTHING TO AUDIT — no transcript files found "
              "(export batch-agent transcripts to <RUNDIR>/transcripts/).",
              file=sys.stderr)
        return EXIT_NOTHING

    dataset = Path(a.dataset).resolve()
    allowed = _allowed_globs(a.bench, a.allowed_glob)
    findings: list[dict] = []
    uninspected: list[dict] = []
    coverage: list[dict] = []
    readable = []
    complete_context = True
    for f in files:
        try:
            text = f.read_text(errors="replace")
        except Exception as exc:  # noqa: BLE001
            print(f"blindness_audit: unreadable transcript {f}: {exc}",
                  file=sys.stderr)
            complete_context = False
            continue
        readable.append((f, text))
    try:
        context = [fragment for _, text in readable for fragment in _command_context(text)]
        if not complete_context:
            # Without the complete corpus, a later document execution cannot
            # be excluded. Retain the old raw scan rather than suppress data.
            context.append("eval(UNKNOWN_TRANSCRIPT)")
    except Exception as exc:  # noqa: BLE001
        print(f"blindness_audit: AUDIT_ERROR — collecting command context: {exc}",
              file=sys.stderr)
        return EXIT_AUDIT_ERROR
    for f, text in readable:
        # An auditor-internal exception while SCANNING (e.g. a residual OSError
        # from path classification) is a TOOL failure — surface it as a named
        # AUDIT_ERROR with its own exit code; it must NEVER be reported as a
        # blindness violation (#480).
        try:
            findings += audit_text(text, dataset, allowed, str(f),
                                   uninspected=uninspected, coverage=coverage,
                                   command_context=context)
        except Exception as exc:  # noqa: BLE001
            print(f"blindness_audit: AUDIT_ERROR — internal failure while "
                  f"scanning {f}: {type(exc).__name__}: {exc}", file=sys.stderr)
            return EXIT_AUDIT_ERROR

    if a.json:
        Path(a.json).write_text(json.dumps(findings, indent=2) + "\n")
    if a.coverage_json:
        Path(a.coverage_json).write_text(json.dumps({
            "transcripts": len(files),
            "tool_calls": len(coverage),
            "inspected_tool_calls": sum(c["inspected"] for c in coverage),
            "uninspected_tool_calls": len(uninspected),
            "calls": coverage,
            "uninspected": uninspected,
        }, indent=2) + "\n")

    if uninspected:
        shapes = sorted({str(u.get("envelope_type")) for u in uninspected})
        print(f"blindness_audit: NOT MEASURED — {len(uninspected)} tool-call "
              f"envelope(s) carried no readable actionable payload, so those "
              f"commands were never inspected. Unread envelope shape(s): "
              f"{shapes}. This is an auditor COVERAGE gap, NOT a blindness "
              f"violation: the run is not blindness-verified and must not be "
              f"scored as canonical until the auditor can read these frames.",
              file=sys.stderr)
        for u in uninspected[:20]:
            print(f"  [uninspected-tool-call] {u['transcript']}:{u['line']} -> "
                  f"type={u.get('envelope_type')!r} "
                  f"tool={u.get('tool_name')!r} keys={u.get('keys')}",
                  file=sys.stderr)

    if findings:
        print(f"blindness_audit: FAIL — {len(findings)} violation(s) across "
              f"{len(files)} transcript(s) [allowed prompt globs: {allowed}]")
        for fd in findings:
            loc = f"{fd['transcript']}:{fd['line']}"
            what = fd.get("path", fd["class"])
            print(f"  [{fd['kind']}] {loc} -> {what}\n"
                  f"      {fd['class']}\n      | {fd['evidence']}")
        return EXIT_VIOLATION
    if uninspected:
        # Nothing PROVEN wrong, but the audit did not read everything the
        # agent ran — refusing to certify is the only honest verdict (#2205).
        return EXIT_AUDIT_ERROR
    print(f"blindness_audit: PASS — {len(files)} transcript(s) clean; "
          f"{sum(c['inspected'] for c in coverage)} tool-call(s) inspected "
          f"[allowed prompt globs: {allowed}]")
    return EXIT_CLEAN


if __name__ == "__main__":
    sys.exit(main())
