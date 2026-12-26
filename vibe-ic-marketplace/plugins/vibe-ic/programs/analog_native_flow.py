"""Run the A01-A19 analog track with existing native producers.

This is the analog runner's Default dispatch table. Tool configuration and
design artifacts are inputs; a separately authored qualification registry is
not required to execute. Native errors and missing measurements remain visible.
"""
from __future__ import annotations

import vibeic_temp as _vtmp

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
import json
import math
import os
import re
import stat
import subprocess
import sys
import vibeic_temp as tempfile
import threading
import time

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from _atomic_artefact import write_json
import _path_layout as layout

STEPS = tuple(f"A{number:02d}" for number in range(1, 20))
STATUSES = {"PASS", "FAIL", "NOT_MEASURED", "NOT_APPLICABLE"}


def _read(path, default=None):
    return json.loads(path.read_text()) if path.is_file() else default


def _aggregate(rows):
    states = [row["status"] for row in rows]
    if "FAIL" in states:
        return "FAIL"
    if not states or any(state not in ("PASS", "NOT_APPLICABLE") for state in states):
        return "NOT_MEASURED"
    return "PASS"


def _local_ngspice_startup(project, cwd, image):
    """Select ngspice's existing startup stream from the attested PDK."""
    import analog_pdk_availability as availability
    from declared_pdk_is_the_pdk_used_check import declared_target

    root = availability.local_pdks_root(image)
    if root is None:
        return {}, None
    target, _ = declared_target(project)
    # Staged model libraries do not replace the runtime technology's startup.
    # Use the same installed-PDK selection as the default path; keep model
    # resolution and its project-first precedence unchanged.
    selected = availability.resolve_pdk(target, container='')
    if not selected.get('available') or selected.get('source') != 'container_installed':
        return {}, None  # Project-staged/builtin models keep their existing startup.
    init = Path(cwd) / '.spiceinit' if cwd is not None else None
    if init is None or not init.is_file():
        init = Path(selected['pdk_root']) / 'libs.tech/ngspice/.spiceinit'
    environment = {'PDK_ROOT': root, 'PDK': selected['matched_dir']}
    if not init.is_file():
        # Compiled models need the PDK's startup to register their device types.
        # Built-in SPICE models can still run without an optional startup.
        osdi = next((path for path in init.parent.rglob('*.osdi') if path.is_file()), None)
        if osdi is not None:
            raise ValueError(f'NGSPICE_NATIVE_INIT_MISSING: {init} (required by {osdi})')
        return environment, None
    environment['SPICE_USERINIT_DIR'] = str(init.parent)
    source = {'path': str(init)}
    if cwd is None or init != Path(cwd) / '.spiceinit':
        models = availability.resolve_pdk(target, project=project, container='')
        if models.get('source') == 'project_custom_pdk':
            directories = sorted({str(Path(path).resolve().parent)
                                  for path in models.get('spice_libs', [])})
            if directories:
                directory = Path(tempfile.mkdtemp(prefix='ngspice-startup-',
                    dir=tempfile.current_run('analog', Path(project).name)))
                view = directory / '.spiceinit'
                quoted = ' '.join('"' + path.replace('\\', '\\\\').replace('"', '\\"')
                                  .replace('$', '\\$') + '"' for path in directories)
                view.write_text('setcs sourcepath = ( ' + quoted + ' $sourcepath )\n'
                                + init.read_text())
                environment['SPICE_USERINIT_DIR'] = str(directory)
                source = {'path': str(view), 'pdk_startup': str(init),
                          'sourcepath': directories}
    return environment, source


class NativeCommands:
    """One subprocess seam: retain the tool's command, output and exit status."""

    def __init__(self, project, destination, container, image="", step=None):
        self.project = Path(project)
        self.destination = Path(destination)
        self.container = container
        self.image = image
        self.step = step
        self.native_inputs = []
        self.count = 0

    def __call__(self, program, argv, *, cwd=None, outputs=None, input_text=None):
        self.count += 1
        argv = [str(item) for item in argv]
        cwd = Path(cwd or self.project)
        if program.startswith("@"):
            tool = program[1:]
            command = [tool, *argv]
        else:
            command = [sys.executable, str(HERE / program), *argv]
        if self.container:
            # Keep model paths and the Python/native toolchain in the same
            # environment. The continuation project is mounted at this path.
            if not program.startswith("@"):
                command[0] = "python3"
            socket = Path("/var/run/docker.sock")
            group = socket.stat().st_gid if socket.exists() else os.getgid()
            command = ["docker", "exec", *_vtmp.container_env(), "--user", f"{os.getuid()}:{group}",
                       "-e", "PYTHONDONTWRITEBYTECODE=1",
                       *(["-e", "VIBEIC_EDA_IMAGE=" + self.image] if self.image else []),
                       "-w", str(cwd), self.container, "bash", "-lc",
                       'exec "$@"', "analog-native", *command]
        log = self.destination / f"{self.count:02d}-{Path(program).stem.lstrip('@')}.log"
        started = time.monotonic()
        native_init, startup_environment = None, {}
        try:
            environment = dict(os.environ)
            if self.image:
                environment["VIBEIC_EDA_IMAGE"] = self.image
            native_tool = program[1:] if program.startswith("@") else ""
            if program == "@env":
                native_tool = next((item for item in argv
                                    if not re.match(r"^[A-Za-z_]\w*=", item)), "")
            if (self.step in ("A02", "A05", "A06", "A07", "A08", None)
                    and Path(native_tool).name == "ngspice" and not self.container):
                startup_environment, native_init = _local_ngspice_startup(self.project, cwd, self.image)
                environment.update(startup_environment)
                if native_init:
                    self.native_inputs.append(native_init['path'])
            completed = subprocess.run(command, cwd=cwd, env=environment,
                                       capture_output=True, text=True, errors="replace",
                                       input=input_text)
            rc, stdout, stderr = completed.returncode, completed.stdout, completed.stderr
        except OSError as exc:
            rc, stdout, stderr = 127, "", str(exc)
        log.write_text(stdout + stderr)
        expected = [Path(path) if Path(path).is_absolute() else self.project / path
                    for path in (outputs or [])]
        missing = [str(path) for path in expected if not path.is_file()]
        return {"argv": command, "cwd": str(cwd), "returncode": rc,
                "stdout": stdout, "stderr": stderr, "log": str(log),
                "duration_s": time.monotonic() - started,
                "outputs": [str(path) for path in expected if path.is_file()],
                "missing_outputs": missing, "native_init": native_init,
                "native_environment": startup_environment}


def _a18_electrical_requirements(declaration, lengths, extraction):
    rows = []

    def missing(requirement, **details):
        rows.append({"requirement": requirement, "status": "NOT_MEASURED", "value": None,
                     **details})

    def positive(value):
        return type(value) in (int, float) and 0 < value < math.inf

    def measured(requirement, key, limit, **details):
        value = extraction.get("nets", {}).get(net, {}).get(key)
        if (not extraction.get("corner") or type(value) not in (int, float)
                or not 0 <= value < math.inf or not positive(limit)):
            refusal = extraction.get("net_refusals", {}).get(net)
            if refusal:
                details["missing"] = f"{net}: {refusal}"
            missing(requirement, **details)
            return
        # The sum across branches is a path upper bound. An excess alone does
        # not prove an over-budget path for a particular pair of terminals.
        status = "PASS" if value <= limit else "FAIL" if key == "grounded_C_fF" else "NOT_MEASURED"
        rows.append({"requirement": requirement, "status": status, "value": value, "limit": limit,
                     **details})

    assumptions = declaration.get("assumptions", {})
    assumptions = assumptions if isinstance(assumptions, dict) else {}
    c, r = (assumptions.get(key) for key in ("C_envelope_fF_per_um", "R_envelope_ohm_per_um"))
    derivation = declaration.get("per_net_derivation", {})
    if isinstance(derivation, dict):
        for net, data in derivation.items():
            if not isinstance(data, dict):
                continue
            length = lengths.get(net)
            cap, tau = data.get("CL_fF"), data.get("tau_max_s")
            c_length = c * length if positive(c) and positive(length) else None
            if "CL_fF" in data:
                limit = min(cap, c_length) if positive(cap) and positive(c_length) else None
                measured("grounded_wire_capacitance", "grounded_C_fF", limit,
                         net=net, declared={"CL_fF": cap}, unit="fF")
            if "max_via_series_ohm" in data:
                limit = data["max_via_series_ohm"]
                measured("via_series_resistance", "via_R_ohm", limit, net=net,
                         declared={"max_via_series_ohm": limit}, unit="ohm")
            if positive(r):
                limit = (min(r * length, (tau / 4) / ((cap + c_length) * 1e-15))
                         if all(positive(x) for x in (length, cap, c_length, tau)) else None)
                measured("wire_series_resistance", "wire_R_ohm", limit, net=net,
                         declared={"R_envelope_ohm_per_um": r}, unit="ohm")
            for field, requirement, unit in (
                ("max_driver_thevenin_ohm", "driver_thevenin_resistance", "ohm"),
                ("epsilon_V", "settling_error", "V"),
            ):
                if field in data:
                    missing(requirement, net=net, declared={field: data[field]}, unit=unit)
    if extraction.get("corner"):
        missing("Other PVT corners were not extracted")
    coupling = declaration.get("coupling_limits_fF", {})
    if isinstance(coupling, dict):
        for net, limit in coupling.items():
            missing("coupling_charge", net=net, declared={"coupling_limit_fF": limit,
                    "aggressor_swing_max_V": declaration.get("aggressor_swing_max_V")})
    requirements = declaration.get("new_electrical_co_requirements", [])
    if isinstance(requirements, list):
        for requirement in requirements:
            if isinstance(requirement, str) and requirement.strip():
                missing(requirement)
    return rows


def _a18_metrics(project, evidence):
    """Report the geometric length screen and the electrical evidence it cannot supply."""
    from analog_macro_top_run import sensitive_route_nets

    keys = ("analog_top_pad_core_connectivity_errors", "analog_sensitive_route_constraints")
    rows = {key: {"status": "NOT_MEASURED", "reason": "Native measurement absent"} for key in keys}
    count = evidence.get("checks", {}).get(keys[0])
    if isinstance(count, int) and not isinstance(count, bool) and count >= 0:
        rows[keys[0]] = {"status": "PASS" if count == 0 else "FAIL", "value": count, "unit": "count"}
    declaration = _read(Path(project) / "requirements/analog_top_route/analog_sensitive_route_constraints.json", {})
    if not isinstance(declaration, dict):
        return {"status": _aggregate(list(rows.values())), "metrics": rows}
    nets = sensitive_route_nets(declaration)
    bounds, units = declaration.get("limits", {}), declaration.get("units", {})
    bounds = bounds if isinstance(bounds, dict) else {}
    units = units if isinstance(units, dict) else {}
    routes = evidence.get("route_measurements", [])
    routes = routes if isinstance(routes, list) else []
    by_net = {}
    for row in routes:
        if isinstance(row, dict) and isinstance(row.get("net"), str):
            by_net.setdefault(row["net"], []).append(row.get("length_um"))
    comparisons = []
    lengths = [(net, value) for net in sorted(nets) for value in by_net.get(net, [None])]
    for net, value in lengths:
        limits = bounds.get(net)
        result = {"net": net, "value": value, "unit": "um", "status": "NOT_MEASURED"}
        missing = []
        if (not isinstance(value, (int, float)) or isinstance(value, bool)
                or not math.isfinite(value) or value < 0):
            result["value"] = None
            missing.append("valid native length")
        low, high = (limits.get("min"), limits.get("max")) if isinstance(limits, dict) else (None, None)
        declared = {edge: limit for edge, limit in (("min", low), ("max", high)) if limit is not None}
        if (not declared or not all(isinstance(limit, (int, float)) and not isinstance(limit, bool)
                and math.isfinite(limit) for limit in declared.values())
                or low is not None and high is not None and low > high):
            missing.append("valid declared bound")
        else:
            result["limit"] = declared
        if units.get(net) != "um":
            missing.append("declared length unit (um)")
        if missing:
            result["missing"] = f"{net}: " + ", ".join(missing)
        else:
            result["status"] = "FAIL" if (low is not None and value < low
                                           or high is not None and value > high) else "PASS"
        comparisons.append(result)
    valid_population = len(routes) == len(by_net) and by_net.keys() <= nets
    extraction = evidence.get("route_electrical", {}) if valid_population else {}
    electrical = _a18_electrical_requirements(
        declaration, {row["net"]: row["value"] for row in comparisons}, extraction)
    if nets or electrical:
        length_status = _aggregate(comparisons)
        if not valid_population and length_status == "PASS":
            length_status = "NOT_MEASURED"
        rows[keys[1]] = {"status": _aggregate([{"status": length_status}, *electrical]),
                         "length_status": length_status, "routes": comparisons,
                         "electrical_requirements": electrical,
                         "extraction": {key: value for key, value in extraction.items() if key != "nets"}}
        if declaration.get("bound_role") == "local_design_target":
            # The design declares these route numbers as its own goals, not
            # limits: each is reported against its target and decides nothing.
            row = rows[keys[1]]
            for item in [*row["routes"], *row["electrical_requirements"]]:
                if item["status"] in ("PASS", "FAIL"):
                    item["within_design_target"] = item["status"] == "PASS"
                if "limit" in item:
                    item["design_target"] = item.pop("limit")
                item["status"] = "OBSERVED"
            row.update(status="OBSERVED", length_status="OBSERVED",
                       role="local design target declared by the design, not an acceptance limit")
    return {"status": _aggregate([row for row in rows.values() if row["status"] != "OBSERVED"]),
            "metrics": rows}


def _a18_io_supply(project):
    """The pad supplies the design declares, against the PDK's pad timing views."""
    import analog_pdk_availability as availability
    import io_pad_chip_top_gen as top
    from l21_doc_supply_rail_synth import derive

    project = Path(project)
    try:
        l9 = _read(project / "phase1/generated_docs/L9_INTEGRATION_SPEC.json", {}) or {}
        pads = [row for row in l9.get("pad_instances") or [] if isinstance(row, dict)]
        settings = (_read(project / "input/analog_flow.json", {}) or {}).get("analog_top", {})
        from analog_macro_top_gen import hardmacro_core
        if hardmacro_core(project, l9, settings):
            return {"status": "NOT_APPLICABLE", "reason": "HARDMACRO: the integrating die owns the pads"}
        rails = {str(row["rail"]).casefold(): row for row in derive(project)["rails"]}
        root = settings.get("pdk_root") or availability.local_pdks_root()
        if not pads or not rails:
            return {"status": "NOT_APPLICABLE", "reason": "no declared pad supply voltage"}
        if not root or not settings.get("pdk"):
            return {"status": "NOT_MEASURED", "reason": "pad supply characterization: PDK selection absent"}
        context = {key: value for key, value in (("PDK_ROOT", root), ("PDK", settings["pdk"]),
                   ("STD_CELL_LIBRARY", settings.get("scl")), ("PAD_CELL_LIBRARY", settings.get("pad")))
                   if value}
        return top.io_supply_characterization(root, settings["pdk"], pads, rails, context=context)
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, top.Refusal) as exc:
        return {"status": "NOT_MEASURED", "reason": "pad supply characterization unavailable: " + str(exc)}


def _this_run_floorplan(project, options):
    """This run's floorplan-row implementation, unless A18 is itself producing it."""
    if options.get("producing_floorplan"):
        return None
    from flow_native_analog_die import this_run_implementation
    return this_run_implementation(project)


def characterized_view_files(package):
    return [package / f"{package.name}.{suffix}" for suffix in ("gds", "lef", "lib", "v")]


def missing_characterized_views(project, reports, *, require_blocks=True):
    from flow_native_analog import declared_blocks

    try:
        missing = {block.get("name") or block["block"] for block in declared_blocks(project)}
    except (OSError, ValueError):
        return True
    if require_blocks and not missing:
        return True  # The analog producer cannot characterize an empty declaration.
    root = layout.hardmacro_dir(project).resolve()
    for report in reports:
        package = project / report
        if package.parent.resolve() == root:
            missing.discard(package.name)
            for view in characterized_view_files(package):
                try:
                    info = view.stat()
                except OSError:
                    return True
                if not stat.S_ISREG(info.st_mode) or not info.st_size:
                    return True
    return bool(missing)


def _views(step, project, block, options, run):
    name = block.get("name") or block.get("block")
    directory = layout.analog_dir(project) / name
    if step == "A18":
        if options["features"].get("digital_physical") is True:
            return {"status": "NOT_APPLICABLE", "detail":
                    "The declared mixed-signal digital top owns pad/power integration.",
                    "outputs": []}
        import analog_macro_top_gen as top
        from analog_macro_top_run import RUN_RECORD
        import copy
        settings = options["config"].get("analog_top", {})
        if "a18_io_supply" not in options:
            options["a18_io_supply"] = _a18_io_supply(project)
        supply = options["a18_io_supply"]
        supply_reason = (" " + supply.get("reason", "")) if supply.get("status") not in ("PASS", "NOT_APPLICABLE") else ""
        if "a18_result" in options:
            result = copy.deepcopy(options["a18_result"])
            if not result.get("executions"):
                return {**result, "detail": (result.get("detail") or "") + supply_reason,
                        "io_supply_characterization": supply}
            generated = _read(project / top.RECORD)
            execution = result["executions"][0]
            evidence = result["native_evidence"]
            status = result["status"]
            outputs = result["outputs"]
        elif _this_run_floorplan(project, options) is not None:
            # The floorplan row produced this run's macro-top implementation;
            # A18 consumes that same State instead of running a second one.
            state_path, evidence = _this_run_floorplan(project, options)
            generated = _read(project / top.RECORD)
            outputs = list((generated or {}).get("outputs", [])) + [str(state_path)]
            execution = {"returncode": 0, "missing_outputs": [], "outputs": [], "reused_state": str(state_path)}
            status = evidence.get("component_status", "NOT_MEASURED")
            if status not in STATUSES:
                status = "NOT_MEASURED"
            native_outputs = evidence.get("outputs", {})
            if status == "PASS" and (not native_outputs or not isinstance(native_outputs, (dict, list)) or any(
                    not Path(path).is_file() for path in native_outputs)):
                # Same acceptance as a run A18 makes itself: PASS needs its native outputs on disk.
                status = "FAIL"
            evidence = {**evidence, "detail": (evidence.get("detail") or evidence.get("reason") or "")
                        + f" Consumed this run's floorplan-row State {state_path}."}
            options["a18_result"] = {"status": status, "outputs": outputs,
                                     "executions": [execution], "native_evidence": evidence}
        else:
            try:
                generated = top.generate(project)
            except (OSError, ValueError, TypeError, KeyError, top.Refusal) as exc:
                result = {"status": "NOT_MEASURED", "detail": str(exc), "outputs": [],
                          "reason": getattr(exc, "code", "A18_DECLARATION_INVALID"),
                          "native_inputs": {}, "metric_acceptance": {
                              "status": "NOT_MEASURED", "metrics": {}, "reason": str(exc)}}
                write_json(project / top.RECORD, {"verdict": "REFUSED", **result})
                options["a18_result"] = result
                return {**result, "detail": result["detail"] + supply_reason,
                        "io_supply_characterization": supply}
            receipt = project / RUN_RECORD
            receipt.unlink(missing_ok=True)
            state_dir = ["--state-dir", options["attempt_dir"]] if options.get("attempt_dir") else []
            execution = run("analog_macro_top_run.py", [str(project), *state_dir], outputs=[str(receipt)])
            evidence = _read(receipt, {})
            if not isinstance(evidence, dict):
                evidence = {}
            outputs = list(generated["outputs"]) + [str(project / top.RECORD), str(receipt)]
            native_outputs = evidence.get("outputs", {})
            outputs += list(native_outputs) if isinstance(native_outputs, (dict, list)) else []
            status = evidence.get("component_status", "NOT_MEASURED")
            if status not in STATUSES:
                status = "NOT_MEASURED"
            if execution["returncode"] or execution["missing_outputs"]:
                status = "FAIL"
            if status == "PASS" and (not native_outputs or any(
                    not Path(path).is_file() for path in native_outputs)):
                status = "FAIL"
            options["a18_result"] = {"status": status, "outputs": outputs,
                                     "executions": [execution], "native_evidence": evidence}
        acceptance = _a18_metrics(project, evidence)
        # A pad supply the PDK does not characterize leaves the row NOT_MEASURED.
        status = _aggregate([{"status": status}, acceptance, supply])
        reused = (execution or {}).get("reused_state")
        own = Path(options["attempt_dir"]) / "state_out.json" if options.get("attempt_dir") else None
        identity_path = Path(reused) if reused else own if own is not None and own.is_file() else None
        identity = None
        if identity_path is not None and identity_path.is_file():
            metrics = (_read(identity_path, {}) or {}).get("metrics") or {}
            identity = {"state": str(identity_path),
                        **{key: metrics.get(key) for key in ("design__die__bbox", "design__core__bbox")}}
        result = {"status": status, "detail": (evidence.get("detail") or evidence.get("reason")
                  or "A18 native implementation receipt absent") + supply_reason, "outputs": outputs,
                  **({"state_identity": identity} if identity else {}),
                  **({"reused_native": True} if reused else {}),
                  "executions": [execution], "native_evidence": evidence,
                  "measurements": acceptance, "io_supply_characterization": supply}
        return result
    if step == "A19":
        prior = options["previous_results"]
        rows = [{"step": sid, **prior.get(sid, {}).get(name, {
            "status": "NOT_MEASURED", "detail": "step not executed in this continuation"})}
                for sid in STEPS[:-1]]
        status = _aggregate(rows)
        package = layout.analog_dir(project) / "hardmacro" / name
        expected = [package / f"{name}.{suffix}" for suffix in ("gds", "lef", "lib", "v")]
        outputs = [str(path) for path in expected if path.is_file()]
        if len(outputs) != len(expected) and status == "PASS":
            status = "NOT_MEASURED"
        import analog_hardmacro_check as hardmacro
        package_audit = hardmacro.run_audit(project)
        if name not in package_audit.summary.get("design_bound_blocks", []):
            status = "FAIL" if name in package_audit.summary.get("incomplete", []) else (
                "NOT_MEASURED" if status == "PASS" else status)
        record = directory / "signoff.json"
        write_json(record, {"block": name, "status": status, "steps": rows,
                            "deliverables": outputs, "native_package_summary": package_audit.summary,
                            "scope": "analog block; whole IC acceptance is separate"})
        return {"status": status, "detail": "Native analog results and delivery views aggregated",
                "outputs": [str(record)], "steps": rows}

    package = layout.hardmacro_dir(project) / name
    views = characterized_view_files(package)
    # This attempt owns the block's delivery files. The emitters may write a
    # partial package before a later emitter or the characterization audit fails.
    for path in views:
        path.unlink(missing_ok=True)
    if options.get("block_layout_incomplete"):
        return {"status": "NOT_MEASURED", "detail": f"{name}: the current analog layout result has no completed block layout",
                "outputs": []}
    result = None
    try:
        result = _characterized_views(project, directory, name, package, options, run)
        return result
    finally:
        if result is None or result["status"] != "PASS":
            for path in views:
                path.unlink(missing_ok=True)


def _characterized_views(project, directory, name, package, options, run):
    if not (directory / "layout.mag").is_file() and not (directory / f"{name}.gds").is_file():
        return {"status": "NOT_MEASURED", "detail": "Native layout input is absent",
                "outputs": []}
    executions = []
    from analog_native_physical import _settings
    settings = {**_read(directory / "characterization_inputs.json", {}),
                **_settings(options, "A17", name)}
    view_report = directory / "a8_views.json"
    for program in ("analog_hardmacro_gds_emit.py", "analog_a8_hardmacro_emit.py"):
        argv = [str(project), "--block", name, "--container", options["container"]]
        if program == "analog_a8_hardmacro_emit.py":
            argv += ["--json", str(view_report)]
        if program == "analog_a8_hardmacro_emit.py" and settings.get("ngspice_bin"):
            argv += ["--ngspice-bin", str(settings["ngspice_bin"])]
        result = run(program, argv)
        executions.append(result)
        if result["returncode"]:
            rc = result["returncode"]
            return {"status": "NOT_MEASURED" if rc in (2, 127, 130, 137, 143) or rc < 0 else "FAIL",
                    "detail": f"{program} exited {result['returncode']}",
                    "outputs": [], "executions": executions}
    import analog_liberty_nonzero_delay_check as liberty
    audit = liberty.run_audit(project)
    findings = [vars(finding) for finding in audit.findings if finding.block == name]
    emitted = next((row for row in _read(view_report, {}).get("blocks", [])
                    if row.get("block") == name), {})
    status = ("FAIL" if any(finding["severity"] == "ERROR" for finding in findings) else
              "PASS" if name in audit.summary.get("design_bound_blocks", []) else "NOT_MEASURED")
    return {"status": status,
            "detail": "Native layout views emitted and characterization checked",
            "outputs": [str(package)] if status == "PASS" else [],
            "executions": executions, "findings": findings,
            "metrics": {"characterization_scope": emitted.get("characterization_scope"),
                        "native_measurement": emitted.get("native_measurement")}}


def _dispatch(step, project, block, options, run):
    if step in STEPS[:5]:
        from analog_native_front import run_step
    elif step in STEPS[5:10]:
        from analog_native_sim import run_step
    elif step in STEPS[10:16]:
        from analog_native_physical import run_step
    else:
        return _views(step, project, block, options, run)
    return run_step(step, project, block, options, run)


def _declared_blocks(project):
    """Keep native producers and file-based checkers on the same declaration."""

    def blocks_at(path, key):
        body = _read(path)
        blocks = body.get(key) if isinstance(body, dict) else (body if key == 'blocks' else None)
        if (not isinstance(blocks, list) or not blocks
                or any(not isinstance(block, dict) for block in blocks)):
            raise ValueError(f"nonempty object block list required: {path}")
        if isinstance(body, dict):
            if 'block_count' in body and (type(body['block_count']) is not int
                                         or body['block_count'] != len(blocks)):
                raise ValueError(f"block list count mismatch: {path}")
        names = [block.get('name') or block.get('block') for block in blocks]
        if (any(not isinstance(name, str)
                or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_.-]*', name)
                or name in ('.', '..') for name in names)
                or len(set(names)) != len(names)):
            raise ValueError(f"block list names must be unique safe components: {path}")
        return blocks

    def agrees(first, second):
        from analog_a1_spec_emit import _canonical_type
        first = {block.get('name') or block.get('block'): block for block in first}
        second = {block.get('name') or block.get('block'): block for block in second}
        return first.keys() == second.keys() and all(
            _canonical_type(first[name].get('type') or first[name].get('block_type'))
            == _canonical_type(second[name].get('type') or second[name].get('block_type'))
            for name in first) and all(
            first[name][key] == second[name][key]
            for name in first for key in ('count', 'multiplicity', 'spec', 'pins', 'ports')
            if key in first[name] and key in second[name])

    candidates = [layout.analog_dir(project) / 'analog_block_list.json',
                  project / 'phase1/analog/analog_block_list.json']
    existing = [(path, blocks_at(path, 'blocks')) for path in candidates if path.exists()]
    l5 = layout.generated_docs_dir(project) / 'L5_ADI_SPEC.json'
    source_blocks = blocks_at(l5, 'analog_blocks') if l5.exists() else None
    if existing:
        blocks = existing[0][1]
        if (any(not agrees(blocks, other) for _, other in existing[1:])
                or source_blocks is not None and not agrees(blocks, source_blocks)):
            raise ValueError('conflicting analog block declarations')
        return blocks
    if source_blocks is None:
        raise ValueError('a nonempty design analog block list is required')
    # The legacy runner already materializes this L5 fallback before running
    # its file-based checkers. Keep the full population before subset selection.
    write_json(candidates[0], {
        'blocks': source_blocks, 'block_count': len(source_blocks)})
    return source_blocks


def run_window(project, args, *, features=None):
    project = Path(project).resolve()
    with tempfile.execution("analog", project.name, keep=getattr(args, "keep_temp", False),
                            destination=project / "reports/analog_native") as work:
        try:
            result = _run_window(project, args, features=features)
        finally:
            if work.publish() is not None:
                tempfile.relocate_project(project, work.mapping)
        return tempfile.relocate(result, work.mapping)


def _run_window(project, args, *, features=None):
    project = Path(project).resolve()
    entry = getattr(args, "entry_step", None) or "A01"
    exit_ = getattr(args, "exit_step", None) or "A19"
    if entry not in STEPS or exit_ not in STEPS or STEPS.index(entry) > STEPS.index(exit_):
        raise ValueError("analog window must be ordered A01 through A19")
    config_path = project / "input" / "analog_flow.json"
    config = _read(config_path, {})
    if not isinstance(config, dict):
        raise ValueError("input/analog_flow.json must contain an object")
    features = features if features is not None else config.get("features", {})
    blocks = [dict(block) for block in _declared_blocks(project)]
    names = [block.get("name") or block.get("block") for block in blocks]
    declared_names = set(names)
    wanted = {name.strip() for name in (getattr(args, "blocks", "") or "").split(",") if name.strip()}
    if wanted:
        if not wanted.issubset(names):
            raise ValueError("requested analog block is not declared")
        blocks = [block for block in blocks if (block.get("name") or block.get("block")) in wanted]
    names = [block.get("name") or block.get("block") for block in blocks]
    parent = project / "reports" / "analog_native"
    parent.mkdir(parents=True, exist_ok=True)
    attempt = Path(tempfile.mkdtemp(prefix="run-", dir=tempfile.current_run("analog", project.name) / "analog_window"))
    container = getattr(args, "container", None) or config.get("container", "")
    image = getattr(args, "image", None) or config.get("image", "")
    transport = getattr(args, "transport", None) or ("CONTAINER" if container else "HOST")
    if container:
        inspected = subprocess.run(["docker", "inspect", "--format", "{{.Config.Image}}", container],
                                   capture_output=True, text=True)
        if inspected.returncode == 0:
            image = inspected.stdout.strip()
    from analog_one_shot_runner import _effective_analog_pdk, _pdk_contradiction
    selected_pdk = getattr(args, "pdk", "") or config.get("pdk", "")
    pdk_args = SimpleNamespace(pdk=selected_pdk)
    contradiction = _pdk_contradiction(pdk_args, project)
    if contradiction:
        raise ValueError(f"PDK mismatch: requested {contradiction[0]}, declared {contradiction[1]}")
    options = {"container": container, "image": image, "transport": transport,
               "pdk": _effective_analog_pdk(pdk_args, project),
               "cpus": getattr(args, "execution_cpus", None) or config.get("cpus", 4),
               "workers": getattr(args, "execution_workers", None) or config.get("workers", 1),
               "post_mc_samples": getattr(args, "post_mc_samples", None),
               "config": config, "features": features, "previous_results": {},
               "active_blocks": config.get("active_blocks", []), "attempt_dir": str(attempt)}
    options["workers"] = max(1, min(int(options["workers"]), len(blocks)))
    previous = _read(parent / "status.json", {})
    rows = []
    if previous.get("features") == features:
        for retained in previous.get("steps", []):
            name, step = retained.get("block"), retained.get("step")
            if name not in declared_names or step not in STEPS:
                continue
            environment = retained.get("tool_environment") or retained.get("producer_context") or {}
            retained = {key: value for key, value in retained.items()
                        if key not in {"input_views", "output_views", "producer_context"}}
            retained["tool_environment"] = {
                "image": environment.get("image", previous.get("image")),
                "container": environment.get("container", previous.get("container")),
                "transport": environment.get("transport", previous.get("transport"))}
            retained["reused"] = True
            retained["scope"] = "Earlier native report; this window does not rerun that step."
            options["previous_results"].setdefault(step, {})[name] = retained
            if name not in names or step not in STEPS[STEPS.index(entry):STEPS.index(exit_) + 1]:
                rows.append(retained)
    report = {"flow": "analog-A01-A19", "project": str(project),
              "started_at": datetime.now(timezone.utc).isoformat(),
              "entry": entry, "exit": exit_, "image": image,
              "container": container, "transport": transport,
              "steps": rows, "verdict": "NOT_MEASURED",
              "window_verdict": "NOT_MEASURED",
              "features": features,
              "attempt": str(attempt),
              "configuration": str(config_path) if config_path.is_file() else None}

    def execute_one(step, block):
        name = block.get("name") or block.get("block")
        directory = attempt / step / name
        directory.mkdir(parents=True)
        runner = NativeCommands(project, directory, container, image, step=step)
        started = time.monotonic()
        try:
            result = _dispatch(step, project, block, options, runner)
            if not isinstance(result, dict) or result.get("status") not in STATUSES:
                raise ValueError("native step returned an invalid result")
            missing = [path for execution in result.get("executions", [])
                       for path in execution.get("missing_outputs", [])]
            if result["status"] == "PASS" and missing:
                result.update(status="NOT_MEASURED", detail="Native outputs absent: " + ", ".join(missing))
        except (OSError, ValueError, KeyError) as exc:
            result = {"status": "NOT_MEASURED", "detail": str(exc), "outputs": []}
        result.update(step=step, block=name, duration_s=time.monotonic() - started)
        result["tool_environment"] = {"image": image, "container": container,
                                      "transport": transport}
        write_json(directory / "result.json", result)
        print(f"{step} {name}: {result['status']} — {result.get('detail', '')}", flush=True)
        return result

    state_lock = threading.Lock()

    window_steps = list(STEPS[STEPS.index(entry):STEPS.index(exit_) + 1])
    selected_steps = [s for s in window_steps if s < "A18"] if "A18" in window_steps else window_steps

    def execute_block(block):
        # A long simulation in one block does not hold another block's ready
        # layout, extraction or delivery work behind a global step barrier.
        for step in selected_steps:
            current = execute_one(step, block)
            with state_lock:
                rows.append(current)
                options["previous_results"].setdefault(step, {})[current["block"]] = current
                report["verdict"] = _aggregate(rows)
                report["window_verdict"] = _aggregate([row for row in rows
                    if entry <= row["step"] <= exit_ and row["block"] in names])
                write_json(attempt / "result.json", report)
                write_json(parent / "status.json", report)

    with ThreadPoolExecutor(max_workers=options["workers"]) as pool:
        list(pool.map(execute_block, blocks))
        if "A18" in window_steps:
            # Global chip assembly must not race another block's A17 writer.
            selected_steps = ["A18"]
            for block in blocks:
                execute_block(block)
            if "A19" in window_steps:
                selected_steps = ["A19"]
                list(pool.map(execute_block, blocks))
    report["finished_at"] = datetime.now(timezone.utc).isoformat()
    write_json(attempt / "result.json", report)
    write_json(parent / "status.json", report)
    return report
