#!/usr/bin/env python3
"""Sequential untestability proof of single stuck-at faults for a test set without scan.

A functional (no-scan) production test can only drive the chip pins and observe
them. A fault is untestable by ANY such test when no input sequence that starts
the way the test set starts can make an observed output of the faulty chip
differ from the fault-free chip. That is a sequential equivalence question, and
this program asks a model checker, never a heuristic:

  * MITER. The final netlist twice -- fault-free and with the one fault -- built
    from the cells' own Liberty functions (Yosys `read_liberty`), the same chip
    inputs into both, every output Yosys elaborates on the top module compared
    (a difference from the netlist reader's ports refuses the run). In the
    first clock cycle each input that reaches an asynchronous set/reset pin is
    held at the value the test set drives there at its first rising clock edge
    (the test's own reset sequence, read from the expanded pattern set, never
    assumed); after that every input is free. That first cycle is checked
    exactly by a one-frame BMC from an arbitrary power-up state; the state it
    reaches (Yosys `sim` from all-unknown, other inputs unknown) is the initial
    state of the proof, and what it leaves unknown stays a free initial value.
    A disabled tri-state driver is a free value each cycle.
  * ENGINE. ABC `dprove` (signal correspondence, retiming, fraiging, BMC,
    interpolation and PDR, on ABC's own engine schedule) on the AIGER miter.
    A fault is untestable only when ABC reports the miter output can never be
    1 ("Property proved" / "Networks are equivalent"). A counterexample means
    testable; anything else -- undecided, a tool error, an unreadable
    transcript -- leaves the fault unclassified. No time limit is set here.
  * GUARDS. Refused for the whole netlist (nothing classified) when it has more
    than one clock net into its flip-flops, a negative-edge flip-flop, a latch,
    an undriven wire, a cell Yosys cannot model, or when the test set does not
    drive every asynchronous-control input to 0/1 at its first clock edge.
    Each run includes control faults the simulator DETECTED: each must get a
    counterexample from dprove itself (not the first-cycle check), otherwise no
    proof of the run is used.

Usage: sequential_untestable_proof.py --netlist N --top T --liberty L [--liberty L2]
       --program expanded.json --clock clk --fault 'inst.PIN sa1' ... [--json OUT]
"""
import argparse
import json
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

PROVED_RE = re.compile(r"Property proved|Networks are equivalent")
CEX_RE = re.compile(r"was asserted in frame|Networks are NOT EQUIVALENT|Output \d+ of miter .* was asserted")


# A tri-state driver (a pad output) is modelled as its data while enabled and as a free
# value per cycle while disabled: an enable difference between the copies can then
# only produce a counterexample, never a proof.
TBUF_MAP = """module \\$_TBUF_
  wire input 1 \\A
  wire input 2 \\E
  wire output 3 \\Y
  wire \\free
  cell $anyseq $free
    parameter \\WIDTH 1
    connect \\Y \\free
  end
  cell $_MUX_ $sel
    connect \\A \\free
    connect \\B \\A
    connect \\S \\E
    connect \\Y \\Y
  end
end
"""


def first_edge_values(program, clock, ports):
    """{port: 0/1} the test set drives at its first rising edge of `clock`."""
    cycle = program["cycles"][0]
    pins = {json.loads(pin["name"]): pin["events"] for pin in cycle.get("pins", [])}
    ps = lambda t: int(str(t).rstrip("ps"))
    rise = next((ps(e["time"]) for e in pins.get(clock, []) if e["event"] == "U"), None)
    if rise is None:
        raise ValueError(f"The test set never raises {clock} in its first cycle")
    values = {}
    for port in ports:
        events = [e for e in pins.get(port, []) if ps(e["time"]) <= rise]
        last = events[-1]["event"] if events else None
        if last not in ("D", "U"):
            raise ValueError(f"The test set does not drive {port} to 0/1 at its first {clock} rise")
        values[port] = 1 if last == "U" else 0
    return values


def _inject(text, top, fault, outputs_of):
    """The faulty netlist text, or None when the fault is on a top port (applied in the miter)."""
    site, value = fault.rsplit(" sa", 1)
    if "." not in site:
        return None
    instance, pin = site.rsplit(".", 1)
    name = re.escape("\\" + instance + " ") if not re.fullmatch(r"[A-Za-z_][\w$]*", instance) else re.escape(instance) + r"\b"
    match = re.search(r"(?<=\s)" + name + r"\s*\((.*?)\);", text, re.S)
    if not match:
        raise ValueError(f"Instance of {fault} not found")
    cell = re.search(r"(\S+)\s+$", text[:match.start()]).group(1)
    body = match.group(1)
    connection = re.search(r"\.\\?" + re.escape(pin) + r"\s*\(([^()]*)\)", body)
    if not connection:
        raise ValueError(f"Pin of {fault} not found")
    if pin in outputs_of.get(cell, ()):
        stem = "__fault_stem_dangling"
        new_body = body[:connection.start(1)] + stem + body[connection.end(1):]
        net = connection.group(1).strip()
        extra = f"wire {stem};\nassign {net + ' ' if net.startswith(chr(92)) else net} = 1'b{value};\n"
    else:
        new_body = body[:connection.start(1)] + f"1'b{value}" + body[connection.end(1):]
        extra = ""
    faulty = text[:match.start(1)] + new_body + text[match.end(1):]
    end = re.search(r"\bmodule\s+" + re.escape(top) + r"\b.*?\bendmodule\b", faulty, re.S)
    faulty = faulty[:end.end() - len("endmodule")] + extra + "endmodule" + faulty[end.end():]
    return re.sub(r"\bmodule\s+" + re.escape(top) + r"\b", f"module {top}__faulty", faulty, count=1)


def _width(decl):
    """(bits, low) of a `[l:r]` declaration, (1, None) for a scalar."""
    if not decl:
        return 1, None
    left, right = (int(x) for x in decl.strip("[]").split(":"))
    return abs(left - right) + 1, min(left, right)


def _forced(expr, decl, site, value):
    """`expr` with the stuck bit (or the whole scalar) of `site` held at `value`."""
    bits, low = _width(decl)
    match = re.search(r"\[(\d+)\]$", site)
    if low is None:
        return f"1'b{value}"
    mask = 1 << (int(match.group(1)) - low)
    return f"(({expr} & ~{bits}'d{mask}) | {bits}'d{mask if value == '1' else 0})"


def miter_source(top, inputs, outputs, held, fault, clock):
    """Miter of `top` and its faulty copy. `inputs`/`outputs` [(name, decl)]; `held` {input: value}:
    driven in the first clock cycle only. A top-port fault is applied here, on the faulty side."""
    site, value = fault.rsplit(" sa", 1)
    port = re.sub(r"\[\d+\]$", "", site) if "." not in site else None
    wires = "".join(f" wire {decl} {name}_g, {name}_f;\n" for name, decl in outputs)

    def drive(name, decl, copy):
        expr = f"(first ? 1'b{held[name]} : {name})" if name in held else name
        return _forced(expr, decl, site, value) if copy == "f" and name == port else expr

    conn = lambda copy: ", ".join([f".{n}({drive(n, d, copy)})" for n, d in inputs]
                                  + [f".{n}({n}_{copy})" for n, _ in outputs])
    observed = [f"|({n}_g ^ {_forced(n + '_f', d, site, value) if n == port else n + '_f'})" for n, d in outputs]
    return (f"module vibeic_untestable_miter({', '.join(f'input {d} {n}'.replace('  ', ' ') for n, d in inputs)}, "
            f"output diff);\n{wires} reg first = 1'b1;\n always @(posedge {clock}) first <= 1'b0;\n"
            f" {top} g ({conn('g')});\n {top}{'' if port else '__faulty'} f ({conn('f')});\n"
            f" assign diff = {' | '.join(observed)};\nendmodule\n")


def prove(fault, work, netlist_text, top, liberties, inputs, outputs, held, outputs_of, clock,
          yosys="yosys", abc="yosys-abc", control=False):
    work.mkdir(parents=True, exist_ok=True)
    faulty = _inject(netlist_text, top, fault, outputs_of)
    (work / "good.v").write_text(netlist_text)
    files = ["good.v"]
    if faulty is not None:
        (work / "faulty.v").write_text(faulty)
        files.append("faulty.v")
    (work / "miter.v").write_text(miter_source(top, inputs, outputs, held, fault, clock))
    script = "".join(f"read_liberty -ignore_miss_func {lib}\n" for lib in liberties) + (
        f"read_verilog {' '.join(files)}\nread_verilog -sv miter.v\nhierarchy -check -top vibeic_untestable_miter\n"
        "prep -top vibeic_untestable_miter\nflatten\nopt_clean -purge\ncheck -assert\n"
        "select -assert-none t:$dlatch t:$_DLATCH* t:$adlatch t:$_DFF_N* t:$_DFFSR_N* t:$_SDFF_N*\n"
        "async2sync\nopt -fast\ntechmap\nopt -fast\ndffunmap\ndelete t:$scopeinfo\nopt_clean -purge\n"
        # The first clock cycle (held reset inputs, every other input unknown) is simulated from an
        # all-unknown power-up state; the state it reaches becomes the initial state. What the
        # cycle leaves unknown (a flip-flop the fault keeps out of reset) stays a free initial value.
        "techmap -map tbuf_map.il t:$_TBUF_\nopt_clean -purge\n"
        "design -save cycle0\naigmap\nwrite_aiger -zinit cycle0.aig\ndesign -load cycle0\n"
        f"sim -clock {clock} -n 1 -w\nstat\n"
        f"select -assert-count 1 t:$_DFF_P_ %x:+[C] t:$_DFF_P_ %d\n"
        f"select -assert-count 1 t:$_DFF_P_ %x:+[C] t:$_DFF_P_ %d w:{clock} %i\n"
        "select -assert-none t:* t:$_DFF_P_ %d t:$_AND_ %d t:$_OR_ %d t:$_NOT_ %d t:$_XOR_ %d t:$_XNOR_ %d t:$_MUX_ %d t:$_NAND_ %d t:$_NOR_ %d t:$_ANDNOT_ %d t:$_ORNOT_ %d t:$_BUF_ %d t:$anyseq %d\n"
        "aigmap\nwrite_aiger -zinit miter.aig\n")
    (work / "tbuf_map.il").write_text(TBUF_MAP)
    (work / "miter.ys").write_text(script)
    built = subprocess.run([yosys, "-q", "-l", "yosys.log", "miter.ys"], cwd=work, capture_output=True, text=True)
    if built.returncode:
        return {"fault": fault, "verdict": "refused", "detail": "Yosys could not build the miter; see yosys.log."}
    # Cycle 0 (outputs while the first reset is held, before its clock edge, from any power-up
    # state) is checked exactly by a one-frame BMC of the unsimulated miter.
    # A control skips it: a control must be decided by the stage that can answer "untestable".
    first = subprocess.run([abc, "-c", "read_aiger cycle0.aig; bmc3 -F 1 -v"], cwd=work, capture_output=True, text=True)
    (work / "abc_cycle0.log").write_text(first.stdout + first.stderr)
    if control:
        pass
    elif CEX_RE.search(first.stdout) or "Output 0 of miter" in first.stdout:
        return {"fault": fault, "verdict": "testable", "engine": "ABC bmc3 (first cycle)", "abc_exit": first.returncode}
    if not control and not re.search(r"No output asserted in 1 frames", first.stdout):
        return {"fault": fault, "verdict": "undecided", "engine": "ABC bmc3 (first cycle)", "abc_exit": first.returncode}
    run = subprocess.run([abc, "-c", "read_aiger miter.aig; print_stats; dprove -v"], cwd=work,
                         capture_output=True, text=True)
    # ABC's own dprove engine schedule decides when it stops; an UNDECIDED verdict leaves the fault
    # unclassified (measured: PDR continued without a bound on PWM4 reset-pin faults made no
    # progress in five hours, so no continuation is run).
    (work / "abc.log").write_text(run.stdout + run.stderr)
    if PROVED_RE.search(run.stdout) and not CEX_RE.search(run.stdout):
        verdict = "untestable"
    elif CEX_RE.search(run.stdout):
        verdict = "testable"
    else:
        verdict = "undecided"
    return {"fault": fault, "verdict": verdict, "engine": "ABC dprove", "abc_exit": run.returncode}


def controls(report, count=2):
    """The earliest-detected cell-pin faults of a grading report: each must come back testable."""
    first = report.get("first_detection_time_ps") or {}
    detected = set((report.get("classes") or {}).get("detected") or ())
    ranked = sorted((time, fault) for fault, time in first.items() if fault in detected and "." in fault.split(" ")[0])
    return [fault for _time, fault in ranked[:count]]


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--netlist", required=True)
    ap.add_argument("--top", required=True)
    ap.add_argument("--liberty", action="append", required=True)
    ap.add_argument("--program", required=True)
    ap.add_argument("--clock", required=True)
    ap.add_argument("--fault", action="append", default=[])
    ap.add_argument("--control", action="append", default=[])
    ap.add_argument("--work", default="untestable_proof")
    ap.add_argument("--jobs", type=int, default=1)
    ap.add_argument("--json")
    args = ap.parse_args(argv)
    report = run(Path(args.netlist), args.top, args.liberty, Path(args.program), args.clock, args.fault,
                 args.control, Path(args.work), jobs=args.jobs)
    text = json.dumps(report, indent=1)
    Path(args.json).write_text(text + "\n") if args.json else print(text)
    return 0


def yosys_ports(netlist, top, liberties, work, yosys="yosys"):
    """{port: (direction, bit count)} of `top` as Yosys elaborates it -- the authority for what the
    miter compares, so a port a text reader misses can never drop an observed output."""
    work = Path(work)
    work.mkdir(parents=True, exist_ok=True)
    script = "".join(f"read_liberty -lib {lib}\n" for lib in liberties) + (
        f"read_verilog {Path(netlist).resolve()}\nhierarchy -top {top}\nselect -module {top}\n"
        f"write_json -selected ports.json\n")
    (work / "ports.ys").write_text(script)
    built = subprocess.run([yosys, "-q", "-l", "ports.log", "ports.ys"], cwd=work, capture_output=True, text=True)
    if built.returncode:
        raise ValueError("Yosys could not read the netlist ports; see ports.log")
    module = json.loads((work / "ports.json").read_text())["modules"][top]
    return {name: (port["direction"], len(port["bits"])) for name, port in module["ports"].items()}


def run(netlist, top, liberties, program, clock, faults, controls, work, *, jobs=1, logic=None):
    """Prove each fault; return {"status", "untestable": [...], "results": [...], ...}."""
    import production_test_fault_grade as grader

    text = Path(netlist).read_text()
    logic = logic or grader.liberty_logic(liberties)
    ports, _sites = grader.top_ports(text, top)
    inputs = [(p["name"], "" if p["left"] is None else f"[{p['left']}:{p['right']}]")
              for p in ports if p["direction"] == "input"]
    outputs = [(p["name"], "" if p["left"] is None else f"[{p['left']}:{p['right']}]")
               for p in ports if p["direction"] == "output"]
    parsed = {p["name"]: (p["direction"], 1 if p["left"] is None else abs(p["left"] - p["right"]) + 1)
              for p in ports}
    try:
        elaborated = yosys_ports(netlist, top, liberties, Path(work) / "ports")
    except (ValueError, OSError, KeyError) as exc:
        return {"status": "NOT_MEASURED", "untestable": [], "results": [], "detail": str(exc)}
    if parsed != elaborated:
        return {"status": "NOT_MEASURED", "untestable": [], "results": [],
                "detail": "The netlist reader's ports differ from Yosys's elaboration of the top module "
                          f"({sorted(set(parsed.items()) ^ set(elaborated.items()))}); nothing is proven."}
    if any(p["direction"] == "inout" for p in ports) or clock not in dict(inputs):
        return {"status": "NOT_MEASURED", "untestable": [], "results": [],
                "detail": "Only a single-clock chip with input and output ports is modelled."}
    controls_ = [n for n, d in inputs if n != clock and grader.asynchronous_pins_reached(text, top, n, logic)]
    if any(dict(inputs)[n] for n in controls_):
        return {"status": "NOT_MEASURED", "untestable": [], "results": [],
                "detail": "An asynchronous-control input is a bus; only scalar controls are held."}
    try:
        held = first_edge_values(json.loads(Path(program).read_text()), clock, controls_)
    except ValueError as exc:
        return {"status": "NOT_MEASURED", "untestable": [], "results": [], "detail": str(exc)}
    outputs_of = {cell: set(info.get("outputs", ())) for cell, info in logic.items()}
    work = Path(work)

    def one(item, control=False):
        index, fault = item
        try:
            return prove(fault, work / f"f{index:05d}", text, top, liberties, inputs, outputs, held, outputs_of, clock,
                         control=control)
        except (OSError, ValueError) as exc:
            return {"fault": fault, "verdict": "refused", "detail": str(exc)}

    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        checked = list(pool.map(lambda item: one(item, control=True), enumerate(controls)))
        # A control counts only with a counterexample from dprove itself, the stage that proves.
        bad = [c for c in checked if c["verdict"] != "testable" or c.get("engine") != "ABC dprove"]
        if not controls or bad:
            return {"status": "NOT_MEASURED", "untestable": [], "results": checked, "held_first_cycle": held,
                    "detail": ("No detected control fault to check the miter." if not controls else
                               f"{len(bad)} control faults the simulator detected got no dprove counterexample; "
                               "no proof of this run is used.")}
        results = list(pool.map(one, enumerate(faults, start=len(controls))))
    return {"status": "PASS", "engine": "Yosys read_liberty miter + ABC dprove", "held_first_cycle": held,
            "controls": checked, "results": results,
            "untestable": sorted(r["fault"] for r in results if r["verdict"] == "untestable"),
            "testable": sorted(r["fault"] for r in results if r["verdict"] == "testable"),
            "undecided": sorted(r["fault"] for r in results if r["verdict"] in ("undecided", "refused"))}


if __name__ == "__main__":
    sys.exit(main())
