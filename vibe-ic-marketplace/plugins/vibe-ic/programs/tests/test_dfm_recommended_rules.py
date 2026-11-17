"""Step 95 recommended-rule score: the design manual's DFM guidelines counted
on the final GDS by the KLayout `dfm_recommended` engine.

The engine tests build a GDS with one known instance of each coded rule and
need KLayout's Python module; the adapter tests need no tool."""
import importlib.util
import json
import sys
from pathlib import Path

import pytest

import dfm_screen_check as dfm
import flow_engine as engine
import flow_native_adapters as adapters

ENGINE_DIR = Path(dfm.__file__).resolve().parent / "dfm_recommended"
TABLE = json.loads((ENGINE_DIR / "gf180mcu.json").read_text())


def load_engine():
    spec = importlib.util.spec_from_file_location("dfm_recommended_engine", ENGINE_DIR / "dfm_recommended.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_variant_stack_pairs_each_cut_with_its_own_metals():
    rows = {row["id"]: row for row in load_engine().expand(TABLE, "D")}
    assert rows["DMF.3:Contact"]["below"] == ["COMP", "Poly2"]
    assert (rows["DMF.3:Via4"]["below"], rows["DMF.3:Via4"]["above"]) == (["Metal4"], "Metal5")
    assert "DMF.3:Via5" not in rows
    # 5LM 11K: Metal5 is the top metal, so the MetalTop minimum applies to it.
    assert rows["DFM.2-width:Metal5"]["manual_minimum"] == 0.44
    assert rows["DFM.2-space:Metal5"]["manual_minimum"] == 0.46
    assert rows["DFM.2-width:Metal2"]["value"] == 0.308
    six = {row["id"]: row for row in load_engine().expand(TABLE, "E")}
    assert (six["DMF.3:Via5"]["below"], six["DMF.3:Via5"]["above"]) == (["Metal5"], "MetalTop")
    assert six["DFM.2-width:Metal5"]["manual_minimum"] == 0.28
    with pytest.raises(ValueError):
        load_engine().expand(TABLE, "Z")


def test_every_rule_cites_a_manual_clause():
    assert all(rule["clause"] and rule["text"] for rule in TABLE["rules"])
    assert all(item["clause"] and item["reason"] for item in TABLE["not_coded"])


def seeded_gds(pya, path, extra=True):
    layout = pya.Layout()
    layout.dbu = 0.005
    top = layout.create_cell("TOP")

    def shape(name, points):
        layer = layout.layer(*TABLE["layers"][name])
        if len(points) == 2:
            top.shapes(layer).insert(pya.DBox(*points[0], *points[1]))
        else:
            top.shapes(layer).insert(pya.DPolygon([pya.DPoint(*p) for p in points]))

    if extra:
        shape("Metal2", [(0, 0), (10, 0.28)])                            # DFM.2-width:Metal2, run 10
        shape("Metal3", [(20, 0), (30, 1)])                              # DFM.2-space:Metal3, run 10
        shape("Metal3", [(20, 1.28), (30, 2.28)])
        # one narrow space whose lower edge has a 0.02 um step: two edge pairs,
        # one violation site, 10 um run
        shape("Metal4", [(20, 0), (30, 0), (30, 0.98), (25, 0.98), (25, 1.0), (20, 1.0)])
        shape("Metal4", [(20, 1.28), (30, 2.28)])
        shape("COMP", [(40, 0), (42, 0), (40, 2)])                       # SH.2: two 45-degree corners
        shape("Poly2", [(60, 0), (62, 0), (63, 0.575), (63, 2), (60, 2)])  # SH.1: a 30-degree edge
        shape("COMP", [(100, 0), (102, 2)])                              # SH.5: poly bend inside active
        shape("Poly2", [(100.8, -0.5), (101.0, -0.5), (101.0, 1.0), (102.5, 1.0),
                        (102.5, 1.2), (100.8, 1.2)])
    shape("Metal1", [(80, 0), (81, 1)])                                  # DMF.3:Via1 single cut
    shape("Metal2", [(80, 0), (81, 1)])
    shape("Via1", [(80.37, 0.37), (80.63, 0.63)])
    shape("Metal1", [(90, 0), (92, 1)])                                  # a double cut: not counted
    shape("Metal2", [(90, 0), (92, 1)])
    shape("Via1", [(90.2, 0.37), (90.46, 0.63)])
    shape("Via1", [(91.2, 0.37), (91.46, 0.63)])
    layout.write(str(path))
    return path


@pytest.mark.parametrize("mode", ["deep", "flat"])
@pytest.mark.parametrize("extra", [True, False])
def test_engine_counts_exactly_the_seeded_violations(tmp_path, extra, mode):
    pya = pytest.importorskip("pya")
    report = load_engine().run(str(seeded_gds(pya, tmp_path / "seed.gds", extra)), TABLE, "D", mode=mode)
    assert report["verdict"] == "MEASURED", report
    counts = {row["id"]: row["count"] for row in report["rules"]}
    expected = dict.fromkeys(counts, 0)
    expected["DMF.3:Via1"] = 1
    if extra:
        expected.update({"SH.1": 1, "SH.2": 2, "SH.5": 1,
                         "DFM.2-width:Metal2": 1, "DFM.2-space:Metal3": 1, "DFM.2-space:Metal4": 1})
    assert counts == expected
    rows = {row["id"]: row for row in report["rules"]}
    assert rows["DMF.3:Via1"]["total_cuts"] == 3
    if extra:
        assert rows["DFM.2-width:Metal2"]["run_length_um"] == 10.0
        assert rows["DFM.2-space:Metal3"]["run_length_um"] == 10.0
        assert rows["DFM.2-space:Metal4"]["run_length_um"] == 10.0


def fake_engine(tmp_path, monkeypatch, report, returncode=0):
    directory = tmp_path / "engine"
    directory.mkdir()
    (directory / "dfm_recommended.py").write_text("")
    (directory / "gf180mcu.json").write_text("{}")
    calls = []

    def run(self, argv, cwd=None, *, input_text=None):
        calls.append(argv)
        out = next(arg.split("=", 1)[1] for arg in argv if arg.startswith("DFMRR_OUT="))
        Path(out).write_text(json.dumps(report))
        return type("Done", (), {"returncode": returncode})()

    monkeypatch.setattr(adapters.Commands, "run", run)
    import _klayout_launch
    monkeypatch.setattr(_klayout_launch, "find_engine", lambda sub, name: directory / name)
    return calls


DEF = """VERSION 5.8 ;
DESIGN unit ;
VIAS 1 ;
- single + VIARULE vr + CUTSIZE 200 200 + ROWCOL 1 1 ;
END VIAS
NETS 1 ;
- signal ( inst A ) + ROUTED met1 ( 0 0 ) single ( 1 0 ) ;
END NETS
"""


def run_step(tmp_path, config):
    routed = tmp_path / "routed.def"
    routed.write_text(DEF)
    gds = tmp_path / "final.gds"
    gds.write_bytes(b"")
    return adapters.execute(tmp_path, tmp_path / "step", {"adapter": "dfm"},
                            {"delivery_target": "ip_hardmacro"},
                            state={"def": str(routed), "gds": str(gds)}, config=config)


def test_step_reports_counts_as_observation_metrics(tmp_path, monkeypatch):
    calls = fake_engine(tmp_path, monkeypatch, {"verdict": "MEASURED", "rules": [
        {"id": "SH.2", "count": 3}, {"id": "DMF.3:Via1", "count": 5, "total_cuts": 9},
        {"id": "DFM.2-width:Metal1", "count": 2, "run_length_um": 1.5}]})
    result = run_step(tmp_path, {"PDK": "gf180mcuD", "DESIGN_NAME": "chip"})
    assert "DFMRR_VARIANT=D" in calls[0] and "DFMRR_CELL=chip" in calls[0]
    metrics = result["metrics"]
    assert metrics["dfm_recommended__sh_2__count"] == 3
    assert metrics["dfm_recommended__dmf_3_via1__count"] == 5
    assert metrics["dfm_recommended__dmf_3_via1__total_cuts"] == 9
    assert metrics["dfm_recommended__dfm_2_width_metal1__run_length_um"] == 1.5
    assert metrics["single_cut_uses"] == 1
    assert [step["name"] for step in result["native_steps"]] == ["dfm_screen_check", "dfm_recommended_rules"]
    assert engine.evaluate(engine.ToolResult(**result), []) == "PASS"
    row = next(r for r in engine.read_json(engine.TABLE)["steps"] if r["name"] == "design_for_manufacturability")
    observation = next(o for o in row["observations"] if o["metric"] == "recommended_rule_counts")
    assert "limit" not in observation and "declared_limit_from" not in observation


def test_engine_failure_is_not_measured_not_a_count(tmp_path, monkeypatch):
    fake_engine(tmp_path, monkeypatch, {"verdict": "ERROR", "error": "top cell 'x' not found"}, returncode=3)
    result = run_step(tmp_path, {"PDK": "gf180mcuD"})
    assert not any(key.startswith("dfm_recommended__") for key in result["metrics"])
    assert result["native_steps"][-1]["status"] == "NOT_MEASURED"
    assert "top cell" in result["detail"]
    assert engine.evaluate(engine.ToolResult(**result), []) == "NOT_MEASURED"


def test_pdk_without_a_rule_table_keeps_the_via_screen_verdict(tmp_path, monkeypatch):
    calls = fake_engine(tmp_path, monkeypatch, {})
    result = run_step(tmp_path, {"PDK": "sky130A"})
    assert calls == []
    assert [step["name"] for step in result["native_steps"]] == ["dfm_screen_check"]
    assert "no recommended-rule table for PDK sky130A" in result["detail"]
    assert engine.evaluate(engine.ToolResult(**result), []) == "PASS"
