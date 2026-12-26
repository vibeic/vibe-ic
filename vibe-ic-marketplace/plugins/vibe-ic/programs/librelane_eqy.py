#!/usr/bin/env python3
"""EQY native script generation and partition report reader."""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lec_observable_cone import observable_matchpoint_names

_EQY_STATUSES = ("PASS", "FAIL", "UNKNOWN", "ERROR", "TIMEOUT")


def write_json(path, document):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(document, indent=2) + "\n")


def indexed_fsm_words(encoding, top):
    """Use validated indexed names literally, only in the flattened synthesis scope."""
    words = [line.split() for line in Path(encoding).read_text().splitlines()
             if line.split()[:1] == [".fsm"]]
    if any(module != top for _, module, _ in words):
        return None
    return sorted(name.removeprefix("\\") for _, _, name in words)


def eqy_script(top: str, rtl: list[Path], netlist: Path, liberty: str,
               *, synthesis: Optional[dict] = None, views: Optional[Path] = None,
               liberty_files: Optional[list[Path]] = None,
               model_verilog: Optional[list[Path]] = None,
               timeout: Optional[int] = None, parameters=None,
               encoding: Optional[str] = None) -> str:
    from flow_config import native_parameters, parameter_args
    parameters = native_parameters(synthesis or {}) if parameters is None else parameters
    from lec_run import (fsm_encfile_beside_netlist, fsm_signal_names,
                         _equiv_splitnets)
    encoding = encoding or fsm_encfile_beside_netlist(str(netlist))
    states = fsm_signal_names(encoding)
    # Without an encoding map, compare FSM behavior rather than raw state codes.
    gold_prep = ([f"hierarchy -top {top}", "proc", "opt -nosdff -nodffe", "fsm"]
                 if states else [])
    # Indexed scopes cannot select Gold recoding. Keep those state words
    # intact while recovering per-bit matches on unrelated scalarized buses.
    words = fsm_signal_names(encoding, indexed_suffixes=True) if encoding and states is None else states
    split = ("splitnets" if states else
             _equiv_splitnets(encoding, words).replace("splitnets -ports", "splitnets", 1))
    recoded_only = []
    if words and not states:
        # Synthesis reports every state word it recoded. Any other word kept its RTL codes (a preserved
        # sparse state register), so it stays a match point instead of opening its cone to every reader.
        scoped = indexed_fsm_words(encoding, top)
        if scoped:
            # Yosys selections are globs. Match a literal opening bracket, not a character class.
            recoded_only = ["setattr -unset fsm_encoding w:*" + "".join(
                f" {top}/w:{name.replace('[', '[[]')} %d" for name in scoped)]
        # rename -hide preserves the detection attribute but loses the reported name.
        split = split.replace("w:*", "w:* a:fsm_encoding=auto %d", 1)
    rtl = [*rtl, *(model_verilog or [])]
    if synthesis is not None:
        from rtl_transitive_cone import topological_package_first
        from _rtl_include_hub import macro_headers_first
        rtl = macro_headers_first(topological_package_first(rtl))
    gold = " ".join(str(p) for p in rtl)
    read = f"read_verilog -formal -sv {gold}"
    if synthesis is not None:
        defines = " ".join('-D' + str(d) for d in synthesis.get('VERILOG_DEFINES') or [])
        includes = " ".join('-I ' + str(p) for p in sorted({p.parent for p in rtl}))
        frontend = (f"read_slang --single-unit --top {top}"
                    if synthesis.get('USE_SLANG') else 'read_verilog -sv')
        if synthesis.get('USE_SLANG'):
            frontend += " " + " ".join(parameter_args(parameters, "slang"))
        read = f"{frontend} {defines} {includes} {gold}"
    if parameters and not (synthesis or {}).get("USE_SLANG"):
        read += "\n" + f"hierarchy -top {top} " + " ".join(parameter_args(parameters, "yosys"))
    libraries = [f"read_liberty -ignore_miss_func {liberty}"] if liberty_files is None else [
        f"read_liberty -ignore_miss_func{' -nooverwrite' if model_verilog else ''} {path}"
        for path in liberty_files]
    gate_models = []
    if model_verilog:
        defines = " ".join('-D' + str(d) for d in (synthesis or {}).get('VERILOG_DEFINES') or [])
        includes = " ".join('-I ' + str(p) for p in sorted({p.parent for p in model_verilog}))
        gate_models = [f"read_verilog -formal -sv -overwrite {defines} {includes} "
                       + " ".join(map(str, model_verilog))]
    budget = [f"timeout {timeout}"] if timeout is not None else []
    gold_reads = ([*libraries, read] if (synthesis or {}).get("USE_SLANG")
                  else [read, *(libraries if synthesis is not None else [])])
    return "\n".join([
        "[gold]", *gold_reads, *gold_prep, "",
        "[gate]", *libraries, *gate_models,
        f"read_verilog -formal -sv -icells {netlist}", "",
        "[script]", f"hierarchy -top {top}", "proc",
        *(["[gold]", *(["flatten"] if recoded_only else []), "opt -nosdff -nodffe", "fsm_detect", *recoded_only,
            "rename -hide a:fsm_encoding=auto", "[script]"]
          if synthesis is not None and not states else []),
        f"prep -top {top} -flatten",
        "memory", *(["[gold]", f"write_json {views}/gold.before-normalization.json",
                      "[gate]", f"write_json {views}/gate.before-normalization.json", "[script]"]
                    if views is not None else []),
        "async2sync", "setundef -init -zero", split.rstrip(),
        observable_matchpoint_names(top).rstrip(), "simplemap t:$not t:$mux", "",
        "[match *]", "gold-nomatch /^_[0-9]+_$/",
        "gate-nomatch /^_[0-9]+_$/", "",
        "[strategy sat]", "use sat", "depth 5", *budget, "",
        "[strategy pdr]", "use sby", "engine abc pdr -rfi", "option aigsmt bitwuzla", *budget, "",
        "[strategy bitwuzla]", "use sby", "depth 2", "engine smtbmc bitwuzla", *budget, ""])


def partition_status(scratch: Path) -> Optional[dict[str, dict[str, str]]]:
    """{partition: {strategy: status}} from EQY's status files; None if absent."""
    root = scratch / "strategies"
    if not root.is_dir():
        return None
    found: dict[str, dict[str, str]] = {}
    for status in sorted(root.glob("*/*/status")):
        words = status.read_text(errors="replace").split()
        word = words[0] if words else ""
        found.setdefault(status.parent.parent.name, {})[status.parent.name] = (
            word if word in _EQY_STATUSES else "UNREADABLE")
    return found


def failed_partition_merges(scratch: Path) -> str:
    """Native merge rules for failed partitions and their direct input producers."""
    statuses = partition_status(scratch) or {}
    failed = {name for name, strategies in statuses.items() if "FAIL" in strategies.values()}
    if not failed:
        return ""
    listing = scratch / "partition.list"
    if not listing.is_file():
        return ""

    def unique_fields(pairs):
        fields = dict(pairs)
        if len(fields) != len(pairs):
            raise ValueError("Duplicate EQY partition metadata field")
        return fields

    try:
        listing_text = listing.read_text()
        if not listing_text.endswith("\n"):
            return ""
        modules = {}
        for line in listing_text.splitlines():
            head, separator, outputs = line.partition(" :")
            fields = head.split()
            if not separator or not outputs.strip() or len(fields) < 2 or fields[1] in modules:
                return ""
            modules[fields[1]] = fields[0]
        partitions = {}
        for path in sorted((scratch / "partitions").glob("*.json")):
            part = json.loads(path.read_text(), object_pairs_hook=unique_fields)["partition"]
            if part["name"] != path.stem or not part["outbits"]:
                return ""
            for ports in (part["inbits"], part["outbits"]):
                if not isinstance(ports, dict) or any(
                    not isinstance(bits, list) or not bits
                    or any(type(bit) is not int or bit < 0 for bit in bits)
                    or len(bits) != len(set(bits))
                    for bits in ports.values()
                ):
                    return ""
            partitions[path.stem] = part
    except (OSError, ValueError, KeyError, TypeError):
        return ""
    if partitions.keys() != modules.keys():
        # The observed disproof remains authoritative when no merge can be derived.
        return ""
    producers = {}
    for name, part in partitions.items():
        for wire, bits in part["outbits"].items():
            for bit in bits:
                producers.setdefault((modules[name], wire, bit), set()).add(name)
    rules = {}
    exact = lambda name: "/^" + re.escape(name).replace("/", r"\x2f") + "$/"
    for name in sorted(failed & partitions.keys()):
        part = partitions[name]
        module = modules[name]
        upstream = {producer for wire, bits in part["inbits"].items() for bit in bits
                    for producer in producers.get((module, wire, bit), ())} - {name}
        for producer in sorted(upstream):
            consumer_wire = min(part["outbits"])
            producer_wire = min(partitions[producer]["outbits"])
            rules.setdefault(module, set()).add(f"merge {exact(consumer_wire)} {exact(producer_wire)}")
    return "".join("\n[partition " + exact(module) + "]\n" + "\n".join(sorted(lines)) + "\n"
                   for module, lines in sorted(rules.items()))


def xbit_partitions(scratch: Path) -> Optional[list[str]]:
    """Partitions EQY tags `xbits` in partition.list; None if it was not written.

    Such a partition compares signals that are x on the gold side, and EQY's
    miter treats gold x as don't-care — its PASS says nothing (measured: a buf
    in place of an inv behind a resetless flop is `DONE (PASS)`).
    """
    listing = scratch / "partition.list"
    if not listing.is_file():
        return None
    found = []
    for line in listing.read_text(errors="replace").splitlines():
        head, _, _ = line.partition(":")
        words = head.split()
        if len(words) >= 2 and "xbits" in words[2:]:
            found.append(words[1])
    return found


def judge_eqy(folder: Path, output: Path) -> dict:
    scratch = folder / "scratch"
    parts = partition_status(scratch)
    xbits = xbit_partitions(scratch) or []
    listing = scratch / "partition.list"
    lines = listing.read_text(errors="replace").splitlines() if listing.is_file() else []
    heads = [line.partition(":")[0].split() for line in lines if line.strip()]
    declared = [head[1] for head in heads if len(head) >= 2]
    complete = (bool(declared) and len(declared) == len(heads)
                and len(declared) == len(set(declared)) and set(declared) == set(parts or {}))
    proven, failed, unknown = [], [], []
    for name, strategies in (parts or {}).items():
        words = set(strategies.values())
        if "FAIL" in words:
            failed.append(name)
        elif "PASS" in words:
            proven.append(name)
        else:
            unknown.append(name)
    if not parts:
        verdict, why = "NOT_MEASURED", "EQY wrote no partition status (read/partition stage failed)"
    elif failed:
        verdict, why = "FAIL", f"{len(failed)} partition(s) not equivalent: {', '.join(failed[:5])}"
    elif not complete:
        verdict, why = "NOT_MEASURED", "EQY partition declaration/status population is missing or incomplete"
    elif unknown:
        verdict, why = "INCONCLUSIVE", f"{len(unknown)} partition(s) undecided: {', '.join(unknown[:5])}"
    elif xbits:
        verdict, why = "INCONCLUSIVE", (f"EQY_XBITS_VACUOUS: {len(xbits)} partition(s) compare "
                                        f"gold x as don't-care: {', '.join(xbits[:5])}")
    else:
        verdict, why = "PASS", f"all {len(proven)} partition(s) proven"
    report = {"program": "librelane_eqy", "engine": "eqy (LibreLane Yosys.EQY)",
              "verdict": verdict, "explanation": why,
              "compared_points": len(parts or {}), "proven_points": len(proven),
              "non_equivalent_points": failed, "unproven_points": unknown,
              "xbits_partitions": xbits, "partitions": parts, "source": str(folder)}
    write_json(output, report)
    return report


def combine(lec: dict, eqy: dict) -> dict:
    """Keep the conclusive arm. A counterexample in either arm is never outvoted."""
    a = str(lec.get("verdict") or "NOT_MEASURED").upper()
    b = str(eqy.get("verdict") or "NOT_MEASURED").upper()
    if {a, b} == {"PASS", "FAIL"}:
        return {"verdict": "FAIL", "reason": "LEC_ARMS_DISAGREE",
                "detail": f"lec_run={a}, eqy={b}: one arm proves, the other finds a "
                          "counterexample — stop and investigate", "arms": {"lec_run": a, "eqy": b}}
    if "FAIL" in (a, b):
        return {"verdict": "FAIL", "reason": "NOT_EQUIVALENT",
                "selected": "lec_run" if a == "FAIL" else "eqy", "arms": {"lec_run": a, "eqy": b}}
    if a == "PASS":
        return {"verdict": "PASS", "selected": "lec_run",
                "corroborated_by_eqy": b == "PASS", "arms": {"lec_run": a, "eqy": b}}
    if b == "PASS":
        # Arm A undecided (budget, SKIPPED-CONDITION, abort) and did not
        # disprove; EQY proved every partition.
        return {"verdict": "PASS", "selected": "eqy", "arms": {"lec_run": a, "eqy": b}}
    return {"verdict": "INCONCLUSIVE", "reason": "NO_CONCLUSIVE_ARM",
            "arms": {"lec_run": a, "eqy": b}}


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("folder", type=Path, help="Yosys.EQY step directory")
    parser.add_argument("--json", type=Path, required=True)
    args = parser.parse_args(argv)
    report = judge_eqy(args.folder, args.json)
    print(f"[{report['verdict']}] {report['explanation']}")
    return {"PASS": 0, "FAIL": 1}.get(report["verdict"], 2)


if __name__ == "__main__":
    sys.exit(main())
