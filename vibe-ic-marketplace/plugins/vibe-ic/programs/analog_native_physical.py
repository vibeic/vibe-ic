#!/usr/bin/env python3
"""Default analog A11--A16: call the existing native producers.

This module is an execution adapter, not a qualification system.  A missing
tool, deck or measurement is NOT_MEASURED; a native violation is FAIL.  The
caller must propagate both outcomes rather than admitting a completed flow.
A13 extracts only. A14 reuses that extraction without extracting again.
A14 also reuses A07's declared testbench input selection, requiring current
declaration/spec/deck hashes and identical re-rendered text before substituting
PEX. It never launches a replacement PRE simulation.

Optional settings are ordinary design inputs in options['config'][step_id],
with optional per-block entries in its 'blocks' map. No settings are needed
to invoke layout, native PV or PEX. Statistical sample count and reliability
decks/limits must come from the design, not this adapter.
"""
from __future__ import annotations

import argparse
import copy
import importlib.util
import json
import math
import os
import re
import shlex
import sys
import uuid
from collections import Counter, defaultdict
from pathlib import Path
from typing import Callable

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from _atomic_artefact import write_text as atomic_write_text


def _read(path: Path) -> dict:
    try:
        value = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _write(path: Path, value: dict) -> None:
    from _atomic_artefact import write_json
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path, value)


def _result(status: str, detail: str, outputs=(), **extra) -> dict:
    return {"status": status, "detail": detail,
            "outputs": [str(p) for p in outputs], **extra}


_A16_OP_CONVERGENCE_OPTIONS = {
    "itl1": 500,
    "gminsteps": 100,
    "srcsteps": 100,
}


def _a16_op_convergence_deck(text: str) -> tuple[str, dict]:
    """Add only stock-ngspice DC operating-point convergence controls.

    This is deliberately narrower than a generic simulator-options escape
    hatch: A16 may ask for the fixed, documented set below only on a pure OP
    mission.  Tolerances, circuit conductances and the acceptance spec remain
    owned by the supplied deck and spec.
    """
    logical = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith(("*", ";", "$", "//")):
            continue
        logical.append(line.casefold())
    has_op = any(re.fullmatch(r"\.?op", line) for line in logical)
    other_analyses = [line for line in logical if re.match(
        r"^\.?(?:ac|dc|tran|noise|pz|tf|disto|sens)(?:\s|$)", line)]
    if not has_op or other_analyses:
        raise ValueError("A16 op_convergence requires a pure OP mission deck")
    protected = "|".join(map(re.escape, _A16_OP_CONVERGENCE_OPTIONS))
    if any(re.search(rf"\b(?:{protected})\s*=", line) for line in logical
           if line.startswith((".option ", ".options "))):
        raise ValueError(
            "A16 op_convergence refuses a deck that already sets its protected options")
    card = ".options " + " ".join(
        f"{key}={value}" for key, value in _A16_OP_CONVERGENCE_OPTIONS.items())
    lines = text.splitlines()
    insert = next((index for index, line in enumerate(lines)
                   if re.match(r"(?i)^\s*\.end\s*$", line)), len(lines))
    lines.insert(insert, card)
    derived = "\n".join(lines) + ("\n" if text.endswith("\n") else "")
    return derived, {
        "enabled": True,
        "analysis_scope": "OP only",
        "options": dict(_A16_OP_CONVERGENCE_OPTIONS),
        "basis": ("stock ngspice DC iteration limit plus built-in GMIN and "
                  "source stepping; no tolerance, topology, stimulus, or "
                  "acceptance change"),
    }


def _paths(project: Path, name: str) -> tuple[Path, Path]:
    return (project / "phase3" / "analog" / name,
            project / "phase3" / "librelane" / "analog" / name / "native_analog")


def _settings(options: dict, step: str, name: str) -> dict:
    cfg = options.get("config") or {}
    selected = ((cfg.get("steps") or {}).get(step) or cfg.get(step, {})) if isinstance(cfg, dict) else {}
    selected = dict(selected) if isinstance(selected, dict) else {}
    blocks = selected.pop("blocks", {})
    if isinstance(blocks, dict) and isinstance(blocks.get(name), dict):
        selected.update(blocks[name])
    local = (cfg.get("blocks") or {}).get(name, {})
    if isinstance(local, dict):
        local_step = (local.get("steps") or {}).get(step, {})
        if isinstance(local_step, dict):
            selected.update(local_step)
    return selected


def _interrupted(rc) -> bool:
    return isinstance(rc, int) and (rc < 0 or rc in (130, 137, 143))


def _native_call(operation: str, step: str, project: Path, name: str,
                 options: dict, run: Callable, settings: dict) -> dict:
    _, work = _paths(project, name)
    report = work / f"{step}-{uuid.uuid4().hex}.json"
    argv = [operation, str(project), "--block", name, "--json", str(report),
            "--container", str(options.get("container") or ""),
            "--pdk", str(options.get("pdk") or ""),
            "--image", str(options.get("image") or "")]
    if operation == "resim" or "_current_postlayout" in settings:
        # Upstream measurement records can exceed the single-argument limit.
        settings_path = report.with_suffix(".settings.json")
        _write(settings_path, settings)
        try:
            execution = run("analog_native_physical.py", [*argv, "--settings-file", str(settings_path)],
                            outputs=[str(report)])
        finally:
            settings_path.unlink(missing_ok=True)
    else:
        execution = run("analog_native_physical.py", [*argv, "--settings", json.dumps(settings)],
                        outputs=[str(report)])
    doc = _read(report)
    if doc.get("status") not in ("PASS", "FAIL", "NOT_MEASURED", "NOT_APPLICABLE"):
        rc = execution.get("returncode")
        doc = _result("NOT_MEASURED",
                      f"{step}: producer returned {rc} without a terminal result")
    if execution.get("returncode") not in (0, None) and doc["status"] == "PASS":
        doc = _result("NOT_MEASURED" if _interrupted(execution.get("returncode")) else "FAIL",
                      f"{step}: native execution failed despite PASS report",
                      doc.get("outputs", []))
    # Keep the previous attempts; only a newly returned terminal result can
    # become the current producer record consumed by the following step.
    _write(work / f"{step}.json", doc)
    doc.setdefault("outputs", []).append(str(report))
    doc["executions"] = [execution]
    return doc


def run_step(step_id: str, project: Path, block: dict, options: dict,
             run: Callable) -> dict:
    """Execute one physical analog step through the caller's captured runner."""
    project = Path(project).resolve()
    name = block.get("name") or block.get("block")
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]*", name):
        return _result("NOT_MEASURED", "analog block has no usable declared name")
    bdir, work = _paths(project, name)
    cfg = _settings(options, step_id, name)
    if step_id == "A16":
        # Like nominal measurement studies, mission/report inputs may be
        # supplied beside the block without changing all upstream inputs.
        cfg = {**_read(bdir / "reliability_inputs.json"), **cfg}
        # The flow's existing design applicability owns which analyses are
        # required. Keep unknown flags conservative, and still evaluate any
        # supplied evidence even when its analysis was not requested.
        cfg["_features"] = dict(options.get("features") or {})
    if step_id == "A15" and "current_postlayout" in options:
        cfg["_current_postlayout"] = options["current_postlayout"].get(name, {}).get("metrics", {})
    if step_id == "A15" and options.get("post_mc_samples") is not None:
        samples = options["post_mc_samples"]
        # A spread or yield over one sample is not a statistic.
        if not isinstance(samples, int) or isinstance(samples, bool) or samples < 2:
            return _result("NOT_MEASURED", "post_mc_samples must be an integer >= 2: a statistic needs at least two samples")
        cfg["samples"] = samples
    if step_id == "A14":
        from analog_native_sim import _config
        cfg["_pre_testbench_config"] = _config(options, block, "A07")
        cfg["_current_pre_only"] = options.get("current_nominal", False)
        if "current_extractions" in options:
            cfg["_current_extraction"] = options["current_extractions"].get(name, {})
        current = ((options.get("previous_results") or {}).get("A07") or {}).get(name)
        if isinstance(current, dict):
            # Transfer only the already-produced input state and transcript
            # pointers to the child, not a new pre-layout execution request.
            cfg["_pre_result"] = {key: current[key] for key in
                ("status", "metrics", "input_views", "native_inputs", "executions") if key in current}
    if step_id in ("A11", "A12"):
        # Derive the layout technology even for a standalone PV invocation.
        layout = cfg if step_id == "A11" else _settings(options, "A11", name)
        root = layout.get("pdk_root")
        if root is None:
            root = (options.get("native_config") or {}).get("PDK_ROOT")
        if cfg.get("pdk_root") is None and root is not None:
            cfg["pdk_root"] = root
        container = str(options.get("container") or "")
        native = str((options.get("native_config") or {}).get("PDK") or "").strip()
        project_pdk = str((options.get("config") or {}).get("pdk") or "").strip()
        selected = str(options.get("pdk") or "")
        if native.lower() not in ("", "auto"):
            selected = native
        # A document can omit the vendor prefix. Only expand a unique registered
        # suffix, and never replace an explicit project PDK or an exact directory.
        elif selected and project_pdk.lower() in ("", "auto"):
            import pdk_family_identity as identity

            names = identity.registry_names()
            token = identity.normalise(selected)
            aliases = [name for name in names if token and identity.normalise(name.partition("-")[2]) == token]
            if selected not in names and len(aliases) == 1:
                from analog_hardmacro_gds_emit import Stage

                # Match the emitter's runtime and use its environment only for an omitted root.
                stage = Stage(container, work)
                if not root:
                    rc, declared, _ = stage.sh('printf "%s" "${PDK_ROOT:-}"', timeout=120)
                    root = declared.strip() if rc == 0 else ""
                source = shlex.quote(str(root))
                cwd = "" if stage.in_container else f"cd -- {shlex.quote(str(project.resolve()))} && "
                rc, _, _ = stage.sh(
                    f'{cwd}root={source} && test -n "$root" && '
                    f'test ! -d "$root"/{shlex.quote(selected)} && '
                    f'test -d "$root"/{shlex.quote(aliases[0])}', timeout=120)
                if rc == 0:
                    selected = aliases[0]
        if step_id == "A12":
            options = {**options, "pdk": selected}
    if step_id == "A11":
        report = work / f"A11-{uuid.uuid4().hex}.json"
        argv = [str(project), "--block", name, "--container", container,
                "--family", selected, "--json", str(report)]
        for key in ("magicrc", "pdk_root", "gencell_tcl", "drc_tech", "magic_tech",
                    "tech_lef", "wire_width_um", "via_pad_half_um", "max_row_width_um"):
            if cfg.get(key) is not None:
                argv += ["--" + key.replace("_", "-"), str(cfg[key])]
        if "routing_intent" in cfg:
            try:
                from analog_routing_intent import parse_intent
                parse_intent(cfg["routing_intent"])
                encoded_intent = json.dumps(cfg["routing_intent"], separators=(",", ":"), allow_nan=False)
            except (TypeError, ValueError) as exc:
                return _result("FAIL", f"ROUTING_INTENT_SCHEMA: {exc}")
            argv += ["--routing-intent", encoded_intent]
        if "floorplan" in cfg:
            argv += ["--floorplan", json.dumps(cfg["floorplan"], separators=(",", ":"))]
        if cfg.get("shared_capacitor_escapes") is True:
            argv.append("--shared-capacitor-escapes")
        if cfg.get("left_right_regions") is True:
            argv.append("--left-right-regions")
        execution = run("analog_a5_layout_emit.py", argv,
                        outputs=[str(report), str(bdir / "layout.mag"),
                                 str(bdir / f"{name}.gds")])
        doc = _read(report)
        blocks = doc.get("blocks")
        measured = blocks.get(name) if isinstance(blocks, dict) else None
        if not isinstance(measured, dict):
            measured = {}
        rc = execution.get("returncode")
        state = measured.get("result", doc.get("result"))
        views = {"layout_mag": bdir / "layout.mag", "layout_gds": bdir / f"{name}.gds"}
        produced = all(measured.get(key) == str(path) and path.is_file() and path.stat().st_size
                       for key, path in views.items())
        measured_failure = (state in ("FAIL", "BLOCKING")
                            or bool(measured.get("violations")))
        if measured_failure:
            status = "FAIL"
        elif _interrupted(rc) or not state:
            status = "NOT_MEASURED"
        elif rc == 0 and state == "OK":
            status = "PASS" if produced else "NOT_MEASURED"
            if not produced:
                measured.setdefault("reason", "Native layout did not return both current MAG and GDS views.")
        elif state in ("ENV_UNAVAILABLE", "NO_BLOCKS", "NO_NETLIST", "NO_ARTEFACT") or rc in (69, 127):
            status = "NOT_MEASURED"
        else:
            status = "FAIL"
        return _result(status, measured.get("reason") or doc.get("reason") or
                       f"native layout: {state}, rc={rc}",
                       [report, bdir / "layout.mag", bdir / f"{name}.gds"] if status == "PASS" else [report],
                       metrics={"layout": measured}, executions=[execution])
    operations = {"A12": "pv", "A13": "extract", "A14": "resim",
                  "A15": "statistics", "A16": "reliability"}
    if step_id not in operations:
        return _result("NOT_APPLICABLE", f"{step_id} is not a physical analog step")
    return _native_call(operations[step_id], step_id, project, name, options, run, cfg)


def _pv(project: Path, name: str, container: str, image: str, pdk: str,
        cfg: dict) -> dict:
    import analog_a6_native_pv as pv
    import analog_pdk_availability as availability

    if not container:
        container = "host"

    bdir, _ = _paths(project, name)
    root = cfg.get("pdk_root")
    runtime = None if container == "host" else container
    pdks_root = str(root or availability.DEFAULT_PDKS_ROOT)
    if not root and runtime is None:
        declared = os.environ.get("PDK_ROOT", "")
        if declared != declared.strip() and declared.strip():
            pdks_root = declared.strip()

    lister = None
    if root and pdk:
        # A configured layout directory is literal. Limit the resolver's
        # fuzzy family search to that entry, leaving deck discovery intact.
        entries = availability._docker_lister(runtime) if runtime else availability._local_lister

        def lister(path):
            names = entries(path)
            return [name for name in names if name == pdk] if path == pdks_root else names

    resolved = availability.resolve_pdk(pdk or None, project=None if root else str(project),
                                        pdks_root=pdks_root, container=runtime, lister=lister)
    if not resolved.get("available"):
        return _result("NOT_MEASURED", resolved.get("reason", "native PDK unavailable"))
    if not (bdir / f"{name}.gds").is_file():
        return _result("NOT_MEASURED", "A11 block GDS is absent")
    # Native producer performs the real DRC and LVS. Existing report counts,
    # including nonzero violations, remain authoritative.
    import _container_exec as container_exec
    local_librelane = (container == "host" and container_exec.no_container_route()
                       and importlib.util.find_spec("librelane") is not None)
    use_librelane = (bool(image) or local_librelane) and cfg.get("drc_engine", "librelane") == "librelane"
    native_inputs = dict(resolved)
    ll_record, ll_rc = {}, None
    if use_librelane:
        import analog_a6_librelane_drc as ll
        ll_rc = ll.run(project, name, image, container=container)
        ll_record = _read(bdir / "a6_librelane_drc.json")
        native_inputs.pop("drc_deck", None)  # DRC ran above; LVS is independent.
    record = pv.run_block_pv(project, name, native_inputs, container=container)
    if use_librelane:
        ll_status = ("PASS" if ll_rc == 0 and ll_record.get("result") == "CLEAN" else
                     "FAIL" if ll_record.get("result") == "BLOCKING" else "NOT_MEASURED")
        record["drc"] = {"executed": bool(ll_record.get("engines")),
                         "verdict": ll_status, "returncode": ll_rc, "native": ll_record}
    if bool(image) or local_librelane:
        import analog_a6_librelane_lvs as ll_lvs
        record["librelane_lvs"] = ll_lvs.run(project, name, image)
    reports = [bdir / p for p in ("drc.report", "comp.json") if (bdir / p).is_file()]
    reports.extend(Path(p) for p in (record.get("librelane_lvs") or {}).get("outputs", []))
    drc, lvs = record.get("drc") or {}, record.get("lvs") or {}
    failures = (drc.get("verdict") == "FAIL" or lvs.get("verdict") == "mismatch"
                or (record.get("librelane_lvs") or {}).get("status") == "FAIL")
    if failures:
        return _result("FAIL", "native block DRC/LVS reported a violation", reports,
                       metrics=record)
    if lvs.get("verdict") == "refused":
        return _result("NOT_MEASURED", lvs.get("detail", "native LVS reference refused"),
                       reports, metrics=record)
    import analog_native_erc as erc
    erc_record = erc.run(project, name, container=container,
                         lvs_deck=erc.select_deck(project, resolved, pdk))
    record["erc"] = erc_record
    reports.extend(Path(p) for p in erc_record.get("outputs", []))
    if erc_record.get("status") == "FAIL":
        return _result("FAIL", "native analog well/tap ERC reported an electrical violation",
                       reports, metrics=record,
                       native_inputs=erc_record.get("native_inputs", {}))
    pv_pass = (drc.get("verdict") == "PASS" and lvs.get("verdict") == "match")
    complete = pv_pass and erc_record.get("status") == "PASS"
    return _result("PASS" if complete else "NOT_MEASURED",
                   "native block DRC/LVS and well/tap ERC passed" if complete else
                   erc_record.get("detail", "native physical verification remains incomplete"),
                   reports, metrics=record,
                   native_inputs=erc_record.get("native_inputs", {}))


def _extract(project: Path, name: str, container: str, image: str, pdk: str,
             cfg: dict) -> dict:
    import analog_a7_post_layout_emit as a7
    import analog_real_corner_sweep as ars
    import librelane_contract as lc
    import magic_extract_spice_emit as mx
    from _pad_ring import parse_spice_subckts

    bdir, work = _paths(project, name)
    net = bdir / f"{name}.sp"
    gds = bdir / f"{name}.gds"
    lay = bdir / "layout_provenance.json"
    if not all(p.is_file() for p in (net, gds)):
        return _result("NOT_MEASURED", "PEX requires the current netlist and GDS")
    try:
        tech = a7.layout_tech(bdir)
    except ValueError as exc:
        return _result("NOT_MEASURED", str(exc))
    work.mkdir(parents=True, exist_ok=True)
    styles = cfg.get("styles")
    if styles is None:
        if tech.is_file():
            styles = a7.extraction_styles(tech)
        else:
            import shlex
            seen = set()
            def read_tech(path):
                if path in seen:
                    return ""
                seen.add(path)
                text = ars._docker(container, f"cat {shlex.quote(str(path))}", timeout=None)
                if text.returncode:
                    raise OSError(f"layout extraction technology unreadable: {path}: {text.stderr}")
                parts = []
                for line in text.stdout.splitlines():
                    include = a7._INCLUDE_RE.match(line)
                    if include:
                        child = path.parent / include[1]
                        parts.append(read_tech(child if child.suffix else child.with_suffix(".tech")))
                    else:
                        parts.append(line)
                return "\n".join(parts)
            flat = work / "magic_tech.flat"
            flat.write_text(read_tech(tech))
            styles = a7.extraction_styles(flat)
    if not styles or not isinstance(styles, list):
        return _result("NOT_MEASURED", "layout technology declares no parasitic extraction style")
    family, root = tech.parents[2].name, str(tech.parents[3])
    state = work / "pex_state_in.json"
    _write(state, {"gds": str(gds), "metrics": {}})
    corners = []
    bound_dir = work / uuid.uuid4().hex
    bound_dir.mkdir()
    for style in styles:
        slug = a7._style_slug(str(style))
        source = work / f"pex_{slug}.source.json"
        config = work / f"pex_{slug}.config.json"
        _write(source, {"meta": {"version": 2, "step": a7.RCX_STEP},
                        "DESIGN_NAME": name, "PDK": family,
                        "MAGIC_RCX_EXTRACT_STYLE": style})
        try:
            config = lc.resolve_step_config(project, image, source, config, pdk_root=root)
            folders = lc.run_chain(project, image, [(a7.RCX_STEP, config, state)],
                                   namespace=f"analog/{name}/a13_{slug}", pdk_root=root)
        except lc.Refusal as exc:
            status = "NOT_MEASURED" if (lc.tool_stop_reason(exc.code) or
                exc.code in ("LL_IMAGE_INCAPABLE", "LL_CONFIG_RESOLVE_FAILED")) else "FAIL"
            return _result(status, f"{exc.code}: {exc}", metrics={"corners": corners})
        folder = folders[-1]
        extracted = Path(_read(folder / "state_out.json").get("spice_rcx") or "")
        if not extracted.is_file():
            return _result("NOT_MEASURED", "Magic.RCX produced no extracted SPICE", metrics={"corners": corners})
        text = extracted.read_text(errors="replace")
        if name not in parse_spice_subckts(text):
            return _result("NOT_MEASURED", f"Magic.RCX produced no complete SPICE subcircuit for {name}",
                           [extracted], metrics={"corners": corners})
        audit = mx.audit_extracted_netlist(text, spice_file=str(extracted))
        if not audit.passed:
            return _result("FAIL", "Magic.RCX output has no usable parasitics", [extracted],
                           metrics={"extraction_depth": audit.depth, "audit": audit.summary})
        text = mx.bind_step_resistor_bodies(folder, name, text)
        extracted = bound_dir / f"pex_{slug}.bound.spice"
        atomic_write_text(extracted, text)
        # Reuse the same device-accounting consumer as the existing A7
        # producer; parasitics on an extraction of a different circuit do
        # not qualify this block's PEX.
        lay_doc = _read(lay)
        grid = float(lay_doc.get("lambda_per_um") or 0)
        tech_text = (work / "magic_tech.flat").read_text() if (work / "magic_tech.flat").is_file() else a7._tech_text(tech)
        inventory = a7.device_inventory(a7.device_instances(net.read_text(), name),
            a7.device_instances(text, name), a7.summed_device_models(tech_text),
            layout_grid_m=(1e-6 / grid if math.isfinite(grid) and grid > 0 else 0.0),
            series=a7.series_device_models(tech_text))
        if inventory["result"] != "MATCH":
            return _result("FAIL", "PEX device inventory differs from the source circuit",
                           [extracted], metrics={"device_inventory": inventory})
        corners.append({'style': style, 'extracted_netlist': str(extracted), 'step_dir': str(folder), 'depth': audit.depth, 'parasitics': audit.summary, 'device_inventory': inventory})
    return _result("PASS", "native Magic.RCX extraction completed; no resimulation run",
                   [c["extracted_netlist"] for c in corners],
                   metrics={'corners': corners, 'magic_tech': str(tech)})


def _portable_path(project: Path, value: str) -> str:
    """Publish project-owned receipt paths relative to their transfer unit."""
    path = Path(value)
    try:
        return str(path.resolve().relative_to(project.resolve()))
    except (OSError, ValueError):
        return str(path)


def _portable_native_views(project: Path, views: dict) -> dict:
    """Keep native-input identities while making project-owned paths portable."""
    portable = {}
    for role, view in (views or {}).items():
        if not isinstance(view, dict):
            portable[role] = view
            continue
        item = dict(view)
        if item.get("path"):
            item["path"] = _portable_path(project, item["path"])
        if role.startswith("include:"):
            role = "include:" + item.get("path", role.removeprefix("include:"))
        portable[role] = item
    return portable


def _portable_measurement_state(project: Path, state: dict) -> dict:
    """Return the receipt form of a completed native measurement study."""
    portable = copy.deepcopy(state)
    portable["native_inputs"] = _portable_native_views(project, portable.get("native_inputs") or {})
    source = (portable.get("bindings") or {}).get("source")
    if isinstance(source, dict) and source.get("path"):
        source["path"] = _portable_path(project, source["path"])
    for execution in portable.get("executions") or []:
        if isinstance(execution, dict) and execution.get("log"):
            execution["log"] = _portable_path(project, execution["log"])
    return portable


def _transferred_project_root(project: Path, work: Path, recorded: str) -> Path | None:
    """Infer the old root only from the complete canonical A14 producer suffix."""
    path = Path(recorded)
    if not path.is_absolute():
        return project.resolve()
    try:
        path.resolve().relative_to(project.resolve())
        return project.resolve()
    except (OSError, ValueError):
        pass
    suffix = work.resolve().relative_to(project.resolve()).parts
    parts = path.parts
    hits = [i for i in range(len(parts) - len(suffix) + 1)
            if tuple(parts[i:i + len(suffix)]) == suffix]
    if len(hits) != 1:
        return None
    return Path(*parts[:hits[0]])


def _transferred_path(project: Path, producer_root: Path, recorded: str) -> Path | None:
    """Resolve one receipt reference without accepting an escaping/foreign path."""
    raw = Path(recorded)
    if not raw.is_absolute():
        candidate = project / raw
    else:
        try:
            relative = raw.relative_to(producer_root)
        except ValueError:
            return None
        candidate = project / relative
    try:
        resolved = candidate.resolve()
        resolved.relative_to(project.resolve())
    except (OSError, ValueError):
        return None
    return resolved


def _transferred_native_views(project: Path, producer_root: Path, views: dict) -> dict | None:
    """Rebind project-owned paths of a transferred study."""
    if not isinstance(views, dict) or not views:
        return None
    rebound = {}
    for role, view in views.items():
        if not isinstance(view, dict) or not view.get('path'):
            return None
        # This is producer provenance, not an input consumed by A15.
        if role == "native_binary":
            rebound[role] = dict(view)
            continue
        path = _transferred_path(project, producer_root, view["path"])
        if path is None or not path.is_file():
            return None
        new_role = "include:" + str(path) if role.startswith("include:") else role
        rebound[new_role] = {**view, "path": str(path)}
    return rebound


def _pre_measurement_study(project: Path, net: Path, candidates: list,
                           measured_log: Callable) -> tuple[dict, dict] | None:
    """Reuse explicitly adopted studies without treating them as canonical TB evidence."""
    import analog_real_corner_sweep as ars
    selected = [(record, study) for record in candidates
                for study in (record.get("metrics") or {}).get("native_measurement_studies", [])
                if isinstance(study, dict)]
    if not selected:
        return None
    reasons = []
    completed = []
    seen = set()
    for parent, study in selected:
        if not study.get("result"):
            if study.get("scope") == "completed A05 operating point":
                if study.get("status") == "FAIL":
                    return {}, {'status': 'FAIL', 'detail': 'source-bound A05 operating point failed'}
                if study.get("status") != "PASS":
                    reasons.append("source-bound A05 operating point is incomplete")
            else:
                reasons.append("measurement study has no completed result")
            continue
        path = project / str(study.get("result") or "__missing_study_result__")
        if path.resolve() in seen:
            continue
        seen.add(path.resolve())
        record = _read(path)
        bindings = record.get("bindings") or {}
        kind = str((bindings.get("analysis") or {}).get("kind", "")).upper()
        if kind not in ("OP", "DC", "AC", "TRAN"):
            reasons.append("measurement study has no supported analysis")
            continue
        views = record.get("native_inputs") or {}
        if (not all(role in views for role in ("netlist", "testbench", "deck", "bindings"))
                or Path(views["netlist"]["path"]).resolve() != net.resolve()
                or (study.get("bindings_path") and Path(study["bindings_path"]).resolve()
                    != Path(views["bindings"]["path"]).resolve())):
            reasons.append(f"{kind} study inputs/result changed, absent or not completed")
            continue
        source = bindings.get("source") or {}
        executions = record.get("executions") or []
        if not executions:
            reasons.append(f"{kind} study native execution/log is not current and complete")
            continue
        codes = [e.get("returncode") for e in executions]
        if any(_interrupted(code) or not isinstance(code, int) for code in codes):
            reasons.append(f"{kind} study native execution is interrupted or incomplete")
            continue
        transcript = "\n".join(Path(e["log"]).read_text(errors="replace") for e in executions)
        native_failed = any(ars._scan_analysis_failures(transcript)) or re.search(
            r"(?im)\bfatal(?: error)?\b|\bsimulation(?:\(s\)|s)?\s+aborted\b|\btimestep too small\b", transcript)
        if (any(code != 0 for code in codes) or record.get("status") == "FAIL"
                or study.get("status") == "FAIL" or native_failed):
            return {}, {'status': 'FAIL', 'detail': f'source-bound {kind} study native execution failed', 'result': str(path)}
        if record.get("status") != "PASS" or study.get("status") != "PASS":
            reasons.append(f"{kind} study has no completed measurement result")
            continue
        actual = measured_log(transcript)
        expected = record.get("measurements") or {}
        required = bindings.get("measurements") or {}
        if (not required or any(key not in actual for key in required)
                or any(actual.get(key) != value for key, value in expected.items())):
            reasons.append(f"{kind} study measurements differ from its native transcript")
            continue
        comparison_inputs = {"study_result": {'path': str(path.resolve())},
            **{f"study_log:{i}": {'path': e['log']}
               for i, e in enumerate(executions)}}
        if isinstance(source, dict) and source.get("path"):
            comparison_inputs["study_source"] = {key: source[key] for key in ('path',)}
        declaration = net.parent / "measurement_studies.json"
        if declaration.is_file():
            declared = json.loads(declaration.read_text())
            declared = declared.get("studies", []) if isinstance(declared, dict) else declared
            if isinstance(declared, list) and any(isinstance(row, dict) and row.get("result")
                    and (project / row["result"]).resolve() == path.resolve() for row in declared):
                comparison_inputs["study_declaration"] = {'path': str(declaration)}
        completed.append(({key: actual[key] for key in required}, {'source': 'A07 native measurement study', 'result': str(path), 'native_inputs': views, 'bindings': bindings, 'comparison_inputs': comparison_inputs, 'reused': True, 'scope': record.get('scope')}))
    if completed:
        values, state = completed[0]
        if len(completed) > 1:
            state['additional_studies'] = completed[1:]
        if reasons:
            state['incomplete_studies'] = reasons
        return values, state
    return {}, {"detail": "no current completed source-bound OP measurement study; " +
                "; ".join(dict.fromkeys(reasons or ["no adopted OP analysis"]))}


def _pre_layout_measurements(project: Path, name: str, cfg: dict) -> tuple[dict, dict]:
    """Consume measured source-bound nominal state; never launch a PRE run."""
    import analog_real_corner_sweep as ars
    bdir, _ = _paths(project, name)
    net, tb = bdir / f"{name}.sp", bdir / f"tb_{name}.sp"
    if not net.is_file():
        return {}, {"detail": "pre-layout circuit input is absent"}
    from analog_native_sim import _config, _testbench_inputs_path, _declared_testbench
    selected = cfg.get("_pre_testbench_config")
    if not isinstance(selected, dict):
        selected = _config({"config": _read(project / "input/analog_flow.json")}, {"name": name}, "A07")
    try:
        declaration = _testbench_inputs_path(project, name, selected)
    except ValueError as exc:
        return {}, {"detail": "no completed source-bound A07: " + str(exc)}

    def measured_log(text: str, duplicates: dict | None = None) -> dict:
        if any(ars._scan_analysis_failures(text)) or re.search(
                r"(?im)\bfatal(?: error)?\b|\bsimulation(?:\(s\)|s)?\s+aborted\b|\btimestep too small\b", text):
            return {}
        text = ars._FORK_JSON_NOTICE_RE.sub("", text.replace("\r", "\n"))
        native_counts = Counter(key.lower() for key in re.findall(r"(?m)^[ \t]*([A-Za-z_]\w*)[ \t]*=", text))
        counts = native_counts.copy()
        readings = defaultdict(list)
        for key, value in ars._NATIVE_MEAS_RE.findall(text):
            readings[key.lower()].append(float(value))
        for line in ars._MEAS_LINE_RE.finditer(text):
            # MEAS is a fallback summary. An echo of a native row is not a
            # second measurement and cannot repair a damaged native row.
            counts.update(key.lower() for key in re.findall(r"\b([A-Za-z_]\w*)[ \t]*=", line[1])
                          if key.lower() not in native_counts)
            for key, value in re.findall(ars._KV_RE.pattern + r"(?=\s|$)", line[1]):
                if key.lower() not in native_counts:
                    readings[key.lower()].append(float(value))
        values = {}
        for key, candidates in readings.items():
            finite = [value for value in candidates if math.isfinite(value)]
            if counts[key] > 1 and duplicates is not None:
                duplicates[key] = finite
            elif counts[key] == 1 and finite:
                values[key] = finite[0]
        return values

    current_only = cfg.get("_current_pre_only") is True
    candidates = []
    if isinstance(cfg.get("_pre_result"), dict):
        candidates.append(cfg["_pre_result"])
    if not current_only:
        state = _read(project / "reports" / "analog_native" / "status.json")
        candidates += [row for row in state.get("steps", []) if isinstance(row, dict)
                       and row.get("step") == "A07" and row.get("block") == name]
    study = _pre_measurement_study(project, net, candidates, measured_log) if declaration is None else None
    if study is not None:
        return study
    if declaration is None and not tb.is_file():
        return {}, {"detail": "pre-layout canonical testbench input is absent"}
    refusal_reasons = []
    for record in candidates:
        bound = record.get("input_views") or {}
        consumed = record.get("native_inputs")
        expected_tb = tb
        if declaration is not None:
            try:
                if not isinstance(consumed, dict) or not isinstance(consumed.get("testbench"), dict):
                    raise ValueError("declared testbench PRE inputs were not recorded")
                expected_tb = Path(consumed["testbench"]["path"])
                text, declared_views = _declared_testbench(project, name, selected, expected_tb.parent)
                if (text != expected_tb.read_text() or any(consumed.get(role) != view
                        for role, view in declared_views.items())):
                    raise ValueError("declared testbench PRE inputs changed")
            except (OSError, ValueError, KeyError, TypeError) as exc:
                refusal_reasons.append(str(exc))
                continue
        if consumed is not None:
            if not isinstance(consumed, dict) or any(
                    not isinstance(consumed.get(role), dict)
                    or Path(str(consumed[role].get("path", ""))).resolve() != path.resolve()
                    for role, path in (("netlist", net), ("testbench", expected_tb))):
                refusal_reasons.append("recorded nominal netlist/testbench differs from the canonical PRE comparison")
                continue
            if any((not isinstance(view, dict) or not view.get('path') or (not Path(view['path']).is_file()) for view in consumed.values())):
                refusal_reasons.append("recorded consumed nominal input changed or is absent")
                continue
        # The record already inventories the staged models; consume those
        # same bytes, without broadening into unrelated document currentness.
        models = [Path(path) for path in bound
                  if "/input/pdk/" in str(path)]
        if any((not path.is_file() for path in models)):
            continue
        for execution in record.get("executions", []):
            if execution.get("returncode") != 0:
                continue
            if consumed is None:
                # Older records hashed canonical files whether or not that TB
                # ran. Reuse needs the actual captured ngspice command too.
                argv = execution.get("argv")
                if (not isinstance(argv, list) or len(argv) < 3
                        or Path(str(argv[-3])).name != "ngspice" or argv[-2] != "-b"):
                    refusal_reasons.append("legacy A07 execution does not identify the canonical testbench")
                    continue
                actual_deck = Path(str(argv[-1]))
                if not actual_deck.is_absolute():
                    actual_deck = Path(execution.get("cwd") or project) / actual_deck
                if actual_deck.resolve() != tb.resolve():
                    refusal_reasons.append("legacy A07 executed a different testbench from the canonical PRE comparison")
                    continue
            if execution.get("stdout_path"):
                # A07 records ngspice's -o stream as an existing output.
                # NativeCommands.log captures a different stdout/stderr stream.
                path = Path(execution["stdout_path"])
                if str(path) not in (execution.get("outputs") or []):
                    refusal_reasons.append("nominal ngspice log was not published by the recorded execution")
                    continue
                if current_only and not path.resolve().is_relative_to(project.resolve()):
                    from vibeic_temp import current_run
                    if not path.resolve().is_relative_to(current_run().resolve()):
                        refusal_reasons.append("nominal ngspice log is outside the project and current run")
                        continue
                if not path.is_file():
                    continue
            else:
                if current_only:
                    refusal_reasons.append("nominal execution did not publish its ngspice output")
                    continue
                path = Path(execution.get("log") or execution.get("log_path") or "")
                if not path.is_file():
                    continue
            duplicates = {}
            values = measured_log(path.read_text(errors="replace"), duplicates)
            # Read the actual native transcript, even when nominal acceptance
            # was NOT_MEASURED because other required metrics were absent.
            if values or duplicates:
                state = {'log': str(path), 'reused': True}
                if duplicates:
                    state['duplicate_measurements'] = duplicates
                if declaration is not None:
                    return values, {**state, 'source': 'A07 declared testbench', 'native_inputs': consumed}
                return values, {**state, 'source': 'A07'}

    # Compare the unmodified nominal run separately from sizing variants.
    retained_path = bdir / "corner_results.json"
    retained = _read(retained_path)
    if declaration is None and not current_only:
        for row in retained.get("all_runs", []):
            if not isinstance(row, dict) or not row.get("ok") or row.get("partial_measurement"):
                continue
            # Only the native no-knob nominal run is comparable to the
            # canonical post-layout testbench; do not select a best-sized arm.
            if row.get("knob") != "__noop__":
                continue
            path = project / str(row.get("ngspice_log") or "__missing_native_log__")
            if path.is_file():
                values = measured_log(path.read_text(errors="replace"))
                if values:
                    return values, {'source': 'corner_results nominal run', 'record': str(retained_path), 'log': str(path), 'reused': True}
    detail = "no completed source-bound A07 or retained nominal pre-layout measurement"
    if refusal_reasons:
        detail += "; " + "; ".join(dict.fromkeys(refusal_reasons))
    return {}, {"detail": detail}


def _resim(project: Path, name: str, container: str, image: str, pdk: str,
           cfg: dict) -> dict:
    import analog_a7_post_layout_emit as a7
    import analog_real_corner_sweep as ars
    import ams_analysis_select
    import analog_meas_from_spec_gen as meas
    from analog_native_flow import NativeCommands
    from analog_native_sim import (_attempt, _context_rows, _context_coverage, MEASURED_STATES,
                                   _measurement_requirements, _method_matches)
    from corner_yield_vs_spec_check import _spec_limits, _violates

    bdir, work = _paths(project, name)
    current_only = "_current_extraction" in cfg
    extraction = cfg["_current_extraction"] if current_only else _read(work / "A13.json")
    extraction_report = extraction.get("current_report", work / "A13.json")
    data = extraction.get("metrics")
    data = data if isinstance(data, dict) else {}
    net, tb = bdir / f"{name}.sp", bdir / f"tb_{name}.sp"
    gds = bdir / f"{name}.gds"
    if extraction.get("status") != "PASS" or not all(p.is_file() for p in (net, gds)):
        return _result("NOT_MEASURED", "post-layout performance requires A13 extraction and the source circuit")
    corners = data.get("corners") or []
    if not isinstance(corners, list) or not corners:
        return _result("NOT_MEASURED", "A13 measured no extraction corner")
    missing_extraction = False
    if current_only:
        outputs = extraction.get("outputs")
        published = {project / path for path in outputs or []
                     if isinstance(path, str) and Path(path).suffix == ".spice"}
        valid_corners = [corner for corner in corners if isinstance(corner, dict)
                         and isinstance(corner.get("style"), str) and corner["style"]
                         and isinstance(corner.get("extracted_netlist"), str) and corner["extracted_netlist"]]
        missing_extraction = len(valid_corners) != len(corners) or published != {
            project / corner["extracted_netlist"] for corner in valid_corners}
        corners = valid_corners
    # Repeated entries share one simulation path. Run an identical entry once
    # to preserve a measured failure, but never choose between conflicting inputs.
    unique_corners, duplicate_corners, conflicting_corners = {}, set(), set()
    for corner in corners:
        slug = a7._style_slug(corner["style"])
        if slug in unique_corners:
            duplicate_corners.add(slug)
            if unique_corners[slug] != corner:
                conflicting_corners.add(slug)
        else:
            unique_corners[slug] = corner
    corners = [corner for slug, corner in unique_corners.items() if slug not in conflicting_corners]
    if not corners:
        return _result("NOT_MEASURED", "A13 extraction corners conflict",
                       metrics={"duplicate_extraction_corners": sorted(duplicate_corners)})
    pre, pre_state = _pre_layout_measurements(project, name, cfg)
    if not pre and not pre_state.get("duplicate_measurements"):
        return _result(pre_state.get("status", "NOT_MEASURED"), pre_state["detail"], metrics={"pre": pre_state})
    study_pre = pre_state.get("source") == "A07 native measurement study"
    declared_pre = pre_state.get("source") == "A07 declared testbench"
    consumed_inputs = ({"pre:" + role: view for role, view in
        {**pre_state["native_inputs"], **pre_state.get("comparison_inputs", {})}.items()}
        if study_pre or declared_pre else {})
    if study_pre or declared_pre:
        consumed_inputs.update({role: {'path': str(path)} for role, path in
            (("extraction_record", extraction_report), ("layout", gds))})
    if declared_pre:
        consumed_inputs["pre:log"] = {'path': pre_state['log']}
    primary_pre, primary_state = pre, pre_state
    study_cases = [(pre, pre_state)] + list(pre_state.get("additional_studies", []))
    multiple_studies = len(study_cases) > 1
    contextual_studies = study_pre and (multiple_studies or any(
        str((study["bindings"].get("analysis") or {}).get("kind", "")).upper() != "OP"
        for _, study in study_cases))
    for index, (_, study) in enumerate(study_cases[1:], 1):
        consumed_inputs.update({f"pre:study:{index}:" + role: view for role, view in
            {**study["native_inputs"], **study.get("comparison_inputs", {})}.items()})
    for _, study in study_cases:
        if study_pre and any(re.search(r"(?i)\b(?:v(?:db|p|m)?|i)\([^)]*\bxdut[.:]",
                str(binding.get("expression", "")))
                for binding in study["bindings"]["measurements"].values()):
            return _result("NOT_MEASURED", "post-layout study requires a mapped internal DUT probe",
                           metrics={"pre": study})
    rows, records, outputs = [], [], []
    duplicate_drift_rows = []
    attributed_by_style = {}
    methods_by_style = {}
    analyses_by_style = {}
    ports = a7.subckt_ports(net.read_text(), name)
    if not ports:
        return _result("FAIL", "source netlist declares no block subcircuit")
    source = _read(bdir / "spec.json")
    limits = _spec_limits(source)
    _analyses, mapping = ams_analysis_select.select(source)
    normalize = lambda key: ars.normalize_spec_label(key) or str(key).casefold()
    typed_rc, typed_summary, _typed_deck = meas.run(bdir / "spec.json")
    typed = typed_summary.get("emitted", []) if typed_rc == 0 else []
    required_outputs = ({ars.normalize_spec_label(row["key"]) for row in mapping
                         if ars.normalize_spec_label(row["key"]) is not None}
                        | {normalize(row["key"]) for row in typed})
    # The selector owns ordinary performance outputs; only the validated public
    # generator result owns custom outputs. Refused or untyped source rows are
    # operating conditions, not post-layout measurements.
    limits = {normalize(key): bound for key, bound in limits.items()
              if normalize(key) in required_outputs}
    if not limits:
        return _result("NOT_MEASURED", "post-layout acceptance has no declared numeric spec bounds")
    runner = (NativeCommands(project, _attempt(project, "A14", name), container, image)
              if not study_pre else None)
    for study_index, (pre, pre_state), corner in (
            (index, case, corner) for index, case in enumerate(study_cases) for corner in corners):
        source_tb = Path(pre_state["native_inputs"]["testbench"]["path"]) if study_pre or declared_pre else tb
        extracted = Path(corner["extracted_netlist"])
        if current_only:
            extracted = project / extracted
        if current_only and (extracted not in published or not extracted.is_file()
                             or not extracted.resolve().is_relative_to(work.resolve())):
            missing_extraction = True
            continue
        if not extracted.is_file():
            return _result("NOT_MEASURED", "extracted SPICE changed since A13")
        slug = a7._style_slug(corner["style"])
        raw = extracted.read_text(errors="replace")
        destination = work / "measurement_studies" / slug / uuid.uuid4().hex if study_pre else work
        destination.mkdir(parents=True, exist_ok=True)
        post_net = destination / f"{name}_post_{slug}.sp"
        try:
            body, mapping = a7.post_layout_netlist(name, ports, raw,
                a7.model_binding_lines(net.read_text(), bdir, destination))
        except ValueError as exc:
            if not current_only:
                raise
            missing_extraction = True
            records.append({"style": corner["style"], "missing": [str(exc)], "violations": [],
                            "missing_pre": [], "not_comparable": [], "lost_post": []})
            continue
        post_net.write_text(body)
        rp, ri = a7.rcx_nets(raw, name, connected_ports_only=True)
        post_text, dropped = a7.remap_probes(
            a7.post_layout_testbench(source_tb.read_text(), name, post_net.name, source_tb.parent, destination),
            name, rp, ri, mapping)
        post_tb = destination / f"tb_{name}_post_{slug}.sp"
        atomic_write_text(post_tb, post_text)
        study_meta = None
        duplicate_post = {}
        if study_pre:
            import analog_bound_measurements as measurements
            from analog_native_flow import NativeCommands
            runner = NativeCommands(project, destination, container, image)
            state = measurements.run_measurements(project, post_net, post_tb,
                pre_state["bindings"], destination, runner)
            state["native_inputs"]["bindings"] = pre_state["native_inputs"]["bindings"]
            source_binding = pre_state["bindings"].get("source") or {}
            checked = {"bindings": state["native_inputs"]["bindings"]}
            if isinstance(source_binding, dict) and source_binding.get("path"):
                checked["source"] = source_binding
            result_path = destination / "result.json"
            _write(result_path, _portable_measurement_state(project, state))
            study_meta = {'result': _portable_path(project, str(result_path)), 'pre_result': _portable_path(project, pre_state['result']), 'native_inputs': _portable_native_views(project, state['native_inputs'])}
            consumed_inputs["extracted:" + slug] = {'path': str(extracted)}
            prefix = f"post:{slug}:study:{study_index}:" if multiple_studies else f"post:{slug}:"
            consumed_inputs.update({prefix + role: view
                                    for role, view in state["native_inputs"].items()})
            consumed_inputs[prefix + "result"] = {'path': str(result_path)}
            consumed_inputs.update({prefix + f"log:{i}": {'path': e['log']}
                for i, e in enumerate(state.get("executions", [])) if e.get("log")})
            post_tb = Path(state["native_inputs"]["deck"]["path"])
            post = state.get("measurements") or {}
            ok = state.get("status") == "PASS"
            outputs += [post_net, result_path] + [Path(path) for path in state.get("outputs", []) if path]
            logpath = next((Path(e["log"]) for e in state.get("executions", []) if e.get("log")), result_path)
        else:
            ok, post, log, state = ars._run_ngspice(container,
                str(post_tb), cwd=str(post_tb.parent), deck_text=post_tb.read_text(),
                run_to_completion=True, run=runner)
            logpath = post_tb.with_suffix(".ngspice.log")
            atomic_write_text(logpath, log or "")
            outputs += [post_tb, logpath]
            # The scalar parser keeps the last occurrence of a native row.
            # A repeated answer cannot satisfy coverage or erase a violation.
            text = ars._FORK_JSON_NOTICE_RE.sub("", (log or "").replace("\r", "\n"))
            counts = Counter(key.casefold() for key in
                             re.findall(r"(?m)^[ \t]*([A-Za-z_]\w*)[ \t]*=", text))
            duplicate_post = {
                key: [] for key, count in counts.items()
                if count > 1 and (key in limits or key in pre)
            }
            nulled = {key.casefold() for key in state.get("nulled_metrics", ())}
            for label, answer in ars._NATIVE_MEAS_RE.findall(text):
                key = label.casefold()
                if key in duplicate_post and key not in nulled and math.isfinite(value := float(answer)):
                    duplicate_post[key].append(value)
            if duplicate_post:
                post = post.copy()
                for label in list(post):
                    key = label.casefold()
                    if key in duplicate_post:
                        value = post.pop(label)
                        if value is not None and value not in duplicate_post[key]:
                            duplicate_post[key].append(value)
            if declared_pre:
                consumed_inputs.update({"post:" + slug + ":startup:" + str(i):
                    {'path': path}
                    for i, path in enumerate(runner.native_inputs)})
                consumed_inputs.update({"post:" + slug + ":" + role: {'path': str(path)}
                    for role, path in (("testbench", post_tb), ("netlist", post_net),
                                       ("log", logpath), ("extracted", extracted))})
        if not ok:
            execution = state.get("native_execution") or {}
            if execution.get("returncode") == 127:
                return _result("NOT_MEASURED", "A14_RESIM_EXECUTION_UNAVAILABLE: "
                    + ("container " + container if container else "LOCAL")
                    + ": " + execution.get("stderr", ""), outputs,
                    metrics={"pre": pre_state, "simulation": state, "corners": records})
            status = state["status"] if study_pre else ("NOT_MEASURED" if (
                state.get("stopped") or state.get("progress_stalled") or _interrupted(state.get("rc"))) else "FAIL")
            if study_meta:
                records.append({"style": corner["style"], "native_measurement_study": study_meta,
                                "simulation": state})
            detail = f"native resimulation failed: {logpath}"
            if execution.get("stderr"):
                detail += "; " + ("container " + container if container else "LOCAL") + ": " + execution["stderr"]
            return _result(status, detail, outputs,
                           metrics={"pre": pre_state, "simulation": state, "corners": records},
                           **({"native_inputs": consumed_inputs} if study_pre or declared_pre else {}))
        declared = pre_state["bindings"]["measurements"] if study_pre else a7.declared_measurements(source_tb.read_text())
        absent_pre = [m for m in declared if pre.get(m) is None]
        lost = []
        supply, margin = a7._declared_rail_reference(source_tb.read_text())
        compared = a7.compare(pre, post, corner["style"],
                              dropped, lost, supply, margin)
        for key, values in duplicate_post.items():
            if pre.get(key) is not None and key not in dropped:
                for value in values:
                    duplicate_drift_rows.extend(a7.compare({key: pre[key]}, {key: value},
                                                           corner["style"], rail_supply_v=supply,
                                                           rail_margin_fraction=margin))
        for key, values in pre_state.get("duplicate_measurements", {}).items():
            # Ambiguous PRE rows earn no coverage. A later answer cannot erase
            # an already observed violation under the original drift bound.
            for value in values:
                duplicate_drift_rows.extend(a7.compare(
                    {key: value}, post, corner["style"], dropped, [], supply, margin))
        if multiple_studies:
            for row in compared:
                row["study"] = _portable_path(project, pre_state["result"])
                row["name"] += f":study:{study_index}"
        rows += compared
        if contextual_studies:
            bindings = pre_state["bindings"]
            kind = str((bindings.get("analysis") or {}).get("kind", "")).upper()
            contextual = {"measurements": {key: {**binding, "analysis": kind}
                for key, binding in bindings["measurements"].items()}}
            attributed = _context_rows(bdir / "spec.json", contextual, post)
            style = corner["style"]
            attributed_by_style.setdefault(style, []).extend(attributed)
            methods_by_style.setdefault(style, []).extend(
                {"label": row["name"], "native": True,
                 **contextual["measurements"][row["label"]]}
                for row in attributed if row["status"] in MEASURED_STATES)
            analyses_by_style.setdefault(style, set()).add("." + kind.lower())
            missing = []
            violated = [row["label"] for row in attributed if row["violation"]]
        else:
            attributed = []
            missing = [key for key in limits if post.get(key) is None]
            violated = [key for key, lim in limits.items() if post.get(key) is not None and
                        (not math.isfinite(post[key]) or _violates(post[key], lim["min"], lim["max"]))]
            violated.extend(key for key, values in duplicate_post.items() if key in limits and
                            any(not math.isfinite(value) or
                                _violates(value, limits[key]["min"], limits[key]["max"])
                                for value in values))
        records.append({'style': corner['style'], 'post_testbench': _portable_path(project, str(post_tb)), 'post_netlist': _portable_path(project, str(post_net)), 'measurements': post, 'missing': missing, 'violations': violated, 'not_comparable': dropped, 'missing_pre': absent_pre, 'lost_post': lost})
        if contextual_studies:
            records[-1]["attributed_measurements"] = attributed
        if duplicate_post:
            records[-1]["duplicate_measurements"] = duplicate_post
        if study_meta:
            records[-1]["native_measurement_study"] = study_meta
        elif state.get("native_execution"):
            records[-1]["simulation"] = state
    from analog_a7_post_layout_resim_check import _check_specs
    incomplete_context = False
    if contextual_studies:
        requirements, _ = _measurement_requirements(bdir / "spec.json")
        for style in attributed_by_style:
            coverage, _ = _context_coverage(bdir / "spec.json", methods_by_style[style],
                attributed_by_style[style], analyses_by_style[style])
            incomplete_context |= not bool(coverage["source_measurement_coverage"]["required"])
            incomplete_context |= any(row["status"] not in MEASURED_STATES and
                _method_matches(requirements.get(row["name"], {}), row)
                for row in attributed_by_style[style])
            missing = sorted(set(coverage["source_measurement_coverage"]["missing"])
                             | set(coverage["analysis_coverage"]["missing"]))
            for record in records:
                if record["style"] == style:
                    record["missing"] = missing

    deltas, _ = _check_specs(rows)
    duplicate_deltas, _ = _check_specs(duplicate_drift_rows)
    from flow_engine import document_value
    drift_target = cfg.get("max_delta_pct")
    if drift_target is None:
        drift_target = document_value(project, {"metric": "pre_post_max_delta_pct"})
    measured_failure = any(c["violations"] for c in records) or (drift_target is not None and any(
        d > drift_target for d in (*deltas, *duplicate_deltas)))
    incomplete = (missing_extraction or bool(duplicate_corners) or incomplete_context
                  or bool(primary_state.get("incomplete_studies"))
                  or bool(primary_state.get("duplicate_measurements"))
                  or not rows or any(c["missing"] or c["missing_pre"] or c["not_comparable"] or c["lost_post"]
                                     or c.get("duplicate_measurements") for c in records))
    status = "FAIL" if measured_failure else "NOT_MEASURED" if incomplete else "PASS"
    return _result(status, "post-layout native performance and pre/post comparison",
                   outputs, metrics={"pre": {**primary_state, "measurements": primary_pre},
                                     "corners": records, "specs": rows,
                                     "max_delta_pct": max(deltas) if deltas else None,
                                     **({"duplicate_extraction_corners": sorted(duplicate_corners)}
                                        if duplicate_corners else {}),
                                     **({"duplicate_comparisons": duplicate_drift_rows}
                                        if duplicate_drift_rows else {}),
                                     **({"incomplete_extraction": True} if missing_extraction else {}),
                                     "missing_document_targets": ["pre_post_delta_pct"] if drift_target is None else []},
                   **({"native_inputs": _portable_native_views(project, consumed_inputs)}
                      if study_pre or declared_pre else {}))


def _statistics(project: Path, name: str, container: str, image: str, pdk: str,
                cfg: dict) -> dict:
    import analog_mc_yield_run as mc
    import analog_a7_post_layout_emit as a7
    import shutil

    bdir, work = _paths(project, name)
    if "_current_postlayout" in cfg:
        prior = cfg["_current_postlayout"]
    else:
        prior = _read(work / "A14.json").get("metrics")
    corners = (prior or {}).get("corners") or []
    n = cfg.get("samples")
    if not isinstance(n, int) or isinstance(n, bool) or n < 2:
        return _result("NOT_MEASURED", "post-layout statistics requires a declared sample count of at least two "
                       "(a spread or yield over one sample is not a statistic)", missing_inputs=["samples"])
    if not corners:
        return _result("NOT_MEASURED", "no extracted post-layout testbench from A14",
                       missing_inputs=["A14.metrics.corners"])
    spec = bdir / "spec.json"
    if not spec.is_file():
        return _result("NOT_MEASURED", f"post-layout statistics source limits absent: {spec}",
                       missing_inputs=[str(spec)])
    reports = []
    style_counts = {style: sum(row.get("style") == style for row in corners)
                    for style in {row.get("style") for row in corners}}
    for index, corner in enumerate(corners):
        producer_root = _transferred_project_root(project, work, corner.get("post_testbench") or "")
        deck = (_transferred_path(project, producer_root, corner.get("post_testbench") or "")
                if producer_root is not None else None)
        if deck is None or not deck.is_file():
            return _result("NOT_MEASURED",
                           f"post-layout testbench absent or foreign: {corner.get('post_testbench')}")
        post_net = _transferred_path(project, producer_root, corner.get("post_netlist") or "")
        if post_net is None or not post_net.is_file():
            return _result("NOT_MEASURED", "post-layout circuit/testbench changed since A14")
        study_meta = corner.get("native_measurement_study")
        if study_meta:
            import analog_bound_measurements as measurements
            result_path = _transferred_path(project, producer_root,
                                            study_meta.get("result") or "__missing_post_study__")
            if result_path is None:
                return _result("NOT_MEASURED", "post-layout measurement-study receipt is foreign")
            state = _read(result_path)
            views = _transferred_native_views(project, producer_root,
                study_meta.get("native_inputs") or state.get("native_inputs"))
            if (not result_path.is_file() or views is None):
                return _result("NOT_MEASURED", "post-layout measurement-study inputs changed since A14")
            source = (state.get("bindings") or {}).get("source") or {}
            if isinstance(source, dict) and source.get("path"):
                source_path = _transferred_path(project, producer_root, source["path"])
                if source_path is None or not source_path.is_file():
                    return _result("NOT_MEASURED", "post-layout measurement-study source conditions changed since A14")
        # The existing MC producer discovers its runnable deck. Give it an
        # isolated study containing exactly the extracted deck, so it cannot
        # silently choose the earlier schematic TB or replace pre-layout MC.
        study = work / "statistics" / a7._style_slug(corner["style"])
        if style_counts[corner["style"]] > 1:
            study = study / f"study-{index}"
        target = study / "phase3" / "analog" / name
        target.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(bdir / "spec.json", target / "spec.json")
        for dirname in ("input", "phase1"):
            source = project / dirname
            dest = study / dirname
            if source.exists() and not dest.exists():
                dest.symlink_to(source, target_is_directory=True)
        # Relative includes in the extracted TB must keep referring to their
        # actual producing files after the MC producer moves the deck again.
        include_re = re.compile(r"(?im)^(\s*\.(?:include|lib)\s+)([^\s]+)")
        def relocated_include(match, source_dir, aliases=None):
            token = match[2].strip("\"'")
            path = (_transferred_path(project, producer_root, token)
                    if Path(token).is_absolute() else (source_dir / token).resolve())
            if path is None:
                return match[0]
            path = (aliases or {}).get(path, path)
            return match[1] + str(path)
        staged_net = target / post_net.name
        staged_net.write_text(include_re.sub(
            lambda match: relocated_include(match, post_net.parent), post_net.read_text()))
        text = include_re.sub(lambda match: relocated_include(
            match, deck.parent, {post_net.resolve(): staged_net.resolve()}), deck.read_text())
        staged_deck = target / f"tb_{name}.sp"
        staged_deck.write_text(text)
        if study_meta:
            expected = measurements.consumed_input_views(project, staged_deck)
            received = {str(Path(view["path"]).resolve())
                        for role, view in views.items() if role.startswith("include:")}
            for view in expected.values():
                path = Path(view["path"]).resolve()
                if path == staged_net.resolve():
                    continue  # derived only after the sealed source netlist passed its hash check above
                if str(path) not in received:
                    return _result("NOT_MEASURED",
                        "post-layout consumed model/include inputs changed since A14")
            validation_inputs = dict(expected)
            validation_inputs["deck"] = {'path': str(staged_deck)}
        result = mc.run_block(study, name, container, pdk, n)
        coverage = mc._source_yield_coverage(project, str(spec.relative_to(project)),
                                              result.get("spec_yield") or {}, n)
        report = {"style": corner["style"], **result, "source_coverage": coverage}
        if style_counts[corner["style"]] > 1:
            report["post_testbench"] = corner["post_testbench"]
        reports.append(report)
    failed = any(r.get("verdict") == "FAIL" for r in reports)
    joint_samples_missing = any(count > 1 for count in style_counts.values())
    measured = bool(reports) and not joint_samples_missing and all(
        r.get("verdict") == "PASS" and r.get("mc_runs") == n and
        r["source_coverage"]["required"] and not r["source_coverage"]["missing"]
        for r in reports)
    return _result("FAIL" if failed else "PASS" if measured else "NOT_MEASURED",
                   ("separate study samples do not establish joint yield" if joint_samples_missing
                    else "existing Monte Carlo producer ran on extracted post-layout decks"),
                   [str(work / "statistics")], metrics={"corners": reports, "samples": n})


def _reliability(project: Path, name: str, container: str, image: str, pdk: str,
                 cfg: dict) -> dict:
    """Execute the supplied mission deck; consume real thermal/EM reports."""
    import analog_real_corner_sweep as ars
    import _designs_root as dr
    import corner_yield_vs_spec_check as limits
    import thermal_screen_check as thermal
    import em_current_density_check as em
    import ir_drop_budget_check as ir
    import aging_derate_sta_check as aging
    import analog_bound_measurements as measurements

    _, work = _paths(project, name)
    work.mkdir(parents=True, exist_ok=True)
    records = {}
    outputs = []
    missing_inputs = []
    native_inputs = {}
    def remember(role, path):
        if path.is_file():
            native_inputs[role] = {'path': str(path.resolve())}
    remember("reliability_inputs", project / "phase3/analog" / name / "reliability_inputs.json")
    deck = project / str(cfg.get("deck") or "__missing_mission_deck__")
    spec = project / str(cfg.get("spec") or "__missing_reliability_spec__")
    bounds = limits._spec_limits(_read(spec))
    mission_missing = (["mission.deck"] if not deck.is_file() else []) + (
        ["mission.spec"] if not bounds else [])
    if not mission_missing:
        remember("mission_deck", deck)
        remember("mission_spec", spec)
        native_inputs.update(measurements.consumed_input_views(project, deck))
        execution_deck = deck
        convergence = {"enabled": False}
        if cfg.get("op_convergence") is True:
            derived, convergence = _a16_op_convergence_deck(deck.read_text())
            execution_deck = work / f"reliability-op-{uuid.uuid4().hex}.sp"
            atomic_write_text(execution_deck, derived)
            remember("mission_execution_deck", execution_deck)
            outputs.append(execution_deck)
        elif cfg.get("op_convergence") not in (None, False):
            raise ValueError("A16 op_convergence must be true or false")
        host = dr.resolve_host_root(project, container)
        ok, values, log, sim = ars._run_ngspice(container,
            ars._container_path(container, host, execution_deck),
            deck_text=execution_deck.read_text(),
            run_to_completion=True)
        logfile = work / f"reliability-{uuid.uuid4().hex}.ngspice.log"
        logfile.write_text(log or "")
        outputs.append(logfile)
        missing = [key for key in bounds if values.get(key) is None]
        bad = [key for key, lim in bounds.items() if values.get(key) is not None and
               (not math.isfinite(values[key]) or limits._violates(values[key], lim["min"], lim["max"]))]
        status = "FAIL" if bad or (not ok and not sim.get("stopped")) else (
            "PASS" if ok and bounds and not missing else "NOT_MEASURED")
        records["mission"] = {"status": status, "measurements": values,
                              "violations": bad, "missing": missing,
                              "simulation": sim, "op_convergence": convergence}
    else:
        missing_inputs.extend(mission_missing)
        records["mission"] = {"status": "NOT_MEASURED",
            "detail": "mission/stress inputs absent: " + ", ".join(mission_missing),
            "missing_inputs": mission_missing,
            "deck": str(deck) if cfg.get("deck") else None,
            "spec": str(spec) if cfg.get("spec") else None}
    # These existing programs evaluate supplied native reports; they do not
    # invent a thermal solution, an EM current or an aging corner.
    for key, module in (("thermal", thermal), ("ir", ir), ("em", em), ("aging", aging)):
        setting = cfg.get(key) or {}
        if key == "em" and "cases" in setting:
            import analog_native_em
            measured = analog_native_em.run(project, name, setting, container=container)
            records[key] = {"status": measured["status"], "result": measured}
            outputs.extend(Path(path) for path in measured.get("outputs", []))
            native_inputs.update({"interconnect:" + role: view for role, view in
                                  measured.get("native_inputs", {}).items()})
            for index, path in enumerate(measured.get("outputs", [])):
                remember("interconnect_output:" + str(index), Path(path))
            continue
        report = project / str(setting.get("report") or f"__missing_{key}_report__")
        if not report.is_file():
            feature = "requires_" + key
            if not setting and (cfg.get("_features") or {}).get(feature) is False:
                records[key] = {"status": "NOT_APPLICABLE", "detail":
                    f"the design declares {feature}=false; no {key} evidence was supplied",
                    "applicability": {feature: False}}
                continue
            missing_inputs.append(f"{key}.report")
            records[key] = {"status": "NOT_MEASURED", "detail": f"native {key} report absent"}
            continue
        remember(key + "_report", report)
        result_path = work / f"reliability_{key}-{uuid.uuid4().hex}.json"
        argv = [str(report), "--json", str(result_path)]
        for option, value in (setting.get("arguments") or {}).items():
            if value is False or value is None:
                continue
            if option == "assume_aging":
                continue  # A fresh report cannot be relabelled as aged evidence.
            argv.append("--" + option.replace("_", "-"))
            if value is not True:
                if option in ("die_source", "jmax", "tech_lef", "def_file", "pg_geometry", "fresh"):
                    path = project / value
                    remember(key + "_" + option, path)
                    argv.append(str(path))
                else:
                    argv.append(str(value))
        if key == "thermal":
            argv += ["--project", str(project)]
            if pdk:
                argv += ["--pdk", pdk]
        rc = module.main(argv)
        record = _read(result_path)
        records[key] = {"status": "PASS" if rc == 0 else "FAIL" if rc == 1 else "NOT_MEASURED",
                        "returncode": rc, "result": record}
        outputs.append(result_path)
    statuses = [r["status"] for r in records.values()]
    detail = "native mission/stress and thermal/IR/EM/aging evidence"
    if missing_inputs:
        detail += "; absent inputs: " + ", ".join(missing_inputs)
    return _result("FAIL" if "FAIL" in statuses else "NOT_MEASURED" if
                   "NOT_MEASURED" in statuses else "PASS", detail, outputs,
                   metrics=records, missing_inputs=missing_inputs, native_inputs=native_inputs)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("operation", choices=("pv", "extract", "resim", "statistics", "reliability"))
    parser.add_argument("project", type=Path)
    parser.add_argument("--block", required=True)
    parser.add_argument("--container", default="")
    parser.add_argument("--image", default="")
    parser.add_argument("--pdk", default="")
    settings = parser.add_mutually_exclusive_group()
    settings.add_argument("--settings", default="{}")
    settings.add_argument("--settings-file", type=Path)
    parser.add_argument("--json", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]*", args.block):
            raise ValueError("block is not a safe declared name")
        encoded = args.settings_file.read_text(encoding="utf-8") if args.settings_file else args.settings
        cfg = json.loads(encoded)
        if not isinstance(cfg, dict):
            raise ValueError("step settings must be an object")
        function = {"pv": _pv, "extract": _extract, "resim": _resim,
                    "statistics": _statistics, "reliability": _reliability}[args.operation]
        report = function(args.project.resolve(), args.block, args.container,
                          args.image, args.pdk, cfg)
    except (OSError, ValueError, KeyError, RuntimeError) as exc:
        report = _result("NOT_MEASURED", f"{args.operation} could not execute: {type(exc).__name__}: {exc}")
    _write(args.json, report)
    print(json.dumps(report, indent=2))
    return {"PASS": 0, "NOT_APPLICABLE": 0, "FAIL": 1, "NOT_MEASURED": 2}[report["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
