"""Connect analog physical rows to native State and earlier tool products."""
from __future__ import annotations

from decimal import Decimal
from math import isfinite
from pathlib import Path
import json
from types import SimpleNamespace
import vibeic_temp
from flow109_route_check import STEPS as ROUTE_CHECKS


NATIVE = {
    "die_floorplan_and_macros": {"steps": ["OpenROAD.Floorplan", "Odb.ManualMacroPlacement"]},
    "io_pad_ring_and_power_distribution": {"steps": ["OpenROAD.PadRing", "OpenROAD.GeneratePDN"]},
    "routed_candidate_physical_checks": {"steps": [*ROUTE_CHECKS, "KLayout.DRC", "Checker.KLayoutDRC",
                                                 "Magic.SpiceExtraction", "Checker.IllegalOverlap",
                                                 "Netgen.LVS", "Checker.LVS"]},
    "antenna_checks": {"steps": ["OpenROAD.CheckAntennas"]},
    "candidate_parasitic_extraction": {"steps": ["Magic.RCX"]},
    "candidate_electromigration": {"steps": ["VibeIC.EMCorners"], "imports": ["flow_em_corners"]},
    "stream_out": {"steps": ["Magic.StreamOut", "KLayout.StreamOut", "KLayout.XOR", "Checker.XOR"]},
    "final_geometry_rc_and_pex": {"steps": ["Magic.RCX"]},
    # The final physical rows run the same native steps as the chip's own
    # profile, on the analog State instead of a State built from digital RTL.
    "candidate_reliability_and_esd": {"steps": ["Magic.StreamOut", "Magic.SpiceExtraction",
                                                "Checker.IllegalOverlap", "VibeIC.ElectricalRules"],
                                      "imports": ["flow_ic_checks"]},
    "seal_ring_and_die_identification": {"steps": ["KLayout.SealRing", "VibeIC.DieCornerGuidelines"],
                                         "imports": ["flow_manual_guidelines"]},
    "metal_density_fill": {"steps": ["KLayout.Filler", "KLayout.Density", "VibeIC.DenserFill",
                                     "VibeIC.FillGuidelines"],
                           "imports": ["flow_density_topup", "flow_manual_guidelines"]},
    "final_physical_verification": {"steps": ["Magic.DRC", "KLayout.DRC", "Checker.MagicDRC", "Checker.KLayoutDRC",
                                              "VibeIC.WellSoftConnections", "Magic.SpiceExtraction",
                                              "Checker.IllegalOverlap", "Netgen.LVS", "Checker.LVS",
                                              "VibeIC.BondPadGuidelines"],
                                    "imports": ["flow_manual_guidelines", "flow_ic_checks"]},
    "final_perc_esd_and_latch_up": {"steps": ["VibeIC.ElectricalRules", "VibeIC.PercGeometry",
                                              "VibeIC.LatchupRules", "VibeIC.EsdTopology"],
                                    "imports": ["flow_ic_checks"]},
}


def _result(detail, *, metrics=None, reports=(), ran=False, status="NOT_MEASURED", reused=False):
    return {"status": status, "detail": detail, "metrics": metrics or {},
            "outputs": list(map(str, reports)), "native_ran": ran, "reused_native": reused}


def _current_result_owns(project, row, path):
    """Use the producer's report in this project's own attempt directory.

    A copied project can use the standard project relocation before a --from
    replay. A matching suffix alone cannot identify the producer's project.
    """
    project = Path(project).absolute()
    try:
        result = json.loads((project / "steps" / row / "result.json").read_text())
    except (OSError, ValueError):
        return False
    attempt = Path(path).absolute().parent
    if not isinstance(result, dict) or not any(attempt.is_relative_to(root) for root in (
            project / "reports/native", project / "steps" / row)):
        return False
    for field in ("reports", "outputs"):
        items = result.get(field)
        if isinstance(items, list) and any(
            (project / item).parent == attempt for item in items if isinstance(item, str)
        ):
            return True
    return False


def earlier_state_path(project, name, rejected=None):
    """Path of the nearest earlier native State (see _earlier_state), or None."""
    table = json.loads((Path(__file__).parents[1] / "flow/steps.json").read_text())["steps"]
    preceding = []
    for row in table:
        if row["name"] == name:
            break
        preceding.append(row["name"])
    return state_path_for_rows(project, reversed(preceding), rejected)


def state_path_for_rows(project, rows, rejected=None):
    """Find a live or current-result State in the given producer order."""
    for previous in rows:
        stored = [*(Path(project) / "reports/native").glob(f"*/{previous}/**/state_out.json"),
                  *(Path(project) / "steps" / previous).glob("**/state_out.json")]
        owned = [path for path in stored if _current_result_owns(project, previous, path)]
        if rejected is not None:
            rejected.extend((previous, path) for path in stored if path not in owned)
        live = list((vibeic_temp.current_run() / previous).glob("**/state_out.json"))
        states = sorted([*live, *owned], key=lambda path: path.stat().st_mtime_ns, reverse=True)
        if previous == "metal_density_fill" and not live and owned:
            # Relocation can rewrite a nested density probe last. Its State
            # lacks the core and seal metrics of the completed fill chain.
            attempt = next((p for p in states[0].parents if p.parent.name == previous), None)
            if attempt is not None:
                final = attempt / "vibeic_fillguidelines" / "state_out.json"
                if final in owned and final.with_name("config.json").is_file():
                    return final
        if previous == "candidate_signal_integrity" and not live and len(owned) > 1:
            # Relocation can rewrite StaSi last. Prefer the tool State that
            # matches NativeChain's final output in the same attempt.
            def si_order(path):
                final = path.parent.parent / "state_out.json"
                state = _read_json(path)
                if final in owned and (output := _read_json(final)):
                    return 2 if state == output else 0
                # Without that copy, SI adds only the published metrics to its input.
                before = _read_json(path.with_name("state_in.json"))
                emitted = _read_json(Path(project) / "steps" / previous / "result.json").get("native_metrics")
                if not isinstance(before.get("metrics"), dict) or not isinstance(emitted, dict) or not emitted:
                    return 0
                return 1 if state == dict(before, metrics=before["metrics"] | emitted) else 0

            states.sort(key=si_order, reverse=True)
        for path in states:
            if path.with_name("config.json").is_file():
                return path
    return None


def owned_state_view(project, row, state_path, view):
    """Resolve a producer-owned view inside the same native attempt.

    The existing State locator already selects a current-result or live
    State. A copied/relocated State may nevertheless retain a foreign view
    pathname. Require the actual view and State to inhabit the same
    selected producer attempt; no new receipt, digest or verdict.
    """
    if state_path is None or not isinstance(view, str) or not Path(view).is_absolute():
        return False
    project = Path(project).resolve()
    try:
        state = Path(state_path).resolve(strict=True)
        artifact = Path(view).resolve(strict=True)
        if not state.is_file() or not artifact.is_file():
            return False
        live = (vibeic_temp.current_run() / row).resolve()
        local = project / "steps" / row
        native = project / "reports/native"
        roots = [live, local]
        if state.is_relative_to(native):
            relative = state.relative_to(native)
            if len(relative.parts) >= 3 and relative.parts[1] == row:
                roots.append(native.joinpath(*relative.parts[:2]))
        for root in roots:
            if not state.is_relative_to(root):
                continue
            relative = state.relative_to(root)
            # Native adapters publish under a unique native_* attempt,
            # with sibling native steps beneath it. Direct retained State
            # may be at the row's own root.
            attempt = root / relative.parts[0] if len(relative.parts) > 1 else root
            if artifact.is_relative_to(attempt):
                return True
    except (OSError, ValueError):
        return False
    return False


def state_identity(path, state):
    """Which layout a row reports on: the State file and its die/core boxes
    (read from the State file, as A18 reads it)."""
    try:
        metrics = json.loads(Path(path).read_text()).get("metrics") or {}
    except (OSError, ValueError, AttributeError):
        metrics = dict(getattr(state, "metrics", {}) or {})
    return {"state": str(path), **{key: metrics.get(key) for key in ("design__die__bbox", "design__core__bbox")}}


def _earlier_state(project, name, rejected=None, selected=None):
    """Read the nearest earlier native State, using the public table's order.

    Only a State the producer row's current result owns is read; a State left
    in reports/native by an earlier run is not evidence of this one. Each
    refused State is appended to ``rejected`` as (row, path)."""
    path = earlier_state_path(project, name, rejected)
    if path is not None:
        from librelane.state import State
        if selected is not None:
            selected.append(path)
        return State.load(json.loads(path.read_text())), json.loads(path.with_name("config.json").read_text())
    return None, {}


def extraction_config(project, tool, route, config):
    """Use the same validated declared output ties at every native extraction owner."""
    if route.get("delivery_target") == "ip_hardmacro" and "Magic.SpiceExtraction" in tool["steps"]:
        # Magic otherwise discards all but one label on a shared boundary net.
        l9 = _read_json(project / "phase1/generated_docs/L9_INTEGRATION_SPEC.json")
        ports = l9.get("ports")
        if ("MAGIC_EXT_SHORT_RESISTOR" not in config and l9.get("ties")
                and isinstance(ports, list)
                and all(isinstance(p, dict) and isinstance(p.get("name"), str)
                        and p.get("direction") in ("input", "output", "inout")
                        and p.get("width", 1) == 1 for p in ports)):
            from analog_macro_top_gen import resolve_output_ties, identifier, Refusal
            try:
                port_dirs = {identifier(p["name"], "L9.ports.name"): p["direction"] for p in ports}
                declared_rails = [config.get(key) or [] for key in ("VDD_NETS", "GND_NETS")]
                rails = {identifier(n, "declared rail") for names in declared_rails
                         if isinstance(names, (list, tuple)) for n in names}
                ties = resolve_output_ties(l9["ties"], port_dirs, rails) if len(port_dirs) == len(ports) else {}
            except Refusal:
                ties = {}
            if ties:
                config = {"MAGIC_EXT_SHORT_RESISTOR": True, **config}
    return config


def _rcx_top(path, name):
    """Read the generated top without loading a die-sized parasitic netlist."""
    active = populated = False
    with path.open(errors="replace") as lines:
        for line in lines:
            tokens = line.partition(";")[0].split()
            if not tokens or tokens[0].startswith(("*", "+")):
                continue
            key = tokens[0].lower()
            if key == ".subckt":
                if active:
                    return False
                active = tokens[1:2] == [name]
            elif active and key == ".ends":
                return populated and tokens[1:] in ([], [name])
            elif active and key[0].isalpha() and len(tokens) >= 4:
                populated = True
    return False


def _native(project, directory, tool, route, state, config):
    from librelane.common import Toolbox
    from librelane.config import Config
    from librelane.flows import Flow
    from flow_engine import NativeChain, evaluate

    chain = NativeChain(project, route)
    kind = "Chip" if route["delivery_target"] in {"gds", "shippable_gds", "foundry_handoff"} else "Classic"
    flow = Flow.factory.get(kind)
    # A State produced by another native flow may not declare this flow's
    # step switches; those take the flow's own declared defaults.
    gates = {key for keys in flow.gating_config_vars.values() for key in keys}
    config = {**{var.name: var.default for var in flow.config_vars if var.name in gates}, **config}
    chain.owner = SimpleNamespace(config=Config(config), gating_config_vars=flow.gating_config_vars)
    chain.state, chain.config = state, dict(config)
    chain.toolbox = Toolbox(str(directory / "tool_tmp"))
    result = chain.execute(directory, tool)
    for call in result.native_steps:
        if call["name"] != "Magic.RCX" or call.get("status") != "PASS":
            continue
        folder = Path(call["reports"])
        view = _read_json(folder / "state_out.json").get("spice_rcx")
        try:
            if (isinstance(view, str) and Path(view).resolve().is_relative_to(folder.resolve())
                    and Path(view).is_file() and _rcx_top(Path(view), config["DESIGN_NAME"])):
                continue
        except (OSError, ValueError):
            pass
        result.detail = "Magic.RCX produced no complete extracted SPICE for the current top."
        call.update(status="NOT_MEASURED", detail=result.detail)
    return {**_result(result.detail or "Native physical result against the unchanged row limits.",
                   metrics=result.metrics, reports=result.reports, ran=result.ran,
                   status=evaluate(result, [])), "exit_code": result.exit_code,
            "native_steps": result.native_steps, "tool_seconds": result.tool_seconds}


def _power(project):
    path = project / "steps/analog_reliability/result.json"
    if path.is_file():
        previous = json.loads(path.read_text())
        rails = previous.get("native_metrics", {}).get("rails")
        if rails:
            return _result("Earlier native rail measurements are reported; delivery-level mission and load coverage are not measured.",
                metrics={"rails": rails}, reports=[path], ran=bool(previous.get("tool_ran")), reused=True)
    return _result("No native analog delivery supply-current waveform or document-derived mission/load measurement was produced by earlier steps.")


#: The analog die/macro rows before A18 report these native State metrics.
FLOORPLAN_METRICS = {
    "die_floorplan_and_macros": ("design__die__area", "design__core__area"),
    "io_pad_ring_and_power_distribution": ("design__power_grid_violation__count",),
}


def physical_rows(name, project, directory, options, run):
    """Floorplan and supply rows of an analog-only die or hard macro.

    flow109 places these rows before A18 and makes A18 depend on them, but
    the only native producer of the analog physical State is the A18
    macro-top flow (floorplan, pad ring when a die, supply grid, routing).
    The floorplan row therefore runs that producer for this run and
    publishes its State in its own row folder; the supply row and A18 read
    this run's State. Each row reports the native metrics of that State."""
    project, directory = Path(project), Path(directory)
    rejected, produced = [], None
    target = (options.get("route") or {}).get("delivery_target")

    def load(file):
        from librelane.state import State
        return State.load(json.loads(file.read_text()))

    path = earlier_state_path(project, name, rejected)
    if path is not None and not path.with_name(RECEIPT).is_file():
        # Only a State the macro-top producer published (its receipt beside
        # it) is this flow's implementation; any other State is not graded.
        rejected.append((_state_row(project, path), path))
        path = None
    state = load(path) if path is not None else None
    if not target:
        # As execute() does: without the route's delivery selection no build is the deliverable.
        return {**_result(("Native physical State has not been produced by earlier steps. " if state is None else "")
                          + "The public runner's delivery selection is unavailable."), "exit_code": None}
    if state is None and name == "die_floorplan_and_macros":
        import analog_native_flow as native
        import analog_macro_top_run as top_run
        produced = native._views("A18", project, {"name": "die"},
                                 {**options, "attempt_dir": str(directory), "producing_floorplan": True}, run)
        import analog_macro_top_gen as top_gen
        for source, kept in ((project / top_run.RUN_RECORD, "analog_macro_top_run.json"),
                             (project / top_gen.RECORD, "analog_macro_top.json")):
            if source.is_file():
                # A18 and row 20 read this run's implementation from beside its State.
                (directory / kept).write_text(source.read_text())
        path = directory / "state_out.json"
        if path.is_file() and (directory / "config.json").is_file() and (directory / RECEIPT).is_file():
            state = load(path)
        else:
            path = None
    outputs = (produced or {}).get("outputs") or []
    if state is None:
        stale = sorted({row for row, _ in rejected})
        detail = "Native physical State has not been produced by earlier steps; analog macro views, placement " \
                 "and routing remain unavailable."
        if produced is not None:
            detail = ("Native physical State was not produced by this run's macro-top implementation: "
                      + str(produced.get("detail") or produced.get("reason") or "no State published"))
        return {**_result(detail + (" A State from an earlier run of " + ", ".join(stale)
                                    + " is not this run's result of that row and is not used." if stale else ""),
                          reports=outputs, ran=bool((produced or {}).get("executions")),
                          status="FAIL" if (produced or {}).get("status") == "FAIL" else "NOT_MEASURED"),
                "exit_code": 1 if (produced or {}).get("status") == "FAIL" else None}
    metrics = dict(getattr(state, "metrics", {}) or {})
    required = FLOORPLAN_METRICS[name]
    measured = {key: metrics[key] for key in required
                if type(metrics.get(key)) in (int, float, Decimal) and isfinite(metrics[key])}
    identity = state_identity(path, state)
    build = state_build(path)
    named = f"Graded build: {build} (State die box {identity.get('design__die__bbox')})."
    detail = ("Native macro-top implementation of this run (A18 producer) published its State here. "
              if produced is not None else "This run's native physical State. ") + named
    receipt = _read_json(path.with_name(RECEIPT))
    if receipt.get("component_status") == "FAIL":
        # The producer decides route DRC / disconnected pins after it writes
        # the State; the row grades its own metrics but says the producer failed.
        detail += (" The macro-top producer's receipt says FAIL ("
                   + str(receipt.get("reason") or "no reason given") + "); A18 grades that.")
    measured["state_identity"] = {**identity, "build": build}
    wanted = DELIVERABLE_BUILD.get(target)
    if build != wanted:
        # Leader ruling 2026-11-23: graded only when the State is the route's deliverable.
        return {**_result(f"The route's deliverable ({target}) is {wanted or 'not an analog physical build'}; "
                          f"this run's State is {build}, so it is not graded here. " + named,
                          metrics={"state_identity": measured["state_identity"]},
                          reports=outputs, ran=True, status="NOT_MEASURED"), "exit_code": 0}
    missing = [key for key in required if key not in measured]
    if missing:
        detail += " Missing native measurement: " + ", ".join(missing) + "."
    if name == "io_pad_ring_and_power_distribution":
        detail += supply_pin_ties_detail(receipt)
    return {**_result(detail, metrics=measured, reports=outputs, ran=True,
                      status="NOT_MEASURED" if missing else "PASS"), "exit_code": 0}


#: The producer receipt kept beside a macro-top State.
RECEIPT = "analog_macro_top_run.json"
#: Which macro-top build each delivery target ships.
DELIVERABLE_BUILD = {"gds": "die with pad ring", "shippable_gds": "die with pad ring",
                     "foundry_handoff": "die with pad ring", "ip_hardmacro": "hard macro"}


def _state_row(project, path):
    """The row folder a State was found under (steps/<row>, reports/native/<run>/<row> or the run dir)."""
    for base, depth in ((Path(project) / "steps", 0), (Path(project) / "reports/native", 1),
                        (vibeic_temp.current_run(), 0)):
        try:
            return path.relative_to(base).parts[depth]
        except (ValueError, IndexError):
            continue
    return path.parent.name


def _read_json(path):
    try:
        value = json.loads(Path(path).read_text())
    except (OSError, ValueError, TypeError):
        return {}
    return value if isinstance(value, dict) else {}


def supply_pin_ties_detail(receipt):
    """The producer's final PDN check lists PG pins that sit on a checked rail
    of another name (e.g. a pad ring's iovss on vss). Leader ruling 2026-11-23:
    stated in the pad-ring/power row, not judged."""
    pairs = sorted({(t.get("pin"), t.get("rail")) for t in (receipt or {}).get("supply_pin_ties") or []
                    if isinstance(t, dict)})
    if not pairs:
        return ""
    return (" Supply pins on a rail of another name (design fact of this layout, not graded): "
            + ", ".join(f"{pin} -> {rail}" for pin, rail in pairs) + ".")


def state_build(path):
    """Which build a macro-top State is, from the generator record kept beside
    it: HARDMACRO is a hard macro, any other record the die with its pad ring;
    without a record the build is unknown."""
    record = _read_json(Path(path).with_name("analog_macro_top.json"))
    if not record:
        return "unknown build (no generator record beside the State)"
    return "hard macro" if record.get("deliverable") == "HARDMACRO" else "die with pad ring"


_DISCONNECTED = "design__disconnected_pin__count"
_CRITICAL_DISCONNECTED = "design__critical_disconnected_pin__count"


def _a18_owns_native_odb(project, path, receipt, owned):
    """Use A18's existing published final State and native run outputs.

    The selected row's State can live in steps/ while the ODB lives under
    the current macro_top run, either still live or published in this
    project's reports/native. A copied foreign path is not such a run.
    """
    from analog_macro_top_gen import DEST

    try:
        project = Path(project).resolve()
        run = Path(receipt["run_dir"]).resolve(strict=True)
        native_root = run.parent.parent
        live = vibeic_temp.current_run().resolve()
        published = project / "reports/native"
        if (run.parent.name != "macro_top" or not run.name.startswith("run-")
                or not run.is_dir() or not owned.is_relative_to(run)
                or (native_root != live and
                    (not native_root.is_relative_to(published)
                     or len(native_root.relative_to(published).parts) != 1))):
            return False
        final = (project / DEST / "final_state.json").resolve(strict=True)
        marker = (run / "check-final-pdn.log").resolve(strict=True)
        if (not final.is_file() or not final.is_relative_to(project)
                or not marker.is_file() or marker.parent != run
                or Path(_read_json(final)["odb"]).resolve(strict=True) != owned):
            return False
        outputs = receipt.get("outputs")
        if not isinstance(outputs, list):
            return False

        def references(items):
            return {(project / item).resolve() for item in items if isinstance(item, str)}

        if not {final, marker} <= references(outputs):
            return False
        # The existing current row result must own the actual run artifact,
        # not merely the copied companion State/receipt.
        row = _state_row(project, path)
        current = _read_json(project / "steps" / row / "result.json")
        return any(isinstance(current.get(key), list) and marker in references(current[key])
                   for key in ("reports", "outputs"))
    except (KeyError, TypeError, ValueError, OSError):
        return False


def _current_a18_route_owner(project, state, route):
    """The current macro-top producer owns every declared instance pin.

    Do not infer that ownership from an arbitrary supplied State, a stale
    report, or a delivery label. The existing A18 State locator selects its
    own current result and the generator declares all macro connections.
    """
    try:
        implementation = this_run_implementation(project, consumer="routed_candidate_physical_checks")
    except (OSError, ValueError, TypeError):
        return False
    if implementation is None or not hasattr(state, "get"):
        return False
    path, receipt = implementation
    if not isinstance(receipt, dict):
        return False
    generator = _read_json(path.with_name("analog_macro_top.json"))
    if (receipt.get("producer") != "analog_macro_top_run"
            or receipt.get("stand_in") is not False
            or receipt.get("component_status") not in {"PASS", "FAIL"}
            or generator.get("producer") != "analog_macro_top_gen"
            or generator.get("verdict") != "WROTE"
            or generator.get("stand_in") is not False
            or generator.get("deliverable") not in {"HARDMACRO", "DIE"}
            or state_build(path) != DELIVERABLE_BUILD.get(route.get("delivery_target"))):
        return False
    try:
        owned = Path(_read_json(path)["odb"]).resolve(strict=True)
        selected = Path(state.get("odb")).resolve(strict=True)
        return (owned.is_file() and selected == owned
                and _a18_owns_native_odb(project, path, receipt, owned))
    except (KeyError, TypeError, ValueError, OSError):
        return False


def _a18_required_disconnections(result, owner):
    # Preserve every native failure, including the native critical checker.
    # A18 independently owns all declared macro connections (including
    # passive SIGNAL/INOUT and the supply pins), not just native critical ones.
    if result["status"] == "FAIL":
        return result
    reporter = [step for step in result.get("native_steps", [])
                if step.get("name") == "Odb.ReportDisconnectedPins"]
    fresh = (len(reporter) == 1 and reporter[0].get("ran") is True
             and type(reporter[0].get("exit_code")) is int and reporter[0]["exit_code"] == 0
             and reporter[0].get("status") == "PASS")
    if not owner or not fresh:
        return {**result, "status": "NOT_MEASURED",
                "detail": result["detail"] + " Current A18 ownership or fresh native disconnected-pin report is unavailable."}
    from analog_macro_top_run import _connectivity_verdict
    status, reason = _connectivity_verdict(result.get("metrics", {}), (_DISCONNECTED,))
    if status != "PASS":
        return {**result, "status": status,
                "detail": result["detail"] + f" A18 required-pin connectivity: {reason}."}
    return result


def _antenna_macro_build(project, selected_path, state, selected_config):
    """Identify the existing owned GDS's deliverable; never infer from route.

    A later physical check can retain the exact routed GDS but does not
    copy the generator's sibling record. In that case only the current
    owned macro-top producer of the same GDS and design establishes build.
    """
    if selected_path is None:
        return "unknown build (no selected current producer State)"
    build = state_build(selected_path)
    if not build.startswith("unknown build"):
        return build
    producer = state_path_for_rows(project, ("analog_top_interconnect_pads_and_power",
                                             "die_floorplan_and_macros"))
    if producer is not None and producer != selected_path:
        prior = _read_json(producer)
        prior_config = _read_json(producer.with_name("config.json"))
        # Native State carries the actual GDS artifact path. Equality here
        # does not assert that the file is valid or its antenna count clean.
        if (isinstance(prior.get("gds"), str) and prior["gds"]
                and str(state.get("gds")) == prior["gds"]
                and isinstance(prior_config.get("DESIGN_NAME"), str)
                and prior_config["DESIGN_NAME"]
                and isinstance(selected_config, dict)
                and selected_config.get("DESIGN_NAME") == prior_config["DESIGN_NAME"]):
            return state_build(producer)
    return build


def _transient_values(output, keys):
    """Read only the completed ngspice transient's measurement table."""
    import re
    before, sep, table = output.partition("Measurements for Transient Analysis")
    if (not sep or sep in table or not re.search(r"(?m)^No[.] of Data Rows\s*:\s*[1-9]\d*\s*$", before)):
        return {}
    values = {}
    for key, token in re.findall(r"(?m)^[ \t]*(\w+)[ \t]*=[ \t]*(\S+)", table):
        if key in keys:
            try:
                number = float(token)
            except ValueError:
                return {}
            if key in values or not isfinite(number):
                return {}
            values[key] = number
    return values


def _coupled_transient(project, directory, run, spef, setup, targets):
    """Use the project's SPICE stimulus with the routed RC network and each sample aperture."""
    import re
    from analog_real_corner_sweep import _scan_analysis_failures
    from glitch_noise import read_spef

    bench = (project / setup["bench"]).resolve()
    if not bench.is_relative_to(project.resolve()):
        return _result("The signal integrity stimulus must be in the project.")
    text = bench.read_text()
    if (not re.search(r"(?im)^\s*\.tran\s", text) or re.search(r"(?im)^\s*\.control\b", text)
            or not re.search(r"(?im)^\s*\.end\s*\Z", text)):
        return _result("A batch transient stimulus ending in .end is required.")
    nets = read_spef(spef)["nets"]
    victims = setup["victims"]
    ranges, activity = setup["ranges_V"], setup["activity"]
    start, stop = setup["start_s"], setup["stop_s"]
    if not (0 <= start < stop and isfinite(stop) and ranges and activity
            and targets and set(victims) == set(targets)):
        return _result("The extracted victim population or operating measurements are incomplete.")
    lines = [re.sub(r"(?im)^\s*\.end\s*\Z", "", text)]
    for name, net in nets.items():
        if not net["complete"]:
            return _result(f"Incomplete SPEF net {name}.")
        for a, b, ohm in net["res"]:
            lines.append(f"Rsi{len(lines)} {a} {b} {ohm}")
        for a, cap in net["caps"]:
            if cap:
                lines.append(f"Csi{len(lines)} {a} 0 {cap}")
        for a, b, other, cap in net["pairs"]:
            if other not in nets:
                return _result(f"Missing coupled net {other}.")
            if cap and name < other:
                lines.append(f"Csi{len(lines)} {a} {b} {cap}")

    probes, crossings, rails = {}, {}, {}
    for i, (signal, bounds) in enumerate(ranges.items()):
        if not (isfinite(bounds["min"]) and isfinite(bounds["max"]) and bounds["min"] <= bounds["max"]):
            return _result(f"Missing operating range for {signal}.")
        for edge in ("min", "max"):
            key = f"si_{edge}_{i}"
            rails[key] = (signal, edge)
            lines.append(f".meas tran {key} {edge} v({signal}) from={start} to={stop}")
    for name, victim in victims.items():
        net = nets.get(name, nets.get(name.removeprefix("core__"), {}))
        pins = {pin["node"] for pin in net.get("sinks", [])}
        samples = victim["samples"]
        if not pins or set(samples) != pins or not all(samples.values()):
            return _result(f"Missing sample windows for the extracted receivers of {name}.")
        for pin, windows in samples.items():
            node = f"si_difference_{len(probes)}"
            lines.append(f"E{node} {node} 0 {pin} {victim['reference']} 1")
            for window in windows:
                key = f"si_error_{len(probes)}"
                probes[key] = (name, pin, window)
                lines.append(f".meas tran {key} find v({node}) {window}")
    for event in dict.fromkeys([*activity, *(item[2] for item in probes.values())]):
        if not re.fullmatch(r"when[ \t]+v\([^()\s]+\)\s*=\s*[^\r\n]+", event, re.I):
            return _result("A physical crossing is required for each activity or sampling event.")
        key = f"si_edge_{len(crossings)}"
        crossings[key] = event
        lines.append(f".meas tran {key} {event}")
    deck = directory / "coupled.sp"
    log = directory / "coupled.log"
    deck.write_text("\n".join([*lines, ".end", ""]))
    result = run("@ngspice", ["-b", "-o", str(log), str(deck)], cwd=bench.parent, outputs=[log])
    reports = [spef, bench, deck, log]
    output = log.read_text(errors="replace") if log.is_file() else ""
    failed, missing, _ = _scan_analysis_failures(output)
    if result["returncode"] or failed or "No. of Data Rows" not in output:
        return _result("The coupled ngspice transient did not complete.", reports=reports, ran=True)
    values = _transient_values(output, probes.keys() | crossings.keys() | rails.keys())
    times = {event: values[key] for key, event in crossings.items()
             if key in values and key not in missing and start <= values[key] <= stop}
    signed = [{"net": name, "pin": pin, "time_s": times[window], "error_V": values[key]}
              for key, (name, pin, window) in probes.items()
              if key in values and key not in missing and window in times]
    errors = {}
    for name in targets:
        found = [abs(row["error_V"]) for row in signed if row["net"] == name]
        if found and len(found) == sum(item[0] == name for item in probes.values()):
            errors[name] = max(found)
    actual, violations = {}, []
    for key, (signal, edge) in rails.items():
        if key not in values or key in missing:
            continue
        actual.setdefault(signal, {})[edge] = values[key]
        if not ranges[signal]["min"] <= values[key] <= ranges[signal]["max"]:
            violations.append(f"{signal} {edge} = {values[key]} outside {ranges[signal]}")
    metrics = {"analog_settling_error_V": errors, "settling_samples": signed,
               "operating_ranges_V": actual, "activity_crossings_s": times}
    if errors:
        metrics["coupling_noise_delay_bounds"] = max(errors.values())
    incomplete = (len(errors) != len(targets) or len(times) != len(crossings)
                  or sum(map(len, actual.values())) != len(rails))
    status = "FAIL" if violations else "NOT_MEASURED" if incomplete else "PASS"
    detail = " ".join(violations) or ("Missing native measurements." if incomplete else
                                      "Measured routed settling and declared operating conditions in ngspice.")
    return _result(detail, metrics=metrics, reports=reports, ran=True, status=status)


def _signal_integrity(project, directory, run, route):
    selection = _read_json(project / "input/analog_flow.json").get("analog_top")
    setup = selection.get("signal_integrity") if isinstance(selection, dict) else None
    if not setup:
        return _result("No coupled analog extraction and document-derived aggressor/victim transient testbench were produced by earlier steps.")
    producer = "candidate_parasitic_extraction"
    extraction = _read_json(project / "steps" / producer / "result.json")
    if extraction.get("status") != "PASS" or extraction.get("tool_ran") is not True:
        return _result("Current candidate extraction is unavailable.")
    from analog_macro_top_rc import extract
    from librelane.steps.openroad import GeneratePDN
    from subprocess import CalledProcessError
    state_path = state_path_for_rows(project, (producer,))
    if not state_path:
        return _result("Missing current candidate State.")
    state = _read_json(state_path)
    config = _read_json(state_path.with_name("config.json"))
    declaration = _read_json(project / "requirements/analog_top_route/analog_sensitive_route_constraints.json")
    try:
        targets = declaration["per_net_derivation"]
        if set(targets) != set(declaration.get("limits", targets)):
            return _result("The sensitive route list and the derived target population disagree.")
        wires = {name.removeprefix("core__") if route.get("delivery_target") == "ip_hardmacro"
                 else name for name in targets}
        rc = extract(state["odb"], directory, GeneratePDN.get_openroad_path(), config, selection, wires)
        if rc.get("net_refusals") or set(rc["nets"]) != wires:
            return _result("Incomplete coupled extraction of the candidate's sensitive nets.")
        return _coupled_transient(project, directory, run, Path(rc["report"]), setup, targets)
    except (KeyError, TypeError, ValueError, OSError, IndexError, CalledProcessError) as exc:
        return _result(f"Cannot measure the coupled analog transient: {exc}")


def execute(name, project, directory, run, *, state=None, config=None, route=None):
    project, directory = Path(project), Path(directory)
    config, route = config or {}, route or {}
    if name == "candidate_power_analysis":
        return _power(project)
    if name == "candidate_signal_integrity":
        return _signal_integrity(project, directory, run, route)
    if name == "final_electrical_analysis":
        return _result("No final analog delivery SPICE mission testbench was generated from the L documents and final native parasitics.")
    rejected, selected = [], []
    produced_state, produced_config = _earlier_state(project, name, rejected, selected)
    state = produced_state if produced_state is not None else state
    config = config or produced_config
    if state is None:
        stale = sorted({row for row, _ in rejected})
        return _result("Native physical State has not been produced by earlier steps; analog macro views, placement and routing remain unavailable."
                       + (" A State from an earlier run of " + ", ".join(stale)
                          + " is not this run's result of that row and is not used." if stale else ""))
    if not config:
        return _result("Native PDK and tool configuration has not been produced from the L documents.")
    if not route.get("delivery_target"):
        return _result("The public runner's delivery selection is unavailable.")
    if name == "candidate_ir_drop":
        from flow_ir_corners import execute as ir
        tool = {"steps": ["VibeIC.IRDropCorners", "VibeIC.TransientIRCorners"],
                "imports": ["flow_ir_corners", "librelane_plugins.librelane_plugin_vibeic.ir_drop"]}
        result = ir(project, directory, tool, route, state=state, config=config)
        from flow_engine import ToolResult, evaluate
        return {**_result(result.get("detail", "Native IR report"), metrics=result.get("metrics"),
                       reports=result.get("reports", []), ran=result.get("ran", False),
                       status=evaluate(ToolResult(**result), [])), "exit_code": result.get("exit_code"),
                "native_steps": result.get("native_steps", []), "tool_seconds": result.get("tool_seconds", 0)}
    tool = NATIVE[name]
    config = extraction_config(project, tool, route, config)
    pad_die = DELIVERABLE_BUILD.get(route["delivery_target"]) == "die with pad ring"
    routed_macro = False
    if (name == "antenna_checks" and route["delivery_target"] == "ip_hardmacro"
            and hasattr(state, "get") and state.get("gds")):
        build = _antenna_macro_build(project, selected[0] if selected and produced_state is not None else None,
                                     state, produced_config)
        wanted = DELIVERABLE_BUILD[route["delivery_target"]]
        if build != wanted:
            return _result(f"The route's deliverable is {wanted}; the selected GDS is {build}, so it is not graded here.")
        routed_macro = True
    if name == "antenna_checks":
        if routed_macro or (pad_die and (produced_config or config).get("PAD_PLACE_IO_TERMINALS")):
            tool = {"steps": [*tool["steps"], "KLayout.Antenna", "Checker.KLayoutAntenna"]}
            # The runset's own marker count must reconcile with its report; a
            # deck that emits none cannot show that no marker was lost.
            config = {**config, "KLAYOUT_ANTENNA_REPORT_COUNT_REQUIRED": True}
        # A missing current GDS, pad build or runset emits no KLayout count.
        # Native checkers can read incoming State metrics. Start this attempt
        # without any older antenna count or checked-population witness; the
        # selected native producers still emit their own actual metrics.
        counts = {"antenna__violating__nets", "antenna__violating__pins",
                  "klayout__antenna_error__count", "antenna__ratio__compared__count"}
        incoming_metrics = getattr(state, "metrics", {})
        if counts.intersection(incoming_metrics):
            state = type(state)(state, metrics={key: value for key, value in incoming_metrics.items()
                                               if key not in counts})
    if name == "routed_candidate_physical_checks":
        owner = _current_a18_route_owner(project, state, route)
        # The native reporter must publish this attempt's count; an inherited
        # zero or earlier critical classification is not fresh evidence.
        metrics = getattr(state, "metrics", {})
        counts = {_DISCONNECTED, _CRITICAL_DISCONNECTED}
        if counts.intersection(metrics):
            state = type(state)(state, metrics={key: value for key, value in metrics.items()
                                               if key not in counts})
        return _a18_required_disconnections(_native(project, directory, tool, route, state, config), owner)
    return _native(project, directory, tool, route, state, config)


def this_run_implementation(project, consumer="analog_top_interconnect_pads_and_power"):
    """The macro-top implementation the floorplan row produced in this run:
    (State path, producer receipt) when the floorplan row's current result
    owns a State with its receipt beside it, else None."""
    path = earlier_state_path(project, consumer)
    if path is None:
        return None
    receipt = path.with_name("analog_macro_top_run.json")
    if not receipt.is_file():
        return None
    return path, json.loads(receipt.read_text())
