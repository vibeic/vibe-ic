#!/usr/bin/env python3
"""Prove stuck-at faults untestable with Yosys SAT on the full-scan cut netlist.

Each fault is one instance pin of the cut netlist (`fault cut` turns every
scan flop into a pseudo input and a pseudo output). The faulty copy rewires
that pin: an input pin is tied to the stuck value, an output pin is
disconnected and its net driven by the stuck value. `miter -equiv` compares
the good and faulty netlists over every primary and pseudo output with every
primary and pseudo input free, and `sat -tempinduct -prove trigger 0` is run
(unscanned flops keep their sequential behaviour). A proof means no input
sequence the scan test can apply makes the fault visible: PROVEN_UNTESTABLE.
A counterexample means the fault is testable and the model is a pattern for
it. Anything else is NOT_PROVEN. The proof of every fault is kept.

The cut removes the scan flops' clock, scan-enable and scan-in pins, so the
cut cannot see a fault whose effect reaches one of those pins in the uncut
netlist (clock tree, scan-enable and scan-in nets): a proof there is outside
the proof's domain and is reported NOT_PROVEN, never untestable. The cut must
also keep the reset as a normal input (`fault cut --reset <name>` bypasses it).
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

_STATEMENT_RE = re.compile(r"^\s*([A-Za-z_][\w$]*)\s+(\\\S+|[A-Za-z_][\w$]*)\s*\((.*?)\)\s*;", re.M | re.S)
_CONN_RE = re.compile(r"\.\s*(\\\S+|[A-Za-z_][\w$]*)\s*\(\s*([^()]*?)\s*\)")
_KEYWORDS = {"module", "input", "output", "inout", "wire", "assign", "reg"}


def compact(text):
    """The cut netlist without connection-less physical cells (fill, end caps)."""
    return re.sub(r"^\s*[A-Za-z_][\w$]*\s+(\\\S+|[A-Za-z_][\w$]*)\s*\(\s*\)\s*;\n?", "", text, flags=re.M)


def instances(text):
    found = {}
    for statement in _STATEMENT_RE.finditer(text):
        if statement[1] in _KEYWORDS:
            continue
        found[statement[2].lstrip("\\").strip()] = statement
    return found


def output_pins(liberty_paths):
    pins = {}
    for path in liberty_paths:
        cell = None
        for line in Path(path).read_text(errors="replace").splitlines():
            match = re.match(r'\s*cell\s*\(\s*"?([^")\s]+)"?\s*\)', line)
            if match:
                cell = match[1]
                continue
            match = re.match(r'\s*pin\s*\(\s*"?([^")\s]+)"?\s*\)', line)
            if match and cell:
                current = match[1]
                continue
            match = re.match(r"\s*direction\s*:\s*\"?(\w+)", line)
            if match and cell and match[1] in ("output", "inout"):
                pins.setdefault(cell, set()).add(current)
    return pins


def scan_pin_cone(netlist_text, dff_cells, outputs, removed_pins=("CLK", "SE", "SI")):
    """Nets of the uncut netlist whose value reaches a removed scan-flop pin."""
    drivers, loads = {}, {}
    for statement in instances(netlist_text).values():
        name, cell = statement[2].lstrip("\\").strip(), statement[1]
        conns = [(pin.lstrip("\\"), net) for pin, net in _CONN_RE.findall(statement[3])]
        outs = [net for pin, net in conns if pin in outputs.get(cell, ())]
        for pin, net in conns:
            if pin in outputs.get(cell, ()):
                continue
            loads.setdefault(net, []).append((name, cell, pin, outs))
    reach, seeds = set(), [net for net, items in loads.items()
                           if any(cell in dff_cells and pin in removed_pins for _, cell, pin, _ in items)]
    backward = {}
    for net, items in loads.items():
        for _, cell, pin, outs in items:
            if cell in dff_cells:
                continue
            for out in outs:
                backward.setdefault(out, set()).add(net)
    while seeds:
        net = seeds.pop()
        if net in reach:
            continue
        reach.add(net)
        seeds.extend(backward.get(net, ()))
    return reach


def faulty_netlist(text, top, statement, pin, value, outputs):
    cell, connections = statement[1], statement[3]
    found = [conn for conn in _CONN_RE.finditer(connections) if conn[1].lstrip("\\") == pin]
    if len(found) != 1:
        raise ValueError(f"pin {pin} is not connected exactly once")
    net = found[0][2]
    if pin in outputs.get(cell, ()):
        rewired = connections.replace(found[0][0], f".{found[0][1]}(__fault_float)")
        extra = f"wire __fault_float;\nassign {net} = 1'b{value};\n"
    else:
        rewired = connections.replace(found[0][0], f".{found[0][1]}(1'b{value})")
        extra = ""
    start, end = statement.span(3)
    body = text[:start] + rewired + text[end:]
    body = re.sub(r"\bmodule\s+" + re.escape(top) + r"\b", f"module {top}__fault", body, count=1)
    return body.replace("endmodule", extra + "endmodule", 1) if extra else body


def prove(work, top, liberty, good, fault_text, timeout, models=()):
    work.mkdir(parents=True, exist_ok=True)
    (work / "gate.v").write_text(fault_text)
    script = "\n".join([*(f"read_liberty -ignore_miss_func {path}" for path in liberty),
                        *(f"read_verilog -overwrite {path}" for path in models),
                        f"read_verilog {good}", f"read_verilog {work / 'gate.v'}",
                        "hierarchy -check", "flatten", "tribuf -logic -formal", "opt_clean",
                        f"miter -equiv -flatten -make_outputs -ignore_gold_x {top} {top}__fault miter",
                        "hierarchy -top miter", "sat -verify -tempinduct -prove trigger 0 -show-inputs"])
    (work / "proof.ys").write_text(script + "\n")
    try:
        process = subprocess.run(["yosys", "-q", "-l", str(work / "proof.log"), "-s", str(work / "proof.ys")],
                                 capture_output=True, text=True, timeout=timeout)
        code = process.returncode
    except subprocess.TimeoutExpired:
        return "NOT_PROVEN", "timeout"
    log = (work / "proof.log").read_text(errors="replace") if (work / "proof.log").is_file() else ""
    if code == 0 and re.search(r"SUCCESS!", log) and not re.search(r"FAIL!", log):
        return "PROVEN_UNTESTABLE", "SAT temporal induction proof: no model found"
    if re.search(r"FAIL!", log):
        return "TESTABLE", "SAT found a counterexample (a detecting input sequence)"
    tail = (process.stdout + process.stderr)[-300:]
    return "NOT_PROVEN", f"yosys exit {code}: {tail}"


def run(cut, top, liberty, faults, directory, *, jobs=1, timeout=600, netlist=None, dff_cells=(), models=()):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    text = compact(Path(cut).read_text())
    good = directory / "good.v"
    good.write_text(text)
    statements = instances(text)
    outputs = output_pins(liberty)
    cone = scan_pin_cone(Path(netlist).read_text(), set(dff_cells), outputs) if netlist else set()

    def one(item):
        number, fault = item
        site, polarity = fault.rsplit(" sa", 1)
        if "." not in site or site.rsplit(".", 1)[0] not in statements:
            return fault, "NOT_PROVEN", "site is not an instance pin of the cut netlist"
        instance, pin = site.rsplit(".", 1)
        try:
            faulty = faulty_netlist(text, top, statements[instance], pin, int(polarity), outputs)
        except ValueError as error:
            return fault, "NOT_PROVEN", str(error)
        verdict, detail = prove(directory / f"f{number:05d}", top, liberty, good, faulty, timeout, models)
        net = next((n for p_, n in _CONN_RE.findall(statements[instance][3]) if p_.lstrip("\\") == pin), None)
        if verdict == "PROVEN_UNTESTABLE" and net in cone:
            return fault, "NOT_PROVEN", ("outside the proof's domain: the net reaches a scan-flop clock, "
                                         "scan-enable or scan-in pin that the cut removes")
        return fault, verdict, detail

    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        results = list(pool.map(one, enumerate(faults)))
    report = {"tool": "Yosys SAT (miter -equiv, sat -tempinduct)", "cut_netlist": str(cut),
              "faults": [{"fault": fault, "verdict": verdict, "detail": detail,
                          "proof": str(directory / f"f{number:05d}" / "proof.log")}
                         for number, (fault, verdict, detail) in enumerate(results)]}
    for verdict in ("PROVEN_UNTESTABLE", "TESTABLE", "NOT_PROVEN"):
        report[verdict.lower()] = sum(1 for _, found, _ in results if found == verdict)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--cut", required=True)
    parser.add_argument("--top", required=True)
    parser.add_argument("--liberty", action="append", required=True)
    parser.add_argument("--faults", required=True, help="JSON list of 'instance.pin saV' faults")
    parser.add_argument("--directory", required=True)
    parser.add_argument("--json", required=True)
    parser.add_argument("--jobs", type=int, default=1)
    parser.add_argument("--netlist", help="uncut netlist, to find nets the cut cannot see")
    parser.add_argument("--dff", action="append", default=[], help="scan flop cell the cut removed")
    parser.add_argument("--model", action="append", default=[],
                        help="Verilog cell model that replaces a Liberty cell without a logic function")
    args = parser.parse_args(argv)
    report = run(args.cut, args.top, args.liberty, json.loads(Path(args.faults).read_text()),
                 args.directory, jobs=args.jobs, netlist=args.netlist, dff_cells=args.dff, models=args.model)
    Path(args.json).write_text(json.dumps(report, indent=1) + "\n")
    print({key: report[key] for key in ("proven_untestable", "testable", "not_proven")})
    return 0


if __name__ == "__main__":
    sys.exit(main())
