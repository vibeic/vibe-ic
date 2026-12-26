"""Produce declared child macros through the public IP entry, then use native views.

LibreLane hardens each child; this adapter only orders the existing public runs
and connects their final State to the supplied MACROS configuration. A child's
native failure is returned unchanged; missing inputs or outputs are NOT_MEASURED.
Authored child RTL and hooks use the normal project layout under
work/flow/children/<name>/; each run_* receives fresh copies of those inputs.
Child-specific work/flow/native_overrides.json in that workspace is applied to
the supplied child configuration, just as for the parent public run.
A supplied expert_reference_tb.py may also sit beside the child's config.
"""
from __future__ import annotations

import fnmatch
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile


def supplied_configs(project):
    from floorplan_contract import _iter_input_files

    configs = {}
    for _, path, text in _iter_input_files(project):
        if path.suffix.lower() != ".json":
            continue
        try:
            value = json.loads(text)
        except ValueError:
            continue
        if isinstance(value, dict) and value.get("DESIGN_NAME"):
            configs[value["DESIGN_NAME"]] = (path, value)
    return configs


def resolve_config(path, raw, pdk, library=None):
    from librelane.config.preprocessor import process_config_dict

    resolved = process_config_dict({**raw, "PDK": pdk}, {"DESIGN_DIR": str(path.parent), "PDK": pdk,
        "PDK_ROOT": os.environ.get("PDK_ROOT", ""),
        "STD_CELL_LIBRARY": raw.get("STD_CELL_LIBRARY", library)})
    for key in ("DESIGN_DIR", "PDK_ROOT"):
        if key not in raw:
            resolved.pop(key, None)
    if resolved.get("STD_CELL_LIBRARY") is None:
        resolved.pop("STD_CELL_LIBRARY", None)
    return resolved


def paths(value):
    if isinstance(value, dict):
        return [p for item in value.values() for p in paths(item)]
    if isinstance(value, list):
        return [p for item in value for p in paths(item)]
    return [Path(value)] if isinstance(value, (str, os.PathLike)) else []


def view_files(macro):
    return [p for key in ("gds", "lef", "lib", "nl", "spef") for p in paths(macro.get(key))]


def native_hierarchy(config, directory, commands):
    """Read Slang's elaborated instance bodies, before synthesis flattens them."""
    directory.mkdir(parents=True, exist_ok=True)
    arguments = ["--top", config["DESIGN_NAME"], "--dump-ast", "--ast-compilation-only",
                 *(config.get("SLANG_ARGUMENTS") or [])]
    if not config.get("USE_SLANG"):
        # Native read_verilog retains macro definitions across its input files.
        arguments.append("--single-unit")
    arguments += ["-G" + value for value in config.get("SYNTH_PARAMETERS") or []]
    defines = [*(config.get("VERILOG_DEFINES") or []), "__librelane__", "__pnr__",
               "PDK_" + config["PDK"].replace("-", "_"), "SCL_" + config["STD_CELL_LIBRARY"]]
    if config.get("VERILOG_POWER_DEFINE"):
        defines.append(config["VERILOG_POWER_DEFINE"])
    arguments += ["-D" + value for value in defines]
    arguments += ["-I" + str(path) for path in paths(config.get("VERILOG_INCLUDE_DIRS"))]
    arguments += [str(path) for path in paths(config.get("VERILOG_FILES"))]
    # Slang's response-file parser owns quoting for paths and parameter strings.
    (directory / "arguments.f").write_text("\n".join(json.dumps(value) for value in arguments) + "\n")
    before = commands.seconds
    completed = commands.run(["yosys", "-Q", "-T", "-p", "read_slang -f arguments.f"], cwd=directory)
    if completed is not None and commands.records:
        commands.records[-1]["tool_seconds"] = commands.seconds - before
    if completed is None or completed.returncode:
        raise FileNotFoundError(f"Cannot resolve {config['DESIGN_NAME']} parameters: native hierarchy failed; see command log")
    start = re.search(r"(?m)^\{", completed.stdout)
    try:
        tree = json.JSONDecoder().raw_decode(completed.stdout[start.start():])[0] if start else {}
    except ValueError as exc:
        raise FileNotFoundError("Native hierarchy left no readable elaborated AST") from exc
    if tree.get("kind") != "Root":
        raise FileNotFoundError("Native hierarchy left no elaborated instance root")
    (directory / "hierarchy.json").write_text(json.dumps(tree, indent=2) + "\n")
    return tree


def instance_parameters(tree, names, top=None):
    """Keep native constant literals; never evaluate a source expression here."""
    found = {name: [] for name in names}
    literal = re.compile(r'(?:[+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?|'
                         r"\d+'s?[bodh][+-]?[0-9a-fA-F_]+|'[01]|\"(?:[^\"\\]|\\.)*\")")

    def walk(node, path=""):
        if isinstance(node, list):
            for item in node:
                walk(item, path)
        elif isinstance(node, dict):
            if node.get("kind") == "Instance":
                path = (path + "." if path else "") + node["name"]
                body = node.get("body")
                if not isinstance(body, dict):
                    raise FileNotFoundError(f"Unresolved native instance body at {path}")
                name = body.get("name")
                if name in found:
                    values = {}
                    for member in body.get("members", []):
                        if member.get("isLocal") or member.get("kind") not in {"Parameter", "TypeParameter"}:
                            continue
                        value = str(member.get("value", ""))
                        if member["kind"] == "TypeParameter" or not literal.fullmatch(value):
                            raise FileNotFoundError(f"Unresolved parameter {path}.{member['name']}: {value!r}")
                        values[member["name"]] = value
                    found[name].append((path, values))
            for value in node.values():
                walk(value, path)

    roots = [member for member in tree.get("members", []) if member.get("kind") == "Instance"
             and member.get("body", {}).get("name") == top] if top else [tree]
    if len(roots) != 1:
        raise FileNotFoundError(f"Native hierarchy did not resolve the selected top {top}")
    walk(roots)
    resolved = {}
    for name, instances in found.items():
        if not instances:
            raise FileNotFoundError(f"Child {name}: no resolved instance in the parent's native hierarchy")
        values = instances[0][1]
        if any(bound != values for _, bound in instances[1:]):
            raise FileNotFoundError(f"Child {name}: instances bind different parameter values: {instances}")
        resolved[name] = values
    return resolved


def handover(state, definition):
    """Point MACROS directly at native files, keeping corner distinctions."""
    for kind in ("gds", "lef", "nl", "lib", "spef"):
        requested = definition.get(kind)
        if not requested:
            if kind in {"gds", "lef", "lib"}:
                raise FileNotFoundError(f"Supplied MACROS has no {kind} destination")
            continue
        actual = state.get(kind)
        if not actual or any(not p.is_file() for p in paths(actual)):
            raise FileNotFoundError(f"Child final native State has no {kind} output")
        if not isinstance(actual, dict):
            definition[kind] = [str(p) for p in paths(actual)]
            continue
        if not isinstance(requested, dict):
            raise ValueError(f"Cornered native {kind} needs cornered MACROS destinations")
        consumed = {}
        for pattern in requested:
            matches = {corner: value for corner, value in actual.items()
                       if fnmatch.fnmatchcase(corner, pattern) or corner == pattern.removesuffix("_*")}
            if not matches:
                raise FileNotFoundError(f"Child final native {kind} has no corner matching {pattern}")
            for corner, value in matches.items():
                consumed[corner if kind == "lib" or len(matches) > 1 else pattern] = [str(p) for p in paths(value)]
        definition[kind] = consumed
    # A parent that connects the macro's supply pins under VERILOG_POWER_DEFINE
    # elaborates against the powered netlist; LibreLane prefers it there.
    powered = paths(state.get("pnl"))
    if powered and all(p.is_file() for p in powered):
        definition["pnl"] = [str(p) for p in powered]


def interface_header(name, definition, parameters, directory, power_define):
    """Give a parameterized hard macro the Verilog header its parent elaborates.

    The child's netlist is its module with the parent's parameter values
    applied, so it has no parameters left, while the parent RTL still binds
    them on the instance. LibreLane's own macro view for a module interface is
    the Verilog header (`vh`), read before the netlists by Yosys and Verilator.
    The header declares the child netlist's ports and each parameter at the
    value the child was hardened with; a different binding then elaborates to
    a parameter the layout does not implement, and the child's netlists stay
    the files every netlist step reads.
    """
    if not parameters:
        return
    def interface(kind):
        sources = paths(definition.get(kind))
        if not sources:
            return [], []
        body = re.sub(r"//[^\n]*|/\*.*?\*/", "", sources[0].read_text(), flags=re.S)
        module = re.search(r"\bmodule\s+" + re.escape(name) + r"\s*\(([^;]*)\)\s*;(.*?)\bendmodule\b", body, re.S)
        if module is None:
            raise FileNotFoundError(f"Child {name} {kind} view does not define module {name}")
        ports = [port.strip() for port in module.group(1).split(",") if port.strip()]
        directions = [" ".join(row.split()) for row in
                      re.findall(r"\b((?:input|output|inout)\b[^;]*);", module.group(2))]
        return ports, directions
    ports, directions = interface("nl")
    powered, powered_directions = interface("pnl")
    if not ports and not powered:
        raise FileNotFoundError(f"Child {name} has no netlist view to take its interface from")
    supplies = [port for port in powered if port not in ports]
    supply_rows = [row for row in powered_directions if row not in directions]
    signals = ports or [port for port in powered if port not in supplies]
    rows = directions or [row for row in powered_directions if row not in supply_rows]
    lines = [f"module {name} ("]
    if supplies:
        lines += [f"`ifdef {power_define}"] + [f"  {port}," for port in supplies] + ["`endif"]
    lines += [",\n".join(f"  {port}" for port in signals), ");"]
    lines += [f"  parameter {key} = {value};" for key, value in parameters.items()]
    if supply_rows:
        lines += [f"`ifdef {power_define}"] + [f"  {row};" for row in supply_rows] + ["`endif"]
    lines += [f"  {row};" for row in rows] + ["endmodule", ""]
    header = directory / "interface_headers" / f"{name}.vh"
    header.parent.mkdir(parents=True, exist_ok=True)
    header.write_text("\n".join(lines))
    definition["vh"] = [str(header)]


def native_macro_power_input(directory, states, macros, authored=None):
    """Apply the child's native corner power to its actual parent instances."""
    from librelane.common import TclUtils

    lines, powers_by_child = [], {}
    for name, state in states.items():
        powers = {key.removeprefix("power__total__corner:"): value
                  for key, value in state.get("metrics", {}).items()
                  if key.startswith("power__total__corner:") and value is not None}
        powers_by_child[name] = powers
        lines.append("foreach corner [lln::get_corner_names] {")
        lines.append("  switch -exact -- $corner {")
        for corner, power in powers.items():
            lines.append(f"    {TclUtils.escape(corner)} {{")
            for instance in macros[name].get("instances", {}):
                lines.append("      set_pdnsim_inst_power -corner $corner -inst "
                             f"{TclUtils.escape(instance)} -power {TclUtils.escape(str(power))}")
            lines.append("    }")
        reason = TclUtils.escape(
            f"NOT_MEASURED: Child {name} has no native STA power for the loaded corner")
        lines.append(f'    default {{error [string cat {reason} " " $corner]}}')
        lines.extend(["  }", "}"])
    if authored:
        lines.append(f"source {TclUtils.escape(str(authored))}")
    path = directory / "macro_power.tcl"
    path.write_text("\n".join(lines) + "\n")
    path.with_suffix(".json").write_text(json.dumps({
        "kind": "native_macro_power_input", "generated": str(path),
        "powers": powers_by_child}, indent=2, default=str) + "\n")
    return path


def validate_native_macro_power_input(config, corners):
    """Keep absent child power unmeasured before starting native IR/EM."""
    from librelane.steps import StepException

    hook = config.get("OPENROAD_POST_READ_TCL_FILE")
    if hook is None:
        return
    path = Path(hook).with_suffix(".json")
    if not path.is_file():
        return
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return
    if (not isinstance(data, dict) or data.get("kind") != "native_macro_power_input"
            or data.get("generated") != str(hook)):
        return
    for child, powers in data["powers"].items():
        for corner in corners:
            if corner not in powers:
                raise StepException(f"NOT_MEASURED: Child {child} has no native STA power "
                                    f"for the loaded corner {corner}")


def authored_root_power_hook(project, current):
    """Recover the authored setting, not the last generated power commands."""
    key = "OPENROAD_POST_READ_TCL_FILE"
    path = project / "work/flow/macro_power_source.json"
    if path.is_file():
        source = json.loads(path.read_text())
        if current.get(key) == source["generated"]:
            return source["root"]
    return {key: current[key]} if key in current else {}


def parent_context_rows(rows):
    """Child rows the parent's own simulation rows measure on the child netlist.

    A child without a standalone bench leaves its simulation rows NOT_MEASURED,
    and its aggregate rows fail only by counting them. Its native views are
    then still handed over: the parent rows simulate the hierarchy with the
    child's own final netlist and SDF. Any native FAIL, or an unmeasured row
    of another kind, keeps the child a failure. The child's rows stay
    NOT_MEASURED in its own report; nothing passes by inheritance.
    """
    table = json.loads((Path(__file__).parent.parent / "flow/steps.json").read_text())["steps"]
    tools = {step["name"]: step.get("tool", {}) for step in table}
    simulated = {"simulation", "functional_activity", "gls"}
    deferred = [row["name"] for row in rows if row.get("status") == "NOT_MEASURED"]
    if not deferred or any(tools.get(name, {}).get("adapter") not in simulated for name in deferred):
        return []
    if any(row.get("status") == "FAIL" and tools.get(row["name"], {}).get("kind") != "aggregate"
           for row in rows):
        return []
    return deferred


def _child(project, name, config, raw, pdk, commands, library=None, parameters=None, port_aliases=None,
           selected=None):
    from flow_native_adapters import testbenches
    from flow_config import create_native_flow, resolve_rtl_inputs
    from formal_property_run import resolve_include_headers
    from sim_activity_dump import dut_instance

    root = project / "work/flow/children" / name
    root.mkdir(parents=True, exist_ok=True)
    child = Path(tempfile.mkdtemp(prefix="run_", dir=root))
    summary = child / "reports/flow_engine.json"
    docs = project / "input/docs"
    if docs.is_dir():
        shutil.copytree(docs, child / "input/docs")
    supplied_config = child / "input/docs/supplied_constraints/config.json"
    supplied_config.parent.mkdir(parents=True, exist_ok=True)
    supplied_config.write_text(json.dumps(raw, indent=2) + "\n")
    resolved = resolve_config(config, raw, pdk, library)
    # A child is an independently authored design, including its physical
    # configuration. Do not silently throw away its prepared pin order, PDN,
    # or other native design inputs when creating the fresh public workspace.
    authored_config = root / "work/flow/native_overrides.json"
    if authored_config.is_file():
        resolved.update(json.loads(authored_config.read_text()))
    native = create_native_flow("Classic", resolved, design_dir=str(config.parent),
        pdk_root=os.environ.get("PDK_ROOT")).config
    # The child workspace owns authored inputs; every public run stays fresh.
    # The parent's selected definition of a child module is the one hardened.
    supplied = list(selected) if selected is not None else paths(resolved.get("VERILOG_FILES"))
    sources = (resolve_rtl_inputs(root)[0] if selected is None and (root / "phase2/stage1/rtl").is_dir()
               else supplied)
    include_dirs = list(dict.fromkeys([*(path.parent for path in [*sources, *supplied]),
                                      *paths(resolved.get("VERILOG_INCLUDE_DIRS"))]))
    headers = resolve_include_headers(sources, include_dirs)
    if parameters is not None:
        supplied_parameters = native.get("SYNTH_PARAMETERS") or []
        explicit = {value.split("=", 1)[0].strip() for value in supplied_parameters}
        candidate = [f"{key}={value}" for key, value in parameters.items() if key not in explicit]
        parameter_config = native.copy(VERILOG_FILES=list(map(str, sources)),
            VERILOG_INCLUDE_DIRS=list(map(str, include_dirs)), SYNTH_PARAMETERS=candidate + supplied_parameters)
        hierarchy = native_hierarchy(parameter_config, child / "parameter_resolution", commands)
        actual = instance_parameters(hierarchy, [name], top=name)[name]
        if set(actual) != set(parameters):
            raise FileNotFoundError(f"Child {name}: parent hierarchy did not resolve child parameters "
                                   f"{sorted(set(actual) - set(parameters))}")
        for key in explicit:
            if key not in parameters or actual.get(key) != parameters[key]:
                raise FileNotFoundError(f"Child {name}: supplied SYNTH_PARAMETERS conflicts with parent binding "
                                       f"for {key}: {actual.get(key)!r} versus {parameters.get(key)!r}")
        if actual != parameters:
            raise FileNotFoundError(f"Child {name}: native child parameter values {actual} cannot implement "
                                   f"the parent's resolved bindings {parameters}")
        resolved["SYNTH_PARAMETERS"] = [f"{key}={value}" for key, value in parameters.items()]
        from child_input_prepare import prepare
        prepare(resolved, hierarchy, name, child / "prepared_inputs", port_aliases)
    # Phase 1 and every native step must see the same derived child inputs.
    native = create_native_flow("Classic", resolved, design_dir=str(config.parent),
        pdk_root=os.environ.get("PDK_ROOT")).config
    supplied_sdc = {p for p in paths(resolved) if p.suffix.lower() == ".sdc"}
    staged_sdc = set()
    for key, value in native.items():
        for index, source in enumerate(paths(value)):
            if source not in supplied_sdc or source in staged_sdc or not source.is_file():
                continue
            target = child / "input/docs/supplied_constraints" / f"{key.lower()}_{index}.sdc"
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
            staged_sdc.add(source)
    for source in sources:
        rtl = child / "input/rtl" / source.name
        rtl.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, rtl)
    for header in headers:
        relative = next((header.relative_to(directory) for directory in include_dirs
                         if header.is_relative_to(directory)), Path(header.name))
        target = child / "input/rtl" / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(header, target)
    # Native config must follow the fresh run's normal Phase 2 source selection.
    resolved.pop("VERILOG_FILES", None)
    resolved.pop("VERILOG_INCLUDE_DIRS", None)
    for workspace in (project, root):
        for bench in testbenches(workspace, {}):
            if bench.suffix in {".v", ".sv"} and dut_instance(bench.read_text(), name):
                target = child / "phase2/stage1/sim" / bench.name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(bench, target)
    hooks = [workspace / "phase2/stage1/sim_professional" / name / "expert_reference_tb.py"
             for workspace in (root, project)]
    hooks.append(config.parent / "expert_reference_tb.py")
    for hook in hooks:
        if hook.is_file():
            target = child / "phase2/stage1/sim_professional" / name / hook.name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(hook, target)
            break
    declaration = child / "plugin_output/declaration.json"
    declaration.parent.mkdir(parents=True, exist_ok=True)
    declaration.write_text(json.dumps({"top_module": name}) + "\n")
    overrides = child / "work/flow/native_overrides.json"
    overrides.parent.mkdir(parents=True, exist_ok=True)
    overrides.write_text(json.dumps(resolved, default=str, indent=2) + "\n")
    entry = Path(__file__).with_name("vibe_ic_one_shot_runner.py")
    completed = commands.run([sys.executable, entry, child, "--route", "ip",
        "--delivery-target", "ip_hardmacro", "--entry-step", "D1", "--exit-step", "37.5ip",
        "--ic-name", name, "--top-name", name, "--pdk", pdk,
        "--from", "requirements_and_delivery_route", "--to", "ip_release_views_and_documentation"])
    code = completed.returncode if completed is not None else None
    if not summary.is_file():
        if code not in (None, 0, 2):
            return child, {}, code
        raise FileNotFoundError(f"Child {name} public entry left no flow_engine.json")
    return child, json.loads(summary.read_text()), code


def produce(project, directory, commands, route):
    from catalog_glue_closure_resolver import _strip_comments, build_index
    from ip_integration_check import audit
    from flow_config import create_native_flow, resolve_rtl_inputs

    l9_path = project / "phase1/generated_docs/L9_INTEGRATION_SPEC.json"
    l9 = json.loads(l9_path.read_text()) if l9_path.is_file() else {}
    fields = l9.get("fields", l9)
    top = route.get("top_name") or fields.get("top_module")
    declared = [m for m in fields.get("hard_macros", [])
                if isinstance(m, dict) and m.get("hardening_required") is True and m.get("name") != top]
    configs = supplied_configs(project)
    if not declared:
        return None
    if top not in configs:
        raise FileNotFoundError(f"No supplied native configuration for wrapper {top}")
    wrapper_path, wrapper_raw = configs[top]
    l19 = project / "phase1/generated_docs/L19_CONSTRAINTS_PDK.json"
    constraints = json.loads(l19.read_text()) if l19.is_file() else {}
    pdk = route.get("pdk") or constraints.get("fields", constraints).get("pdk_target") or wrapper_raw.get("PDK")
    if not pdk:
        raise FileNotFoundError("Child hardening requires the wrapper's declared PDK")
    from flow_config import _pdk_name
    pdk = _pdk_name(pdk)
    qualification = project / "steps/pdk_library_deck_and_tool_use_qualification/result.json"
    qualified = json.loads(qualification.read_text()) if qualification.is_file() else {}
    library = qualified.get("native_metrics", {}).get("standard_cell_library")
    wrapper = resolve_config(wrapper_path, wrapper_raw, pdk, library)
    overrides = project / "work/flow/native_overrides.json"
    current = json.loads(overrides.read_text()) if overrides.is_file() else {}
    root_hook = authored_root_power_hook(project, current)
    current.pop("OPENROAD_POST_READ_TCL_FILE", None)
    current.update(root_hook)
    current.pop("MACROS", None)
    if overrides.is_file():
        overrides.write_text(json.dumps(current, indent=2) + "\n")
    packages, reports, native_steps, tool_seconds, deferred, child_states = {}, [], [], 0.0, {}, {}
    for macro in declared:
        name = macro["name"]
        if not wrapper.get("MACROS", {}).get(name):
            raise FileNotFoundError(f"Supplied wrapper MACROS does not declare {name}")
        if name not in configs:
            raise FileNotFoundError(f"Child {name}: no supplied native hardening configuration or RTL")
    parent = {**wrapper, **current, "MACROS": {}}
    rtl_root = project / "phase2/stage1/rtl"
    # A source list inside the produced RTL is this step's earlier selection.
    produced = rtl_root.is_dir() and all(path.is_relative_to(rtl_root)
                                         for path in paths(current.get("VERILOG_FILES")))
    if produced:
        parent["VERILOG_FILES"] = list(map(str, resolve_rtl_inputs(project)[0]))
    # Parent-selected definitions win; read missing child implementations for
    # elaboration while their physical views are still being produced.
    supplied = list(dict.fromkeys(paths(parent.get("VERILOG_FILES"))))
    known = set()
    def definitions(path):
        index = build_index({path: _strip_comments(path.read_text())})
        return {(kind, name) for kind in ("mod_def", "pkg_def", "macro_def") for name in index[kind]}
    for source in supplied:
        known.update(definitions(source))
    selected, child_sources = list(supplied), {}
    for macro in declared:
        child_config = resolve_config(*configs[macro["name"]], pdk, library)
        sources = child_sources.setdefault(macro["name"], [])
        for source in paths(child_config.get("VERILOG_FILES")):
            names = definitions(source)
            if source in supplied:
                sources.append(source)
            elif names and names <= known:
                # Produced RTL owns the implementation; a supplied parent
                # definition may only be its child's blackbox interface.
                sources.extend((path for path in selected if definitions(path) & names)
                               if produced else [source])
            else:
                sources.append(source)
                supplied.append(source)
                known.update(names)
        child_sources[macro["name"]] = list(dict.fromkeys(sources))
    parent["VERILOG_FILES"] = list(map(str, supplied))
    include_dirs = paths(parent.get("VERILOG_INCLUDE_DIRS"))
    parent["VERILOG_INCLUDE_DIRS"] = list(map(str, dict.fromkeys([
        *include_dirs, *(path.parent for path in paths(parent.get("VERILOG_FILES")))])))
    parent_native = create_native_flow("Classic", parent, design_dir=str(wrapper_path.parent),
        pdk_root=os.environ.get("PDK_ROOT")).config
    hierarchy = native_hierarchy(parent_native, directory / "parent_parameters", commands)
    parameters = instance_parameters(hierarchy, [macro["name"] for macro in declared], top=top)
    from child_input_prepare import port_bindings
    reports.append(directory / "parent_parameters/hierarchy.json")
    for macro in declared:
        name = macro["name"]
        definition = wrapper.get("MACROS", {}).get(name)
        child, summary, code = _child(project, name, *configs[name], pdk, commands,
                                     library=wrapper.get("STD_CELL_LIBRARY"), parameters=parameters[name],
                                     port_aliases=port_bindings(hierarchy, top, name),
                                     selected=child_sources[name])
        if (child / "reports/flow_engine.json").is_file():
            reports.append(str(child / "reports/flow_engine.json"))
        native_steps.extend(run for row in summary.get("steps", [])
                            for run in row.get("native_steps", []) if run.get("ran"))
        tool_seconds += summary.get("tool_seconds", 0.0)
        failed = [r for r in summary.get("steps", []) if r.get("status") == "FAIL"]
        in_parent = parent_context_rows(summary.get("steps", []))
        deferred.update({name: in_parent} if in_parent else {})
        # The entry exits 1 to report a FAIL row; any other abnormal exit left the child unfinished.
        stopped = code not in (None, 0, 2) and not (code == 1 and failed)
        # An exception can leave a running report and usable views from an earlier row.
        reported = {row["name"] for row in summary.get("steps", [])}
        missing = set(summary.get("selected_names", [])) - reported
        if missing and (in_parent or not failed):
            stopped = True
            failed = []  # Deferred aggregate failures are not native child failures.
        if stopped or not in_parent and (failed or summary.get("fail")):
            native_steps.extend({"name": row.get("title", row["name"]),
                "ran": row.get("tool_ran", True), "exit_code": row.get("tool_exit_code"),
                "status": row["status"]} for row in failed)
            if not failed:
                native_steps.append({"name": f"Child {name} public entry", "ran": True,
                                     "exit_code": code, "status": "NOT_MEASURED"})
            return {**commands.result(reports=reports, detail=f"Child {name} native failure: " +
                ("; ".join(r.get("detail") or r.get("title", r["name"]) for r in failed)
                 or f"public entry exited {code}; see child command log")),
                "ran": True, "exit_code": next((r.get("tool_exit_code") for r in failed
                    if r.get("tool_exit_code")), code or 1), "native_steps": native_steps,
                "tool_seconds": tool_seconds + sum(row.get("tool_seconds", 0) for row in commands.records)}
        final = next((child / "steps" / row["name"] / "state_out.json"
                      for row in reversed(summary.get("steps", []))
                      if (child / "steps" / row["name"] / "state_out.json").is_file()), None)
        if final is None:
            raise FileNotFoundError(f"Child {name} has no native final State")
        child_states[name] = json.loads(final.read_text())
        handover(child_states[name], definition)
        interface_header(name, definition, parameters[name], directory,
                         wrapper.get("VERILOG_POWER_DEFINE") or "USE_POWER_PINS")
        packages[name] = view_files(definition)
    overrides.parent.mkdir(parents=True, exist_ok=True)
    implemented = {**wrapper, **current, "MACROS": wrapper["MACROS"]}
    power_input = native_macro_power_input(directory, child_states, implemented["MACROS"],
        {**wrapper, **root_hook}.get("OPENROAD_POST_READ_TCL_FILE"))
    (overrides.parent / "macro_power_source.json").write_text(json.dumps({
        "generated": str(power_input), "root": root_hook}, indent=2) + "\n")
    implemented["OPENROAD_POST_READ_TCL_FILE"] = str(power_input)
    reports.extend([power_input, power_input.with_suffix(".json")])
    if produced:
        # The produced RTL is the design; a hardened child is read from MACROS,
        # so its produced implementation files leave the parent's source list
        # unless the supplied wrapper configuration itself lists that content.
        own = set().union(*(definitions(path) for path in paths(wrapper.get("VERILOG_FILES")) if path.is_file()))
        hardened = {path for sources in child_sources.values() for path in sources
                    if not definitions(path) & own}
        implemented["VERILOG_FILES"] = [str(path) for path in selected if path not in hardened]
    overrides.write_text(json.dumps(implemented, indent=2, default=str) + "\n")
    report = audit(project, packages=packages)
    path = directory / "macro_views.json"
    path.write_text(json.dumps(report, indent=2) + "\n")
    result = {**commands.result({"macro_count": len(packages)}, [*reports, path],
        "MACROS points directly at child native outputs; native corner views retained."
        + (f" Child rows left NOT_MEASURED for the parent's simulation of the child's own netlist: {deferred}."
           if deferred else "")),
        "ran": True, "exit_code": report["rc"], "native_steps": native_steps,
        "tool_seconds": tool_seconds + sum(row.get("tool_seconds", 0) for row in commands.records)}
    return read_native_views(project, directory, commands, result, packages, config=parent_native)


def read_native_views(project, directory, commands, result, packages=None, *, config=None):
    """Run native LEF/Liberty readers; this is not characterization or STA closure."""
    from ip_integration_check import _macro_roots

    packages = _macro_roots(project) if packages is None else packages
    steps = []
    tech_lefs = []
    if any(any(str(p).lower().endswith(('.lef', '.lef.gz')) for p in files)
           and any(str(p).lower().endswith(('.lib', '.lib.gz')) for p in files)
           for files in packages.values()):
        try:
            from librelane.common import Toolbox

            if config is None:
                from flow109_technology_qualification import execute

                technology = execute(project, Path(directory) / 'technology')
                result['reports'] = [*result.get('reports', []), *technology.get('reports', [])]
                result['tool_seconds'] = result.get('tool_seconds', 0) + technology.get('tool_seconds', 0)
                if not technology.get('ran') or technology.get('exit_code') != 0:
                    result['native_steps'] = [*result.get('native_steps', []), {
                        'name': 'Native macro technology resolution',
                        'ran': technology.get('ran', False),
                        'exit_code': technology.get('exit_code'),
                        'status': 'FAIL' if technology.get('exit_code') else 'NOT_MEASURED',
                        'detail': technology.get('detail', '')}]
                    return result
                config = json.loads((Path(directory) / 'technology/resolved.json').read_text())
            tech_lefs = Toolbox(str(Path(directory) / 'toolbox')).filter_views(config, config['TECH_LEFS'])
            if not tech_lefs:
                raise FileNotFoundError('No technology LEF for the native DEFAULT_CORNER.')
        except (ImportError, OSError, KeyError, ValueError) as exc:
            result['native_steps'] = [*result.get('native_steps', []), {
                'name': 'Native macro technology resolution', 'ran': False,
                'exit_code': None, 'status': 'NOT_MEASURED', 'detail': str(exc)}]
            return result
    before = commands.seconds
    first_record = len(commands.records)
    reads = 0
    def quote(path):
        return '"' + re.sub(r'([\\$"\[\]])', r'\\\1', str(path)) + '"'

    for name, files in packages.items():
        lefs = [Path(p) for p in files if str(p).lower().endswith(('.lef', '.lef.gz'))]
        libs = [Path(p) for p in files if str(p).lower().endswith(('.lib', '.lib.gz'))]
        if not lefs or not libs:
            steps.append({'name': 'Native macro view read: ' + name, 'ran': False,
                          'exit_code': None, 'status': 'NOT_MEASURED',
                          'detail': 'No supplied LEF/Liberty pair for native reading.'})
        for library in libs:
            if not lefs:
                continue
            work = Path(directory) / ('view_read_' + str(reads))
            work.mkdir(parents=True, exist_ok=True)
            script = work / 'read_views.tcl'
            script.write_text('set exit_on_error 1\n'
                'proc count_masters {} {\n'
                '  set masters 0\n  foreach lib [[ord::get_db] getLibs] {\n'
                '    incr masters [llength [$lib getMasters]]\n  }\n  return $masters\n}\n' +
                '\n'.join('read_lef ' + quote(Path(p).resolve()) for p in tech_lefs) + '\n'
                'set technology_masters [count_masters]\n' +
                '\n'.join('read_lef ' + quote(path.resolve()) for path in lefs) + '\n' +
                'read_liberty ' + quote(library.resolve()) + '\n'
                'puts "NATIVE_VIEW_MASTERS=[expr {[count_masters] - $technology_masters}]"\n'
                'puts "NATIVE_VIEW_CELLS=[llength [get_lib_cells */*]]"\nexit\n')
            completed = commands.run(['openroad', '-no_init', '-exit', script], cwd=work)
            code = completed.returncode if completed is not None else None
            text = completed.stdout if completed is not None else ''
            counts = [re.search(r'(?m)^NATIVE_VIEW_' + key + r'=(\d+)$', text)
                      for key in ('MASTERS', 'CELLS')]
            measured = completed is not None and all(hit and int(hit[1]) > 0 for hit in counts)
            status = ('NOT_MEASURED' if code is None or code < 0 else
                      'FAIL' if code else 'PASS' if measured else 'NOT_MEASURED')
            steps.append({'name': 'OpenROAD view read: ' + str(library),
                          'ran': completed is not None, 'exit_code': code, 'status': status,
                          'detail': 'Native LEF and Liberty read; no characterization or timing closure claim.'})
            reads += 1
    if not steps:
        steps.append({'name': 'Native macro view read', 'ran': False,
                      'exit_code': None, 'status': 'NOT_MEASURED',
                      'detail': 'No macro views were supplied to the native readers.'})
    result['reports'] = [*result.get('reports', []),
                         *(r['log'] for r in commands.records[first_record:])]
    result['native_steps'] = [*result.get('native_steps', []), *steps]
    result['ran'] = result.get('ran', False) or any(row['ran'] for row in steps)
    if any(row['status'] == 'FAIL' for row in steps):
        result['exit_code'] = next(row['exit_code'] for row in steps if row['status'] == 'FAIL')
    result['tool_seconds'] = result.get('tool_seconds', 0) + commands.seconds - before
    result['detail'] = result.get('detail', '') + ' Native LEF/Liberty reader results are listed separately; GDS, characterization and STA closure are not qualified here.'
    return result
