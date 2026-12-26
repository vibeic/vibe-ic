#!/usr/bin/env python3
"""reused_ip_erratum.py — apply a pinned upstream ERRATUM to the STAGED copy of
a reused IP, as a DISCLOSED deviation. Never a hand edit, never on the input.

ENFORCEMENT: producer. It changes the staged RTL copy only when a reviewed
erratum RECORD says so, and it writes the record of what it did. It never
returns a verdict about the design.

WHY THIS EXISTS — the measurement, not a theory.

MEASURED (lane isaprod, 2026-09-28, image vibeic-eda 0.3.84): a reused CPU IP
pinned at its release zeroes the read of the wrong register. The public
RISC-V architecture suite, judged word for word against the reference model,
matched on 9 of 40 programs with the pinned file and on 40 of 40 with the
one-line fix its upstream landed later; on a non-zero SRAM power-up the pinned
file hangs even the smallest self-checking program. The owner ruled (B): apply
the upstream fix as a DISCLOSED deviation and keep the unmodified result as
evidence.

A hand edit of the staged file would be the wrong mechanism three ways: it
cannot be reviewed as data, it silently diverges from the input, and nothing
proves the bytes are the upstream's. So the deviation is DATA — one JSON record
per erratum under `ip-catalog/**/errata/` — and this program is the only thing
that acts on it:

  * WHEN. A record applies only to a design whose `declaration.json`
    `ip_upstream` names the record's upstream AT the record's pinned commit.
    No design name, no IC class, no file-name guess.
  * WHAT. The staged file must hash to `sha256_before`. Anything else is
    REFUSED BY NAME — there is no fuzzy apply. The replacement bytes are
    FETCHED from the upstream at the fix commit (never retyped) and must hash
    to `sha256_after`, or they are refused too.
  * WHERE. Only the staged copy under `phase2/stage1/rtl/`. The input tree is
    read, never written.
  * DISCLOSED. The flow record (`reports/phase2/reused_ip_errata.json`), one
    `provenance.jsonl` line and the final summary each carry one line per
    applied erratum; the ISA producer keeps the unmodified-RTL result as its
    arm A.

Without a matching record nothing changes: the staged RTL is the supplied RTL.
The policy switch (`isa_suite_policy.json` `reused_ip_errata`) turns the
mechanism off for ruling A in one line.

chip-AGNOSTIC: sha256, a declared upstream pointer and a flat staging
directory. No IP, chip, vendor or PDK literal appears in the logic; the one IP
this was measured on appears only in its record.
"""
from __future__ import annotations

# --- sibling-import path (vibe-ic#2104) ------------------------------------
import os as _os                                                    # noqa: E402
import sys as _sys                                                  # noqa: E402

if _os.path.dirname(_os.path.abspath(__file__)) not in _sys.path:
    _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
# ---------------------------------------------------------------------------

import argparse
import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import _atomic_artefact as _aa

SCHEMA = "vibeic.reused_ip_erratum.v1"
RECORD_SCHEMA = "vibeic.reused_ip_errata_applied.v1"
PLUGIN_ROOT = Path(__file__).resolve().parents[1]
ERRATA_GLOB = "ip-catalog/**/errata/*.json"
POLICY_PATH = Path(__file__).resolve().parent / "isa_suite_policy.json"
FLOW_RECORD_REL = "reports/phase2/reused_ip_errata.json"
STAGED_RTL_REL = "phase2/stage1/rtl"

APPLIED = "APPLIED"
ALREADY_APPLIED = "ALREADY_APPLIED"
REFUSED = "REFUSED"
NOT_APPLIED = "NOT_APPLIED"
NOT_APPLICABLE = "NOT_APPLICABLE"

#: The fields a record must carry. A record missing any of them is refused as
#: a whole: an erratum whose before/after hashes are not both stated cannot be
#: applied without a fuzzy step.
REQUIRED = ("ip", "pinned_version", "upstream", "pinned_commit", "file",
            "sha256_before", "fix_commit", "fix_url", "sha256_after",
            "erratum", "reason", "owner_ruling")

#: A LOCAL correction (`kind: local_correction`): the upstream is unchanged, so
#: there is no fix commit to fetch. The record carries the exact replacements
#: (`edits`, each `before` occurring once) and states `upstream_unchanged`.
LOCAL = "local_correction"
REQUIRED_LOCAL = tuple(k for k in REQUIRED if k not in ("fix_commit", "fix_url")) + (
    "edits", "upstream_unchanged")

_SHA_RE = re.compile(r"^[0-9a-f]{64}$")
#: `<host/owner/repo>@<commit>` as a declaration's `ip_upstream` value spells
#: it; anything after the commit (a licence in parentheses) is ignored.
_UPSTREAM_RE = re.compile(r"(?P<repo>[\w.\-]+(?:/[\w.\-]+)+)@(?P<commit>[0-9a-f]{7,40})")

#: The fetch deadline, in seconds. A fetch of one source file is a network
#: round trip, not a long tool; a stalled socket is refused, never waited on.
FETCH_DEADLINE_S = 60


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def policy(path: Path = POLICY_PATH) -> Dict[str, Any]:
    try:
        doc = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def errata_enabled(pol: Optional[Dict[str, Any]] = None) -> Tuple[bool, str]:
    pol = policy() if pol is None else pol
    mode = pol.get("reused_ip_errata")
    if mode == "apply":
        return True, "policy reused_ip_errata=apply (ruling B)"
    if mode == "report_supplied":
        return False, "policy reused_ip_errata=report_supplied (ruling A)"
    return False, (f"policy reused_ip_errata={mode!r} is neither 'apply' nor "
                   f"'report_supplied' — no erratum applied")


def load_errata(root: Path = PLUGIN_ROOT) -> Tuple[List[Dict[str, Any]],
                                                   List[Dict[str, str]]]:
    """`(records, refusals)` over every erratum record the plugin ships."""
    records: List[Dict[str, Any]] = []
    refusals: List[Dict[str, str]] = []
    for p in sorted(Path(root).glob(ERRATA_GLOB)):
        try:
            doc = json.loads(p.read_text())
        except (OSError, ValueError) as exc:
            refusals.append({"record": str(p), "why": f"unreadable: {exc!r}"})
            continue
        if not isinstance(doc, dict) or doc.get("schema") != SCHEMA:
            refusals.append({"record": str(p), "why": "not a " + SCHEMA})
            continue
        missing = [k for k in (REQUIRED_LOCAL if doc.get("kind") == LOCAL else REQUIRED)
                   if not doc.get(k)]
        bad = [k for k in ("sha256_before", "sha256_after")
               if not _SHA_RE.match(str(doc.get(k, "")))]
        if missing or bad:
            refusals.append({"record": str(p),
                             "why": f"missing {missing} / malformed {bad}"})
            continue
        if doc.get("kind") == LOCAL:
            doc = dict(doc, fix_commit=f"local:{p.stem}", fix_url=None)
        records.append(dict(doc, _record_path=str(p)))
    return records, refusals


def _declaration(project: Path) -> Dict[str, Any]:
    try:
        obj = json.loads((Path(project) / "plugin_output"
                          / "declaration.json").read_text(errors="replace"))
    except (OSError, ValueError):
        return {}
    if not isinstance(obj, dict):
        return {}
    return obj.get("fields") if isinstance(obj.get("fields"), dict) else obj


def declared_upstreams(project: Path) -> List[Tuple[str, str]]:
    """`(repo, commit)` for every reused IP the design declares by pointer."""
    raw = _declaration(project).get("ip_upstream")
    values: List[str] = []
    if isinstance(raw, dict):
        values = [str(v) for v in raw.values()]
    elif isinstance(raw, list):
        values = [str(v) for v in raw]
    elif isinstance(raw, str):
        values = [raw]
    out = []
    for v in values:
        m = _UPSTREAM_RE.search(v)
        if m:
            out.append((m.group("repo").lower(), m.group("commit").lower()))
    return out


def _norm_repo(repo: str) -> str:
    r = repo.lower().strip()
    r = re.sub(r"^https?://", "", r)
    return r[:-4] if r.endswith(".git") else r


def record_applies(record: Dict[str, Any],
                   upstreams: List[Tuple[str, str]]) -> bool:
    """The design declares the record's upstream AT the record's pinned commit.
    A short declared commit matches as a prefix of the full pinned one."""
    want_repo = _norm_repo(record["upstream"])
    pin = str(record["pinned_commit"]).lower()
    return any(_norm_repo(repo) == want_repo and pin.startswith(commit)
               for repo, commit in upstreams)


def apply_edits(data: bytes, edits: List[Dict[str, str]]) -> bytes:
    """Exact replacements of a local correction; each `before` must occur once."""
    text = data.decode("utf-8")
    for edit in edits:
        if text.count(edit["before"]) != 1:
            raise ValueError(f"edit anchor occurs {text.count(edit['before'])} times")
        text = text.replace(edit["before"], edit["after"])
    return text.encode("utf-8")


def default_fetch(url: str) -> bytes:
    if _os.environ.get("VIBEIC_ALLOW_INPUT_DOWNLOADS") != "1":
        raise OSError("Input downloads disabled. Supply local data or explicitly enable VIBEIC_ALLOW_INPUT_DOWNLOADS=1.")
    import urllib.request
    with urllib.request.urlopen(url, timeout=FETCH_DEADLINE_S) as r:  # noqa: S310
        return r.read()


def _input_original(project: Path, basename: str) -> Optional[Path]:
    """The design-INPUT file the staged copy came from (read only)."""
    root = Path(project) / "input"
    if not root.is_dir():
        return None
    hits = sorted(p for p in root.rglob(basename) if p.is_file())
    return hits[0] if len(hits) == 1 else None


def disclosure_line(record: Dict[str, Any],
                    unmodified_result: Optional[str] = None) -> str:
    """The one line every downstream record carries for an applied erratum."""
    evidence = (f"unmodified-RTL ISA result {unmodified_result} retained as "
                f"evidence" if unmodified_result else
                "unmodified-RTL result retained as evidence (ISA producer "
                "arm A)")
    if str(record.get("fix_commit", "")).startswith("local:"):
        return (f"deviation from {record['ip']} {record['pinned_version']}: "
                f"local correction {record['erratum']} applied to "
                f"{Path(str(record['file'])).name}; upstream unchanged")
    return (f"deviation from {record['ip']} {record['pinned_version']}: "
            f"upstream {str(record['fix_commit'])[:10]} applied (erratum "
            f"{record['erratum']}); {evidence}")


def apply_errata(project: Path, rtl_dir: Optional[Path] = None, *,
                 fetch: Optional[Callable[[str], bytes]] = None,
                 root: Path = PLUGIN_ROOT,
                 pol: Optional[Dict[str, Any]] = None,
                 write_record: bool = True) -> Dict[str, Any]:
    """Apply every erratum whose record binds this design to its staged RTL.

    Returns the flow record (also written to `FLOW_RECORD_REL` when anything
    was considered). Each row's `status` is one of APPLIED, ALREADY_APPLIED,
    REFUSED (named), NOT_APPLIED (the fix could not be fetched — the staged
    file is left as supplied and the row says so) or NOT_APPLICABLE."""
    project = Path(project)
    rtl_dir = Path(rtl_dir) if rtl_dir is not None else project / STAGED_RTL_REL
    fetch = fetch or default_fetch
    enabled, why = errata_enabled(pol)
    doc: Dict[str, Any] = {"schema": RECORD_SCHEMA, "policy": why,
                           "rows": [], "record_refusals": [],
                           "disclosures": []}
    records, refusals = load_errata(root)
    doc["record_refusals"] = refusals
    upstreams = declared_upstreams(project)
    for rec in records:
        base = Path(rec["file"]).name
        staged = rtl_dir / base
        local = rec.get("kind") == LOCAL
        # A local correction binds by the staged bytes alone (sha256_before or
        # its own after-image); there is no upstream pointer to declare.
        if local:
            if not staged.is_file() or sha256_bytes(staged.read_bytes()) not in (
                    rec["sha256_before"], rec["sha256_after"]):
                continue
        elif not record_applies(rec, upstreams):
            continue
        src = _input_original(project, base)
        row: Dict[str, Any] = {
            "ip": rec["ip"], "pinned_version": rec["pinned_version"],
            "upstream": rec["upstream"], "pinned_commit": rec["pinned_commit"],
            "file": rec["file"], "staged_file": str(staged),
            "input_file": str(src) if src else None,
            "sha256_before": rec["sha256_before"],
            "sha256_after": rec["sha256_after"],
            "fix_commit": rec["fix_commit"], "fix_url": rec["fix_url"],
            "erratum": rec["erratum"], "reason": rec["reason"],
            "owner_ruling": rec["owner_ruling"],
            "record": rec["_record_path"],
        }
        if not enabled:
            row.update(status=NOT_APPLIED, why=why)
            doc["rows"].append(row)
            continue
        if not staged.is_file():
            row.update(status=NOT_APPLICABLE,
                       why=f"{base} is not staged under {rtl_dir}")
            doc["rows"].append(row)
            continue
        current = sha256_bytes(staged.read_bytes())
        row["sha256_staged_found"] = current
        if current == rec["sha256_after"]:
            row.update(status=ALREADY_APPLIED,
                       why="staged file already hashes to sha256_after")
        elif current != rec["sha256_before"]:
            row.update(status=REFUSED, why=(
                f"REFUSED: staged {base} hashes to {current}, but erratum "
                f"{Path(rec['_record_path']).name} is stated against "
                f"{rec['sha256_before']} — no fuzzy apply"))
        elif local:
            try:
                fixed = apply_edits(staged.read_bytes(), rec["edits"])
            except (ValueError, KeyError, TypeError) as exc:
                fixed = None
                row.update(status=REFUSED, why=f"REFUSED: local edits do not apply: {exc}")
            if fixed is not None and sha256_bytes(fixed) != rec["sha256_after"]:
                row.update(status=REFUSED, why=(
                    f"REFUSED: the edited file hashes to {sha256_bytes(fixed)}, "
                    f"not the record's sha256_after {rec['sha256_after']}"))
            elif fixed is not None:
                _aa.write_bytes(staged, fixed)
                row.update(status=APPLIED,
                           why="local correction applied by its exact edits "
                               "(sha256 verified before and after); upstream unchanged")
        else:
            try:
                fixed = fetch(rec["fix_url"])
            except Exception as exc:  # noqa: BLE001 — every fetch failure
                row.update(status=NOT_APPLIED, why=(
                    f"could not fetch {rec['fix_url']}: {exc!r} — the staged "
                    f"file is the supplied one, unchanged"))
                fixed = None
            if fixed is not None:
                got = sha256_bytes(fixed)
                if got != rec["sha256_after"]:
                    row.update(status=REFUSED, why=(
                        f"REFUSED: the fetched fix hashes to {got}, not the "
                        f"record's sha256_after {rec['sha256_after']}"))
                else:
                    _aa.write_bytes(staged, fixed)
                    row.update(status=APPLIED,
                               why="staged copy replaced with the upstream "
                                   "file at the fix commit (sha256 verified "
                                   "before and after)")
        if row["status"] in (APPLIED, ALREADY_APPLIED):
            row["disclosure"] = disclosure_line(rec)
            doc["disclosures"].append(row["disclosure"])
        doc["rows"].append(row)
    if write_record and (doc["rows"] or refusals):
        _aa.write_json(project / FLOW_RECORD_REL, doc)
        if doc["disclosures"] or any(r["status"] == REFUSED
                                     for r in doc["rows"]):
            _append_provenance(project, doc)
    return doc


def _append_provenance(project: Path, doc: Dict[str, Any]) -> None:
    """One provenance.jsonl line per considered erratum (append-only log)."""
    prov = Path(project) / "provenance.jsonl"
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    lines = []
    for row in doc["rows"]:
        if row["status"] not in (APPLIED, ALREADY_APPLIED, REFUSED):
            continue
        lines.append(json.dumps({
            "record": "deviation", "produced_by": "reused_ip_erratum",
            "status": row["status"], "file": row["staged_file"],
            "sha256_before": row["sha256_before"],
            "sha256_after": row["sha256_after"],
            "fix_commit": row["fix_commit"],
            "disclosure": row.get("disclosure") or row.get("why"),
            "timestamp": stamp}, sort_keys=True))
    if lines:
        with prov.open("a") as fh:  # append-only log, not a declared report
            fh.write("\n".join(lines) + "\n")


def read_flow_record(project: Path) -> Dict[str, Any]:
    try:
        doc = json.loads((Path(project) / FLOW_RECORD_REL).read_text())
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


#: Where a catalog pull records the upstream fixes it staged (`ip_catalog_pull`
#: writes it beside the staged RTL, `source_pins[].errata_applied[]`).
SOURCE_MANIFEST_NAME = "SOURCE_MANIFEST.json"


def _staged_hashes(rtl_dir: Path) -> Dict[str, List[str]]:
    """sha256 -> the staged HDL file names holding those bytes."""
    out: Dict[str, List[str]] = {}
    if not Path(rtl_dir).is_dir():
        return out
    for p in sorted(Path(rtl_dir).iterdir()):
        if p.is_file() and p.suffix in (".v", ".sv"):
            try:
                out.setdefault(sha256_bytes(p.read_bytes()), []).append(p.name)
            except OSError:
                continue
    return out


def staged_deviations(project: Path, rtl_dir: Optional[Path] = None, *,
                      root: Path = PLUGIN_ROOT) -> List[Dict[str, Any]]:
    """Every STAGED RTL file whose bytes ARE a known upstream fix's after-image,
    whichever staging path put them there (owner ruling 2B, 2026-09-28: an
    applied upstream fix is a DISCLOSED deviation).

    WHY BY BYTES. `apply_errata` records what IT applied, and only for a design
    that declares `ip_upstream`. A catalog pull (`ip_catalog_pull`) stages the
    same upstream fixes on its own and records them in the staged
    `SOURCE_MANIFEST.json` instead -- so a disclosure keyed on the staging path
    went silent exactly where the fix was in the silicon (review wave 58). The
    staged bytes are what was verified and what ships; a staged file whose
    sha256 equals a fix's after-hash IS the deviation, however it got there.

    Known after-images: every shipped erratum record (`sha256_after`) and every
    `errata_applied[].after_sha256` of the staged SOURCE_MANIFEST. One row per
    (staged file, fix commit). chip-AGNOSTIC: hashes and two declared records.
    """
    project = Path(project)
    rtl_dir = Path(rtl_dir) if rtl_dir is not None else project / STAGED_RTL_REL
    staged = _staged_hashes(rtl_dir)
    if not staged:
        return []
    known: List[Dict[str, Any]] = []
    records, _refusals = load_errata(root)
    for rec in records:
        known.append({
            "after": str(rec["sha256_after"]).lower(),
            "before": str(rec["sha256_before"]).lower(),
            "ip": rec["ip"], "version": rec["pinned_version"],
            "commit": str(rec["fix_commit"]),
            "what": f"erratum {rec['erratum']}",
            "source": f"erratum record {Path(rec['_record_path']).name}"})
    try:
        manifest = json.loads((rtl_dir / SOURCE_MANIFEST_NAME).read_text())
    except (OSError, ValueError):
        manifest = {}
    pins = manifest.get("source_pins") if isinstance(manifest, dict) else None
    for pin in pins if isinstance(pins, list) else []:
        if not isinstance(pin, dict):
            continue
        for e in pin.get("errata_applied") or []:
            if not isinstance(e, dict):
                continue
            after = str(e.get("after_sha256") or "").lower()
            commit = str(e.get("upstream_commit") or "")
            if not _SHA_RE.match(after) or not commit:
                continue
            known.append({
                "after": after,
                "before": str(e.get("before_sha256") or "").lower(),
                "ip": pin.get("ip_name") or pin.get("ip") or "reused IP",
                "version": pin.get("version") or "unversioned",
                "commit": commit,
                "what": str(e.get("disclosure") or "upstream fix"),
                "source": f"{rtl_dir.name}/{SOURCE_MANIFEST_NAME}"})
    out: List[Dict[str, Any]] = []
    seen = set()
    for k in known:
        for name in staged.get(k["after"], []):
            key = (name, k["commit"][:10])
            if key in seen:
                continue
            seen.add(key)
            origin = ("local correction (upstream unchanged)" if k["commit"].startswith("local:")
                      else f"upstream {k['commit'][:10]}")
            out.append(dict(k, file=name, line=(
                f"deviation from {k['ip']} {k['version']}: {origin} "
                f"applied to staged {name} ({k['what']}); "
                f"its bytes (sha256 {k['after'][:12]}) are the fix's "
                f"after-image per {k['source']}")))
    return out


def deviation_disclosures(project: Path, rtl_dir: Optional[Path] = None, *,
                          unmodified: Optional[str] = None,
                          root: Path = PLUGIN_ROOT) -> List[str]:
    """THE one disclosure list -- the ISA receipt, the credit sentence, the
    staging note and the card all read this, so they cannot disagree.

    Each APPLIED / ALREADY_APPLIED row of this flow's erratum record (with or
    without an input original to build arm A from), then every staged-bytes
    deviation (`staged_deviations`) no such row already names."""
    project = Path(project)
    lines: List[str] = []
    named = set()
    for row in read_flow_record(project).get("rows") or []:
        if row.get("status") not in (APPLIED, ALREADY_APPLIED):
            continue
        lines.append(disclosure_line(row, unmodified))
        named.add((Path(str(row.get("staged_file") or row.get("file") or ""))
                   .name, str(row.get("fix_commit") or "")[:10]))
    for dev in staged_deviations(project, rtl_dir, root=root):
        if (dev["file"], dev["commit"][:10]) not in named:
            lines.append(dev["line"])
    return lines


def disclosure_lines(project: Path) -> List[str]:
    """The final-summary lines: every disclosed deviation
    (`deviation_disclosures`), with the unmodified-RTL ISA result filled in
    from the ISA producer's receipt when it exists, then each REFUSED erratum."""
    unmodified = None
    try:
        import isa_suite_producer as _isa
        unmodified = _isa.unmodified_arm_summary(project)
    except Exception:  # noqa: BLE001 — the line is still disclosed without it
        unmodified = None
    out = deviation_disclosures(project, unmodified=unmodified)
    for row in read_flow_record(project).get("rows") or []:
        if row.get("status") == REFUSED:
            out.append(f"erratum REFUSED for {row.get('ip')} "
                       f"{row.get('pinned_version')}: {row.get('why')}")
    return out


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("project", type=Path)
    ap.add_argument("--rtl-dir", type=Path, default=None)
    ns = ap.parse_args(argv)
    doc = apply_errata(ns.project.resolve(), ns.rtl_dir)
    for row in doc["rows"]:
        print(f"[{row['status']}] {row['ip']} {row['pinned_version']} "
              f"{row['file']}: {row.get('why')}")
    for line in doc["disclosures"]:
        print(f"DISCLOSED {line}")
    if not doc["rows"]:
        print("[NOT_APPLICABLE] no erratum record binds this design's "
              "declared reused IP")
    return 1 if any(r["status"] == REFUSED for r in doc["rows"]) else 0


if __name__ == "__main__":
    raise SystemExit(main())
