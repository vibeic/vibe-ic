#!/usr/bin/env python3
"""Translate generated design documents into native LibreLane configuration."""
from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import shlex
import subprocess
import vibeic_temp as tempfile
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, NamedTuple


class RTLInputs(NamedTuple):
    files: list[Path]
    top: str
    parameters: dict[str, str]


def native_parameters(config: dict) -> dict[str, str]:
    """Native parameter constants, without evaluating or changing their literals."""
    return dict(value.split("=", 1) for value in config.get("SYNTH_PARAMETERS") or [])


def design_parameters(project: Path | str, config=None, *, top: str | None = None) -> dict[str, str]:
    """Native bindings, with documented overrides scoped to the project root."""
    project = Path(project)
    top = top if top is not None else (config or {}).get("DESIGN_NAME")
    native = native_parameters({**(config or {}),
        **_load(project / "work/flow/native_overrides.json")})
    if not (project / "phase1/generated_docs/L8_RTL_CONSTANTS.json").is_file():
        return native
    if not (project / "phase2/stage1/rtl").is_dir():
        return native
    try:
        files, root = _select_rtl_inputs(project, {})
    except FileNotFoundError:
        if top is not None:
            return native
        raise
    if top is not None and top != root:
        return native
    return _declared_root_parameters(project, files, root, native)


def _declared_root_parameters(project, files, top, native):
    from design_one_shot_runner import (
        _apply_l8_param_overrides, _chip_top_extract_param_and_ports,
        _chip_top_mask_comments, _chip_top_resolve_excluded_variant_params,
        _resolve_param_defaults_in_block,
    )

    for path in files:
        scan = _chip_top_mask_comments(path.read_text(errors="replace"))
        match = re.search(r"\bmodule\s+" + re.escape(top) + r"\b", scan)
        if not match:
            continue
        block, _ = _chip_top_extract_param_and_ports(scan, match.end())
        if not block:
            return native
        block, stated, _ = _apply_l8_param_overrides(project, block)
        block = _resolve_param_defaults_in_block(
            block, {name: {"value": value} for name, value in native.items()})
        _, resolved, refusals = _chip_top_resolve_excluded_variant_params(
            project, project / "phase2/stage1/rtl", block, {**stated, **native})
        if refusals:
            raise ValueError("; ".join(item["message"] for item in refusals))
        return {**stated, **{name: info["value"] for name, info in resolved.items()},
                **native}
    return native


def parameter_args(parameters, tool, top=None):
    """Render one resolved design binding in the native frontend's syntax."""
    if tool == "yosys":
        return [word for name, value in parameters.items() for word in ("-chparam", name, value)]
    prefix = {"iverilog": f"-P{top}.", "verilator": "-G", "slang": "-G",
              "xezim": f"-G/{top}/"}[tool]
    return [prefix + name + "=" + value
            for name, value in parameters.items()]


def parameterized_command(argv, parameters):
    """Attach the resolved binding to a native simulator command."""
    tool = Path(argv[0]).name
    if not parameters or tool not in {"iverilog", "verilator"}:
        return argv
    top = str(argv[argv.index("-s") + 1]) if tool == "iverilog" else None
    return [argv[0], *parameter_args(parameters, tool, top), *argv[1:]]


PROGRAMS = Path(__file__).resolve().parent
SETTING_ALIASES = {
    "SYNTH_MAX_FANOUT": "MAX_FANOUT_CONSTRAINT",
    "PL_TARGET_DENSITY": "PL_TARGET_DENSITY_PCT",
    "FP_PDN_VOFFSET": "PDN_VOFFSET",
    "FP_PDN_HOFFSET": "PDN_HOFFSET",
    "FP_PDN_SKIPTRIM": "PDN_SKIPTRIM",
}
PPA_SETTINGS = {
    "EXTRA_EXCLUDED_CELLS", "PL_RESIZER_SETUP_MAX_UTIL_PCT",
    "PL_RESIZER_HOLD_MAX_UTIL_PCT", "PL_RESIZER_SETUP_REPAIR_TNS_PCT",
    "GRT_RESIZER_SETUP_MAX_UTIL_PCT", "GRT_RESIZER_HOLD_MAX_UTIL_PCT",
    "GRT_RESIZER_SETUP_REPAIR_TNS_PCT", "VIBEIC_PRR_RECOVER_POWER_PCT",
    "VIBEIC_PRR_MAX_UTIL_PCT", "VIBEIC_PRR_LIMIT_SIZING_AREA",
    "VIBEIC_PRR_LIMIT_SIZING_LEAKAGE",
    "VIBEIC_PRR_SETUP_MARGIN", "VIBEIC_PRR_HOLD_MARGIN",
    "VIBEIC_PRR_SLEW_MARGIN_PCT",
    "GPL_CELL_PADDING", "DPL_CELL_PADDING", "PL_TIMING_DRIVEN",
    "PL_ROUTABILITY_DRIVEN", "GRT_ADJUSTMENT", "GRT_LAYER_ADJUSTMENTS",
    "CTS_SINK_CLUSTERING_SIZE", "CTS_SINK_CLUSTERING_MAX_DIAMETER",
    "SYNTH_CLOCKGATE_MIN_WIDTH", "SYNTH_CLOCKGATE_SYNC_RESET",
}
SETTINGS = {
    "SYNTH_STRATEGY", "SYNTH_FSM_ENCFILE",
    "MAX_FANOUT_CONSTRAINT", "MAX_TRANSITION_CONSTRAINT",
    "MAX_CAPACITANCE_CONSTRAINT", "FP_CORE_UTIL", "PL_TARGET_DENSITY_PCT",
    "PDN_VOFFSET", "PDN_HOFFSET", "PDN_SKIPTRIM", "PDN_CORE_RING",
    "PDN_CORE_RING_CONNECT_TO_PADS", "PDN_VWIDTH", "PDN_HWIDTH",
    "PDN_VPITCH", "PDN_HPITCH", "PDN_VSPACING", "PDN_HSPACING",
    *PPA_SETTINGS,
}
IMPLEMENTATION_SETTINGS = {"RUN_POST_GRT_RESIZER_TIMING", "RUN_POST_GRT_DESIGN_REPAIR",
                           "CLOCK_PORT", "FP_DEF_TEMPLATE", "FALLBACK_SDC", "PNR_SDC_FILE", "SIGNOFF_SDC_FILE",
                           "SYNTH_STRATEGY", "SYNTH_FSM_ENCFILE", "SYNTH_PRESERVE_FSM_REGISTERS",
                           "SYNTH_PRESERVE_FSM_INSTANCES", "EXTRA_EXCLUDED_CELLS", "DECAP_CELLS", "FP_CORE_UTIL", "PL_TARGET_DENSITY_PCT",
                           "VIBEIC_REDUNDANT_VIAS"}


def implementation_setting(key: str) -> bool:
    return key in IMPLEMENTATION_SETTINGS or key in PPA_SETTINGS or key.startswith(
        ("CTS_", "PDN_", "GRT_DESIGN_REPAIR_"))


def native_excluded_cells(config):
    excluded = [*(config.get("EXTRA_EXCLUDED_CELLS") or []), "*dly*", "*delay*"]
    if str(config.get("PDK", "")).lower().startswith("gf180mcu"):
        # The reference follows ORFS's gf180 DONT_USE_CELLS policy. Exploration
        # compares removing this mask together with native electrical repair.
        excluded.append("*_1")
    return list(dict.fromkeys(excluded))


# OpenROAD-flow-scripts flow/platforms/sky130hd/setRC.tcl: calibrated per-length
# wire RC of the SKY130 metal stack in liberty units (kOhm/um, pF/um). The same
# capacitances are carried, commented out, in LibreLane config/pdk_compat.py.
# Its via resistances equal the tech LEF values, so vias keep the native default.
SKY130_LAYERS_RC = {
    "li1": {"res": "7.176e-02", "cap": "1.499e-04"},
    "met1": {"res": "1.20565e-03", "cap": "1.72375e-04"},
    "met2": {"res": "1.22132e-03", "cap": "1.36233e-04"},
    "met3": {"res": "1.66281e-04", "cap": "2.14962e-04"},
    "met4": {"res": "1.68093e-04", "cap": "1.48128e-04"},
    "met5": {"res": "1.83558e-05", "cap": "1.54087e-04"},
}


def native_wire_rc(config):
    """Estimate unrouted SKY130 wires with the platform's calibrated RC.

    Without LAYERS_RC, OpenROAD estimates placement, CTS and global-route
    parasitics from tech LEF values, about half of the capacitance extracted
    after routing; repair then sizes for loads routing does not deliver.
    Signoff extraction, limits and corners are unchanged, and a PDK- or
    project-supplied LAYERS_RC is kept.
    """
    if (config.get("LAYERS_RC") is not None
            or not str(config.get("PDK") or "").lower().startswith("sky130")):
        return {}
    return {"LAYERS_RC": {"*": {layer: {key: Decimal(value) for key, value in rc.items()}
                                for layer, rc in SKY130_LAYERS_RC.items()}}}


def _supplied_macros(native):
    """Resolve the top's supplied views with LibreLane's loaded platform."""
    from librelane.config.preprocessor import preprocess_dict

    if native.get("MACROS") is not None:
        return None
    path = Path(native["DESIGN_DIR"]) / "input/librelane.json"
    try:
        raw = _load(path)
    except ValueError:
        return None
    if not isinstance(raw, dict) or raw.get("DESIGN_NAME") != native["DESIGN_NAME"]:
        return None
    pdk, library = native["PDK"], native["STD_CELL_LIBRARY"]
    if raw.get("PDK", pdk) != pdk or '"MACROS"' not in json.dumps(raw):
        return None

    # Process selectors belong to the loaded flow, including inside conditionals.
    def views(section):
        return {key: views(value) if key.startswith(("pdk::", "scl::")) and isinstance(value, dict) else value
                for key, value in section.items() if key not in {"PDK", "STD_CELL_LIBRARY"}}

    resolved = preprocess_dict(views(raw), design_dir=str(path.parent),
                               pdk=pdk, pdkpath=str(Path(native["PDK_ROOT"]) / pdk), scl=library)
    if resolved.get("DESIGN_NAME") == native["DESIGN_NAME"]:
        return resolved.get("MACROS")


def create_native_flow(kind, config, **kwargs):
    """Compile the stock flow with the variables of our routed sizing step."""
    from librelane.config import Config
    from librelane.flows import Flow
    from librelane_plugins.librelane_plugin_vibeic.postroute_sizing import PostRouteSizing
    from librelane_plugins.librelane_plugin_vibeic.redundant_vias import RedundantVias

    base = Flow.factory.get(kind)
    names = {var.name for var in base.config_vars + PostRouteSizing.config_vars}

    class NativeFlow(base):
        config_vars = base.config_vars + PostRouteSizing.config_vars + [
            var for var in RedundantVias.config_vars if var.name not in names]

    flow = NativeFlow(config, **kwargs)
    if "MACROS" not in config and (macros := _supplied_macros(flow.config)):
        # Apply the supplied default before native overrides. A matching
        # conditional may explicitly clear MACROS before path validation.
        flow = NativeFlow({"MACROS": macros, **config}, **kwargs)
    meta = flow.config.meta.copy()
    meta.flow = kind
    flow.config = Config(flow.config, meta=meta)
    return flow


def routed_repair_headroom(config):
    """Reserve the design's existing derating budget across post-repair routing.

    Routed sizing is followed by legalization and rerouting, so a zero-slack
    optimization target is not a closure margin. Reuse the native GRT margins
    and the already configured period/derating budget as optimization targets;
    do not change clocks, derates, signoff scenes or acceptance limits.
    Project-native overrides are applied after these defaults.
    """
    # Slew is measured on wires the reroute replaces: keep the share of the
    # limit the stock post-global-route repair keeps before detailed routing.
    slew = config.get("VIBEIC_PRR_SLEW_MARGIN_PCT")
    if slew is None:
        slew = config.get("GRT_DESIGN_REPAIR_MAX_SLEW_PCT")
    slew = {} if slew is None else {"VIBEIC_PRR_SLEW_MARGIN_PCT": slew}
    period = config.get("CLOCK_PERIOD")
    derating = config.get("TIME_DERATING_CONSTRAINT")
    if period is None or derating is None:
        return slew
    period, derating = Decimal(str(period)), Decimal(str(derating))
    if not period.is_finite() or not derating.is_finite() or period <= 0 or derating < 0:
        return slew
    setup = max(Decimal(str(config.get("GRT_RESIZER_SETUP_SLACK_MARGIN") or 0)),
                period * derating / 100)
    hold = Decimal(str(config.get("GRT_RESIZER_HOLD_SLACK_MARGIN") or 0))
    return {"VIBEIC_PRR_SETUP_MARGIN": config.get("VIBEIC_PRR_SETUP_MARGIN") or setup,
            "VIBEIC_PRR_HOLD_MARGIN": config.get("VIBEIC_PRR_HOLD_MARGIN") or hold, **slew}


def native_defaults(config):
    """Apply platform defaults, then the project's explicit native overrides."""
    changes = {"EXTRA_EXCLUDED_CELLS": native_excluded_cells(config),
               **native_wire_rc(config), **routed_repair_headroom(config)}
    caps = [value for value in (config.get("MAX_CAPACITANCE_CONSTRAINT"),
                               config.get("CTS_MAX_CAP") or None) if value is not None]
    slews = [value for value in (config.get("MAX_TRANSITION_CONSTRAINT"),
                                config.get("CTS_MAX_SLEW") or None) if value is not None]
    # Zero requests native auto; CTS resets both axes when either is unspecified.
    if caps and slews:
        changes.update(CTS_MAX_CAP=min(caps), CTS_MAX_SLEW=min(slews))
    if config.get("DESIGN_DIR"):
        project = Path(config["DESIGN_DIR"])
        changes.update(_load(project / "work/flow/native_overrides.json"))
        # Chip/Classic do not declare custom downstream-step variables. Keep
        # document settings available when that step compiles its own config.
        fields = _load(project / "phase1/generated_docs/L19_CONSTRAINTS_PDK.json").get("fields", {})
        changes.update({key: value for key, value in _settings(fields, config.get("PDK")).items()
                        if key in PPA_SETTINGS})
    return config.copy(**changes)


def _load(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text()) if path.is_file() else {}


def _authored_rtl_top(rtl: list[Path], container: str | None = None, *,
                      support: list[Path] | None = None,
                      support_root: Path | None = None) -> tuple[str, str]:
    """Return the unique root and method of native Yosys hierarchy analysis.

    Yosys runs where the caller's other native tools run: on this host when it
    is installed here, otherwise in the selected EDA container. A host without
    Yosys used to leave the top unresolved even though the container that
    lints the same files had been selected, so native lint stayed NOT_MEASURED.
    """
    import shutil
    from _container_exec import docker_exec_argv, no_container_route
    selected = (container or os.environ.get("VIBEIC_EDA_CONTAINER")
                or os.environ.get("EDA_CONTAINER", "")).strip()
    in_container = bool(selected) and shutil.which("yosys") is None \
        and not no_container_route()
    def runtime_path(path, *, directory=False):
        return str(path)

    if in_container:
        from _designs_root import container_mounts, translate, relative_support_path
        mounts = container_mounts(selected)
        def runtime_path(path, *, directory=False):
            mapped = translate(path, mounts=mounts, directory=directory)
            if not mapped.ok:
                raise FileNotFoundError("Native Yosys top resolution is unavailable in the "
                                        f"selected container {selected}: {mapped.detail}")
            return mapped.path
        for path in support or ():
            if path.is_symlink():
                mapped = relative_support_path(path, selected, mounts=mounts, support_root=support_root)
                if not mapped.ok:
                    raise FileNotFoundError("Native Yosys top resolution is unavailable in the "
                                            f"selected container {selected}: {mapped.detail}")
    with tempfile.TemporaryDirectory(prefix="flow-authored-top-",
                                     dir=os.environ.get("TMPDIR") or None) as raw:
        output = Path(raw) / "hierarchy.json"
        reads = []
        for path in rtl:
            include = " ".join("-I" + shlex.quote(runtime_path(parent, directory=True)) for parent in
                               {path.parent, *(p.parent for p in rtl)})
            reads.append("read_verilog -sv " + include + " " + shlex.quote(runtime_path(path)))
        # Only the hierarchy is read here. `proc` can stop on an RTL defect, such as a latch
        # in always_comb, before the root has a name; lint and synthesis report that defect.
        analysis = [*reads, "hierarchy -check", "delete =*/p:*"]
        def run(commands):
            if in_container:
                # The hierarchy comes back on stdout: no shared scratch path.
                command = docker_exec_argv(
                    selected, "yosys", "-Q", "-T", "-q", "-p",
                    "; ".join([*commands, "write_json /dev/stdout"]),
                    opts=("-u", f"{os.getuid()}:{os.getgid()}", "-w", runtime_path(rtl[0].parent)))
            else:
                command = ["yosys", "-Q", "-T", "-p",
                           "; ".join([*commands, "write_json " + shlex.quote(str(output))])]
            try:
                result = subprocess.run(command, capture_output=True, text=True, check=False)
            except OSError as exc:
                raise FileNotFoundError(f"Native Yosys top resolution is unavailable: {exc}") from exc
            if in_container and result.returncode and (result.stderr or "").startswith((
                    "Error response from daemon:", "OCI runtime exec failed:")):
                raise FileNotFoundError("Native Yosys top resolution is unavailable in the "
                                        f"selected container {selected}: "
                                        + result.stderr.strip()[-600:])
            return result

        method = "yosys hierarchy -check"
        completed = run(analysis)
        if completed.returncode or not (in_container or output.is_file()):
            from synth_frontend import (decide_synth_frontend, read_text_blob,
                                       resolve_slang_load_prefix)
            need_slang, _ = decide_synth_frontend(
                rtl, completed.returncode, in_container or output.is_file(),
                (completed.stdout or "") + (completed.stderr or ""),
                rtl_text_blob=read_text_blob(rtl))
            if need_slang:
                from rtl_transitive_cone import topological_package_first

                def probe(container, cmd):
                    command = (docker_exec_argv(container, "bash", "-lc", cmd,
                                               opts=("-u", f"{os.getuid()}:{os.getgid()}"))
                               if in_container else ["bash", "-lc", cmd])
                    result = subprocess.run(command, capture_output=True, text=True, check=False)
                    return result.returncode, result.stdout, result.stderr

                def native_operand(value):
                    # read_slang receives Yosys tokens literally, including
                    # quote characters. The existing P0 native Slang producer
                    # accepts this filename alphabet; other operands fail closed.
                    if not re.fullmatch(r"[A-Za-z0-9_./-]+", value) or value.startswith("-"):
                        raise FileNotFoundError("Native Slang RTL path requires unsafe "
                                                "Yosys command escaping")
                    return value

                include = " ".join("-I " + native_operand(runtime_path(parent, directory=True))
                                   for parent in sorted({p.parent for p in rtl}))
                files = " ".join(native_operand(runtime_path(path))
                                 for path in topological_package_first(rtl))
                prefix = resolve_slang_load_prefix(selected if in_container else "", probe)
                read = (prefix + "read_slang --single-unit --keep-hierarchy --no-proc "
                        + include + " " + files)
                # Slang automatically elaborates all roots and marks each top.
                # Yosys hierarchy -check would prune all but one marked root.
                # Read the complete native hierarchy BEFORE such pruning.
                output.unlink(missing_ok=True)
                completed = run([read, "delete =*/p:*"])
                method = "yosys read_slang"
        if completed.returncode or not (in_container or output.is_file()):
            detail = (completed.stderr or completed.stdout).strip()[-1200:]
            raise FileNotFoundError("Native Yosys could not resolve the RTL-authored top"
                                    + (f": {detail}" if detail else "."))
        try:
            modules = json.loads(completed.stdout if in_container
                                 else output.read_text()).get("modules", {})
        except ValueError as exc:
            raise FileNotFoundError("Native Yosys could not resolve the RTL-authored top: "
                                    f"unreadable hierarchy ({exc})") from exc
    marked = sorted(name for name, body in modules.items()
                    if "top" in body.get("attributes", {}))
    if method == "yosys read_slang":
        # A source attribute can also be named top. Require a native true
        # bit-vector AND agreement with the complete elaborated module graph.
        marked = sorted(name for name, body in modules.items()
                        if re.fullmatch(r"0*1", str(body.get("attributes", {}).get("top", ""))))
        instantiated = {cell.get("type") for body in modules.values()
                        for cell in body.get("cells", {}).values()}
        candidates = sorted(set(modules) - instantiated)
        if len(candidates) == 1 and marked == candidates:
            return candidates[0], method
        listed = ", ".join(candidates) if candidates else "(none)"
        if marked != candidates:
            raise FileNotFoundError("Native Slang top marks disagree with the elaborated module "
                                    f"roots: marks={', '.join(marked) or '(none)'}; roots={listed}")
        raise FileNotFoundError("RTL authored at step 17 has ambiguous candidate top modules: "
                                + listed)
    if len(marked) == 1:
        return marked[0], method
    instantiated = {cell.get("type") for body in modules.values()
                    for cell in body.get("cells", {}).values()}
    # Native parameter specializations retain the original module's hdlname.
    instantiated |= {modules[name].get("attributes", {}).get("hdlname", name)
                     for name in instantiated if name in modules}
    candidates = sorted(set(modules) - instantiated)
    if len(candidates) == 1:
        return candidates[0], method
    listed = ", ".join(candidates) if candidates else "(none)"
    raise FileNotFoundError("RTL authored at step 17 has ambiguous candidate top modules: "
                            + listed)


def _record_authored_top(l9_path: Path, l9: dict, top: str, method: str) -> None:
    l9["top_module"] = top
    l9["top_module_status"] = "resolved_from_rtl_authoring"
    l9["top_module_extraction_strategy"] = "rtl_authoring_yosys_hierarchy"
    l9["top_module_source"] = {
        "step": "RTL authoring",
        "artifact": "phase2/stage1/rtl",
        "method": method,
    }
    # Re-earning the hierarchy does not need to rewrite unchanged documents.
    if _load(l9_path) != l9:
        l9_path.parent.mkdir(parents=True, exist_ok=True)
        l9_path.write_text(json.dumps(l9, indent=2, ensure_ascii=False) + "\n")


def _value(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    text = value.strip()
    if re.match(r"^true(?:\b|\()", text, re.I):
        return True
    if re.match(r"^false(?:\b|\()", text, re.I):
        return False
    try:
        number = float(text.rstrip("%"))
    except ValueError:
        return None
    return int(number) if number.is_integer() else number


def core_utilization_range(value: Any) -> tuple[float, float] | None:
    """Read the two authorized endpoints of a declared FP_CORE_UTIL range."""
    if isinstance(value, str):
        match = re.fullmatch(
            r"\s*(\d+(?:\.\d+)?)\s*%?\s*[-–—]\s*"
            r"(\d+(?:\.\d+)?)\s*%\s*(?:\([^\n]*\)|（[^\n]*）)?\s*", value)
        if match:
            low, high = map(float, match.groups())
            if not 0 < low <= high <= 100:
                raise ValueError(f"Invalid FP_CORE_UTIL range: {value}")
            return low, high
    return None


def _core_utilization(value: Any) -> Any:
    """Choose the roomy endpoint for the ordinary floorplan."""
    bounds = core_utilization_range(value)
    if bounds:
        low = bounds[0]
        return int(low) if low.is_integer() else low
    return _value(value)


def setting_scope_matches(scope, pdk):
    return not scope or (fnmatch.fnmatch(pdk.lower(), str(scope).lower())
                         or pdk.lower().startswith(str(scope).lower().rstrip("*_"))
                         or _pdk_name(scope) == _pdk_name(pdk))


def _settings(fields: dict, pdk: str) -> dict:
    chosen: dict[str, tuple[int, Any]] = {}
    for row in fields.get("constraint_declarations", []):
        token = row.get("token")
        key = SETTING_ALIASES.get(token, token)
        if row.get("kind") != "flow_setting" or key not in SETTINGS:
            continue
        scope = row.get("scope")
        if not setting_scope_matches(scope, pdk):
            continue
        value = row.get("value")
        if value is None:
            continue
        if key == "EXTRA_EXCLUDED_CELLS":
            if not isinstance(value, list):
                text = str(value).strip()
                value = json.loads(text) if text.startswith("[") else [text]
        else:
            value = (str(value).strip() if value is not None else None) if key == "SYNTH_STRATEGY" else (_core_utilization(value) if key == "FP_CORE_UTIL" else _value(value))
        if value is None:
            continue
        if token == "PL_TARGET_DENSITY":
            value *= 100
        priority = int(bool(scope))
        if key in chosen and chosen[key][0] == priority and chosen[key][1] != value:
            raise ValueError(f"Conflicting L19 declarations for {key}")
        if key not in chosen or priority >= chosen[key][0]:
            chosen[key] = priority, value
    return {key: value for key, (_, value) in chosen.items()}


def synthesis_only_fanout(fields: dict, pdk: str) -> bool:
    """Recognize an effective fanout declaration explicitly excluded from SDC."""
    rows = [row for row in fields.get("constraint_declarations", [])
            if row.get("kind") == "flow_setting"
            and SETTING_ALIASES.get(row.get("token"), row.get("token")) == "MAX_FANOUT_CONSTRAINT"
            and _value(row.get("value")) is not None and setting_scope_matches(row.get("scope"), pdk)]
    if not rows:
        return False
    priority = max(int(bool(row.get("scope"))) for row in rows)
    rows = [row for row in rows if int(bool(row.get("scope"))) == priority]
    non_sdc = re.compile(r"(?:\bnon[\s-]*sdc\b|\bnot\s+sdc\b|非\s*SDC\b)", re.I)
    negated = re.compile(r"(?:\bnot\s+non[\s-]*sdc\b|非\s*非\s*SDC\b)", re.I)
    def excluded(row):
        for section in reversed(str(row.get("section") or "").split(" > ")):
            if negated.search(section):
                return False
            if non_sdc.search(section):
                return True
            if re.search(r"\bSDC\b", section, re.I):
                return False
        return False
    return all(excluded(row) for row in rows)


def _chip_pdn(project: Path, pdk: str) -> dict:
    registry = _load(PROGRAMS / "pdk_registry.json")
    platform = next((row for row in registry.get("pdks", []) if row.get("name") == pdk), {})
    ring = platform.get("pdn_ring", {})
    result: dict[str, Any] = {"PDN_SKIPTRIM": True, "PDN_CORE_RING": True,
                              "PDN_CORE_RING_CONNECT_TO_PADS": True}
    for field, keys in {
        "layers": ("PDN_CORE_VERTICAL_LAYER", "PDN_CORE_HORIZONTAL_LAYER"),
        "widths": ("PDN_CORE_RING_VWIDTH", "PDN_CORE_RING_HWIDTH"),
        "spacings": ("PDN_CORE_RING_VSPACING", "PDN_CORE_RING_HSPACING"),
    }.items():
        result.update(zip(keys, ring.get(field, [])))
    if ring.get("core_offset_um") is not None:
        result.update(PDN_CORE_RING_VOFFSET=ring["core_offset_um"],
                      PDN_CORE_RING_HOFFSET=ring["core_offset_um"])
        for axis, width in zip(("V", "H"), ring.get("widths", [])):
            result[f"PDN_{axis}OFFSET"] = ring["core_offset_um"] + width / 2
    script = project / "work/flow/pdn_cfg.tcl"
    script.parent.mkdir(parents=True, exist_ok=True)
    lines = ["source $::env(SCRIPTS_DIR)/openroad/common/pdn_cfg.tcl"]
    for layers in ring.get("connects", []):
        lines.append("add_pdn_connect -grid stdcell_grid -layers {" + " ".join(layers) + "}")
    script.write_text("\n".join(lines) + "\n")
    result["PDN_CFG"] = str(script)
    return result


def filled_pitch_pdn(project: Path, config, directory: Path) -> Path | None:
    """Use the settled stripe geometry to keep a routing channel under the rail stack."""
    if not config.get("PDN_CORE_RING_CONNECT_TO_PADS") or not config.get("PDN_CFG"):
        return None
    original_path = Path(config["PDN_CFG"])
    flow = project / "work/flow"
    if original_path not in (flow / "pdn_cfg.tcl", flow / "chip/pdn_cfg.tcl"):
        return None
    registry = _load(PROGRAMS / "pdk_registry.json")
    platform = next((row for row in registry.get("pdks", []) if row.get("name") == config["PDK"]), {})
    rail = platform.get("pdn_rail_connect")
    keys = ("PDN_VWIDTH", "PDN_VSPACING", "PDN_VPITCH")
    if not rail or any(config.get(key) is None for key in keys):
        return None
    width, spacing, pitch = (Decimal(str(config[key])) for key in keys)
    count = sum(len(config.get(f"{supply}_NETS") or [config[f"{supply}_PIN"]])
                for supply in ("VDD", "GND"))
    if pitch != count * (width + spacing):
        return None
    source = b"source $::env(SCRIPTS_DIR)/openroad/common/pdn_cfg.tcl\n"
    original = original_path.read_bytes()
    if not original.startswith(source):
        return None
    wrapper = """rename add_pdn_connect native_add_pdn_connect
proc add_pdn_connect {args} {
    set grid [lsearch -exact $args -grid]
    set layers [lsearch -exact $args -layers]
    if {$grid >= 0 && $layers >= 0
        && [lindex $args [expr {$grid + 1}]] eq "stdcell_grid"
        && [lrange [lindex $args [expr {$layers + 1}]] 0 end] eq {%s}} {
        lappend args -min_width_layers {%s}
    }
    tailcall native_add_pdn_connect {*}$args
}
try {
    %s
} finally {
    rename add_pdn_connect {}
    rename native_add_pdn_connect add_pdn_connect
}
""" % (" ".join(rail["layers"]), " ".join(rail["min_width_layers"]), source.decode().rstrip())
    directory.mkdir(parents=True, exist_ok=True)
    script = directory / "pdn_cfg.tcl"
    script.write_bytes(wrapper.encode() + original[len(source):])
    return script


def _input_docs(project: Path) -> dict[str, str]:
    paths = [project / "input/phase1_prompt.md"]
    paths += sorted((project / "input/docs").rglob("*"))
    return {str(path.relative_to(project)): path.read_text(errors="replace")
            for path in paths if path.is_file()
            and path.suffix.lower() in {".md", ".rst", ".txt", ".markdown"}}


def declared_fanout_checks(project: Path, *, config: dict | None = None, metrics: dict | None = None) -> list[dict]:
    """Require zero native fanout violations for L19 or an explicit sign-off SDC bound."""
    path = Path(project) / "phase1/generated_docs/L19_CONSTRAINTS_PDK.json"
    fields = _load(path).get("fields", {})
    pdk = (config or {}).get("PDK") or fields.get("pdk_target") or ""
    declared = _settings(fields, pdk).get("MAX_FANOUT_CONSTRAINT")
    check = {"metric": "design__max_fanout_violation__count*", "operator": "==", "limit": 0,
             "unit": "count", "declared_max_fanout": declared}
    if declared is not None:
        check["source"] = {"file": str(path.relative_to(project)), "field": "fields.constraint_declarations"}
        return [check]

    if not config or config.get("SIGNOFF_SDC_FILE") is None:
        return []  # LibreLane's resolved config carries unset variables as None: nothing is declared.
    sdc = config["SIGNOFF_SDC_FILE"]
    try:
        if isinstance(sdc, list):
            sdc, = sdc
        if isinstance(sdc, str) and sdc.startswith("dir::"):
            from flow_macro_views import resolve_config, supplied_configs

            # Wrapper inputs are relative to their own config, while inline
            # flow settings use LibreLane's design directory.
            origin = Path(config.get("DESIGN_DIR") or project) / "config.json"
            wrapper = supplied_configs(Path(project)).get(config.get("DESIGN_NAME"))
            if wrapper and wrapper[1].get("SIGNOFF_SDC_FILE") in (sdc, [sdc]):
                origin = wrapper[0]
            sdc = resolve_config(origin, {"SIGNOFF_SDC_FILE": sdc}, pdk)["SIGNOFF_SDC_FILE"]
            if isinstance(sdc, list):
                sdc, = sdc
        sdc = Path(project) / sdc
        text = sdc.read_text().replace("\\\n", " ")
    except (OSError, TypeError, ValueError) as exc:
        return [{**check, "limit": None, "missing": f"Cannot read SIGNOFF_SDC_FILE {sdc!r}: {exc}"}]
    for token in re.findall(r"(?m)^[ \t]*set_max_fanout[ \t]+([^\s;]+)", text):
        variable = re.fullmatch(r"\$::env\((\w+)\)", token)
        value = config.get(variable[1]) if variable else token
        source = {"file": str(sdc), "field": "set_max_fanout", "argument": token}
        try:
            bound = Decimal(str(value))
        except InvalidOperation:
            bound = None
        if bound is None or not bound.is_finite() or bound < 0:
            # A missing limit makes measure() retain NOT_MEASURED even for a zero count.
            return [{**check, "source": source, "limit": None, "declared_max_fanout": None,
                     "missing": f"Unresolved set_max_fanout {token} in {sdc}"}]
        if check["declared_max_fanout"] is None or bound < check["declared_max_fanout"]:
            check.update(source=source, declared_max_fanout=bound)
    return [check] if "source" in check else []


def declared_power_checks(project: Path, *, config: dict | None = None, metrics: dict | None = None) -> list[dict]:
    config, metrics = config or {}, metrics or {}
    number = r"(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"
    pattern = re.compile(rf"(<=|>=|<|>|≤|≥|under\b|below\b|at\s+most\b|at\s+least\b)?\s*({number})\s*([mµμu]?W)\b", re.I)
    scales, inputs = {"W": 0, "mW": -3, "uW": -6, "µW": -6, "μW": -6}, []
    for path in sorted((project / "phase1/generated_docs").glob("L*.json")):
        text = path.read_text(); document = json.loads(text, parse_float=Decimal)
        for prefix, holder in (("", document), ("fields.", document.get("fields", {}))):
            if not isinstance(holder, dict):
                continue
            for key, unit in (("power_budget_uw", "uW"), ("power_budget_mw", "mW"), ("total_power_mw", "mW")):
                raw = holder.get(key); spec = raw if isinstance(raw, dict) else {"max": raw}
                metadata = {**document, **holder, **holder.get("clock_target", {}), **spec}
                if raw is None or (key == "total_power_mw" and not isinstance(raw, dict)) or metadata.get("informational") or any(metadata.get(k) is False for k in ("signoff", "signoff_gate", "gating")) or metadata.get("rail"):
                    continue
                if re.search(r"\b(?:core|rail|domain|block)\b", str(metadata.get("scope", "")), re.I) and not re.search(r"\bincluding\b", str(metadata.get("scope", "")), re.I):
                    continue
                statement = " ".join(f"{('>' if side == 'min' else '<') + ('' if spec.get(side + '_exclusive') else '=')} {spec[side]} {spec.get('unit', unit)}" for side in ("min", "max") if isinstance(spec.get(side), (int, float, Decimal)) and not isinstance(spec[side], bool))
                statement = raw if isinstance(raw, str) else statement
                context = " ".join(f"{value} ns" if field in {"period_ns", "clock_period_ns", "CLOCK_PERIOD"} else f"{field}={value}" for field, value in metadata.items() if not isinstance(value, (dict, list)))
                hits = list(re.finditer(rf'"{key}"\s*:', text)); line = text.count("\n", 0, hits[0].start()) + 1 if len(hits) == 1 else None
                inputs.append(({"file": str(path.relative_to(project)), "field": prefix + key, "line": line, "bound": raw, "unit": spec.get("unit", unit)}, statement, context))
    inputs = [entry for entry in inputs if pattern.search(entry[1])]
    if not inputs:
        for file, text in _input_docs(project).items():
            context = ""
            for line_number, line in enumerate(text.splitlines(), 1):
                if re.match(r"^##\s", line):
                    context = ""
                if line.lstrip().startswith(("#", ">")):
                    context += "\n" + line
                if not re.search(r"\btotal[ _-]+power\b", line, re.I) or (re.search(r"\b(?:core|rail|domain|block)\b", line, re.I) and not re.search(r"\bincluding\b", line, re.I)) or re.search(r"informational|not.*gate|❌|資訊|(?:core|rail)[ -](?:only|total)|per[- ]rail|power\s*\(\s*(?:core|rail)\b|\|\s*(?:no|false|否)\s*\|", line, re.I):
                    continue
                inputs.append(({"file": file, "line": line_number, "text": line}, line, context + "\n" + line))
    checks, pdks = [], "|".join(re.escape(row["name"]) for row in _load(PROGRAMS / "pdk_registry.json").get("pdks", []))
    actual_corners = list(config.get("STA_CORNERS") or []) + [key.split("__corner:")[-1] for key in metrics if key.startswith("power__total__corner:")]
    for source, text, context in inputs:
        values = []
        for match in (item for item in pattern.finditer(text.replace("*", "")) if item[3] in scales):
            value = Decimal(match[2]); sign, digits, exponent = value.as_tuple()
            values.append((" ".join((match[1] or "").lower().split()), Decimal((sign, digits, exponent + scales[match[3]])), match[3]))
        if not values:
            continue
        limits = {("min" if op in {">", ">=", "≥", "at least"} else "max"): value for op, value, _ in values if op}
        limits.update({("min" if op == ">" else "max") + "_exclusive": True for op, _, _ in values if op in {"<", ">", "under", "below"}})
        source = {**source, "bound": source.get("bound", [match[0] for match in pattern.finditer(text.replace("*", ""))]), "unit": source.get("unit", [unit for _, _, unit in values])}
        mismatches = []
        for key, condition in (("PDK", rf"(?:PDK|pdk_target)\s*=\s*([\w.-]+)|\b({pdks})\b"), ("STD_CELL_LIBRARY", r"(?:STD_CELL_LIBRARY|scl)\s*=\s*([\w.-]+)|\b(\w+_fd_sc_\w+)\b"), ("CLOCK_PERIOD", rf"({number})\s*ns\b")):
            stated = {item.casefold() for groups in re.findall(condition, context, re.I) for item in (groups if isinstance(groups, tuple) else (groups,)) if item}
            actual = str(config.get(key, "")).casefold()
            if stated and (actual not in stated if key != "CLOCK_PERIOD" else any(Decimal(value) != Decimal(actual or 'NaN') for value in stated)):
                mismatches.append(key)
        corners = set(re.findall(r"\b(tt|ff|ss)\b", context, re.I))
        if corners and not all(any(re.search(rf"(?:^|_){corner}(?:_|$)", actual, re.I) for actual in actual_corners) for corner in corners):
            mismatches.append("corner")
        check = {"operator": "within_declared_bounds", "limit": limits, "unit": "W", "source": source, "scope": "Native estimated total current netlist power including die pads and native activity assumptions."}
        if mismatches or not limits:
            check.update(applicable=False, reason="Run conditions differ or are unknown: " + ", ".join(mismatches) if mismatches else "Source number has no comparator; it is not a limit.", value=[value for _, value, _ in values])
        selectors = [f"*{corner.lower()}*" for corner in sorted(corners)] or ["*"]
        checks.extend({**check, "metric": f"power__total__corner:{selector}"} for selector in selectors)
    return checks


def _select_rtl_inputs(project: Path, sources: dict,
                       container: str | None = None) -> tuple[list[Path], str]:
    from _rtl_include_hub import silicon_rtl_selection
    from _design_module_set import module_names_in_text

    rtl_root = project / "phase2/stage1/rtl"
    rtl = silicon_rtl_selection(rtl_root)
    canonical_modules = set().union(*(module_names_in_text(path.read_text(errors="replace"))
                                     for path in rtl))
    descendants = sorted(rtl_root.rglob("*"))
    for directory in (path for path in descendants if path.is_dir()):
        for path in silicon_rtl_selection(directory):
            names = module_names_in_text(path.read_text(errors="replace"))
            # The producer's flat sources win over nested copies. A mixed file
            # stays for the native compiler to diagnose without losing modules.
            if len(names) == 1 and names <= canonical_modules:
                continue
            rtl.append(path)
    if not rtl:
        raise FileNotFoundError("No produced RTL in phase2/stage1/rtl")
    docs = project / "phase1/generated_docs"
    l9_path = docs / "L9_INTEGRATION_SPEC.json"
    l9 = _load(l9_path)
    l1 = _load(docs / "L1_DATASHEET.json")
    tapeout_metadata = l1.get("tapeout_metadata") or {}
    modules = set().union(*(module_names_in_text(path.read_text(errors="replace"))
                            for path in rtl))
    l9_top = l9.get("top_module")
    strategy = l9.get("top_module_extraction_strategy")
    if strategy in ("rtl_authoring_yosys_hierarchy", "l1_ic_name_fallback"):
        # L9 is a writable generated document, not the authority for inferred
        # topology. Even unchanged RTL bytes do not authenticate a cached
        # name: an edited value can point at a present child. Re-earn the
        # unique native root without reading mutable prior inference metadata.
        l9_top = None
    top = (_load(project / "plugin_output/declaration.json").get("top_module")
           or l9_top or tapeout_metadata.get("top_cell"))
    if not top:
        # Re-earn the unique native root whenever an inferred name is stale;
        # a retained former root may now be instantiated beneath a new top.
        support = [p for p in descendants if p.is_symlink()]
        top, method = _authored_rtl_top(rtl, container, support=support, support_root=rtl_root)
        if top not in modules:
            raise FileNotFoundError(f"Declared top module {top} is absent from produced RTL")
        _record_authored_top(l9_path, l9, top, method)
        sources["DESIGN_NAME"] = "phase2/stage1/rtl (RTL authoring step)"
    if not top or top not in modules:
        raise FileNotFoundError(f"Declared top module {top} is absent from produced RTL")
    return rtl, top


def _resolve_rtl_inputs(project: Path, sources: dict,
                        container: str | None = None, *, top: str | None = None) -> RTLInputs:
    rtl, root = _select_rtl_inputs(project, sources, container)
    selected = top or root
    native = native_parameters(_load(project / "work/flow/native_overrides.json"))
    parameters = (_declared_root_parameters(project, rtl, root, native)
                  if selected == root else native)
    return RTLInputs(rtl, selected, parameters)


def resolve_rtl_inputs(project: Path | str, container: str | None = None, *, top: str | None = None) -> RTLInputs:
    """Select produced RTL and resolve the top shared by native tool callers.

    `container` is the caller's selected EDA container, when it has one.
    """
    return _resolve_rtl_inputs(Path(project).resolve(), {}, container, top=top)


def _pdk_name(value: str) -> str:
    from pdk_family_identity import canonical_family, family_tokens
    value = str(value).strip()
    family = canonical_family(value)
    # A document may name the process without its foundry: `sg13g2` is a whole
    # word of `ihp-sg13g2`. A longer name (another variant) is kept as written.
    if family and (family.casefold().startswith(value.casefold())
                   or value.casefold() in family_tokens(family)):
        return family
    return value


def declared_clocks(project: Path, pdk: str) -> list[dict]:
    docs = project / "phase1/generated_docs"
    clocks = [clock for clock in _load(docs / "L8_TIMING_WAVEFORM.json").get("clock_domains", [])
              if (clock.get("domain_kind") == "primary" or clock.get("role") in {"primary", "master"})
              and (clock.get("pdk_scoped_target") is None
                   or _pdk_name(clock["pdk_scoped_target"]) == _pdk_name(pdk))]
    return clocks or _load(docs / "L8_RTL_CONSTANTS.json").get("clock_domains", [])


def clock_period_ns(clock: dict):
    return (float(clock["period_ns"]) if clock.get("period_ns") is not None else
            1000 / float(clock["freq_mhz"]) if clock.get("freq_mhz") else None)


def declared_platform(project: Path, pdk, l19, sources, inputs=None):
    fields = l19.get("fields", {})
    pdk = pdk or fields.get("pdk_target") or l19.get("pdk_target")
    if not pdk:
        from parametric_spec_extractor import extract_pdk_target

        for source, text in (inputs if inputs is not None else _input_docs(project)).items():
            target = extract_pdk_target(text)
            if target:
                pdk = target["pdk"]
                sources["PDK"] = source
                break
    return pdk


def build_config(project: Path | str, *, route: str | None = None, pdk: str | None = None) -> dict[str, Any]:
    """Read L documents and produced RTL; route is supplied by the Router caller."""
    project = Path(project).resolve()
    docs = project / "phase1/generated_docs"
    l19 = _load(docs / "L19_CONSTRAINTS_PDK.json")
    fields = l19.get("fields", {})
    rtl_root = project / "phase2/stage1/rtl"
    inputs = _input_docs(project)
    sources: dict[str, Any] = {}
    rtl, top, parameters = _resolve_rtl_inputs(project, sources)
    assumptions = []
    pdk = declared_platform(project, pdk, l19, sources, inputs)
    if not pdk:
        raise FileNotFoundError("Top module and PDK must be declared in design documents")
    pdk = _pdk_name(pdk)
    config: dict[str, Any] = {"DESIGN_NAME": top, "PDK": pdk,
                              "VERILOG_FILES": [str(path) for path in rtl],
                              "SYNTH_FSM_ENCFILE": True}
    if parameters:
        config["SYNTH_PARAMETERS"] = [f"{name}={value}" for name, value in parameters.items()]
    # Yosys `fsm_recode` re-encodes every state machine it extracts; a register
    # the RTL declares sparse (or `fsm_encoding`-pinned) must keep its codes.
    import sparse_fsm_detect

    sparse = sparse_fsm_detect.detect_paths(rtl)
    for key, field in (("SYNTH_PRESERVE_FSM_REGISTERS", "register_names"),
                       ("SYNTH_PRESERVE_FSM_INSTANCES", "flop_instances")):
        if sparse[field]:
            config[key] = list(sparse[field])
            sources[key] = sorted({source for row in sparse["sparse_state_registers"]
                                   for source in row["sources"]})
    config["VERILOG_INCLUDE_DIRS"] = sorted({str(path.parent) for path in
                                           rtl_root.rglob("*") if path.is_file()})
    if any(re.search(r"\bpackage\s+\w+|\bimport\s+\w+::", path.read_text())
           for path in rtl if path.suffix == ".sv"):
        config["USE_SLANG"] = True
    for field, key in {"die_area_um": "DIE_AREA", "core_area_um": "CORE_AREA"}.items():
        if fields.get(field) is not None:
            config[key] = fields[field]
    if "DIE_AREA" in config:
        config["FP_SIZING"] = "absolute"
    clocks = declared_clocks(project, pdk)
    if not clocks:
        from phase1_doc_one_shot_runner import _v638_comportable_interface_harvest

        for source, text in inputs.items():
            for row in _v638_comportable_interface_harvest(text):
                if (row.get("extraction_strategy") == "comportable_clock_bullet_v638"
                        and re.search(r"Primary\s+Clock", row["source_row"], re.I)):
                    clocks.append({"source_pin": row["name"]})
                    sources["CLOCK_PORT"] = source
    if clocks:
        ports = [clock.get("source_pin") or clock.get("name") for clock in clocks]
        config["CLOCK_PORT"] = ports[0] if len(ports) == 1 else ports
        periods = [value for clock in clocks if (value := clock_period_ns(clock)) is not None]
        override = fields.get("clock_target", {}).get("period_ns") if len(clocks) == 1 else None
        period = override or (min(periods) if periods else None)
        if period is not None:
            config["CLOCK_PERIOD"] = period
    if "CLOCK_PERIOD" not in config:
        assumptions.append("CLOCK_PERIOD is undeclared; use LibreLane's native default. "
                           "It is an implementation assumption, not a design timing target.")
    if "CLOCK_PORT" not in config:
        assumptions.append("CLOCK_PORT is undeclared; timing is NOT_MEASURED.")
    if route in {"ic", "DIE"}:
        config.update(_chip_pdn(project, pdk))
    decaps = next((row.get("decap_cells") for row in _load(PROGRAMS / "pdk_registry.json").get("pdks", [])
                   if row.get("name") == pdk), None)
    if decaps:
        config["DECAP_CELLS"] = list(decaps)
    implementation = _load(project / "plugin_output/declaration.json")
    config.update({key: value for key, value in implementation.items()
                   if implementation_setting(key)})
    config.update(_settings(fields, pdk))
    config.update({key: value for key, value in implementation.items() if key.startswith("PDN_")})
    from sdc_constraints import collect_sdc_files

    sdcs = collect_sdc_files(project)
    sdc = (Path(config["PNR_SDC_FILE"]) if config.get("PNR_SDC_FILE") else
           sdcs[0] if sdcs else project / "phase3/stage3/pnr/constraint.sdc")
    if sdc.is_file():
        from sdc_constraints import create_clocks_in_text

        config.update(FALLBACK_SDC=str(sdc), PNR_SDC_FILE=str(sdc), SIGNOFF_SDC_FILE=str(sdc))
        declared = create_clocks_in_text(sdc.read_text())
        ports = list(dict.fromkeys(clock["port_name"] for clock in declared if clock["port_name"]))
        periods = [clock["period_ns"] for clock in declared if clock["period_ns"] is not None]
        if ports and "CLOCK_PORT" not in implementation:
            config["CLOCK_PORT"] = ports[0] if len(ports) == 1 else ports
        if periods:
            config["CLOCK_PERIOD"] = min(periods)
    config.update(_load(project / "work/flow/native_overrides.json"))
    notes = project / "work/flow/config_sources.json"
    notes.parent.mkdir(parents=True, exist_ok=True)
    notes.write_text(json.dumps({"sources": sources, "assumptions": assumptions}, indent=2) + "\n")
    return config


def build_native_config(project: Path | str, *, route: str | None = None, pdk: str | None = None,
                        on_tool_run=None, on_chip_l9=None, keep_built_ring_plan: bool = False) -> dict[str, Any]:
    config = build_config(project, route=route, **({"pdk": pdk} if pdk else {}))
    config = _native_pdn_numbers(config)
    if route in {"ic", "DIE"}:
        from flow_chip_inputs import prepare
        config = prepare(Path(project).resolve(), config,
                         **({"on_tool_run": on_tool_run} if on_tool_run is not None else {}),
                         **({"on_chip_l9": on_chip_l9} if on_chip_l9 is not None else {}),
                         **({"keep_built_ring_plan": True} if keep_built_ring_plan else {}))
    return _native_pdn_numbers(config)


def _native_pdn_numbers(config):
    return {key: Decimal(str(value)) if key.startswith("PDN_") and isinstance(value, float)
            else value for key, value in config.items()}


def write_config(project: Path | str, *, route: str | None = None,
                 output: Path | None = None) -> Path:
    project = Path(project).resolve()
    output = output or project / "work/flow/config.json"
    config = build_config(project, route=route)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(config, indent=2) + "\n")
    return output


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True, type=Path)
    parser.add_argument("--route", choices=("ic", "ip", "DIE", "HARDMACRO"))
    parser.add_argument("--output", type=Path)
    parser.add_argument("--set", action="append", default=[], metavar="KEY=JSON",
                        help="Record an implementation setting in the existing declaration.")
    parser.add_argument("--unset", action="append", default=[], metavar="KEY",
                        help="Remove an implementation setting from the existing declaration.")
    args = parser.parse_args()
    previous = None
    if args.set or args.unset:
        declaration = args.project.resolve() / "plugin_output/declaration.json"
        previous = declaration.read_bytes() if declaration.exists() else None
        choices = _load(declaration)
        for key in args.unset:
            if not implementation_setting(key):
                parser.error(f"Unsupported implementation setting: {key}")
            choices.pop(key, None)
        for item in args.set:
            key, separator, raw = item.partition("=")
            if not separator or not implementation_setting(key):
                parser.error(f"Unsupported implementation setting: {item}")
            try:
                choices[key] = json.loads(raw)
            except json.JSONDecodeError as exc:
                parser.error(f"Invalid JSON for {key}: {exc}")
        declaration.parent.mkdir(parents=True, exist_ok=True)
        declaration.write_text(json.dumps(choices, indent=2) + "\n")
    try:
        output = write_config(args.project, route=args.route, output=args.output)
    except Exception:
        if args.set or args.unset:
            if previous is None:
                declaration.unlink()
            else:
                declaration.write_bytes(previous)
        raise
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
