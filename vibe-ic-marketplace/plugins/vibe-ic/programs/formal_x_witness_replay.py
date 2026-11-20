"""Replay an X-after-reset counterexample in 4-state simulation to name its X sources.

ENFORCEMENT: diagnosis only. It never changes a proof verdict.

WHY. The SymbiYosys witness of an xprop proof (`engine_*/trace.vcd`) carries the
primary-input values of the counterexample, but its internal values are the
binary half of the xprop encoding, so it cannot say WHICH state was unknown.
Measured on a reused CPU core (lane sub-wdata, 2026-11-20): the abc pdr witness
showed only a misaligned store writing X; replaying the same inputs on the
original RTL in Icarus Verilog (every register starts X) showed the data
register lanes the store had never shifted in, which located the defect in
minutes.

WHAT. The witness's input values per step drive the selected top in a generated
testbench (the documented reset is held for the proof's reset steps, as the
proof wrapper does). At the failing step (the first step a checked output is X) the replay
lists every output bit that is X and every register bit that has been X at
every step from reset release to it: state that reset and the stimulus never
initialised, i.e. the X-source candidates.

LIMIT. Simulation resolves an X-valued branch condition to one side, so it can
miss X that the proof (which tracks X exactly) found. A replay that does not
show the failing output X says so; it is never read as evidence that the
design is clean.

chip-AGNOSTIC: port names come from the proof model, values from the witness.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

REPORT = "witness_replay.json"
TESTBENCH = "witness_replay_tb.v"
DUMP = "witness_replay.vcd"
_STEP_TIME = 10  # SymbiYosys writes one witness step per 10 time units.
_STATE_TYPES = {"reg", "logic", "integer", "bit"}


_UNITS = {"s": 1.0, "ms": 1e-3, "us": 1e-6, "ns": 1e-9, "ps": 1e-12, "fs": 1e-15}


def parse_vcd(path):
    """({id: [(scope path, name, width, type)]}, [(time, {id: value})], seconds per time unit) of a VCD file."""
    ids, scope, changes, values, time, unit = {}, [], [], {}, None, 1e-9
    text = Path(path).read_text(errors="replace")
    scale = re.search(r"\$timescale\s+(\d+)\s*([munpf]?s)\s+\$end", text)
    if scale:
        unit = int(scale.group(1)) * _UNITS[scale.group(2)]
    for line in text.splitlines():
        words = line.split()
        if not words:
            continue
        head = words[0]
        if head == "$scope":
            scope.append(words[2])
        elif head == "$upscope":
            scope.pop()
        elif head == "$var":
            name = words[4] + (words[5] if len(words) > 6 and words[5].startswith("[") else "")
            ids.setdefault(words[3], []).append((tuple(scope), name, int(words[2]), words[1]))
        elif head.startswith("#"):
            if time is not None:
                changes.append((time, dict(values)))
            time = int(head[1:])
        elif head[0] in "bBrR" and len(words) == 2:
            values[words[1]] = words[0][1:].lower()
        elif head[0] in "01xXzZ" and len(head) > 1:
            values[head[1:]] = head[0].lower()
    if time is not None:
        changes.append((time, dict(values)))
    return ids, changes, unit


def at(changes, time):
    """The cumulative values at the latest change at or before `time`."""
    current = {}
    for when, values in changes:
        if when > time:
            break
        current = values
    return current


def _step_units(unit):
    return max(1, round(_STEP_TIME * 1e-9 / unit))


def witness_inputs(trace, inputs):
    """Per witness step, the value of every top input, plus the inputs that toggle inside a step (clocks)."""
    ids, changes, unit = parse_vcd(trace)
    names = {name for name, _ in inputs}
    # The proof wrapper's scope: the scope declaring the most top-input names
    # (SymbiYosys declares its step counter above every scope).
    counts = {}
    for entries in ids.values():
        for scope, name, _, _ in entries:
            if name in names:
                counts[scope] = counts.get(scope, 0) + 1
    top = min(counts, key=lambda scope: (-counts[scope], len(scope))) if counts else ()
    by_name = {name: ident for ident, entries in ids.items()
               for scope, name, _, _ in entries if scope == top and name in names}
    period = _step_units(unit)
    last = changes[-1][0] // period if changes else -1
    steps, clocks = [], set()
    for step in range(last + 1):
        start, middle = at(changes, step * period), at(changes, step * period + period // 2)
        steps.append({name: start.get(ident, "x") for name, ident in by_name.items()})
        clocks.update(name for name, ident in by_name.items() if middle.get(ident) != start.get(ident))
    return steps, sorted(clocks), sorted(names - set(by_name))


def _literal(value, width):
    bits = (value or "x").rjust(width, "0")[-width:]
    return f"{width}'b{bits}"


def _esc(name):
    return name if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]*", name) else "\\" + name + " "


def testbench(top, inputs, outputs, steps, clocks, levels, reset_steps, parameters=None):
    """A testbench that drives `steps` into `top`, one clock cycle per witness step:
    the step's inputs at its start, the rising clock edge half a step later."""
    params = ", ".join(f".{name}({value})" for name, value in (parameters or {}).items())
    lines = ["`timescale 1ns/1ps", "module vibeic_witness_replay_tb;"]
    lines += [f"  reg [{width - 1}:0] {_esc(name)};" for name, width in inputs]
    lines += [f"  wire [{width - 1}:0] {_esc(name)};" for name, width in outputs]
    ports = ", ".join(f".{_esc(name)}({_esc(name)})" for name, _ in [*inputs, *outputs])
    lines.append(f"  {_esc(top)} {'#(' + params + ') ' if params else ''}dut ({ports});")
    lines += ["  initial begin", f'    $dumpfile("{DUMP}");', "    $dumpvars(0, dut);"]
    lines += [f"    {_esc(name)} = 1'b0;" for name in clocks]
    for index, sample in enumerate(steps):
        for name, width in inputs:
            if name in clocks:
                continue
            if name in levels and index < reset_steps:
                lines.append(f"    {_esc(name)} = {width}'d{levels[name]};")
            else:
                lines.append(f"    {_esc(name)} = {_literal(sample.get(name), width)};")
        lines.append("    #5;")
        lines += [f"    {_esc(name)} = 1'b1;" for name in clocks]
        lines.append("    #5;")
        lines += [f"    {_esc(name)} = 1'b0;" for name in clocks]
    lines += ["    $finish;", "  end", "endmodule", ""]
    return "\n".join(lines)


def _bits(name, width, value):
    """The X bit indices of a dumped value (bit 0 = least significant)."""
    value = (value or "x").rjust(width, value[:1] if value and value[0] in "xz" else "0")[-width:]
    return {width - 1 - i for i, bit in enumerate(value) if bit in "xz"}


def _ranges(bits):
    out, run = [], []
    for bit in sorted(bits):
        if run and bit == run[-1] + 1:
            run.append(bit)
            continue
        if run:
            out.append(run)
        run = [bit]
    if run:
        out.append(run)
    return ",".join(f"{r[-1]}:{r[0]}" if len(r) > 1 else str(r[0]) for r in reversed(out))


def x_sources(dump, outputs, release, watch=None, qualified=None):
    """(failing step, X output bits there, register bits X at every step from `release` to it).

    The failing step is the first step from `release` at which a watched output
    (default: every output) has an X bit that its proof assertion rejects: a
    payload in `qualified` ({payload: (strobe, active level)}) may be X while its
    strobe is known and inactive. A witness can run past the violation; without
    one, the failing step is the last step."""
    ids, changes, unit = parse_vcd(dump)
    if not changes:
        return None, {}, {}
    period = _step_units(unit)
    last = max(changes[-1][0] // period - 1, 0)
    # Each step: inputs applied at the step start, the rising edge half a period later.
    samples = {step: at(changes, step * period + period // 2 - 1) for step in range(last + 1)}
    root = min((scope for entries in ids.values() for scope, *_ in entries), key=len)
    output_names = {name for name, _ in outputs}
    watched = set(watch) & output_names if watch else output_names
    qualified = qualified or {}
    ports = [(ident, name, width) for ident, entries in ids.items() for scope, name, width, _ in entries
             if scope == root and name.partition("[")[0] in watched]
    strobes = {name.partition("[")[0]: ident for ident, entries in ids.items()
               for scope, name, _, _ in entries if scope == root}

    def violates(step, ident, name, width):
        if not _bits(name, width, samples[step].get(ident)):
            return False
        strobe = qualified.get(name.partition("[")[0])
        if strobe is None or strobe[0] not in strobes:
            return True
        value = samples[step].get(strobes[strobe[0]], "x")
        return value not in ("0", "1") or int(value) == int(bool(strobe[1]))

    failing = next((step for step in range(min(release, last), last + 1)
                    if any(violates(step, *port) for port in ports)), last)
    x_out = {}
    for ident, name, width in ports:
        bits = _bits(name, width, samples[failing].get(ident))
        if bits:
            x_out[name.partition("[")[0]] = _ranges(bits)
    window = [samples[k] for k in range(min(release, failing), failing + 1)]
    candidates = {}
    for ident, entries in ids.items():
        for scope, name, width, kind in entries:
            if kind in _STATE_TYPES:
                always = set.intersection(*(_bits(name, width, values.get(ident)) for values in window))
                if always:
                    candidates[".".join([*scope[len(root):], name.partition("[")[0]])] = _ranges(always)
    return failing, x_out, dict(sorted(candidates.items()))


def replay(proof, directory, commands, files, top, parameters, inputs, outputs, levels, reset_steps,
           watch=None, qualified=None):
    """Run the replay for the first failing witness under `proof`; returns the report dict (or None)."""
    traces = sorted(path for path in Path(proof).glob("engine_*/trace.vcd"))
    if not traces:
        return None
    directory = Path(directory)
    # Signals the proof made visible with `expose` are hierarchical names, not ports of `top`.
    outputs = [(name, width) for name, width in outputs if "." not in name]
    steps, clocks, missing = witness_inputs(traces[0], inputs)
    report = {"witness": str(traces[0]), "steps": len(steps), "clocks": clocks,
              "inputs_not_in_witness": missing, "replayed": False}
    if not steps or missing or not clocks:
        report["detail"] = "witness replay not formed: " + (
            "the witness has no steps" if not steps else
            "inputs missing from the witness: " + ", ".join(missing) if missing else
            "no input toggles within a witness step (no clock to drive)")
    else:
        bench = directory / TESTBENCH
        bench.write_text(testbench(top, inputs, outputs, steps, clocks, levels, reset_steps, parameters))
        includes = sorted({f"-I{Path(path).parent}" for path in files})
        built = commands.run(["iverilog", "-g2012", "-o", directory / "witness_replay.vvp",
                              "-s", "vibeic_witness_replay_tb", *includes, *map(str, files), bench], cwd=directory)
        ran = (commands.run(["vvp", "-n", directory / "witness_replay.vvp"], cwd=directory)
               if built is not None and built.returncode == 0 else None)
        dump = directory / DUMP
        if ran is None or ran.returncode != 0 or not dump.is_file():
            report["detail"] = "witness replay not run: Icarus Verilog " + (
                "is unavailable" if built is None else "could not build or run the testbench")
        else:
            failing, x_out, candidates = x_sources(dump, outputs, reset_steps, watch, qualified)
            report.update(replayed=True, failing_step=failing, x_outputs=x_out, x_source_candidates=candidates)
            shown = "; ".join(f"{name}[{bits}]" for name, bits in list(candidates.items())[:12])
            report["detail"] = (
                (f"witness replay (4-state simulation) reproduces X on "
                 + ", ".join(f"{name}[{bits}]" for name, bits in sorted(x_out.items()))
                 if x_out else "witness replay (4-state simulation) does not show the failing output X "
                 "(simulation resolves X-valued conditions to one side; not evidence of a clean design)")
                + f" at step {failing}; {len(candidates)} register(s) X at every step from reset release to it"
                + (f": {shown}" + (" ..." if len(candidates) > 12 else "") if candidates else ""))
    (directory / REPORT).write_text(json.dumps(report, indent=2) + "\n")
    return report
