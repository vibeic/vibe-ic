#!/usr/bin/env python3
"""Calibrate an analog measurement bench on an independent ideal reference.

A bench is calibrated when, run on a reference whose answer is known
independently of the bench, it recovers that answer.

* Sampled-data loop (incremental delta-sigma capture): the reference is
  Schreier's ``simulateDSM`` (python-deltasigma) driven by the bench's own
  held input through the declared loop equations. The criterion is equality:
  the native value is the number of recovered decisions that differ from the
  reference bitstream.
* Continuous ``.meas`` bench (explicit OP/DC/AC bindings): the delivered DUT
  is replaced by an ideal linear reference (every port pair and every port to
  ground joined by an ideal voltage-controlled current source of
  ``REFERENCE_GM``) and the same bench is re-run. The known answer is the
  nodal-analysis solution of that linear circuit. A measurement agrees when
  it lies within the simulator's own acceptance tolerance as the simulator
  reports it for that run (ngspice ``option``: reltol, vntol, abstol;
  Kundert, The Designer's Guide to SPICE, App. A): per node
  ``reltol*max(|measured|, |known|) + vntol`` (currents ``+ abstol``);
  derived expressions get the first-order propagation of those per-node
  bounds. The native value is the number of measurements outside it.

No bound of our own is applied. Missing reference tooling, an unsupported
bench element/expression or an unreadable solver tolerance is NOT_MEASURED.
"""
from __future__ import annotations

import argparse
import ast
import cmath
import json
import math
import re
import sys
from pathlib import Path

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

# Element value of the ideal reference network (1 kOhm equivalent). It is a
# stimulus-side constant of the reference circuit, never a bound.
REFERENCE_GM = 1e-3
_TOLERANCE = {key: re.compile(r"(?im)^\s*" + key + r"\s*\([^)]*\)\s*=\s*([-+0-9.eE]+)\s*$")
              for key in ("reltol", "vntol", "abstol")}
_SUFFIX = {"t": 1e12, "g": 1e9, "meg": 1e6, "k": 1e3, "mil": 25.4e-6, "m": 1e-3,
           "u": 1e-6, "n": 1e-9, "p": 1e-12, "f": 1e-15}
_PROBE = re.compile(r"(?i)\b(vdb|vm|v|i)\s*\(\s*([^()]+?)\s*\)|@(\w+)\[(\w+)\]")


class Unsupported(ValueError):
    """The ideal reference cannot state a known answer for this bench."""


# ---------------------------------------------------------------- sampled-data loop
def loop_abcd(model: dict):
    """The declared loop equations as a simulateDSM ABCD matrix.

    x[n+1] = A x[n] + b u[n] + g d[n], d[n] = v[n-D],
    y[n] = c.x[n] + c0 u[n] - k0 v[n-1], v[n] = Q(y[n]).
    Delayed decisions are carried as extra states; nothing is fitted.
    """
    import numpy as np
    from analog_incremental_decimator import validate_loop_model
    model = validate_loop_model(model)
    A, b, g = model["transition"], model["input_vector"], model["feedback_vector"]
    c, c0, k0 = model["feedforward_weights"], model["input_feedforward"], model["feedback_compensation"]
    delay, order = model["feedback_delay_clocks"], len(b)
    extra = max(delay, 1 if k0 else 0)
    size = order + extra
    abcd = np.zeros((size + 1, size + 2))
    abcd[:order, :order] = A
    abcd[:order, size] = b
    if delay == 0:
        abcd[:order, size + 1] = g
    else:
        abcd[:order, order + delay - 1] = g
    if extra:
        abcd[order, size + 1] = 1.0
        for k in range(1, extra):
            abcd[order + k, order + k - 1] = 1.0
    abcd[size, :order] = c
    if k0:
        abcd[size, order] = -k0
    abcd[size, size] = c0
    return abcd


def incremental_calibration(record: dict, decoded: dict) -> dict:
    """Recovered decisions of the first native conversion vs simulateDSM."""
    out = {"status": "NOT_MEASURED", "metric": "known_stimulus_calibration", "unit": "count",
           "criterion": "equality: recovered decisions vs simulateDSM bitstream (min 0, max 0)",
           "reference": "python-deltasigma simulateDSM (Schreier Delta-Sigma Toolbox) on the declared loop"}
    try:
        import numpy as np
        try:
            import deltasigma
        except ImportError as exc:
            out["detail"] = "independent reference unavailable: python-deltasigma (module deltasigma) is not installed: " + str(exc)
            return out
        declaration = record["incremental_decode"]
        model = declaration["loop_model"]
        levels = [float(x) for x in model["quantizer_levels"]]
        nlev = len(levels)
        if levels != [float(x) for x in range(-nlev + 1, nlev, 2)]:
            raise Unsupported("declared quantizer levels are not the simulateDSM alphabet")
        thresholds = model.get("quantizer_thresholds")
        if thresholds is not None and [float(x) for x in thresholds] != [(x + z) / 2 for x, z in zip(levels, levels[1:])]:
            raise Unsupported("declared quantizer thresholds are not the mid-points simulateDSM uses")
        conversions = decoded.get("conversions") or []
        if not conversions or "decisions" not in conversions[0]:
            raise Unsupported("the bench recovered no complete conversion with its sampled decisions")
        conversion = conversions[0]
        recovered = [float(x) for x in conversion["decisions"]]
        voltages = record["settings"]["nominal_condition"]["voltages"]
        high, low = float(voltages["reference_high_v"]["value"]), float(voltages["reference_low_v"]["value"])
        scale = float(model["normalization"]["full_scale_over_reference"])
        if not high > low or not scale > 0:
            raise Unsupported("declared reference potentials/normalization are not usable")
        # Declared normalization: relative to the common mode (the reference
        # midpoint), divided by the DAC full scale.
        u = (float(conversion["input_v"]) - (high + low) / 2) / ((high - low) / 2 * scale)
        count = declaration.get("active_transfers")
        count = count if type(count) is int and count > 0 else len(recovered)
        abcd = loop_abcd(model)
        v = np.asarray(deltasigma.simulateDSM(u * np.ones(count), abcd, nlev=nlev)[0]).reshape(-1)
        reference = [float(x) for x in v]
        pairs = list(zip(recovered, reference))
        mismatches = sum(a != b for a, b in pairs) + abs(len(recovered) - len(reference))
        first = next((i for i, (a, b) in enumerate(pairs) if a != b), None)
        out.update(status="PASS" if mismatches == 0 else "FAIL", value=mismatches,
                   detail=f"{mismatches} of {len(reference)} decisions differ from the ideal reference",
                   normalized_input=u, held_input_v=conversion["input_v"], abcd=abcd.tolist(),
                   recovered="".join("1" if x > 0 else "0" for x in recovered),
                   expected="".join("1" if x > 0 else "0" for x in reference),
                   first_difference_index=first,
                   deltasigma_version=getattr(deltasigma, "__version__", None),
                   deltasigma_path=str(Path(deltasigma.__file__).resolve().parent))
        return out
    except (Unsupported, KeyError, TypeError, ValueError, IndexError) as exc:
        out["detail"] = "calibration not measured: " + str(exc)
        return out


# ---------------------------------------------------------------- continuous .meas bench
def spice_number(token: str) -> float:
    match = re.fullmatch(r"(?i)([-+]?(?:\d+\.?\d*|\.\d+)(?:e[-+]?\d+)?)(meg|mil|[tgkmunpf])?[a-z]*", token)
    if not match:
        raise Unsupported("not a numeric value: " + token)
    return float(match.group(1)) * _SUFFIX.get((match.group(2) or "").lower(), 1.0)


def _logical_lines(text: str) -> list[str]:
    lines = []
    for raw in text.splitlines():
        line = raw.split(";")[0].rstrip()
        if not line.strip() or line.lstrip().startswith("*"):
            continue
        if line.lstrip().startswith("+") and lines:
            lines[-1] += " " + line.lstrip()[1:]
        else:
            lines.append(line.strip())
    return lines


def subcircuit_ports(netlist_text: str) -> dict:
    return {line.split()[1].casefold(): [p for p in line.split()[2:] if "=" not in p]
            for line in _logical_lines(netlist_text) if line.lower().startswith(".subckt ")}


def _mesh(count: int):
    """Positional port pairs (and port-to-ground) of the reference mesh."""
    for i in range(count):
        for j in list(range(i + 1, count)) + [None]:
            yield i, j


def reference_netlist(name: str, ports: list[str]) -> str:
    """Ideal linear stand-in with the DUT's name and port count."""
    pins = [f"p{i + 1}" for i in range(len(ports))]
    lines = [f"* ideal calibration reference for {name}: VCCS mesh, gm={REFERENCE_GM:g} S",
             f".subckt {name} {' '.join(pins)}"]
    for count, (i, j) in enumerate(_mesh(len(pins)), 1):
        a, b = pins[i], pins[j] if j is not None else "0"
        lines.append(f"gref{count} {a} {b} {a} {b} {REFERENCE_GM:g}")
    return "\n".join(lines + [".ends", ""])


def _source(tokens: list[str]) -> tuple[float, complex]:
    dc, ac, rest = 0.0, 0j, [t.lower() for t in tokens]
    i = 0
    while i < len(rest):
        if rest[i] == "dc":
            dc, i = spice_number(rest[i + 1]), i + 2
        elif rest[i] == "ac":
            magnitude, phase, i = spice_number(rest[i + 1]), 0.0, i + 2
            if i < len(rest) and re.match(r"[-+.\d]", rest[i]):
                phase, i = spice_number(rest[i]), i + 1
            ac = cmath.rect(magnitude, math.radians(phase))
        elif i == 0:
            dc, i = spice_number(rest[0]), 1
        else:
            raise Unsupported("source form has no ideal analytic reference: " + " ".join(tokens))
    return dc, ac


def bench_elements(template_text: str, dut: str, ports: list[str]) -> list[tuple]:
    """Top-level bench elements with the DUT instance expanded to the reference."""
    text = re.sub(r"(?ims)^\s*\.control\b.*?^\s*\.endc\b[^\n]*", "", template_text)
    text = re.sub(r"(?ims)^\s*\.subckt\b.*?^\s*\.ends\b[^\n]*", "", text)
    elements = []
    for line in _logical_lines(text):
        tokens = line.split()
        if tokens[0].startswith("."):
            continue
        kind, name = tokens[0][0].lower(), tokens[0].lower()
        if kind in "rcl":
            elements.append((kind, name, tokens[1], tokens[2], spice_number(tokens[3])))
        elif kind in "vi":
            elements.append((kind, name, tokens[1], tokens[2], *_source(tokens[3:])))
        elif kind in "eg":
            elements.append((kind, name, *tokens[1:5], spice_number(tokens[5])))
        elif kind == "x" and tokens[-1].casefold() == dut.casefold():
            nets = tokens[1:-1]
            if len(nets) != len(ports):
                raise Unsupported("DUT instance does not match the subcircuit ports")
            for count, (i, j) in enumerate(_mesh(len(nets)), 1):
                a, b = nets[i], nets[j] if j is not None else "0"
                elements.append(("g", f"{name}.gref{count}", a, b, a, b, REFERENCE_GM))
        else:
            raise Unsupported("bench element has no ideal analytic reference: " + tokens[0])
    return elements


def solve(elements: list[tuple], *, mode: str, frequency: float = 0.0, sweep: tuple | None = None) -> dict:
    """Modified nodal analysis of the linear bench (OP/DC: DC sources; AC: AC sources)."""
    import numpy as np
    ground = {"0", "gnd"}
    nodes = sorted({n.lower() for e in elements for n in (e[2:6] if e[0] in "eg" else e[2:4])} - ground)
    index = {n: i for i, n in enumerate(nodes)}
    branches = [e[1] for e in elements if e[0] in "ve" or (e[0] == "l" and mode != "AC")]
    size = len(nodes) + len(branches)
    matrix = np.zeros((size, size), dtype=complex)
    rhs = np.zeros(size, dtype=complex)
    omega = 2 * math.pi * frequency

    def node(n):
        return index.get(n.lower())

    def stamp(a, b, y):
        for p, q, s in ((a, a, 1), (b, b, 1), (a, b, -1), (b, a, -1)):
            if node(p) is not None and node(q) is not None:
                matrix[node(p), node(q)] += s * y

    for e in elements:
        kind, name = e[0], e[1]
        if kind == "r":
            stamp(e[2], e[3], 1 / e[4])
        elif kind == "c" and mode == "AC":
            stamp(e[2], e[3], 1j * omega * e[4])
        elif kind == "l" and mode == "AC":
            stamp(e[2], e[3], 1 / (1j * omega * e[4]))
        elif kind == "g":
            for out, s_out in ((e[2], 1), (e[3], -1)):
                for ctl, s_ctl in ((e[4], 1), (e[5], -1)):
                    if node(out) is not None and node(ctl) is not None:
                        matrix[node(out), node(ctl)] += s_out * s_ctl * e[6]
        elif kind == "i":
            value = (sweep[1] if sweep and sweep[0] == name else e[4]) if mode != "AC" else e[5]
            for n, s in ((e[2], -1), (e[3], 1)):
                if node(n) is not None:
                    rhs[node(n)] += s * value
        if name in branches:
            k = len(nodes) + branches.index(name)
            for n, s in ((e[2], 1), (e[3], -1)):
                if node(n) is not None:
                    matrix[node(n), k] += s
                    matrix[k, node(n)] += s
            if kind == "v":
                rhs[k] = (sweep[1] if sweep and sweep[0] == name else e[4]) if mode != "AC" else e[5]
            elif kind == "e":
                for n, s in ((e[4], -1), (e[5], 1)):
                    if node(n) is not None:
                        matrix[k, node(n)] += s * e[6]
    solution = np.linalg.solve(matrix, rhs)
    values = {("v", n): solution[i] for n, i in index.items()}
    values.update({("i", b): solution[len(nodes) + k] for k, b in enumerate(branches)})
    for e in elements:
        if e[0] in "vi":
            value = (sweep[1] if sweep and sweep[0] == e[1] else e[4]) if mode != "AC" else e[5]
            values[("param", e[1], "current" if e[0] == "i" else "dc")] = value
    return values


def _probe_key(match):
    function, argument, device, field = match.groups()
    if device:
        return ("param", device.lower(), field.lower())
    function = function.lower()
    if function == "i":
        return ("i", argument.strip().lower())
    nodes = [n.strip().lower() for n in argument.split(",")]
    if len(nodes) > 2 or (function != "v" and len(nodes) != 1):
        raise Unsupported("probe form is not supported: " + match.group(0))
    return (function, *nodes)


def _compile(expression: str):
    probes, names = [], {}

    def replace(match):
        key = _probe_key(match)
        if key not in names:
            names[key] = f"p{len(names)}"
            probes.append(key)
        return names[key]

    text = _PROBE.sub(replace, expression)
    tree = ast.parse(text, mode="eval")
    allowed = (ast.Expression, ast.BinOp, ast.UnaryOp, ast.Add, ast.Sub, ast.Mult, ast.Div,
               ast.USub, ast.UAdd, ast.Name, ast.Load, ast.Constant)
    if any(not isinstance(node, allowed) for node in ast.walk(tree)) or any(
            isinstance(node, ast.Constant) and not isinstance(node.value, (int, float)) for node in ast.walk(tree)):
        raise Unsupported("expression has no ideal analytic reference: " + expression)
    return compile(tree, "<expression>", "eval"), probes, names


def _base(key):
    """The solved quantity a probe reads and its tolerance class."""
    if key[0] == "param":
        return None
    if key[0] == "i":
        return ("i", key[1]), "current"
    return (("v", key[1]) if len(key) == 2 else ("vdiff", key[1], key[2])), "voltage"


def _probe_value(key, base_values):
    if key[0] == "param":
        return base_values[key]
    if key[0] == "i":
        return base_values[("i", key[1])]
    value = base_values[("v", key[1])] if len(key) == 2 else base_values[("vdiff", key[1], key[2])]
    if key[0] == "vdb":
        return 20 * math.log10(abs(value)) if abs(value) > 0 else float("-inf")
    if key[0] == "vm":
        return abs(value)
    return value


def known_value(expression: str, solution: dict, tolerances: dict | None = None) -> dict:
    """The analytic value of a native expression and its solver-tolerance bound."""
    code, probes, names = _compile(expression)
    ground = {"0", "gnd"}

    def voltage(n):
        return 0j if n in ground else solution[("v", n)]

    base = {}
    for key in probes:
        if key[0] == "param":
            if key not in solution:
                raise Unsupported("parameter has no reference value: " + str(key))
            base[key] = solution[key]
        elif key[0] == "i":
            if ("i", key[1]) not in solution:
                raise Unsupported("branch current has no reference value: " + key[1])
            base[("i", key[1])] = solution[("i", key[1])]
        elif len(key) == 2:
            if key[1] not in ground and ("v", key[1]) not in solution:
                raise Unsupported("node has no reference value: " + key[1])
            base[("v", key[1])] = voltage(key[1])
        else:
            base[("vdiff", key[1], key[2])] = voltage(key[1]) - voltage(key[2])

    def evaluate(values):
        result = eval(code, {"__builtins__": {}}, {names[key]: _probe_value(key, values) for key in probes})
        if isinstance(result, complex):
            if abs(result.imag) > 1e-12 * max(1.0, abs(result.real)):
                raise Unsupported("expression is complex at the reference point: " + expression)
            result = result.real
        return float(result)

    value = evaluate(base)
    if not math.isfinite(value):
        raise Unsupported("expression is not finite at the reference point: " + expression)
    row = {"known": value}
    if tolerances is None:
        return row
    floors = {"voltage": tolerances["vntol"], "current": tolerances["abstol"]}
    single = re.fullmatch(r"\s*(v|i)\s*\(\s*[^(),]+\s*\)\s*", expression, re.I) is not None
    if single:
        row["bound_kind"] = "per_node"
        row["floor"] = floors[_base(probes[0])[1]]
        return row
    terms = []
    for key in base:
        if key[0] == "param":
            continue
        klass = "current" if key[0] == "i" else "voltage"
        x = base[key]
        tol = tolerances["reltol"] * abs(x) + floors[klass]
        scale = (1 + tol / abs(x)) if abs(x) > 0 else None
        up, down = dict(base), dict(base)
        up[key], down[key] = (x * scale, x / scale) if scale else (x + tol, x - tol)
        if key[0] == "vdiff":
            # A difference probe is two node quantities, each with its own bound.
            a, b = voltage(key[1]), voltage(key[2])
            tol = (tolerances["reltol"] * abs(a) + floors[klass]) + (tolerances["reltol"] * abs(b) + floors[klass])
            up[key], down[key] = x + tol, x - tol
        step = abs(up[key] - x) + abs(x - down[key])
        derivative = abs(evaluate(up) - evaluate(down)) / step if step else 0.0
        terms.append(derivative * tol)
    row.update(bound_kind="first_order_propagation", propagated_bound=math.fsum(terms))
    return row


def solver_tolerances(transcript: str) -> dict:
    found = {}
    for key, pattern in _TOLERANCE.items():
        values = pattern.findall(transcript)
        if values:
            found[key] = float(values[-1])
    return found


def grade(measured: float, row: dict, tolerances: dict) -> dict:
    known = row["known"]
    if row["bound_kind"] == "per_node":
        bound = tolerances["reltol"] * max(abs(measured), abs(known)) + row["floor"]
    else:
        bound = row["propagated_bound"]
    error = abs(measured - known)
    return {"measured": measured, "known": known, "error": error, "bound": bound,
            "bound_kind": row["bound_kind"], "agrees": error <= bound}


def calibrate_bound_study(project: Path, netlist: Path, template: Path, bindings: dict,
                          destination: Path, run) -> dict:
    import analog_bound_measurements as bound
    result = {"status": "NOT_MEASURED", "metric": "known_stimulus_calibration", "unit": "count",
              "criterion": "solver acceptance tolerance reported by the run (ngspice reltol/vntol/abstol; "
                           "Kundert, The Designer's Guide to SPICE, App. A)",
              "reference": f"ideal VCCS mesh (gm={REFERENCE_GM:g} S) in place of the DUT; nodal-analysis answer",
              "rows": []}
    destination.mkdir(parents=True, exist_ok=True)
    try:
        source = bound.contextual_template(template.read_text(), template.parent)
        includes = [m for m in re.finditer(r'(?im)^\s*\.inc(?:lude)?\s+"?([^"\s]+)"?\s*$', source)
                    if Path(m.group(1)).resolve() == netlist.resolve()]
        if len(includes) != 1:
            raise Unsupported("the bench does not include the delivered DUT exactly once")
        ports = subcircuit_ports(netlist.read_text())
        instances = [line.split() for line in _logical_lines(source) if line.lower().startswith("x")]
        duts = {row[-1].casefold() for row in instances if row[-1].casefold() in ports}
        if len(duts) != 1:
            raise Unsupported("the bench does not instantiate exactly one delivered subcircuit")
        dut = duts.pop()
        reference = destination / "reference_dut.sp"
        reference.write_text(reference_netlist(dut, ports[dut]))
        match = includes[0]
        reference_template = destination / "reference_bench.sp"
        reference_template.write_text(source[:match.start()] + f'.include "{reference}"' + source[match.end():])
        elements = bench_elements(reference_template.read_text(), dut, ports[dut])
        analysis = bindings.get("analysis") or {}
        kind = str(analysis.get("kind", "")).upper()
        native = bound.run_measurements(project, reference, reference_template, bindings,
                                        destination / "native", run, controls=["option"])
        result["native"] = {"status": native.get("status"), "detail": native.get("detail"),
                            "deck": (native.get("native_inputs") or {}).get("deck"),
                            "log": next((e.get("log") for e in native.get("executions") or []), None)}
        result["outputs"] = [str(reference), str(reference_template), *(native.get("outputs") or [])]
        if native.get("status") != "PASS":
            raise Unsupported("the bench did not complete on the reference: " + str(native.get("detail")))
        transcript = "\n".join(Path(e["log"]).read_text(errors="replace")
                               for e in native.get("executions") or [] if e.get("log"))
        tolerances = solver_tolerances(transcript)
        result["solver_tolerances"] = tolerances
        if set(tolerances) != set(_TOLERANCE):
            raise Unsupported("the run reported no readable solver tolerance (reltol, vntol, abstol)")
        mismatches = 0
        for name, binding in bindings["measurements"].items():
            analysis_kind = str(binding.get("analysis", kind)).upper()
            if analysis_kind == "OP":
                solution = solve(elements, mode="OP")
            elif analysis_kind == "DC":
                point = binding.get("at")
                if point in ("first", "last"):
                    point = analysis["start"] if point == "first" else analysis["stop"]
                solution = solve(elements, mode="DC", sweep=(str(analysis["source"]).lower(), float(point)))
            elif analysis_kind == "AC":
                solution = solve(elements, mode="AC", frequency=float(binding["frequency_hz"]))
            else:
                raise Unsupported("analysis has no ideal analytic reference: " + analysis_kind)
            row = known_value(binding["expression"], solution, tolerances)
            measured = native["measurements"].get(name.casefold())
            if measured is None:
                raise Unsupported("the reference run reported no value for " + name)
            graded = {"name": name, "expression": binding["expression"], "analysis": analysis_kind,
                      **grade(float(measured), row, tolerances)}
            mismatches += not graded["agrees"]
            result["rows"].append(graded)
        result.update(status="PASS" if mismatches == 0 else "FAIL", value=mismatches,
                      detail=(f"{mismatches} of {len(result['rows'])} measurements outside the solver tolerance; "
                              "bound = solver tolerance declared in the deck (Kundert, Designer's Guide to SPICE, "
                              f"App. A): reltol={tolerances['reltol']:g}, vntol={tolerances['vntol']:g} V, "
                              f"abstol={tolerances['abstol']:g} A"))
    except (Unsupported, OSError, KeyError, TypeError, ValueError, ZeroDivisionError, SyntaxError) as exc:
        result["detail"] = "calibration not measured: " + str(exc)
    except Exception as exc:  # numpy.linalg.LinAlgError: singular reference circuit
        if type(exc).__name__ != "LinAlgError":
            raise
        result["detail"] = "calibration not measured: singular reference circuit: " + str(exc)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("--netlist", type=Path, required=True)
    parser.add_argument("--testbench", type=Path, required=True)
    parser.add_argument("--bindings", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--container", required=True)
    parser.add_argument("--image", required=True)
    args = parser.parse_args(argv)
    from analog_native_flow import NativeCommands
    from _atomic_artefact import write_json
    runner = NativeCommands(args.project, args.out, args.container, args.image)
    report = calibrate_bound_study(args.project.resolve(), args.netlist.resolve(), args.testbench.resolve(),
                                   json.loads(args.bindings.read_text()), args.out.resolve(), runner)
    report["bindings"] = str(args.bindings.resolve())
    write_json(args.out / "calibration.json", report, indent=2)
    print(json.dumps({"status": report["status"], "value": report.get("value"), "detail": report.get("detail"),
                      "result": str(args.out / "calibration.json")}))
    return {"PASS": 0, "FAIL": 1, "NOT_MEASURED": 2}[report["status"]]


if __name__ == "__main__":
    sys.exit(main())
