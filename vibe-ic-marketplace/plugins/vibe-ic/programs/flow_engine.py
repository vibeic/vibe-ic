#!/usr/bin/env python3
"""Run the Router-selected window of the native step table."""
from __future__ import annotations

import argparse
import ast
from dataclasses import dataclass, field
from decimal import Decimal
import fnmatch
import importlib
from itertools import zip_longest
import json
import math
import operator
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from typing import Any
from uuid import uuid4
import vibeic_temp

from flow_engine_timing import timing_summary
from _progress_run import Stalled
from flow_engine_evidence import (
    acceptance_status, bound_files, diagnostic_path, diagnostic_report, diagnostic_row, diagnostic_rows, evidence_summary,
    milestone_readiness, rtl_inputs,
)

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
TABLE = HERE.parent / "flow/steps.json"
FLOW109 = HERE.parent / "flow/flow109.json"
REVIEW_ROUTING = HERE.parent / "benchmark/CAPTURE_ROUTING.json"
COMPARE = {"<": operator.lt, "<=": operator.le, ">": operator.gt,
           ">=": operator.ge, "==": operator.eq, "eq": operator.eq}


def decimal_number(value):
    return Decimal(int(value)) if isinstance(value, bool) else Decimal(str(value))


def read_json(path: Path) -> dict:
    return json.loads(path.read_text()) if path.is_file() else {}


def captured_review_rules(path: Path) -> list[dict]:
    """The rule inventory of one existing native review skill source."""
    lines = path.read_text().splitlines()
    rules = []
    for number, line in enumerate(lines, 1):
        if re.match(r"(?:#{2,3} .*Captured rule|### Skill:\s*\S)", line):
            paragraph = "\n".join(lines[number:]).strip().split("\n\n", 1)[0]
            body = " ".join(paragraph.split())
            rules.append({"line": number, "heading": line.lstrip("#").strip(),
                          "lead": re.split(r"(?<=[.:])\s", body, maxsplit=1)[0]})
    return rules


def review_skills(name: str, routing_path: Path = REVIEW_ROUTING) -> list[dict]:
    """The skills, with their captured-rule headings, the IC expert reads to review a step."""
    routing = read_json(routing_path)
    files = (routing.get("flow_steps", {}).get(name)
             or [routing.get("default_routing", {}).get("bucket_B_skill_file")])
    entries = []
    for relative in filter(None, files):
        path = routing_path.parent.parent / relative
        if not path.is_file():
            continue
        rules = captured_review_rules(path)
        entries.append({"skill": relative, "captured_rules": rules})
    return entries


def write_json(path: Path, value: Any) -> None:
    def native_numbers(item):
        if isinstance(item, dict):
            return {str(key): native_numbers(val) for key, val in item.items()}
        if isinstance(item, (list, tuple)):
            return [native_numbers(val) for val in item]
        if isinstance(item, (float, Decimal)):
            if not math.isfinite(item):
                return "Infinity" if item > 0 else "-Infinity" if item < 0 else "NaN"
            return float(item)
        return item
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(native_numbers(value), indent=2, default=str, allow_nan=False) + "\n")
    temporary.replace(path)


def predicate(expression: str, features: dict) -> bool:
    def visit(node):
        if isinstance(node, ast.Name):
            return True if node.id == "always" else features[node.id]
        if isinstance(node, ast.Constant) and type(node.value) is bool:
            return node.value
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            return not visit(node.operand)
        if isinstance(node, ast.BoolOp) and isinstance(node.op, (ast.And, ast.Or)):
            values = [visit(item) for item in node.values]
            return all(values) if isinstance(node.op, ast.And) else any(values)
        raise ValueError(f"Unsupported predicate {expression}")
    return visit(ast.parse(expression, mode="eval").body)


_DFT_FEATURES = {"requires_dft", "requires_scan", "early_atpg", "requires_path_atpg", "requires_sdd"}


def dft_dependent(expression: str, table: dict) -> bool:
    expressions, visited = [expression], set()
    while expressions:
        names = {node.id for node in ast.walk(ast.parse(expressions.pop(), mode="eval"))
                 if isinstance(node, ast.Name)}
        if names.intersection(_DFT_FEATURES):
            return True
        for name in names - visited:
            if name in table.get("predicates", {}):
                expressions.append(table["predicates"][name])
        visited.update(names)
    return False


def design_text(project: Path) -> str:
    paths = sorted((project / "input/docs").glob("*.md"))
    prompt = project / "input/phase1_prompt.md"
    if prompt.is_file():
        paths = [prompt]
    if not paths:
        raise FileNotFoundError("Design documents or input/phase1_prompt.md are required")
    return "\n\n".join(path.read_text() for path in paths)


def select_route(project: Path) -> dict:
    import task_nature_route as router
    for path in (project / "reports/route_decision.json", project / "route_decision.json"):
        existing = read_json(path)
        if existing:
            return existing.get("route_receipt", existing)
    text = design_text(project)
    proposal = router.route_task(text)
    answers = read_json(project / "input/step_0_5ic_answers.json").get("answers", {})
    deliverable = answers.get("deliverable")
    if deliverable in {"DIE", "HARDMACRO"}:
        target = "shippable_gds" if deliverable == "DIE" else "ip_hardmacro"
    else:
        requirements = router.prompt_delivery_requirements(text)
        resolved = router.resolve_prompt_delivery_target(requirements, None)
        if not resolved.get("ok"):
            raise ValueError(f"Router needs delivery clarification: {resolved}")
        target = resolved["target"]
    return router.route_decision_receipt(
        text, nature=proposal["entry_nature"], delivery_target=target)


def _changes_parent_source(key: str) -> bool:
    """Native overrides may replace the design/top, executable RTL or physical binding."""
    return (key in {"DESIGN_NAME", "FP_DEF_TEMPLATE", "USE_SLANG", "MACROS", "PDN_CFG"}
            or key.startswith(("RUN_SCRIPT", "OPENROAD_POST_READ", "VERILOG_", "VHDL_", "RTL_", "SYNTH_",
                               "PAD_", "MACRO_", "EXTRA_", "SLANG_", "YOSYS_"))
            or key.endswith(("_ARGUMENTS", "_DEFINES", "_PARAMETERS"))
            or any(part in key.split("_") for part in ("GDS", "LEF", "NETLIST", "BLACKBOX", "TCL", "SCRIPT")))


def _has_parent_source_overrides(project: Path) -> bool:
    path = project / "work/flow/native_overrides.json"
    try:
        overrides = json.loads(path.read_text())
        # The flat native update uses a different path/config context than
        # the original declaration. Do not assume equality of source bindings.
        return not isinstance(overrides, dict) or any(_changes_parent_source(key) for key in overrides)
    except FileNotFoundError:
        return path.is_symlink()
    except (OSError, ValueError):
        return True


def _generated_hierarchy_has_only_parent_pins(project, top, config_path, template):
    """Prove a closed digital netlist for a slot with locally hardened children."""
    from def_gds_port_power_restore import parse_pins
    from flow_macro_views import supplied_configs, paths
    from flow_config import _declared_root_parameters, design_parameters, parameter_args
    from module_port_audit import lexical_mask
    from reused_ip_rtl_consume import discover_provided_build_rtl

    configs = supplied_configs(project)
    if top not in configs or configs[top][0] != config_path or not re.fullmatch(r"[a-zA-Z_]\w*", top):
        return False
    config = configs[top][1]
    macros = config.get("MACROS")
    layer = read_json(project / "phase1/generated_docs/L9_INTEGRATION_SPEC.json")
    fields = layer.get("fields", layer)
    if not macros or fields.get("top_module") != top or set(macros) != {
            m["name"] for m in fields.get("hard_macros", []) if m.get("hardening_required") is True}:
        return False
    # A physical black box cannot be proved padless by elaborating a behavioural model.
    for name, macro in macros.items():
        if (not re.fullmatch(r"[a-zA-Z_]\w*", name) or name not in configs
                or _has_parent_source_overrides(project / "work/flow/children" / name)):
            return False
        for kind, values in macro.items():
            if kind == "instances":
                continue
            for path in paths(values):
                if not str(path).startswith("dir::") or (config_path.parent / str(path)[5:]).exists():
                    return False

    def changes_binding(raw, allowed):
        for key, value in raw.items():
            if key.startswith(("pdk::", "scl::")):
                if changes_binding(value, ()):
                    return True
            elif key == "MAGIC_DRC_USE_GDS" and isinstance(value, bool):
                continue  # Selects the DRC input format, never a physical view.
            elif (_changes_parent_source(key) and key not in allowed
                  and key not in ("SYNTH_ABC_BUFFERING", "SYNTH_MAX_FANOUT")):
                return True
        return False

    files, units = [], []
    inventory = {f.resolve(strict=True) for f in discover_provided_build_rtl(project)}
    for name in [top, *macros]:
        path, raw = configs[name]
        allowed = {"DESIGN_NAME", "VERILOG_FILES"}
        if name == top:
            allowed.update(("MACROS", "FP_DEF_TEMPLATE"))
        if changes_binding(raw, allowed) or not raw.get("VERILOG_FILES"):
            return False
        unit = []
        for entry in raw["VERILOG_FILES"]:
            if not entry.startswith("dir::"):
                return False
            source = (path.parent / entry[5:]).resolve(strict=True)
            if source not in inventory or source.suffix not in (".v", ".sv"):
                return False
            if source not in files:
                files.append(source)
            unit.append(f"rtl{files.index(source)}.v")
        units.append(" ".join(unit))
    originals = {p.read_bytes() for p in files}
    if any(f.read_bytes() not in originals for f in (project / "phase2/stage1/rtl").rglob("*") if f.is_file()):
        return False
    # Resolve the same root bindings before and after RTL staging. Only
    # simple decimal overrides can be represented unambiguously here.
    l8_path = project / "phase1/generated_docs/L8_RTL_CONSTANTS.json"
    if l8_path.exists() and not isinstance(json.loads(l8_path.read_text()), dict):
        return False
    parameters = _declared_root_parameters(project, files, top, {})
    if (project / "phase2/stage1/rtl").is_dir() and design_parameters(project, config, top=top) != parameters:
        return False
    recorded = project / "steps/synthesis/yosys_synthesis/config.json"
    if recorded.exists():
        synthesis = read_json(recorded)
        expected = [f"{key}={value}" for key, value in parameters.items()]
        if (synthesis.get("DESIGN_NAME") != top
                or sorted(synthesis.get("SYNTH_PARAMETERS") or []) != sorted(expected)):
            return False
    if any(not re.fullmatch(r"[a-zA-Z_]\w*", key) or not re.fullmatch(r"0|[1-9][0-9]*", value)
           for key, value in parameters.items()):
        return False
    bindings = " ".join(parameter_args(parameters, "yosys"))
    text = re.sub(r"#.*", "", template.read_text())
    pins = {name for name, *_ in parse_pins(text)}
    if pins != set(re.findall(r"(?m)^\s*-\s+(\S+)\s+\+\s+NET\s+\1(?=\s)", text)):
        return False
    with vibeic_temp.TemporaryDirectory() as folder:
        work = Path(folder)
        for i, source in enumerate(files):
            text = source.read_text()
            masked = lexical_mask(text)
            if re.search(r"`(?:include|elsif|undef)|`ifdef\s+(?!USE_POWER_PINS\b)|translate_off", text):
                return False
            # Only shared constant headers may define macros. Native build
            # flags must never select a different body in the two reads.
            if re.search(r"`(?:ifndef|define)\b", masked):
                if not all(unit.split()[0] == f"rtl{i}.v" for unit in units):
                    return False
                header = re.fullmatch(
                    r"\s*(?:`default_nettype\s+none\s+)?`ifndef\s+(\w+_H)\s+`define\s+\1\s+"
                    r"(?:`define[ \t]+\w+\b[ \t0-9'bhd_()+`A-Z]*\n\s*)+`endif\s*", masked)
                if not header or re.search(r"`define\s+USE_POWER_PINS\b", masked):
                    return False
            (work / f"rtl{i}.v").write_text(text)
        # Separate compilation units keep the parent's defines out of the child.
        for define in ("", "-D USE_POWER_PINS"):
            # A definition supplied only by the wrapper cannot stand in for a missing child.
            reads = [f"read_verilog -sv -defer {define} {unit}; " for unit in units]
            children = "".join(read + f"hierarchy -simcheck -top {child}; design -reset; "
                               for read, child in zip(reads[1:], macros))
            script = (children + "".join(reads) + f"hierarchy -simcheck -purge_lib -top {top} {bindings}; proc; write_json hierarchy.json; "
                      "flatten; check -assert; write_json flat.json")
            if subprocess.run(["yosys", "-q", "-p", script], cwd=work, capture_output=True).returncode:
                return False
            modules = json.loads((work / "hierarchy.json").read_text())["modules"]
            cells = modules[top]["cells"]
            for child, macro in macros.items():
                instances = {n for n, c in cells.items() if c["type"] == child}
                if not instances or instances != set(macro["instances"]):
                    return False
            for name, module in modules.items():
                if (re.search("pad|esd|bond|clamp", name, re.I)
                        or any(re.search("pad|esd|bond|clamp", port, re.I) for port in module["ports"])
                        or any(k in module["attributes"] for k in ("blackbox", "whitebox"))):
                    return False
            flat = json.loads((work / "flat.json").read_text())["modules"][top]
            if any(not c["type"].startswith("$") for c in flat["cells"].values()):
                return False
            ports = set()
            for port, desc in flat["ports"].items():
                width = len(desc["bits"])
                start = desc.get("offset", 0)
                ports.update([port] if width == 1 else [f"{port}[{i}]" for i in range(start, start + width)])
            if not ports or not ports <= pins or (define and ports != pins):
                return False
    return True


def _rtl_may_have_pads(project: Path, top: str, config_path: Path) -> bool:
    """Only a complete, unambiguous supplied RTL inventory can prove a padless top."""
    from module_port_audit import lexical_mask, module_regions, parse_modules
    from reused_ip_rtl_consume import discover_provided_build_rtl

    try:
        config = json.loads(config_path.read_text())
        declared = config.get("VERILOG_FILES")
        if config.get("DESIGN_NAME") != top or not isinstance(declared, list) or not declared:
            return True
        if any(key.startswith("PAD_") or (
                _changes_parent_source(key) and key not in {"VERILOG_FILES", "DESIGN_NAME", "FP_DEF_TEMPLATE"}
                and value) for key, value in config.items()):
            return True
        paths = []
        for entry in declared:
            if not isinstance(entry, str) or not entry.startswith("dir::"):
                return True
            path = (config_path.parent / entry.removeprefix("dir::")).resolve(strict=True)
            if path.suffix.lower() not in {".v", ".sv"} or not path.is_file():
                return True
            paths.append(path)
        if len(paths) != len(set(paths)) or set(paths) != {
                f.resolve(strict=True) for f in discover_provided_build_rtl(project)}:
            return True
        # A staged source must not silently supersede the declared inventory.
        originals = {f.read_bytes() for f in paths}
        staged = project / "phase2/stage1/rtl"
        for f in staged.rglob("*"):
            if f.suffix.lower() in {".v", ".sv", ".vh", ".svh"}:
                if not f.resolve(strict=True).is_relative_to(staged.resolve(strict=True)) or f.read_bytes() not in originals:
                    return True
        modules = {}
        for path in paths:
            src = path.read_text()
            if "`" in src:  # Do not infer the elaborated source from a preprocessor-blind scan.
                return True
            mask = lexical_mask(src, attributes=True)
            issues = []
            regions = list(module_regions(src, issues))
            parsed = parse_modules(src, str(path))
            if issues or not parsed or len(regions) != len(parsed):
                return True
            cursor = 0
            for region, mod in zip(regions, parsed):
                name, start, _, end = region
                if mask[cursor:start].strip() or mod.name != name or name in modules or mod.discovery_issues:
                    return True
                modules[name] = mod
                cursor = end + len("endmodule")
            if mask[cursor:].strip():  # e.g. external bind or unsupported declaration.
                return True
    except (OSError, RuntimeError, ValueError, TypeError, AttributeError):
        return True
    module = modules.get(top)
    if module is None or module.instances or any(port.upper() == "PAD" for port in module.ports):
        return True
    # The existing parser is an audit, not an elaborator: it can omit legal
    # instantiations. Prove only a simple leaf whose entire body consists of
    # continuous assignments. All other bodies retain local verification.
    return bool(re.sub(r"\bassign\s+[^;]+;", "", module.body).strip())


def design_features(project: Path, route: dict, table: dict, *, pdk: str | None = None, sources: dict | None = None,
                    decisions: dict | None = None) -> dict:
    names = set()
    expressions = [row["when"] for row in table["steps"]]
    expressions += [check["when"] for row in table["steps"] for check in row.get("checks", [])
                    if check.get("when") not in (None, "otherwise")]
    expressions += [item["when"] for row in table["steps"] for item in row.get("observations", [])
                    if item.get("when") not in (None, "otherwise")]
    expressions += list(table.get("predicates", {}).values())
    expressions += [default["when"] for default in table.get("feature_defaults", {}).values()]
    for expression in expressions:
        names.update(node.id for node in ast.walk(ast.parse(expression, mode="eval"))
                     if isinstance(node, ast.Name))
    features = dict.fromkeys(names, False)
    docs = project / "phase1/generated_docs"
    target = route["delivery_target"]
    features.update(always=True, ic=target in {"gds", "shippable_gds", "foundry_handoff"}, hard_ip=target == "ip_hardmacro",
                    soft_ip=target == "ip_soft", model_ip=target == "ip_model",
                    rtl_only=target == "rtl", has_digital=True)
    sources = sources if sources is not None else {}
    sources.update({key: "No structured Phase 1 declaration; defaults to false." for key in names})
    sources.update({key: f"Router delivery_target={target}" for key in
                    ("ic", "hard_ip", "soft_ip", "model_ip", "rtl_only")})
    sources.update(always="Step-table constant", has_digital="Digital task entry; pure-analog classification can disable it.")
    explicit, layers = set(), {}
    local_perc = None
    for path in sorted(docs.glob("L*.json")):
        document = read_json(path)
        layers.setdefault(path.stem.split("_", 1)[0],
                          (document["fields"] if isinstance(document.get("fields"), dict) else document,
                           str(path.relative_to(project)),
                           "fields/" if isinstance(document.get("fields"), dict) else ""))
        for prefix, container in (("", document), ("fields/", document.get("fields", {})),
                                  ("features/", document.get("features", {}))):
            if not isinstance(container, dict):
                continue
            declared = {key: value for key, value in container.items()
                        if key in names and type(value) is bool}
            features.update(declared)
            explicit.update(declared)
            sources.update({key: str(path.relative_to(project)) + "#/" + prefix + key for key in declared})
            if declared.get("requires_perc"):
                local_perc = sources["requires_perc"]

    def present(value):
        return (value is True or isinstance(value, (list, dict)) and bool(value)
                or type(value) in (int, float)
                or isinstance(value, str) and value.strip().upper() not in {
                    "", "NONE", "NULL", "N/A", "FALSE", "NO", "UNKNOWN",
                    "NOT_APPLICABLE", "NOT_DETERMINED", "NOT_STATED", "NOT_YET_EXTRACTED"})

    def observe(name, layer, *fields):
        payload, path, prefix = layers.get(layer, ({}, layer + " (absent)", ""))
        if name not in explicit and not features.get(name):
            sources[name] = "No positive declaration in " + path + "#/" + prefix + ",".join(fields)
        for field in fields:
            value = payload.get(field)
            if name == "requires_spares" and field == "eco_readiness" and isinstance(value, dict):
                from _ppa.feasibility import eco_requirement_state, ECO_NOT_REQUIRED, ECO_NOT_DECLARED
                state, _, _ = eco_requirement_state(value)
                if state in {ECO_NOT_REQUIRED, ECO_NOT_DECLARED}:
                    continue
            if name not in explicit and present(value):
                features[name] = True
                sources[name] = path + "#/" + prefix + field

    profile = read_json(project / "reports/ic_class.json")
    if "has_analog" not in explicit and type(profile.get("has_analog")) is bool:
        features["has_analog"] = profile["has_analog"]
        sources["has_analog"] = "reports/ic_class.json#/has_analog"
    elif "has_analog" not in explicit:
        observe("has_analog", "L5", "analog_blocks_detected")
    if "has_digital" not in explicit and profile.get("is_pure_analog") is True:
        features["has_digital"] = bool(profile.get("is_data_converter") or profile.get("is_mixed_signal"))
        sources["has_digital"] = "reports/ic_class.json#/is_pure_analog,is_data_converter,is_mixed_signal"
    if features.get("has_analog") and "has_digital" not in explicit:
        from analog_interface_classify import digital_datapath_absent
        absent, reason, _ = digital_datapath_absent(project)
        if absent:
            features["has_digital"] = False
            sources["has_digital"] = reason
    observe("has_power_intent", "L21", "power_intent_present", "power_domains", "upf_path",
            "isolation_cells", "level_shifters")
    observe("requires_scan", "L20", "scan_required", "scan_chains")
    for layer in layers:
        observe("requires_spares", layer, "eco_readiness", "eco_ready", "spare_cells_required")
        observe("requires_spice", layer, "post_layout_spice_required", "postlayout_spice_required")
    observe("requires_dft", "L20", "dft_present", "scan_chains", "bist_mbist", "jtag_tap", "test_compression")
    observe("requires_boundary_scan", "L20", "jtag_tap")
    if layers.get("L20", ({}, ""))[0].get("dft_intent_status") == "PLANNED_UNMEASURED":
        observe("requires_dft", "L20", "dft_intent_status")
    from l20_dft_scan_topology_extract import DECISIONS_REL, has_scan_decision
    l20_fields = layers.get("L20", ({}, ""))[0]
    decision = l20_fields.get("scan_decision")
    if isinstance(decision, dict) and features.get("requires_scan"):
        for name in ("requires_scan", "requires_dft"):
            sources[name] = (f"{sources.get(name, '')} (scan added by implementation decision, "
                             f"{decision.get('source')}: {decision.get('reason')})")
            if decisions is not None:
                decisions[name] = {"status": "applied", "source": decision.get("source"),
                                   "reason": decision.get("reason")}
    elif has_scan_decision(project) or l20_fields.get("scan_decision_refused"):
        refused = l20_fields.get("scan_decision_refused") or (
            f"{DECISIONS_REL}#/dft: not applied; the documents' scan declaration is unreadable or ambiguous")
        for name in ("requires_scan", "requires_dft"):
            sources[name] = f"{sources.get(name, '')} (implementation decision refused: {refused})"
            if decisions is not None:
                decisions[name] = {"status": "refused", "source": DECISIONS_REL + "#/dft", "reason": refused}
    observe("requires_security", "L23", "security_requirements_present", "secure_boot",
            "key_handling", "attack_surface", "side_channel_mitigation")
    observe("uses_macros", "L9", "hard_macros", "macro_instances", "macros")
    observe("uses_macros", "L21", "hard_macro_supplies")
    features["fixed_pinout_wrapper"] = features["core_only_die"] = False
    if target in {"gds", "shippable_gds", "foundry_handoff"}:
        from _tapeout_declaration import requests_pad_ring
        from floorplan_contract import native_core_flow, native_top_def_template

        top = route.get("top_name") or layers.get("L9", ({},))[0].get("top_module")
        if top and not requests_pad_ring(project):
            try:
                template = native_top_def_template(project, top)
            except ValueError as exc:
                features["fixed_pinout_template_error"] = str(exc)
            else:
                if template is not None:
                    path, source = template
                    features["fixed_pinout_wrapper"] = True
                    features["fixed_pinout_template"] = str(path)
                    sources["fixed_pinout_wrapper"] = source
                elif declared := native_core_flow(project, top, pdk):
                    features["core_only_die"] = True
                    sources["core_only_die"] = declared
    provider = read_json(project / "input/submission_template/provider_target.json")
    features["provider_deck_declared"] = isinstance(provider, dict) and present(provider.get("provider"))
    sources["provider_deck_declared"] = "input/submission_template/provider_target.json#/provider"
    # Only the declared shuttle's own published assembly can take the die edge and its fill off this layout.
    from handoff_lint import RULES, provider_key
    key = provider_key(provider.get("provider")) if isinstance(provider, dict) else None
    finishing = read_json(RULES)["providers"].get(key, {}).get("parent_finishing")
    target_info = provider.get("technical_target") if isinstance(provider, dict) else None
    features["parent_finishes_die"] = bool(
        features["fixed_pinout_wrapper"] and finishing and isinstance(target_info, dict)
        and target_info.get("slot") == top and not _has_parent_source_overrides(project))
    sources["parent_finishes_die"] = (
        f"{finishing['text']} {' '.join(finishing['sources'])}; the parent fixes this top's pins: "
        f"{sources['fixed_pinout_wrapper']}" if features["parent_finishes_die"] else
        "No matching shuttle slot declares that it adds the seal ring and metal fill around this top.")
    # A fixed pin location alone says nothing about who bonds the pad.
    # Only a named slot on the assembling parent can delegate it. A populated
    # template may already contain pads, even without a request to build a ring.
    parent_pads = False
    if features["parent_finishes_die"] and features["has_digital"]:
        if not re.search(r"(?i)\bCOMPONENTS\s+0*[1-9]", re.sub(r"#.*", "", path.read_text())):
            try:
                parent_pads = (not _rtl_may_have_pads(project, top, project / source)
                               or _generated_hierarchy_has_only_parent_pins(project, top, project / source, path))
            except (OSError, ValueError, RuntimeError, TypeError, KeyError, AttributeError):
                parent_pads = False
    pad_source = (f"input/submission_template/provider_target.json#/technical_target/slot names {top} "
                  f"in the parent assembly: {source}" if parent_pads else
                  "No matching parent slot with a pin-only template and no indication of local pads.")
    observe("multidie", "L18", "dies", "chiplets")
    observe("package_model_required", "L1", "package_model")
    package = layers.get("L1", ({}, ""))[0].get("package_info")
    from flow109_package_electrical import BOUNDS
    # Neither the delivery target nor parent-slot geometry establishes that
    # an L1 package declaration belongs to a different design.
    l1_fields = layers.get("L1", ({}, ""))[0]
    from die_finishing_gen import design_declares_no_package
    if isinstance(package, dict) and present(package.get("package_type")):
        # A nonempty package type contradicts a companion false flag. Preserve
        # obligations and cite the conflicting declaration instead of waiving.
        for name in ("package_declared", "package_interface", "package_model_required"):
            conflict = name in explicit and not features.get(name)
            prior = sources.get(name, "")
            features[name] = True
            sources[name] = layers["L1"][1] + "#/" + layers["L1"][2] + "package_info" + (
                f" (retains obligation despite conflicting {prior}=false)" if conflict else "")
    elif "package_info" in l1_fields and not design_declares_no_package(project):
        # Malformed or unknown type is not proof that another die owns the package.
        # An explicit no-package type remains meaningful, unlike UNKNOWN.
        kind = package.get("package_type") if isinstance(package, dict) else None
        explicit_absent = isinstance(kind, str) and kind.strip().upper() in {"NONE", "N/A", "NOT_APPLICABLE"}
        if not explicit_absent:
            for name in ("package_declared", "package_interface", "package_model_required"):
                features[name] = True
                sources[name] = "L1 package_info is present but package ownership/type is unresolved."
    try:
        consumed = json.loads((project / BOUNDS).read_text())
    except OSError:
        consumed = None
    except ValueError:
        consumed = {"sso": "not valid JSON"}
    if isinstance(consumed, dict) and "sso" in consumed and not features.get("package_model_required"):
        conflict = "package_model_required" in explicit
        features["package_model_required"] = True
        sources["package_model_required"] = BOUNDS + "#/sso" + (
            f" (selects step 91 although {sources['package_model_required']} declares package_model_required=false)"
            if conflict else "")
    elif not features.get("package_model_required") and "package_model_required" not in explicit:
        if not (isinstance(package, dict) and present(package.get("package_type"))):
            sources["package_model_required"] = ("No declared package type or model in L1 package_info/package_type "
                                                 "or package_model, and no " + BOUNDS + "#/sso declaration.")
    observe("requires_aging", "L25", "aging_margin")
    observe("requires_em", "L25", "em_budget")
    observe("requires_system_scenarios", "L22", "system_scenarios")
    for item in layers.get("L24", ({}, ""))[0].get("signoff_requirements", []):
        name = {"IR_drop": "requires_ir", "EM": "requires_em", "SI": "requires_si"}.get(item.get("check"))
        if name and item.get("stated") is True:
            observe(name, "L24", "signoff_requirements")
    for item in layers.get("L25", ({}, ""))[0].get("unmeasured_obligations", []):
        name = {"aging": "requires_aging", "EM": "requires_em", "ESD": "requires_perc"}.get(item.get("subject"))
        if name:
            observe(name, "L25", "unmeasured_obligations")
        if name == "requires_perc":
            _, path, prefix = layers["L25"]
            local_perc = path + "#/" + prefix + "unmeasured_obligations"
    if local_perc:
        # A contradicted affirmative obligation remains unmeasured locally;
        # a later false feature flag must not delegate it to the parent.
        prior = sources.get("requires_perc", "")
        conflict = "requires_perc" in explicit and not features.get("requires_perc")
        features["requires_perc"] = True
        sources["requires_perc"] = local_perc + (
            f" (retains obligation despite conflicting {prior}=false)" if conflict else "")
    # Keep an explicit PERC or ESD obligation even on a parent-owned interface.
    local_package = (any(features.get(name) for name in
                         ("package_declared", "package_model_required", "multidie"))
                     or ("package_interface" in explicit and features.get("package_interface"))
                     or (project / BOUNDS).is_file())
    features["parent_checks_pad_esd"] = parent_pads and not local_package and not features.get("requires_perc", False)
    sources["parent_checks_pad_esd"] = (
        sources["requires_perc"] if parent_pads and features.get("requires_perc") else
        "Local package or die assembly obligation is declared; retain ESD checks." if parent_pads and local_package else
        pad_source)
    features.update(ic=target in {"gds", "shippable_gds", "foundry_handoff"},
                    hard_ip=target == "ip_hardmacro", rtl_only=target == "rtl")
    if "requires_cts" not in explicit:
        features["requires_cts"] = bool(
            features["has_digital"] and (features["ic"] or features["hard_ip"] or features.get("assembly_only"))
            and (read_json(docs / "L8_TIMING_WAVEFORM.json").get("clock_domains")
                 or read_json(docs / "L8_RTL_CONSTANTS.json").get("clock_domains")))
        if features["requires_cts"]:
            sources["requires_cts"] = "L8 timing/RTL constants #/clock_domains"
    from signoff_inputs import ANSWERS_REL, answered_dft_intent
    answered = answered_dft_intent(project) if features["ic"] or features["hard_ip"] else None
    if answered:
        for name in ("requires_dft", "requires_scan"):
            features[name] = answered != "no_dft"
            sources[name] = ANSWERS_REL + "#/answers/signoff_inputs/dft_intent"
        explicit.update(("requires_dft", "requires_scan"))
    elif layers.get("L20", ({}, ""))[0].get("dft_intent_status") == "UNDETERMINED":
        for name in _DFT_FEATURES:
            features[name] = True
            sources[name] = "L20 intent UNDETERMINED: conservatively selected for NOT_MEASURED pending expert reading; not a declared fault model."
        explicit.update(_DFT_FEATURES)  # Keep feature defaults from hiding pending rows.
    from signoff_inputs import resolve
    production = resolve(project, "ic" if features["ic"] else "ip",
                         only=("fault_coverage_targets",))["inputs"]["fault_coverage_targets"]
    features["production_coverage_declared"] = any(
        target != "none_stated" for target in production.get("value", {}).values())
    features["production_coverage_unresolved"] = bool(production.get("pending_models"))
    pending = dict(table.get("predicates", {}))
    for _ in range(len(pending) + 1):
        for key, expression in pending.items():
            features[key] = predicate(expression, features)
            sources[key] = "Derived from " + expression
        for source, implied in table.get("implications", {}).items():
            if features.get(source):
                for key in implied:
                    if not features.get(key):
                        sources[key] = "Implied by " + source + ": " + sources.get(source, "")
                    features[key] = True
        for key, default in table.get("feature_defaults", {}).items():
            if key not in explicit and predicate(default["when"], features):
                if features[key] != default["value"]:
                    sources[key] = "Native tool default: " + json.dumps(default.get("source", {}))
                features[key] = default["value"]
    if (parent_pads and not local_package and "package_interface" not in explicit
            and not any(features.get(name) for name in ("package_declared", "package_model_required", "multidie"))):
        # Without a package or model of its own, such a top has no pad to escape or bond.
        features["package_interface"] = False
        sources["package_interface"] = "The parent chip owns the pads and the package: " + pad_source
    # Safety applies to a declared ASIL, never a default ASIL D. A generic
    # safety flag or an empty/unknown target is not an ASIL declaration.
    declared_asil = [(payload.get(key), path + "#/" + prefix + key)
                     for payload, path, prefix in layers.values()
                     for key in ("asil", "asil_target", "safety_asil")
                     if str(payload.get(key, "")).strip().upper() in {"A", "B", "C", "D"}]
    features["requires_functional_safety"] = bool(declared_asil)
    sources["requires_functional_safety"] = (declared_asil[0][1] if declared_asil else
                                            "No design-declared ASIL")
    from flow_safety import plan_declarations
    safety_plan = plan_declarations(layers.values())
    features["requires_safety_plan"] = bool(safety_plan)
    sources["requires_safety_plan"] = ("; ".join(item["source"] for item in safety_plan)
        or "Design input declares no functional safety standard, ASIL, or SIL target.")
    # A shippable chip includes its pad ring. Extracted false flags cannot
    # remove the delivery's ESD/latch-up obligation when no deck exists.
    if features["ic"]:
        features["requires_perc"] = True
        if not local_perc:
            sources["requires_perc"] = "Chip pad-ring delivery requires ESD and latch-up electrical checks"
    return features


def aliases(row: dict) -> list[str]:
    legacy = row.get("legacy_id", {})
    if isinstance(legacy, str):
        return [legacy, *row.get("legacy_steps", [])]
    return [legacy.get("registry", ""), *legacy.get("native", [])]


def select_steps(table: dict, route: dict, features: dict,
                 from_name: str | None, to_name: str | None) -> list[dict]:
    rows = table["steps"]
    def find(value):
        matches = [i for i, row in enumerate(rows)
                   if value == row["name"] or value in aliases(row)]
        if len(matches) != 1:
            raise ValueError(f"Router boundary has no unique table address: {value}")
        return matches[0]
    start, end = find(str(route["entry_step"])), find(str(route["verify_through"]))
    physical_delivery = route["delivery_target"] in {"gds", "shippable_gds", "foundry_handoff", "ip_hardmacro"}
    closed = set(route.get("verify_closed_steps", [])) if not physical_delivery else set()
    if closed:
        indices = [i for i, row in enumerate(rows) if closed.intersection(aliases(row))]
        if indices:
            start, end = min(indices), max(indices)
    first = find(from_name) if from_name else start
    last = find(to_name) if to_name else end
    if not start <= first <= last <= end:
        raise ValueError("Requested names lie outside the Router-selected window")
    selected = [row for row in rows[first:last + 1] if predicate(row["when"], features)
                and (not closed or bool(closed.intersection(aliases(row))))]
    if route.get("lint_error_categories") or route.get("lint_error_obligations"):
        lint_row = next((row for row in selected if row["name"] == "rtl_validation_and_lint"), None)
        if lint_row is None:
            raise ValueError("Explicit lint obligations require the existing lint validation window")
        lint_tool = route_tool(lint_row["tool"], features, route)
        if route["delivery_target"] != "rtl" or lint_tool.get("function") != "rtl_validate":
            # Only bounded RTL delivery executes category-aware native lint.
            # Structured physical delivery uses LibreLane checkers; original
            # physical delivery can reuse an existing RTL lint receipt. Neither
            # proves explicit warning categories, even with the same adapter.
            raise ValueError("Explicit lint obligations are unsupported by the selected native lint tool")
    return selected


@dataclass
class ToolResult:
    ran: bool = False
    exit_code: int | None = None
    metrics: dict = field(default_factory=dict)
    reports: list = field(default_factory=list)
    tool_seconds: float = 0.0
    detail: str = ""
    native_steps: list = field(default_factory=list)
    power_netlist_sha256: str | None = None
    measured_inputs: dict | None = None
    measured_reports: dict | None = None


def stalled_result(exc) -> ToolResult:
    """A native tool stopped by the stall supervisor: NOT_MEASURED, naming the stall.

    There is no clock on native tools (vibe-ic#2051); a stall -- no output, CPU
    or I/O across the supervisor's looks -- is the only thing that stops one, and
    it is a finding about the run, never a verdict about the design.
    """
    detail = f"NOT_MEASURED: native tool stalled. {exc}"
    return ToolResult(detail=detail, native_steps=[{
        "name": "Native tool progress", "ran": False, "exit_code": None,
        "status": "NOT_MEASURED", "detail": detail}])


def power_netlist_sha256(project: Path, state) -> str | None:
    path = state.get("nl") if state is not None else None
    if not path or not isinstance(path, (str, os.PathLike)):
        return None
    from rtl_provenance import sha256_file
    try:
        return sha256_file(project / path)
    except OSError:
        return None


def _local_native_design_view(project: Path, value) -> Path | None:
    """Resolve a generated view in this project, not the worker's CWD."""
    if not isinstance(value, (str, os.PathLike)) or not value:
        return None
    try:
        resolved = (project / value).resolve()
        return resolved if resolved.is_relative_to(project.resolve()) else None
    except (OSError, RuntimeError, ValueError):
        return None


def project_state(project: Path, directory: Path):
    data = read_json(directory / "state_out.json")
    if not isinstance(data, dict):
        return data
    # Falling back to an ambiguous absolute path can read the original
    # project's netlist even when the copy has changed.
    old = None
    for path in directory.glob("*/config.json"):
        config = read_json(path)
        if not isinstance(config, dict):
            raise ValueError(f"Expected an object in {path}")
        if "DESIGN_DIR" not in config:
            continue
        value = config["DESIGN_DIR"]
        root = Path(os.path.normpath(value)) if isinstance(value, str) and "\x00" not in value else None
        if root is None or not root.is_absolute() or not root.name:
            raise ValueError(f"Invalid DESIGN_DIR in {path}")
        if old is not None and old != root:
            raise ValueError(f"Conflicting DESIGN_DIR values in {directory}")
        old = root
    if old is not None and old != project:
        def local(value):
            if isinstance(value, dict):
                return {k: local(v) for k, v in value.items()}
            if isinstance(value, list):
                return [local(v) for v in value]
            if isinstance(value, str):
                # is_relative_to alone accepts e.g. design/../pdk.
                view = Path(os.path.normpath(value))
                if view.is_relative_to(old):
                    return str(project / view.relative_to(old))
            return value

        data = {key: value if key == "metrics" else local(value) for key, value in data.items()}
    # Native synthesis/physical checkpoint views are project-produced.
    # Lack of a root or an already-current root cannot authorize stale
    # external generated views. A copied symlink back into the old project
    # likewise cannot establish the new project's State. PDK/library views
    # and metrics may legitimately remain external and are untouched.
    for key in ("nl", "pnl", "odb"):
        if data.get(key) is None:
            continue
        view = _local_native_design_view(project, data[key])
        if view is None:
            raise ValueError(f"Native {key} view is outside the current design in {directory}")
        # LibreLane State.load validates/retains relative paths against its
        # worker CWD. Publish the actual local absolute path we just checked.
        data[key] = str(view)
    return data


def routed_activity_input(project: Path, netlist_digest: str | None, tool: dict) -> bool:
    """A repair row can write fallback State; match the native plan and STA input."""
    if not netlist_digest:
        return False
    producer = project / "steps" / "post_route_timing_repair"
    try:
        result = read_json(producer / "result.json")
        state = project_state(project, producer)
    except (OSError, ValueError):
        return False
    if not isinstance(result, dict) or not isinstance(state, dict):
        return False
    if (type(result.get("tool_exit_code")) is not int or result["tool_exit_code"] != 0
            or not _local_native_design_view(project, state.get("nl"))
            or result.get("power_netlist_sha256") != netlist_digest
            or power_netlist_sha256(project, state) != netlist_digest):
        return False
    calls = result.get("native_steps")
    plan = tool.get("steps", [])
    if (not isinstance(calls, list) or any(not isinstance(call, dict) for call in calls)
            or not plan or plan[-1] != "OpenROAD.STAPostPNR"):
        return False
    names = [call.get("name") for call in calls]
    # A window resumed at this row records its State preparation (restore, floorplan
    # sizing) ahead of the row's own calls. Only complete runs of tools outside the
    # plan may come before the plan's first call.
    first = names.index(plan[0]) if plan[0] in names else None
    if first is None or any(
            call.get("ran") is not True or type(call.get("exit_code")) is not int
            or call["exit_code"] != 0 or call.get("status") != "PASS" or call.get("name") in plan
            for call in calls[:first]):
        return False
    calls, names = calls[first:], names[first:]
    repeat = tool.get("repeat_while_changed", {})
    if repeat:
        plan = plan.copy()
        block = repeat["steps"]
        start = plan.index(block[0])
        metric = repeat["metric"]
        limit = repeat.get("rounds")
        restart = repeat.get("restart_after")
        skips = tool.get("skip_when_unchanged", [])
        zero_skips = {name for group in ([skips] if isinstance(skips, dict) else skips)
                      if group["metric"] == metric for name in group["steps"]}
        offset = start
        round_number = 1
        while True:
            if names[offset:offset + len(block)] != block:
                return False
            controller = calls[offset]
            reports = controller.get("reports")
            expected = block[0].lower().replace(".", "_")
            if round_number > 1:
                expected += f"_round{round_number}"
            if not isinstance(reports, str) or Path(reports).name != expected:
                return False
            metrics = controller.get("metrics", {})
            if not isinstance(metrics, dict):
                return False
            changed = metrics.get(metric)
            if "metrics" not in controller and round_number == 1:
                # Historical single-pass results can prove zero from the
                # native metric and a skip driven by that same pass's zero.
                native = result.get("native_metrics")
                if (isinstance(native, dict) and any(
                        call["name"] in zero_skips and call.get("native_no_change") is True
                        for call in calls[offset + 1:offset + len(block)])):
                    changed = native.get(metric)
                    if changed != 0:
                        return False
            if type(changed) is not int or changed not in (0, 1):
                return False
            if limit is not None and round_number >= limit:
                break
            if changed == 0:
                if not restart or restart["producer"] not in names:
                    break
                edit = calls[names.index(restart["producer"])]
                # Older plans recorded the edit flag only on the row and closed once.
                legacy = "metrics" not in edit
                if legacy and edit.get("native_config_disabled") is True:
                    break
                flags = result.get("native_metrics") if legacy else edit["metrics"]
                edited = flags.get(restart["metric"]) if isinstance(flags, dict) else None
                if type(edited) is not int or edited not in (0, 1):
                    return False
                if legacy or not edited:
                    break
                offset = plan.index(restart["step"]) + 1
                # A local resume copies the completed prefix, then planned() starts
                # its own repeat counter at two. Only that same prefix can restart.
                checkpoint = project / "local_route" / "result.json"
                if checkpoint.is_file():
                    try:
                        prior = read_json(checkpoint)
                    except (OSError, ValueError):
                        return False
                    split = names.index(restart["producer"])
                    previous = prior.get("native_steps") if isinstance(prior, dict) else None
                    if (not isinstance(previous, list) or prior.get("status") != "PASS"
                            or previous[:split] != calls[:split] or len(previous) <= split
                            or not isinstance(previous[split], dict)
                            or previous[split].get("name") != restart["producer"]):
                        return False
                    round_number = 1
                restart = None
            else:
                offset += len(block)
            plan[offset:offset] = block
            round_number += 1
    if names != plan:
        return False
    skips = tool.get("skip_when_unchanged", [])
    can_skip = {name for group in ([skips] if isinstance(skips, dict) else skips)
                for name in group["steps"]}
    for call in calls:
        disabled = call.get("native_config_disabled", False)
        unchanged = call.get("native_no_change", False)
        if type(disabled) is not bool or type(unchanged) is not bool:
            return False
        if (call.get("ran") is True and type(call.get("exit_code")) is int
                and call["exit_code"] == 0 and call.get("status") == "PASS"
                and not (disabled or unchanged)):
            continue
        if (call["name"] != "OpenROAD.STAPostPNR" and call.get("ran") is False
                and "exit_code" in call and call["exit_code"] is None and call.get("status") is None
                and (disabled != unchanged) and (disabled or call["name"] in can_skip)):
            continue
        return False
    # Do not require the row's design-limit verdict to pass.
    return True


def command_tool(project: Path, directory: Path, tool: dict) -> ToolResult:
    missing = [item for item in tool.get("inputs", []) if not (project / item).exists()]
    if missing:
        return ToolResult(detail=f"Missing input: {', '.join(missing)}")
    command = [str(item).replace("{project}", str(project)).replace("{step}", str(directory))
               .replace("{python}", sys.executable) for item in tool["command"]]
    log = directory / "tool.log"
    started = time.perf_counter()
    try:
        with log.open("w") as stream:
            completed = subprocess.run(command, cwd=project, stdout=stream, stderr=subprocess.STDOUT)
    except FileNotFoundError as exc:
        return ToolResult(detail=str(exc))
    result = ToolResult(True, completed.returncode, reports=[str(log)],
                        tool_seconds=time.perf_counter() - started)
    report = directory / tool.get("report", "metrics.json")
    if report.is_file():
        value = read_json(report)
        result.metrics = value.get("metrics", value)
        result.reports.append(str(report))
    return result


def repair_view_paths(value):
    if isinstance(value, dict):
        return {corner: str(path) if path else None for corner, path in value.items()}
    return str(value) if value else None


def repair_view_stamp(path, stream=None):
    # A retained round may be reused only while its transient native files
    # still have the identity and modification times observed on production.
    stat = os.fstat(stream.fileno()) if stream is not None else path.stat()
    return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)


def repair_round_equal(first, second):
    """Actual native-file equality; counters only narrow possible matches."""
    if first[0] != second[0] or len(first[1]) != len(second[1]):
        return False
    try:
        for (label, a, stamp_a), (other_label, b, stamp_b) in zip(first[1], second[1]):
            if label != other_label or repair_view_stamp(a) != stamp_a or repair_view_stamp(b) != stamp_b:
                return False
            with a.open("rb") as left, b.open("rb") as right:
                if repair_view_stamp(a, left) != stamp_a or repair_view_stamp(b, right) != stamp_b:
                    return False
                if label.startswith("SPEF:"):
                    # Only the OpenRCX timestamp is nonphysical.
                    a_lines = (line for line in left if not line.startswith(b"*DATE "))
                    b_lines = (line for line in right if not line.startswith(b"*DATE "))
                else:
                    a_lines = iter(lambda: left.read(1024 * 1024), b"")
                    b_lines = iter(lambda: right.read(1024 * 1024), b"")
                if any(a_chunk != b_chunk for a_chunk, b_chunk in zip_longest(a_lines, b_lines)):
                    return False
                if repair_view_stamp(a, left) != stamp_a or repair_view_stamp(b, right) != stamp_b:
                    return False
            if repair_view_stamp(a) != stamp_a or repair_view_stamp(b) != stamp_b:
                return False
        if any(repair_view_stamp(path) != stamp
               for _, path, stamp in (*first[1], *second[1])):
            return False
    except OSError:
        return False
    return True


def repair_round_key(calls, state, emitted_views, expected_corners):
    """Compare complete rounds and the native views handed to the next repair."""
    from librelane.state import DesignFormat

    reports = []
    files = []
    try:
        if not calls or any(call.get("status") != "PASS" for call in calls):
            return None
        for call in calls:
            # RCX emits SPEFs per configured corner, and fill emits layout
            # views; neither needs aggregate counters to prove its output.
            if call["name"] in ("Vibeic.FillInsertionAfterRuleRepair", "Vibeic.RCXAfterRuleRepair"):
                continue
            directory = Path(call["reports"])
            metrics = read_json(directory / "or_metrics_out.json")
            if not isinstance(metrics, dict) or not metrics:
                return None
            # FastRoute wall times change even on identical routes.
            values = {k: v for k, v in metrics.items()
                      if not (k.startswith("global_route__fastroute__") and k.endswith("_s"))}
            reports.append(json.dumps(values, sort_keys=True))
        repair = calls[0]
        log = Path(repair["reports"]) / (repair["name"].lower().replace(".", "-") + ".log")
        with log.open("rb") as report:
            rows = [line for line in report if b"|" in line]
        if not any(re.match(rb"^\s*(?:final|\d+)\s*\|\s*[-+]?(?:\d|\.\d)", row, re.I)
                   for row in rows):
            return None
        reports.append(tuple(rows))

        # Equal counters do not establish equal geometry or connectivity. Use
        # the actual end-of-round views, not filenames (which change each round).
        formats = (DesignFormat.ODB, DesignFormat.DEF, DesignFormat.NETLIST,
                   DesignFormat.POWERED_NETLIST, DesignFormat.SDC, DesignFormat.SPEF)
        if any(not state.get(fmt) or repair_view_paths(state.get(fmt)) != repair_view_paths(emitted_views.get(fmt)) for fmt in formats):
            return None
        views = {fmt.id: state.get(fmt) for fmt in formats[:-1]}
        spefs = state.get(DesignFormat.SPEF)
        if not isinstance(spefs, dict) or not expected_corners or set(spefs) != set(expected_corners):
            return None
        views.update({f"SPEF:{corner}": path for corner, path in spefs.items()})
        for label, value in sorted(views.items()):
            if not value:
                return None
            path = Path(value)
            if not path.is_file():
                return None
            stamp = repair_view_stamp(path)
            if not stamp[2]:
                return None
            if label.startswith("SPEF:"):
                header = design = net = end = False
                with path.open("rb") as stream:
                    if repair_view_stamp(path, stream) != stamp:
                        return None
                    for line in stream:
                        header |= line.startswith(b"*SPEF ")
                        design |= line.startswith(b"*DESIGN ")
                        net |= line.startswith(b"*D_NET ")
                        end |= line.rstrip() == b"*END"
                        if header and design and net and end:
                            break
                    if repair_view_stamp(path, stream) != stamp:
                        return None
                if not (header and design and net and end):
                    return None
            if repair_view_stamp(path) != stamp:
                return None
            files.append((label, path, stamp))
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return (tuple(reports), tuple(files))


class NativeChain:
    def __init__(self, project: Path, route: dict, pdk: str | None = None):
        self.project, self.route = project, route
        self.pdk = pdk
        self.owner = self.state = self.toolbox = None
        self.config: dict = {}
        self.chip_l9: dict | None = None
        self.preparation_runs: list[dict] = []
        self.preparation_accounted = 0
        self.initialization_error: Exception | None = None
        # A run resuming after the layout exists keeps that layout's pad-ring plan.
        self.resumes_built_layout = False
        self.fixed_pinout_template: str | None = None
        self.core_only_die = False
        # Grounded-fill parasitics of the extraction row run by this chain (flow_fill_bound); None when
        # that row ran here and its fill arm did not measure.
        self.fill_arm_spefs = None
        self.fill_arm_extracted_here = False

    def observe_preparation(self, run):
        self.preparation_runs.append(run)

    def accept_chip_l9(self, interface: dict):
        self.chip_l9 = interface

    def initialize(self):
        if self.initialization_error is not None:
            raise self.initialization_error
        if self.owner is not None:
            return
        from flow_config import build_native_config as build_config, create_native_flow, native_defaults
        from librelane.state import State
        from librelane.common import Toolbox
        kind = "Chip" if (self.route["delivery_target"] in {"gds", "shippable_gds", "foundry_handoff"}
                          and not self.fixed_pinout_template and not self.core_only_die) else "Classic"
        config = build_config(self.project, route="ic" if kind == "Chip" else "ip",
                              **({"pdk": self.pdk} if self.pdk else {}),
                              **({"on_tool_run": self.observe_preparation,
                                  "on_chip_l9": self.accept_chip_l9,
                                  **({"keep_built_ring_plan": True} if self.resumes_built_layout else {})}
                                 if kind == "Chip" else {}))
        if self.fixed_pinout_template:
            from _physical_current import design_of

            if config["DESIGN_NAME"] != design_of(self.fixed_pinout_template):
                raise ValueError("FP_DEF_TEMPLATE top differs from the native RTL top")
            config["FP_DEF_TEMPLATE"] = self.fixed_pinout_template
        from flow_native_adapters import container_cpus
        os.environ["_OPENLANE_MAX_CORES"] = str(min(8, container_cpus()))
        self.owner = create_native_flow(kind, config, design_dir=str(self.project),
                                        pdk_root=os.environ.get("PDK_ROOT"))
        self.toolbox = Toolbox(str(vibeic_temp.current_run() / "tool_tmp"))
        loaded = self.owner.config
        self.owner.config = native_defaults(loaded)
        if self.fixed_pinout_template:
            # Keep the template that established the boundary when applying defaults.
            self.owner.config = self.owner.config.copy(FP_DEF_TEMPLATE=loaded["FP_DEF_TEMPLATE"])
        if self.route["delivery_target"] == "ip_hardmacro" or self.fixed_pinout_template or self.core_only_die:
            from _tapeout_declaration import requests_pad_ring
            overrides = read_json(self.project / "work/flow/native_overrides.json")
            if "PAD_LIBS" not in overrides and not requests_pad_ring(self.project):
                # Classic implements the core, not the chip wrapper or its pads.
                self.owner.config = self.owner.config.copy(PAD_LIBS={})
        self.config = self.owner.config.to_raw_dict()
        self.state = State()

    def prepare(self, *, floorplan=False, resize_pdn=False, directory=None):
        try:
            self.initialize()
            if floorplan:
                from flow_pdn_current import current_settings
                from flow_config import _native_pdn_numbers
                extent = self.config.get("DIE_AREA") or self.config.get("CORE_AREA")
                span = (max(float(extent[2]) - float(extent[0]), float(extent[3]) - float(extent[1]))
                        if extent else None)
                settings = current_settings(self.project, self.config, parallel_length_um=span)
                if (directory is not None and not self.fixed_pinout_template and not self.core_only_die
                        and self.route["delivery_target"] in {"gds", "shippable_gds", "foundry_handoff"}):
                    from flow_chip_inputs import netlist_area, sized_floorplan
                    area = netlist_area(self.owner.config, self.state, self.toolbox,
                                        directory / "openroad_area", self.observe_preparation)
                    if area is None:
                        raise FileNotFoundError("OpenROAD left no current-netlist area")
                    settings.update(sized_floorplan(self.project, self.config, settings, float(area)))
                self.owner.config = self.owner.config.copy(**_native_pdn_numbers(settings))
                self.config = self.owner.config.to_raw_dict()
            if resize_pdn:
                from flow_pdn_rebuild import resize
                self.owner.config, self.state = resize(self.project, self.owner.config, self.state,
                    self.toolbox, directory / "pdn_current", self.observe_preparation)
                self.config = self.owner.config.to_raw_dict()
        except Exception as exc:
            if not isinstance(exc, (ImportError, FileNotFoundError, ValueError)) and not self.preparation_runs:
                raise
            self.initialization_error = exc
            return exc
        return None

    def preparation_result(self) -> ToolResult:
        runs = self.preparation_runs[self.preparation_accounted:]
        self.preparation_accounted = len(self.preparation_runs)
        result = ToolResult(any(run["ran"] for run in runs),
            next((run["exit_code"] for run in runs if run.get("exit_code")), 0 if runs else None),
            reports=[run["reports"] for run in runs],
            tool_seconds=sum(run["tool_seconds"] for run in runs), native_steps=list(runs))
        if self.initialization_error is not None:
            result.detail = str(self.initialization_error)
            result.native_steps.append({"name": "Native configuration", "ran": False,
                "exit_code": None, "status": "NOT_MEASURED", "detail": result.detail})
        return result

    def restore(self, directory: Path):
        from librelane.state import State
        path = directory / "state_out.json"
        if path.is_file():
            restored = State.load(project_state(self.project, directory))
            self.state = restored
            geometry = {key: [float(value) for value in bounds.split()] if isinstance(bounds, str) else bounds
                for metric, key in (("design__die__bbox", "DIE_AREA"), ("design__core__bbox", "CORE_AREA"))
                if (bounds := restored.metrics.get(metric)) is not None}
            if geometry and self.owner is not None:
                self.owner.config = self.owner.config.copy(**geometry)
                self.config = self.owner.config.to_raw_dict()

    def execute(self, directory: Path, tool: dict) -> ToolResult:
        error = self.prepare(floorplan="OpenROAD.Floorplan" in tool.get("steps", []),
                             resize_pdn=tool.get("resize_pdn", False),
                             directory=directory)
        result = self.preparation_result()
        if error is not None:
            return result
        state_in = self.state
        import flow_fill_bound
        if not tool.get("fill_arm") and directory.name == flow_fill_bound.EXTRACTION_ROW:
            flow_fill_bound.clear(directory)
            self.fill_arm_spefs, self.fill_arm_extracted_here = None, True
        from librelane.state import DesignFormat
        from librelane.steps import Step, StepError, StepException
        for module in tool.get("imports", []):
            importlib.import_module(module)
        repeat = tool.get("repeat_while_changed", {})
        restart = repeat.get("restart_after", {})
        edited = False
        round_views = {}
        round_corners = None
        accepted_input = None
        input_evidence = None

        # A request that keeps a finished route starts from it: the caller moves that row's passed directory to
        # local_route. The steps before the repair would otherwise run again and reopen wires nobody asked about.
        start_at = 0
        checkpoint = self.project / "local_route"
        producer = restart.get("producer")
        if producer in tool.get("steps", []) and checkpoint.is_dir():
            from librelane_plugins.librelane_plugin_vibeic.glitch_repair import keeps_route
            if keeps_route(self.project):
                from librelane.state import State
                prior = read_json(checkpoint / "result.json")
                start_at = tool["steps"].index(producer)
                previous = prior.get("native_steps") or []
                split = next((i for i, call in enumerate(previous) if call["name"] == producer), None)
                if prior.get("status") != "PASS" or split is None:
                    raise ValueError("local_route holds no passed result of this row")
                if [call["name"] for call in previous[:start_at]] != tool["steps"][:start_at]:
                    raise ValueError("local_route was made by other steps before the repair")
                self.state = State.loads((checkpoint / "state_out.json").read_text().replace(
                    f"/steps/{directory.name}/", "/local_route/"))
                result.native_steps.extend(previous[:split])
                result.metrics.update(dict(self.state.metrics))
                print("Repair continues from the finished route", self.state[DesignFormat.ODB], flush=True)

        def planned():
            limit = repeat.get("rounds")
            round_number = 2
            for name in tool.get("steps", [])[start_at:]:
                yield name, 1
                # Start the same scoped repair on the new SPEFs only after an
                # actual ECO. Keep numbering its reports across both sequences.
                reclose = (name == restart.get("step") and edited
                           and result.native_steps[-1].get("status") == "PASS")
                if repeat and (name == repeat["steps"][-1] or reclose):
                    seen = {}
                    pending = None
                    while limit is None or round_number <= limit:
                        if result.exit_code or (not reclose and result.metrics.get(repeat["metric"]) != 1):
                            break
                        if limit is None and any(
                                (not call["ran"] or call.get("exit_code"))
                                and not (call.get("native_config_disabled") or call.get("native_no_change"))
                                for call in result.native_steps):
                            break
                        if limit is None and not reclose:
                            block = result.native_steps[-len(repeat["steps"]):]
                            # A round's output becomes recurrence evidence only after
                            # the following native repair actually accepts it as input.
                            if pending is not None and accepted_input == pending:
                                seen.setdefault(pending[0], []).append((round_number - 2, pending))
                            key = repair_round_key(block, self.state, round_views, round_corners)
                            earlier = next((number for number, prior in seen.get(key[0], [])
                                            if repair_round_equal(prior, key)), None) if key is not None else None
                            if earlier is not None:
                                detail = (f" Repair round {round_number - 1} repeated round {earlier}"
                                          " with edits still reported. Closure not measured.")
                                block[0].update(status="NOT_MEASURED", detail=detail)
                                result.detail += detail
                                break
                            pending = key
                        for again in repeat["steps"]:
                            yield again, round_number
                        reclose = False
                        round_number += 1

        for name, round_number in planned():
            if repeat and repeat.get("rounds") is None and name == repeat["steps"][0]:
                result.metrics.pop(repeat["metric"], None)
                previous = result.native_steps[-len(repeat["steps"]):]
                input_evidence = ((previous, self.state, round_views.copy(), round_corners)
                                  if [call["name"] for call in previous] == repeat["steps"] else None)
                accepted_input = None
                round_views.clear()
                round_corners = None
            unchanged = tool.get("skip_when_unchanged", [])
            if any(name in group["steps"] and result.metrics.get(group["metric"]) == 0
                   for group in ([unchanged] if isinstance(unchanged, dict) else unchanged)):
                result.native_steps.append({"name": name, "ran": False, "exit_code": None,
                                            "native_no_change": True})
                continue
            step_class = Step.factory.get(name)
            if step_class is None:
                result.detail += f" Native step unavailable: {name}."
                result.native_steps.append({"name": name, "ran": False, "exit_code": None})
                continue
            gates = [key for pattern, keys in self.owner.gating_config_vars.items()
                     if fnmatch.fnmatchcase(name, pattern) for key in keys]
            if any(not self.config[key] for key in gates):
                result.native_steps.append({"name": name, "ran": False, "exit_code": None,
                                            "native_config_disabled": True})
                continue
            emitted = {}
            emitted_views = {}
            entered_run = False

            class ObservedStep(step_class):
                def run_subprocess(self, cmd, *args, **kwargs):
                    if cmd and Path(cmd[0]).name == "openroad":
                        from psm_activity_current import run_psm_subprocess
                        return run_psm_subprocess(self, super().run_subprocess, cmd, *args, **kwargs)
                    return super().run_subprocess(cmd, *args, **kwargs)

                def run(self, *args, **kwargs):
                    nonlocal entered_run
                    entered_run = True
                    views, metrics = super().run(*args, **kwargs)
                    emitted.update(metrics)
                    emitted_views.update(views)
                    return views, metrics

            destination = directory / (name.lower().replace(".", "_")
                                       + (f"_round{round_number}" if round_number > 1 else ""))
            from timing_corner_coverage import timeable_config
            config = timeable_config(self.owner.config, self.state)
            from macro_fanout_scope import scoped_config
            config = scoped_config(self.project, config, name)
            if name == "OpenROAD.GeneratePDN":
                from flow_config import filled_pitch_pdn
                from librelane.common import Path as NativePath

                if script := filled_pitch_pdn(self.project, config, destination):
                    config = config.copy(PDN_CFG=NativePath(str(script)))
            step = ObservedStep(config, self.state)
            if name == "VibeIC.GlitchNoise" and "early_spacing" in tool:
                step.early_spacing = tool["early_spacing"]
            if name == "KLayout.SealRing":
                from flow_chip_seal_geometry import outside_frame

                # The step's own configuration names the PDK's ring script.
                if frame := outside_frame(self.project, step.config.to_raw_dict()):
                    step = ObservedStep(step.config.copy(DIE_AREA=frame), self.state)
            metric_name = getattr(step, "metric_name", None)
            if (metric_name and any((not item["ran"] or item.get("exit_code"))
                    and not (item.get("native_config_disabled") or item.get("native_no_change"))
                    for item in result.native_steps)
                    and not any(key == metric_name or key.startswith(metric_name + "__corner:")
                                for key in result.metrics)):
                result.native_steps.append({"name": name, "ran": False, "exit_code": None,
                                            "status": "NOT_MEASURED", "missing_inputs": [metric_name]})
                continue
            if metric_name:
                result.metrics.update({key: value for key, value in self.state.metrics.items()
                                       if key == metric_name or key.startswith(metric_name + "__corner:")})
            started = time.perf_counter()
            code, ran, detail = 0, True, ""
            status = "PASS"
            power_producer = directory.name == "post_route_timing_repair" and name == "OpenROAD.STAPostPNR"
            power_input_state = self.state
            netlist_digest = power_netlist_sha256(self.project, power_input_state) if power_producer else None
            try:
                destination.mkdir(parents=True, exist_ok=True)
                working_directory = Path.cwd()
                try:
                    os.chdir(destination)
                    self.state = step.start(toolbox=self.toolbox, step_dir=str(destination))
                finally:
                    os.chdir(working_directory)
            except (StepException, FileNotFoundError, Stalled) as exc:
                code, ran, detail = None, False, str(exc)
                status = "NOT_MEASURED"
            except StepError as exc:
                underlying = getattr(exc, "underlying_error", None)
                code = getattr(underlying, "returncode", 1) or 1
                detail = str(exc)
                status = "NOT_MEASURED" if "NOT_MEASURED" in detail else "FAIL"
            if code or not ran:
                invalid = {item: None for item in step.outputs if entered_run or item not in step.inputs}
                if name == "Magic.StreamOut" and step.config.get("PRIMARY_GDSII_STREAMOUT_TOOL") == "klayout":
                    # With KLayout primary, Magic writes its own GDS view only.
                    invalid.pop(DesignFormat.GDS, None)
                self.state = type(self.state)(self.state, overrides=invalid, metrics=self.state.metrics)
            result.metrics.update(emitted)
            if (netlist_digest and ran and code == 0
                    and netlist_digest == power_netlist_sha256(self.project, power_input_state)):
                result.power_netlist_sha256 = netlist_digest
            if name == "OpenROAD.IRDropReport" and "ir__drop__worst" in emitted:
                libraries = self.toolbox.filter_views(self.owner.config, self.owner.config["LIB"])
                voltage = self.toolbox.get_lib_voltage(str(libraries[0])) if libraries else None
                if voltage:
                    result.metrics["ir__drop__worst__pct"] = float(emitted["ir__drop__worst"]) / float(voltage) * 100
            elapsed = time.perf_counter() - started
            result.tool_seconds += elapsed
            result.ran |= ran
            if code:
                result.exit_code = code
            elif result.exit_code is None and ran:
                result.exit_code = 0
            call = {"name": name, "ran": ran, "exit_code": code, "status": status,
                    "tool_seconds": elapsed, "detail": detail, "reports": str(destination)}
            result.native_steps.append(call)
            result.detail += detail
            if repeat and repeat.get("rounds") is None and name in repeat["steps"] and status == "PASS":
                # Step.start writes the native input/output State snapshots and
                # validates the returned State. Admit only fresh views actually
                # emitted by the native owner and present in that snapshot.
                try:
                    native_out = read_json(destination / "state_out.json")
                    if not isinstance(native_out, dict):
                        raise ValueError("invalid native state_out")
                    for fmt, value in emitted_views.items():
                        paths = value.values() if isinstance(value, dict) else [value]
                        if (native_out.get(fmt.id) == repair_view_paths(value) and all(
                                path and Path(path).resolve().is_relative_to(destination.resolve())
                                for path in paths)):
                            round_views[fmt] = value
                        else:
                            round_views.pop(fmt, None)
                    if (name == repeat["steps"][0] and input_evidence is not None
                            and type(emitted.get("vibeic__postroute__spef_coverage")) is int
                            and emitted["vibeic__postroute__spef_coverage"] == 1):
                        _, previous_state, previous_views, _ = input_evidence
                        native_in = read_json(destination / "state_in.json")
                        if previous_views and all(native_in.get(fmt.id) == repair_view_paths(previous_state.get(fmt))
                                                  for fmt in previous_views):
                            accepted_input = repair_round_key(*input_evidence)
                except (OSError, ValueError, KeyError, TypeError, AttributeError):
                    round_views.clear()
                    accepted_input = None
                if name == repeat["steps"][-1]:
                    round_corners = config.get("RCX_RULESETS")
            if repeat and name == repeat["steps"][0]:
                metric = repeat["metric"]
                call["metrics"] = {metric: emitted[metric]} if metric in emitted else {}
            elif name == restart.get("producer"):
                # A new view can be returned without its native edit report.
                # Only this call's flag can authorize skipping or repeating repair.
                trigger = restart["metric"]
                edited = emitted.get(trigger)
                call["metrics"] = {trigger: edited} if trigger in emitted else {}
                if status == "PASS" and (type(edited) is not int or edited not in (0, 1)):
                    detail = f" Missing or invalid native edit metric: {trigger}."
                    call.update(status="NOT_MEASURED", detail=detail)
                    result.detail += detail
                    self.state = state_in
                    break
        if tool.get("restore_input_on_failure") and any(
                (not call["ran"] or call.get("exit_code"))
                and not (call.get("native_config_disabled") or call.get("native_no_change"))
                for call in result.native_steps):
            self.state = state_in
        if not tool.get("fill_arm") and flow_fill_bound.applies(directory.name, tool, self.state):
            self.measure_fill_arm(directory, tool, result, state_in.metrics)
        result.reports = [str(path) for path in directory.rglob("*") if path.is_file()]
        (directory / "state_out.json").write_text(self.state.dumps())
        return result

    def measure_fill_arm(self, directory: Path, tool: dict, result: ToolResult, metrics_in) -> None:
        """Run the row's native steps again on the grounded-fill parasitics (flow_fill_bound).

        The arm starts from the metrics the row started with, so nothing of the no-fill run can stand in
        for a fill-arm number. The chain keeps the no-fill State afterwards; the arm's calls and metrics
        are folded into ``result`` under their arm name."""
        import flow_fill_bound as bound
        kept = self.state
        arm_directory = directory / bound.ARM_DIRECTORY
        started = time.perf_counter()
        written = None

        def not_measured(reason):
            result.native_steps.append({"name": f"Grounded-fill parasitics{bound.STEP_SUFFIX}", "ran": False,
                                        "exit_code": None, "status": "NOT_MEASURED", "arm": bound.ARM,
                                        "tool_seconds": time.perf_counter() - started,
                                        "detail": f"NOT_MEASURED: {reason}"})
            result.detail = (result.detail + f" Grounded-fill arm NOT_MEASURED: {reason}").strip()
            if directory.name == bound.EXTRACTION_ROW:
                bound.clear(directory)
                self.fill_arm_spefs = None

        try:
            if directory.name == bound.EXTRACTION_ROW:
                fill_def, summary = bound.grounded_fill_def(self.project, kept, self.config, arm_directory / "fill")
                (arm_directory / "fill" / "summary.json").write_text(json.dumps(summary, indent=1) + "\n")
                written = sum(summary["boxes"].values())
                result.native_steps.append({"name": f"KLayout fill-shape difference{bound.STEP_SUFFIX}",
                                            "ran": True, "exit_code": 0, "status": "PASS", "arm": bound.ARM,
                                            "tool_seconds": time.perf_counter() - started,
                                            "detail": bound.describe(summary),
                                            "reports": str(arm_directory / "fill")})
                result.detail = (result.detail + f" Grounded-fill arm: {bound.describe(summary)}.").strip()
                result.tool_seconds += time.perf_counter() - started
                view, value = "DEF", str(fill_def)
            else:
                # Bound to this run's extraction: the arm row 93 measured in this chain, or, when row 93 did
                # not run here, the arm its last run left (row 93 clears it before every run).
                spefs = self.fill_arm_spefs if self.fill_arm_extracted_here else bound.bound_spefs(self.project)
                if not spefs:
                    raise FileNotFoundError("final_geometry_rc_and_pex left no grounded-fill parasitics for this run")
                view, value = "SPEF", spefs
        except (OSError, ValueError, KeyError) as exc:
            not_measured(exc)
            return
        from librelane.common import Path as NativePath
        from librelane.state import DesignFormat
        # State views hold LibreLane paths; a plain string fails the State validation after the step.
        value = ({corner: NativePath(str(path)) for corner, path in value.items()} if isinstance(value, dict)
                 else NativePath(str(value)))
        self.state = type(kept)(kept, overrides={getattr(DesignFormat, view): value}, metrics=metrics_in)
        try:
            arm = self.execute(arm_directory, {**tool, "fill_arm": True})
            arm_state = self.state
        finally:
            self.state = kept
        bound.merge_arm(result, arm)
        if directory.name != bound.EXTRACTION_ROW:
            return
        problem = None if bound.arm_measured(result.native_steps) else "the grounded-fill extraction did not complete"
        problem = problem or bound.held_problem(directory, written)
        if problem:
            not_measured(problem)
            return
        self.fill_arm_spefs = arm_state.get("spef")

    def snapshot(self, directory: Path, tool: dict) -> ToolResult:
        if self.state is None:
            return ToolResult(detail="No native State has been produced")
        destination = self.project / tool["destination"]
        self.state.save_snapshot(str(destination))
        formats = tool.get("formats", {})
        from librelane.state import DesignFormat
        missing = []
        exported = []
        for name, extension in formats.items():
            value = self.state.get_by_df(DesignFormat.factory.get(name))
            if value is None:
                missing.append(name)
                continue
            if isinstance(value, dict):
                value = value.get(self.config["DEFAULT_CORNER"])
            if value is None:
                missing.append(name)
                continue
            shutil.copyfile(str(value), destination / (self.config["DESIGN_NAME"] + extension))
            if name == "lib" and self.state.get("def"):
                from digital_hardmacro_gen import liberty_with_pg_pins, read_interface
                from libparse import LibertyParser
                library = destination / (self.config["DESIGN_NAME"] + extension)
                text = library.read_text()
                with library.open(encoding="utf8") as stream:
                    ast = LibertyParser(stream).ast
                if not any(pin.id == "pg_pin" for cell in ast.children
                           if cell.id == "cell" for pin in cell.children):
                    pins = read_interface(Path(str(self.state["def"])).read_text())
                    exported_library = liberty_with_pg_pins(text, self.config["DESIGN_NAME"], pins)
                    if exported_library is not None:
                        library.write_text(exported_library)
            exported.append(name)
        text = [f"# {self.config['DESIGN_NAME']} integration views", "",
                "Views and reports were exported by LibreLane from its final State.",
                "See the native metrics and the per-step results for measured limits.", ""]
        if missing:
            text.append("NOT_MEASURED views: " + ", ".join(missing))
        (destination / "README.md").write_text("\n".join(text) + "\n")
        reports = [str(path) for path in destination.rglob("*") if path.is_file()]
        metrics = {**dict(self.state.metrics), tool.get("metric", "ip_endpoint_views"): {
            "required": list(formats), "observed": exported}}
        return ToolResult(True, 0, metrics, reports,
                          detail="Missing native views: " + ", ".join(missing) if missing else "Native views exported")


def choose_tool(tool: dict, features: dict) -> dict:
    if tool["kind"] != "profiles":
        return tool
    for profile in tool["profiles"]:
        if profile["when"] == "otherwise" or predicate(profile["when"], features):
            return {**profile["tool"], "selected_profile": profile["when"]}
    return {"kind": "adapter", "gap": "No applicable native tool profile"}


def route_tool(tool: dict, features: dict, route: dict) -> dict:
    """Choose the same native owner for both route validation and execution."""
    selected = choose_tool(tool, features)
    if ((route.get("input_contract") == "original" or route["delivery_target"] == "rtl")
            and "Verilator.Lint" in selected.get("steps", [])):
        return {"kind": "adapter", "function": "rtl_validate"}
    return selected


def document_value(project: Path | None, reference: dict) -> Any:
    if project is None:
        return None
    found = []
    for location in reference.get("paths", []):
        filename, _, pointer = location.partition("#")
        for path in sorted(project.glob(filename)):
            value = read_json(path)
            try:
                for key in pointer.strip("/").split("/") if pointer.strip("/") else []:
                    value = value[int(key)] if isinstance(value, list) else value[key]
            except (KeyError, IndexError, TypeError, ValueError):
                continue
            if value not in (None, {}, []):
                if reference.get("metric") == "coverage_targets":
                    found.append(value)
                else:
                    return value
    if reference.get("metric"):
        def visit(value):
            if isinstance(value, dict):
                if reference["metric"] in value and value[reference["metric"]] is not None:
                    found.append(value[reference["metric"]])
                for child in value.values():
                    visit(child)
            elif isinstance(value, list):
                for child in value:
                    visit(child)
        for path in sorted((project / "phase1/generated_docs").glob("L*.json")):
            visit(read_json(path))
        if found and reference["metric"] == "coverage_targets" and all(isinstance(value, dict) for value in found):
            merged = {}
            for targets in found:
                for key, value in targets.items():
                    key = f"coverage_{key}_pct" if key in {"line", "toggle", "branch", "fsm_state", "fsm_transition"} else key
                    if value is None or (isinstance(value, dict) and {"min", "max"}.intersection(value)
                                         and all(value.get(edge) is None for edge in ("min", "max"))):
                        continue
                    if key not in merged:
                        merged[key] = value
                    elif merged[key] != value:
                        prior = merged[key]
                        choices = prior.get("conflicting_bounds", [prior]) if isinstance(prior, dict) else [prior]
                        if value not in choices:
                            merged[key] = {"conflicting_bounds": [*choices, value]}
            return merged
        if found:
            return found[0] if all(value == found[0] for value in found) else {"conflicting_bounds": found}
    return None


def convention_bound(metric: str) -> tuple[Any, str | None]:
    """A metric bound from the plugin's conventions table, with its source.

    Used only when the design documents declare no bound for the metric; the
    entry must name the metric in `metric_bound` (flow/rtl_conventions.json).
    """
    path = Path(__file__).resolve().parent.parent / "flow" / "rtl_conventions.json"
    table = read_json(path) if path.is_file() else {}
    for key, entry in (table or {}).items():
        bound = entry.get("metric_bound") if isinstance(entry, dict) else None
        if isinstance(bound, dict) and bound.get("metric") == metric:
            limit = {name: bound[name] for name in ("min", "max", "unit") if name in bound}
            return limit, (f"convention flow/rtl_conventions.json#{key} ({entry.get('authority', '')}); "
                           f"{entry.get('applies_when', '')}")
    return None, None


def measure(checks: list, metrics: dict, config: dict, features: dict,
            project: Path | None = None) -> list[dict]:
    observed = []
    for check in checks:
        expression = check.get("when", "always")
        if expression != "otherwise" and not predicate(expression, features):
            continue
        enabled = check.get("enabled_by")
        if enabled and not config.get(enabled, check.get("enabled_default", True)):
            continue
        if check.get("limit_from", {}).get("kind") == "declared_analog_specs":
            from flow_native_analog import declared_spec_checks
            if check["metric"] == "spec_results":
                specs = metrics.get("spec_results")
            else:
                specs = declared_spec_checks(project, config=config, metrics=metrics,
                                             analysis=check["limit_from"].get("analysis"))
            if specs:
                observed.extend({**check, **item} for item in specs)
                continue
            observed.append({**check, "value": metrics, "limit": None,
                "status": "OBSERVED", "missing_document_targets": [check["metric"]],
                "reason": "No document acceptance bounds; native measurements are retained."})
            continue
        if check.get("limit_from", {}).get("kind") == "declared_early_model":
            from analog_early_model import correlation_checks
            observed.extend({**check, **item} for item in correlation_checks(project, metrics))
            continue
        if (check["metric"] == "analog_sensitive_route_constraints"
                and check.get("operator") == "within_declared_bounds"):
            report = metrics.get(check["metric"])
            if isinstance(report, dict) and "length_status" in report:
                electrical = report["electrical_requirements"]
                status = report["status"]
                observed.append({**check, "status": status, "value": None, "limit": None,
                    "length_screen": {"status": report["length_status"], "routes": report["routes"]},
                    "electrical_requirements": electrical,
                    **({"extraction": report["extraction"]} if report.get("extraction") else {}),
                    **({"missing": "Declared electrical route evidence is incomplete" if electrical
                        else "Native route length or original bound is missing or invalid"}
                       if status == "NOT_MEASURED" else {})})
                continue
        limit = check.get("limit")
        if check.get("limit_config"):
            limit = config.get(check["limit_config"])
        if limit is None and check.get("limit_from"):
            limit = document_value(project, check["limit_from"])
            if limit is None:
                # A declared bound always wins; only when none is declared may a
                # disclosed plugin convention for this metric supply one.
                limit, source = convention_bound(check["metric"])
                if source:
                    check = {**check, "limit_source": source}
        if (check["metric"] == "coupling_noise_delay_bounds"
                and check.get("operator") == "within_declared_bounds" and project is not None
                and features.get("analog_physical") and not features.get("digital_physical")):
            from flow_native_analog_die import _read_json
            declaration = _read_json(project / "requirements/analog_top_route/analog_sensitive_route_constraints.json")
            if isinstance(declaration, dict) and declaration.get("bound_role") == "local_design_target":
                targets = declaration.get("per_net_derivation")
                values = metrics.get("analog_settling_error_V")
                if isinstance(targets, dict) and targets:
                    for net, data in targets.items():
                        target = data.get("epsilon_V") if isinstance(data, dict) else None
                        value = values.get(net) if isinstance(values, dict) else None
                        measured = all(type(v) in (float, int, Decimal) and math.isfinite(v)
                                       for v in (value, target)) and target > 0 and value >= 0
                        observed.append({**check, "net": net, "value": value if measured else None,
                                         "limit": None, "unit": "V", "design_target": target,
                                         "status": "OBSERVED" if measured else "NOT_MEASURED",
                                         **({"within_design_target": value <= target} if measured else
                                            {"missing": f"Settling measurement or target missing for {net}"})})
                    if limit is None:
                        continue
        matches = {name: value for name, value in metrics.items()
                   if fnmatch.fnmatchcase(name, check["metric"])}
        corners = [corner for corner in config.get(check.get("corner_config"), []) or [] if corner]
        if (check.get("corner_config") and check.get("match") == "all"
                and check["metric"].count("*") == 1 and check["metric"].endswith("__corner:*")):
            from timing_corner_coverage import PLANNED

            # The native STA configuration supplies the population; a corner
            # that emitted no count must still reach the original comparator.
            for corner in metrics.get(PLANNED, []):
                matches.setdefault(check["metric"].removesuffix("*") + corner, None)
        if corners:
            matches = {key: value for key, value in matches.items()
                       if any(fnmatch.fnmatchcase(key.split("__corner:")[-1], corner)
                              for corner in corners)}
        if not matches:
            matches = {check["metric"]: None}
        for name, value in matches.items():
            if name == "route__drc_errors" and "route__drc_errors_final" in metrics:
                # The router writes this key inside its loop. The count of its
                # whole-design verification after the last repair is the result.
                check = {**check, "in_loop_value": value, "value_from": "route__drc_errors_final"}
                value = metrics["route__drc_errors_final"]
            points = metrics.get(name.removesuffix("_pct") + "_points")
            if (re.fullmatch(r"coverage_(line|toggle|branch)_pct", name)
                    and type(points) is int and points == 0):
                observed.append({**check, "metric": name, "value": None, "limit": limit,
                    "status": "NOT_APPLICABLE", "points": points,
                    "reason": "A measured category with zero coverage points has no percentage floor."})
                continue
            status = "NOT_MEASURED"
            compare = COMPARE.get(check.get("operator"))
            if check.get("operator") == "covers_all":
                required = (value.get("required") if isinstance(value, dict) else None)
                if required is None:
                    required = document_value(project, check.get("required_from", {}))
                observed_set = value.get("observed") if isinstance(value, dict) else value
                if isinstance(required, list) and isinstance(observed_set, list):
                    missing = [item for item in required if item not in observed_set]
                    status, limit = ("FAIL" if missing else "PASS"), required
                    value = {"observed": observed_set, "missing": missing}
            elif (check.get("operator") == "within_declared_bounds"
                  or isinstance(limit, dict) and {"min", "max"}.intersection(limit)):
                if isinstance(limit, dict) and isinstance(value, (int, float, Decimal)) and math.isfinite(value):
                    lower, upper = limit.get("min"), limit.get("max")
                    bounds = [bound for bound in (lower, upper) if bound is not None]
                    if bounds and all(isinstance(bound, (int, float, Decimal)) and math.isfinite(bound) for bound in bounds):
                        number = decimal_number(value)
                        lower = decimal_number(lower) if lower is not None else None
                        upper = decimal_number(upper) if upper is not None else None
                        lower_ok = lower is None or (number > lower if limit.get("min_exclusive") else number >= lower)
                        upper_ok = upper is None or (number < upper if limit.get("max_exclusive") else number <= upper)
                        status = "PASS" if lower_ok and upper_ok else "FAIL"
            if (compare and isinstance(value, (int, float, Decimal))
                    and isinstance(limit, (int, float, Decimal)) and math.isfinite(value) and math.isfinite(limit)):
                number = decimal_number(value)
                if check.get("unit") != "count" or (
                        not isinstance(value, bool) and number >= 0 and number == number.to_integral_value()):
                    status = "PASS" if compare(number, decimal_number(limit)) else "FAIL"
            unavailable = value in check.get("unavailable_values", [])
            if unavailable:
                status = "NOT_MEASURED"
            # A zero is a result only when the same native run says it checked
            # something; a violation the tool did report stays a FAIL.
            population = check.get("population_metric")
            if population and status == "PASS":
                checked = metrics.get(population)
                if not (isinstance(checked, (int, float, Decimal)) and not isinstance(checked, bool)
                        and math.isfinite(checked) and checked > 0
                        and decimal_number(checked) == decimal_number(checked).to_integral_value()):
                    status, unavailable = "NOT_MEASURED", True
                    check = {**check, "unavailable_reason": check.get("population_reason")
                             or f"The native run reported no checked population ({population})."}
            observed.append({**check, "metric": name, "value": value,
                             "limit": limit, "status": status,
                             **({"missing": check["unavailable_reason"] if unavailable else
                                 check.get("missing") or f"Native value or original limit for {check['metric']}"}
                                if status == "NOT_MEASURED" else {})})
    return observed


def report_observations(row, directory, native, config, features, project):
    observations, checks = [], []
    for item in row.get("observations", []):
        if item.get("when", "always") != "otherwise" and not predicate(item.get("when", "always"), features):
            continue
        values = {key: value for key, value in native.metrics.items()
                  if any(fnmatch.fnmatchcase(key, name) or key.startswith(name + "__corner:")
                         for name in item.get("native_metrics", []))}
        for number in item.get("native_report_numbers", []):
            path = directory / number["report"]
            matches = re.findall(number["pattern"], path.read_text()) if path.is_file() else []
            if matches:
                values[number["metric"]] = float(matches[-1])
                native.metrics[number["metric"]] = values[number["metric"]]
        limit = config.get(item["limit_config"]) if item.get("limit_config") else item.get("limit")
        if limit is None:
            limit = document_value(project, item.get("declared_limit_from", {}))
        if item["metric"] == "coverage_targets" and isinstance(limit, dict):
            limit = {f"coverage_{key}_pct" if key in {"line", "toggle", "branch", "fsm_state", "fsm_transition"} else key: value
                     for key, value in limit.items()}
        if isinstance(limit, dict):
            if {"min", "max"}.intersection(limit):
                if all(limit.get(edge) is None for edge in ("min", "max")):
                    limit = None
            else:
                limit = {key: value for key, value in limit.items() if value is not None
                         and not (isinstance(value, dict) and {"min", "max"}.intersection(value)
                                  and all(value.get(edge) is None for edge in ("min", "max")))}
        names = item.get("native_metrics", [])
        missing = ([name for name in names if name not in limit]
                   if isinstance(limit, dict) and not {"min", "max"}.intersection(limit)
                   and len(names) > 1 else names if limit is None and item.get("declared_limit_from") else [])
        observations.append({**item, "values": values, "limit": limit,
                             "missing_document_targets": missing,
                             "status": "OBSERVED" if values else "NOT_MEASURED"})
        if limit is not None:
            if len(item.get("native_metrics", [])) == 1:
                checks.append({**item, "metric": item["native_metrics"][0], "limit": limit})
            elif isinstance(limit, dict) and not {"min", "max"}.intersection(limit):
                checks.extend({**item, "metric": key, "limit": bound}
                              for key, value in limit.items()
                              for bound in ((value.get("conflicting_bounds") or [value])
                                            if item["metric"] == "coverage_targets" and isinstance(value, dict)
                                            else [value]))
            else:
                checks.append({**item, "limit": limit})
    return observations, checks


def evaluate(tool: ToolResult, measurements: list) -> str:
    actual_failure = (not tool.native_steps or any(
        item.get("exit_code") and item.get("status") != "NOT_MEASURED" for item in tool.native_steps))
    if tool.ran and tool.exit_code and actual_failure:
        return "FAIL"
    if not tool.ran:
        return "NOT_MEASURED"
    if any(item.get("status") == "FAIL" for item in tool.native_steps):
        return "FAIL"
    if any(item["status"] == "FAIL" for item in measurements):
        return "FAIL"
    if any((not item["ran"] or item.get("status") == "NOT_MEASURED")
           and not (item.get("native_config_disabled") or item.get("native_no_change"))
           for item in tool.native_steps):
        return "NOT_MEASURED"
    if any(item["status"] == "NOT_MEASURED" for item in measurements):
        return "NOT_MEASURED"
    if not measurements and tool.exit_code is None and not any(
            item.get("status") == "PASS" or item.get("exit_code") == 0 for item in tool.native_steps):
        return "NOT_MEASURED"
    return "PASS"


def retained_step_result(path: Path, *, diagnostic=False) -> dict:
    """Read a prior verdict, leaving missing or damaged result files unmeasured."""
    try:
        result = read_json(path)
    except (OSError, ValueError):
        return {}
    if not isinstance(result, dict):
        return {}
    if not diagnostic and diagnostic_row(result):
        result["status"] = acceptance_status(result)
    return result


def release_dependency_verdict(project: Path, row: dict, selection=None) -> tuple[str | None, str]:
    """The release row's own declared acceptance dependencies (flow109 acceptance_deps).

    Returns FAIL when a dependency failed, else NOT_MEASURED when one is not measured or has
    no result, else None; with the dependencies' step numbers and names. A dependency outside
    ``selection`` (the route's complete selection) does not apply; without a selection every
    declared dependency applies."""
    registry = (row.get("legacy_id") or {}).get("registry")
    declared = next((item.get("acceptance_deps") or [] for item in read_json(FLOW109).get("rows", [])
                     if item.get("id") == registry), [])
    steps = read_json(TABLE)["steps"]
    by_registry = {(step.get("legacy_id") or {}).get("registry"): (index, step)
                   for index, step in enumerate(steps, 1)}
    failed, unmeasured = [], []
    for item in declared:
        if item not in by_registry:
            continue
        number, step = by_registry[item]
        if selection is not None and step["name"] not in selection:
            continue
        status = retained_step_result(project / "steps" / step["name"] / "result.json").get("status", "NOT_MEASURED")
        label = f"step {number} {step['title']} {status}"
        if status == "FAIL":
            failed.append(label)
        elif status not in {"PASS", "PASS_WITH_WAIVERS"}:
            unmeasured.append(label)
    if failed or unmeasured:
        verdict = "FAIL" if failed else "NOT_MEASURED"
        return verdict, "Declared acceptance dependencies not passed: " + "; ".join(failed + unmeasured) + "."
    return None, ""


def preverified_drc_disclosure(metrics, config) -> str:
    """The row-detail sentence for Magic.DRC's pre-verified cells, from the tool's own metrics.

    LibreLane reports how many design cells were geometry-identical to the reference GDS
    (MAGIC_DRC_PREVERIFIED_GDS), how many same-named cells differed and were checked in full,
    and how many markers inside the identical cells Magic did not report. Empty without them."""
    metrics = metrics or {}
    identical = metrics.get("magic__drc_preverified_cell__count")
    if type(identical) is not int:
        return ""
    differing = metrics.get("magic__drc_preverified_mismatch__count")
    suppressed = metrics.get("magic__drc_preverified_suppressed__count")
    references = (config or {}).get("MAGIC_DRC_PREVERIFIED_GDS") or []
    if isinstance(references, (str, Path)):
        references = [references]
    names = ", ".join(Path(str(path)).name for path in references) or "the pre-verified reference GDS"
    differing_text = f"{differing} differing cells checked in full" if type(differing) is int else "differing cells checked in full"
    suppressed_text = (f"{suppressed} markers inside them are not reported" if type(suppressed) is int
                       else "markers inside them are not reported")
    return (f"Magic.DRC read {identical} cells as pre-verified (geometry-identical to {names}; {differing_text}); "
            f"{suppressed_text} (foundry signoff, owner ruling 2026-11-15/16).")


# Rows whose numbers come from the OpenRCX extraction of the routed DEF (directly or through its SDF).
FILL_BLIND_EXTRACTION_ROWS = {"final_geometry_rc_and_pex", "final_electrical_analysis",
                              "final_sdf_gate_level_replay", "final_test_pattern_replay"}


def fill_extraction_disclosure(row_name, state, tool=None) -> str:
    """The row-detail sentence saying the extraction behind this row has no dummy metal fill.

    metal_density_fill writes its fill into the GDS view only; OpenRCX reads the routed DEF. The
    sentence appears only when the State's GDS is the layout metal_density_fill wrote, i.e. when
    fill was actually added for this profile, and not on the analog adapter, which extracts its own
    layout. Empty otherwise."""
    if row_name not in FILL_BLIND_EXTRACTION_ROWS or state is None or (tool or {}).get("adapter") == "analog":
        return ""
    try:
        gds = state.get("gds")
    except (AttributeError, KeyError, TypeError):
        return ""
    if not gds or "metal_density_fill" not in Path(str(gds)).parts:
        return ""
    return ("Extraction basis: the parasitics behind this row were extracted from the routed DEF, "
            "without the dummy metal fill that metal_density_fill added to the GDS.")


def profile_checks(row: dict, tool: dict, features: dict) -> list[dict]:
    """The row's checks for the tool profile that runs.

    A check marked ``"when": "otherwise"`` belongs to the row's ``otherwise``
    profile. When another profile runs and none of the row's remaining checks
    applies to this design, the profile would be judged on its native exit
    codes alone; it keeps the row's ``otherwise`` checks instead, so a metric
    it does not produce leaves the row NOT_MEASURED rather than PASS. A row
    whose checks the table gates off for this design (their own ``when``)
    still has none."""
    selected = tool.get("selected_profile", "otherwise")
    checks = [check for check in row["checks"] if check.get("when") != "otherwise" or selected == "otherwise"]
    if selected == "otherwise" or len(checks) == len(row["checks"]):
        return checks

    def applies(check):
        try:
            return predicate(check.get("when", "always"), features)
        except KeyError:
            return True
    if any(applies(check) for check in checks):
        return checks
    return list(row["checks"])


def finish_step(project, row, tool, native, config, features, *, elapsed,
                preparation=None,
                previous=None, workload_result=None, selection=None, diagnostic=False, state=None):
    finishing = time.perf_counter()
    directory = project / "steps" / row["name"]
    kind = tool["kind"]
    previous = previous or {}
    preparation = preparation or ToolResult()
    row_ran = native.ran
    if preparation.native_steps:
        native.ran = native.ran or preparation.ran
        native.tool_seconds += preparation.tool_seconds
        native.native_steps = preparation.native_steps + native.native_steps
        native.reports.extend(preparation.reports)
        if preparation.exit_code:
            native.exit_code = preparation.exit_code
    reader_observations = []
    import flow_fill_bound

    def run_report_readers(folder, readers):
        """Each report reader of the row on one native folder (the row's own, or its fill arm's)."""
        for reader in readers:
            module, function = reader["reader"].rsplit(".", 1)
            source = folder / reader["native_step"].lower().replace(".", "_")
            try:
                options = {}
                if reader["reader"] == "flow_native_timing.read_sta_reports":
                    options["chip_ports"] = (features.get("ic", True) and not features.get("fixed_pinout_wrapper")
                                             and not features.get("core_only_die"))
                report = getattr(importlib.import_module(module), function)(
                    source, read_json(source / "config.json") or config, project=project, **options)
            except Stalled as exc:
                stalled = stalled_result(exc)
                report = {"detail": stalled.detail, "native_steps": stalled.native_steps}
            yield reader["reader"], report

    independent_reader_metrics = set()
    for name, report in run_report_readers(directory, tool.get("report_readers", [])):
        native.metrics.update(report.get("metrics", {}))
        if name in flow_fill_bound.PARASITIC_INDEPENDENT_READERS:
            independent_reader_metrics.update(report.get("metrics", {}))
        native.reports.extend(report.get("reports", []))
        native.detail += " " + report.get("detail", "")
        reader_observations.extend(report.get("observations", []))
        native.tool_seconds += report.get("tool_seconds", 0)
        native.native_steps.extend(report.get("native_steps", []))
    if row["name"] == flow_fill_bound.TIMING_ROW and flow_fill_bound.arm_ran(native.native_steps):
        # The fill arm runs the timing row's readers too (every test-mode scene, every corner) from its own
        # native folder, through the same reader calls; readers whose numbers do not depend on parasitics
        # are judged once. (The extraction row's field-solver correlation observes the extractor, not this
        # layout's timing.)
        arm_readers = [reader for reader in tool.get("report_readers", [])
                       if reader["reader"] not in flow_fill_bound.PARASITIC_INDEPENDENT_READERS]
        for _, report in run_report_readers(directory / flow_fill_bound.ARM_DIRECTORY, arm_readers):
            flow_fill_bound.merge_report(native, report, reader_observations)
    checks = profile_checks(row, tool, features)
    workload_power = row["name"] == "functional_activity_and_external_loads"
    candidate_power = row["name"] == "candidate_power_analysis"
    if workload_power and evaluate(native, []) != "PASS":
        power_readers = []
    else:
        power_readers = tool.get("check_readers", [])
    for reader in power_readers:
        module, function = reader.rsplit(".", 1)
        for check in getattr(importlib.import_module(module), function)(project, config=config, metrics=native.metrics):
            if workload_power and not any(fnmatch.fnmatchcase(key, check["metric"]) for key in native.metrics):
                continue
            if check.get("applicable") is False:
                reader_observations.append({**check, "status": "NOT_APPLICABLE"})
                continue
            if workload_power:
                check = {**check, "power_basis": "workload"}
            if candidate_power and reader in {"flow_config.declared_power_checks", "flow_power.declared_checks"}:
                check = {**check, "power_basis": "vectorless"}
            checks.append(check)
    if candidate_power and any(check.get("power_basis") == "vectorless" for check in checks):
        native.detail = (native.detail + " Power basis: vectorless.").strip()
    from signoff_inputs import missing_declaration_checks
    declaration_checks, declarations = missing_declaration_checks(
        project, row["name"], "ic" if features.get("ic") else "ip" if features.get("hard_ip") else None)
    checks.extend(declaration_checks)
    reader_observations.extend(declarations)
    if row["name"] == "small_delay_defect_atpg":
        from sdd_report import read_observations

        native.metrics.update(read_observations(native.reports, project=project))
    observations, declared_checks = report_observations(row, directory, native, config, features, project)
    observations.extend(reader_observations)
    if kind == "aggregate":
        from signoff_waivers import COUNTS
        observations.extend({"metric": key, "value": native.metrics.get(key), "limit": None,
                             "status": "OBSERVED" if key in native.metrics else "NOT_MEASURED"}
                            for key in COUNTS)
    checks.extend(declared_checks)
    if "Checker.SetupViolations" in tool.get("steps", []):
        from flow_native_adapters import declared_electrical_checks
        checks = [*checks, *declared_electrical_checks(project)]
    if flow_fill_bound.arm_ran(native.native_steps):
        plain = {key: value for key, value in native.metrics.items()
                 if not key.startswith(flow_fill_bound.METRIC_PREFIX)}
        observed = measure(checks, plain, config, features, project)
        repeated = flow_fill_bound.arm_checks(observed, plain, independent_reader_metrics)
        observed = [*observed, *measure(repeated, native.metrics, config, features, project)]
    else:
        observed = measure(checks, native.metrics, config, features, project)
    if candidate_power and workload_result and workload_result["status"] in {"PASS", "FAIL"}:
        workload_checks = [item for item in workload_result["metrics"]
                           if item.get("power_basis") == "workload" and item["status"] in {"PASS", "FAIL"}]
        for check in observed:
            if check.get("power_basis") != "vectorless" or check["status"] not in {"PASS", "FAIL"}:
                continue
            if not any(all(item.get(key) == check.get(key)
                           for key in ("metric", "limit", "operator", "unit"))
                       and all(item["source"].get(key) == check["source"].get(key)
                               for key in ("file", "line", "field"))
                       for item in workload_checks):
                continue
            reason = "Step 77 judged the same declared limit for this corner using workload power."
            if check["status"] == "FAIL":
                native.detail += (f" Vectorless observation {check['metric']} = {check['value']} "
                                  f"{check['unit']} is outside the declared limit {check['limit']}. {reason}")
            check.update(status="OBSERVED", reason=reason)
    # Declared analog nominal values without a tolerance are measurements,
    # not missing measurements and not acceptance limits.
    observations.extend(item for item in observed if item["status"] == "OBSERVED")
    observed = [item for item in observed if item["status"] != "OBSERVED"]
    if features.get("ic") and any(
            item.get("name", "").startswith("OpenROAD.STA") for item in native.native_steps):
        from sdc_environment import _design_input_transition
        if _design_input_transition(project) is None:
            reason = "Pad-input timing NOT_MEASURED: no external edge declared in design/package documents."
            native.detail += " " + reason
            observations.append({"metric": "pad_input_timing", "status": "NOT_MEASURED", "reason": reason})
    if row["name"] == "final_perc_esd_and_latch_up" and features.get("parent_checks_pad_esd"):
        provider = read_json(project / "input/submission_template/provider_target.json")
        native.detail += (f" Pad ESD topology is the responsibility of the {provider.get('provider')} "
                          "parent assembly. Local ESD topology was not measured.")
    disclosure = preverified_drc_disclosure(native.metrics, config)
    if disclosure and disclosure not in native.detail:
        native.detail = (native.detail + " " + disclosure).strip()
    fill_disclosure = (flow_fill_bound.SENTENCE if flow_fill_bound.arm_measured(native.native_steps)
                       else fill_extraction_disclosure(row["name"], state, tool))
    if fill_disclosure and fill_disclosure not in native.detail:
        native.detail = (native.detail + " " + fill_disclosure).strip()
    elapsed += time.perf_counter() - finishing
    status = evaluate(native, observed)
    if status == "PASS" and not row_ran:
        status = "NOT_MEASURED"
    own = [item for item in observed if not item["metric"].startswith("signoff_input:")]
    if (kind == "native_report" and not own
            and (not preparation.native_steps or evaluate(preparation, []) == "PASS")):
        # A reused producer verdict stands; a missing signoff declaration only
        # keeps a reused PASS from being reported as PASS.
        status = previous.get("status", "NOT_MEASURED")
        if status == "PASS":
            reports = previous.get("reports", [])
            if not previous.get("tool_ran") or not reports or any(
                    not isinstance(path, str) or not (project / path).exists() for path in reports):
                status = "NOT_MEASURED"
                native.detail += " The producer's native output is missing."
            elif observed:
                status = "NOT_MEASURED"
            elif tool["from"] == "analog_characterized_views":
                from analog_native_flow import missing_characterized_views

                if missing_characterized_views(project, reports, require_blocks=features.get("analog_physical")):
                    status = "NOT_MEASURED"
                    native.detail += " The analog block declaration or a retained macro view is missing or empty."
    stopped = memory_budget_stop()
    if stopped and status != "PASS":
        # A tool the kernel killed at our memory limit measured nothing.
        status = "NOT_MEASURED"
        native.detail = (native.detail + " " + stopped).strip()
    if status == "NOT_MEASURED":
        # A row that is not measured says why: each unmeasured check's own reason.
        reasons = [item["missing"] for item in observed
                   if item.get("status") == "NOT_MEASURED" and item.get("missing")]
        native.detail = " ".join([native.detail.strip(), *(reason for reason in dict.fromkeys(reasons)
                                                           if reason not in native.detail)]).strip()
    def missing_targets(value):
        if isinstance(value, dict):
            yield from value.get("missing_document_targets", [])
            for key, child in value.items():
                if key != "missing_document_targets":
                    yield from missing_targets(child)
        elif isinstance(value, list):
            for child in value:
                yield from missing_targets(child)
    from flow_ppa_record import row_record
    result = {"name": row["name"], "title": row["title"], "status": status,
              "produced_by": row_record(),
              "tool_ran": native.ran,
              "tool_exit_code": native.exit_code, "metrics": observed,
              "native_metrics": native.metrics, "native_steps": native.native_steps,
              "observations": observations,
              "missing_document_targets": sorted(set(missing_targets([observations, native.metrics]))),
              "reports": native.reports, "detail": native.detail,
              "tool_seconds": native.tool_seconds,
              "program_seconds": max(0, elapsed - native.tool_seconds),
              "ai_seconds": None,
              "ai_review": "PENDING",
              "review_skills": review_skills(row["name"]),
              "wall_seconds": elapsed,
              "tool_kind": kind,
              **({"power_netlist_sha256": native.power_netlist_sha256,
                  "power_netlist_provenance": "The engine assumes a native step's inputs are not modified "
                                              "by anything else while the step runs."}
                 if native.power_netlist_sha256 else {}),
              **({"reused_from": tool.get("from", "selected prior results")}
                 if kind in {"native_report", "aggregate"} else {})}
    if not native.ran:
        result.update(ai_seconds=0.0, ai_review="NO_NATIVE_RESULT")
    elif kind == "native_report":
        result.update(ai_seconds=0.0, ai_review="REUSES_PRODUCER_REVIEW", review_from=tool["from"])
    if row["name"] == "final_physical_verification":
        from signoff_waivers import aggregate, accepted_drc_waivers
        try:
            waiver_path, waiver = aggregate(project, config, destination=directory / "waiver_match.json")
            result["reports"].append(str(waiver_path))
            result["native_result"] = {"status": status, "metrics": observed,
                                       "native_steps": native.native_steps, "tool_exit_code": native.exit_code}
            approved = accepted_drc_waivers(result, waiver)
            if approved:
                result.update(status="PASS_WITH_WAIVERS", waived_findings=waiver["waived_findings"],
                              approved_waivers=approved)
        except (ImportError, OSError, RuntimeError, ValueError, TypeError, KeyError) as exc:
            result["observations"].append({"metric": "waiver_match", "status": "NOT_MEASURED", "reason": str(exc)})
    if kind == "aggregate" and status == "PASS" and native.metrics.get("waived_findings"):
        result.update(status="PASS_WITH_WAIVERS", waived_findings=native.metrics["waived_findings"],
                      approved_waivers=native.metrics.get("approved_waivers", []),
                      native_result={"status": status, "metrics": observed,
                                     "native_steps": native.native_steps, "tool_exit_code": native.exit_code})
    if not diagnostic and row["name"] == "design_release" and result["status"] != "FAIL":
        verdict, reason = release_dependency_verdict(project, row, selection)
        if verdict:
            result.update(status=verdict, detail=(result["detail"] + " " + reason).strip())
    if not diagnostic and row["name"] == "design_release" and tool.get("destination"):
        from signoff_waivers import release_record
        destination = project / tool["destination"]
        gds = destination / (config.get("DESIGN_NAME", "") + ".gds")
        try:
            release_record(project, destination, config, gds, current=result)
            result["reports"].extend(str(destination / name) for name in
                                     ("signoff_record.json", "manual_rule_review.json"))
        except (OSError, ValueError, TypeError, KeyError) as exc:
            result["observations"].append({"metric": "signoff_record", "status": "NOT_MEASURED", "reason": str(exc)})
    return result


_MEMORY_KILLS_SEEN = None


def memory_budget_stop() -> str:
    """Words for the processes killed at this container's memory limit since the last row."""
    global _MEMORY_KILLS_SEEN
    from flow_ppa_spool import memory_kills, memory_limit
    kills, seen = memory_kills(), _MEMORY_KILLS_SEEN
    _MEMORY_KILLS_SEEN = kills
    if not kills or kills == seen:
        return ""
    limit = memory_limit()
    size = f"{limit / 2**30:.1f} GiB" if limit else "unreadable size"
    return (f"Not measured: {kills - (seen or 0)} process(es) were stopped by our budget, the container "
            f"memory limit of {size} (the --memory of whatever started this container: "
            "programs/flow_ppa_spool.py for a spooled trial, programs/_docker_memory.py for the "
            "standing EDA container, otherwise the job's own launch script). "
            "This is not a verdict on the design.")


def keep_author_failure(directory: Path) -> None:
    if read_json(directory / "result.json").get("status") != "FAIL":
        return
    history = directory / "author_history"
    history.mkdir(exist_ok=True)
    destination = history / f"{len(list(history.iterdir())) + 1:06d}"
    destination.mkdir()
    for source in directory.iterdir():
        if source.is_file():
            shutil.copyfile(source, destination / source.name)


def read_known_fails(path):
    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"Duplicate known-fail registry key {key!r}.")
            result[key] = value
        return result

    return json.loads(path.read_text(), object_pairs_hook=unique_object) or {}


def diagnostic_project(project):
    # A sibling stays outside formal tools' recursive project searches.
    root = project.parent / ".flow-diagnostics"
    root.mkdir(parents=True, exist_ok=True)
    if root.is_symlink():
        raise ValueError("The diagnostic run directory must not be a symbolic link.")
    # This is a project results directory. The execution scratch is removed on exit.
    destination = root / f"{project.name}-{uuid4().hex}"
    destination.mkdir(mode=0o700)
    # Copy design inputs and authored seeds. Native outputs, State, and cached
    # reports from the source project cannot seed this run.
    for name in ("input", "input_doc", "docs", "doc", "rtl", "waivers.json",
                 "rig_topology.json", "phase1/generated_docs", "phase2/stage1/rtl",
                 "phase2/stage1/ai_backup_author.json", "declaration.json",
                 "plugin_output/declaration.json", "plugin_output/declaration.provenance.json"):
        source, target = project / name, destination / name
        if source.is_dir():
            shutil.copytree(source, target)
        elif source.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
    # The professional producer keeps its authored model beside generated outputs.
    for source in project.glob("phase2/stage1/sim_professional/*/expert_reference_tb.py"):
        if source.is_file() and source.resolve().is_relative_to(project):
            target = destination / source.relative_to(project)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
    return destination


def known_fail_registry(registry, table):
    if registry is None:
        return {}
    names = {row["name"] for row in table["steps"]}
    if not isinstance(registry, dict) or not registry:
        raise ValueError("Known fails must map step names to ticket and reason_code.")
    for name, entry in registry.items():
        if (name not in names or not isinstance(entry, dict)
                or any(not isinstance(entry.get(key), str) or not entry[key].strip()
                       for key in ("ticket", "reason_code"))):
            raise ValueError(f"Invalid known-fail registration for {name!r}.")
    return registry


def measured_failure(result):
    native_steps = [item for item in result["native_steps"]
                    if not (item.get("native_config_disabled") or item.get("native_no_change"))]
    return (result["status"] == "FAIL" and result["tool_ran"]
            and (result["tool_exit_code"] is None or result["tool_exit_code"] >= 0)
            and not any(item.get("status") == "NOT_MEASURED" or item.get("ran") is False
                        for item in [*result["metrics"], *native_steps])
            and (any(item["status"] == "FAIL" for item in result["metrics"])
                 or any(item.get("status") == "FAIL" and item.get("exit_code") in (0, None)
                        for item in native_steps)))


def run(project: Path | str, *, table: dict | None = None, route: dict | None = None,
        from_name: str | None = None, to_name: str | None = None,
        pdk: str | None = None, keep_temp: bool = False, known_fails: dict | None = None) -> dict:
    if diagnostic_path(project):
        raise ValueError("Start from the design project, outside the diagnostic run directory.")
    project = Path(project).resolve()
    registered = {}
    if known_fails is not None:
        table = table or read_json(TABLE)
        registered = known_fail_registry(known_fails, table)
        if from_name or to_name:
            raise ValueError("Known-fail diagnostics require the complete Router-selected run.")
        route = route or select_route(project)
        project = diagnostic_project(project)
        print(f"Diagnostic project: {project}", flush=True)
    import _runner_lock
    # One driver per project for the whole run (#498/#588): every public entry
    # reaches this function, so the lock lives here once. A child process of the
    # holder re-enters through the token; a nested call in this process reuses it.
    held = _runner_lock._HELD
    lock = None
    if held is None or Path(held.project).resolve() != project:
        lock = _runner_lock.acquire_or_reenter(project, "flow_engine")
        if lock is None:
            raise ConcurrentRunRefused(f"CONCURRENT_RUN_REFUSED: {project} is driven by another live run")
    token = os.environ.get(_runner_lock.REENTRANCY_ENV)
    if isinstance(lock, _runner_lock.RunnerLock):
        os.environ[_runner_lock.REENTRANCY_ENV] = _runner_lock._token_for(project, os.getpid())
    try:
        with vibeic_temp.execution("flow", project.name, keep=keep_temp,
                                   destination=project / "reports/native") as work:
            unchanged = set()
            try:
                result = _run(project, table=table, route=route,
                              from_name=from_name, to_name=to_name, pdk=pdk, registered=registered)
                unchanged = {row["name"] for row in result["steps"] if row_reports_unchanged(project, row)}
            finally:
                if work.publish() is not None:
                    vibeic_temp.relocate_project(project, work.mapping)
            result = vibeic_temp.relocate(result, work.mapping)
            if work.mapping and unchanged:
                rebind_published_reports(project, result, unchanged)
            return result
    finally:
        if lock is not None:
            lock.release()
        if token is None:
            os.environ.pop(_runner_lock.REENTRANCY_ENV, None)
        else:
            os.environ[_runner_lock.REENTRANCY_ENV] = token


def run_folders():
    """This execution's own folders, which it publishes under reports/native when it ends."""
    return vibeic_temp.current_run().resolve(), vibeic_temp.scratch().resolve()


def row_reports_unchanged(project, row):
    """True when every report the row bound still has the bytes the row measured."""
    try:
        return bound_files(project, row["reports"], run_folders()) == row["gate_evidence"]["reports"]
    except (KeyError, OSError, ValueError):
        return False


def rebind_published_reports(project, result, names):
    """Name the published copies: publication moves the files and rewrites the run folder's path in them."""
    for row in result["steps"]:
        if row["name"] in names:
            try:
                row["gate_evidence"]["reports"] = bound_files(project, row["reports"])
            except (OSError, ValueError):
                row.pop("gate_evidence")  # a report was not published
            write_json(project / "steps" / row["name"] / "result.json", row)
    write_json(project / "reports/flow_engine.json", result)


class ConcurrentRunRefused(RuntimeError):
    """A second run on a project another live run is driving."""


def _run(project: Path | str, *, table: dict | None = None, route: dict | None = None,
        from_name: str | None = None, to_name: str | None = None,
        pdk: str | None = None, registered: dict | None = None) -> dict:
    project = Path(project).resolve()
    memory_budget_stop()  # kills before this run belong to no row of it
    table = table or read_json(TABLE)
    route = route or select_route(project)
    if route["delivery_target"] in {"gds", "shippable_gds", "foundry_handoff", "ip_hardmacro"}:
        import _tapeout_declaration as declaration
        from _submission_template import DESIGN_ANSWERS_REL
        source = project / DESIGN_ANSWERS_REL
        # A bounded run can inherit just the declaration. Leave fresh document intake unchanged.
        initial = table["steps"][0]
        if not source.is_file() and (from_name or to_name or
                str(route["entry_step"]) not in (initial["name"], *aliases(initial))):
            source = project / declaration.DECLARATION_REL
        declared = declaration.answer(read_json(source), "deliverable")
        requested = "HARDMACRO" if route["delivery_target"] == "ip_hardmacro" else "DIE"
        if declared in declaration.DELIVERABLES and declared != requested:
            raise ValueError(f"Requested {requested} conflicts with owner deliverable {declared}.")
    diagnostic = bool(registered)
    encountered, attempts = {}, {}
    from flow_engine_frontend import OwnerSession
    owner_route = route
    if from_name and route.get("input_contract") == "original":
        requested = next(row for row in table["steps"] if row["name"] == from_name)
        mapped = requested.get("legacy_id", {})
        if isinstance(mapped, dict) and mapped.get("native"):
            owner_route = {**route, "entry_step": mapped["native"][0]}
    owner_session = OwnerSession(project, owner_route, force=True, table=table)
    prepared = {}
    entry_rows = [row for row in table["steps"]
                  if str(route["entry_step"]) in [row["name"], *aliases(row)]]
    if len(entry_rows) == 1:
        entry = entry_rows[0]
        tool = entry["tool"]
        if (from_name in (None, entry["name"]) and tool.get("function") == "doc_extract"
                and tool.get("program") == "phase1_one_shot_runner.py"):
            before = time.perf_counter()
            directory = project / "steps" / entry["name"]
            prepared[entry["name"]] = (ToolResult(**owner_session.result(directory, "phase1")),
                                        time.perf_counter() - before)
    feature_sources, implementation_decisions = {}, {}
    features = design_features(project, route, table, pdk=pdk, sources=feature_sources,
                               decisions=implementation_decisions)
    l20 = read_json(project / "phase1/generated_docs/L20_DFT_SCAN_TOPOLOGY.json")
    dft_intent = l20.get("fields", l20)
    from signoff_inputs import answered_dft_intent
    dft_pending = (dft_intent.get("dft_intent_status") == "UNDETERMINED"
                   and not (route["delivery_target"] in {"gds", "shippable_gds", "foundry_handoff", "ip_hardmacro"}
                            and answered_dft_intent(project)))
    dft_reason = dft_intent.get("dft_intent_reason", "DFT intent requires Phase 1 expert reading.")
    dft_reason += " Answer signoff input dft_intent to decide it."
    for record in dft_intent.get("dft_intent_evidence", []):
        citation = record.get("source", {})
        dft_reason += f" {citation.get('document', '')}:{citation.get('row_line', '')}: {record.get('literal', '')}"
    selected = select_steps(table, route, features, from_name, to_name)
    complete_selection = select_steps(table, route, features, None, None)
    chain = NativeChain(project, route, pdk=pdk)
    chain.fixed_pinout_template = features.get("fixed_pinout_template")
    chain.core_only_die = features["core_only_die"]
    if error := features.get("fixed_pinout_template_error"):
        chain.initialization_error = ValueError(error)
    positions = {row["name"]: i + 1 for i, row in enumerate(table["steps"])}
    results: dict[str, dict] = {}
    step_root = project / "steps"
    step_root.mkdir(parents=True, exist_ok=True)
    restore_directory = None
    first = positions[from_name] if from_name else 1
    last = positions[to_name] if from_name and to_name else len(table["steps"])
    if from_name:
        for row in reversed(table["steps"][:first - 1]):
            directory = step_root / row["name"]
            if not (directory / "state_out.json").is_file() or not predicate(row["when"], features):
                continue
            # A native step writes State before the engine publishes its result.
            # Resuming from an interrupted producer would consume an unadopted State.
            try:
                producer = read_json(directory / "result.json")
            except (OSError, ValueError):
                producer = None
            if (not isinstance(producer, dict) or producer.get("name") != row["name"]
                    or not isinstance(producer.get("status"), str)):
                raise ValueError(f"Cannot resume from {from_name}: {directory} has no published producer result.")
            restore_directory = directory
            chain.resumes_built_layout = (positions[row["name"]]
                                          >= positions.get("die_floorplan_and_macros", len(positions) + 1))
            break
    for row in table["steps"][first - 1:last]:
        if row["tool"].get("function") == "step_rtl_gen":
            keep_author_failure(step_root / row["name"])
        for name in ("result.json", "state_out.json"):
            (step_root / row["name"] / name).unlink(missing_ok=True)
    tools = {row["name"]: route_tool(row["tool"], features, route) for row in selected}
    selected_names = set(tools)
    from gls_synchronizer_convention import CDC_ROW, qualified_first_stages
    if (positions.get(CDC_ROW, first) < first
            and any(tool.get("adapter") == "gls" for tool in tools.values())
            and any(row["name"] == CDC_ROW for row in complete_selection)):
        retained_cdc = qualified_first_stages(project)
        if ((retained_cdc["records"] and retained_cdc.get("legacy_functional_mode"))
                or retained_cdc.get("report_missing")):
            # Replay the producer from its own input. The requested GLS window
            # still restores its original State and uses the normal binder.
            # A retained PASS whose cdc.json is gone (a State taken while its
            # run was still going, so the file only lived in that run's
            # temporary folder) would otherwise silently withdraw the
            # first-stage synchroniser convention and fail GLS on setup checks
            # of flops it relieves in a whole run.
            run(project, table=table, route=route, from_name=CDC_ROW, to_name=CDC_ROW, pdk=pdk)
    replayed_aggregates = [row for row in complete_selection if from_name and to_name
        and positions[row["name"]] > positions[to_name]
        and choose_tool(row["tool"], features)["kind"] == "aggregate"
        and (step_root / row["name"] / "result.json").is_file()]
    deferred, summary = [], {}
    activity_name = "functional_activity_and_external_loads"
    routed_activity = next((choose_tool(row["tool"], features) for row in complete_selection
                            if row["name"] == "post_route_timing_repair"), None)

    def write_summary():
        nonlocal summary
        rows = [attempts[name][0] if name in attempts else read_json(step_root / name / "result.json")
                for name in sorted(results.keys() | attempts.keys(), key=positions.get)]
        summary = {"route": route, "features": features, "feature_sources": feature_sources,
                   **({"evidence_class": "diagnostic", "diagnostic_project": str(project),
                       "known_fail_attempts": attempts} if diagnostic else {}),
                   "implementation_decisions": implementation_decisions,
                   "selected": len(selected), "selected_names": [row["name"] for row in selected],
                   "not_selected": [{"name": row["name"], "condition": row["when"],
                       "features": {node.id: features[node.id] for node in ast.walk(ast.parse(row["when"], mode="eval")) if isinstance(node, ast.Name)},
                       "feature_sources": {node.id: feature_sources[node.id] for node in ast.walk(ast.parse(row["when"], mode="eval")) if isinstance(node, ast.Name)},
                       "reason": row.get("applicability_reason"),
                       **({"status": "NOT_APPLICABLE", "reason": row["not_applicable_reason"]}
                          if row.get("not_applicable_reason") and not predicate(row["when"], features) else {})}
                       for row in table["steps"] if row["name"] not in selected_names],
                   "run": len(rows), "steps": rows,
                   "missing_document_targets": {row["name"]: row["missing_document_targets"]
                       for row in rows if row.get("missing_document_targets")},
                   **{key: sum(item["status"] == value for item in rows)
                      for key, value in (("pass", "PASS"), ("pass_with_waivers", "PASS_WITH_WAIVERS"),
                                         ("fail", "FAIL"), ("not_measured", "NOT_MEASURED"))},
                   }
        summary.update(timing_summary(summary))
        summary["evidence_summary"] = evidence_summary(summary, table)
        summary["milestone_readiness"] = milestone_readiness(summary, table, predicate)
        write_json(project / "reports/flow_engine.json", summary)
        return summary

    def publish(context, native):
        row, tool = context["row"], context["tool"]
        workload_result = None
        if row["name"] == "candidate_power_analysis":
            activity = results.get(activity_name, {})
            current_digest = power_netlist_sha256(project, chain.state) if activity else None
            if current_digest and current_digest == activity.get("power_netlist_sha256") == native.power_netlist_sha256:
                workload_result = activity
        result = finish_step(project, row, tool, native, context["config"], features,
            elapsed=context["elapsed"], preparation=context["preparation"],
            previous=context.get("previous"), workload_result=workload_result,
            diagnostic=diagnostic, selection={item["name"] for item in complete_selection},
            state=chain.state)
        status = result["status"]
        registered_failure = False
        if diagnostic:
            result["evidence_class"] = "diagnostic"
            result["upstream_known_fails"] = [entry for name, entry in encountered.items()
                                               if positions[name] < positions[row["name"]]]
            result.setdefault("native_result", {"status": status})
            name = row["name"]
            registered_failure = name in registered and measured_failure(result)
            if registered_failure:
                result["known_fail"] = encountered.setdefault(name, {
                    "step": name, "ticket": registered[name]["ticket"],
                    "reason_code": registered[name]["reason_code"],
                })
                attempts.setdefault(name, [])
            result["status"] = acceptance_status(result)
        else:
            try:
                current_rtl = rtl_inputs(project)
                measured_rtl = context["rtl_inputs"]
                if tool.get("function") == "step_rtl_gen":
                    measured_rtl = current_rtl  # This row produces, not measures, RTL.
                inherited = {}
                if tool["kind"] == "native_report" and context.get("previous"):
                    prior = context["previous"].get("gate_evidence", {})
                    measured_rtl = prior.get("rtl")
                    inherited = prior.get("reports", {})
                artifacts = bound_files(project, result["reports"], run_folders())
                if (measured_rtl is not None and measured_rtl == current_rtl
                        and all(artifacts.get(path) == digest for path, digest in inherited.items())
                        and (native.measured_inputs is None or all(
                            current_rtl.get(path) == digest
                            for path, digest in native.measured_inputs.items()))
                        and (native.measured_reports is None or all(
                            artifacts.get(path) == digest
                            for path, digest in native.measured_reports.items()))):
                    result["gate_evidence"] = {"rtl": measured_rtl, "reports": artifacts,
                                               "tool_inputs": native.measured_inputs}
            except (OSError, ValueError, TypeError):
                pass  # Keep the native result; no unbound row can authorize export.
        result_path = step_root / row["name"] / "result.json"
        write_json(result_path, result)
        if row["name"] in attempts:
            attempts[row["name"]].append(read_json(result_path))
        if row["name"] in selected_names:
            results[row["name"]] = result
        waived = f" ({result['waived_findings']} waived findings)" if result['status'] == 'PASS_WITH_WAIVERS' else ''
        label = f"DIAGNOSTIC {status}" if diagnostic else result["status"]
        print(f"第 {positions[row['name']]} 步 {row['title']}: {label}{waived}", flush=True)
        write_summary()
        return status, registered_failure

    def previous_result(tool):
        if tool["from"] == "clock_tree_synthesis" and tool["from"] not in results:
            # Clock planning precedes CTS. A bounded window ending before CTS
            # has no clock tree of its own, even if a previous run left one.
            return {}
        item = retained_step_result(step_root / tool["from"] / "result.json")
        # A fixed wrapper floorplan never places the harness pads, even in this run.
        if (tool["from"] == "die_floorplan_and_macros" and item.get("status") == "PASS"
                and (features["fixed_pinout_wrapper"] or features["core_only_die"]
                     or features.get("fixed_pinout_template_error"))):
            return {}
        # A hard macro also publishes a floorplan, but it never placed the die pads.
        if (tool["from"] == "die_floorplan_and_macros" and tool["from"] not in results
                and features["ic"] and features["digital_physical"] and item.get("status") == "PASS"
                and not any(isinstance(call, dict) and call.get("name") == "OpenROAD.PadRing"
                            and call.get("ran") is True and call.get("status") == "PASS"
                            for call in item.get("native_steps") or [])):
            return {}
        if diagnostic and tool["from"] in results:
            return {**item, "status": item["native_result"]["status"]}
        return item

    def reused_report(tool, previous):
        return ToolResult(bool(previous.get("tool_ran")), None, previous.get("native_metrics", {}),
                          previous.get("reports", []), detail=f"Native reports from {tool['from']}",
                          power_netlist_sha256=previous.get("power_netlist_sha256"))

    def ready_reports():
        while True:
            ready = [context for context in deferred if
                     (context["tool"]["kind"] == "native_report" and
                      (context["tool"]["from"] not in selected_names or context["tool"]["from"] in results))
                     or (context["tool"]["kind"] == "aggregate" and all(
                         item["name"] in results for item in selected
                         if positions[item["name"]] < positions[context["row"]["name"]]))]
            if not ready:
                return
            for context in ready:
                deferred.remove(context)
                beginning = time.perf_counter()
                row, tool = context["row"], context["tool"]
                if tool["kind"] == "native_report":
                    context["previous"] = previous_result(tool)
                    native = reused_report(tool, context["previous"])
                else:
                    earlier = [item for item in complete_selection
                               if positions[item["name"]] < positions[row["name"]]]
                    previous = {item["name"]: retained_step_result(
                                    step_root / item["name"] / "result.json",
                                    diagnostic=diagnostic and item["name"] in results)
                                for item in earlier}
                    statuses = {name: (item.get("native_result", {}).get("status", "NOT_MEASURED")
                                       if item.get("status") == "PASS_WITH_WAIVERS" or diagnostic and name in results
                                       else item.get("status", "NOT_MEASURED"))
                                for name, item in previous.items()}
                    path = step_root / row["name"] / "aggregate.json"
                    native = ToolResult(True, 0, {"non_passing_steps": sum(value not in {"PASS", "PASS_WITH_WAIVERS"}
                                                                         for value in statuses.values())}, [str(path)])
                    if tool["kind"] == "aggregate":
                        from signoff_waivers import aggregate, accepted_drc_waivers, COUNTS
                        try:
                            waiver_path, waiver = aggregate(project, chain.config,
                                destination=step_root / row["name"] / "waiver_match.json")
                            native.reports.append(str(waiver_path))
                            if waiver["status"] == "OBSERVED":
                                native.metrics.update({key: waiver[key] for key in COUNTS})
                            with_waivers = []
                            for name, item in previous.items():
                                if item.get("status") != "PASS_WITH_WAIVERS":
                                    continue
                                current = {**item, "status": statuses[name]}
                                approved = accepted_drc_waivers(current, waiver)
                                if approved:
                                    statuses[name] = "PASS_WITH_WAIVERS"
                                    with_waivers.append({"waived_findings": waiver["waived_findings"],
                                                         "approved_waivers": approved})
                            native.metrics["waived_findings"] = 0
                            if with_waivers:
                                native.metrics["waived_findings"] = sum(item.get("waived_findings", 0) for item in with_waivers)
                                native.metrics["approved_waivers"] = [
                                    entry for item in with_waivers for entry in item.get("approved_waivers", [])]
                        except (ImportError, OSError, RuntimeError, ValueError, TypeError, KeyError) as exc:
                            native.detail += f" Waiver observations unavailable: {exc}"
                    native.metrics["non_passing_steps"] = sum(value not in {"PASS", "PASS_WITH_WAIVERS"}
                                                             for value in statuses.values())
                    write_json(path, statuses)
                context.update(config=chain.config, elapsed=context["elapsed"] + time.perf_counter() - beginning)
                publish(context, native)

    import glitch_repair_loop as glitch_loop
    glitch_loop.begin(project, [row["name"] for row in selected])
    names = [row["name"] for row in selected]
    repair_rows = (names[names.index(glitch_loop.PRODUCER):names.index(glitch_loop.CHECK) + 1]
                   if {glitch_loop.PRODUCER, glitch_loop.CHECK} <= set(names) else [])
    early = glitch_loop.EarlySpacing(project)
    queue = [*selected, *replayed_aggregates]
    position = 0
    while position < len(queue):
        row = queue[position]
        position += 1
        ready_reports()
        beginning = time.perf_counter()
        try:
            measured_rtl = rtl_inputs(project)
        except (OSError, ValueError):
            measured_rtl = None
        preparation = ToolResult()
        unresolved_dft = dft_pending and dft_dependent(row["when"], table)
        if restore_directory is not None and not unresolved_dft:
            if chain.prepare() is None:
                chain.restore(restore_directory)
                if first > positions.get("die_floorplan_and_macros", first):
                    chain.prepare(floorplan=True)
            preparation = chain.preparation_result()
            restore_directory = None
        directory = step_root / row["name"]
        tool = tools.get(row["name"]) or choose_tool(row["tool"], features)
        retry = False
        previous_spacing = early.pending
        if row["name"] == glitch_loop.CHECK and repair_rows:
            producer_input = next((step_root / item["name"] for item in reversed(
                table["steps"][:positions[glitch_loop.PRODUCER] - 1])
                if (step_root / item["name"] / "state_out.json").is_file()), None)
            if producer_input is not None and early.active and not diagnostic:
                metrics = results.get(glitch_loop.PRODUCER, {}).get("native_metrics") or {}
                if any(results.get(name, {}).get("status") not in glitch_loop.PASSING
                       for name in repair_rows[:-1]):
                    retry = early.restore()
                else:
                    tool = {**tool, "early_spacing": lambda peaks: early.rank(peaks, metrics)}
        kind = tool["kind"]
        refresh_author = tool.get("function") == "step_rtl_gen"
        if refresh_author:
            keep_author_failure(directory)
        if directory.exists() and row["name"] in selected_names and row["name"] not in prepared and not refresh_author:
            shutil.rmtree(directory)
        directory.mkdir(exist_ok=True)
        context = {"row": row, "tool": tool, "preparation": preparation,
                   "rtl_inputs": measured_rtl,
                   "config": chain.config,
                   "elapsed": time.perf_counter() - beginning + prepared.get(row["name"], (None, 0))[1]}
        if unresolved_dft:
            context["tool"] = {key: value for key, value in tool.items()
                               if key not in {"report_readers", "check_readers", "steps"}}
            publish(context, ToolResult(detail=dft_reason))
            continue
        if kind in {"aggregate", "native_report"}:
            if kind == "aggregate" or tool["from"] in selected_names and tool["from"] not in results:
                deferred.append(context)
                continue
        if retry:
            native = ToolResult()
        elif diagnostic and tool.get("adapter") == "design_release":
            native = ToolResult(detail="A diagnostic run does not export a release package.")
        elif row["name"] in prepared:
            native = prepared[row["name"]][0]
        elif tool.get("function") == "step_rtl_gen":
            native = ToolResult(**owner_session.result(directory, "rtl_gen"))
        elif tool.get("function") == "rtl_validate":
            native = ToolResult(**owner_session.result(directory, "rtl_validate"))
        elif kind == "command":
            native = command_tool(project, directory, tool)
        elif kind == "librelane":
            native = chain.execute(directory, tool)
        elif kind == "snapshot":
            native = chain.snapshot(directory, tool)
        elif kind == "native_report":
            context["previous"] = previous_result(tool)
            native = reused_report(tool, context["previous"])
        elif kind == "adapter" and tool.get("adapter"):
            from flow_native_adapters import execute
            power_measurement = row["name"] in {activity_name, "candidate_power_analysis"}
            netlist_digest = power_netlist_sha256(project, chain.state) if power_measurement else None
            if (row["name"] == activity_name and routed_activity is not None
                    and not routed_activity_input(project, netlist_digest, routed_activity)):
                refusal = ("No adopted netlist from a completed post_route_timing_repair; "
                           "refusing activity power on fallback or unverified State.")
                # The refusal is this row's own unrun measurement; a resumed window's State
                # preparation steps merged into the row must not turn it into PASS.
                native = ToolResult(detail=refusal, native_steps=[{
                    "name": "Activity power input", "ran": False, "exit_code": None,
                    "status": "NOT_MEASURED", "detail": refusal}])
            else:
                try:
                    adapter_inputs = {}
                    if tool["adapter"] == "implemented_cdc" and chain.chip_l9 is not None:
                        adapter_inputs["chip_l9"] = chain.chip_l9
                    state, config = chain.state, chain.config
                    if (state is None and tool["adapter"] != "analog"
                            and features.get("analog_physical") and not features.get("digital_physical")):
                        # No native chain runs on an analog-only die: its rows publish the State.
                        from flow_native_analog_die import _earlier_state
                        state, config = _earlier_state(project, row["name"])
                    native = ToolResult(**execute(project, directory, tool, route, state=state,
                                                  config=config, **adapter_inputs))
                except Stalled as exc:
                    native = stalled_result(exc)
                if (netlist_digest and any(key.startswith("power__total__corner:") for key in native.metrics)
                        and netlist_digest == power_netlist_sha256(project, chain.state)):
                    native.power_netlist_sha256 = netlist_digest
        elif kind == "adapter" and tool.get("function") == "doc_extract":
            native = ToolResult(**owner_session.result(directory, "phase1"))
        else:
            native = ToolResult(detail=tool.get("gap", "Native adapter is not available"))
        context.update(config=chain.config, elapsed=time.perf_counter() - beginning + prepared.get(row["name"], (None, 0))[1])
        if row["name"] == glitch_loop.CHECK and repair_rows and early.pending is not None:
            # A failed preparation can return without calling the ranker.
            if early.active and early.pending is previous_spacing:
                early.restore()
            if early.pending:
                write_json(project / glitch_loop.REQUEST_REL, early.pending)
            else:
                (project / glitch_loop.REQUEST_REL).unlink(missing_ok=True)
            retry = True
            if not early.active:
                early.pending = None
        else:
            status, registered_failure = publish(context, native)
            if refresh_author and status != "PASS" and not registered_failure:
                print(native.detail, flush=True)
                return write_summary()
            if row["name"] == glitch_loop.CHECK and not registered_failure:
                early.active = False
                if not repair_rows:
                    glitch_loop.request_for_reentry(project, results, names)
                elif producer_input is not None:
                    retry = glitch_loop.after_check(project, results, repair_rows)
        if retry:
            position = next(i for i, item in enumerate(queue) if item["name"] == glitch_loop.PRODUCER)
            for name in repair_rows:
                results.pop(name, None)
            deferred[:] = [context for context in deferred if context["row"]["name"] not in repair_rows]
            restore_directory = producer_input
    ready_reports()
    return write_summary()


def record_review(project: Path, name: str, seconds: float | None = None, finding: str | None = None) -> None:
    """Record expert review without requiring a timer or changing native verdicts."""
    if seconds is not None and (not math.isfinite(seconds) or seconds < 0):
        raise ValueError("Review duration must be measured nonnegative seconds")
    path = project / "steps" / name / "result.json"
    result = read_json(path)
    if not result:
        raise FileNotFoundError(path)
    # An unmeasured review leaves the cumulative duration unknown.
    untimed = result.get("ai_review") in {"REVIEWED", "FINDING"} and result.get("ai_seconds") is None
    total = None if seconds is None or untimed else (result.get("ai_seconds") or 0) + seconds
    result.update(ai_seconds=total,
                  ai_review="FINDING" if finding else "REVIEWED",
                  ai_finding=finding)
    write_json(path, result)


def refresh_report(project: Path) -> dict:
    path = project / "reports/flow_engine.json"
    report = read_json(path)
    diagnostic = diagnostic_path(project) or diagnostic_report(report)
    if diagnostic:
        if not report:
            raise ValueError(f"No diagnostic report at {path}.")
        # The published snapshot is the diagnostic run's population. A previous
        # run's result.json must not fill a hole in it.
        rows = diagnostic_rows(report)
    else:
        names = report.get("selected_names", [row["name"] for row in report["steps"]])
        rows = [read_json(project / "steps" / name / "result.json") for name in names]
        rows = [row for row in rows if row]
    if diagnostic:
        report["evidence_class"] = "diagnostic"
    report.update(steps=rows, run=len(rows),
                  **{key: sum(row["status"] == value for row in rows)
                     for key, value in (("pass", "PASS"), ("pass_with_waivers", "PASS_WITH_WAIVERS"),
                                        ("fail", "FAIL"), ("not_measured", "NOT_MEASURED"))})
    report.update(timing_summary(report))
    table = read_json(TABLE)
    report["evidence_summary"] = evidence_summary(report, table)
    report["milestone_readiness"] = milestone_readiness(report, table, predicate)
    report["missing_document_targets"] = {row["name"]: row["missing_document_targets"]
        for row in rows if row.get("missing_document_targets")}
    report["slowest_steps"] = [row["name"] for row in sorted(rows, key=lambda row: row.get("tool_seconds", 0), reverse=True)[:5]]
    write_json(path, report)
    return report


_CLI_PARSER = argparse.ArgumentParser(description=__doc__)
_COMMANDS = _CLI_PARSER.add_subparsers(dest="action", required=True)
RUN_PARSER = _COMMANDS.add_parser("run")
RUN_PARSER.add_argument("--project", type=Path, required=True)
RUN_PARSER.add_argument("--from", dest="from_name")
RUN_PARSER.add_argument("--to", dest="to_name")
RUN_PARSER.add_argument("--pdk")
RUN_PARSER.add_argument("--keep-temp", action="store_true")
RUN_PARSER.add_argument("--with-known-fails", dest="known_fails", type=Path, help="JSON step registry for a diagnostic run")
_REVIEW_PARSER = _COMMANDS.add_parser("review")
_REVIEW_PARSER.add_argument("--project", type=Path, required=True)
_REVIEW_PARSER.add_argument("--step", required=True)
_REVIEW_PARSER.add_argument("--seconds", type=float, help="Measured review duration, if known")
_REVIEW_PARSER.add_argument("--finding")
_REPORT_PARSER = _COMMANDS.add_parser("report")
_REPORT_PARSER.add_argument("--project", type=Path, required=True)


def main() -> int:
    args = _CLI_PARSER.parse_args()
    try:
        if args.action == "review":
            record_review(args.project, args.step, args.seconds, args.finding)
            return 0
        if args.action == "report":
            print(json.dumps(refresh_report(args.project), default=str))
            return 0
        result = run(args.project, from_name=args.from_name, to_name=args.to_name,
                     pdk=args.pdk, keep_temp=args.keep_temp,
                     known_fails=read_known_fails(args.known_fails) if args.known_fails else None)
    except (ValueError, FileNotFoundError, KeyError) as exc:
        print(f"NOT_MEASURED: {exc}", file=sys.stderr)
        return 2
    return 1 if result.get("fail") else 2 if diagnostic_report(result) or result.get("not_measured") else 0


if __name__ == "__main__":
    raise SystemExit(main())
