"""Run the shipped ORFS AutoTuner; install nothing and invent no search axes."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import re
import shutil
import stat
import sys

from _ppa.backends.orfs import is_error_metric
from flow_config import _settings, core_utilization_range, setting_scope_matches
from flow_ppa_variants import _declared_settings


DEFAULT_SAMPLES = 150


# Native names and units of the same placement/routing controls.
ALIASES = {
    "FP_CORE_UTIL": ("CORE_UTILIZATION", 1),
    "PL_TARGET_DENSITY_PCT": ("PLACE_DENSITY", .01),
    "GPL_CELL_PADDING": ("CELL_PAD_IN_SITES_GLOBAL_PLACEMENT", .5),
    "DPL_CELL_PADDING": ("CELL_PAD_IN_SITES_DETAIL_PLACEMENT", .5),
    "GRT_ADJUSTMENT": ("GLOBAL_ROUTING_LAYER_ADJUSTMENT", 1),
    "CTS_SINK_CLUSTERING_SIZE": ("CTS_CLUSTER_SIZE", 1),
    "CTS_SINK_CLUSTERING_MAX_DIAMETER": ("CTS_CLUSTER_DIAMETER", 1),
    "MAX_FANOUT_CONSTRAINT": ("SYNTH_MAX_FANOUT", 1),
    "MAX_TRANSITION_CONSTRAINT": ("SYNTH_MAX_TRAN", 1),
}


def source_root():
    declared = os.environ.get("ORFS_ROOT") or os.environ.get("OPENROAD_FLOW_SCRIPTS")
    roots = [Path(declared)] if declared else []
    roots += [Path("/opt/ORFS"), Path("/OpenROAD-flow-scripts")]
    roots += sorted(Path("/nix/store").glob("*-source"))
    return next((root for root in roots
                 if (root / "tools/AutoTuner/src/autotuner/distributed.py").is_file()
                 and (root / "flow/Makefile").is_file()), None)


def platform_name(config, flow):
    pdk, library = str(config["PDK"]), str(config.get("STD_CELL_LIBRARY", ""))
    if pdk.startswith("gf180mcu"):
        platform = "gf180"
    elif pdk.startswith("sky130"):
        platform = "sky130" + library.rsplit("_sc_", 1)[-1] if "_sc_" in library else "sky130hd"
    else:
        platform = pdk
    if not (flow / "platforms" / platform / "config.mk").is_file():
        raise FileNotFoundError(f"ORFS has no shipped platform for {pdk}/{library}")
    return platform


def pinned_space(project, config, shipped, sdc_name):
    """Remove only fixed axes; retain the platform's distributions verbatim."""
    declarations = _declared_settings(Path(project))
    pdk = config.get("PDK", "")
    pins = set(_settings({"constraint_declarations": declarations}, pdk))
    utilization = [row for row in declarations if row["token"] == "FP_CORE_UTIL"
                   and setting_scope_matches(row.get("scope"), pdk)]
    if any(row.get("scope") for row in utilization):
        utilization = [row for row in utilization if row.get("scope")]
    ranges = [core_utilization_range(row["value"]) for row in utilization]
    if ranges and all(bounds is not None for bounds in ranges):
        pins.discard("FP_CORE_UTIL")
    else:
        ranges = []
    fixed = set(pins)
    fixed.update(ALIASES[key][0] for key in pins if key in ALIASES)
    if "GRT_ADJUSTMENT" in pins or "GRT_LAYER_ADJUSTMENTS" in pins:
        fixed.update(key for key in shipped if key.startswith("_FR_"))
    if "CLOCK_PERIOD" in config:
        fixed.add("CLOCK_PERIOD")
    if config.get("DIE_AREA") or config.get("CORE_AREA"):
        fixed.update(("CORE_UTILIZATION", "CORE_ASPECT_RATIO"))
    if "PL_TARGET_DENSITY_PCT" in pins or "PLACE_DENSITY" in pins:
        fixed.add("PLACE_DENSITY_LB_ADDON")
    space = {key: value for key, value in shipped.items()
             if key not in fixed and not (sdc_name and key.startswith("_SDC_"))}
    if ranges and "CORE_UTILIZATION" in space:
        axis = dict(space["CORE_UTILIZATION"])
        low, high = axis["minmax"]
        lower = max(bounds[0] for bounds in ranges)
        upper = min(bounds[1] for bounds in ranges)
        if axis["type"] == "int":
            # AutoTuner's integer upper bound is exclusive; document ranges
            # include both endpoints. Keep the shipped integer grid.
            lower = low + math.ceil((lower - low) / axis["step"]) * axis["step"]
            upper = math.floor(upper) + 1
        axis["minmax"] = [max(low, lower), min(high, upper)]
        if axis["minmax"][0] < axis["minmax"][1]:
            space["CORE_UTILIZATION"] = axis
        else:
            # The document's range lies outside the shipped distribution:
            # the configured document value stays fixed.
            del space["CORE_UTILIZATION"]
    if sdc_name:
        space["_SDC_FILE_PATH"] = sdc_name
    return space, sorted(set(shipped) - set(space))


def make_config(config, platform, sdc, *, chip_inputs=None):
    values = {"DESIGN_NAME": config["DESIGN_NAME"], "PLATFORM": platform,
              "VERILOG_FILES": " ".join(map(str, config["VERILOG_FILES"])),
              "VERILOG_INCLUDE_DIRS": " ".join(map(str, config.get("VERILOG_INCLUDE_DIRS") or [])),
              "SDC_FILE": str(sdc)}
    if config.get("USE_SLANG"):
        values.update(SYNTH_HDL_FRONTEND="slang",
                      SYNTH_SLANG_ARGS=" ".join(map(str, config.get("SLANG_ARGUMENTS") or [])))
    if config.get("SYNTH_PARAMETERS"):
        values["SYNTH_PARAMETERS"] = " ".join(config["SYNTH_PARAMETERS"])
    for key, (target, scale) in ALIASES.items():
        if config.get(key) is not None:
            value = float(config[key]) * scale
            values[target] = int(value) if value.is_integer() else value
    for key in ("DIE_AREA", "CORE_AREA", "CORE_ASPECT_RATIO", "CORE_UTILIZATION",
                "PLACE_DENSITY", "PLACE_DENSITY_LB_ADDON"):
        if config.get(key) is not None:
            values[key] = " ".join(map(str, config[key])) if isinstance(config[key], (list, tuple)) else config[key]
    if config.get("DIE_AREA") and config.get("CORE_AREA"):
        values.pop("CORE_UTILIZATION", None)
        values.pop("CORE_ASPECT_RATIO", None)
    if platform == "gf180":
        values["TRACK_OPTION"] = "9t" if "9t" in str(config.get("STD_CELL_LIBRARY")) else "7t"
    if chip_inputs:
        values.update(chip_inputs)
        if platform == "gf180":
            # Retain the native platform's best-corner search policy.
            values["CORNER"] = "BC"
    # The makefiles consume these as data. Reject control characters rather
    # than allowing a document or path to become make/shell syntax.
    for value in values.values():
        if any(character in str(value) for character in ("\n", "\r", "$", "`", "#")):
            raise ValueError("ORFS configuration contains unsupported make syntax")
    return "".join(f"export {key} = {value}\n" for key, value in values.items())


def selected_trial(logs, trials):
    """Read AutoTuner's saved selection; do not rerank its measurements."""
    for path in sorted(Path(logs).glob("autotuner-best-*.json")):
        trial_id = path.stem.removeprefix("autotuner-best-")
        for trial in trials:
            if trial["native_result"].get("trial_id") == trial_id:
                return trial["name"], str(path)
    return None, None


def run(project, output, config, *, cpus, command, samples=DEFAULT_SAMPLES, document_config=None, chip=False):
    """Return every native trial, including sentinel/pre-route failures."""
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    source = source_root()
    report = {"backend": "orfs", "flow": "chip" if chip else "block",
              "state": "NOT_MEASURED", "trials": []}
    if source is None:
        return {**report, "reason": "Shipped ORFS AutoTuner source is unavailable"}
    environment = dict(os.environ)
    environment["PYTHONPATH"] = os.pathsep.join(filter(None, (
        str(source / "tools/AutoTuner/src"), environment.get("PYTHONPATH"))))
    python = shutil.which("autotuner-python") or sys.executable
    # Import the actual native module and initialize its shipped search backend.
    probe = [python, "-c", "import autotuner.distributed; "
             "from ray.tune.search.hyperopt import HyperOptSearch; "
             "HyperOptSearch(metric='metric',mode='min',random_state_seed=42)"]
    proof = command(probe, output / "runtime.log", env=environment)
    if proof["exit_code"]:
        errors = re.findall(r"(?m)^\w*(?:Error|Exception):.*$", (output / "runtime.log").read_text())
        first = errors[0] if errors else f"Native import exited {proof['exit_code']}"
        return {**report, "reason": f"AutoTuner runtime unavailable: {first}. See runtime.log. "
                "The EDA image must supply its dependencies; no runtime installation is attempted.",
                "runtime": proof}
    orfs = output / "orfs"
    shutil.copytree(source / "flow", orfs / "flow")
    shutil.copytree(source / "tools/AutoTuner", orfs / "tools/AutoTuner")
    for directory, _, _ in os.walk(orfs):
        path = Path(directory)
        path.chmod(stat.S_IMODE(path.stat().st_mode) | stat.S_IWUSR | stat.S_IXUSR)
    flow = orfs / "flow"
    platform = platform_name(config, flow)
    design = config["DESIGN_NAME"]
    if not design or any(character not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_" for character in design):
        raise ValueError("ORFS requires an ordinary design directory name")
    design_dir = flow / "designs" / platform / design
    # The immutable source copy uses symlink files. Unlink the selected design
    # before writing; never follow a symlink back into the installed tool tree.
    if design_dir.exists():
        shutil.rmtree(design_dir)
    design_dir.mkdir(parents=True)
    sdc = config.get("SIGNOFF_SDC_FILE") or config.get("PNR_SDC_FILE")
    if not sdc or not Path(sdc).is_file():
        return {**report, "reason": "No document-bound SDC is available for the native search"}
    chip_inputs = None
    if chip:
        from flow_ppa_chip import orfs_inputs
        chip_inputs = orfs_inputs(config, design_dir)
    (design_dir / "config.mk").write_text(make_config(config, platform, sdc, chip_inputs=chip_inputs))
    spaces = sorted((source / "flow/designs" / platform).rglob("autotuner.json"))
    if not spaces:
        return {**report, "reason": f"No shipped AutoTuner space for {platform}; no substitute space"}
    shipped = next((path for path in spaces if path.parent.name == "gcd"), spaces[0])
    original = json.loads(shipped.read_text())
    shutil.copyfile(sdc, output / "constraint.sdc")
    space, removed = pinned_space(project, config if document_config is None else document_config,
                                  original, "constraint.sdc")
    if original.get("_FR_FILE_PATH"):
        shutil.copyfile(shipped.parent / original["_FR_FILE_PATH"], output / "fastroute.tcl")
        space["_FR_FILE_PATH"] = "fastroute.tcl"
    path = output / "autotuner.json"
    path.write_text(json.dumps(space, indent=2) + "\n")
    environment["PYTHONPATH"] = os.pathsep.join((str(orfs / "tools/AutoTuner/src"), environment["PYTHONPATH"]))
    for key, executable in (("YOSYS_EXE", "yosys"), ("OPENROAD_EXE", "openroad"), ("OPENSTA_EXE", "sta")):
        if executable_path := shutil.which(executable):
            environment[key] = executable_path
    threads = min(4, cpus)
    environment.update(OMP_NUM_THREADS=str(threads), OPENBLAS_NUM_THREADS="1")
    launcher = ("import ray,runpy; "
                f"ray.init(num_cpus={cpus}); "
                "runpy.run_module('autotuner.distributed',run_name='__main__')")
    native = command([python, "-c", launcher, "--design", design,
        "--platform", platform, "--config", str(path), "--jobs",
        str(max(1, (os.cpu_count() or cpus) // threads)), "--openroad_threads", str(threads),
        "--stop_stage", "finish", "--experiment", "level3", "tune", "--algorithm", "hyperopt",
        "--samples", str(samples), "--seed", "42"], output / "tune.log", cwd=flow, env=environment)
    logs = flow / "logs" / platform / design / "level3-tune"
    results = flow / "results" / platform / design / "level3-tune"
    for params in sorted(logs.glob("variant-*-ray/params.json")):
        result = params.with_name("result.json")
        rows = [json.loads(line) for line in result.read_text().splitlines() if line.strip()] if result.is_file() else []
        row = rows[-1] if rows else {}
        name = params.parent.name.removesuffix("-ray")
        folder = results / (name + "-or-0")
        report["trials"].append({"name": name, "settings": json.loads(params.read_text()),
            "native_result": row, "native_result_path": str(result), "source": str(folder),
            "finished": (folder / "6_final.odb").is_file(),
            "native_error_metric": any(is_error_metric(value) for value in row.values())})
    report.update(state="COMPLETE" if native["exit_code"] == 0 else
                  "FAILED" if report["trials"] else "NOT_MEASURED", command=native,
                  source=str(source), platform=platform, shipped_space=str(shipped),
                  removed_fixed_axes=removed, requested_samples=samples,
                  seed=42, search_space=space)
    report["selected_trial"], report["selection_file"] = selected_trial(logs, report["trials"])
    if not report["trials"]:
        report["reason"] = "Native AutoTuner produced no trials; see tune.log for its first error"
    return report
