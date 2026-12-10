#!/usr/bin/env python3
"""Tests for em_current_density_check.py — REAL EM current-density sign-off.

Covers the four required cases:
  (a) synthetic EM report all under Jmax               → PASS
  (b) one segment over Jmax                            → FAIL (names net/layer/
                                                          density-vs-limit)
  (c) absent EM report                                 → SKIPPED, never PASS
  (d) absent Jmax table                                → SKIPPED, never PASS

Plus the tech-LEF Jmax path and the "report present but nothing maps to a
Jmax layer" §4.05 negative. rc contract: 0 PASS / 1 FAIL / 2 arg / 3 SKIPPED.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

PROG = Path(__file__).resolve().parent.parent / "em_current_density_check.py"

# A per-width Jmax of 2.8 mA/um on met1 (t=0.35um) mirrors sky130 metal.
JMAX = {
    "layers": {
        "met1": {"kind": "routing", "thickness_um": 0.35, "width_um": 0.14,
                 "jmax_mA_per_um": 2.8},
        "met2": {"kind": "routing", "thickness_um": 0.35, "width_um": 0.14,
                 "jmax_A_per_um2": 8.0e-3},
        "via1": {"kind": "cut", "jmax_mA_per_cut": 0.29},
    }
}

# sky130-style tech-LEF fragment (routing + cut layers with DCCURRENTDENSITY).
TECH_LEF = """
LAYER met1
  TYPE ROUTING ;
  DIRECTION HORIZONTAL ;
  WIDTH 0.14 ;
  THICKNESS 0.35 ;
  DCCURRENTDENSITY AVERAGE 2.8 ; # mA/um Iavg_max
END met1

LAYER via1
  TYPE CUT ;
  DCCURRENTDENSITY AVERAGE 0.29 ; # mA per via
END via1
"""

CSV_HEADER = ("Node0 Layer,Node0 X location,Node0 Y location,"
              "Node1 Layer,Node1 X location,Node1 Y location,Current\n")


def _run(*args) -> subprocess.CompletedProcess:
    cmd = [sys.executable, str(PROG), *[str(a) for a in args]]
    # The synthetic producer supplies placed conductor geometry separately,
    # as the real Step-25 OpenROAD producer does.
    if args and Path(args[0]).name == "em_segments.csv":
        geom = Path(args[0]).with_name("em_pg_geometry.tsv")
        if geom.is_file():
            cmd.extend(("--pg-geometry", str(geom)))
    return subprocess.run(cmd, capture_output=True, text=True)


def _write(path: Path, data) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data if isinstance(data, str) else json.dumps(data))
    return path


def _jmax(tmp_path) -> Path:
    return _write(tmp_path / "jmax.json", JMAX)


def _csv(tmp_path, rows) -> Path:
    body = CSV_HEADER + "".join(
        f"{l},0,0,{l},1,0,{c}\n" for (l, c) in rows)
    geom = ("net\tlayer\tx0_um\ty0_um\tx1_um\ty1_um\tsource\n" +
            "".join(f"{net}\t{layer}\t0\t-0.07\t1\t0.07\tpg_port\n"
                    for net in ("unknown", "VPWR")
                    for layer in ("met1", "met2")))
    _write(tmp_path / "em_pg_geometry.tsv", geom)
    return _write(tmp_path / "em_segments.csv", body)


# --------------------------------------------------------------- (a) PASS

def test_all_under_jmax_pass(tmp_path):
    # met1 Jmax per-width = 2.8mA/um = 2.8e-3 A/um. width=0.14um →
    # limit current ~= 3.92e-4 A. Currents here are ~1e-5 A → far under.
    csv = _csv(tmp_path, [("met1", 1.0e-5), ("met1", 3.0e-5), ("met2", 2.0e-5)])
    r = _run(csv, "--jmax", _jmax(tmp_path), "--json", tmp_path / "o.json")
    assert r.returncode == 0, r.stdout
    rep = json.loads((tmp_path / "o.json").read_text())
    assert rep["verdict"] == "PASS"
    assert rep["pass"] is True
    assert rep["summary"]["segments_screened"] == 3
    assert "lifetime_ratio" not in json.dumps(rep)
    assert "Black's lifetime" not in json.dumps(rep)


def test_all_under_jmax_pass_via_tech_lef(tmp_path):
    csv = _csv(tmp_path, [("met1", 1.0e-5), ("met1", 2.0e-5)])
    lef = _write(tmp_path / "tech.lef", TECH_LEF)
    r = _run(csv, "--tech-lef", lef, "--json", tmp_path / "o.json")
    assert r.returncode == 0, r.stdout
    rep = json.loads((tmp_path / "o.json").read_text())
    assert rep["verdict"] == "PASS"
    assert "met1" in rep["summary"]["jmax_layers"]


# --------------------------------------------------------------- (b) FAIL

def test_one_segment_over_jmax_fail(tmp_path):
    # met1 limit current ≈ 2.8e-3 * 0.14 = 3.92e-4 A. 5e-4 A is over.
    csv = _csv(tmp_path, [("met1", 1.0e-5), ("met1", 5.0e-4), ("met2", 2.0e-5)])
    r = _run(csv, "--jmax", _jmax(tmp_path), "--net", "VPWR",
             "--json", tmp_path / "o.json")
    assert r.returncode == 1, r.stdout
    rep = json.loads((tmp_path / "o.json").read_text())
    assert rep["verdict"] == "FAIL"
    assert rep["pass"] is False
    assert rep["offender_count"] >= 1
    off = rep["offenders"][0]
    # must name net + layer + density-vs-limit
    assert off["net"] == "VPWR"
    assert off["layer"] == "met1"
    assert off["utilization"] >= (1.0 - rep["margin"])
    assert off["limit"] > 0 and off["value"] >= off["limit"] * (1.0 - rep["margin"])
    msg = " ".join(f["message"] for f in rep["findings"]
                   if f["rule"] == "EM_CURRENT_DENSITY_OVER_JMAX")
    assert "met1" in msg and "VPWR" in msg and "Jmax" in msg


# ------------------------------------------- (c) §4.05: absent EM report

def test_absent_em_report_skipped_not_pass(tmp_path):
    missing = tmp_path / "does_not_exist"  # nothing discovered
    r = _run(missing, "--jmax", _jmax(tmp_path), "--json", tmp_path / "o.json")
    assert r.returncode == 3, r.stdout          # SKIPPED, never PASS
    assert r.returncode != 0
    rep = json.loads((tmp_path / "o.json").read_text())
    assert rep["verdict"] == "SKIPPED"
    assert rep["pass"] is False
    assert rep["skip_reason"] == "em_report_absent"


def test_empty_dir_em_report_skipped(tmp_path):
    empty = tmp_path / "reports"
    empty.mkdir()
    r = _run(empty, "--jmax", _jmax(tmp_path))
    assert r.returncode == 3, r.stdout
    assert '"verdict": "SKIPPED"' in r.stdout
    assert '"pass": false' in r.stdout


# ------------------------------------------- (d) §4.05: absent Jmax table

def test_absent_jmax_table_skipped_not_pass(tmp_path):
    csv = _csv(tmp_path, [("met1", 1.0e-5)])   # a real, all-under report
    r = _run(csv, "--json", tmp_path / "o.json")  # NO --jmax / --tech-lef
    assert r.returncode == 3, r.stdout          # SKIPPED (no reference), not PASS
    assert r.returncode != 0
    rep = json.loads((tmp_path / "o.json").read_text())
    assert rep["verdict"] == "SKIPPED"
    assert rep["pass"] is False
    assert rep["skip_reason"] == "jmax_reference_absent"


def test_jmax_path_missing_file_skipped(tmp_path):
    csv = _csv(tmp_path, [("met1", 1.0e-5)])
    r = _run(csv, "--jmax", tmp_path / "nope.json")
    assert r.returncode == 3, r.stdout
    assert '"verdict": "SKIPPED"' in r.stdout


def test_lef_without_current_density_skipped(tmp_path):
    csv = _csv(tmp_path, [("met1", 1.0e-5)])
    lef = _write(tmp_path / "bare.lef",
                 "LAYER met1\n  TYPE ROUTING ;\n  WIDTH 0.14 ;\nEND met1\n")
    r = _run(csv, "--tech-lef", lef)
    assert r.returncode == 3, r.stdout   # no DCCURRENTDENSITY → no reference


# --------------------------- §4.05: report+jmax present but nothing maps

def test_report_present_but_no_layer_match_skipped(tmp_path):
    # Segments only on met9, Jmax only knows met1/met2/via1 → cannot judge.
    csv = _csv(tmp_path, [("met9", 1.0e-5), ("met9", 2.0e-5)])
    r = _run(csv, "--jmax", _jmax(tmp_path), "--json", tmp_path / "o.json")
    assert r.returncode == 3, r.stdout
    rep = json.loads((tmp_path / "o.json").read_text())
    assert rep["verdict"] == "SKIPPED"
    assert rep["pass"] is False
    assert rep["skip_reason"] == "no_segment_maps_to_jmax_reference"


# --------------------------- extra: via/cut per-cut screening + JSON input

def test_via_cut_over_limit_fail_json_segments(tmp_path):
    # via1 per-cut limit = 0.29mA = 2.9e-4 A; 4e-4 A over.
    seg = _write(tmp_path / "em.json", {
        "power_nets": ["VPWR"],
        "segments": [
            {"net": "VPWR", "layer0": "met1", "layer1": "via1",
             "current_A": 4.0e-4},
        ],
    })
    r = _run(seg, "--jmax", _jmax(tmp_path), "--json", tmp_path / "o.json")
    assert r.returncode == 1, r.stdout
    rep = json.loads((tmp_path / "o.json").read_text())
    assert rep["verdict"] == "FAIL"
    assert rep["offenders"][0]["basis"] == "per_cut"


def test_margin_makes_marginal_segment_fail(tmp_path):
    # Choose a current at ~85% of Jmax; margin 0.2 requires <80% → FAIL.
    # met1 limit current = 2.8e-3 * 0.14 = 3.92e-4 A; 85% = 3.332e-4 A.
    csv = _csv(tmp_path, [("met1", 3.332e-4)])
    r = _run(csv, "--jmax", _jmax(tmp_path), "--margin", "0.2",
             "--json", tmp_path / "o.json")
    assert r.returncode == 1, r.stdout
    rep = json.loads((tmp_path / "o.json").read_text())
    assert rep["verdict"] == "FAIL"
    # same segment PASSES with margin 0.0 (still strictly under Jmax)
    r2 = _run(csv, "--jmax", _jmax(tmp_path), "--margin", "0.0")
    assert r2.returncode == 0, r2.stdout


def test_bad_margin_arg_error(tmp_path):
    csv = _csv(tmp_path, [("met1", 1.0e-5)])
    r = _run(csv, "--jmax", _jmax(tmp_path), "--margin", "1.5")
    assert r.returncode == 2


@pytest.mark.parametrize("case,current,expected_rc", [
    ("forward", 6.2e-6, 0),
    ("reverse", 6.2e-6, 0),
    ("over_limit", 6.2e-5, 1),
    ("multiple_cuts_do_not_divide_current", 6.2e-5, 1),
    ("unknown_endpoint", 6.2e-5, 3),
    ("missing_via", 6.2e-5, 3),
    ("missing_cut_limit", 6.2e-5, 3),
    ("ambiguous_cut", 6.2e-5, 3),
    ("ambiguous_unlimited_cut", 6.2e-5, 3),
    ("stacked_via_is_not_one_cut", 6.2e-5, 3),
])
def test_psm_metal_endpoints_need_explicit_unique_cut_authority(
        tmp_path, case, current, expected_rc):
    # Source-control fixture: PSM's native grammar uses two metal endpoints,
    # while the authority publishes cut current per area on a third named layer.
    # The arbitrary names deliberately carry no inferable layer numbering.
    routing = """
LAYER lower
  TYPE ROUTING ;
  DCCURRENTDENSITY AVERAGE 0.67 ;
END lower
LAYER upper
  TYPE ROUTING ;
  DCCURRENTDENSITY AVERAGE 0.67 ;
END upper
"""
    cut = """
LAYER bridge
  TYPE CUT ;
  DCCURRENTDENSITY AVERAGE 0.18 ;
END bridge
"""
    via = """
VIA native_bridge DEFAULT
  LAYER lower ;
  RECT -0.19 -0.13 0.19 0.13 ;
  LAYER bridge ;
  RECT -0.13 -0.13 0.13 0.13 ;
  LAYER upper ;
  RECT -0.19 -0.14 0.19 0.14 ;
END native_bridge
"""
    if case == "missing_via":
        via = ""
    elif case == "missing_cut_limit":
        cut = cut.replace("  DCCURRENTDENSITY AVERAGE 0.18 ;\n", "")
    elif case.startswith("ambiguous"):
        other = cut.replace("bridge", "other_bridge")
        if case == "ambiguous_unlimited_cut":
            other = other.replace("  DCCURRENTDENSITY AVERAGE 0.18 ;\n", "")
        cut += other
        via += via.replace("native_bridge", "second_native_bridge").replace(
            "LAYER bridge", "LAYER other_bridge")
    elif case == "multiple_cuts_do_not_divide_current":
        via = via.replace("  LAYER upper ;", "  RECT 0.39 -0.13 0.65 0.13 ;\n  LAYER upper ;")
    elif case == "stacked_via_is_not_one_cut":
        routing += routing.split("LAYER upper", 1)[0].replace("lower", "third")
        cut += cut.replace("bridge", "second_bridge")
        via = via.replace("END native_bridge", "  LAYER second_bridge ;\n  RECT 0 0 0.26 0.26 ;\n  LAYER third ;\n  RECT 0 0 0.26 0.26 ;\nEND native_bridge")
    layer0, layer1 = (("upper", "lower") if case == "reverse"
                      else ("lower", "other") if case == "unknown_endpoint"
                      else ("lower", "upper"))
    sys.path.insert(0, str(PROG.parent))
    import em_current_density_check as E
    table = E.parse_lef_jmax(routing + cut + via)
    # The producer's native row binds this actual cross section. An array's
    # current is compared as I/area, never divided by an assumed cut count.
    segment = {"net": "VPWR", "layer0": layer0, "layer1": layer1,
               "current_A": current, "native_layer": "bridge",
               "native_area_um2": 0.0676, "native_cuts": 1}
    row = E._screen_segment(segment, table, 0.1, 2.0)
    expected = "unscreened" if expected_rc == 3 else "ok" if expected_rc == 0 else "offender"
    assert row["status"] == expected, row
    if expected_rc == 3:
        assert row["reason"] == "via_cut_layer_not_in_jmax_reference"
    else:
        assert row["layer"] == "bridge"
        assert row["basis"] == "areal"
        assert row["current_A"] == current
        assert row["cross_section_area_um2"] == pytest.approx(0.0676)
        assert row["limit"] == pytest.approx(0.18e-3)
        assert row["value"] == pytest.approx(current / 0.0676)


@pytest.mark.parametrize("authority,area,expected", [
    ("lef", 0.2028, "offender"),
    ("lef", None, "unscreened"),
    ("json_per_cut", None, "ok"),
])
def test_cut_scalar_area_units_differ_from_explicit_per_cut_json(authority, area, expected):
    sys.path.insert(0, str(PROG.parent))
    import em_current_density_check as E
    # Identical numeric scalars carry different dimensions; 62uA is above
    # .18mA/um^2 * .2028um^2, but below an explicit .18mA per-cut limit.
    table = (E.parse_lef_jmax("LAYER bridge\n TYPE CUT ;\n DCCURRENTDENSITY AVERAGE 0.18 ;\nEND bridge\n")
             if authority == "lef" else E.parse_json_jmax({"layers": {
                 "bridge": {"kind": "cut", "jmax_mA_per_cut": 0.18}}}))
    row = E._screen_segment({"net": "VPWR", "layer0": "lower", "layer1": "bridge",
                             "current_A": 6.2e-5, "native_layer": "bridge",
                             "native_area_um2": area, "native_cuts": 3}, table, 0.1, 2.0)
    assert row["status"] == expected, row
    if authority == "lef" and area:
        assert row["basis"] == "areal"
        assert row["density_A_per_um2"] == pytest.approx(6.2e-5 / area)
    elif authority == "json_per_cut":
        assert row["basis"] == "per_cut"
        assert row["limit_A_per_cut"] == pytest.approx(0.18e-3)


@pytest.mark.parametrize("damage,expected", [
    ("none", "PASS"), ("over_limit", "FAIL"),
    ("node", "NOT_MEASURED"), ("current", "NOT_MEASURED"),
    ("layer", "NOT_MEASURED"), ("area", "NOT_MEASURED"),
    ("no_limit", "NOT_MEASURED"), ("missing_row", "NOT_MEASURED"),
    ("bound_native_diagonal", "PASS"),
    ("rounded_native_diagonal", "PASS"),
    ("inconsistent_native_diagonal", "NOT_MEASURED"),
])
def test_native_cut_area_reaches_the_gate_only_on_the_same_bound_segment(
        tmp_path, monkeypatch, damage, expected):
    import em_current_density_check as E
    project = tmp_path / "project"
    rpt = project / "reports/phase3"
    rpt.mkdir(parents=True)
    tech = rpt / "native.tlef"
    tech.write_text("LAYER wireA\n TYPE ROUTING ;\n WIDTH 1 ;\n THICKNESS 1 ;\n DCCURRENTDENSITY AVERAGE 1 ;\nEND wireA\n"
                    "LAYER cutA\n TYPE CUT ;\n DCCURRENTDENSITY AVERAGE 0.18 ;\nEND cutA\n"
                    "LAYER wireB\n TYPE ROUTING ;\n THICKNESS 1 ;\n DCCURRENTDENSITY AVERAGE 1 ;\nEND wireB\n"
                    "VIA native_cut\n LAYER wireA ;\n RECT -0.2 -0.2 0.2 0.2 ;\n LAYER cutA ;\n RECT -0.13 -0.13 0.13 0.13 ;\n LAYER wireB ;\n RECT -0.2 -0.2 0.2 0.2 ;\nEND native_cut\n")
    (rpt / "em.json").write_text(json.dumps({"tool": "openroad-psm", "native_rc": 0,
        "verdict": "MEASURED", "nets_analysed": ["PWR"]}))
    (rpt / "em_openroad_density.json").write_text(json.dumps({"verdict": "MEASURED",
        "execution": {"native_rc": 0}, "authority": {"snapshot": str(tech)},
        "pdk": {"name": "neutral"}, "power_basis": {"complete": True}, "nets": {"PWR": {}}}))
    header = "Node0 Layer,Node0 X location,Node0 Y location,Node1 Layer,Node1 X location,Node1 Y location,Current\n"
    density_header = "Layer,Node0 X,Node0 Y,Node1 X,Node1 Y,Current(A),Area(um^2),J(A/um^2),Jlimit(A/um^2),Ratio,Status,Cuts,Basis\n"
    current = 6.2e-5 if damage == "over_limit" else 1e-6
    area = 0.2028
    psm_rows = ["wireA,0,0,wireA,1,0,0.000001", f"wireA,0,0,wireB,0,0,{current}"]
    row = ["cutA", "0", "0", "0", "0", str(current), str(area), str(current / area),
           str(0.18e-3 * 0.9), str(current / area / (0.18e-3 * 0.9)),
           "VIOLATED" if damage == "over_limit" else "OK", "3", "AREAL"]
    if damage == "node": row[1] = "1"
    if damage == "current": row[5] = str(current * 2)
    if damage == "layer": row[0] = "wireA"
    if damage == "area": row[6] = "0"
    if damage == "no_limit": row[8:11] = ["0", "0", "NO_LIMIT"]; row[12] = "NO_LIMIT"
    density_rows = ["wireA,0,0,1,0,0.000001,1,0.000001,0.0009,0.001111111,OK,0,AREAL"]
    if damage != "missing_row": density_rows.append(",".join(row))
    if damage.endswith("native_diagonal"):
        i, a, j = (("1.374e-10", "1.2420e-1", "1.107e-9")
                   if damage != "bound_native_diagonal" else ("0.000001", "1", "0.000001"))
        if damage == "inconsistent_native_diagonal": j = "1.300e-9"
        psm_rows = [f"wireA,0,0,wireA,1,1,{i}"]
        density_rows = [f"wireA,0,0,1,1,{i},{a},{j},0.0009,{float(j) / 0.0009},OK,0,AREAL"]
    (rpt / "em_segments_PWR.csv").write_text(header + "\n".join(psm_rows) + "\n")
    (rpt / "em_segments.csv").write_text("Net," + header + "\n".join("PWR," + row for row in psm_rows) + "\n")
    (rpt / "em_openroad_density_PWR.csv").write_text(density_header + "\n".join(density_rows) + "\n")
    geometry = rpt / "em_pg_geometry.tsv"
    geometry.write_text("net\tlayer\tx0_um\ty0_um\tx1_um\ty1_um\tsource\nPWR\twireA\t0\t-0.5\t2\t0.5\tspecial_wire\n")
    verdict, report = E.evaluate(rpt / "em_segments.csv", None, None, 0.1, 2.0, None, 20,
                                 pg_geometry_path=geometry)
    assert verdict == expected, report
    assert report["pass"] is (expected == "PASS")
    if expected == "PASS":
        assert report["summary"]["segments_screened"] == (1 if damage.endswith("native_diagonal") else 2)
        assert report["summary"]["segments_unscreened"] == 0
        if damage.endswith("native_diagonal"):
            assert report["worst_segments"][0]["width_source"] == "bound_native_current_density"
    if expected == "FAIL":
        assert report["offender_count"] == 1
        assert report["offenders"][0]["layer"] == "cutA"
        assert report["offenders"][0]["cross_section_area_um2"] == pytest.approx(area)


def _corner_metrics(**rows):
    metrics = {}
    for corner, (violations, utilization) in rows.items():
        metrics[f"em_violations__corner:{corner}"] = violations
        metrics[f"em_worst_utilization_pct__corner:{corner}"] = utilization
    return metrics


def test_corners_above_the_pdk_temperature_basis_are_named_not_judged():
    from em_current_density_check import judge_em_corners
    metrics = _corner_metrics(tt_025C=(0, 16.5), ss_100C=(0, 14.6), ff_100C=(0, 25.3))
    out = judge_em_corners(metrics, ["tt_025C", "ss_100C", "ff_100C"],
                           {"tt_025C": 25.0, "ss_100C": 100.0, "ff_100C": 100.0}, 90.0)
    assert out["em_pdk_basis_temperature_c"] == 90.0
    assert out["em_violations"] == 0 and out["em_worst_utilization_pct"] == 16.5
    assert out["em_above_pdk_basis_temperature_c__corner:ss_100C"] == 100.0
    assert "em_corners_above_pdk_basis" not in out  # the row's check stays NOT_MEASURED


def test_a_violation_above_the_basis_still_counts():
    from em_current_density_check import judge_em_corners
    metrics = _corner_metrics(tt_025C=(0, 16.5), ff_100C=(3, 140.0))
    out = judge_em_corners(metrics, ["tt_025C", "ff_100C"], {"tt_025C": 25.0, "ff_100C": 100.0}, 90.0)
    assert out["em_violations"] == 3 and out["em_worst_utilization_pct"] == 140.0


def test_all_corners_inside_the_basis_are_judged_as_before():
    from em_current_density_check import judge_em_corners
    metrics = _corner_metrics(tt_025C=(0, 10.0), ss_125C=(0, 30.0))
    out = judge_em_corners(metrics, ["tt_025C", "ss_125C"], {"tt_025C": 25.0, "ss_125C": 125.0}, 125.0)
    assert out["em_corners_above_pdk_basis"] == 0
    assert out["em_violations"] == 0 and out["em_worst_utilization_pct"] == 30.0


def test_unknown_corner_temperature_is_not_judged_and_no_basis_keeps_old_behaviour():
    from em_current_density_check import judge_em_corners
    metrics = _corner_metrics(a=(0, 10.0), b=(0, 20.0))
    out = judge_em_corners(metrics, ["a", "b"], {"a": 25.0, "b": None}, 90.0)
    assert "em_corners_above_pdk_basis" not in out and out["em_worst_utilization_pct"] == 10.0
    out = judge_em_corners(metrics, ["a", "b"], {"a": 25.0, "b": None}, None)
    assert "em_corners_above_pdk_basis" not in out and out["em_worst_utilization_pct"] == 20.0


def test_a_pdk_without_a_temperature_basis_leaves_the_basis_check_not_measured():
    import flow_engine as engine
    from em_current_density_check import judge_em_corners
    out = judge_em_corners(_corner_metrics(a=(0, 10.0)), ["a"], {"a": 25.0}, None)
    assert "em_corners_above_pdk_basis" not in out and "em_pdk_basis_temperature_c" not in out
    row = next(row for row in json.loads(engine.TABLE.read_text())["steps"]
               if row["name"] == "candidate_electromigration")
    observed = engine.measure(row["checks"], out, {}, {"ic": True, "hard_ip": False})
    basis = next(item for item in observed if item["metric"] == "em_corners_above_pdk_basis")
    assert basis["status"] == "NOT_MEASURED" and "no temperature basis" in basis["missing"]


def test_registry_basis_temperatures_are_the_published_ones():
    import json as _json
    registry = _json.loads((Path(__file__).resolve().parents[1] / "pdk_registry.json").read_text())
    basis = {row["name"]: row["em_current_limits"]["temperature_c"]
             for row in registry["pdks"] if row.get("em_current_limits")}
    assert basis == {"sky130A": 90, "gf180mcuD": 125, "ihp-sg13g2": 105}


def test_no_judged_corner_leaves_the_row_unaggregated_instead_of_crashing():
    from em_current_density_check import judge_em_corners
    out = judge_em_corners(_corner_metrics(ss=(0, 14.6)), ["ss"], {"ss": 100.0}, 90.0)
    assert "em_violations" not in out and "em_worst_utilization_pct" not in out
    assert "em_corners_above_pdk_basis" not in out
    assert out["em_above_pdk_basis_temperature_c__corner:ss"] == 100.0
    out = judge_em_corners(_corner_metrics(ss=(2, 120.0)), ["ss"], {"ss": 100.0}, 90.0)
    assert out["em_violations"] == 2 and out["em_worst_utilization_pct"] == 120.0
    assert judge_em_corners({}, ["ss"], {"ss": None}, 90.0) == {"em_pdk_basis_temperature_c": 90.0}


ALUMINIUM = {"activation_energy_ev": 1.0, "current_exponent": 1.0}


@pytest.mark.parametrize("temperature", ["NaN", "-inf", "inf"])
@pytest.mark.parametrize("violations", [0, 2])
def test_nonfinite_liberty_temperature_cannot_clear_em(tmp_path, temperature, violations):
    import flow_engine as engine
    from em_current_density_check import judge_em_corners
    from timing_corner_coverage import liberty_pvt

    library = tmp_path / "ff.lib"
    library.write_text(f"nom_voltage : 1.8;\nnom_temperature : {temperature};\n")
    _, hot = liberty_pvt(library)
    rows = _corner_metrics(tt=(0, 10.0), ff=(violations, 120.0 if violations else 60.0))
    metrics = judge_em_corners(rows, ["tt", "ff"], {"tt": 25.0, "ff": hot}, 90.0, ALUMINIUM)
    row = next(row for row in json.loads(engine.TABLE.read_text())["steps"]
               if row["name"] == "candidate_electromigration")
    checks = {item["metric"]: item["status"]
              for item in engine.measure(row["checks"], metrics, {}, {"ic": True, "hard_ip": False})}
    assert checks["em_corners_above_pdk_basis"] == "NOT_MEASURED"
    assert checks["em_derated_worst_utilization_pct"] == "NOT_MEASURED"
    assert checks["em_violations"] == ("FAIL" if violations else "PASS")
    assert checks["em_worst_utilization_pct"] == ("FAIL" if violations else "PASS")


def test_black_derating_from_90_to_100_c_is_about_0_42():
    from em_current_density_check import em_derating_factor
    assert em_derating_factor(90.0, 100.0, ALUMINIUM) == pytest.approx(0.425, abs=0.001)
    assert em_derating_factor(90.0, 90.0, ALUMINIUM) == 1.0


def test_hot_corners_are_judged_against_the_derated_limit_and_both_results_are_reported():
    from em_current_density_check import judge_em_corners
    metrics = _corner_metrics(tt_025C=(0, 16.5), ss_100C=(0, 14.6), ff_100C=(0, 25.3))
    out = judge_em_corners(metrics, ["tt_025C", "ss_100C", "ff_100C"],
                           {"tt_025C": 25.0, "ss_100C": 100.0, "ff_100C": 100.0}, 90.0, ALUMINIUM)
    assert out["em_corners_above_pdk_basis"] == 0
    assert out["em_violations"] == 0 and out["em_worst_utilization_pct"] == 16.5  # PDK basis
    factor = out["em_derating_factor__corner:ff_100C"]
    assert out["em_derated_worst_utilization_pct__corner:ff_100C"] == pytest.approx(25.3 / factor)
    assert out["em_derated_worst_utilization_pct"] == pytest.approx(25.3 / factor)
    assert out["em_derating_activation_energy_ev"] == 1.0 and out["em_derating_current_exponent"] == 1.0


def test_a_current_between_the_derated_and_the_pdk_limit_fails_at_the_hot_corner():
    import flow_engine as engine
    from em_current_density_check import judge_em_corners
    # 60 % of Jmax(90 C): no PDK-basis violation, but above the 100 C derated limit (~42.5 %).
    out = judge_em_corners(_corner_metrics(tt_025C=(0, 10.0), ff_100C=(0, 60.0)), ["tt_025C", "ff_100C"],
                           {"tt_025C": 25.0, "ff_100C": 100.0}, 90.0, ALUMINIUM)
    assert out["em_violations"] == 0 and out["em_derated_worst_utilization_pct"] > 100
    row = next(row for row in json.loads(engine.TABLE.read_text())["steps"]
               if row["name"] == "candidate_electromigration")
    observed = {item["metric"]: item for item in engine.measure(row["checks"], out, {}, {"ic": True, "hard_ip": False})}
    assert observed["em_derated_worst_utilization_pct"]["status"] == "FAIL"
    assert observed["em_corners_above_pdk_basis"]["status"] == "PASS"


def test_an_unknown_metal_system_stays_not_measured(monkeypatch):
    import em_current_density_check as em
    assert em.em_temperature_derating("sky130A")["activation_energy_ev"] == 1.0
    assert em.em_temperature_derating("gf180mcuD") is None  # registry names no metal system
    assert em.em_temperature_derating("no_such_pdk") is None
    out = em.judge_em_corners(_corner_metrics(tt_025C=(0, 10.0), ff_100C=(0, 20.0)), ["tt_025C", "ff_100C"],
                              {"tt_025C": 25.0, "ff_100C": 100.0}, 90.0, None)
    assert "em_corners_above_pdk_basis" not in out and "em_derated_worst_utilization_pct" not in out


def test_the_design_statements_win_and_an_unusable_one_fails_closed():
    import em_current_density_check as em
    law = em.em_temperature_derating("sky130A", {"em_activation_energy_ev": 0.7, "em_current_exponent": 2})
    assert law["activation_energy_ev"] == 0.7 and law["current_exponent"] == 2.0
    assert "design" in law["label"]
    assert em.em_temperature_derating("sky130A", {"em_activation_energy_ev": {"conflicting_bounds": [0.7, 0.9]}}) is None
    assert em.em_temperature_derating("sky130A", {"em_activation_energy_ev": -1}) is None
    metrics = _corner_metrics(tt_025C=(0, 10.0), ff_100C=(0, 60.0))
    out = em.judge_em_corners(metrics, ["tt_025C", "ff_100C"], {"tt_025C": 25.0, "ff_100C": 100.0}, 90.0,
                              None, design_temperature=85.0)
    # The design's EM junction temperature is inside the PDK basis: no corner needs a derating.
    assert out["em_design_temperature_c"] == 85.0 and out["em_corners_above_pdk_basis"] == 0
    assert out["em_derated_worst_utilization_pct"] == 60.0


def test_the_sky130_metal_system_matches_its_al_flow_cut_sizes():
    import json as _json
    from pathlib import Path as _Path
    registry = _json.loads((_Path(__file__).resolve().parents[1] / "pdk_registry.json").read_text())
    rule = next(row for row in registry["pdks"] if row["name"] == "sky130A")["em_current_limits"]
    assert rule["metal_system"] == "aluminium"
    # periphery rules flagged AL: via.1a 0.150, via2.1a 0.200, via3.1 0.200 um
    assert [rule["layers"][n]["cut_size_um"][0] for n in ("via", "via2", "via3")] == [0.15, 0.20, 0.20]


_EM_OPENING = "########## EM current-density signoff ##########\n"
_EM_CLOSING = "#" * 47 + "\n"


def _native_em_summary(net, corner, percent, violations=0):
    return (
        _EM_OPENING
        + f"Net : {net}\nCorner : {corner}\n"
        + "Segments checked : 10\nWith J-limit : 10\n"
        + "No J-limit (skipped) : 0\nNo area (skipped) : 0\n"
        + f"Worst utilization : {percent} %\nViolations : {violations}\n"
        + f"Verdict : {'FAIL' if violations else 'PASS'}\n"
        + _EM_CLOSING
    )


def _native_em_metrics(report):
    pytest.importorskip("librelane")
    from flow_em_corners import current_density_metrics

    return current_density_metrics(report, ["VPWR", "VGND"], "hot")


@pytest.mark.parametrize(("net", "corner"), [("VGND", "foreign_corner"), ("foreign_rail", "hot"), ("", "")])
@pytest.mark.parametrize("markers", ["bounded", "missing_open", "missing_both"])
def test_native_em_report_excludes_foreign_partial_summary(net, corner, markers):
    supply = _native_em_summary("VPWR", "hot", 5.00)
    ground = _native_em_summary("VGND", "hot", 5.53)
    foreign = _native_em_summary(net, corner, 110, violations=1)
    if markers != "bounded":
        foreign = foreign.removeprefix(_EM_OPENING)
    if markers == "missing_both":
        foreign = foreign.removesuffix(_EM_CLOSING)
        ground = ground.removesuffix(_EM_CLOSING)
    report = f"=== EM_NET VPWR ===\n{supply}=== EM_NET VGND ===\n{ground}{foreign}"

    assert _native_em_metrics(report) == {"em_partial_worst_utilization_pct": 5.53}


@pytest.mark.parametrize("closing", ["bounded", "missing_close"])
def test_native_em_report_retains_derated_failure_before_foreign_summaries(closing):
    pytest.importorskip("librelane")
    from em_current_density_check import em_temperature_derating, judge_em_corners

    supply = _native_em_summary("VPWR", "hot", 41.56)
    ground = _native_em_summary("VGND", "hot", 47.78).removeprefix(_EM_OPENING)
    if closing == "missing_close":
        ground = ground.removesuffix(_EM_CLOSING)
    foreign = _native_em_summary("VGND", "foreign_corner", 110, violations=1)
    report = f"=== EM_NET VPWR ===\n{supply}=== EM_NET VGND ===\n{ground}{foreign}{foreign}"
    result = _native_em_metrics(report)

    assert result == {"em_partial_worst_utilization_pct": 47.78}
    judged = judge_em_corners({f"{key}__corner:hot": value for key, value in result.items()},
                              ["hot"], {"hot": 100.0}, 90.0, em_temperature_derating("sky130A", {}))
    assert judged["em_derated_worst_utilization_pct"] == pytest.approx(112.50, abs=0.005)


def _run_native_em_fixture(tmp_path, monkeypatch, stdout, *, killed=False):
    from types import SimpleNamespace

    pytest.importorskip("librelane")
    from flow_em_corners import CurrentDensityReport
    from librelane.state import DesignFormat

    tech_lef = tmp_path / "nom.tlef"
    tech_lef.write_text(TECH_LEF)
    step = object.__new__(CurrentDensityReport)
    step.step_dir = str(tmp_path)
    step.config = {"VDD_NETS": ["VPWR"], "GND_NETS": ["VGND"], "DEFAULT_CORNER": "hot",
                   "TECH_LEFS": [tech_lef], "PDK": "test-pdk", "LIB": ["test.lib"],
                   "VSRC_LOC_FILES": {}, "PNR_CORNERS": None, "LAYERS_RC": None,
                   "VIAS_R": None, "DEDUPLICATE_CORNERS": False}
    step.toolbox = SimpleNamespace(
        filter_views=lambda config, views, **kwargs: views["hot"] if isinstance(views, dict) else views,
        get_timing_files_categorized=lambda config, corner: (None, [], None, None),
        get_lib_voltage=lambda library: None,
    )
    # Use a real, harmless child. Keep LibreLane's output, wait and alert paths.
    script = f"print({stdout!r}, end='', flush=True)"
    if killed:
        script += "\nimport os, signal\nos.kill(os.getpid(), signal.SIGKILL)"
    monkeypatch.setattr(step, "get_command", lambda: [sys.executable, "-c", script])
    monkeypatch.setattr(step, "prepare_env", lambda env, state: env)
    _, metrics = step.run({DesignFormat.SPEF: {"hot": ["test.spef"]}})
    return {name: value for name, value in metrics.items() if name.startswith("em_")}


_IR_REPORT = (
    "%OL_CREATE_REPORT irdrop.rpt\nWorstcase voltage : 1.8 V\n"
    "Average IR drop : 0.01 V\nWorstcase IR drop : 0.02 V\n%OL_END_REPORT\n"
)


def test_native_em_processor_grades_current_invocation(tmp_path, monkeypatch):
    pytest.importorskip("librelane")
    from librelane.steps.openroad import IRDropReport

    read_ir = IRDropReport.metrics_from_report

    def replace_em_file(report):
        (tmp_path / "em.rpt").write_text(_native_em_summary("VGND", "hot", 120, violations=1))
        return read_ir(report)

    monkeypatch.setattr(IRDropReport, "metrics_from_report", staticmethod(replace_em_file))
    supply = _native_em_summary("VPWR", "hot", 5.00)
    ground = _native_em_summary("VGND", "hot", 5.53)
    report = f"%OL_CREATE_REPORT em.rpt\n=== EM_NET VPWR ===\n{supply}=== EM_NET VGND ===\n{ground}%OL_END_REPORT\n"

    assert _run_native_em_fixture(tmp_path, monkeypatch, _IR_REPORT + report) == {
        "em_violations": 0, "em_worst_utilization_pct": 5.53,
    }
    assert _run_native_em_fixture(tmp_path, monkeypatch, _IR_REPORT + "%OL_METRIC_I em_violations 0\n") == {}


@pytest.mark.parametrize("alert", [False, True], ids=["without-alert", "with-alert"])
def test_native_em_child_failure_precedes_damaged_report(tmp_path, monkeypatch, alert):
    pytest.importorskip("librelane")
    from librelane.steps import StepError, StepException

    damaged = _native_em_summary("VGND", "hot", 5.53).replace("Verdict : PASS", "Verdict : FAIL")
    report = f"%OL_CREATE_REPORT em.rpt\n=== EM_NET VGND ===\n{damaged}"
    if alert:
        report += "[ERROR PSM-0069] Native child detail\n"
    expected = StepError if alert else StepException
    detail = "failed with the following errors" if alert else "failed with an unexpected error"
    with pytest.raises(expected, match=detail) as terminal:
        _run_native_em_fixture(tmp_path, monkeypatch, report, killed=True)
    if alert:
        assert "[PSM-0069] Native child detail" in str(terminal.value)


def test_successful_native_em_child_preserves_conclusive_fail(tmp_path, monkeypatch):
    pytest.importorskip("librelane")
    from librelane.steps import StepError

    ground = _native_em_summary("VGND", "hot", 112, violations=1).removeprefix(_EM_OPENING)
    report = f"%OL_CREATE_REPORT em.rpt\n=== EM_NET VGND ===\n{ground}%OL_END_REPORT\n"
    assert _run_native_em_fixture(tmp_path, monkeypatch, _IR_REPORT + report) == {
        "em_violations": 1, "em_worst_utilization_pct": 112.0,
    }

    damaged = ground.replace("112 %", "5.53 %").replace("Violations : 1", "Violations : 0")
    report = f"%OL_CREATE_REPORT em.rpt\n=== EM_NET VGND ===\n{damaged}%OL_END_REPORT\n"
    with pytest.raises(StepError, match="Native current-density report verdict is FAIL"):
        _run_native_em_fixture(tmp_path, monkeypatch, _IR_REPORT + report)


@pytest.mark.parametrize("complete", [True, False])
def test_per_net_native_em_reports_are_judged_as_one_corner(tmp_path, complete):
    pytest.importorskip("librelane")
    from flow_em_corners import current_density_metrics, merge_em_nets

    supply = "=== EM_NET VPWR ===\n" + _native_em_summary("VPWR", "hot", 84.2)
    ground = "=== EM_NET VGND ===\n" + _native_em_summary("VGND", "hot", 110, violations=3)
    parts = []
    for net, report, done in (("VPWR", supply, True), ("VGND", ground, complete)):
        directory = tmp_path / f"net_{net}"
        directory.mkdir()
        (directory / "irdrop.rpt").write_text(f"{net}\n")
        metrics = {"ir__drop__worst": 0.01, "em_violations": 0}
        parts.append((metrics, directory, {"em_report": report, "em_complete": done}))
    merged = merge_em_nets(parts, tmp_path, "hot", ["VPWR", "VGND"])
    single = current_density_metrics(supply + ground, ["VPWR", "VGND"], "hot", complete=complete)
    assert {key: value for key, value in merged.items() if key.startswith("em_")} == single
    assert single["em_violations"] == 3 and single["em_worst_utilization_pct"] == 110
    assert (tmp_path / "em.rpt").read_text() == supply + ground
    assert (tmp_path / "irdrop.rpt").read_text() == "VPWR\nVGND\n"


def test_native_em_script_gives_a_ground_net_alone_the_power_net_voltages(tmp_path, monkeypatch):
    pytest.importorskip("librelane")
    supply = _native_em_summary("VPWR", "hot", 5.00)
    report = f"%OL_CREATE_REPORT em.rpt\n=== EM_NET VPWR ===\n{supply}%OL_END_REPORT\n"
    _run_native_em_fixture(tmp_path, monkeypatch, _IR_REPORT + report)
    script = (tmp_path / "current_density.tcl").read_text()
    assert script.index("set_pdnsim_net_voltage -net $net -voltage $::env(LIB_VOLTAGE)") < script.index(
        "source $::env(VIBEIC_IR_SCRIPT)")
