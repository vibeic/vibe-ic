"""How a PPA result was measured, recorded by name beside its numbers.

`run_record()` goes at the top of every results.json and `trial_record()` on every
trial row; `row_record()` goes into every flow row's result.json:
  * image: the reference the run was started with (VIBEIC_EDA_IMAGE) and the version
    the image states about itself (VIBEIC_EDA_VERSION);
  * tools: the first line each tool prints for its own version flag, asked once per process;
  * plugin_version: the plugin's version file; plugin_commit (rows): its commit, when known;
  * corners: for each headline metric, the STA corner(s) whose native per-corner value
    is the headline value;
  * power: the corner and activity of power__total and, when step 77 ran, its activity
    power with the corner and scenario it names;
  * area: standard-cell area, utilisation, core and die under their native metric names,
    the native per-class areas, and whether the floorplan fixed the die.
Nothing is recomputed: every value is a tool's own number or a name.
"""
from __future__ import annotations

import functools
import hashlib
import json
import os
from pathlib import Path
import subprocess

PLUGIN = Path(__file__).resolve().parent.parent
#: Each tool's own version flag; the record keeps the first line the tool prints.
TOOLS = {"OpenROAD": ["openroad", "-version"], "Yosys": ["yosys", "-V"], "OpenSTA": ["sta", "-version"],
         "LibreLane": ["librelane", "--version"], "Magic": ["magic", "--version"],
         "KLayout": ["klayout", "-v"], "Netgen": ["netgen", "-batch", "quit"]}
HEADLINES = ("timing__setup__ws", "timing__hold__ws", "power__total")
AREA = ("design__instance__area__stdcell", "design__instance__utilization",
        "design__instance__utilization__stdcell", "design__instance__area",
        "design__core__area", "design__die__area")


def tool_version(command):
    """The first line with any letter or digit that a tool prints for its version flag
    (ngspice opens with a line of asterisks)."""
    try:
        completed = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True,
                                   text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        return {"command": " ".join(command), "version": None, "reason": f"NOT_MEASURED: {exc}"}
    lines = [line.strip() for line in (completed.stdout + "\n" + completed.stderr).splitlines()
             if any(char.isalnum() for char in line)]
    if completed.returncode or not lines:
        return {"command": " ".join(command), "version": None,
                "reason": f"NOT_MEASURED: exit {completed.returncode}" + (f": {lines[0][:200]}" if lines else "")}
    return {"command": " ".join(command), "version": lines[0][:200]}


@functools.lru_cache(maxsize=1)
def tool_versions():
    return {name: tool_version(command) for name, command in TOOLS.items()}


def plugin_version():
    try:
        return json.loads((PLUGIN / ".claude-plugin/plugin.json").read_text()).get("version")
    except (OSError, ValueError):
        return None


@functools.lru_cache(maxsize=1)
def plugin_commit():
    """The commit of the checkout this plugin is tracked in ("-dirty" with local edits); for an
    unpacked copy the commit its launcher names in VIBEIC_PLUGIN_COMMIT; else None."""
    git = ["git", "-C", str(PLUGIN)]
    try:
        # A plugin copied into someone else's repository must not take that repository's commit.
        subprocess.run([*git, "ls-files", "--error-unmatch", ".claude-plugin/plugin.json"],
                       stdin=subprocess.DEVNULL, capture_output=True, check=True)
        return subprocess.run([*git, "describe", "--always", "--dirty", "--abbrev=40", "--exclude=*"],
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return os.environ.get("VIBEIC_PLUGIN_COMMIT") or None


def image_record():
    from _eda_pin import reference_digest
    image = {"reference": os.environ.get("VIBEIC_EDA_IMAGE"), "version": os.environ.get("VIBEIC_EDA_VERSION")}
    digest = reference_digest(image["reference"])
    if digest:
        image["digest"] = digest
    return image


@functools.lru_cache(maxsize=1)
def plugin_sha256():
    """Identify local executable sources even when there is no checkout."""
    digest = hashlib.sha256()
    for tree in ("programs", "flow", ".claude-plugin"):
        for path in sorted((PLUGIN / tree).rglob("*")):
            if (path.is_file() and not path.is_symlink()
                    and not {"tests", "__pycache__", ".pytest_cache"}.intersection(path.relative_to(PLUGIN).parts)):
                digest.update(path.relative_to(PLUGIN).as_posix().encode() + b"\0")
                digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def row_record():
    """What produced one flow row; an unknown value is None."""
    return {"plugin_version": plugin_version(), "plugin_commit": plugin_commit(),
            "plugin_sha256": plugin_sha256(), "image": image_record()}


def run_record():
    return {"image": image_record(), "tools": tool_versions(), "plugin_version": plugin_version()}


def headline_corners(metrics):
    """The corner(s) whose native per-corner value equals each headline value."""
    corners = {}
    for name in HEADLINES:
        value, prefix = metrics.get(name), name + "__corner:"
        if value is None:
            continue
        corners[name] = sorted(key[len(prefix):] for key, item in metrics.items()
                               if key.startswith(prefix) and item == value) or None
    return corners


def _step77(steps):
    """Step 77's activity power: its native metrics and the scenario its manifest names."""
    step = next((item for item in steps if item.get("name") == "functional_activity_and_external_loads"), None)
    if not step:
        return None
    metrics = step.get("native_metrics") or {}
    prefix = "power__total__corner:"
    corner = next((key[len(prefix):] for key in metrics if key.startswith(prefix)), None)
    out = {"status": step.get("status"), "corner": corner,
           "power__total": metrics.get(prefix + corner) if corner else None,
           "activity__annotated_pin_count": metrics.get("activity__annotated_pin_count")}
    for path in step.get("reports") or []:
        if Path(path).name == "activity.json":
            try:
                manifest = json.loads(Path(path).read_text())
            except (OSError, ValueError):
                continue
            out.update(scenario=manifest.get("tb"), scope=manifest.get("scope"))
    return out


def power_basis(steps, metrics):
    """Name the step whose native tools measured the headline power__total, its corner and activity.

    A step that republishes an earlier step's native report (no native calls of its own) is not the source."""
    value = metrics.get("power__total")
    reporting = [step for step in steps if "power__total" in (step.get("native_metrics") or {})
                 and step["native_metrics"]["power__total"] == value]
    source = next((step for step in reversed(reporting) if step.get("native_steps")),
                  reporting[-1] if reporting else None)
    tools = [call.get("name") for call in (source or {}).get("native_steps") or []]
    basis = {"metric": "power__total", "step": (source or {}).get("name"),
             "corner": headline_corners(metrics).get("power__total"), "tool": tools[-1] if tools else None}
    if "OpenROAD.STAPostPNR" in tools:
        basis["tool"] = "OpenROAD.STAPostPNR"
        basis["activity"] = "vectorless (OpenROAD.STAPostPNR reads no activity file)"
    elif source is None:
        basis["activity"] = "NOT_MEASURED: no step reported power__total"
    else:
        basis["activity"] = "NOT_MEASURED: the reporting step does not name its activity"
    return {"power__total": basis, "step77": _step77(steps)}


def area_record(metrics, floorplan):
    sizing = (floorplan or {}).get("FP_SIZING")
    die = ("fixed die (FP_SIZING absolute)" if sizing == "absolute" else
           "die from utilisation (FP_SIZING relative)" if sizing == "relative" else
           "NOT_MEASURED: the floorplan did not report FP_SIZING")
    return {**{key: metrics.get(key) for key in AREA},
            "classes": {key: value for key, value in metrics.items()
                        if key.startswith("design__instance__area__class:")},
            "die": die, "floorplan": dict(floorplan or {})}


def trial_record(steps, metrics, floorplan=None):
    return {**run_record(), "corners": headline_corners(metrics),
            "power": power_basis(steps, metrics), "area": area_record(metrics, floorplan)}
