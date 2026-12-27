#!/usr/bin/env python3
"""The declared shuttle provider's own precheck for IHP and ChipFoundry.

wafer.space keeps its packaged gf180mcu-precheck path in tapeout_precheck.
IHP: the IHP Open PDK's run_drc.py --minimum_drc, the rule set IHP rejects
on; its exit code is the verdict. ChipFoundry: cf-precheck on the final
stream; its exit code is the verdict. cf-precheck takes the submission type
from the wrapper file name under gds/, so a stream whose top cell is one of
those wrappers is staged under that name; any other stream is staged under
DESIGN_NAME and cf-precheck's own intake refuses it. The other files it reads
are staged beside the stream: the project's own user_defines.v, LVS and
OpenLane configuration, and the final netlists. It reports a missing one itself.
The handoff lint then compares the stream with the provider's published
handoff values (handoff_lint.py).
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import sys

import handoff_lint


def _status(process) -> str:
    if process is None or process.returncode < 0:
        return "NOT_MEASURED"
    return "PASS" if process.returncode == 0 else "FAIL"


def _ihp(gds, top, config, out, commands, project=None, state=None):
    pdk, root = str(config.get("PDK") or ""), config.get("PDK_ROOT")
    script = Path(root or "/nonexistent") / pdk / "libs.tech/klayout/tech/drc/run_drc.py"
    if not pdk.startswith("ihp-") or not script.is_file():
        return {"status": "NOT_MEASURED", "name": "IHP minimum DRC",
                "detail": f"IHP publishes its minimum DRC for the IHP SG13 PDKs; {script} is unavailable."}
    from flow_native_adapters import container_cpus
    argv = [sys.executable, str(script), f"--path={gds}", f"--run_dir={out}",
            "--minimum_drc", f"--mp={container_cpus()}"]
    if top:
        argv.append(f"--topcell={top}")
    process = commands.run(argv)
    return {"status": _status(process), "name": "IHP minimum DRC (run_drc.py --minimum_drc)",
            "command": argv, "exit_code": process.returncode if process else None}


def _golden_caravel():
    command = shutil.which("cf-precheck")
    golden = os.environ.get("GOLDEN_CARAVEL")
    if golden is None and command is not None:
        golden = str(Path(command).resolve().parent.parent / "share/cf-precheck/caravel")
    return command, golden


def _inputs(top, config, project, state):
    """What cf-precheck reads beside the stream: {staged name: source}.

    The powered netlist is the verilog/gl view LibreLane saves for a Caravel
    user project (librelane/flows/flow.py, _save_snapshot_ef).
    """
    from flow_chip_inputs import _paths
    source = Path(project or "/nonexistent") / "input/design_src"
    found = {name: [source / name] for name in (
        "verilog/rtl/user_defines.v", f"lvs/{top}", f"openlane/{top}/config.json")}
    for name, macro in (config.get("MACROS") or {}).items():
        views = macro if isinstance(macro, dict) else vars(macro)
        found[f"verilog/gl/{name}.v"] = _paths(views.get("pnl")) or _paths(views.get("nl"))
    found[f"verilog/gl/{top}.v"] = _paths((state or {}).get("pnl"))
    return {name: Path(files[0]).resolve() for name, files in found.items()
            if len(files) == 1 and Path(files[0]).exists()}


def _chipfoundry(gds, top, config, out, commands, project=None, state=None):
    command, golden = _golden_caravel()
    pdk = Path(config.get("PDK_ROOT") or "/nonexistent") / str(config.get("PDK") or "")
    if command is None or not golden or not Path(golden).is_dir() or not pdk.is_dir():
        return {"status": "NOT_MEASURED", "name": "cf-precheck",
                "detail": f"cf-precheck, its golden Caravel root or the PDK is unavailable "
                          f"(command={command}, caravel={golden}, pdk={pdk})."}
    top = top or Path(gds).stem
    submission = out / "project"
    shutil.rmtree(submission, ignore_errors=True)
    for name, source in {f"gds/{top}.gds": Path(gds).resolve(),
                         **_inputs(top, config, project, state)}.items():
        (submission / name).parent.mkdir(parents=True, exist_ok=True)
        (submission / name).symlink_to(source)
    argv = [command, "-i", str(submission), "-p", str(pdk), "-c", str(golden),
            "-o", str(out / "results")]
    process = commands.run(argv)
    return {"status": _status(process), "name": "cf-precheck", "command": argv,
            "exit_code": process.returncode if process else None,
            "results": str(submission / ".cf/project.json")}


RUNNERS = {"ihp": _ihp, "chipfoundry": _chipfoundry}

# cf-precheck src/cf_precheck/config.py:87-114 at the pinned commit
# (provider_handoff_rules.json): the five submission types it accepts.
CHIPFOUNDRY_WRAPPERS = ("user_project_wrapper", "user_analog_project_wrapper",
                        "openframe_project_wrapper", "user_project_wrapper_mini4",
                        "double_wide_openframe_project_wrapper")


def wrapper_frame(provider, top, die):
    """Read the declared wrapper's golden prBoundary and outer geometry.
    This is size authority only; it does not run or replace provider precheck.
    """
    if handoff_lint.provider_key(provider) != "chipfoundry" or top not in CHIPFOUNDRY_WRAPPERS:
        return None
    command = shutil.which("cf-precheck")
    golden = os.environ.get("GOLDEN_CARAVEL")
    if golden is None and command is not None:
        golden = str(Path(command).resolve().parent.parent / "share/cf-precheck/caravel")
    if not golden:
        return None
    import math
    if (not isinstance(die, (tuple, list)) or len(die) != 4
            or any(type(x) not in (int, float) or not math.isfinite(x) for x in die)
            or die[0] >= die[2] or die[1] >= die[3]):
        return None
    try:
        import klayout.db as kdb
        layout = kdb.Layout()
        source = Path(golden) / f"gds/{top}_empty.gds"
        layout.read(str(source))
        tops = layout.top_cells()
        if len(tops) != 1 or tops[0].name != top:
            return None
        cell = tops[0]
        boundary = layout.find_layer(235, 4)  # SKY130 native prBoundary
        if boundary is None or boundary < 0:
            return None
        offered = cell.dbbox_per_layer(boundary)
        if offered.empty():
            return None
        if offered != kdb.DBox(*map(float, die)):
            raise ValueError(f"die_area_um {die} disagrees with prBoundary {offered} in {source}")
        box = cell.dbbox()
    except (ImportError, OSError, RuntimeError):
        return None
    return [box.left, box.bottom, box.right, box.top], str(source)


def _chipfoundry_top(gds, design):
    try:
        import klayout.db as kdb
        layout = kdb.Layout()
        layout.read(str(gds))
    except (ImportError, OSError, RuntimeError):
        return design
    wrappers = [cell.name for cell in layout.top_cells() if cell.name in CHIPFOUNDRY_WRAPPERS]
    return wrappers[0] if len(wrappers) == 1 else design


def applies(provider) -> bool:
    return handoff_lint.provider_key(provider) in RUNNERS


def run(provider, gds, config, directory, project=None, state=None) -> dict:
    from flow_native_adapters import Commands, container_cpus
    key = handoff_lint.provider_key(provider)
    out = Path(directory) / f"provider_{key}"
    out.mkdir(parents=True, exist_ok=True)
    commands = Commands(out)
    top = config.get("DESIGN_NAME")
    if key == "chipfoundry":
        top = _chipfoundry_top(gds, top)
    precheck = RUNNERS[key](Path(gds), top, config, out / "precheck", commands, project, state)
    lint_argv = [sys.executable, str(Path(handoff_lint.__file__).resolve()), "--gds", str(gds),
                 "--provider", key, "--pdk-root", str(config.get("PDK_ROOT") or ""),
                 "--pdk", str(config.get("PDK") or ""), "--out", str(out / "handoff_lint"),
                 "--threads", str(container_cpus())] + (["--top", str(top)] if top else [])
    linted = commands.run(lint_argv)
    lint_status = ("NOT_MEASURED" if linted is None or linted.returncode not in (0, 1)
                   else "PASS" if linted.returncode == 0 else "FAIL")
    statuses = [precheck["status"], lint_status]
    status = "FAIL" if "FAIL" in statuses else "PASS" if all(s == "PASS" for s in statuses) else "NOT_MEASURED"
    return {"check": "operator_precheck", "name": f"{key} provider precheck", "status": status,
            "ran": bool(commands.records), "exit_code": next(
                (r["exit_code"] for r in commands.records if r["exit_code"]), 0) if commands.records else None,
            "provider": provider, "precheck": precheck,
            "handoff_lint": {"status": lint_status, "report": str(out / "handoff_lint/handoff_lint.json")},
            "reports": str(out), "commands": commands.records, "tool_seconds": commands.seconds}
