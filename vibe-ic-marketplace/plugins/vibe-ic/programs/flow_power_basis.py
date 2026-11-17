"""Re-measure one finished arm's power on a declared corner and activity basis.

Every arm (Vibe-IC, LibreLane, ORFS) is measured by the same native OpenSTA
script: its final netlist, its own SDC and its per-corner SPEF, with the
design's step-77 activity. The script is the one step 77 writes
(`flow_activity`): direct `read_vcd` on the measured netlist, or, for a chip
whose scenario drives the core, `read_vcd` on the simulated core netlist and
the same per-net copy into the chip under the core instance.

Cells reported, each with its corner and activity named:
  * activity power at the nominal corner (the headline; equals step 77);
  * vectorless power at the nominal corner (no activity file);
  * activity power at every STA corner, and the corner with the largest total.
Each cell keeps OpenSTA's own internal / switching / leakage split and its
Sequential / Combinational / Clock / Macro / Pad groups.

Usage:
  flow_power_basis.py step77 POWER.tcl --config CONFIG.json --states DIR [--remap OLD=NEW ...] --out SPEC.json
  flow_power_basis.py librelane RUN_DIR --activity SPEC.json [--bench TB.v] --work DIR --out SPEC.json
  flow_power_basis.py measure SPEC.json OUT_DIR
"""
from __future__ import annotations

import argparse
import fnmatch
import glob
import json
import os
from pathlib import Path
import re
import subprocess
import sys

_WORD = re.compile(r"\{((?:[^{}\\]|\\.)*)\}")


def _word(value):
    from flow_activity import _word as word
    return word(value)


def _unword(text):
    return re.sub(r"\\(.)", r"\1", text)


def _basis(activity):
    """The activity named by what it is: the step-77 scenario and the VCD scope it was read at."""
    name = Path(activity.get("scenario") or activity["vcd"]).stem
    return f"vcd:{name} ({activity.get('scope')} scope)"


def _by_corner(value, corner):
    """LibreLane's corner-pattern mapping (`nom_*`, `*_tt_025C_5v00`) for one corner."""
    if isinstance(value, dict):
        return [path for pattern, group in value.items() if fnmatch.fnmatchcase(corner, pattern)
                for path in _by_corner(group, corner)]
    if isinstance(value, (list, tuple)):
        return [path for item in value for path in _by_corner(item, corner)]
    return [] if value is None else [str(value)]


def corner_libraries(config, corner):
    """The libraries step 77 reads, for any corner (same keys, same order)."""
    keys = ("CELL_LIBS" if config.get("CELL_LIBS") else "LIB", "PAD_LIBS", "EXTRA_LIBS")
    return list(dict.fromkeys(path for key in keys for path in _by_corner(config.get(key), corner)))


def _sdc_lines(sdc):
    if sdc.get("env"):
        from flow_activity import _read_sdc
        return _read_sdc(Path(sdc["file"]), Path(sdc["env"]))
    return ["read_sdc " + _word(sdc["file"])]


def script(spec, corner, vectorless=False):
    """The step-77 OpenSTA script for one corner; `vectorless` drops only the activity."""
    cell = spec["corners"][corner]
    activity, lines = spec.get("activity") or {}, ["read_liberty " + _word(path) for path in cell["liberty"]]
    source = activity.get("source")
    if source and not vectorless:
        lines += ["read_verilog " + _word(source["netlist"]), "link_design " + _word(source["top"]),
                  *_sdc_lines(source["sdc"]),
                  "read_vcd -scope " + _word(activity["scope"]) + " " + _word(activity["vcd"]),
                  "set core_activity {}",
                  "foreach pin [get_pins -hierarchical *] {",
                  "  lassign [get_property $pin activity] density duty origin",
                  '  if {$origin eq "vcd"} {',
                  "    foreach net [get_nets -of_objects $pin] {",
                  "      dict set core_activity [get_full_name $net] [list $density $duty]",
                  "    }",
                  "  }",
                  "}"]
    lines += ["read_verilog " + _word(spec["netlist"]), "link_design " + _word(spec["top"]),
              *_sdc_lines(spec["sdc"]), *(["read_spef " + _word(cell["spef"])] if cell.get("spef") else [])]
    if vectorless:
        mode = "vectorless_sdc"
    elif source:
        mode = "vector_vcd"
        lines += ["set core_scope " + _word(source["instance"]),
                  "set chip_nets {}",
                  "foreach net [get_nets -hierarchical *] {dict set chip_nets [get_full_name $net] $net}",
                  "foreach name [dict keys $core_activity] {",
                  "  lassign [dict get $core_activity $name] density duty",
                  '  foreach target [list "$core_scope/$name" "$core_scope.$name"] {',
                  "    if {[dict exists $chip_nets $target]} {",
                  '      set pins [get_pins -of_objects [dict get $chip_nets $target] -filter "direction==output"]',
                  "      set_power_activity -pins $pins -density [expr {$density * [sta::time_ui_sta 1.0]}] -duty $duty",
                  "    }",
                  "  }",
                  "}"]
    else:
        mode = "vector_vcd"
        lines += ["read_vcd -scope " + _word(activity["scope"]) + " " + _word(activity["vcd"])]
    lines += [f'puts "POWER_ANALYSIS_MODE: {mode}"', "report_activity_annotation -report_annotated",
              "report_power -digits 9"]
    return "if {[catch {\n" + "\n".join(lines) + "\n} error]} {puts stderr $error; exit 1}\n"


def _cell(text, corner, basis, report):
    from _ppa.power import parse_power_report
    parsed = parse_power_report(text)
    total = parsed.get("total_row")
    if total is None:
        return {"corner": corner, "activity": basis, "status": "NOT_MEASURED",
                "reason": "OpenSTA wrote no power Total row.", "report": str(report)}
    annotated = len(re.findall(r"^\s*user\s+\S", text, re.M)) or parsed["activity"].get("annotated_pin_activities")
    return {"corner": corner, "activity": basis, "status": "MEASURED", "report": str(report),
            **{f"{c}_w": total[f"{c}_w"] for c in ("internal", "switching", "leakage", "total")},
            "groups": {row["group"]: {f"{c}_w": row[f"{c}_w"] for c in ("internal", "switching", "leakage", "total")}
                       for row in parsed["rows"]},
            "annotated_pins": annotated if basis != "vectorless" else 0}


_STORE = re.compile(r"/nix/store/[^\s\"'{}\[\]]+")


def relocate(path, directory):
    """A copy of a Tcl/SDC input whose image-store paths (PDK, LibreLane) are those of this image.

    An arm measured in another image names that image's store; the same files exist under this image's
    store. Returns the input itself when nothing needs relocating."""
    if not Path(path).is_file():
        return str(path)
    text = Path(path).read_text()
    moved = _STORE.sub(lambda m: m.group(0) if os.path.exists(m.group(0)) else _remap(m.group(0), ()), text)
    if moved == text:
        return str(path)
    root = Path(directory) / "relocated"
    target = root / str(len(list(root.glob("*"))) if root.is_dir() else 0) / Path(path).name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(moved)
    return str(target)


def _relocated(spec, directory):
    spec = json.loads(json.dumps(spec))
    sdcs = [spec["sdc"]] + ([spec["activity"]["source"]["sdc"]] if (spec.get("activity") or {}).get("source") else [])
    for sdc in sdcs:
        for key in ("file", "env"):
            if sdc.get(key):
                sdc[key] = relocate(sdc[key], directory)
    return spec


def measure(spec, directory, run=None):
    """Run every cell; the headline is activity power at the nominal corner."""
    run = run or (lambda argv: subprocess.run(argv, capture_output=True, text=True))
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    original, spec = spec, _relocated(spec, directory)
    activity = spec.get("activity") or {}
    basis = _basis(activity) if activity.get("vcd") else None
    nominal, cells = spec["nominal"], []
    jobs = [(corner, False) for corner in spec["corners"] if basis] + [(nominal, True)]
    for corner, vectorless in jobs:
        name = f"{corner}.{'vectorless' if vectorless else 'activity'}"
        tcl, report = directory / f"{name}.tcl", directory / f"{name}.rpt"
        tcl.write_text(script(spec, corner, vectorless))
        completed = run(["sta", "-no_init", "-exit", str(tcl)])
        text = completed.stdout + completed.stderr
        report.write_text(text)
        if completed.returncode or re.search(r"^Error(?:\s+\d+)?:", text, re.M):
            cells.append({"corner": corner, "activity": "vectorless" if vectorless else basis, "status": "FAIL",
                          "reason": "Native OpenSTA power command failed.", "report": str(report)})
            continue
        cells.append(_cell(text, corner, "vectorless" if vectorless else basis, report))
    measured = [c for c in cells if c["status"] == "MEASURED" and c["activity"] != "vectorless"]
    pick = lambda pred: next((c for c in cells if pred(c)), None)
    out = {"arm": spec.get("arm"), "top": spec["top"],
           "relocated": [[a, b] for x, y in ((original["sdc"], spec["sdc"]),) for k in ("file", "env")
                         for a, b in [(x.get(k), y.get(k))] if a != b], "netlist": spec["netlist"],
           "nominal_corner": nominal,
           "activity": {k: activity.get(k) for k in ("scenario", "scope", "vcd", "mapping", "parasitics")},
           "spef": {corner: cell.get("spef") for corner, cell in spec["corners"].items()},
           "liberty": {corner: cell["liberty"] for corner, cell in spec["corners"].items()},
           "cells": cells,
           "headline": pick(lambda c: c["corner"] == nominal and c["activity"] == basis and c["status"] == "MEASURED"),
           "vectorless": pick(lambda c: c["corner"] == nominal and c["activity"] == "vectorless" and c["status"] == "MEASURED"),
           "worst": max(measured, key=lambda c: c["total_w"]) if measured else None,
           "reason": None if basis else spec.get("activity_reason", "No step-77 activity for this arm.")}
    (directory / "power_basis.json").write_text(json.dumps(out, indent=1) + "\n")
    return out


# ---------------------------------------------------------------- spec builders

def _remap(path, pairs):
    path = str(path)
    for old, new in pairs:
        if path.startswith(old):
            path = new + path[len(old):]
    if not os.path.exists(path) and "/librelane/scripts/" in path:  # LibreLane of another image
        try:
            from librelane.common import get_script_dir
        except ImportError:
            return path
        path = os.path.join(get_script_dir(), path.split("/librelane/scripts/", 1)[1])
    if not os.path.exists(path) and "/libs.ref/" in path and "/" in path[:path.index("/libs.ref/")]:  # PDK of another image
        tail = path[path.rindex("/", 0, path.index("/libs.ref/")) + 1:]
        roots = [os.environ.get("PDK_ROOT", "")] + sorted(glob.glob("/nix/store/*-vibeic-pdks*"))
        found = next((os.path.join(root, tail) for root in roots if root and os.path.exists(os.path.join(root, tail))), None)
        path = found or path
    return path


def from_step77(power_tcl, config, states, pairs=()):
    """The spec of an arm whose step 77 ran: its own script, plus every STA corner of its config."""
    text = Path(power_tcl).read_text()
    blocks, current, vcd, spef, instance = [], None, None, None, None
    for line in text.splitlines():
        words = [_unword(w) for w in _WORD.findall(line)]
        if line.startswith("read_verilog "):
            current = {"netlist": _remap(words[0], pairs), "sdc": {}}
            blocks.append(current)
        elif line.startswith("link_design "):
            current["top"] = words[0]
        elif line.startswith("set ::env(_TCL_ENV_IN) "):
            current["sdc"]["env"] = _remap(words[0], pairs)
        elif line.startswith("set ::env(_SDC_IN) "):
            current["sdc"]["file"] = _remap(words[0], pairs)
        elif line.startswith("read_sdc "):
            current["sdc"]["file"] = _remap(words[0], pairs)
        elif line.startswith("read_vcd "):
            vcd = {"scope": words[0], "vcd": _remap(words[1], pairs)}
        elif line.startswith("read_spef "):
            spef = words[0]
        elif line.startswith("set core_scope "):
            instance = words[0]
    if not blocks or not vcd:
        raise ValueError("not a step-77 activity power script: " + str(power_tcl))
    target = blocks[-1]
    spefs = None if spef else {}  # a step 77 that read no SPEF is re-measured without one, and says so
    for state_file in sorted(Path(states).rglob("state_*.json")) if spef else ():
        state = json.loads(state_file.read_text())
        values = state.get("spef") if isinstance(state.get("spef"), dict) else {}
        if spef in values.values():
            spefs = values
            break
    if spefs is None:
        raise ValueError("no State maps the step-77 SPEF to its corners: " + str(spef))
    corners = {}
    for corner in config.get("STA_CORNERS") or [config["DEFAULT_CORNER"]]:
        paths = _by_corner(spefs, corner)
        corners[corner] = {"liberty": [_remap(p, pairs) for p in corner_libraries(config, corner)],
                           "spef": _remap(paths[0], pairs) if len(paths) == 1 else None}
    manifest = Path(vcd["vcd"]).with_name("activity.json")
    scenario = json.loads(manifest.read_text()).get("tb") if manifest.is_file() else None
    activity = {**vcd, "scenario": scenario,
                "mapping": "core nets copied under instance " + instance if len(blocks) > 1 else "direct"}
    if len(blocks) > 1:
        activity["source"] = {**blocks[0], "instance": instance}
    activity["parasitics"] = "SPEF per corner" if spef else "none (step 77 read no SPEF)"
    return {"top": target["top"], "netlist": target["netlist"], "sdc": target["sdc"], "corners": corners,
            "nominal": config["DEFAULT_CORNER"], "activity": activity}


def from_librelane(run_dir, donor, bench=None, work=None):
    """A LibreLane run's final views with the design's step-77 activity.

    A chip arm receives the donor's core activity under its own core instance (step 77's chip method);
    a block arm simulates the donor's step-77 scenario on its own final netlist (step 77's block method)."""
    run_dir = Path(run_dir)
    config = json.loads((run_dir / "resolved.json").read_text())
    final, top = run_dir / "final", config["DESIGN_NAME"]
    netlist, sdc = final / "nl" / f"{top}.nl.v", final / "sdc" / f"{top}.sdc"
    corners = {}
    for corner in config.get("STA_CORNERS") or [config["DEFAULT_CORNER"]]:
        spef = sorted((final / "spef").glob(f"{corner.split('_')[0]}/*.spef"))
        corners[corner] = {"liberty": [_remap(p, ()) for p in corner_libraries(config, corner)],
                           "spef": str(spef[0]) if len(spef) == 1 else None}
    spec = {"top": top, "netlist": str(netlist), "sdc": {"file": str(sdc)}, "corners": corners,
            "nominal": config["DEFAULT_CORNER"]}
    activity = dict(donor["activity"])
    source = activity.get("source")
    if source:
        names = netlist.read_text()
        if not re.search(r"[\s\\]" + re.escape(source["instance"]) + r"[./]", names):
            spec["activity_reason"] = f"core instance {source['instance']} is absent from the final netlist"
            return spec
        spec["activity"] = activity
        return spec
    if not bench:
        spec["activity_reason"] = "the step-77 scenario was not supplied for simulation"
        return spec
    simulated = simulate(netlist, top, config, bench, Path(work))
    if simulated.get("status") != "PASS":
        spec["activity_reason"] = "step-77 scenario on this netlist: " + str(simulated.get("reason"))
        return spec
    spec["activity"] = {"vcd": simulated["vcd"], "scope": simulated["scope"],
                        "scenario": str(bench), "mapping": "step-77 scenario simulated on this netlist"}
    return spec


def simulate(netlist, top, config, bench, directory):
    """Step 77's block method: the scenario at gate level on this netlist with the PDK's declared cell models."""
    from sdf_gate_sim import netlist_used_cells, verilog_model_closure
    import sim_activity_dump
    models = [Path(_remap(p, ())) for key in ("CELL_VERILOG_MODELS", "PAD_VERILOG_MODELS", "EXTRA_VERILOG_MODELS")
              for p in _by_corner(config.get(key), config["DEFAULT_CORNER"])]
    closure = verilog_model_closure(models, netlist_used_cells(Path(netlist).read_text()))
    if closure["unresolved"] or closure["clashes"]:
        return {"status": "NOT_MEASURED", "reason": "cell models incomplete: " + str(closure)}
    return sim_activity_dump.dump([str(netlist), *closure["files"]], [str(bench)], top, Path(directory) / "activity")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    a = sub.add_parser("step77")
    a.add_argument("power_tcl")
    a.add_argument("--config", required=True)
    a.add_argument("--states", required=True)
    a.add_argument("--remap", action="append", default=[])
    a.add_argument("--out", required=True)
    b = sub.add_parser("librelane")
    b.add_argument("run_dir")
    b.add_argument("--activity", required=True)
    b.add_argument("--bench")
    b.add_argument("--work", required=True)
    b.add_argument("--out", required=True)
    c = sub.add_parser("measure")
    c.add_argument("spec")
    c.add_argument("out_dir")
    args = parser.parse_args(argv)
    if args.command == "step77":
        pairs = [tuple(item.split("=", 1)) for item in args.remap]
        config = json.loads(Path(_remap(args.config, pairs)).read_text())
        spec = from_step77(args.power_tcl, config, args.states, pairs)
    elif args.command == "librelane":
        spec = from_librelane(args.run_dir, json.loads(Path(args.activity).read_text()), args.bench, args.work)
    else:
        out = measure(json.loads(Path(args.spec).read_text()), args.out_dir)
        head = out.get("headline") or {}
        print(json.dumps({"headline_w": head.get("total_w"), "corner": head.get("corner"),
                          "vectorless_w": (out.get("vectorless") or {}).get("total_w"),
                          "worst": [(out.get("worst") or {}).get(k) for k in ("corner", "total_w")],
                          "reason": out.get("reason")}))
        return 0
    Path(args.out).write_text(json.dumps(spec, indent=1) + "\n")
    print(args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
