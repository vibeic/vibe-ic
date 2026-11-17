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
