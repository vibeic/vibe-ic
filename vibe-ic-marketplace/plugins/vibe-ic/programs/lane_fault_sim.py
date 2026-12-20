#!/usr/bin/env python3
"""Exact bit-parallel replacement for the Icarus fault processes of production_test_fault_grade.

grade() runs one `vvp` process per span of faults on the bench it compiled. This module reads
that same compiled `.vvp` and the bench's own Verilog text and tables, and grades up to 64
faults per pass in a small C engine (lane_fault_sim.c, compiled here with the image's C
compiler): each bit lane of a 64-bit word is one fault, i.e. one vvp process. The engine
replays vvp's own event semantics (one FIFO per time slot whose entries carry the lanes they
belong to, vvp's dedupe, filter, force/release, UDP and inertial delay rules, vvp's fan-out and
initialisation order), so every lane sees exactly the event sequence of its own process and the
records are the native records field for field: fault, hard0, hard1, soft, first, checks,
errors. The records then go through grade()'s unchanged validation and _fault_report.

Scope guard: anything the engine cannot replay exactly is refused with the reason and grade()
runs its Icarus processes unchanged (report["lane_fault_sim"] says which ran and why):
SDF or extra plusargs, all-hits matrices, fresh replays, a netlist construct outside the
supported subset (strengths, tran islands, multi-bit logic, behavioural processes such as
latches or edge-triggered always blocks, UDPs other than sequential ones starting at x, wide
constants with x/z, specify delays), a bench whose text is not the generated template, or a
time precision other than 1 ps. Processes that grade several faults back to back (stuck-at
spans) are checked lane by lane: each lane continues as its process would with the next fault
and its whole state at the end of the next fault's first quiet walk must equal the time-0
case, else the engine is refused. A native cross-check on single-fault processes runs too.

VIBEIC_LANE_FAULT_SIM=0 turns the engine off.
"""
from __future__ import annotations

import os
import random
import re
import shutil
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from lane_fault_sim_net import Unsupported, build, read_vvp

ENGINE_SOURCE = Path(__file__).with_name("lane_fault_sim.c")
LANES = 64

# ---------------------------------------------------------------- bench text
_COMMON = [
    "task check(input actual, input expected, input integer at, input integer pin);",
    "begin if (!quiet) begin checks=checks+1;",
    "if (actual === ~expected) hit_hard=1; else if (actual !== expected) hit_soft=1;",
    "if (actual !== expected) begin errors=errors+1; if (fault < 0)",
    '$display("STIL_REPLAY_MISMATCH row=%0d pin=%0d expected=%b actual=%b time=%0t", at, pin, expected, actual, $realtime);',
    "end end end endtask",
    "reg [8*1024-1:0] flow_activity;",
    'initial if ($value$plusargs("FLOW_ACTIVITY=%s", flow_activity)) begin',
    "$dumpfile(flow_activity); $dumpvars(1, dut); end",
    "@FAULTS",
]
_PARALLEL = _COMMON + [
    "integer p_offset;",
    "task walk(input integer from, input integer to, input integer stop_on_hit);",
    "reg [$bits(events[0])-1:0] p_event;",
    "begin for (row=from; row<to && !(stop_on_hit && hit_hard); row=row+1) begin",
    "#(waits[row - p_offset] / 1000.0);",
    "p_event = events[row - p_offset];",
    "@CASES p_event",
    "end end endtask",
    "@PARRAYS",
    "integer pk;",
    "task p_deposit(input integer k); begin",
    "@DEPOSIT",
    "end endtask",
    "task p_release; begin",
    "@RELEASE",
    "end endtask",
    "task p_observe(input integer k, input integer at); begin",
    "@OBSERVE",
    "end endtask",
    "initial begin",
    "@READMEM events waits p_load p_exp p_mask p_in p_known p_rows",
    'if (!$value$plusargs("FIRST=%d", fault_first)) fault_first = -1;',
    'if (!$value$plusargs("LAST=%d", fault_last)) fault_last = -1;',
    "for (fault = fault_first; fault <= fault_last; fault = fault + 1) begin",
    "checks = 0; errors = 0; hit_hard = 0; hit_soft = 0; first = 0;",
    "@PLOOP",
    "p_offset = p_rows[4*pk+3];",
    "quiet = 1; p_deposit(pk); walk(p_rows[4*pk], p_rows[4*pk+1], 0); p_release;",
    "if (fault >= 0) inject(fault);",
    "quiet = 0; walk(p_rows[4*pk+1], p_rows[4*pk+2], fault >= 0);",
    "if (!(fault >= 0 && hit_hard)) p_observe(pk, p_rows[4*pk+2]);",
    "if (hit_hard && first == 0) first = (row > p_rows[4*pk+2]) ? p_rows[4*pk+2] : row;",
    "if (fault >= 0) remove(fault);",
    "end",
    '$display("FAULT_GRADE %0d %0d %0d %0d %0d %0d %0d", fault, hit_hard, hit_hard, hit_soft, first, checks, errors);',
    "end",
    "$finish;",
    "end",
    "endmodule",
]
_SERIAL = _COMMON + [
    "task walk(input integer from, input integer to, input integer stop_on_hit);",
    "begin for (row=from; row<to && !(stop_on_hit && hit_hard); row=row+1) begin",
    "#(waits[row] / 1000.0);",
    "@CASES events[row]",
    "end end endtask",
    "initial begin",
    "@READMEM events waits",
    'if (!$value$plusargs("FIRST=%d", fault_first)) fault_first = -1;',
    'if (!$value$plusargs("LAST=%d", fault_last)) fault_last = -1;',
    "for (fault = fault_first; fault <= fault_last; fault = fault + 1) begin",
    "hard0 = 0; hard1 = 0; soft_any = 0;",
    "for (state = 0; state < ((fault < 0) ? 1 : 2); state = state + 1) begin",
    "@PRELOAD",
    "quiet = 0; checks = 0; errors = 0; hit_hard = 0; hit_soft = 0;",
    "@MAINWALK",
    "if (state) hard1 = hit_hard; else begin hard0 = hit_hard; first = row; end",
    "soft_any = soft_any | hit_soft;",
    "if (fault >= 0) remove(fault);",
    "end",
    "if (fault < 0) begin",
    "@CONTROL",
    "@CONTROL",
    "hard1 = hard0; end",
    '$display("FAULT_GRADE %0d %0d %0d %0d %0d %0d %0d", fault, hard0, hard1, soft_any, first, checks, errors);',
    "end",
    '$display("STIL_TIMED_REPLAY rows=%0d checks=%0d errors=%0d", row, checks, errors);',
    '$display("ORACLE_TB_DONE pass=%0d/%0d", checks-errors, checks);',
    "$finish;",
    "end",
    "endmodule",
]
_TF_FAULTS = ["task inject(input integer f); dut.__tf_fault = f; endtask",
              "task remove(input integer f); dut.__tf_fault = -1; endtask"]
_HEAD = [r"`timescale 1ns/1ps", r"module production_fault_grade_tb;", r"(?:reg|wire) \w+;",
         r"wire \[\d+:0\] \w+;", r"\w+ dut\((?:\.\w+\(\w+\),?)+\);", r"reg \[51:0\] events \[0:\d+\];",
         r"reg \[63:0\] waits \[0:\d+\];",
         r"integer checks=0, errors=0, row, fault, fault_first, fault_last, hit_hard, hit_soft, quiet=0,",
         r"state, hard0, hard1, soft_any, first, last;"]


def _net(name):
    return name.replace("\\", "").strip()


def _readmemh(path):
    values = []
    for line in Path(path).read_text().split("\n"):
        line = line.strip()
        if not line:
            continue
        if not re.fullmatch(r"[0-9a-fA-F_]+", line):
            raise Unsupported(f"$readmemh form in {Path(path).name}: {line[:40]}")
        values.append(int(line.replace("_", ""), 16))
    return values


class _Bench:
    """The generated bench's text, checked line by line against the template."""

    def __init__(self, path, kind):
        self.path = Path(path)
        self.lines = [line.strip() for line in self.path.read_text().split("\n")]
        while self.lines and not self.lines[-1]:
            self.lines.pop()
        self.pos = 0
        self.sections = {}
        body = self.lines.index(_COMMON[0]) if _COMMON[0] in self.lines else None
        if body is None:
            raise Unsupported("bench text: no check task")
        for line in self.lines[:body]:
            if not any(re.fullmatch(p, line) for p in _HEAD):
                raise Unsupported(f"bench text: unexpected declaration {line[:80]}")
        self.pos = body
        for item in (_PARALLEL if kind == "P" else _SERIAL):
            self._take(item)
        if self.pos != len(self.lines):
            raise Unsupported(f"bench text: unexpected line {self.lines[self.pos][:80]}")

    def _line(self):
        if self.pos >= len(self.lines):
            raise Unsupported("bench text ends early")
        self.pos += 1
        return self.lines[self.pos - 1]

    def _while(self, pattern):
        found = []
        while self.pos < len(self.lines) and re.fullmatch(pattern, self.lines[self.pos]):
            found.append(self.lines[self.pos])
            self.pos += 1
        return found

    def _take(self, item):
        if not item.startswith("@"):
            line = self._line()
            if line != item:
                raise Unsupported(f"bench text differs from the template at: {line[:80]}")
            return
        tag, _, arg = item[1:].partition(" ")
        if tag == "FAULTS":
            first = self._line()
            if first == _TF_FAULTS[0]:
                if self._line() != _TF_FAULTS[1]:
                    raise Unsupported("bench text: transition inject without its remove")
                self.sections["faults"] = ("var", None)
                return
            if first != "task inject(input integer f); case (f)":
                raise Unsupported(f"bench text: fault inject task {first[:80]}")
            inject = self._while(r"\d+: force dut\..+ = 1'b[01];")
            if self._line() != "default: ; endcase endtask" or self._line() != "task remove(input integer f); case (f)":
                raise Unsupported("bench text: inject/remove case tables")
            remove = self._while(r"[\d, ]+: release dut\..+;")
            if self._line() != "default: ; endcase endtask":
                raise Unsupported("bench text: remove case table")
            self.sections["faults"] = ("force", (inject, remove))
        elif tag == "CASES":
            esc = re.escape(arg)
            self.sections["cases"] = self._while(rf"case \({esc}\[\d+:\d+\]\) .* default: ; endcase")
        elif tag == "PARRAYS":
            for want in (r"reg \[(\d+):0\] p_load \[0:(\d+)\]; reg \[\1:0\] p_exp \[0:\2\];",
                         r"reg \[\d+:0\] p_mask \[0:\d+\]; reg \[31:0\] p_rows \[0:\d+\];",
                         r"reg \[\d+:0\] p_in \[0:\d+\]; reg \[\d+:0\] p_known \[0:\d+\];"):
                if not re.fullmatch(want, self._line()):
                    raise Unsupported("bench text: pattern table declarations")
        elif tag == "DEPOSIT":
            self.sections["deposit"] = self._while(
                r"if \(p_known\[k\]\[\d+\]\) \w+=p_in\[k\]\[\d+\];|force dut\..+=p_load\[k\]\[\d+\];")
        elif tag == "RELEASE":
            self.sections["release"] = self._while(r"release dut\..+;")
        elif tag == "OBSERVE":
            self.sections["observe"] = self._while(r"if \(p_mask\[k\]\[\d+\]\) check\(dut\..+,p_exp\[k\]\[\d+\],at,\d+\);")
        elif tag == "READMEM":
            files = {}
            for name in arg.split():
                m = re.fullmatch(rf'\$readmemh\("([^"]+)", {name}\);', self._line())
                if not m:
                    raise Unsupported(f"bench text: $readmemh of {name}")
                files[name] = m[1]
            self.sections["files"] = files
        elif tag == "PLOOP":
            m = re.fullmatch(r"for \(pk = 0; pk < (\d+) && !\(fault >= 0 && hit_hard\); pk = pk \+ 1\) begin", self._line())
            if not m:
                raise Unsupported("bench text: pattern loop")
            self.sections["npat"] = int(m[1])
        elif tag == "PRELOAD":
            line = self._line()
            m = re.fullmatch(r"if \(fault >= 0\) begin quiet = 1; ((?:\w+=1'b[01]; )*)walk\(state \? (\d+) : (\d+), "
                             r"state \? (\d+) : (\d+), 0\); inject\(fault\); end", line)
            if not m:
                raise Unsupported(f"bench text: warm-state preload {line[:80]}")
            self.sections["preload"] = re.findall(r"(\w+)=1'b([01]);", m[1])
            self.sections["ranges"] = (int(m[3]), int(m[5]), int(m[2]), int(m[4]))
        elif tag == "MAINWALK":
            m = re.fullmatch(r"walk\((\d+), (\d+), fault >= 0\);", self._line())
            if not m:
                raise Unsupported("bench text: main walk")
            self.sections["walk"] = (int(m[1]), int(m[2]))
        elif tag == "CONTROL":
            if not re.fullmatch(r"quiet = 1; walk\(\d+, \d+, 0\); quiet = 0; walk\(\d+, \d+, 0\);", self._line()):
                raise Unsupported("bench text: fault-free control walks")
        else:
            raise AssertionError(tag)

    def table(self, name):
        written = Path(self.sections["files"][name])
        path = written if written.is_file() else self.path.parent / written.name
        return _readmemh(path)


def _nodes(nets):
    def tb(name):
        node = nets.get("production_fault_grade_tb." + name)
        if node is None:
            raise Unsupported(f"bench signal {name} not in the compiled bench")
        return node

    def dut(name, vector=False):
        name = _net(name)
        node = nets.get("production_fault_grade_tb.dut." + name)
        if node is not None:
            return node, -1
        b = re.fullmatch(r"(.*)\[(\d+)\]", name)
        if vector and b and nets.get("production_fault_grade_tb.dut." + b[1]) is not None:
            return nets["production_fault_grade_tb.dut." + b[1]], int(b[2])
        raise Unsupported(f"design net {name} not in the compiled bench")
    return tb, dut


def _faults(bench, nets, dut):
    kind, data = bench.sections["faults"]
    if kind == "var":
        node = nets.get("production_fault_grade_tb.dut.__tf_fault")
        if node is None:
            raise Unsupported("fault selector dut.__tf_fault not in the compiled bench")
        return ("var", node)
    inject, remove = data
    forces = {}
    for line in inject:
        m = re.fullmatch(r"(\d+): force dut\.(.+?) = 1'b([01]);", line)
        if int(m[1]) in forces:
            raise Unsupported(f"inject lists fault {m[1]} twice")
        forces[int(m[1])] = (*dut(m[2], vector=True), int(m[3]))
    released = {}
    for line in remove:
        m = re.fullmatch(r"([\d, ]+): release dut\.(.+?);", line)
        for fault in m[1].split(","):
            if int(fault) in released:
                raise Unsupported(f"remove lists fault {fault} twice")
            released[int(fault)] = dut(m[2], vector=True)
    if set(released) != set(forces) or any(released[f] != forces[f][:2] for f in forces):
        raise Unsupported("remove does not release exactly the net inject forced")
    return ("force", forces)


def _walk_nibbles(bench, tb):
    nibbles = []
    for line in bench.sections["cases"]:
        m = re.fullmatch(r"case \(.*?\[(\d+):(\d+)\]\) (.*) default: ; endcase", line)
        hi, lo = int(m[1]), int(m[2])
        if hi != lo + 3:
            raise Unsupported("bench text: walk nibble width")
        entry = None
        for code, stmt in re.findall(r"4'd(\d+): ([^;]*);", m[3]):
            a = re.fullmatch(r"(\w+)=1'b([01])", stmt)
            c = re.fullmatch(r"check\((\w+)(?:\[(\d+)\])?,1'b([01]),row,\d+\)", stmt)
            if a:
                target, val = ("A", tb(a[1]), -1), int(a[2])
            elif c:
                target, val = ("C", tb(c[1]), int(c[2]) if c[2] is not None else -1), int(c[3])
            else:
                raise Unsupported(f"bench text: walk arm {stmt}")
            if entry is None:
                entry = [lo, target, {}]
            elif entry[1] != target:
                raise Unsupported("bench text: walk nibble with two targets")
            entry[2][int(code)] = val
        if entry is None or len(entry[2]) > 4:
            raise Unsupported("bench text: walk nibble arms")
        nibbles.append(entry)
    return nibbles


def _bits(value, width):
    return format(value, f"0{width}b")[::-1][:width] if width else "-"


def read_bench(tb_path, kind, nets):
    """{"kind", "keep": nodes the bench touches, "emit": function(new_id) -> engine bench text}."""
    bench = _Bench(tb_path, kind)
    tb, dut = _nodes(nets)
    nibbles = _walk_nibbles(bench, tb)
    faults = _faults(bench, nets, dut)
    events, waits = bench.table("events"), bench.table("waits")
    if len(events) != len(waits):
        raise Unsupported("bench tables: events and waits differ in length")
    keep = {target[1] for _, target, _ in nibbles}
    keep.update([faults[1]] if faults[0] == "var" else [node for node, _, _ in faults[1].values()])
    head = []

    def common(new_id):
        out = ["FSIMBENCH 1", f"KIND {kind}", f"NIBBLES {len(nibbles)}"]
        for lo, (what, node, bit), arms in nibbles:
            out.append(f"{lo} {what} {new_id[node]} {bit} {len(arms)} " + " ".join(f"{c} {v}" for c, v in sorted(arms.items())))
        out.append(f"ROWS {len(events)}")
        out.extend(f"{ev:x} {w}" for ev, w in zip(events, waits))
        return out

    def fault_lines(new_id):
        if faults[0] == "var":
            return [f"FAULTVAR {new_id[faults[1]]}"]
        return [f"FAULTFORCE {len(faults[1])}"] + [
            f"{f} {new_id[node]} {bit} {val}" for f, (node, bit, val) in sorted(faults[1].items())]

    if kind == "S":
        preload = [(tb(name), int(value)) for name, value in bench.sections["preload"]]
        ranges, walk = bench.sections["ranges"], bench.sections["walk"]
        for lo, hi in ((ranges[0], ranges[1]), (ranges[2], ranges[3]), walk):
            if not 0 <= lo <= hi <= len(events):
                raise Unsupported("bench: walk range outside the table")
        keep.update(node for node, _ in preload)

        def emit(new_id):
            out = common(new_id)
            out += [f"PRELOAD {len(preload)}", " ".join(f"{new_id[n]} {v}" for n, v in preload),
                    "RANGES " + " ".join(str(v) for v in (*ranges, *walk))]
            return "\n".join(out + fault_lines(new_id)) + "\n"
        return {"kind": kind, "keep": keep, "emit": emit, "faults": faults[0]}

    npat = bench.sections["npat"]
    regs, forces = [], []
    for line in bench.sections["deposit"]:
        r = re.fullmatch(r"if \(p_known\[k\]\[(\d+)\]\) (\w+)=p_in\[k\]\[(\d+)\];", line)
        if r:
            if r[1] != r[3]:
                raise Unsupported("bench text: deposit index")
            regs.append((int(r[1]), tb(r[2])))
        else:
            f = re.fullmatch(r"force dut\.(.+?)=p_load\[k\]\[(\d+)\];", line)
            node, bit = dut(f[1])
            forces.append((int(f[2]), node))
    releases = [dut(re.fullmatch(r"release dut\.(.+?);", line)[1])[0] for line in bench.sections["release"]]
    if sorted(releases) != sorted(node for _, node in forces):
        raise Unsupported("bench text: p_release does not release exactly what p_deposit forced")
    observes = []
    for line in bench.sections["observe"]:
        r = re.fullmatch(r"if \(p_mask\[k\]\[(\d+)\]\) check\(dut\.(.+?),p_exp\[k\]\[(\d+)\],at,\d+\);", line)
        if r[1] != r[3]:
            raise Unsupported("bench text: observe index")
        observes.append((int(r[1]), dut(r[2])[0]))
    p_rows, p_load, p_exp = bench.table("p_rows"), bench.table("p_load"), bench.table("p_exp")
    p_mask, p_in, p_known = bench.table("p_mask"), bench.table("p_in"), bench.table("p_known")
    if len(p_rows) != 4 * npat or not len(p_load) == len(p_exp) == len(p_mask) == len(p_in) == len(p_known) == npat:
        raise Unsupported("bench tables do not match the pattern count")
    for k in range(npat):
        rd, rf, re_, off = p_rows[4 * k:4 * k + 4]
        if not (off <= rd <= rf <= re_ and re_ - off <= len(events)):
            raise Unsupported("bench tables: pattern rows outside the table")
    keep.update(n for _, n in regs)
    keep.update(n for _, n in forces)
    keep.update(n for _, n in observes)

    def emit(new_id):
        out = common(new_id)
        out.append(f"PATTERNS {npat}")
        out.extend(" ".join(str(v) for v in p_rows[4 * k:4 * k + 4]) for k in range(npat))
        out += [f"REGS {len(regs)}", " ".join(f"{i} {new_id[n]}" for i, n in regs),
                f"FORCES {len(forces)}", " ".join(f"{i} {new_id[n]}" for i, n in forces),
                f"RELEASES {len(releases)}", " ".join(str(new_id[n]) for n in releases),
                f"OBSERVES {len(observes)}", " ".join(f"{i} {new_id[n]}" for i, n in observes), "PDATA"]
        nf, no, nin = len(forces), len(observes), len(regs)
        for k in range(npat):
            out.append(f"{_bits(p_known[k], nin) if nin else '-'} {_bits(p_in[k], nin) if nin else '-'} "
                       f"{_bits(p_load[k], nf)} {_bits(p_mask[k], no)} {_bits(p_exp[k], no)}")
        return "\n".join(out + fault_lines(new_id)) + "\n"
    return {"kind": kind, "keep": keep, "emit": emit, "faults": faults[0]}


# ---------------------------------------------------------------- engine
def prepare(binary, tb_path, kind, workdir):
    """Write net.txt and bench.txt for the engine; Unsupported names what does not fit."""
    model = read_vvp(binary)
    if model.time_precision != -12:
        raise Unsupported(f"simulation time precision 1e{model.time_precision} s, not 1 ps")
    bench = read_bench(tb_path, kind, model.nets)
    fault_var = None
    if bench["faults"] == "var":
        fault_var = model.nets["production_fault_grade_tb.dut.__tf_fault"]
    text, _, new_id = build(model, bench["keep"], fault_var)
    workdir.mkdir(parents=True, exist_ok=True)
    (workdir / "net.txt").write_text(text)
    (workdir / "bench.txt").write_text(bench["emit"](new_id))
    return bench["faults"], len(new_id), len(model.nodes)


def compile_engine(workdir):
    compiler = os.environ.get("CC") or shutil.which("gcc") or shutil.which("cc")
    if not compiler:
        raise Unsupported("no C compiler for the lane engine")
    out = workdir / "lane_fault_sim"
    built = subprocess.run([compiler, "-O2", "-o", str(out), str(ENGINE_SOURCE)], capture_output=True, text=True)
    if built.returncode:
        raise Unsupported(f"lane engine did not compile: {(built.stdout + built.stderr).strip()[:300]}")
    return out


_LINE_RE = re.compile(r"^FAULT_GRADE ([0-9]+) ([01]) ([01]) ([01]) ([0-9]+) ([0-9]+) ([0-9]+)\t([0-9]+)"
                      r"(?:\tend=([0-9]+))?(?:\tchain=(same|differs|unchecked))?$")


def run_engine(engine, workdir, faults, jobs, chain):
    """{fault: (record fields, end row or None, chain or None)} for every fault."""
    ids = workdir / "faults.txt"
    ids.write_text("".join(f"{fault}\n" for fault in faults))
    command = [str(engine)] + (["-c"] if chain else []) + [str(workdir / "net.txt"), str(workdir / "bench.txt"), f"@{ids}"]

    def one(start):
        return subprocess.run(command + [str(start), str(LANES)], capture_output=True, text=True)

    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        done = list(pool.map(one, range(0, len(faults), LANES)))
    found, lines = {}, []
    for process in done:
        if process.returncode:
            raise Unsupported(f"lane engine exit {process.returncode}: {process.stderr.strip()[:300]}")
        for line in process.stdout.split("\n"):
            if not line:
                continue
            m = _LINE_RE.fullmatch(line)
            if not m:
                raise Unsupported(f"lane engine output: {line[:80]}")
            found[int(m[1])] = (m.groups()[:7], m[9], m[10])
            lines.append(line)
    (workdir / "records.txt").write_text("\n".join(lines) + "\n")
    if sorted(found) != sorted(faults):
        raise Unsupported("lane engine output does not cover the fault list")
    return found


def span_results(bench_run, spans, *, jobs, report, native, validate=None, refuse=None, fault_kind=None):
    """[(exit, records)] for `spans`, as grade()'s run(span, bench) gives them, from the lane
    engine; or None after recording why in report["lane_fault_sim"], and grade() runs Icarus.

    `native(span)` runs one native Icarus span; `validate(records, transcript)` is grade()'s own
    record check. `refuse` is a reason the caller already has (SDF, all hits, fresh replay).
    `fault_kind(fault)` names the fault's kind (its pin); one seeded fault of every kind is re-run
    in Icarus with the first fault and the first undetected one, and any difference discards
    every engine result."""
    record = report["lane_fault_sim"] = {"used": False}
    started = time.monotonic()
    if os.environ.get("VIBEIC_LANE_FAULT_SIM", "1") == "0":
        record["why"] = "turned off by VIBEIC_LANE_FAULT_SIM=0"
        return None
    if refuse:
        record["why"] = refuse
        return None
    binary = Path(bench_run["binary"])
    kind = "P" if bench_run["prefix"] == "parallel" else "S"
    tb_path = binary.parent / ("parallel_fault_grade_tb.v" if kind == "P" else "production_fault_grade_tb.v")
    workdir = binary.parent / "lane_fault_sim" / bench_run["prefix"]
    faults = [fault for first, last in spans for fault in range(first, last + 1)]
    shared = any(last > first for first, last in spans)
    try:
        if not faults or min(faults) < 0:
            raise Unsupported("no fault spans" if not faults else "the fault-free control is not a lane")
        selection, nodes, of = prepare(binary, tb_path, kind, workdir)
        if shared and selection == "var":
            raise Unsupported("gross transition faults sharing one process")
        engine = compile_engine(workdir)
        found = run_engine(engine, workdir, faults, jobs, chain=shared)
        if shared:
            # A fault's chain result covers the fault after it in the same process.
            unsafe = [first + i for first, last in spans for i in range(last - first)
                      if found[first + i][2] != "same"]
            record["start_state_check"] = {"faults_checked": sum(last - first for first, last in spans),
                                           "differ": len(unsafe)}
            if unsafe:
                raise Unsupported(f"{len(unsafe)} faults leave a state that changes the next fault's start, "
                                  f"e.g. fault {unsafe[0]}")
        results = []
        for first, last in spans:
            records = [found[fault][0] for fault in range(first, last + 1)]
            fields, end, _ = found[last]
            transcript = (f"STIL_TIMED_REPLAY rows={end} checks={fields[5]} errors={fields[6]}\n"
                          if end is not None else "")
            if validate is not None and not validate(records, transcript):
                raise Unsupported(f"records of faults {first}-{last} fail the grade's own record check")
            results.append((0, records))
        # Native cross-check, each fault in its own Icarus process: the first fault, the first one
        # the engine leaves undetected (a run through every compare) and one seeded fault per kind.
        picks = [faults[0]] + [f for f in faults if found[f][0][1] == found[f][0][2] == "0"][:1]
        if fault_kind is not None:
            kinds = {}
            for fault in faults:
                kinds.setdefault(fault_kind(fault), []).append(fault)
            rng = random.Random(98)
            picks += [rng.choice(kinds[kind]) for kind in sorted(kinds)]
        picks = list(dict.fromkeys(picks))
        with ThreadPoolExecutor(max_workers=max(1, min(jobs, len(picks)))) as pool:
            natives = list(pool.map(lambda fault: native((fault, fault)), picks))
        checked = []
        for fault, (code, got) in zip(picks, natives):
            same = not code and len(got) == 1 and tuple(got[0]) == tuple(found[fault][0])
            checked.append({"fault": fault, "identical": same,
                            **({"kind": fault_kind(fault)} if fault_kind is not None else {})})
            if not same:
                raise Unsupported(f"native cross-check differs on fault {fault}: Icarus {got} engine {found[fault][0]}")
    except Unsupported as exc:
        record.update(why=str(exc), seconds=round(time.monotonic() - started, 1))
        return None
    except Exception as exc:    # any other failure of the engine path: Icarus grades, as without it
        record.update(why=f"lane engine path failed: {type(exc).__name__}: {exc}"[:400],
                      seconds=round(time.monotonic() - started, 1))
        return None
    record.update(used=True, faults=len(faults), network_nodes=nodes, compiled_nodes=of, lanes_per_pass=LANES,
                  native_cross_check=checked, records=str(workdir / "records.txt"),
                  seconds=round(time.monotonic() - started, 1),
                  why="the scope guard holds: the engine replays this bench's compiled network exactly")
    return results
