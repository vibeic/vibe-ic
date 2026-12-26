"""Default analog simulation steps A06--A10 using delivered DUT testbenches.

The caller stops dependent work on FAIL or NOT_MEASURED. These functions run
existing producers and native ngspice; they do not issue tool qualifications.
Limits and calibration applicability come from the project's ordinary config.
An executed measurement without its required limits is reported NOT_MEASURED.

A07 accepts ``blocks.<name>.testbench_inputs`` (a project-relative JSON path)
in input/analog_flow.json, including its usual per-step overrides, or the
block's testbench_inputs.json sidecar. The JSON is the existing A3 IR shape:
block, ordered ports, optional rails/constants/knobs, and testbench. It is
rendered with analog_a3_netlist_emit.render_testbench against spec.json and
the delivered netlist's PDK provenance. It never rewrites the DUT or canonical
testbench. Without a declaration, existing deck/study behavior is unchanged.

Set VIBEIC_KEEP_NOMINAL_RAW=1 to retain a leading control-mode transient
as a native binary waveform in the run's reports. This is supported for
a single analysis with control-mode measurements.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shlex
import shutil
import sys
import vibeic_temp as tempfile

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import analog_real_corner_sweep as sweep
import ams_analysis_select
from _atomic_artefact import write_json
from _atomic_artefact import write_text as atomic_write_text

_ANALYSIS = re.compile(r"(?im)^\s*\.?((?:tran|ac|dc|op|noise|tf|pz|disto))\b")
_MEASURE = re.compile(r"(?im)^\s*\.?meas(?:ure)?\s+(?:tran|ac|dc|op|noise|sp)\s+([A-Za-z_]\w*)\b")
_INCLUDE = re.compile(r"(?im)^\s*\.inc(?:lude)?\s+([^\n]+)")
_SUBCKT = re.compile(r"(?im)^\s*\.subckt\s+(\S+)")
_LET = re.compile(r"(?i)^\s*let\s+([A-Za-z_]\w*)\s*=\s*(.+)")
_ECHO_OUTPUT = re.compile(r"(?i)\b([A-Za-z_]\w*)\s*=\s*[\"']?\s*\$&([A-Za-z_]\w*)\b")
_METHOD = re.compile(r"(?i)^\s*\.?meas(?:ure)?\s+(op|dc|ac|tran|noise|sp)\s+([A-Za-z_]\w*)\s+(\w+)\b(.*)")


def _measurement_key(value):
    return sweep.normalize_spec_label(str(value)) or str(value).casefold()


def _measurement_methods(text, *, raw_labels=False):
    methods, vectors, analysis, uncertain = [], {}, None, False
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith(("*", ";")):
            continue
        if line.lower() == ".control":
            vectors, analysis, uncertain = {}, None, False
        if re.match(r"(?i)^(?:if|else|while|foreach|repeat|setplot|load|source|alter\w*|reset|destroy)\b", line):
            uncertain, analysis = True, None
        command = _ANALYSIS.match(line)
        if command:
            vectors = {}
            analysis = None if uncertain else command[1].upper()
        measured = _METHOD.match(line)
        if measured:
            kind, label, statistic, tail = measured.groups()
            method = {"label": label.casefold() if raw_labels else _measurement_key(label), "analysis": kind.upper(),
                      "kind": "meas", "statistic": statistic.upper(), "native": True, "uncertain": uncertain}
            for token, field in (("from", "from_s"), ("to", "to_s"),
                                 ("at", "frequency_hz" if kind.upper() == "AC" else "at")):
                point = re.search(rf"(?i)\b{token}\s*=\s*(\S+)", tail)
                if point:
                    method[field] = sweep._span_seconds(point[1])
            operand = re.match(r"\s*([^\s]+)", tail)
            if operand:
                token = operand[1]
                method["expression"] = (vectors.get(token.casefold()) or (None, None, None, token))[3]
            direct = re.match(r"(?i)^\s*(?:vdb|v|i)\s*\([^()]+\)", tail)
            if direct:
                method["unit"] = {"v": "V", "i": "A", "vdb": "dB"}[direct.group().strip().split("(")[0].strip().lower()]
            methods.append(method)
            vectors[label.casefold()] = (kind.upper(), None, None, None)
        assignment = _LET.match(line)
        if assignment:
            name, expression = assignment[1].casefold(), assignment[2]
            references = {token.casefold() for token in re.findall(r"[A-Za-z_]\w*", expression)}
            native = bool(re.search(r"(?i)\b(?:v(?:db|p|m)?|i)\s*\(|@[\w.]+\[", expression))
            inherited = [vectors[key] for key in references.intersection(vectors)]
            if native or inherited:
                owner = analysis if native else inherited[0][0]
                if uncertain or any(row[0] != owner for row in inherited):
                    owner = None
                endpoint = ("last" if re.search(r"\[\s*length\(.+\)\s*-\s*1\s*\]", expression) else
                            "first" if re.search(r"\[\s*0\s*\]", expression) else None)
                direct = re.fullmatch(r"\s*[+\-]?\s*(v|i|vdb)\s*\([^()]+\)\s*", expression, re.I)
                native_unit = ({"v": "V", "i": "A", "vdb": "dB"}.get(direct[1].lower())
                               if direct else inherited[0][2] if len(inherited) == 1 else None)
                alias = re.fullmatch(r"\s*([A-Za-z_]\w*)\s*", expression)
                origin = vectors[alias[1].casefold()][3] if alias and alias[1].casefold() in vectors else expression
                vectors[name] = (owner, endpoint, native_unit, origin)
            else:
                vectors.pop(name, None)
        if re.match(r"(?i)^echo\s+", line) and re.search(r"\bMEAS\b", line, re.I):
            for label, vector in _ECHO_OUTPUT.findall(line):
                owner, endpoint, unit, expression = vectors.get(vector.casefold(), (None, None, None, None))
                method = {"label": label.casefold() if raw_labels else _measurement_key(label), "analysis": owner,
                          "kind": "echo", "native": vector.casefold() in vectors, "unit": unit, "expression": expression}
                if endpoint:
                    method["frequency_hz" if owner == "AC" else "at"] = endpoint
                methods.append(method)
    return methods


def _measurement_requirements(spec_path):
    from analog_meas_from_spec_gen import measurement_commands
    source = _read(spec_path)
    if not isinstance(source, dict):
        return {}, []
    original, mapping = ams_analysis_select.select(source)
    required = {_measurement_key(row["key"]): {"analysis": row["analysis"].lstrip(".").upper()}
                for row in mapping}
    explicit, conflicts = {}, set()
    for row in source.get("specs") or []:
        if (not isinstance(row, dict) or "measurement" not in row
                or ams_analysis_select.declared_applied_condition(row)):
            continue
        key, binding = _measurement_key(row.get("name", "")), row["measurement"]
        if key in explicit and explicit[key] != binding:
            conflicts.add(key)
        else:
            explicit[key] = binding
    for key, binding in explicit.items():
        if key in conflicts:
            required[key] = {"analysis": None}
            continue
        try:
            commands, kind = measurement_commands(key, binding)
            if key not in _measurement_names("\n".join(commands)):
                raise ValueError("measurement does not reference a native vector")
        except ValueError:
            required[key] = {"analysis": None}
        else:
            required[key] = {**binding, "analysis": kind}
    analyses = [".op"] if ".op" in original else []
    for row in required.values():
        kind = "." + row["analysis"].lower() if row.get("analysis") else None
        if kind and kind not in analyses:
            analyses.append(kind)
    return required, analyses


def _method_matches(required, actual):
    return bool(actual.get("native", True) and not actual.get("uncertain", False) and required.get("analysis")
        and str(required["analysis"]).upper() == str(actual.get("analysis") or "").upper()
        and all(str(required[field]).upper() == str(actual.get(field)).upper()
                for field in ("statistic",) if field in required)
        and ("expression" not in required or re.sub(r"\s+", "", str(required["expression"])).casefold()
             == re.sub(r"\s+", "", str(actual.get("expression") or "")).casefold())
        and all(required[field] == actual.get(field)
                for field in ("from_s", "to_s", "at", "frequency_hz") if field in required))


def _result(status, detail, *, outputs=None, metrics=None, executions=None):
    return {"status": status, "detail": detail, "outputs": outputs or [],
            "metrics": metrics or {}, "executions": executions or []}


def _config(options, block, step):
    config = options.get("config") or {}
    blocks = config.get("blocks") or {}
    name = str(block.get("name") or block.get("block") or "")
    local = blocks.get(name, {}) if isinstance(blocks, dict) else {}
    if not isinstance(local, dict):
        local = {}
    selected = (config.get("steps") or {}).get(step, {})
    local_step = (local.get("steps") or {}).get(step, {})
    return {**local, **(selected if isinstance(selected, dict) else {}),
            **(local_step if isinstance(local_step, dict) else {})}


def _read(path):
    try:
        data = Path(path).read_text(encoding="utf-8", errors="replace")
        return json.loads(data)
    except (OSError, ValueError):
        return None


def _selected_config(project, options, block, step):
    """Use the same per-step sidecar/config selection for launch and readers."""
    selected = _config(options, block, step)
    sidecar_name = {'A08': 'pvt_inputs.json', 'A09': 'statistics_inputs.json'}.get(step)
    if sidecar_name:
        name = str(block.get('name') or block.get('block') or '')
        path = project / 'phase3/analog' / name / sidecar_name
        if path.is_file():
            try:
                defaults = json.loads(path.read_bytes())
            except (OSError, ValueError) as exc:
                raise ValueError(sidecar_name + ' execution inputs unreadable: ' + str(exc)) from exc
            if not isinstance(defaults, dict):
                raise ValueError(sidecar_name + ' execution inputs must be an object')
            selected = {**defaults, **selected}
    return selected


def _path(project, value, fallback):
    path = Path(value) if value else fallback
    return path if path.is_absolute() else project / path


def _inputs(project, name, config):
    roots = [project / phase / "analog" / name for phase in ("phase3", "phase2")]
    bdir = next((root for root in roots if root.is_dir()), roots[0])
    return (_path(project, config.get("netlist"), bdir / (name + ".sp")),
            _path(project, config.get("testbench"), bdir / ("tb_" + name + ".sp")),
            _path(project, config.get("spec"), bdir / "spec.json"))


def _testbench_inputs_path(project, name, config):
    """Explicit project-relative input, or the block's declared sidecar."""
    netlist, _deck, _spec = _inputs(project, name, config)
    if "testbench_inputs" in config:
        value = config["testbench_inputs"]
        if not isinstance(value, str) or not value.strip():
            raise ValueError("declared testbench inputs must name a JSON file")
        return _path(project, value, netlist.parent).resolve()
    path = netlist.parent / "testbench_inputs.json"
    return path.resolve() if path.exists() else None


def _declared_testbench(project, name, config, destination):
    """Render only declared A3 testbench inputs; never infer measurements.

    A07 writes this text into its own attempt. A14 re-renders it for identity
    checking and reuses the measured deck before the existing PEX substitution.
    Invalid declarations block dependent execution with NOT_MEASURED.
    """
    declaration = _testbench_inputs_path(project, name, config)
    if declaration is None:
        return None, {}
    import analog_a3_netlist_emit as emitter
    import analog_a7_post_layout_emit as relocation
    netlist, _deck, spec_path = _inputs(project, name, config)
    inputs = {}
    def read(path, role):
        raw = path.read_bytes()
        inputs[role] = {'path': str(path.resolve())}
        return json.loads(raw)
    try:
        ir = read(declaration, "testbench_inputs")
        spec = read(spec_path, "spec")
        if (not isinstance(ir, dict) or ir.get("block") != name
                or not isinstance(ir.get("testbench"), dict)):
            raise ValueError("block and testbench object must match the selected block")
        ports = relocation.subckt_ports(netlist.read_text(), name)
        if not ports or ir.get("ports") != ports:
            raise ValueError("ports must match the delivered DUT subcircuit in order")
        provenance_path = netlist.parent / "netlist_provenance.json"
        provenance = read(provenance_path, "netlist_provenance") if provenance_path.is_file() else {}
        context = provenance.get("pdk") or {}
        env = emitter._resolve_params(ir, emitter.spec_values(spec))[3]
        text, _env, notes = emitter.render_testbench(ir, context, env,
            ["_provenance: declared_testbench_inputs=" + str(declaration)], spec)
        if text is None:
            raise ValueError("; ".join(notes))
        # Use the existing relocation path; the source circuit stays intact.
        text = relocation.post_layout_testbench(text, name,
            os.path.relpath(netlist.resolve(), destination), netlist.parent, destination)
        # The executed deck is later published from scratch into reports.
        from analog_bound_measurements import contextual_template
        text = contextual_template(text, destination)
        deck = destination / ("tb_" + name + ".sp")
        for path in sorted(_included_paths(deck, text=text) - {deck, netlist.resolve()}):
            inputs["include:" + str(path)] = {'path': str(path)}
        return text, inputs
    except (OSError, ValueError, OverflowError, TypeError, KeyError, AttributeError) as exc:
        raise ValueError("declared testbench inputs are not renderable: " + str(exc)) from exc


def _attempt(project, step, name):
    root = tempfile.current_run("analog", project.name) / step / name
    root.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix="run-", dir=root))


def _incremental_source_manifest(project, name, config, options, reference, kind):
    """Bind an explicit native population manifest to this delivered block."""
    if not isinstance(reference, dict) or not reference.get('path'):
        raise ValueError("incremental study requires a manifest path")
    path = _path(project, reference["path"], project).resolve()
    manifest = _read(path)
    if (not isinstance(manifest, dict) or manifest.get("kind") != kind
            or manifest.get("stage") != "PRE" or manifest.get("block") != name
            or Path(manifest.get("project") or "").resolve() != project.resolve()):
        raise ValueError("incremental study manifest does not belong to this block/runtime")
    views = manifest.get("native_inputs") or {}
    if not isinstance(views, dict):
        raise ValueError("incremental study source views must be an object")
    for role, current in zip(("netlist", "testbench", "spec"), _inputs(project, name, config)):
        view = views.get(role) or {}
        if (not isinstance(view, dict) or Path(view.get('path') or '').resolve() != current.resolve()):
            raise ValueError("incremental study source differs from the current " + role)
    return path, manifest


def _deck_text(path):
    return "\n".join(line for line in path.read_text(errors="replace").splitlines()
                     if not line.lstrip().startswith(("*", ";")))


def _included_paths(deck, seen=None, *, text=None):
    seen = set() if seen is None else seen
    if deck in seen or (text is None and not deck.is_file()):
        return seen
    seen.add(deck)
    for match in _INCLUDE.finditer(_deck_text(deck) if text is None else text):
        try:
            parts = shlex.split(match.group(1))
        except ValueError:
            continue
        if parts:
            candidate = Path(parts[0])
            if not candidate.is_absolute():
                candidate = deck.parent / candidate
            _included_paths(candidate.resolve(), seen)
    return seen


def _measurement_names(text, *, raw_labels=False):
    """Native .meas names and MEAS echoes of measured ngspice vectors.

    The existing OP producer uses ``let value = v(node)`` then an echo of
    ``$&value``. A numeric echo or a let of a constant is not a DUT measure.
    """
    return sorted({row["label"] for row in _measurement_methods(text, raw_labels=raw_labels) if row["native"]})


def _top_text(deck):
    return re.sub(r"(?ims)^\s*\.subckt\b.*?^\s*\.ends\b[^\n]*", "", _deck_text(deck))


def _measurement_window_errors(top_text):
    """Windowed measurements that end after the deck's own declared transient stop."""
    span = sweep.measurement_span(top_text)
    stop = span.get("declared_stop_s")
    return 0 if stop is None else sum(row["end_s"] > stop for row in span["windowed"])


def _validate_deck(netlist, deck, config):
    if not netlist.is_file() or not deck.is_file():
        return "NOT_MEASURED", "delivered DUT netlist or testbench is absent", []
    if netlist.resolve() not in _included_paths(deck.resolve()):
        return "FAIL", "testbench does not include the delivered DUT netlist", []
    subckts = {name.casefold() for name in _SUBCKT.findall(_deck_text(netlist))}
    top_text = _top_text(deck)
    instances = [line.split() for line in top_text.splitlines()
                 if re.match(r"(?i)^\s*x\S+\s", line)]
    if subckts and not any(subckts.intersection(token.casefold() for token in row[1:])
                          for row in instances):
        return "FAIL", "testbench includes a subcircuit library but never instantiates its DUT", []
    if not _ANALYSIS.search(top_text):
        return "NOT_MEASURED", "testbench contains no native analysis", []
    if _measurement_window_errors(top_text):
        return "FAIL", "measurement window extends beyond the declared transient record", []
    measures = _measurement_names(top_text, raw_labels=config.get("raw_measurement_labels") is True)
    required = config.get("required_measurements", measures)
    if not isinstance(required, list) or not required or any(not isinstance(x, str) for x in required):
        return "NOT_MEASURED", "testbench has no declared measurement names", []
    required = sorted({name.casefold() for name in required})
    absent = sorted(set(required) - set(measures))
    if absent:
        return "NOT_MEASURED", "required measurements absent from testbench: " + ", ".join(absent), required
    return "PASS", "delivered DUT is instantiated and native analyses/measurements are present", required


def _selected_ngspice_identity(options):
    """Resolve the tool from the execution side, never from an active-run claim."""
    container = str(options.get("container") or "")
    if container:
        try:
            selected = sweep._resolve_ngspice(container)
            if not selected:
                return None
            return {"scope": "container", "path": selected}
        except Exception:  # Existing resolver refusal means unverified, not absent.
            return None
    selected = shutil.which("ngspice")
    if not selected:
        return None
    try:
        path = Path(selected).resolve(strict=True)
        return {'scope': 'host', 'path': str(path)}
    except OSError:
        return None


def _active_runs(options, name):
    records = ((options.get("config") or {}).get("active_runs") or {}).get(name, [])
    alive = []
    for record in records:
        try:
            pid = int(record["pid"])
            if pid <= 0:
                continue
            proc = Path("/proc") / str(pid)
            fields = (proc / "stat").read_text().rsplit(")", 1)[1].split()
            state, starttime = fields[0], int(fields[19])
            if state == "Z":
                continue
            if type(record.get("starttime")) is not int or record["starttime"] != starttime:
                continue
            argv = [(item.decode("utf-8")) for item in
                    (proc / "cmdline").read_bytes().split(b"\0") if item]
            if (not argv or not isinstance(record.get("argv"), list)
                    or argv != record["argv"] or any(not isinstance(item, str) for item in argv)):
                continue
            executable = Path(os.readlink(proc / "exe")).resolve()
            cwd = (proc / "cwd").resolve()
            def option_path(flag):
                index = argv.index(flag)
                value = Path(argv[index + 1])
                return (value if value.is_absolute() else cwd / value).resolve()
            deck = Path(record["deck"]).resolve()
            log = Path(record["log"]).resolve()
            if option_path("-b") != deck or option_path("-o") != log or not log.is_file():
                continue
            expected_container = str(options.get("container") or "")
            if expected_container:
                cid = record.get("cid")
                if (record.get("container") != expected_container or not isinstance(cid, str)
                        or not cid or cid not in (proc / "cgroup").read_text()):
                    continue
            elif record.get("container") or record.get("cid"):
                continue
            final_starttime = int((proc / "stat").read_text().rsplit(")", 1)[1].split()[19])
            if final_starttime != starttime:
                continue
            retained = {key: record[key] for key in
                          ('pid', 'starttime', 'argv', 'executable', 'container', 'cid', 'deck', 'log')
                          if key in record}
            selected = _selected_ngspice_identity(options)
            if selected is None:
                alive.append({**retained, "transport_identity": "UNVERIFIED",
                              "reason": "selected ngspice identity is not currently observable"})
                continue
            if selected["scope"] == "host":
                matches = (str(executable) == selected["path"]
                          )
            else:
                selected_name = Path(selected["path"]).name
                matches = (Path(argv[0]).name == selected_name
                          )
            if not matches:
                continue
            alive.append({**retained, "transport_identity": "VERIFIED",
                          "selected_tool": selected})
        except (OSError, UnicodeDecodeError, ValueError, KeyError, TypeError, IndexError):
            continue
    return alive


def _log_text(execution):
    text = "\n".join(str(execution.get(key) or "") for key in ("stdout", "stderr"))
    for key in ("log", "log_path", "stdout_path", "stderr_path"):
        value = execution.get(key)
        if isinstance(value, dict):
            value = value.get("path")
        if isinstance(value, (str, Path)) and Path(value).is_file():
            text += "\n" + Path(value).read_text(errors="replace")
    return text


#: Attributed-row states that carry a measured native value.
MEASURED_STATES = ("PASS", "OBSERVED")


def _bounds(spec_path, config, required):
    if "limits" in config:
        limits = config["limits"]
        return ({str(k).casefold(): v for k, v in limits.items()}
                if isinstance(limits, dict) else {})
    spec = _read(spec_path) or {}
    rows = spec.get("specs") or spec.get("spec") or []
    return {str(row["name"]).casefold(): {k: row[k] for k in ("min", "max", "unit") if k in row}
            for row in rows if isinstance(row, dict) and row.get("name")
            and str(row["name"]).casefold() in required
            and any(k in row for k in ("min", "max"))} if isinstance(rows, list) else {}


_EMPTY_RANGE_CELLS = frozenset({"", "-", "--", "\u2013", "\u2014", "\u2212"})
_UNREAD_RANGE = re.compile(r"(?i)(?:^|;\s*)((?:range|min|max)\b[^:;]*:[^;]*)")


def _without_limit(spec_path, project=None, block=None):
    """(observations, unreadable) among the source spec rows with no numeric min/max.

    A row is an observation only when the document gave it no range: the
    Phase-1 table reader recorded no range/min/max cell it could not read (the
    spec row's l5_trace qualifier, else the L5_ADI_SPEC.json row's range_raw
    and qualifier). A row whose range was written but not read, or whose range
    cell cannot be traced, is unreadable: {name: what was written}."""
    spec = _read(spec_path) or {}
    rows = spec.get("specs") or spec.get("spec") or []
    if not isinstance(rows, list):
        return set(), {}
    l5_rows = {}
    if project is not None and block:
        for entry in (_read(Path(project) / "phase1/generated_docs/L5_ADI_SPEC.json") or {}).get("analog_blocks") or []:
            if isinstance(entry, dict) and (entry.get("name") or entry.get("block")) == block:
                body = entry.get("spec")
                body = body.get("specs", body) if isinstance(body, dict) else []
                l5_rows = {str(row.get("name")): row for row in body if isinstance(row, dict)} \
                    if isinstance(body, list) else {}
    observations, unreadable = set(), {}
    for row in rows:
        if not isinstance(row, dict) or not row.get("name") or any(k in row for k in ("min", "max")):
            continue
        key = str(row["name"]).casefold()
        trace = row.get("l5_trace")
        source = l5_rows.get(str(row.get("l5_name")))
        if isinstance(trace, dict):
            written = _UNREAD_RANGE.findall(str(trace.get("qualifier") or ""))
        elif isinstance(source, dict) and not any(k in source for k in ("min", "max")):
            written = _UNREAD_RANGE.findall(str(source.get("qualifier") or ""))
            if str(source.get("range_raw") or "").strip() not in _EMPTY_RANGE_CELLS:
                written = written or [f"range: {source.get('range_raw')}"]
        else:
            written = ["no traced range cell"]
        if written:
            unreadable[key] = "; ".join(written)
        else:
            observations.add(key)
    return observations, unreadable


def _source_measurement_coverage(spec_path, rows):
    """Compare graded PVT metrics with the existing source-analysis mapping.

    The selector identifies measured performance requirements; supply/load
    conditions that it does not classify are not invented output metrics.
    Numeric native results are required even when their status says PASS.
    """
    spec = _read(spec_path)
    if not isinstance(spec, dict):
        return {"required": [], "measured": [], "missing": [],
                "detail": "analog source specification is absent or unreadable"}
    analyses, mapping = ams_analysis_select.select(spec)
    normalize = lambda name: sweep.normalize_spec_label(name) or str(name).casefold()
    required = sorted({normalize(row["key"]) for row in mapping})
    measured = sorted({normalize(row["name"]) for row in rows
                       if isinstance(row, dict) and row.get("name")
                       and row.get("status") in MEASURED_STATES
                       and isinstance(row.get("value"), (int, float))
                       and not isinstance(row["value"], bool)
                       and math.isfinite(row["value"])})
    return {"required": required, "measured": measured,
            "missing": sorted(set(required) - set(measured)), "analyses": analyses,
            "detail": "" if required else "source-required analyses could not be selected"}


def _context_coverage(spec_path, methods, rows=(), observed=()):
    requirements, analyses = _measurement_requirements(spec_path)
    required = sorted(requirements)
    defined = sorted({row["label"] for row in methods if row["native"] and row.get("analysis")
        and (row["label"] not in requirements or _method_matches(requirements[row["label"]], row))})
    observed = sorted(set(observed))
    measured = sorted({row["name"] for row in rows if row.get("status") in MEASURED_STATES
        and isinstance(row.get("value"), (int, float)) and not isinstance(row["value"], bool)
        and math.isfinite(row["value"]) and _method_matches(requirements.get(row["name"], {}), row)})
    missing_names = sorted(set(required) - set(defined))
    missing_analyses = sorted(set(analyses) - set(observed))
    metrics = {
        "measurement_definition_coverage": {"source_required": required, "defined": defined,
                                            "missing": missing_names},
        "analysis_coverage": {"source_required": analyses, "observed": observed,
                              "missing": missing_analyses},
        "source_measurement_coverage": {"required": required, "measured": measured,
            "missing": sorted(set(required) - set(measured)), "analyses": analyses,
            "detail": "" if required else "source-required analyses could not be selected"}}
    absent = []
    if missing_names:
        absent.append("source-required measurement definitions absent: " + ", ".join(missing_names))
    if missing_analyses:
        absent.append("source-required analyses absent: " + ", ".join(missing_analyses))
    return metrics, "; ".join(absent)


def _source_deck_coverage(spec_path, deck, additional=()):
    """Check delivered definitions without inventing measured values."""
    if not isinstance(_read(spec_path), dict):
        return {}, "analog source specification is absent or unreadable"
    text = _deck_text(deck)
    return _context_coverage(spec_path, _measurement_methods(text) + list(additional), observed={
        "." + match.casefold() for match in _ANALYSIS.findall(text)})


def attributed_study_measurements(spec_path, bindings, values):
    """Grade explicitly attributed native contexts against existing source limits."""
    from flow_native_analog import _source_unit_value
    required = sorted(_measurement_requirements(spec_path)[0])
    limits = _bounds(spec_path, {}, required)
    # An unbounded source row still declares the unit its observation is reported in.
    rows_declared = (_read(spec_path) or {}).get("specs") or []
    units_declared = {str(row["name"]).casefold(): {"unit": row["unit"]} for row in rows_declared
                      if isinstance(row, dict) and row.get("name") and row.get("unit")} if isinstance(rows_declared, list) else {}
    normalize = lambda key: sweep.normalize_spec_label(str(key)) or str(key).casefold()
    unit = lambda value: str(value).replace("µ", "u").replace("μ", "u")
    rows = []
    for label, native_value in values.items():
        binding = (bindings.get("measurements") or {}).get(label) or {}
        key = normalize(binding.get("spec_key", label))
        if key not in required:
            continue  # An engineering point is not an undeclared global metric.
        bound = limits.get(key) or {}
        numeric = (isinstance(native_value, (int, float)) and not isinstance(native_value, bool)
                   and math.isfinite(native_value))
        value, reason = (_source_unit_value(native_value, key, bound or units_declared.get(key, {}), binding.get("unit"))
                         if numeric and isinstance(binding.get("unit"), str) and binding["unit"].strip()
                         else (None, "native measurement is not finite or has no unit"))
        compatible = not reason
        unit_mismatch = numeric and isinstance(binding.get("unit"), str) and bool(binding["unit"].strip()) and not compatible
        edges = [bound[edge] for edge in ("min", "max") if edge in bound]
        valid_limits = bool(edges) and all(isinstance(limit, (int, float)) and
            not isinstance(limit, bool) and math.isfinite(limit) for limit in edges)
        # A source row without a numeric bound is an observation: reported,
        # counted as measured, and never compared with an unstated number.
        unbounded = not edges
        row = {**binding, "name": key, "label": label, "value": value,
               "unit": bound.get("unit") or units_declared.get(key, {}).get("unit") or binding.get("unit"),
               "native_value": native_value, "native_unit": binding.get("unit"),
               "analysis": binding.get("analysis"), "unit_mismatch": unit_mismatch,
               "status": ("PASS" if numeric and compatible and valid_limits else
                          "OBSERVED" if numeric and compatible and unbounded else "NOT_MEASURED")}
        if binding.get("interpretation") == "upper_bound_when_regulated":
            paired = binding.get("regulation_measurement")
            pair_binding = (bindings.get("measurements") or {}).get(paired) or {}
            pair_value, regulated = values.get(paired), limits.get("vout") or {}
            regulation_limits = [regulated[edge] for edge in ("min", "max") if edge in regulated]
            valid_regulation_limits = bool(regulation_limits) and all(
                isinstance(limit, (int, float)) and not isinstance(limit, bool) and math.isfinite(limit)
                for limit in regulation_limits)
            same_point = all(binding.get(field) == pair_binding.get(field)
                             for field in ("analysis", "at", "frequency_hz"))
            regulation_ok = (same_point and normalize(pair_binding.get("spec_key", paired)) == "vout"
                and isinstance(pair_value, (int, float)) and not isinstance(pair_value, bool)
                and math.isfinite(pair_value) and valid_regulation_limits
                and (not regulated.get("unit") or unit(pair_binding.get("unit")) == unit(regulated["unit"]))
                and all((edge != "min" or pair_value >= limit) and
                        (edge != "max" or pair_value <= limit) for edge, limit in regulated.items()
                        if edge in ("min", "max")))
            row.update(interpretation="upper_bound_when_regulated", regulation_measurement=paired,
                       regulation_valid=regulation_ok)
            if not regulation_ok:
                row["status"] = "NOT_MEASURED"
            if not numeric or value is None or value < 0:
                row.update(status="NOT_MEASURED", detail="dropout headroom upper bound must be nonnegative")
            elif valid_limits and (("max" in bound and value > bound["max"]) or "min" in bound):
                row.update(status="NOT_MEASURED", detail="an upper bound alone does not establish this source limit")
        if row["status"] == "OBSERVED":
            row["limit"] = None
        row["violation"] = row["status"] == "PASS" and any(
            (edge == "min" and value < limit) or (edge == "max" and value > limit)
            for edge, limit in bound.items() if edge in ("min", "max"))
        rows.append(row)
    return rows


def _meas_scalars(transcript):
    values = {}
    for match in sweep._MEAS_LINE_RE.finditer(transcript):
        for key, token in re.findall(r"([A-Za-z_]\w*)\s*=\s*([^\s,]+)", match[1]):
            try:
                value = float(token)
            except ValueError:
                value = None
            values[_measurement_key(key)] = value
    return values


def _context_rows(spec, bindings, values):
    requirements, _ = _measurement_requirements(spec)
    rows = attributed_study_measurements(spec, bindings, values)
    for row in rows:
        if not _method_matches(requirements.get(row["name"], {}), row):
            row.update(value=None, status="NOT_MEASURED", violation=False)
    return rows


def _completed_op(project, name, config, options):
    prior = ((options.get("previous_results") or {}).get("A05") or {}).get(name)
    if not isinstance(prior, dict):
        return None
    producer = _config(options, {"name": name}, "A05")
    overridden = {"netlist", "spec", "testbench", "nominal_testbench", "testbench_inputs"}
    if overridden.intersection(config) or producer.get("op_deck"):
        return None
    netlist, _, spec = _inputs(project, name, config)
    if _testbench_inputs_path(project, name, config) is not None:
        return None
    execution = next((row for row in reversed(prior.get("executions") or [])
        if Path(str(row.get("program", "")).lstrip("@")).name == "ngspice"), None)
    if not execution:
        return None
    args = [str(arg) for arg in execution.get("args") or []]
    try:
        log, deck = Path(args[args.index("-o") + 1]), Path(args[-1])
        text, transcript = deck.read_text(), log.read_text(errors="replace")
    except (OSError, ValueError, IndexError):
        return None
    if {card.lower() for card in _ANALYSIS.findall(text)} != {"op"}:
        return None
    code = execution.get("returncode")
    interrupted = isinstance(code, int) and (code < 0 or code in (130, 137, 143))
    failed = (prior.get("status") == "FAIL" or isinstance(code, int) and code != 0
              or any(sweep._scan_analysis_failures(transcript)) or re.search(
                  r"(?im)\bfatal(?: error)?\b|\bsimulation(?:\(s\)|s)?\s+aborted\b|\btimestep too small\b", transcript))
    status = ("NOT_MEASURED" if interrupted or not isinstance(code, int) else
              "FAIL" if failed else "PASS" if prior.get("status") == "PASS" else "NOT_MEASURED")
    actual = _meas_scalars(transcript)
    declared = (prior.get("metrics") or {}).get("op_measurements") or {}
    units = (prior.get("metrics") or {}).get("op_units") or {}
    methods = _measurement_methods(text)
    values, bindings = {}, {}
    if status == "PASS":
        for key, expected in declared.items():
            label = _measurement_key(key)
            value = actual.get(label)
            if (any(row["label"] == label and row["native"] and row["analysis"] == "OP" for row in methods)
                    and isinstance(value, (int, float))
                    and math.isfinite(value) and value == expected and units.get(key)):
                values[key] = value
                actual_method = next(row for row in methods if row["label"] == label
                                     and row["native"] and row["analysis"] == "OP")
                bindings[key] = {**actual_method, "unit": units[key]}
    return {"status": status, "scope": "completed A05 operating point", "reused": True,
            "measurements": values, "units": {key: units[key] for key in values},
            "bindings": {"measurements": bindings}, "outputs": [str(deck), str(log)],
            "executions": [execution], "analyses": [".op"] if status == "PASS" else []}


def _calibrate_bench(project, name, step, netlist, template, bindings_path, options, run, *, destination=None,
                     include_base=None):
    """Known-stimulus calibration of one explicit bench on its ideal reference."""
    destination = destination or _attempt(project, step + "-calibration", name)
    report = destination / "calibration.json"
    execution = run("analog_bound_measurements.py", [str(project), "--netlist", str(netlist),
        "--testbench", str(template), "--bindings", str(bindings_path), "--out", str(destination),
        "--container", str(options.get("container", "")), "--image", str(options.get("image", "")),
        "--calibrate", *(["--include-base", str(include_base)] if include_base else [])], outputs=[str(report)])
    calibration = _read(report) or {"status": "NOT_MEASURED", "detail": "calibration produced no report"}
    return {**calibration, "report": str(report)}, execution


def _incremental_method_mismatch(spec, study):
    """Check the validated TRAN decoder's output unit before nominal scoring."""
    native = (study.get("native_inputs") or {}).get("spec") or {}
    if (study["status"] != "PASS" or "enob" not in study.get("definitions", [])
            or ".tran" not in study.get("analyses", [])
            or native.get("path") != str(spec.resolve())):
        return None
    # Decode and compare the same current bytes, not a path-only receipt.
    try:
        raw = spec.read_bytes()
        if native.get("sha256") != hashlib.sha256(raw).hexdigest():
            return None
        source = json.loads(raw)
        if not isinstance(source, dict) or not isinstance(source.get("specs"), list):
            return None
    except (OSError, ValueError, TypeError):
        return None
    sources = [row for row in source["specs"]
               if isinstance(row, dict) and not ams_analysis_select.declared_applied_condition(row)
               and _measurement_key(row.get("name")) == "enob"]
    if len(sources) != 1:
        return None
    unit = sources[0].get("unit")
    if not isinstance(unit, str) or not unit.strip():
        return None
    # The incremental decoder reports effective bits, never a ratio or an event count.
    return unit.strip().casefold() not in {"bit", "bits"}


def _bound_studies(project, name, config, options, run, step):
    """Consume/run ordinary explicit measurement inputs, keeping scope partial."""
    netlist, _deck, spec = _inputs(project, name, config)
    entries = config.get("measurement_studies")
    if entries is None:
        entries = _read(netlist.parent / "measurement_studies.json")
        if isinstance(entries, dict):
            entries = entries.get("studies")
    completed = _completed_op(project, name, config, options) if step in ("A06", "A07") else None
    if (not isinstance(entries, list) or not entries) and completed is None:
        return None
    entries = entries if isinstance(entries, list) else []
    values, units, studies, outputs, executions = {}, {}, [], [], []
    attributed, methods, analyses, native_inputs = [], [], set(), {}
    calibrations = []
    method_mismatches = []
    if completed is not None:
        studies.append({key: completed[key] for key in ("status", "scope", "reused", "measurements")})
        outputs += completed["outputs"]
        executions += completed["executions"]
        graded = _context_rows(spec, completed["bindings"], completed["measurements"])
        attributed += graded
        methods += [{"label": row["name"], "native": True, **binding}
                    for row in graded for binding in [completed["bindings"]["measurements"][row["label"]]]
                    if isinstance(row["value"], (int, float)) and math.isfinite(row["value"])]
        analyses.update(completed["analyses"])
        if step == "A06" and _validate_deck(netlist, _deck, config)[0] == "PASS":
            methods += _measurement_methods(_deck_text(_deck))
            analyses.update("." + kind.lower() for kind in _ANALYSIS.findall(_deck_text(_deck)))
        if step == "A06":
            # The reused A05 operating point is graded here too, so its bench is
            # calibrated like any explicit study, or the block publishes no count.
            calibration = {"status": "NOT_MEASURED", "detail": "reused A05 operating point did not complete"}
            if completed["status"] == "PASS" and completed["measurements"]:
                destination = _attempt(project, step + "-calibration-op", name)
                bindings_path = destination / "op_bindings.json"
                write_json(bindings_path, {"analysis": {"kind": "OP"}, "measurements": {
                    key: {"analysis": "OP", "expression": binding.get("expression")}
                    for key, binding in completed["bindings"]["measurements"].items()}})
                calibration, execution = _calibrate_bench(project, name, step, netlist, Path(completed["outputs"][0]),
                                                          bindings_path, options, run, destination=destination,
                                                          include_base=netlist.parent)
                executions.append(execution)
                outputs.append(calibration["report"])
            calibrations.append({**calibration, "bench": "reused A05 operating point"})

    def valid(record, template, bindings_path, bindings):
        if not isinstance(record, dict):
            return False
        views = record.get("native_inputs") or {}
        for role, path in (("netlist", netlist), ("testbench", template), ("bindings", bindings_path)):
            view = views.get(role) or {}
            if view.get('path') != str(path.resolve()):
                return False
        capture = record.get("capture")
        if capture and (not Path(capture.get('path', '')).is_file()):
            return False
        native = record.get("executions") or []
        if not native:
            return False
        for execution in native:
            log = Path(execution.get("log") or "__missing_native_log__")
            if not log.is_file():
                return False
        # The native transcript is the value authority, even for retained JSON.
        transcript = "\n".join(Path(execution["log"]).read_text(errors="replace") for execution in native)
        expected_temperature = (bindings.get("analysis") or {}).get("temperature_c")
        if expected_temperature is not None:
            if (isinstance(expected_temperature, bool) or
                    not isinstance(expected_temperature, (int, float)) or
                    not math.isfinite(expected_temperature) or expected_temperature <= -273.15):
                return False
            native_temperatures = [float(value) for value in re.findall(
                r"(?i)Doing analysis at TEMP\s*=\s*([-+\d.eE]+)", transcript)]
            if (not native_temperatures or not all(math.isclose(value, expected_temperature,
                    rel_tol=0, abs_tol=1e-6) for value in native_temperatures)):
                return False
        actual = {key.casefold(): value for key, value in sweep.native_meas_rows(transcript).items()}
        for match in sweep._MEAS_LINE_RE.finditer(transcript):
            for key, value in sweep._KV_RE.findall(match.group(1)):
                actual.setdefault(key.casefold(), float(value))
        return all(actual.get(key) == value for key, value in (record.get("measurements") or {}).items())

    previous = ((options.get("previous_results") or {}).get("A06") or {}).get(name) or {}
    retained_studies = (previous.get("metrics") or {}).get("native_measurement_studies") or []
    for entry in entries:
        if isinstance(entry, dict) and entry.get("kind") == "incremental_capture":
            import analog_incremental_capture as incremental
            row = incremental.consume_study(project, name, entry, options, run, step)
            studies.append(row)
            if step == "A06":
                method_mismatches.append(_incremental_method_mismatch(spec, row))
                calibrations.append(row.get("calibration") or {"status": "NOT_MEASURED",
                                    "detail": "the study produced no calibration: " + str(row.get("detail"))})
            outputs += row.get("outputs", [])
            executions += row.get("executions", [])
            native_inputs.update(row.get("native_inputs", {}))
            if row["status"] == "PASS":
                methods += [{"label": _measurement_key(key), "analysis": "TRAN" if ".tran" in row.get("analyses", []) else None,
                             "native": True} for key in row.get("definitions", [])]
                analyses.update(row.get("analyses", []))
                measured = row.get("measurements", {})
                binding = {"measurements": {key: {"analysis": "TRAN" if ".tran" in row.get("analyses", []) else None,
                                                  "unit": "bit" if key == "enob" else "dB"}
                                             for key in measured}}
                graded = _context_rows(spec, binding, measured)
                if "operating_condition" in row:
                    for metric in graded:
                        metric["operating_condition"] = row["operating_condition"]
                attributed += graded
                values.update({row["name"]: row["native_value"] for row in graded if row["status"] in MEASURED_STATES})
            continue
        if not isinstance(entry, dict) or not entry.get("testbench") or not entry.get("bindings"):
            studies.append({"status": "NOT_MEASURED", "detail": "measurement study lacks template/bindings"})
            calibrations.append(studies[-1])
            continue
        template = _path(project, entry["testbench"], netlist.parent)
        bindings_path = _path(project, entry["bindings"], netlist.parent)
        bindings = _read(bindings_path)
        if not template.is_file() or not isinstance(bindings, dict):
            studies.append({"status": "NOT_MEASURED", "detail": "measurement study input absent"})
            calibrations.append(studies[-1])
            continue
        candidates = ([entry["result"]] if entry.get("result") else []) + [row["result"]
            for row in retained_studies if row.get("bindings_path") == str(bindings_path.resolve()) and row.get("result")]
        record, result_path = None, None
        for candidate in candidates:
            path = _path(project, candidate, netlist.parent)
            data = _read(path)
            if valid(data, template, bindings_path, bindings):
                record, result_path = data, path
                break
        reused = record is not None
        if record is None:
            destination = _attempt(project, step + "-measurements", name)
            result_path = destination / "result.json"
            execution = run("analog_bound_measurements.py", [str(project), "--netlist", str(netlist),
                "--testbench", str(template), "--bindings", str(bindings_path), "--out", str(destination),
                "--container", str(options.get("container", "")), "--image", str(options.get("image", ""))],
                outputs=[str(result_path)])
            executions.append(execution)
            record = _read(result_path)
            if not valid(record, template, bindings_path, bindings):
                studies.append({"status": "NOT_MEASURED", "detail": "native study has no current input/log-bound terminal result"})
                calibrations.append(studies[-1])
                continue
        native = record.get("executions") or []
        codes = [execution.get("returncode") for execution in native]
        transcript = "\n".join(Path(execution["log"]).read_text(errors="replace") for execution in native)
        interrupted = any(code in (130, 137, 143) or isinstance(code, int) and code < 0 for code in codes)
        native_failed = any(isinstance(code, int) and code != 0 for code in codes) or any(
            sweep._scan_analysis_failures(transcript)) or re.search(
                r"(?im)\bfatal(?: error)?\b|\bsimulation(?:\(s\)|s)?\s+aborted\b|\btimestep too small\b", transcript)
        state = record.get("status") if record.get("status") in ("PASS", "FAIL", "NOT_MEASURED") else "NOT_MEASURED"
        if interrupted or any(not isinstance(code, int) for code in codes):
            state = "NOT_MEASURED"
        elif native_failed:
            state = "FAIL"
        studies.append({"status": state, "result": str(result_path), "bindings_path": str(bindings_path.resolve()),
                        "reused": reused, "measurements": record.get("measurements", {}),
                        "capture": record.get("capture"), "scope": record.get("scope"),
                        "native_returncodes": codes})
        outputs.append(str(result_path))
        if record.get("capture"):
            outputs.append(record["capture"]["path"])
        if state == "PASS":
            actual = record.get("bindings") or {}
            kind = (actual.get("analysis") or {}).get("kind")
            actual = {"measurements": {key: {**binding, "analysis": kind} for key, binding in
                                       (actual.get("measurements") or {}).items()}}
            graded = _context_rows(spec, actual, record.get("measurements", {}))
            attributed += graded
            methods += [{"label": row["name"], "native": True, **actual["measurements"][row["label"]]}
                        for row in graded if row["status"] in MEASURED_STATES]
            if kind:
                analyses.add("." + kind.lower())
            native_inputs.update({f"study:{len(studies)}:{role}": view
                                  for role, view in (record.get("native_inputs") or {}).items()})
            for key, value in record.get("measurements", {}).items():
                if key not in values and any(row["label"] == key and row["status"] in MEASURED_STATES for row in graded):
                    values[key] = value
                    units[key] = (actual.get("measurements", {}).get(key) or {}).get("unit")
        if step == "A06":
            # Known-stimulus calibration: the same bench on an ideal reference.
            if state != "PASS":
                calibrations.append({"status": "NOT_MEASURED", "detail": "the study itself did not complete"})
                continue
            calibration, execution = _calibrate_bench(project, name, step, netlist, template, bindings_path,
                                                      options, run)
            executions.append(execution)
            calibrations.append(calibration)
            outputs.append(calibration["report"])
    violations = [row["label"] for row in attributed if row["violation"]]
    context, _ = _context_coverage(spec, methods, attributed, analyses)
    coverage = context["source_measurement_coverage"]
    missing_analyses = context["analysis_coverage"]["missing"]
    definitions = set(context["measurement_definition_coverage"]["defined"])
    explicit = config.get("required_measurements", [])
    explicit_valid = (isinstance(explicit, list) and all(isinstance(key, str) for key in explicit)
                      and (bool(explicit) or "required_measurements" not in config))
    method_required = set(coverage["required"]) | ({key.casefold() for key in explicit} if explicit_valid else set())
    method_missing = sorted(method_required - definitions)
    metrics = {**values, "native_measurement_studies": studies, "source_measurement_coverage": coverage,
               "attributed_measurements": attributed,
               "measurement_definition_coverage": {"source_required": sorted(method_required),
                    "defined": sorted(definitions), "missing": method_missing},
               "analysis_coverage": {"source_required": coverage.get("analyses", []),
                    "observed": sorted(analyses), "missing": missing_analyses},
               "measured_spec_violations": violations,
               "ungraded_native_units": [row["label"] for row in attributed if row["status"] not in MEASURED_STATES],
               "observed_without_source_limit": sorted({row["name"] for row in attributed
                                                        if row["status"] == "OBSERVED"})}
    if completed is not None:
        metrics.update(op_measurements=completed["measurements"], op_units=completed["units"])
    if step == "A06":
        checks = method_mismatches + [row["unit_mismatch"] for row in attributed]
        known_mismatches = sum(value is True for value in checks)
        # A proved violation remains a violation beside an unresolved method;
        # zero is meaningful only when every applicable comparison is known.
        if known_mismatches or (checks and all(value is False for value in checks)):
            metrics["unit_mismatches"] = known_mismatches
    if calibrations:
        metrics["known_stimulus_calibration_studies"] = [
            {key: row.get(key) for key in ("bench", "status", "value", "detail", "criterion", "reference", "report",
                                            "solver_tolerances", "rows", "recovered", "expected",
                                            "normalized_input", "first_difference_index") if key in row}
            for row in calibrations]
        counts = [row.get("value") for row in calibrations]
        if all(row.get("status") in ("PASS", "FAIL") and type(value) is int and value >= 0
               for row, value in zip(calibrations, counts)):
            metrics["known_stimulus_calibration"] = sum(counts)
    complete = (bool(coverage["required"]) and not missing_analyses
                and explicit_valid and not method_missing and (step == "A06" or not coverage["missing"])
                and all(row["status"] == "PASS" for row in studies)
                and (step == "A06" or all(row["status"] in MEASURED_STATES for row in attributed
                    if _method_matches(_measurement_requirements(spec)[0].get(row["name"], {}), row))))
    status = "FAIL" if violations or any(row["status"] == "FAIL" for row in studies) else "PASS" if complete else "NOT_MEASURED"
    absent = method_missing if step == "A06" else sorted(set(method_missing) | set(coverage["missing"]))
    detail = ("native study methods cover source requirements" if complete and step == "A06" else
              "native study measurements cover source requirements" if complete else
              "explicit native studies retained; whole-block measurement coverage remains incomplete")
    if violations:
        detail = "native study measurements violate source limits: " + ", ".join(violations)
    elif any(row["status"] == "FAIL" for row in studies):
        detail = "native measurement study failed"
    if absent:
        detail += "; source requirements missing: " + ", ".join(absent)
    if missing_analyses:
        detail += "; source analyses missing: " + ", ".join(missing_analyses)
    if not explicit_valid:
        detail += "; explicit required measurement names are invalid"
    result = _result(status, detail,
                   outputs=outputs, metrics=metrics, executions=executions)
    result["native_inputs"] = native_inputs
    if completed is not None:
        result["reused_native"] = True
    return result


def _has_incremental_study(project, name, config):
    entries = config.get("measurement_studies")
    if entries is None:
        entries = _read(project / "phase3/analog" / name / "measurement_studies.json")
        entries = entries.get("studies", []) if isinstance(entries, dict) else entries
    return isinstance(entries, list) and any(isinstance(entry, dict) and
        entry.get("kind") == "incremental_capture" for entry in entries)


def _measurement_bindings(netlist, spec_path, config):
    from analog_meas_from_spec_gen import measurement_commands

    normalize = lambda key: sweep.normalize_spec_label(str(key)) or str(key).casefold()
    topology = _read(netlist.parent / "topology.json")
    testbench = topology.get("testbench") if isinstance(topology, dict) else None
    defaults = testbench.get("measurements") if isinstance(testbench, dict) else None
    overridden = {"netlist", "spec", "testbench", "nominal_testbench", "testbench_inputs"}
    methods = ({normalize(key): value for key, value in defaults.items()}
               if isinstance(defaults, dict) and not overridden.intersection(config)
               and not (netlist.parent / "testbench_inputs.json").is_file() else {})
    source = _read(spec_path) or {}
    if methods:
        # The delivered deck carries the emitter's rendered OP methods (e.g. its
        # load-current probe), so compare with that form, not the IR template.
        from analog_a3_netlist_emit import op_measurements
        try:
            rendered = {normalize(key): value for key, value in op_measurements(topology, source).items()}
        except (ValueError, KeyError, TypeError, AttributeError):
            rendered = {}  # an unrenderable IR keeps the existing comparison
        methods = {key: rendered.get(key, value) for key, value in methods.items()}
    for row in source.get("specs") or []:
        if isinstance(row, dict) and "measurement" in row:
            methods[normalize(row.get("name", ""))] = row["measurement"]
    for key, binding in methods.items():
        try:
            commands, _ = measurement_commands(key, binding)
        except ValueError:
            methods[key] = None
            continue
        if key not in _measurement_names("\n".join(commands)):
            methods[key] = None
    return methods


def _stream_nominal_transient(deck, rawfile):
    """Use ngspice's streaming run and reload to avoid cloning the plot."""
    text = _nominal_raw_deck(deck, rawfile)
    if text is None:
        return None
    replay = rawfile.with_suffix(".sp")
    atomic_write_text(replay, text)
    return replay


def _nominal_raw_deck(deck, rawfile, *, regrade=False):
    """The streaming deck's text, or with regrade the deck that only loads the
    retained rawfile and runs the same control-mode measurements (no analysis)."""
    text = deck.read_text()
    control = re.search(r"(?im)^([ \t]*\.control[ \t]*\n)[ \t]*tran[ \t]+([^\n]+)\n", text)
    if not control:
        return None
    top = _top_text(deck)
    if len(_ANALYSIS.findall(top)) != 1 or re.search(r"(?im)^[ \t]*\.meas(?:ure)?\b", top):
        return None
    if text[control.end():].lstrip(" \t").startswith("+"):
        return None
    path = str(rawfile)
    # The control parser folds run arguments to lowercase before expanding
    # variables. setcs preserves the path, including the attempt's A07 directory.
    if re.fullmatch(r"[/a-zA-Z0-9_.-]+", path) is None:
        raise ValueError("ngspice rawfile path contains an unsupported character")
    if regrade:
        # Batch ngspice with no analysis reports "no simulations run!" and exits 1
        # after the control block; quitting at its end keeps the run clean.
        tail, count = re.subn(r"(?im)^([ \t]*)\.endc\b", r"\1quit 0\n\1.endc", text[control.end():], count=1)
        if count != 1:
            return None
        return (text[:control.start()] + control[1] + f"setcs vibeic_nominal_raw = {path}\n"
                + "load $vibeic_nominal_raw\nunset vibeic_nominal_raw\n" + tail)
    return (text[:control.start()] + ".tran " + control[2] + "\n"
            + control[1] + f"set filetype=binary\nsetcs vibeic_nominal_raw = {path}\n"
            + "run $vibeic_nominal_raw\nload $vibeic_nominal_raw\nunset vibeic_nominal_raw\n"
            + text[control.end():])


_LIB_FILE = re.compile(r"(?im)^[ \t]*\.lib[ \t]+([^\n]+)")
_CONTROL_SOURCE = re.compile(r"(?im)^[ \t]*source[ \t]+([^\n]+)")
_SOURCEPATH = re.compile(r"(?im)^[ \t]*set(?:cs)?[ \t]+sourcepath[ \t]*=[ \t]*\(([^)]*)\)")
_OSDI = re.compile(r"(?im)^[ \t]*(?:pre_)?(?:osdi|codemodel)[ \t]+([^\n]+)")


def _expand(text, environment):
    return re.sub(r"\$(\w+)|\$\{(\w+)\}", lambda m: environment.get(m.group(1) or m.group(2), m.group(0)), text)


def _deck_closure(deck, seen=None, *, search=()):
    """Every file ngspice reads for `deck`: the deck and, recursively, each
    `.include`, `.lib <file> <section>` and control `source` it names. A relative
    name is looked up beside the file that names it, then in each `search`
    folder (ngspice's working folder and sourcepath); one found nowhere is
    recorded as missing (None), so that its later appearance changes the closure."""
    seen = {} if seen is None else seen
    deck = Path(deck).resolve()
    if str(deck) in seen:
        return seen
    if not deck.is_file():
        seen[str(deck)] = None
        return seen
    seen[str(deck)] = _sha256_file(deck)
    text = _deck_text(deck)
    for pattern, minimum in ((_INCLUDE, 1), (_LIB_FILE, 2), (_CONTROL_SOURCE, 1)):
        for match in pattern.finditer(text):
            try:
                parts = shlex.split(match.group(1))
            except ValueError:
                continue
            if len(parts) < minimum:
                continue
            candidate = Path(parts[0])
            if not candidate.is_absolute():
                folders = [deck.parent, *search]
                candidate = next((Path(folder) / candidate for folder in folders
                                  if (Path(folder) / candidate).is_file()), deck.parent / candidate)
            _deck_closure(candidate, seen, search=search)
    return seen


def _sha256_file(path):
    import hashlib
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 22), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _kept_waveform_identity(rawfile_sha, deck, environment):
    """The reuse key of a kept nominal waveform: its bytes, every file ngspice
    reads for the testbench, and the simulator that produced it (the same
    simulator and startup components glitch_deck_cache.deck_key keys on, the
    startup ngspice was pointed at with SPICE_USERINIT_DIR, and every compiled
    model binary - OSDI or XSPICE code model - that the startups, ngspice's
    spinit or the testbench load). Raises OSError/ValueError when a component
    cannot be read; the caller then keeps no identity / refuses the re-grade."""
    import glitch_deck_cache as cache
    deck = Path(deck).resolve()
    environment = {**os.environ, **{key: str(value) for key, value in (environment or {}).items()}}
    startups = {"cwd+home": cache._startup(deck.parent)}
    user = environment.get("SPICE_USERINIT_DIR")
    if user:
        path = Path(user) / ".spiceinit"
        startups["SPICE_USERINIT_DIR"] = path.read_text() if path.is_file() else "absent"
    # ngspice's own spinit (hashed by simulator_id) loads the XSPICE code models;
    # the testbench itself may load models too: their binaries are keyed below.
    exe = shutil.which("ngspice")
    spinit = Path(exe).resolve().parent.parent / "share/ngspice/scripts/spinit" if exe else None
    loaded = (spinit.read_text(errors="replace") if spinit and spinit.is_file() else "") + "\n" + _deck_text(deck)
    texts = "\n".join(startups.values())
    search = [deck.parent] + [Path(_expand(word, environment)) for match in _SOURCEPATH.finditer(texts)
                              for word in shlex.split(match.group(1)) if not word.startswith("$sourcepath")]
    osdi = {}
    for match in _OSDI.finditer(texts + "\n" + loaded):
        words = shlex.split(_expand(match.group(1), environment))
        if not words:
            continue
        # A model named on a line ngspice does not execute (ngspice's own spinit
        # lists its bundled OSDI models under `if $?osdi_enabled` after `unset
        # osdi_enabled`) may not exist: it is recorded as absent, so that its
        # later appearance changes the identity. One that ngspice loads must
        # exist, or ngspice itself fails the run.
        path = Path(words[0])
        osdi[str(path.resolve()) if path.is_file() else words[0]] = _sha256_file(path) if path.is_file() else None
    closure = _deck_closure(deck, search=search)
    closure["testbench"] = closure.pop(str(deck))
    return {"rawfile_sha256": rawfile_sha, "closure": closure,
            "simulator": json.loads(cache.simulator_id()),
            "startup": {name: hashlib_sha(text) for name, text in startups.items()},
            "osdi": osdi}


def hashlib_sha(text):
    import hashlib
    return hashlib.sha256(text.encode()).hexdigest()


def _kept_identity(rawfile):
    return Path(str(rawfile) + ".identity.json")


def _raw_incomplete(rawfile):
    """Why a retained ngspice binary rawfile cannot be graded, or ''."""
    try:
        with open(rawfile, "rb") as stream:
            header = bytearray()
            for line in stream:
                if line.rstrip() == b"Binary:":
                    break
                header.extend(line)
            else:
                return "retained waveform has no binary section"
            variables = re.search(rb"No\. Variables:\s*(\d+)", header)
            points = re.search(rb"No\. Points:\s*(\d+)", header)
            if not variables or not points or b"complex" in header.lower():
                return "retained waveform header is not a real binary plot"
            size = stream.tell() + int(points[1]) * int(variables[1]) * 8
    except OSError as exc:
        return f"retained waveform is unreadable: {exc}"
    if int(points[1]) == 0:
        return "retained waveform holds no points"
    if Path(rawfile).stat().st_size != size:
        return "retained waveform is truncated or extended"
    return ""


def _nominal(project, name, config, options, run, *, step="A07"):
    netlist, deck, spec_path = _inputs(project, name, config)
    declared_inputs = {}
    studies = None
    if step == "A07":
        try:
            if _testbench_inputs_path(project, name, config) is not None:
                destination = _attempt(project, step, name)
                text, declared_inputs = _declared_testbench(project, name, config, destination)
                if text is None:
                    raise ValueError("declared testbench inputs disappeared during rendering")
                deck = destination / ("tb_" + name + ".sp")
                atomic_write_text(deck, text)
        except ValueError as exc:
            return _result("NOT_MEASURED", str(exc))
    native_inputs = {role: {'path': str(path.resolve())}
                     for role, path in (("netlist", netlist), ("testbench", deck), ("spec", spec_path))}
    native_inputs.update(declared_inputs)
    regraded = None

    def result(status, detail, **values):
        measured_inputs = values.pop("native_inputs", {})
        if studies is not None:
            values["outputs"] = list(dict.fromkeys([*studies["outputs"], *values.get("outputs", [])]))
            current = values.get("executions", [])
            values["executions"] = [row for row in studies["executions"] if row not in current] + current
        row = {**_result(status, detail, **values), "native_inputs": {**native_inputs, **measured_inputs}}
        if studies is not None and studies.get("reused_native"):
            row["reused_native"] = True
        if regraded is not None:
            row["detail"] = f"re-graded from kept waveform, no simulation ({regraded['path']}): {row['detail']}"
            row["native_inputs"]["kept_waveform"] = regraded
            row["metrics"]["regraded_from"] = regraded
        return row

    status, detail, required = _validate_deck(netlist, deck, config)
    if status != "PASS":
        studies = _bound_studies(project, name, config, options, run, step) if (
            status == "NOT_MEASURED" and netlist.is_file()) else None
        if studies is not None:
            return result(studies["status"], studies["detail"], metrics=studies["metrics"],
                          outputs=studies["outputs"], executions=studies["executions"],
                          native_inputs=studies.get("native_inputs", {}))
        return result(status, detail)
    if step == "A07":
        if _completed_op(project, name, config, options) is not None:
            studies = _bound_studies(project, name, config, options, run, step)
            if studies["status"] == "FAIL" or (
                    set(studies["metrics"]["analysis_coverage"]["source_required"]) <= {".op"}
                    and not studies["metrics"]["analysis_coverage"]["missing"]
                    and not studies["metrics"]["measurement_definition_coverage"]["missing"]):
                return result(studies["status"], studies["detail"], metrics=studies["metrics"],
                              native_inputs=studies.get("native_inputs", {}))
        readiness, missing = _source_deck_coverage(spec_path, deck)
        if studies is not None:
            for field, present in (("measurement_definition_coverage", "defined"), ("analysis_coverage", "observed")):
                coverage = readiness[field]
                coverage[present] = sorted(set(coverage[present]) | set(studies["metrics"][field][present]))
                coverage["missing"] = sorted(set(coverage["source_required"]) - set(coverage[present]))
            missing = any(readiness[field]["missing"] for field in ("measurement_definition_coverage", "analysis_coverage"))
        if missing:
            if studies is None:
                studies = _bound_studies(project, name, config, options, run, step)
            if studies is not None:
                return result(studies["status"], studies["detail"],
                              metrics={**readiness, **studies["metrics"]}, outputs=studies["outputs"],
                              executions=studies["executions"], native_inputs=studies.get("native_inputs", {}))
            return result("NOT_MEASURED", missing, metrics=readiness)
        # Diagnostics remain in metrics. Only source requirements (or an
        # explicit required list) have electrical acceptance limits.
        source_required = readiness["measurement_definition_coverage"]["source_required"]
        if declared_inputs and source_required and "required_measurements" not in config:
            required = source_required
    # Retention verifies ngspice's own live -o stream. The executor's captured
    # stdout log is written only after exit and cannot identify running work.
    native_log = _attempt(project, step, name) / "ngspice.log"
    native_report = native_log.with_name("measures.json")
    execution_deck = deck
    native_outputs = [str(native_log)]
    retained = os.environ.get("VIBEIC_REGRADE_NOMINAL_RAW") if step == "A07" else None
    kept = None
    if retained:
        # Grade-only replay: the deck's own control-mode measurements run on the
        # retained nominal waveform; ngspice runs no analysis. Only a waveform
        # this exact deck streamed (its retained streaming deck matches) is used.
        rawfile = Path(retained)
        stream_text = _nominal_raw_deck(deck, rawfile)
        if stream_text is None:
            return result("NOT_MEASURED", "nominal deck has no single leading control-mode transient to re-grade")
        sibling = rawfile.with_suffix(".sp")
        if not rawfile.is_file() or not sibling.is_file() or sibling.read_text() != stream_text:
            return result("NOT_MEASURED", f"retained nominal waveform {rawfile} is absent or was not "
                          "streamed by this nominal deck")
        why = _raw_incomplete(rawfile)
        if why:
            return result("NOT_MEASURED", why)
        # The kept waveform is bound to everything ngspice read when it was
        # simulated (deck closure) and to its own bytes; any change refuses.
        # The kept waveform is bound to its bytes, everything ngspice read for the
        # deck and the simulator that produced it (_kept_waveform_identity). The
        # bytes are checked here; the rest after the load-only run, against the
        # environment that run actually used.
        identity = _read(_kept_identity(rawfile))
        raw_sha = _sha256_file(rawfile)
        if not isinstance(identity, dict) or identity.get("rawfile_sha256") != raw_sha:
            return result("NOT_MEASURED", f"kept waveform {rawfile} has no recorded identity or its bytes changed")
        execution_deck = native_log.with_name("regrade.sp")
        atomic_write_text(execution_deck, _nominal_raw_deck(deck, rawfile, regrade=True))
        regraded = {"path": str(rawfile.resolve()), "sha256": raw_sha}
    elif step == "A07" and os.environ.get("VIBEIC_KEEP_NOMINAL_RAW") == "1":
        directory = os.environ.get("VIBEIC_NOMINAL_RAW_DIR")
        rawfile = (Path(directory) / f"{native_log.parent.name}-{name}.raw" if directory
                   else native_log.with_name("transient.raw"))
        if directory:
            rawfile.parent.mkdir(parents=True, exist_ok=True)
        replay_deck = _stream_nominal_transient(deck, rawfile)
        if replay_deck is not None:
            execution_deck = replay_deck
            native_outputs.append(str(rawfile))
            kept = (rawfile, deck)
    execution = run("@ngspice", ["-b", str(execution_deck), "-o", str(native_log),
                                  "--json-measure=" + str(native_report)],
                    cwd=deck.parent, outputs=native_outputs)
    if kept and execution.get("returncode") == 0 and kept[0].is_file():
        try:
            atomic_write_text(_kept_identity(kept[0]), json.dumps(_kept_waveform_identity(
                _sha256_file(kept[0]), kept[1], execution.get("native_environment")), indent=1) + "\n")
        except (OSError, ValueError):
            pass  # no identity: this waveform can never be re-graded
    if regraded is not None:
        try:
            used = _kept_waveform_identity(regraded["sha256"], deck, execution.get("native_environment"))
        except (OSError, ValueError) as exc:
            used = {"error": str(exc)}
        recorded = _read(_kept_identity(Path(regraded["path"])))
        if used != recorded:
            changed = sorted(key for key in ("rawfile_sha256", "closure", "simulator", "startup", "osdi", "error")
                             if not isinstance(recorded, dict) or used.get(key) != recorded.get(key))
            regraded = None
            return result("NOT_MEASURED", f"kept waveform {rawfile} does not match its recorded identity "
                          f"(differs: {', '.join(changed)}); the re-grade is discarded", executions=[execution])
    execution = {**execution, "stdout_path": str(native_log)}
    transcript = _log_text(execution)
    metrics = {key.casefold(): value for key, value in sweep.native_meas_rows(transcript).items()}
    for match in sweep._MEAS_LINE_RE.finditer(transcript):
        for key, value in sweep._KV_RE.findall(match.group(1)):
            metrics.setdefault(key.casefold(), float(value))
    from flow_native_analog import _source_unit_value
    source_required = _source_measurement_coverage(spec_path, [])["required"]
    required = sorted(set(required) | set(source_required))
    limits = _bounds(spec_path, config, required)
    # A required row whose source declares no limit is an observation: a finite
    # native value measures it; it is never graded and never stands in for a limit.
    unbounded, unreadable = _without_limit(spec_path, project, name)
    unbounded -= set(limits)
    observed = {}
    bindings = _measurement_bindings(netlist, spec_path, config)
    methods = _measurement_methods(_deck_text(deck))
    selected = {row["label"] for row in methods if row["label"] in source_required}
    requirements, _ = _measurement_requirements(spec_path)
    report = _read(native_report)
    report = report if isinstance(report, list) else []
    scalars = _meas_scalars(transcript)
    measured_values = dict(metrics)
    for key in source_required:
        measured_values.pop(key, None)
    canonical = []
    for key in sorted(selected):
        candidates = [row for row in methods if row["label"] == key]
        required_method = dict(requirements.get(key, {}))
        declared_binding = bindings.get(key)
        if isinstance(declared_binding, dict):
            for field in ("analysis", "expression", "statistic", "from_s", "to_s", "at", "frequency_hz"):
                if field in declared_binding:
                    required_method[field] = declared_binding[field]
        applicable = [row for row in candidates if _method_matches(required_method, row)]
        observations = []
        for method in applicable:
            if method["kind"] == "echo":
                # A transcript scalar cannot disambiguate duplicate echo labels.
                if len(candidates) == 1:
                    observations.append(scalars.get(key))
            elif method["kind"] == "meas" and len(candidates) == 1:
                observations.extend(row.get("value") if row.get("pass") is True else None
                    for row in report if isinstance(row, dict)
                    and _measurement_key(row.get("name", "")) == key
                    and str(row.get("analysis", "")).upper() == method["analysis"]
                    and str(row.get("type", "")).upper() == method["statistic"])
        if not observations:
            observations = [None]
        outcomes = []
        for native_value in observations:
            binding = dict(bindings.get(key) or {})
            if applicable:
                unit = binding.get("unit") if "unit" in binding else applicable[0].get("unit")
                binding = {**binding, **applicable[0], "unit": unit}
            rows = _context_rows(spec_path, {"measurements": {key: binding}}, {key: native_value})
            canonical.extend(rows)
            outcomes.extend(rows)
        if outcomes and all(row["status"] == "PASS" for row in outcomes):
            measured_values[key] = outcomes[-1]["value"]
        elif key in unbounded and outcomes and all(row["status"] in MEASURED_STATES for row in outcomes):
            observed[key] = outcomes[-1]["value"]
    retained = [row for row in (studies["metrics"]["attributed_measurements"] if studies is not None else [])
                if row["name"] not in selected]
    for row in retained:
        if row["status"] == "PASS":
            measured_values[row["name"]] = row["value"]
        elif row["name"] in unbounded and row["status"] in MEASURED_STATES:
            observed[row["name"]] = row["value"]
    if studies is not None:
        metrics = {**studies["metrics"], **readiness, **metrics}
    if canonical or retained:
        metrics["attributed_measurements"] = [*retained, *canonical]
        metrics["measured_spec_violations"] = sorted({row["label"] for row in
            metrics["attributed_measurements"] if row["violation"]})
        metrics["ungraded_native_units"] = sorted({row["label"] for row in
            metrics["attributed_measurements"] if row["status"] != "PASS"})
    failures = sweep._scan_analysis_failures(transcript)
    aborted = re.search(r"(?im)\bfatal(?: error)?\b|\bsimulation(?:\(s\)|s)?\s+aborted\b|\btimestep too small\b", transcript)
    native_failure = bool(failures[0] or failures[1] or failures[2] or aborted)
    rc = execution.get("returncode")
    interrupted = isinstance(rc, int) and (rc < 0 or rc in (130, 137, 143))
    coverage = _source_measurement_coverage(spec_path, [
        {"name": key, "value": value, "status": "PASS"} for key, value in measured_values.items()])
    if coverage["required"]:
        required = sorted(set(required) | set(coverage["required"]))
        metrics["source_measurement_coverage"] = coverage
    observed = {key: value for key, value in observed.items() if key not in measured_values
                and isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)}
    unread = {key: unreadable[key] for key in required if key in unreadable and key not in limits}
    missing = [key for key in required if key not in observed and key not in unread and (
               not isinstance(measured_values.get(key), (int, float)) or not math.isfinite(measured_values[key]))]
    graded = [key for key in required if key not in observed and key not in unread]
    malformed = []
    violated = [row["label"] for row in canonical if row["violation"]]
    for key in graded:
        bound = limits.get(key)
        if not isinstance(bound, dict) or not any(k in bound for k in ("min", "max")):
            malformed.append(key)
            continue
        for edge in ("min", "max"):
            limit = bound.get(edge)
            if limit is None:
                continue
            if isinstance(limit, bool) or not isinstance(limit, (int, float)) or not math.isfinite(limit):
                malformed.append(key)
                continue
            if key not in missing and ((edge == "min" and measured_values[key] < limit)
                                       or (edge == "max" and measured_values[key] > limit)):
                violated.append(key)
    # Partial coverage removes PASS; it cannot erase a measured violation.
    if violated:
        detail = "native measurement outside declared spec limit: " + ", ".join(sorted(set(violated)))
        if missing:
            detail += "; native measurement absent or non-finite: " + ", ".join(missing)
        return result("FAIL", detail, metrics=metrics, executions=[execution])
    if native_failure:
        return result("FAIL", "native ngspice reports an analysis or measurement error",
                       metrics=metrics, executions=[execution])
    if interrupted:
        return result("NOT_MEASURED", "native ngspice execution was interrupted",
                       metrics=metrics, executions=[execution])
    if rc != 0:
        return result("FAIL", "native ngspice did not complete successfully",
                       metrics=metrics, executions=[execution])
    if unread:
        return result("NOT_MEASURED", "source limit was written but could not be read: "
                      + "; ".join(f"{key} ({text})" for key, text in sorted(unread.items())),
                       metrics=metrics, executions=[execution])
    if missing:
        return result("NOT_MEASURED", "native measurement absent or non-finite: " + ", ".join(missing),
                       metrics=metrics, executions=[execution])
    if not any(key in limits for key in graded):
        return result("NOT_MEASURED", "no limit-bearing measurement was graded",
                       metrics=metrics, executions=[execution])
    if not limits or set(graded) - set(limits):
        return result("NOT_MEASURED", "native measurements obtained; required numeric spec limits are absent",
                       metrics=metrics, executions=[execution])
    if malformed:
        return result("NOT_MEASURED", "numeric spec limit is malformed: " + ", ".join(sorted(set(malformed))),
                       metrics=metrics, executions=[execution])
    return result("PASS", "native DUT measurements satisfy the declared testbench limits",
                   outputs=[str(deck)], metrics=metrics, executions=[execution])


def run_step(step_id, project, block, options, run):
    """Run one Default simulation responsibility; preserve the native result."""
    project = Path(project).resolve()
    name = str(block.get("name") or block.get("block") or "")
    if not name or Path(name).name != name or name in (".", ".."):
        return _result("NOT_MEASURED", "analog block name is absent or invalid")
    try:
        config = _selected_config(project, options, block, step_id)
    except (OSError, ValueError) as exc:
        return _result('NOT_MEASURED', str(exc))
    if step_id == "A10":
        calibration = config.get("calibration")
        features = options.get("features") or (options.get("config") or {}).get("features") or {}
        if calibration is False or (isinstance(calibration, dict) and calibration.get("applicable") is False) or features.get("analog_trim") is False:
            return _result("NOT_APPLICABLE", "project declares no applicable trim/calibration algorithm")
        if not isinstance(calibration, dict) or not calibration.get("testbench"):
            return _result("NOT_MEASURED", "source-provided calibration DUT testbench is absent")
        config = {**config, **calibration}
    if step_id in ("A07", "A08", "A09", "A10"):
        active = _active_runs(options, name)
        independent_capture = step_id == "A07" and _has_incremental_study(project, name, config)
        if (active or name in (options.get("active_blocks") or [])) and not independent_capture:
            return _result("NOT_MEASURED", "existing native jobs are running; duplicate simulation was not launched",
                           executions=active)
    if step_id == "A06":
        netlist, deck, spec = _inputs(project, name, config)
        status, detail, required = _validate_deck(netlist, deck, config)
        executions, outputs = [], [str(deck)] if deck.is_file() else []
        metrics = {"required_measurements": required}
        if deck.is_file():
            metrics["measurement_window_errors"] = _measurement_window_errors(_top_text(deck))
        if status != "PASS":
            studies = _bound_studies(project, name, config, options, run, step_id) if (
                status == "NOT_MEASURED" and netlist.is_file()) else None
            if studies is not None:
                result = _result(studies["status"], studies["detail"], outputs=studies["outputs"],
                    metrics={**metrics, **studies["metrics"]}, executions=studies["executions"])
                result["native_inputs"] = studies.get("native_inputs", {})
                if studies.get("reused_native"):
                    result["reused_native"] = True
                return result
            return _result(status, detail, outputs=outputs, metrics=metrics)
        coverage, missing = _source_deck_coverage(spec, deck)
        metrics.update(coverage)
        if config.get("generate_measurements") and spec.is_file():
            attempt = _attempt(project, step_id, name)
            report, generated = attempt / "measurements.json", attempt / "measurements.sp"
            execution = run("analog_meas_from_spec_gen.py", [str(spec), "--out", str(generated), "--json", str(report)],
                            outputs=[str(report), str(generated)])
            executions.append(execution)
            outputs += [str(path) for path in (report, generated) if path.is_file()]
            if execution.get("returncode") != 0:
                return _result("NOT_MEASURED", "source measurement generation did not complete", outputs=outputs, executions=executions)
        studies = _bound_studies(project, name, config, options, run, step_id) if (
            _completed_op(project, name, config, options) is not None) else None
        if missing or studies is not None:
            status, detail = "NOT_MEASURED", missing
            if studies is None:
                studies = _bound_studies(project, name, config, options, run, step_id)
            if studies is not None:
                status, detail = studies["status"], studies["detail"]
                metrics = {**metrics, **studies["metrics"]}
                outputs += studies["outputs"]
                executions += studies["executions"]
        result = _result(status, detail, outputs=outputs, metrics=metrics, executions=executions)
        if studies is not None:
            result["native_inputs"] = studies.get("native_inputs", {})
            if studies.get("reused_native"):
                result["reused_native"] = True
        return result
    if step_id in ("A07", "A10"):
        if step_id == "A07" and config.get("nominal_testbench"):
            config = {**config, "testbench": config["nominal_testbench"]}
        return _nominal(project, name, config, options, run, step=step_id)
    if step_id == "A08":
        prior = (options.get("previous_results") or {}).get("A07", {})
        nominal = prior.get(name, {}) if isinstance(prior, dict) else {}
        if nominal.get("status") != "PASS":
            return _result("NOT_MEASURED", "nominal A07 has not passed; PVT sweep was not launched")
        pvt = config.get("pvt")
        if isinstance(pvt, dict) and pvt.get("kind") == "declared_testbench":
            import analog_declared_pvt as declared
            try:
                record = declared.run(project, name, config, pvt, _attempt(project, step_id, name), run)
            except (OSError, ValueError, TypeError) as exc:
                return _result("NOT_MEASURED", str(exc))
            result = _result(record["status"], record["detail"], outputs=record["outputs"],
                             metrics=record["metrics"], executions=record["executions"])
            result["native_inputs"] = record["native_inputs"]
            return result
        incremental = isinstance(pvt, dict) and pvt.get("kind") == "incremental_capture"
        if isinstance(pvt, dict) and (incremental or "result" in pvt):
            reference = pvt.get("manifest") if incremental else pvt["result"]
            if not isinstance(reference, dict) or not reference.get('path'):
                return _result("NOT_MEASURED", "bound PRE PVT requires an actual result path")
            reference = {**reference, "path": str(_path(project, reference["path"], project).resolve())}
            if incremental:
                try:
                    _incremental_source_manifest(project, name, config, options, reference,
                                                 "incremental_capture_pvt")
                except (OSError, ValueError, TypeError) as exc:
                    return _result("NOT_MEASURED", str(exc))
            report = _attempt(project, step_id, name) / "pvt-studies.json"
            if incremental:
                program, argv = "analog_incremental_pvt.py", ["run", reference["path"],
                    "--container", options["container"], "--image", options["image"],
                    "--workers", str(options.get("workers", 1)), "--cpus", str(options.get("cpus", 1)),
                    "--json", str(report)]
            else:
                program, argv = "analog_native_physical.py", ["pvt", str(project), "--block", name,
                    "--container", options["container"], "--image", str(options.get("image", "")),
                    "--pdk", options["pdk"], "--settings", json.dumps({"result": reference}),
                    "--json", str(report)]
            execution = run(program, argv, outputs=[str(report)])
            record = _read(report)
            record = record if isinstance(record, dict) else {}
            status = record.get("status") if record.get("status") in ("PASS", "FAIL") else "NOT_MEASURED"
            metrics = record.get("metrics")
            metrics = metrics if isinstance(metrics, dict) else {}
            _netlist, _deck, spec = _inputs(project, name, config)
            required = _source_measurement_coverage(spec, [])["required"]
            contexts = metrics.get("source_context_coverage")
            contexts = contexts if isinstance(contexts, dict) else {}
            total = metrics.get("total_corners")
            complete = (execution.get("returncode") == 0 and metrics.get("stage") == "PRE"
                and metrics.get("full_pvt_sweep_executed") is True and metrics.get("design_traceable") is True
                and isinstance(total, int) and not isinstance(total, bool) and total > 0
                and metrics.get("corners_executed") == total and bool(required)
                and not metrics.get("gaps") and not metrics.get("missing_contexts")
                and all(isinstance(contexts.get(key), dict)
                    and isinstance(contexts[key].get("required_contexts"), int)
                    and not isinstance(contexts[key]["required_contexts"], bool)
                    and contexts[key]["required_contexts"] > 0
                    and contexts[key].get("measured_contexts") == contexts[key]["required_contexts"]
                    and not contexts[key].get("missing_contexts") and not contexts[key].get("gaps")
                    for key in required))
            if metrics.get("stage") != "PRE" or status == "PASS" and not complete:
                status = "NOT_MEASURED"
            result = _result(status, record.get("detail") or "current PRE native PVT study measurements",
                outputs=[str(report), *record.get("outputs", [])], metrics=metrics, executions=[execution])
            result["native_inputs"] = record.get("native_inputs", {})
            return result
        netlist, deck, spec = _inputs(project, name, config)
        status, detail, _required = _validate_deck(netlist, deck, config)
        if status != "PASS":
            return _result(status, detail)
        result_path = netlist.parent / "corner_results.json"
        attempt = _attempt(project, step_id, name)
        previous_mtime = result_path.stat().st_mtime_ns if result_path.is_file() else None
        if result_path.is_file():
            shutil.copy2(result_path, attempt / "previous_corner_results.json")
        execution = run("analog_real_corner_sweep.py", [str(project), "--block", name, "--container", options["container"], "--pdk", options["pdk"]], outputs=[str(result_path)])
        executions = [execution]
        record = _read(result_path)
        if not isinstance(record, dict) or result_path.stat().st_mtime_ns == previous_mtime:
            return _result("NOT_MEASURED", "native PVT producer did not publish current results", executions=executions)
        metrics = {key: record.get(key) for key in ("total_corners", "corners_executed", "full_pvt_sweep_executed", "spec_results")}
        if execution.get("returncode") != 0:
            if any(row.get("status") == "FAIL" for row in record.get("spec_results", []) if isinstance(row, dict)):
                return _result("FAIL", "current native PVT results contain a measured spec failure",
                               outputs=[str(result_path)], metrics=metrics, executions=executions)
            return _result("NOT_MEASURED", "native PVT producer did not complete",
                           outputs=[str(result_path)], metrics=metrics, executions=executions)
        gate_path = attempt / "corner_check.json"
        gate = run("analog_a4_corner_sweep_check.py", [str(project), "--block", name, "--json", str(gate_path)], outputs=[str(gate_path)])
        executions.append(gate)
        outputs = [str(result_path)] + ([str(gate_path)] if gate_path.is_file() else [])
        if gate.get("returncode") == 1 or any(row.get("status") == "FAIL" for row in record.get("spec_results", []) if isinstance(row, dict)):
            return _result("FAIL", "native PVT results fail the existing per-block consumer", outputs=outputs, metrics=metrics, executions=executions)
        rows = record.get("spec_results")
        total = record.get("total_corners")
        if (gate.get("returncode") != 0 or record.get("full_pvt_sweep_executed") is not True
                or record.get("design_traceable") is not True or record.get("partial_measurement")
                or not isinstance(total, int) or total < 1 or record.get("corners_executed") != total
                or not isinstance(rows, list) or not rows
                or any(not isinstance(row, dict) or row.get("status") != "PASS" for row in rows)):
            return _result("NOT_MEASURED", "complete design-traceable PVT/spec evidence is unavailable", outputs=outputs, metrics=metrics, executions=executions)
        coverage = _source_measurement_coverage(spec, rows)
        metrics["source_measurement_coverage"] = coverage
        if coverage["detail"] or coverage["missing"]:
            detail = coverage["detail"] or ("source-required PVT measurements are missing: "
                                            + ", ".join(coverage["missing"]))
            return _result("NOT_MEASURED", detail, outputs=outputs, metrics=metrics, executions=executions)
        return _result("PASS", "native PVT sweep and existing per-block consumer passed", outputs=outputs, metrics=metrics, executions=executions)
    if step_id == "A09":
        stats = config.get("statistics", {})
        features = options.get("features") or (options.get("config") or {}).get("features") or {}
        if stats is False or (isinstance(stats, dict) and stats.get("applicable") is False) or features.get("analog_statistics") is False:
            return _result("NOT_APPLICABLE", "project declares statistics/mismatch verification inapplicable")
        prior = (options.get("previous_results") or {}).get("A07", {})
        nominal = prior.get(name, {}) if isinstance(prior, dict) else {}
        if nominal.get("status") != "PASS":
            return _result("NOT_MEASURED", "nominal A07 has not passed; Monte Carlo was not launched")
        attempt = _attempt(project, step_id, name)
        report = attempt / "mc.json"
        count = stats.get("n", 100) if isinstance(stats, dict) else 100
        if isinstance(count, bool) or not isinstance(count, int) or count < 1:
            return _result("NOT_MEASURED", "Monte Carlo sample count must be a positive integer")
        incremental = isinstance(stats, dict) and stats.get("kind") == "incremental_capture"
        population = isinstance(stats, dict) and "references" in stats
        exports, measured_inputs = [], {}
        if incremental:
            try:
                manifest_path, manifest = _incremental_source_manifest(project, name, config, options,
                    stats.get("manifest"), "incremental_capture_statistics")
                samples = manifest.get("requested_samples")
                if "n" not in stats:
                    count = samples
                if (not isinstance(samples, int) or isinstance(samples, bool)
                        or samples < 2 or samples != count):
                    raise ValueError("incremental statistics require the requested >=2 native chip samples")
            except (OSError, ValueError, TypeError) as exc:
                return _result("NOT_MEASURED", str(exc))
            execution = run("analog_incremental_statistics.py", ["run", str(manifest_path),
                "--container", options["container"], "--image", options["image"],
                "--workers", str(options.get("workers", 1)), "--cpus", str(options.get("cpus", 1)),
                "--json", str(report)], outputs=[str(report)])
            wrapper = _read(report)
            wrapper = wrapper if isinstance(wrapper, dict) else {}
            record = wrapper.get("metrics")
            if not isinstance(record, dict) or record.get("stage") != "PRE":
                return _result("NOT_MEASURED", "native incremental population did not return a PRE study",
                               outputs=[str(report)], executions=[execution])
            exports, measured_inputs = wrapper.get("outputs", []), wrapper.get("native_inputs", {})
            record = {**record, "verdict": wrapper.get("status"), "reason": wrapper.get("detail"),
                      "mc_runs": record.get("samples_executed")}
        elif population:
            references = stats["references"]
            if count < 2 or not isinstance(references, list) or (not references) or any((not isinstance(ref, dict) or not ref.get('path') for ref in references)):
                return _result("NOT_MEASURED", "bound PRE statistics require >=2 samples and actual result references")
            settings = {"stage": "PRE", "samples": count, "references": [
                {**ref, "path": str(_path(project, ref["path"], project).resolve())} for ref in references]}
            execution = run("analog_native_physical.py", ["population", str(project), "--block", name,
                "--container", options["container"], "--image", str(options.get("image", "")),
                "--pdk", options["pdk"], "--settings", json.dumps(settings), "--json", str(report)],
                outputs=[str(report)])
            wrapper = _read(report)
            wrapper = wrapper if isinstance(wrapper, dict) else {}
            record = wrapper.get("metrics")
            exports, measured_inputs = wrapper.get("outputs", []), wrapper.get("native_inputs", {})
            if not isinstance(record, dict) or record.get("stage") != "PRE":
                return _result("NOT_MEASURED", "native population did not return the requested PRE study",
                               outputs=[str(report)], executions=[execution])
        else:
            execution = run("analog_native_sim.py", ["mc", str(project), "--block", name, "--container", options["container"], "--pdk", options["pdk"], "--n", str(count), "--json", str(report)], outputs=[str(report)])
            record = _read(report)
        if not isinstance(record, dict):
            return _result("NOT_MEASURED", "native Monte Carlo result is absent", executions=[execution])
        status = record.get("verdict")
        status = status if status in ("PASS", "FAIL") else "NOT_MEASURED"
        if status == "PASS" and (execution.get("returncode") != 0 or not record.get("mc_runs")
                                 or (population or incremental) and record.get("mc_runs") != count
                                 or incremental and (record.get("requested_samples") != count
                                     or record.get("native_activation_proven") is not True or record.get("gaps"))):
            status = "NOT_MEASURED"
        metrics = {key: record.get(key) for key in ("mc_runs", "mc_yield_pct", "spec_yield", "corner_results")}
        if incremental:
            metrics.update({key: record.get(key) for key in ("requested_samples", "native_activation_proven",
                            "mc_source_coverage", "cohorts", "gaps", "scope")})
        detail = str(record.get("reason") or "native Monte Carlo yield result")
        if status == "PASS":
            _netlist, _deck, spec = _inputs(project, name, config)
            rows = [{"name": key, "value": value.get("yield_pct"), "status": "PASS"}
                    for key, value in (record.get("spec_yield") or {}).items()
                    if isinstance(value, dict) and value.get("runs_scored") == record["mc_runs"]]
            coverage = _source_measurement_coverage(spec, rows)
            metrics["source_measurement_coverage"] = coverage
            if coverage["detail"] or coverage["missing"]:
                status = "NOT_MEASURED"
                detail = coverage["detail"] or ("source-required Monte Carlo measurements are missing: "
                                                 + ", ".join(coverage["missing"]))
        result = _result(status, detail, outputs=[str(report), *exports], metrics=metrics, executions=[execution])
        if population or incremental:
            result["native_inputs"] = measured_inputs
        return result
    return _result("NOT_MEASURED", "simulation responsibility is unsupported: " + str(step_id))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=["mc"])
    parser.add_argument("project", type=Path)
    parser.add_argument("--block", required=True)
    parser.add_argument("--container", required=True)
    parser.add_argument("--pdk", required=True)
    parser.add_argument("--n", type=int, default=100)
    parser.add_argument("--json", type=Path, required=True)
    args = parser.parse_args(argv)
    import analog_mc_yield_run
    report = analog_mc_yield_run.run_block(args.project.resolve(), args.block, args.container, args.pdk, args.n)
    write_json(args.json, report, indent=2, ensure_ascii=True)
    return report.get("rc", 2)


if __name__ == "__main__":
    sys.exit(main())
