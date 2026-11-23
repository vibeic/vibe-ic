"""Connect analog physical rows to native State and earlier tool products."""
from __future__ import annotations

from pathlib import Path
import json
from types import SimpleNamespace
import vibeic_temp


NATIVE = {
    "die_floorplan_and_macros": {"steps": ["OpenROAD.Floorplan", "Odb.ManualMacroPlacement"]},
    "io_pad_ring_and_power_distribution": {"steps": ["OpenROAD.PadRing", "OpenROAD.GeneratePDN"]},
    "routed_candidate_physical_checks": {"steps": ["KLayout.DRC", "Checker.KLayoutDRC", "Magic.SpiceExtraction",
                                                 "Checker.IllegalOverlap", "Netgen.LVS", "Checker.LVS"]},
    "antenna_checks": {"steps": ["OpenROAD.CheckAntennas"]},
    "candidate_parasitic_extraction": {"steps": ["Magic.RCX"]},
    "candidate_electromigration": {"steps": ["VibeIC.EMCorners"], "imports": ["flow_em_corners"]},
    "stream_out": {"steps": ["Magic.StreamOut", "KLayout.StreamOut", "KLayout.XOR", "Checker.XOR"]},
    "final_geometry_rc_and_pex": {"steps": ["Magic.RCX"]},
}


def _result(detail, *, metrics=None, reports=(), ran=False, status="NOT_MEASURED", reused=False):
    return {"status": status, "detail": detail, "metrics": metrics or {},
            "outputs": list(map(str, reports)), "native_ran": ran, "reused_native": reused}


def _native_attempt(path):
    """A native State's attempt folder relative to reports/native, or None."""
    parts = Path(str(path)).parts
    for index in range(len(parts) - 1):
        if parts[index:index + 2] == ("reports", "native"):
            return Path(*parts[index + 2:-1]) if len(parts) > index + 3 else None
    return None


def _current_result_owns(project, row, path):
    """A State under reports/native belongs to this project's current result
    of its producer row: that row's steps/<row>/result.json names a report in
    the same native attempt folder. A row that ran in this run and did not
    publish a State replaced its result, so an older run's State is not it;
    a row retained before a --from window keeps its result and its State."""
    try:
        result = json.loads((Path(project) / "steps" / row / "result.json").read_text())
    except (OSError, ValueError):
        return False
    attempt = _native_attempt(path)
    if attempt is None or not isinstance(result, dict):
        return False
    owned = [*(result.get("reports") or []), *(result.get("outputs") or [])]
    return any(_native_attempt(item) == attempt for item in owned if isinstance(item, str))


def earlier_state_path(project, name, rejected=None):
    """Path of the nearest earlier native State (see _earlier_state), or None."""
    table = json.loads((Path(__file__).parents[1] / "flow/steps.json").read_text())["steps"]
    preceding = []
    for row in table:
        if row["name"] == name:
            break
        preceding.append(row["name"])
    for previous in reversed(preceding):
        native = [path for path in (Path(project) / "reports/native").glob(f"*/{previous}/**/state_out.json")]
        owned = [path for path in native if _current_result_owns(project, previous, path)]
        if rejected is not None:
            rejected.extend((previous, path) for path in native if path not in owned)
        states = sorted([*(path for parent in (Path(project) / "steps", vibeic_temp.current_run())
                           for path in (parent / previous).glob("**/state_out.json")), *owned],
                        key=lambda path: path.stat().st_mtime_ns, reverse=True)
        for path in states:
            if path.with_name("config.json").is_file():
                return path
    return None


def state_identity(path, state):
    """Which layout a row reports on: the State file and its die/core boxes
    (read from the State file, as A18 reads it)."""
    try:
        metrics = json.loads(Path(path).read_text()).get("metrics") or {}
    except (OSError, ValueError, AttributeError):
        metrics = dict(getattr(state, "metrics", {}) or {})
    return {"state": str(path), **{key: metrics.get(key) for key in ("design__die__bbox", "design__core__bbox")}}


def _earlier_state(project, name, rejected=None):
    """Read the nearest earlier native State, using the public table's order.

    Only a State the producer row's current result owns is read; a State left
    in reports/native by an earlier run is not evidence of this one. Each
    refused State is appended to ``rejected`` as (row, path)."""
    path = earlier_state_path(project, name, rejected)
    if path is not None:
        from librelane.state import State
        return State.load(json.loads(path.read_text())), json.loads(path.with_name("config.json").read_text())
    return None, {}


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

    def load(file):
        from librelane.state import State
        return State.load(json.loads(file.read_text()))

    path = earlier_state_path(project, name, rejected)
    state = load(path) if path is not None else None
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
        if path.is_file() and (directory / "config.json").is_file():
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
    measured = {key: metrics[key] for key in FLOORPLAN_METRICS[name] if key in metrics}
    identity = state_identity(path, state)
    build = state_build(path)
    named = f"Graded build: {build} (State die box {identity.get('design__die__bbox')})."
    detail = ("Native macro-top implementation of this run (A18 producer) published its State here. "
              if produced is not None else "This run's native physical State. ") + named
    measured["state_identity"] = {**identity, "build": build}
    if (options.get("route") or {}).get("delivery_target") == "ip_hardmacro" and build != "hard macro":
        # Leader ruling 2026-11-23: the IP deliverable is the hard macro.
        return {**_result("The hard-IP macro implementation is not produced on this route yet; the pad-ring die "
                          "State is not the IP deliverable. " + named, metrics={"state_identity": measured["state_identity"]},
                          reports=outputs, ran=True, status="NOT_MEASURED"), "exit_code": 0}
    found = any(key in measured for key in FLOORPLAN_METRICS[name])
    return {**_result(detail, metrics=measured, reports=outputs, ran=True,
                      status="PASS" if found else "NOT_MEASURED"), "exit_code": 0}


def state_build(path):
    """Which build a macro-top State is: the generator record kept beside it
    says HARDMACRO for a hard macro; otherwise it is the die with its pad ring."""
    try:
        record = json.loads(Path(path).with_name("analog_macro_top.json").read_text())
    except (OSError, ValueError, TypeError):
        record = {}
    return "hard macro" if record.get("deliverable") == "HARDMACRO" else "die with pad ring"


def execute(name, project, directory, run, *, state=None, config=None, route=None):
    project, directory = Path(project), Path(directory)
    config, route = config or {}, route or {}
    if name == "candidate_power_analysis":
        return _power(project)
    if name == "candidate_signal_integrity":
        return _result("No coupled analog extraction and document-derived aggressor/victim transient testbench were produced by earlier steps.")
    if name == "final_electrical_analysis":
        return _result("No final analog delivery SPICE mission testbench was generated from the L documents and final native parasitics.")
    rejected = []
    produced_state, produced_config = _earlier_state(project, name, rejected)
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
    return _native(project, directory, NATIVE[name], route, state, config)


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
