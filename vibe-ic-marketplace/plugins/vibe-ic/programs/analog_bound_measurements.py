#!/usr/bin/env python3
"""Run explicit source-bound OP/DC/AC/TRAN measurements on a delivered DUT.

The supplied testbench owns the stimulus and conditions. This producer
replaces analysis controls and can expose explicitly declared split-gate ports
in a separate, hash-bound diagnostic view. The delivered DUT is retained. Its
result covers those measurements, not whole-block or PVT acceptance.
"""
from __future__ import annotations

import argparse
import cmath
import ast
import hashlib
import json
import math
from pathlib import Path
import re
import sys

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import analog_meas_from_spec_gen as generator
import analog_native_sim as sim
import analog_real_corner_sweep as sweep
from _atomic_artefact import write_json


_OPTION_REPORT = re.compile(r"(?ms)^\*+\s*\n\* Current simulation options \*\s*\n.*?^Default AS:[^\n]*$")


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def instrument_split_gate_view(original: str, declaration: dict, source_directory: Path | None = None) -> tuple[str, dict]:
    """Expose declared gate/sum ports without changing delivered device values."""
    if declaration.get('kind') != 'split_gate':
        raise ValueError("split-gate declaration kind is unsupported")
    lines = original.splitlines(keepends=True)
    headers = [(i, line.split()) for i, line in enumerate(lines)
               if line.lstrip().lower().startswith(".subckt ")]
    if len(headers) != 1:
        raise ValueError("split-gate view requires one flat delivered subcircuit")
    header_index, header = headers[0]
    cards = {line.split()[0].lower(): (i, line.split()) for i, line in enumerate(lines)
             if line.lstrip().lower().startswith("x")}
    if not cards or len(cards) != sum(line.lstrip().lower().startswith("x") for line in lines):
        raise ValueError("split-gate view requires unique delivered device names")
    gates, ports = declaration.get("gates"), declaration.get("ports")
    if not isinstance(gates, list) or not gates or not isinstance(ports, list) or not ports:
        raise ValueError("split-gate view requires explicit gate and port mappings")
    port_names = [p.get("node") for p in ports]
    top_names = [p.get("top_node") for p in ports]
    if any(not isinstance(p, str) or not re.fullmatch(r"[A-Za-z_]\w*", p)
           for p in port_names + top_names) or len(set(port_names)) != len(port_names) or len(set(top_names)) != len(top_names):
        raise ValueError("split-gate ports must have unique explicit node names")
    if set(port_names) & set(header[2:]):
        raise ValueError("split-gate view cannot duplicate original ports")
    model_indices = {}
    for name, (_, tokens) in cards.items():
        first_parameter = next((i for i, token in enumerate(tokens) if "=" in token), len(tokens))
        model_indices[name] = first_parameter - 1
    existing_nodes = {n for name, (_, tokens) in cards.items() for n in tokens[1:model_indices[name]]}
    used, new_nodes = set(), {}
    changes = []
    for gate in gates:
        name = str(gate.get("device", "")).lower()
        if name not in cards or name in used:
            raise ValueError("split-gate device is missing or repeated")
        used.add(name)
        index, tokens = cards[name]
        old, new = gate.get("source_node"), gate.get("probe_node")
        if gate.get("terminal") != "G" or gate.get("terminal_index") != 1 or model_indices[name] != 5:
            raise ValueError("split-gate mapping must identify the MOS G terminal")
        if tokens[2] != old or tokens[5] != gate.get("model"):
            raise ValueError("split-gate original gate/model does not match the delivered card")
        if new not in port_names or new in existing_nodes:
            raise ValueError("split-gate probe must be a new exposed node")
        if new in new_nodes and new_nodes[new] != old:
            raise ValueError("split-gate probe cannot join different original gate nodes")
        new_nodes[new] = old
        changed = tokens.copy()
        changed[2] = new
        lines[index] = " ".join(changed) + "\n"
        changes.append({"device": name, "terminal": "G", "source_node": old, "probe_node": new})
    if set(port_names) - existing_nodes - set(new_nodes):
        raise ValueError("split-gate view exposes an undeclared new physical node")
    lines[header_index] = " ".join(header + port_names) + "\n"
    view = "".join(lines)
    view_cards = {line.split()[0].lower(): line.split() for line in view.splitlines()
                  if line.lstrip().lower().startswith("x")}
    reconnected = {name: row.copy() for name, row in view_cards.items()}
    for change in changes:
        reconnected[change["device"]][2] = change["source_node"]
    if reconnected != {name: row for name, (_, row) in cards.items()}:
        raise ValueError("split-gate reconnection differs from delivered device cards")
    mapping = [{"device": name, "original_pins": row[1:model_indices[name]],
                "view_pins": view_cards[name][1:model_indices[name]],
                "model_and_parameters": row[model_indices[name]:]} for name, (_, row) in cards.items()]
    if source_directory is not None:
        view = contextual_template(view, source_directory)
    return view, {'subcircuit': header[1], 'original_ports': header[2:], 'ports': ports, 'model_include_base': str(source_directory) if source_directory is not None else None, 'changes': changes, 'device_count': len(cards), 'all_device_mapping': mapping, 'reconnection': 'EXACT_ALL_DELIVERED_DEVICE_CARDS', 'scope': 'diagnostic view only'}


def validate_split_gate_reconnection(original: str, view: str, declaration: dict, source_directory: Path | None = None) -> dict:
    expected, audit = instrument_split_gate_view(original, declaration, source_directory)
    if view != expected:
        raise ValueError("split-gate view contains wrong or additional changes")
    return audit


def _split_gate_template(text: str, netlist: Path, view_path: Path, declaration: dict, audit: dict) -> str:
    lines = text.splitlines()
    includes = instances = 0
    for i, line in enumerate(lines):
        match = re.match(r'^\s*\.include\s+[\"\x27]?([^\"\x27\s]+)[\"\x27]?\s*$', line, re.I)
        if match and Path(match[1]).resolve() == netlist.resolve():
            lines[i] = '.include "' + str(view_path.resolve()) + '"'
            includes += 1
        tokens = line.split()
        if tokens and tokens[0].casefold() == str(declaration.get("instance", "")).casefold():
            if len(tokens) != len(audit["original_ports"]) + 2 or tokens[-1] != audit["subcircuit"]:
                raise ValueError("split-gate template instance differs from original subcircuit ports")
            lines[i] = " ".join(tokens[:-1] + [p["top_node"] for p in audit["ports"]] + tokens[-1:])
            instances += 1
    if includes != 1 or instances != 1:
        raise ValueError("split-gate template needs one exact delivered include and instance")
    return "\n".join(lines) + "\n"


def consumed_input_views(project: Path, deck: Path) -> dict:
    """Hash the native deck's selected .lib and transitive include inputs."""
    from analog_mc_yield_run import _statistical_closure
    deck = Path(deck).resolve()
    _text, files = _statistical_closure(Path(project).resolve(), deck, None)
    return {"include:" + row["path"]: {'path': row['path']}
            for row in files if Path(row["path"]) != deck}


def contextual_template(text: str, directory: Path) -> str:
    """Keep include resolution when the derived deck lives elsewhere."""
    pattern = re.compile(r'''(?im)^(\s*\.(include|inc|lib)\s+)(?:"([^"]+)"|'([^']+)'|(\S+))([^\n]*)$''')
    def replace(match):
        name = next(value for value in match.group(3, 4, 5) if value is not None)
        # An inline `.lib section` is a section declaration, not a filename.
        if match.group(2).casefold() == "lib" and not match.group(6).strip():
            return match.group(0)
        path = Path(name)
        if path.is_absolute() or "$" in name:
            return match.group(0)
        return match.group(1) + '"' + str((directory / path).resolve()) + '"' + match.group(6)
    return pattern.sub(replace, text)


def measurement_commands(name: str, binding: dict, start_s: float, stop_s: float):
    """Bind TRAN locally while retaining the current shared generator for OP/DC/AC."""
    if not isinstance(binding, dict):
        raise ValueError("measurement name/binding is invalid")
    if str(binding.get("analysis", "")).upper() != "TRAN":
        return generator.measurement_commands(name, binding)
    if not re.fullmatch(r"[A-Za-z_]\w*", name):
        raise ValueError("measurement name/binding is invalid")
    expression = binding.get("expression")
    if not isinstance(expression, str) or not expression.strip():
        raise ValueError("explicit TRAN analysis and native expression required")
    if any(char in expression for char in "\r\n;"):
        raise ValueError("measurement expression must be a single native expression")
    statistic = str(binding.get("statistic", "")).upper()
    first, last = binding.get("from_s"), binding.get("to_s")
    if statistic not in ("AVG", "RMS", "MAX", "MIN", "INTEG"):
        raise ValueError("explicit native TRAN statistic required")
    if any(isinstance(value, bool) or not isinstance(value, (int, float))
           or not math.isfinite(value) for value in (first, last)) or not first < last:
        raise ValueError("finite nonempty TRAN measurement window required")
    if first < start_s or last > stop_s:
        raise ValueError("TRAN measurement window exceeds the retained analysis interval")
    vector = "bound_" + name
    return ([f"let {vector} = {expression}",
             f"meas TRAN {name} {statistic} {vector} FROM={first:.17g} TO={last:.17g}"],
            "TRAN")


def emit_deck(template: str, bindings: dict, capture_path: Path | None = None, controls=()) -> str:
    analysis = bindings.get("analysis")
    if not isinstance(analysis, dict):
        raise ValueError("explicit analysis required")
    temperature = analysis.get("temperature_c")
    if temperature is not None and (isinstance(temperature, bool) or
            not isinstance(temperature, (int, float)) or not math.isfinite(temperature) or
            temperature <= -273.15):
        raise ValueError("analysis temperature_c must be finite and above absolute zero")
    kind = str(analysis.get("kind", "")).upper()
    if kind == "OP":
        command = "op"
    elif kind == "TRAN":
        step, stop, start = (analysis.get("step_s"), analysis.get("stop_s"),
                             analysis.get("start_s", 0.0))
        if any(isinstance(value, bool) or not isinstance(value, (int, float))
               or not math.isfinite(value) for value in (step, stop, start)) or not (
                   step > 0 and 0 <= start < stop):
            raise ValueError("positive finite TRAN step/stop and retained start interval required")
        command = f"tran {step:.17g} {stop:.17g} {start:.17g}"
    elif kind in ("DC", "AC"):
        source = analysis.get("source")
        values = [analysis.get(key) for key in ("start", "stop", "step")]
        if kind == "AC":
            values = [analysis.get(key) for key in ("points", "start_hz", "stop_hz")]
        if any(isinstance(value, bool) or not isinstance(value, (int, float))
               or not math.isfinite(value) for value in values):
            raise ValueError("explicit finite analysis range required")
        if kind == "DC":
            if not isinstance(source, str) or not re.fullmatch(r"[A-Za-z_]\w*", source) or not values[2] or (values[1] - values[0]) * values[2] <= 0:
                raise ValueError("DC source and directed nonempty sweep required")
            command = "dc " + source + " " + " ".join(format(value, ".17g") for value in values)
        else:
            if values[0] < 1 or int(values[0]) != values[0] or values[1] <= 0 or values[2] < values[1]:
                raise ValueError("AC points and positive frequency bounds required")
            command = f"ac dec {int(values[0])} {values[1]:.17g} {values[2]:.17g}"
    else:
        raise ValueError("only explicit OP/DC/AC/TRAN analysis is supported")
    measurements = bindings.get("measurements")
    if not isinstance(measurements, dict) or not measurements:
        raise ValueError("nonempty explicit measurement bindings required")
    execution = bindings.get("execution", {})
    if not isinstance(execution, dict):
        raise ValueError("execution settings must be an object")
    threads = execution.get("threads")
    if threads is not None and (isinstance(threads, bool) or not isinstance(threads, int) or threads < 1):
        raise ValueError("execution threads must be a positive integer")
    if execution.get("wait_policy") not in (None, "PASSIVE", "ACTIVE"):
        raise ValueError("execution wait_policy must be PASSIVE or ACTIVE")
    native_binary = execution.get("ngspice_bin")
    if native_binary is not None and (not isinstance(native_binary, str) or not Path(native_binary).is_absolute()):
        raise ValueError("execution ngspice_bin must be an absolute path")
    if execution.get("method") not in (None, "trap", "gear"):
        raise ValueError("execution method must be trap or gear")
    # spinit can set num_threads independently of OMP_NUM_THREADS. Set the
    # caller's scheduling choice in the actual derived native control block.
    commands = (["set numdgt=15"] if bindings.get("instrumentation") else [])
    commands += ([f"set num_threads={threads}"] if threads is not None else []) + [command]
    for name, binding in measurements.items():
        emitted, measure_kind = (measurement_commands(name, binding, start, stop)
                                 if kind == "TRAN" else
                                 generator.measurement_commands(name, binding))
        if measure_kind != kind:
            raise ValueError("measurement analysis differs from declared analysis")
        commands += emitted
    capture = bindings.get("capture", {})
    if not isinstance(capture, dict):
        raise ValueError("capture must map vector labels to native expressions")
    for name, expression in capture.items():
        emitted, _ = generator.measurement_commands(name, {"analysis": "OP", "expression": expression})
        commands.append(emitted[0])
    # Extra native controls of a caller (e.g. `option`, which prints the
    # solver tolerances the run used) follow the measurements.
    commands += list(controls)
    if capture:
        if capture_path is None:
            raise ValueError("capture destination required")
        if re.search(r"[\s;'\"]", str(capture_path)):
            raise ValueError("native wrdata capture path must be one unquoted filename token")
        commands += ["set wr_singlescale", "set wr_vecnames",
                     'wrdata ' + str(capture_path) + ' ' + " ".join("bound_" + name for name in capture)]
    # Retain every circuit/model/stimulus line; no inherited transient runs.
    body = re.sub(r"(?ims)^\s*\.control\b.*?^\s*\.endc\b[^\n]*", "", template)
    body = re.sub(r"(?im)^\s*\.(?:op|dc|ac|tran|noise|meas|measure)\b[^\n]*", "", body)
    body = re.sub(r"(?im)^\s*\.end\s*$", "", body)
    # An inherited .save restriction must retain the actual newly bound
    # probes too; otherwise a successful OP has no requested node vectors.
    probes = set()
    expressions = [binding.get("expression", "") for binding in measurements.values()] + list(capture.values())
    for expression in expressions:
        for function, nodes in re.findall(r"(?i)\b(v(?:db|p|m)?|i)\s*\(\s*([^()\s]+)\s*\)", expression):
            probes.update(("i(" + nodes + ")",) if function.casefold() == "i" else
                          ("v(" + node + ")" for node in nodes.split(",")))
    if probes:
        body += "\n.save " + " ".join(sorted(probes)) + "\n"
    if temperature is not None:
        body = re.sub(r"(?im)^\s*\.temp\b[^\n]*", "", body)
    # SPICE always treats line 1 as a title. Preserve an ordinary title, but
    # protect templates beginning with .include/.temp from losing that card.
    first, separator, remaining = body.partition("\n")
    if first.strip() and not first.lstrip().startswith(("*", ".", "+")):
        title, body = first, remaining
    else:
        title = "* Explicit native measurement"
    if temperature is not None:
        title += f"\n.temp {temperature:.17g}"
    if execution.get("method"):
        body = re.sub(r"(?im)^\s*\.options?\b[^\n]*", lambda match:
            re.sub(r"(?i)\bmethod\s*=\s*\S+", "", match[0]), body)
        body += "\n.options method=" + execution["method"] + "\n"
    numerical = execution.get("numerical_options", {})
    if not isinstance(numerical, dict) or set(numerical) - {"reltol", "vntol", "abstol"}:
        raise ValueError("numerical_options accepts reltol/vntol/abstol only")
    if any(isinstance(value, bool) or not isinstance(value, (int, float))
           or not math.isfinite(value) or value <= 0 for value in numerical.values()):
        raise ValueError("finite positive numerical accuracy settings required")
    if numerical:
        body += "\n.options " + " ".join(
            f"{key}={value:.17g}" for key, value in numerical.items()) + "\n"
    return title + "\n" + body.rstrip() + "\n.control\n" + "\n".join(commands) + "\n.endc\n.end\n"


def run_measurements(project: Path, netlist: Path, template: Path, bindings: dict,
                     destination: Path, run, *, controls=()) -> dict:
    destination.mkdir(parents=True, exist_ok=True)
    deck = destination / "measurements.sp"
    capture_path = destination / "curve.dat"
    text = contextual_template(template.read_text(), template.parent)
    delivered_netlist, instrumentation = netlist, None
    if bindings.get("instrumentation") is not None:
        try:
            declaration = bindings["instrumentation"]
            original = netlist.read_text()
            view, instrumentation = instrument_split_gate_view(original, declaration, netlist.parent)
            validate_split_gate_reconnection(original, view, declaration, netlist.parent)
            view_path = destination / "split_gate_view.sp"
            view_path.write_text(view)
            text = _split_gate_template(text, netlist, view_path, declaration, instrumentation)
            write_json(destination / "split_gate_mapping.json", instrumentation, indent=2)
            netlist = view_path
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            return {"status": "NOT_MEASURED", "detail": str(exc), "measurements": {}, "executions": [],
                    "native_inputs": {"delivered_netlist": {'path': str(delivered_netlist.resolve())}}}
    deck.write_text(emit_deck(text, bindings, capture_path, controls))
    status, detail, required = sim._validate_deck(netlist, deck,
        {"required_measurements": list(bindings.get("measurements", {})), "raw_measurement_labels": True})
    # A native .meas name alone does not establish that its vector is native:
    # e.g. AVG of ``let bound_x=1.2`` is still a fabricated DUT value. Reuse
    # the existing OP expression classifier for every explicit analysis kind.
    expression_controls = []
    for name, binding in bindings.get("measurements", {}).items():
        controls, _ = generator.measurement_commands(name,
            {"analysis": "OP", "expression": binding.get("expression")})
        expression_controls.extend(controls)
    bound_names = set(sim._measurement_names("\n".join(expression_controls), raw_labels=True))
    unbound = sorted(set(required) - bound_names)
    if status == "PASS" and unbound:
        status, detail = "NOT_MEASURED", "measurements lack native expressions: " + ", ".join(unbound)
    report = {"status": status, "detail": detail, "scope": "explicit native measurement bindings only",
              "native_inputs": {role: {'path': str(path.resolve())} for role, path in
                                (("netlist", netlist), ("testbench", template), ("deck", deck))},
              "bindings": bindings, "measurements": {}, "executions": []}
    if instrumentation is not None:
        report["instrumentation"] = instrumentation
        report["native_inputs"]["delivered_netlist"] = {'path': str(delivered_netlist.resolve())}
        report["native_inputs"]["split_gate_mapping"] = {'path': str((destination / 'split_gate_mapping.json').resolve())}
        report["native_inputs"]["instrumentation_producer"] = {'path': str(Path(__file__).resolve())}
    if status != "PASS":
        return report
    native_binary = (bindings.get("execution") or {}).get("ngspice_bin")
    if native_binary:
        selected = Path(native_binary)
        if not selected.is_file():
            report.update(status="NOT_MEASURED", detail="selected native ngspice binary is absent")
            return report
        report["native_inputs"]["native_binary"] = {'path': str(selected)}
    try:
        report["native_inputs"].update(consumed_input_views(project, deck))
    except (OSError, ValueError) as exc:
        report.update(status="NOT_MEASURED", detail="native model/include inputs unavailable: " + str(exc))
        return report
    scheduling = bindings.get("execution") or {}
    environment = []
    if scheduling.get("threads") is not None:
        environment.append("OMP_NUM_THREADS=" + str(scheduling["threads"]))
    if scheduling.get("wait_policy"):
        environment.append("OMP_WAIT_POLICY=" + scheduling["wait_policy"])
        if scheduling["wait_policy"] == "PASSIVE":
            environment.append("GOMP_SPINCOUNT=0")
    execution = run("@env" if environment else "@" + (native_binary or "ngspice"),
                    [*environment, native_binary or "ngspice", "-b", str(deck)] if environment else ["-b", str(deck)],
                    cwd=template.parent)
    report["executions"] = [execution]
    if isinstance(execution.get("native_init"), dict):
        report["native_inputs"]["native_init"] = execution["native_init"]
    text = sim._log_text(execution)
    values = {key.casefold(): value for key, value in sweep.native_meas_rows(text).items()}
    for match in re.finditer(r"(?m)^\s*MEAS\b(.*)$", text):
        for key, value in sweep._KV_RE.findall(match.group(1)):
            values.setdefault(key.casefold(), float(value))
    missing = [name for name in required if name not in values or not math.isfinite(values[name])]
    interrupted = execution.get("returncode") in (130, 137, 143) or (
        isinstance(execution.get("returncode"), int) and execution["returncode"] < 0)
    # ngspice's `option` listing (requested by a caller's controls) is a
    # settings report, not analysis output: its "Truncation error correction"
    # heading must not read as a failed transient.
    scanned = _OPTION_REPORT.sub("", text)
    failed = any(sweep._scan_analysis_failures(scanned)) or re.search(
        r"(?im)\bfatal(?: error)?\b|\bsimulation(?:\(s\)|s)?\s+aborted\b|\btimestep too small\b", text)
    status = ("NOT_MEASURED" if interrupted else "FAIL" if execution.get("returncode") != 0 or failed
              else "NOT_MEASURED" if missing else "PASS")
    temperatures = [float(value) for value in re.findall(
        r"(?im)^\s*Doing analysis at TEMP\s*=\s*([-+\d.eE]+)", text)]
    expected_temperature = (bindings.get("analysis") or {}).get("temperature_c")
    if expected_temperature is not None:
        matched = bool(temperatures) and all(math.isclose(value, expected_temperature,
            rel_tol=0, abs_tol=1e-6) for value in temperatures)
        report["temperature"] = {"requested_c": expected_temperature,
                                  "native_c": temperatures, "matched": matched}
        if not matched:
            status = "FAIL" if status == "FAIL" else "NOT_MEASURED"
            values = {}
            missing.append("matching native temperature condition")
    if bindings.get("capture") and not capture_path.is_file() and status == "PASS":
        status = "NOT_MEASURED"
        missing.append("native curve capture")
    report.update(status=status, detail="native explicit measurements" + ("; absent: " + ", ".join(missing) if missing else ""),
                  measurements=values, missing=missing, outputs=[str(deck), execution.get("log")])
    if capture_path.is_file():
        report["capture"] = {'path': str(capture_path), 'vectors': list(bindings['capture'])}
        report["outputs"].append(str(capture_path))
    return report


# ---------------------------------------------------------------------------
# Known-stimulus calibration of the measurement bench (A06 row 9).
#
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
    result = {"status": "NOT_MEASURED", "metric": "known_stimulus_calibration", "unit": "count",
              "criterion": "solver acceptance tolerance reported by the run (ngspice reltol/vntol/abstol; "
                           "Kundert, The Designer's Guide to SPICE, App. A)",
              "reference": f"ideal VCCS mesh (gm={REFERENCE_GM:g} S) in place of the DUT; nodal-analysis answer",
              "rows": []}
    destination.mkdir(parents=True, exist_ok=True)
    try:
        source = contextual_template(template.read_text(), template.parent)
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
        native = run_measurements(project, reference, reference_template, bindings,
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
    parser.add_argument("--calibrate", action="store_true",
                        help="run the bench on an ideal reference instead of the DUT (known-stimulus calibration)")
    args = parser.parse_args(argv)
    from analog_native_flow import NativeCommands
    runner = NativeCommands(args.project, args.out, args.container, args.image)
    if args.calibrate:
        report = calibrate_bound_study(args.project.resolve(), args.netlist.resolve(), args.testbench.resolve(),
                                       json.loads(args.bindings.read_text()), args.out.resolve(), runner)
        report["bindings"] = str(args.bindings.resolve())
        write_json(args.out / "calibration.json", report, indent=2)
        print(json.dumps({"status": report["status"], "value": report.get("value"), "detail": report.get("detail"),
                          "result": str(args.out / "calibration.json")}))
        return {"PASS": 0, "FAIL": 1, "NOT_MEASURED": 2}[report["status"]]
    binding_bytes = args.bindings.read_bytes()
    report = run_measurements(args.project.resolve(), args.netlist.resolve(), args.testbench.resolve(),
                              json.loads(binding_bytes), args.out.resolve(), runner)
    report["native_inputs"]["bindings"] = {'path': str(args.bindings.resolve())}
    write_json(args.out / "result.json", report, indent=2, ensure_ascii=True)
    print(json.dumps({"status": report["status"], "measurements": report["measurements"],
                      "result": str(args.out / "result.json")}))
    return {"PASS": 0, "FAIL": 1, "NOT_MEASURED": 2}[report["status"]]


if __name__ == "__main__":
    sys.exit(main())
