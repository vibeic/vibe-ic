"""Bond-pad clauses and the bonding diagram: clean layouts pass, seeded defects are caught."""
import copy
import json

import pytest

import bond_pad_map as B

PADS = [
    {"instance": "u_a", "master": "io_in", "terminal": "PAD", "net": "a", "use": "SIGNAL", "box_um": [100, 0, 175, 350]},
    {"instance": "u_b", "master": "io_in", "terminal": "PAD", "net": "b", "use": "SIGNAL", "box_um": [176, 0, 251, 350]},
    {"instance": "u_vdd", "master": "io_vdd", "terminal": "DVDD", "net": "VDD", "use": "POWER", "box_um": [0, 400, 350, 475]},
    {"instance": "u_vss", "master": "io_vss", "terminal": "DVSS", "net": "VSS", "use": "GROUND", "box_um": [0, 476, 350, 551]},
]
OPENINGS = [
    {"box_um": [107.5, 10, 167.5, 70], "probe": False, "labels": ["a"]},
    {"box_um": [183.5, 10, 243.5, 70], "probe": False, "labels": ["b"]},
    {"box_um": [10, 407.5, 70, 467.5], "probe": False, "labels": []},
    {"box_um": [10, 483.5, 70, 543.5], "probe": False, "labels": []},
]
DIE = [0, 0, 1000, 1000]
PORTS = [{"name": "a", "width": 1}, {"name": "b", "width": 1}]
CONFIG = {"PAD_SOUTH": ["u_a", "u_b"], "PAD_WEST": ["u_vdd", "u_vss"]}


def _diagram():
    return B.diagram(OPENINGS, PADS, DIE, DIE)


def _errors(doc, ports=PORTS, config=CONFIG):
    return [e["error"] for e in B.check(doc, PADS, ports, config)["errors"]]


def test_generated_diagram_matches_layout_pin_list_and_order(tmp_path):
    doc = _diagram()
    assert [(r["number"], r["side"], r["net"]) for r in doc["pads"]] == [
        (1, "S", "a"), (2, "S", "b"), (3, "W", "VDD"), (4, "W", "VSS")]
    assert doc["pads"][1]["pitch_um"] == 76 and doc["pads"][0]["die_edge_um"] == 10
    result = B.check(doc, PADS, PORTS, CONFIG)
    assert result["verdict"] == "PASS" and result["errors"] == []
    files = B.write(doc, tmp_path)
    assert json.loads(files[0].read_text())["pads"][0]["net"] == "a"
    assert files[1].read_text().splitlines()[0].startswith("number,side")
    assert "<svg" in files[2].read_text()


def test_swapped_pads_in_the_diagram_are_errors():
    doc = _diagram()
    doc["pads"][0]["net"], doc["pads"][1]["net"] = "b", "a"
    assert _errors(doc).count("swapped") == 4


def test_missing_duplicated_and_undeclared_pads_are_errors():
    doc = _diagram()
    assert _errors(doc, ports=PORTS + [{"name": "c", "width": 1}]) == ["missing"]
    assert _errors(doc, ports=[{"name": "a", "width": 1}]) == ["undeclared"]
    twice = copy.deepcopy(doc)
    twice["pads"][1].update(net="a", instance="u_a")
    assert "duplicated" in _errors(twice)


def test_unbonded_supply_and_pad_ring_order_are_errors():
    doc = _diagram()
    without = copy.deepcopy(doc)
    without["pads"] = [r for r in without["pads"] if r["net"] != "VSS"]
    assert "supply_not_bonded" in _errors(without)
    assert _errors(doc, config={**CONFIG, "PAD_SOUTH": ["u_b", "u_a"]}) == ["order"]


def test_bus_ports_expand_to_bits_and_no_pin_list_is_not_measured():
    assert B._bits([{"name": "x", "width": 3, "msb": 2, "lsb": 0}]) == ["x[0]", "x[1]", "x[2]"]
    assert B.check(_diagram(), PADS, None, CONFIG)["verdict"] == "NOT_MEASURED"


def test_registry_declares_the_gf180_clauses_with_their_sources():
    rules = B.pdk_rules("gf180mcuD")
    ids = {r["id"]: r for r in rules["rules"]}
    assert ids["PAD.1"]["value"] == 40 and ids["PAD.2"]["value"] == 9 and ids["PM.3"]["value"] == 80
    assert all(r["section"] for r in rules["rules"]) and rules["source"]["commit"]
    assert B.pdk_rules("sky130A") is None


def test_wire_bond_type_decides_whether_a_clause_is_judged():
    assert B._judged({"kind": "rule", "bond": ["wedge", "ball"]}, None)[0] is True
    assert B._judged({"kind": "rule", "bond": ["ball"]}, None)[0] is False
    assert B._judged({"kind": "rule", "bond": ["ball"]}, "ball")[0] is True


def test_guidelines_are_judged_only_when_someone_who_bonds_is_declared():
    assert B._judged({"kind": "guideline"}, None)[0] is False
    assert B._judged({"kind": "guideline"}, "wedge", "house X")[0] is True


def _gds(tmp_path, shift_um=0.0, guard=True):
    k = pytest.importorskip("klayout.db")
    layout = k.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("chip")
    um = lambda v: int(round(v / layout.dbu))
    pad, metal, ring = layout.layer(37, 0), layout.layer(81, 0), layout.layer(167, 5)
    for i in range(4):
        x = 200 + 75 * i + (shift_um if i == 1 else 0)
        top.shapes(pad).insert(k.Box(um(x), um(60), um(x + 60), um(120)))
        top.shapes(metal).insert(k.Box(um(x - 2), um(58), um(x + 62), um(122)))
    if guard:
        outer = k.Region(k.Box(0, 0, um(1000), um(1000)))
        top.shapes(ring).insert(outer - k.Region(k.Box(um(30), um(30), um(970), um(970))))
    path = tmp_path / "chip.gds"
    layout.write(str(path))
    return path


DEFAULTS = {"name": "test fixture: wedge bond, manual defaults", "bond": "wedge", "use_manual_defaults": True}


def test_clean_pad_row_passes_the_gf180_clauses(tmp_path):
    rules = B.pdk_rules("gf180mcuD")
    report = B.measure(_gds(tmp_path), "chip", rules)
    status = {r["id"]: r["status"] for r in report["rules"]}
    assert report["counts"]["bond_openings"] == 4 and report["observed_below_default"] == []
    assert status["PAD.1"] == status["PAD.15"] == "OBSERVED" and status["PM.2"] == "NOT_APPLICABLE"
    assert report["verdict"] == "OBSERVED"
    judged = B.measure(_gds(tmp_path), "chip", rules, assembly=DEFAULTS)
    status = {r["id"]: r["status"] for r in judged["rules"]}
    assert status["PAD.1"] == status["PAD.2"] == status["PAD.15"] == status["PAD.16"] == "PASS"
    assert judged["verdict"] == "PASS" and judged["limit_set"]["name"] == DEFAULTS["name"]


def test_a_pad_moved_off_pitch_is_observed_for_bare_die_and_fails_once_bonding_is_declared(tmp_path):
    rules = B.pdk_rules("gf180mcuD")
    report = B.measure(_gds(tmp_path, shift_um=10), "chip", rules)
    assert report["verdict"] == "OBSERVED"
    line = report["observed_below_default"][0]
    assert line.startswith("PAD.2 opening to opening 5.0 um on 2 of 4 pads; manual default 9 um (guideline, not judged")
    judged = B.measure(_gds(tmp_path, shift_um=10), "chip", rules, assembly=DEFAULTS)
    row = {r["id"]: r for r in judged["rules"]}["PAD.2"]
    assert row["status"] == "FAIL" and judged["verdict"] == "FAIL"


def test_no_guard_ring_marker_leaves_the_guard_ring_clauses_unmeasured(tmp_path):
    report = B.measure(_gds(tmp_path, guard=False), "chip", B.pdk_rules("gf180mcuD"), assembly=DEFAULTS)
    status = {r["id"]: r["status"] for r in report["rules"]}
    assert status["PAD.15"] == status["PAD.16"] == "NOT_MEASURED"
    assert report["verdict"] == "NOT_MEASURED"


def test_without_a_marker_the_seal_ring_polygon_is_the_guard_ring(tmp_path):
    k = pytest.importorskip("klayout.db")
    path = _gds(tmp_path, guard=False)
    layout = k.Layout(); layout.read(str(path))
    um = lambda v: int(round(v / layout.dbu))
    ring = k.Region(k.Box(0, 0, um(1000), um(1000))) - k.Region(k.Box(um(10), um(10), um(990), um(990)))
    layout.top_cells()[0].shapes(layout.layer(37, 0)).insert(ring)
    layout.write(str(path))
    report = B.measure(path, "chip", B.pdk_rules("gf180mcuD"), assembly=DEFAULTS)
    assert report["guard_ring_source"].startswith("seal-ring")
    assert report["counts"]["bond_openings"] == 4 and report["verdict"] == "PASS"


def test_a_declared_assembly_rule_set_replaces_the_defaults_and_is_named(tmp_path):
    assembly = {"name": "house X wedge rules", "source": "fixture", "bond": "wedge", "limits": {"PAD.2": 20}}
    report = B.measure(_gds(tmp_path), "chip", B.pdk_rules("gf180mcuD"), assembly=assembly)
    rows = {r["id"]: r for r in report["rules"]}
    assert report["limit_set"]["name"] == "house X wedge rules"
    assert rows["PAD.2"]["value"] == 20 and rows["PAD.2"]["pdk_default"] == 9 and rows["PAD.2"]["status"] == "FAIL"
    assert rows["PAD.4"]["status"] == "OBSERVED"


def test_a_pdk_without_declared_clauses_keeps_the_row_verdict(tmp_path, monkeypatch):
    import flow109_package_ready as R
    notes = []
    assert R._bond_pads(tmp_path, None, None, None, [], tmp_path / "x.gds", {"PDK": "sky130A"}, None, notes) == []
    assert "observed only" in notes[0]
    assert R.observations(tmp_path, {}) == ["SSO not evaluated: no package or bond RLC declared (bare die)"]


def test_an_unmeasurable_guideline_does_not_decide_a_bare_die_row(tmp_path):
    report = B.measure(_gds(tmp_path, guard=False), "chip", B.pdk_rules("gf180mcuD"))
    status = {r["id"]: r["status"] for r in report["rules"]}
    assert status["PAD.15"] == "NOT_MEASURED" and report["verdict"] == "OBSERVED"
