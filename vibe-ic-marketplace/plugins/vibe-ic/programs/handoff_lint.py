#!/usr/bin/env python3
"""Handoff lint of the final stream for a declared shuttle provider.

KLayout reads the stream and writes the OASIS round trip; LibreLane's KLayout
XOR script compares it with the original, as at step 84.
Vertex count, PCell context information, zero-length paths and the database
unit are compared only with the values the provider publishes
(data/provider_handoff_rules.json). Duplicate structure names and layers the
PDK's own KLayout layer properties do not name are observations: no provider
publishes a limit for them.
"""
from __future__ import annotations

import argparse
from collections import Counter
import gzip
import json
from pathlib import Path
import re
import struct
import subprocess
import sys

RULES = Path(__file__).resolve().parent / "data" / "provider_handoff_rules.json"
CONTEXT_CELL = "$$$CONTEXT_INFO$$$"


def provider_key(name) -> str | None:
    key = re.sub(r"[^a-z0-9]", "", str(name or "").casefold())
    providers = json.loads(RULES.read_text())["providers"]
    return key if key in providers else None


def _head(path: Path, size: int) -> bytes:
    with open(path, "rb") as stream:
        return stream.read(size)


def structure_names(gds: Path) -> list[str]:
    """Every STRNAME record in stream order (a GDS2 reader merges duplicates)."""
    names = []
    opener = gzip.open if _head(gds, 2) == b"\x1f\x8b" else open
    with opener(gds, "rb") as stream:
        while header := stream.read(4):
            if len(header) < 4:
                break
            length, record = struct.unpack(">HB", header[:3])
            body = stream.read(max(length - 4, 0))
            if record == 0x06:
                names.append(body.rstrip(b"\0").decode("ascii", "replace"))
            elif record == 0x04 or length < 4:
                break
    return names


def pdk_layers(pdk_root, pdk) -> tuple[set, str | None]:
    tech = Path(pdk_root or "/nonexistent") / str(pdk or "") / "libs.tech/klayout/tech"
    files = sorted(tech.glob("*.lyp"))
    layers = set()
    for path in files:
        for source in re.findall(r"<source>([^<]*)</source>", path.read_text(errors="replace")):
            match = re.search(r"(\d+)/(\d+)", source)
            if match:
                layers.add((int(match[1]), int(match[2])))
    return layers, (str(files[0]) if files else None)


def geometry(gds: Path) -> dict:
    import klayout.db as kdb

    layout = kdb.Layout()
    layout.read(str(gds))
    worst, zero = {"vertices": 0}, []
    kinds = kdb.Shapes.SPolygons | kdb.Shapes.SPaths
    for cell in layout.each_cell():
        for index in layout.layer_indexes():
            info = layout.get_info(index)
            for shape in cell.shapes(index).each(kinds):
                if shape.is_path():
                    path = shape.path
                    count = path.num_points()
                    if path.length() == 0:
                        zero.append({"cell": cell.name, "layer": f"{info.layer}/{info.datatype}"})
                else:
                    count = shape.polygon.num_points()
                if count > worst["vertices"]:
                    worst = {"vertices": count, "cell": cell.name,
                             "layer": f"{info.layer}/{info.datatype}"}
    return {"database_unit_um": layout.dbu, "worst_vertices": worst,
            "zero_length_paths": zero, "cells": layout.cells(),
            "layers": sorted({(layout.get_info(i).layer, layout.get_info(i).datatype)
                              for i in layout.layer_indexes()})}


def round_trip(gds: Path, out: Path, top: str | None, threads: int) -> dict:
    """GDS -> OASIS -> GDS with KLayout's own writers, then LibreLane's xor.drc.

    The image has no strm2oas/strmxor buddies; KLayout's stream writers are the
    same code, and LibreLane's KLayout XOR script is the step-84 comparison.
    Its native metric design__xor_difference__count is compared with LibreLane's
    own Checker.XOR limit (0).
    """
    import klayout.db as kdb
    import librelane

    oas, back = out / "round_trip.oas", out / "round_trip.gds"
    layout = kdb.Layout()
    layout.read(str(gds))
    top = top or layout.top_cell().name
    oasis = kdb.SaveLayoutOptions()
    oasis.format = "OASIS"
    layout.write(str(oas), oasis)
    del layout
    layout = kdb.Layout()
    layout.read(str(oas))
    layout.write(str(back))
    del layout
    script = Path(librelane.__file__).resolve().parent / "scripts/klayout/xor.drc"
    argv = ["klayout", "-b", "-r", str(script), "-rd", f"top_cell={top}", "-rd", f"a={gds}",
            "-rd", f"b={back}", "-rd", f"jobs={threads}", "-rd", f"rdb_out={out / 'round_trip_xor.xml'}",
            "-rd", "ignore=", "-rd", "tilesize="]
    done = subprocess.run(argv, capture_output=True, text=True)
    log = out / "round_trip_xor.log"
    log.write_text(done.stdout + done.stderr)
    found = re.findall(r"%OL_METRIC_I design__xor_difference__count (\d+)", done.stdout)
    if done.returncode or not found:
        return {"status": "NOT_MEASURED", "command": argv, "exit_code": done.returncode, "log": str(log),
                "detail": "LibreLane xor.drc left no design__xor_difference__count"}
    count = int(found[-1])
    return {"status": "PASS" if count == 0 else "FAIL", "value": count, "limit": 0,
            "source": "LibreLane Checker.XOR (ERROR_ON_XOR_ERROR, limit 0), as at step 84",
            "command": argv, "exit_code": done.returncode, "log": str(log), "oasis": str(oas)}


def lint(gds, provider, pdk_root, pdk, out, top=None, threads=1) -> dict:
    gds, out = Path(gds), Path(out)
    out.mkdir(parents=True, exist_ok=True)
    key = provider_key(provider)
    rules = json.loads(RULES.read_text())["providers"].get(key, {}) if key else {}
    limits = rules.get("limits", {})
    items = []

    def item(name, value, limit=None, passed=None, source=None, **extra):
        status = "OBSERVATION" if limit is None else "PASS" if passed else "FAIL"
        items.append({"item": name, "status": status, "value": value, "limit": limit,
                      "source": source or (rules.get("sources") if limit is not None else None), **extra})

    try:
        items.append({"item": "oasis_round_trip", **round_trip(gds, out, top, threads)})
    except Exception as exc:  # KLayout refused to read or write the stream
        items.append({"item": "oasis_round_trip", "status": "FAIL", "detail": str(exc)})
    names = structure_names(gds)
    duplicates = sorted(name for name, count in Counter(names).items() if count > 1)
    item("duplicate_structure_names", duplicates)
    context = CONTEXT_CELL in names
    if "pcell_context_info" in limits:
        item("pcell_context_info", context, limits["pcell_context_info"], context == limits["pcell_context_info"])
    else:
        item("pcell_context_info", context)
    try:
        measured = geometry(gds)
    except Exception as exc:  # the KLayout reader refused the stream
        items.append({"item": "klayout_read", "status": "FAIL", "detail": str(exc)})
        measured = None
    if measured is not None:
        worst = measured["worst_vertices"]
        if "max_vertices" in limits:
            item("max_vertices", worst["vertices"], limits["max_vertices"],
                 worst["vertices"] <= limits["max_vertices"], at=worst)
        else:
            item("max_vertices", worst["vertices"], at=worst)
        zero = measured["zero_length_paths"]
        if "zero_length_paths" in limits:
            item("zero_length_paths", len(zero), limits["zero_length_paths"],
                 len(zero) <= limits["zero_length_paths"], at=zero[:20])
        else:
            item("zero_length_paths", len(zero), at=zero[:20])
        dbu = measured["database_unit_um"]
        if "database_unit_um" in limits:
            item("database_unit_um", dbu, limits["database_unit_um"],
                 abs(dbu - limits["database_unit_um"]) < 1e-12)
        else:
            item("database_unit_um", dbu)
        known, lyp = pdk_layers(pdk_root, pdk)
        unknown = [f"{a}/{b}" for a, b in measured["layers"] if (a, b) not in known] if known else None
        item("layers_not_in_pdk_layer_properties", unknown, source=lyp)
    if "stream_format" in limits:
        fmt = "GDS2" if _head(gds, 4) == b"\x00\x06\x00\x02" else "not GDS2"
        item("stream_format", fmt, limits["stream_format"], fmt == limits["stream_format"])
    statuses = [row["status"] for row in items]
    verdict = ("FAIL" if "FAIL" in statuses else
               "NOT_MEASURED" if "NOT_MEASURED" in statuses else "PASS")
    result = {"program": "handoff_lint", "provider": key, "gds": str(gds), "verdict": verdict,
              "items": items, "checklist": rules.get("checklist", [])}
    (out / "handoff_lint.json").write_text(json.dumps(result, indent=2) + "\n")
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gds", required=True)
    parser.add_argument("--provider", required=True)
    parser.add_argument("--pdk-root")
    parser.add_argument("--pdk")
    parser.add_argument("--out", required=True)
    parser.add_argument("--top")
    parser.add_argument("--threads", type=int, default=1)
    args = parser.parse_args(argv)
    result = lint(args.gds, args.provider, args.pdk_root, args.pdk, args.out, args.top, args.threads)
    print(json.dumps(result, indent=2))
    return {"PASS": 0, "FAIL": 1}.get(result["verdict"], 3)


if __name__ == "__main__":
    sys.exit(main())
