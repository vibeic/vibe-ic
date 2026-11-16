"""Native IR/PSM report consumers compare engineering numbers without passports."""
from pathlib import Path
import csv
import json
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import em_current_density_check as em


@pytest.fixture
def density(tmp_path):
    rpt = tmp_path / "reports/phase3"
    rpt.mkdir(parents=True)
    lef = rpt / "native.tlef"
    lef.write_text("LAYER met1\n TYPE ROUTING ;\n WIDTH 0.14 ;\n THICKNESS 0.35 ;\n DCCURRENTDENSITY AVERAGE 2.8 ;\nEND met1\n")
    table, _ = em.native_jmax_table(lef.read_text())
    limit = table["met1"]["jmax_areal_A_per_um2"] * (1-em._DEFAULT_MARGIN)
    subject = {"tool": "openroad-psm", "verdict": "MEASURED", "nets_analysed": ["VDD"], "native_rc": 0}
    doc = {"verdict": "MEASURED", "execution": {"native_rc": 0}, "authority": {"snapshot": str(lef)},
           "pdk": {"name": "neutral"}, "power_basis": {"complete": True}, "nets": {"VDD": {}}}
    (rpt / "em.json").write_text(json.dumps(subject))
    (rpt / "em_openroad_density.json").write_text(json.dumps(doc))
    psm = rpt / "em_segments_VDD.csv"
    psm.write_text("Node0 Layer,Node0 X location,Node0 Y location,Node1 Layer,Node1 X location,Node1 Y location,Current\nmet1,0,0,met1,1,0,0.00001\n")
    native = rpt / "em_openroad_density_VDD.csv"
    row = {"Layer": "met1", "Status": "OK", "Basis": "AREAL", "Node0 X": 0, "Node0 Y": 0,
           "Node1 X": 1, "Node1 Y": 0, "Current(A)": 1e-5, "Jlimit(A/um^2)": limit,
           "Ratio": (1e-5/.049)/limit, "J(A/um^2)": 1e-5/.049, "Area(um^2)": .049, "Cuts": 0}
    write_rows(native, [row])
    return tmp_path, rpt, doc, row


def write_rows(path, rows):
    with path.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)


def update_doc(density, **fields):
    _, rpt, doc, _ = density
    doc.update(fields)
    (rpt / "em_openroad_density.json").write_text(json.dumps(doc))


def test_psm_density_pass_needs_no_input_hashes_or_log_stamps(density):
    project, _, _, _ = density
    result = em.validate_native_density(project, segment_geometry={})
    assert result["valid"] and result["verdict"] == "PASS"
    assert result["nets"]["VDD"]["checked"] == 1
    assert "authority_sha256" not in result


def test_native_overlimit_segment_keeps_fail(density):
    project, rpt, _, row = density
    row.update(Status="VIOLATED", Ratio=2)
    write_rows(rpt / "em_openroad_density_VDD.csv", [row])
    result = em.validate_native_density(project, segment_geometry={})
    assert result["valid"] and result["verdict"] == "FAIL"
    assert result["violations"] == 1


def test_native_failure_is_not_diluted_by_missing_power_coverage(density):
    project, _, _, _ = density
    update_doc(density, verdict="FAIL", power_basis={"complete": False})
    result = em.validate_native_density(project)
    assert result["valid"] and result["verdict"] == "FAIL"


@pytest.mark.parametrize("damage", ["rc", "missing_csv", "psm_row_missing", "missing_supply", "no_limit", "incomplete_power", "wrong_limit"])
def test_native_missing_or_invalid_measurements_do_not_pass(density, damage):
    project, rpt, _, row = density
    if damage == "rc":
        update_doc(density, execution={"native_rc": 127})
    elif damage == "missing_csv":
        (rpt / "em_openroad_density_VDD.csv").unlink()
    elif damage == "psm_row_missing":
        (rpt / "em_segments_VDD.csv").write_text("Current\n")
    elif damage == "missing_supply":
        subject = json.loads((rpt / "em.json").read_text())
        subject["nets_analysed"].append("VSS")
        (rpt / "em.json").write_text(json.dumps(subject))
    elif damage == "no_limit":
        row["Status"] = "NO_LIMIT"
        write_rows(rpt / "em_openroad_density_VDD.csv", [row])
    elif damage == "incomplete_power":
        update_doc(density, power_basis={"complete": False})
    elif damage == "wrong_limit":
        row["Jlimit(A/um^2)"] *= 2
        write_rows(rpt / "em_openroad_density_VDD.csv", [row])
    result = em.validate_native_density(project, segment_geometry={})
    assert result["verdict"] == "NOT_MEASURED"


def test_old_identity_metadata_cannot_invalidate_native_numbers(density):
    project, _, _, _ = density
    update_doc(density, schema="old", source_identity="changed", inputs={"layout": {"sha256": "wrong"}},
               outputs={"old": "wrong"}, step24_primary={"valid": False}, librelane_ir={"adopted": False})
    result = em.validate_native_density(project)
    assert result["valid"] and result["verdict"] == "PASS"


@pytest.mark.parametrize("drop,verdict", [(49999, "PASS"), (50000, "PASS"), (50001, "FAIL")])
def test_ir_native_number_uses_original_five_percent_limit(tmp_path, drop, verdict):
    rpt = tmp_path / "reports/phase3"
    rpt.mkdir(parents=True)
    (rpt / "ir_drop.json").write_text(json.dumps({"verdict": "PASS", "native_rc": 0, "worst_ir_uv": drop, "vdd_v": 1.0}))
    result = em.validate_primary_ir(tmp_path)
    assert result["valid"] and result["verdict"] == verdict
    assert result["budget_uv"] == 50000


@pytest.mark.parametrize("fields", [{"native_rc": 127}, {"unconnected_supply_pins": 1},
    {"nets_analysis_failed": ["VSS"]}, {"worst_ir_uv": None}, {"vdd_v": None}])
def test_ir_missing_tool_or_supply_measurement_remains_unmeasured(tmp_path, fields):
    rpt = tmp_path / "reports/phase3"
    rpt.mkdir(parents=True)
    native = {"verdict": "PASS", "native_rc": 0, "worst_ir_uv": 1, "vdd_v": 1.0}
    native.update(fields)
    (rpt / "ir_drop.json").write_text(json.dumps(native))
    result = em.validate_primary_ir(tmp_path)
    assert not result["valid"] and result["verdict"] == "NOT_MEASURED"


def test_malformed_old_ir_receipt_does_not_hide_current_native_result(tmp_path):
    rpt = tmp_path / "reports/phase3"
    rpt.mkdir(parents=True)
    (rpt / "ir_drop_librelane.json").write_text("not a receipt")
    (rpt / "ir_drop.json").write_text(json.dumps({"verdict": "FAIL", "worst_ir_uv": 100, "vdd_v": 1.0}))
    result = em.validate_primary_ir(tmp_path)
    assert result["valid"] and result["verdict"] == "FAIL"


@pytest.mark.parametrize("current,expected", [(1e-5, "PASS"), (1e-3, "FAIL")])
def test_production_consumer_keeps_current_width_and_native_limit(density, current, expected):
    project, rpt, _, row = density
    segment = rpt / "em_segments_VDD.csv"
    segment.write_text("Node0 Layer,Node0 X location,Node0 Y location,Node1 Layer,Node1 X location,Node1 Y location,Current\n"
                       f"met1,0,0,met1,1,0,{current}\n")
    row.update({"Current(A)": current, "J(A/um^2)": current/.049,
                "Ratio": (current/.049)/row["Jlimit(A/um^2)"],
                "Status": "OK" if expected == "PASS" else "VIOLATED"})
    write_rows(rpt / "em_openroad_density_VDD.csv", [row])
    geometry = rpt / "em_pg_geometry.tsv"
    geometry.write_text("net\tlayer\tx0_um\ty0_um\tx1_um\ty1_um\tsource\n"
                        "VDD\tmet1\t0\t-0.07\t1\t0.07\tpg_port\n")
    verdict, report = em.evaluate(segment, None, None, em._DEFAULT_MARGIN, em._DEFAULT_BLACKS_N,
                                  "VDD", 20, pg_geometry_path=geometry)
    assert verdict == expected, report
    assert report["summary"]["segments_screened"] == 1
    assert report["worst_segments"][0]["width_um"] == pytest.approx(.14)


def test_sky130_cut_limit_is_the_foundry_current_per_via():
    lef = ("LAYER met1\n TYPE ROUTING ;\n WIDTH 0.14 ;\n THICKNESS 0.35 ;\n"
           " DCCURRENTDENSITY AVERAGE 2.8 ;\nEND met1\n"
           "LAYER via\n TYPE CUT ;\n WIDTH 0.15 ;\n"
           " DCCURRENTDENSITY AVERAGE 0.29 ; # mA per via Iavg_max at Tj = 90oC\nEND via\n"
           "LAYER met2\n TYPE ROUTING ;\n WIDTH 0.14 ;\n THICKNESS 0.35 ;\n"
           " DCCURRENTDENSITY AVERAGE 2.8 ;\nEND met2\n"
           "VIA M1M2_PR DEFAULT\n LAYER via ;\n  RECT -0.075 -0.075 0.075 0.075 ;\n"
           " LAYER met1 ;\n  RECT -0.16 -0.13 0.16 0.13 ;\n"
           " LAYER met2 ;\n  RECT -0.13 -0.16 0.13 0.16 ;\nEND M1M2_PR\n")
    table, authority = em.native_jmax_table(lef, "sky130A")
    assert table["via"]["jmax_per_cut_A"] == pytest.approx(0.29e-3)
    assert "jmax_areal_A_per_um2" not in table["via"]
    assert authority["temperature_c"] == 90 and authority["source"]["sha256"]
    assert "via per_cut 0.00029\n" in em.native_limits(lef, 0.0, "sky130A")
    # Without a named PDK the raw LEF scalar keeps its literal areal reading.
    assert "via 0.00029\n" in em.native_limits(lef, 0.0)


def test_ihp_sg13g2_cut_limit_is_the_foundry_current_per_via():
    # SG13G2 process spec 2.15 states Via1 as 0.4 mA/Via; the tech LEF carries
    # the same number as DCCURRENTDENSITY AVERAGE on a 0.19 um cut.
    lef = ("LAYER Metal1\n TYPE ROUTING ;\n WIDTH 0.16 ;\n THICKNESS 0.40 ;\n"
           " DCCURRENTDENSITY AVERAGE 1 ;\nEND Metal1\n"
           "LAYER Via1\n TYPE CUT ;\n DCCURRENTDENSITY AVERAGE 0.4 ;\nEND Via1\n"
           "LAYER Metal2\n TYPE ROUTING ;\n WIDTH 0.20 ;\n THICKNESS 0.45 ;\n"
           " DCCURRENTDENSITY AVERAGE 2 ;\nEND Metal2\n"
           "VIA Via1_XX DEFAULT\n LAYER Metal1 ;\n  RECT -0.145 -0.105 0.145 0.105 ;\n"
           " LAYER Via1 ;\n  RECT -0.095 -0.095 0.095 0.095 ;\n"
           " LAYER Metal2 ;\n  RECT -0.145 -0.1 0.145 0.1 ;\nEND Via1_XX\n")
    table, authority = em.native_jmax_table(lef, "ihp-sg13g2")
    assert table["via1"]["jmax_per_cut_A"] == pytest.approx(0.4e-3)
    assert "jmax_areal_A_per_um2" not in table["via1"]
    assert authority["temperature_c"] == 105 and authority["source"]["sha256"]
    assert "Via1 per_cut 0.0004\n" in em.native_limits(lef, 0.0, "ihp-sg13g2")
    assert "Via1 0.0004\n" in em.native_limits(lef, 0.0)
    # 0.1 mA through one cut: 25 % of the per-via limit, not 0.1/0.0361 mA/um^2
    # against 0.4 mA/um^2 (693 %), which the areal reading would report.
    segment = {"net": "VPWR", "layer0": "metal1", "layer1": "metal2", "current_A": 1e-4,
               "native_basis": "PER_CUT", "native_cuts": 1}
    row = em._screen_segment(segment, table, 0.0, 2.0)
    assert row["status"] == "ok" and row["basis"] == "per_cut"
    assert row["utilization"] == pytest.approx(0.25)
    areal, _ = em.native_jmax_table(lef)
    old = em._screen_segment(dict(segment, native_layer="via1", native_area_um2=0.0361),
                             areal, 0.0, 2.0)
    assert old["status"] == "offender" and old["utilization"] == pytest.approx(1e-4 / 0.0361 / 0.4e-3)
