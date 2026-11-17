"""Post-route redundant vias (tapeout plan P1.9 stage 2): the pass's record,
the off-by-default step and its place in the step table. The pass itself
(redundant_vias.tcl) runs in OpenROAD and is measured on real designs."""
import json
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parents[1]
PLUGIN = HERE / "librelane_plugins" / "librelane_plugin_vibeic"


def test_report_is_read_as_counts_and_per_layer_single_cut(tmp_path):
    pytest.importorskip("librelane")
    from librelane_plugins.librelane_plugin_vibeic.redundant_vias import read_report
    report = tmp_path / "redundant_vias.txt"
    report.write_text("mode insert\nbaseline_markers 0\nfinal_markers 0\nreverted_all 0\n"
                      "candidates 3\nkept 2\nswap n1 10 20 Via1_HV Via1_2CUT_H\n"
                      "swap n2 30 40 Via2_VH Via2_2CUT_V\nsingle_cut Via1 2 1\nsingle_cut Via2 1 0\n")
    record = read_report(str(report))
    assert record["kept"] == 2 and record["swaps"] == 2 and record["final_markers"] == 0
    assert record["single_cut"] == {"Via1": (2, 1), "Via2": (1, 0)}


def test_step_is_off_by_default_and_reextracts_only_on_change():
    pytest.importorskip("librelane")
    from librelane_plugins.librelane_plugin_vibeic.redundant_vias import RedundantVias
    option = next(v for v in RedundantVias.config_vars if v.name == "VIBEIC_REDUNDANT_VIAS")
    assert option.default is False
    steps = json.loads((HERE.parent / "flow" / "steps.json").read_text())["steps"]
    tool = next(row for row in steps if row["name"] == "post_route_timing_repair")["tool"]
    order = tool["steps"]
    assert order.index("Vibeic.RedundantVias") + 1 == order.index("Vibeic.RCXAfterRedundantVias")
    assert order.index("Vibeic.RCXAfterRedundantVias") < order.index("OpenROAD.STAPostPNR")
    assert {"metric": "vibeic__redundant_vias__changed",
            "steps": ["Vibeic.RCXAfterRedundantVias"]} in tool["skip_when_unchanged"]


def test_pass_offers_only_the_pdks_own_vias_and_checks_with_the_router():
    text = (PLUGIN / "redundant_vias.tcl").read_text()
    assert "getVias" in text and "rv_cuts $via] == 2" in text
    assert "drt::check_drc" in text
    assert "dbTechVia_create" not in text and "dbVia_create" not in text
    # Only candidates the signoff-deck characterization accepted reach insertion.
    assert "VIBEIC_RV_ALLOWED" in text and 'mode eq "survey"' in text


def test_characterization_runs_the_flows_own_signoff_drc_steps():
    pytest.importorskip("librelane")
    from librelane.steps.klayout import DRC as KLayoutDRC
    from librelane.steps.magic import DRC as MagicDRC
    from librelane_plugins.librelane_plugin_vibeic import redundant_vias
    names = {v.name for v in redundant_vias.RedundantVias.config_vars}
    assert {v.name for v in MagicDRC.config_vars + KLayoutDRC.config_vars} <= names
    assert redundant_vias.MagicDRC is MagicDRC and redundant_vias.KLayoutDRC is KLayoutDRC


DEF = """VERSION 5.8 ;
NETS 2 ;
- n\\[1\\] ( u1 A ) ( u2 Z ) + USE SIGNAL
  + ROUTED Metal2 ( 1000 0 ) ( * 4000 ) Via2_VH
    NEW Metal3 ( 1000 4000 ) ( 6000 * )
    NEW Metal2 ( 1000 2000 ) RECT ( -10 -10 10 10 ) ;
- n2 ( u3 A )
  + ROUTED Metal1 ( 0 0 ) Via1_HV ( * 0 ) Via2_VH ( 3000 * ) ;
END NETS
"""
LAYERS = {"Via1_HV": ("Metal1", "Via1", "Metal2"), "Via2_VH": ("Metal2", "Via2", "Metal3"),
          "Via2_2CUT_H": ("Metal2", "Via2", "Metal3")}


def test_routed_def_gives_segments_vias_and_wire_directions_at_a_site():
    pytest.importorskip("librelane")
    from librelane_plugins.librelane_plugin_vibeic.redundant_vias import def_routing, signature
    segments, vias = def_routing(DEF, LAYERS)
    assert segments["n[1]"] == [("Metal2", 1000, 0, 1000, 4000), ("Metal3", 1000, 4000, 6000, 4000)]
    assert vias["n[1]"] == [("Via2_VH", 1000, 4000)]
    # Metal2 ends at the via from the south; Metal3 leaves east.
    assert signature(segments["n[1]"], vias["n[1]"], "Metal2", 1000, 4000, LAYERS) == "S"
    assert signature(segments["n[1]"], vias["n[1]"], "Metal3", 1000, 4000, LAYERS) == "E"
    # A wire running through the point counts both ways.
    assert signature(segments["n[1]"], vias["n[1]"], "Metal2", 1000, 2000, LAYERS) == "NS"
    assert signature(segments["n[1]"], vias["n[1]"], "Metal1", 1000, 2000, LAYERS) == "none"
    # Via1 and Via2 on one point share Metal2: a stack is never characterized.
    assert vias["n2"] == [("Via1_HV", 0, 0), ("Via2_VH", 0, 0)]
    assert signature(segments["n2"], vias["n2"], "Metal2", 0, 0, LAYERS) == "stack"
    assert signature(segments["n2"], vias["n2"], "Metal3", 0, 0, LAYERS) == "E"


def test_cell_is_the_via_with_default_width_wires_in_the_site_directions():
    pytest.importorskip("librelane")
    from librelane_plugins.librelane_plugin_vibeic.redundant_vias import cell_shapes
    via = [("Via2", -780, -260, -260, 260), ("Metal2", -780, -380, 780, 380)]
    shapes = cell_shapes(via, "Metal2", "Metal3", "NS", "W", {"Metal2": 560, "Metal3": 560}, 2000)
    assert shapes[:2] == via
    assert shapes[2:] == [("Metal2", -280, -280, 280, 4000), ("Metal2", -280, -4000, 280, 280),
                          ("Metal3", -4000, -280, 280, 280)]
    assert cell_shapes(via, "Metal2", "Metal3", "none", "none", {"Metal2": 560, "Metal3": 560}, 2000) == via


def test_survey_layer_map_and_report_boxes_are_read(tmp_path):
    pytest.importorskip("librelane")
    from librelane_plugins.librelane_plugin_vibeic.redundant_vias import (
        layer_map, read_survey, report_boxes)
    survey = tmp_path / "survey.txt"
    survey.write_text("dbu 2000\ndef /x/in.def\nvialayers Via2_VH Metal2 Via2 Metal3\nwidth Metal2 560\n"
                      "viabox Via2_2CUT_H Via2 -780 -260 -260 260\nsite 0 10 20 Via2_VH n1 Via2_2CUT_H Via2_2CUT_V\n")
    record = read_survey(str(survey))
    assert record["dbu"] == 2000 and record["def"] == "/x/in.def"
    assert record["vialayers"]["Via2_VH"] == ("Metal2", "Via2", "Metal3")
    assert record["viabox"]["Via2_2CUT_H"] == [("Via2", -780, -260, -260, 260)]
    assert record["sites"] == [(0, 10, 20, "Via2_VH", "n1", ["Via2_2CUT_H", "Via2_2CUT_V"])]
    lmap = tmp_path / "pdk.map"
    lmap.write_text("# comment\nMetal2 NET,SPNET,PIN 36 0\nMetal2 LABEL 36 10\nNAME Metal2/PIN 36 10\nVia2 VIA 38 0\n")
    assert layer_map(str(lmap)) == {"Metal2": (36, 0), "Via2": (38, 0)}
    rdb = tmp_path / "drc.lyrdb"
    rdb.write_text('<?xml version="1.0" encoding="utf8"?><report-database><items>'
                   "<item><category>V2.3b</category><values><value>edge-pair: (1.5,2;1.5,2.3)|(1.4,2.3;1.4,2)</value></values></item>"
                   "<item><category>x</category><values><value>box: (10,20;10.05,20.05)</value></values></item>"
                   "</items></report-database>")
    assert report_boxes(str(rdb)) == [(1.4, 2.0, 1.5, 2.3), (10.0, 20.0, 10.05, 20.05)]


@pytest.mark.parametrize("layer,expected", [("lower", 1), ("cut", 1), ("upper", 1),
                                           ("unrelated", 0), (None, 1)])
def test_native_marker_implicates_only_a_layer_the_candidate_touches(tmp_path, layer, expected):
    import subprocess
    import shutil
    executable = shutil.which("openroad")
    if executable is None:
        pytest.skip("OpenROAD Tcl interpreter required")
    report = tmp_path / "router.rpt"
    suffix = "" if layer is None else " on Layer " + layer
    report.write_text("violation type: Metal Spacing\n"
                      "bbox = (0.0, 0.0) - (0.1, 0.1)" + suffix + "\n")
    script = tmp_path / "marker.tcl"
    script.write_text("source {" + str(PLUGIN / "redundant_vias.tcl") + "}\n" + r'''
proc candidate {method} {
    if {$method eq "getBoxes"} { return {lower_shape cut_shape upper_shape} }
    if {$method eq "getBBox"} { return bounds }
    error "unexpected candidate method $method"
}
foreach layer {lower cut upper} {
    proc ${layer}_shape {method} [format {return %s_layer} $layer]
    proc ${layer}_layer {method} [format {return %s} $layer]
}
proc bounds {method} {
    if {$method in {xMin yMin}} { return -100 }
    if {$method in {xMax yMax}} { return 100 }
    error "unexpected bounds method $method"
}
''' + "set marker [lindex [rv_markers {" + str(report) + "}] 0]\n"
        + 'puts "IMPLICATED [rv_touches $marker candidate 0 0 1000 0.46]"\n')
    run = subprocess.run([executable, "-no_init", "-no_splash", "-exit", str(script)], text=True, capture_output=True, check=True)
    assert "IMPLICATED " + str(expected) in run.stdout.splitlines(), run.stdout + run.stderr
