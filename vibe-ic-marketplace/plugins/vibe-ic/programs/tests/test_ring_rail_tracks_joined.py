"""A ring rail is bonded only when every one of its ring tracks is joined.

MEASURED (Subservient IC x sky130A, image 0.5.7): the IO ring carries VSSA on
two tracks that are one LEF pin and one model pin but separate metal in every
ring slice and every non-VSSA supply pad. The plan bonded VSSA through a
connector slice that joins only the lower track, so the upper track floated
(LVS net with 750 VSSA pins). The planner now asks the PDK GDS which ring
tracks each master joins (`measure_ring_track_joins`) and schedules the PDK
supply cell that joins them all. The GDS measurement is mocked here.
"""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import pytest

PROG = Path(__file__).resolve().parents[1]
if str(PROG) not in sys.path:
    sys.path.insert(0, str(PROG))

import io_pad_chip_top_gen as G  # noqa: E402

P, GND, CONN = "lib__core_power", "lib__core_ground", "lib__connector"
JOINER, PARTIAL, EXTRA_PIN = "lib__rail_joiner", "lib__rail_partial", "lib__rail_unclamped"
RAILS = {"VCCD": "POWER", "VSSD": "GROUND", "VDDA": "POWER", "VSSA": "GROUND"}


def _roles(bond, use, *extra):
    roles = {rail: ("INOUT", u) for rail, u in RAILS.items()}
    roles[bond] = ("INOUT", use)
    roles.update({pin: ("INOUT", "POWER") for pin in extra})
    return roles


def _cell(bond, use, fed, *extra):
    return {"bond": bond, "use": use, "fed": fed, "how": "series resistor in the PDK netlist",
            "uses": {pin: u for pin, (_d, u) in _roles(bond, use, *extra).items()}}


PIN_ROLES = {P: _roles("VCCD_PAD", "POWER"), GND: _roles("VSSD_PAD", "GROUND"),
             CONN: {"VDDA": ("INOUT", "POWER"), "VSSA": ("INOUT", "GROUND")},
             JOINER: _roles("VSSA_PAD", "GROUND"), PARTIAL: _roles("VSSA_PAD", "GROUND"),
             EXTRA_PIN: _roles("VSSA_PAD", "GROUND", "DRN")}
TRACKS = {"VSSA": [[["met4", 34.7, 38.15], ["met5", 34.8, 38.05]], [["met5", 45.7, 54.7]]],
          "VDDA": [[["met4", 12.9, 16.35]], [["met5", 13.0, 16.25]]],
          "VCCD": [[["met5", 6.95, 11.4]]]}
JOINS = {P: {"VSSA": [[0], [1]], "VDDA": [[0, 1]], "VCCD": [[0]]},
         GND: {"VSSA": [[0], [1]], "VDDA": [[0, 1]], "VCCD": [[0]]},
         CONN: {"VSSA": [[0]], "VDDA": [[0]]},
         JOINER: {"VSSA": [[0, 1]], "VDDA": [[0, 1]]},
         PARTIAL: {"VSSA": [[0], [1]], "VDDA": [[0, 1]]},
         EXTRA_PIN: {"VSSA": [[0, 1]], "VDDA": [[0, 1]]}}


def _pair():
    return [{"kind": "power", "master": P, "terminal": "VCCD_PAD", "is_supply_pad": True,
             "derivation": {"fed_rail": "VCCD"}},
            {"kind": "ground", "master": GND, "terminal": "VSSD_PAD", "is_supply_pad": True,
             "derivation": {"fed_rail": "VSSD"}}]


def _plan(*, vssa_path=True):
    return {"core_rails_on_ring": {"power": "VCCD", "ground": "VSSD"},
            "ring_rails_unbound": {P: ["VDDA", "VSSA"], GND: ["VDDA", "VSSA"]},
            "supplemental_supply_pads": [],
            "ring_connectors": [{"master": CONN, "is_ring_connector": True,
                                 "rail_bridges": [["VSSA", "VSSD"]]}],
            "ring_rail_bond_paths": ({"VSSA": {"master": GND, "bond": "VSSD_PAD",
                                               "source_rail": "VSSD", "via_rail": "VSSD",
                                               "connector_master": CONN}}
                                     if vssa_path else {}),
            "ring_rails_without_bond": [] if vssa_path else ["VSSA"]}


def _library(*masters, primary=()):
    cells = {P: _cell("VCCD_PAD", "POWER", "VCCD"), GND: _cell("VSSD_PAD", "GROUND", "VSSD"),
             JOINER: _cell("VSSA_PAD", "GROUND", "VSSA"),
             PARTIAL: _cell("VSSA_PAD", "GROUND", "VSSA"),
             EXTRA_PIN: _cell("VSSA_PAD", "GROUND", "VSSA", "DRN")}
    return {"primary": [P, GND, *primary],
            "cells": {m: c for m, c in cells.items() if m in (P, GND, *masters)}}


def _measure(tracks=TRACKS, joins=JOINS, calls=None):
    def measure(masters):
        if calls is not None:
            calls.append(list(masters))
        return {"filler": "lib__slice", "method": "mock",
                "tracks": copy.deepcopy(tracks),
                "joins": {m: copy.deepcopy(joins[m]) for m in masters if m in joins},
                "masters_without_gds": [m for m in masters if m not in joins]}
    return measure


def _run(plan, library, measure):
    pair = _pair()
    G._join_ring_tracks(pair, plan, PIN_ROLES, library, {}, measure)
    return plan


def test_rail_with_two_tracks_joined_only_by_a_candidate_schedules_that_pad():
    calls = []
    plan = _run(_plan(), _library(JOINER, PARTIAL, EXTRA_PIN), _measure(calls=calls))
    assert calls == [sorted({P, GND, CONN, JOINER, PARTIAL, EXTRA_PIN})]
    added = plan["supplemental_supply_pads"]
    assert [entry["master"] for entry in added] == [JOINER]
    entry = added[0]
    assert entry["terminal"] == "VSSA_PAD" and entry["port"] == "VSSA"
    assert entry["supply_connections"] == {"VSSA_PAD": "VSSA", "VSSA": "VSSA"}
    assert entry["derivation"]["fed_rail"] == "VSSA"
    assert entry["derivation"]["ring_track_join"]["joins"] == [[0, 1]]
    record = plan["ring_track_joins"]["VSSA"]
    assert record["joined"] is True and record["added"] == JOINER
    assert "does not bind" in record["candidates"][EXTRA_PIN]
    assert "stay split" in record["candidates"][PARTIAL]
    assert plan["ring_rails_split"] == []
    # the connector path that already bonded the lower track is kept
    assert plan["ring_rail_bond_paths"]["VSSA"]["connector_master"] == CONN
    G.require_joined_ring_tracks(plan)


def test_rail_already_joined_by_a_scheduled_master_adds_nothing():
    joins = copy.deepcopy(JOINS)
    joins[GND]["VSSA"] = [[0, 1]]
    plan = _run(_plan(), _library(JOINER), _measure(joins=joins))
    assert plan["supplemental_supply_pads"] == []
    assert plan["ring_track_joins"]["VSSA"]["joined"] is True
    assert plan["ring_track_joins"]["VDDA"]["joined"] is True
    assert "added" not in plan["ring_track_joins"]["VDDA"]


def test_single_track_rail_is_unchanged():
    tracks = dict(TRACKS, VSSA=[[["met5", 34.8, 38.05]]])
    plan = _run(_plan(), _library(JOINER), _measure(tracks=tracks))
    assert plan["supplemental_supply_pads"] == []
    assert "VSSA" not in plan["ring_track_joins"]
    assert "VCCD" not in plan["ring_track_joins"]
    assert plan["ring_rails_split"] == []


def test_no_joiner_is_recorded_and_refused_not_silently_passed():
    plan = _run(_plan(), _library(PARTIAL, EXTRA_PIN), _measure())
    assert plan["supplemental_supply_pads"] == []
    assert plan["ring_rails_split"] == ["VSSA"]
    assert plan["ring_track_joins"]["VSSA"]["joined"] is False
    with pytest.raises(G.Refusal) as exc:
        G.require_joined_ring_tracks(plan)
    assert exc.value.rule == "RING_RAIL_TRACKS_SPLIT" and "VSSA" in exc.value.message
    with pytest.raises(G.Refusal) as exc:
        G.require_bonded_ring_rails(plan)
    assert exc.value.rule == "RING_RAIL_TRACKS_SPLIT"


def test_two_qualifying_cells_are_not_picked_by_order_unless_one_is_pdk_declared():
    joins = dict(JOINS, **{PARTIAL: {"VSSA": [[0, 1]]}})
    plan = _run(_plan(), _library(JOINER, PARTIAL), _measure(joins=joins))
    assert plan["ring_rails_split"] == ["VSSA"]
    assert plan["supplemental_supply_pads"] == []
    plan = _run(_plan(), _library(JOINER, PARTIAL, primary=[PARTIAL]), _measure(joins=joins))
    assert [e["master"] for e in plan["supplemental_supply_pads"]] == [PARTIAL]


def test_a_joiner_that_bonds_an_unbonded_rail_records_its_bond_path():
    plan = _run(_plan(vssa_path=False), _library(JOINER), _measure())
    assert plan["ring_rail_bond_paths"]["VSSA"] == {
        "master": JOINER, "bond": "VSSA_PAD", "basis": "series resistor in the PDK netlist"}
    assert plan["ring_rails_without_bond"] == []


def test_measurer_names_missing_inputs_instead_of_measuring(tmp_path):
    measure, gap = G.ring_track_measurer(
        gds_paths=[], layer_map=tmp_path / "absent.map", tech_lefs=[],
        fillers=["lib__slice"], sizes={}, pin_ports={}, pin_roles={})
    assert measure is None
    assert "IO GDS" in gap and "layer map" in gap and "technology LEF" in gap


TECH_LEF = """LAYER met4
  TYPE ROUTING ;
END met4
LAYER via4
  TYPE CUT ;
END via4
LAYER met5
  TYPE ROUTING ;
END met5
"""
LAYER_MAP = "met4 NET 71 20\nvia4 VIA 71 44\nmet5 NET 72 20\n"
FILLER = "lib__slice"
FILLER_PORTS = {"VSSA": [("met4", (0, 0, 1, 1)), ("met5", (0, 2, 1, 3))]}


@pytest.mark.parametrize(
    ("case", "detail"),
    [
        ("missing-gds", "no IO GDS"),
        ("duplicated-gds", "duplicate IO GDS"),
        ("empty-layer-map", "unmapped supply layers"),
        ("truncated-layer-map", "met5"),
        ("foreign-layer-map", "unmapped supply layers"),
        ("nan-layer-number", "invalid GDS layer map"),
        ("duplicate-layer-entry", "duplicate or incomplete drawing-layer mapping for met5"),
        ("partial-duplicate-layer-entry", "duplicate or incomplete drawing-layer mapping for met5"),
        ("aliased-layer-map", "share a GDS layer mapping"),
        ("truncated-tech-lef", "interleave"),
        ("duplicate-tech-layer", "interleave"),
        ("empty-port-geometry", "empty or non-finite"),
        ("duplicated-port-geometry", "duplicate LEF port geometry"),
        ("nan-port-coordinate", "empty or non-finite"),
        ("nan-filler-width", "no valid LEF width"),
    ],
)
def test_incomplete_input_cannot_erase_a_ring_track(tmp_path, case, detail):
    gds = [tmp_path / "io.gds"]
    layer_map = LAYER_MAP
    tech_lef = TECH_LEF
    ports = FILLER_PORTS
    sizes = {FILLER: (1, 4)}
    if case == "missing-gds":
        gds = []
    elif case == "duplicated-gds":
        gds *= 2
    elif case == "empty-layer-map":
        layer_map = ""
    elif case == "truncated-layer-map":
        layer_map = layer_map.removesuffix("met5 NET 72 20\n")
    elif case == "foreign-layer-map":
        layer_map = layer_map.replace("met", "metal")
    elif case == "nan-layer-number":
        layer_map = layer_map.replace("72", "NaN")
    elif case == "duplicate-layer-entry":
        layer_map += "met5 NET 123 20\n"
    elif case == "partial-duplicate-layer-entry":
        layer_map += "met5 NET 123\n"
    elif case == "aliased-layer-map":
        layer_map = layer_map.replace("72 20", "71 20")
    elif case == "truncated-tech-lef":
        tech_lef = tech_lef.removesuffix("END met5\n")
    elif case == "duplicate-tech-layer":
        tech_lef = tech_lef.replace("met5", "met4")
    elif case == "empty-port-geometry":
        ports = {**ports, "VDDA": []}
    elif case == "duplicated-port-geometry":
        ports = {**ports, "VSSA": [*ports["VSSA"], ports["VSSA"][0]]}
    elif case == "nan-port-coordinate":
        ports = {"VSSA": [("met4", (0, 0, float("nan"), 1))]}
    elif case == "nan-filler-width":
        sizes = {FILLER: (float("nan"), 4)}
    with pytest.raises(G.Refusal, match=detail) as caught:
        G.measure_ring_track_joins(gds, layer_map, tech_lef, FILLER, ports, sizes, [])
    assert caught.value.rule == "RING_TRACKS_UNMEASURED"


@pytest.mark.parametrize(
    "case", ["empty", "truncated", "other-master", "same-master-wrong-layers", "stale-filler-port"],
)
def test_native_ring_measurement_refuses_invalid_io_gds(tmp_path, case):
    try:
        import klayout.db as kdb
    except ImportError:
        kdb = pytest.importorskip("pya")
    path = tmp_path / "io.gds"
    if case == "empty":
        path.touch()
    else:
        layout = kdb.Layout()
        cell = layout.create_cell("other_slice" if case == "other-master" else FILLER)
        layer = (123, 20) if case == "same-master-wrong-layers" else (71, 20)
        cell.shapes(layout.layer(*layer)).insert(kdb.Box(0, 0, 1000, 1000))
        if case == "stale-filler-port":
            # The current LEF places the upper track at y=2..3.
            cell.shapes(layout.layer(72, 20)).insert(kdb.Box(0, 3000, 1000, 4000))
        layout.write(str(path))
        if case == "truncated":
            path.write_bytes(path.read_bytes()[:32])
    with pytest.raises(G.Refusal) as caught:
        G.measure_ring_track_joins(
            [path], LAYER_MAP, TECH_LEF, FILLER, FILLER_PORTS, {FILLER: (1, 4)}, [])
    assert caught.value.rule == "RING_TRACKS_UNMEASURED"


@pytest.mark.parametrize("case", ["intact", "missing-lef-port", "missing-gds-labels", "foreign-label"])
def test_native_ring_requires_lef_and_gds_conductor_coverage(tmp_path, case):
    try:
        import klayout.db as kdb
    except ImportError:
        kdb = pytest.importorskip("pya")
    layout = kdb.Layout()
    filler = layout.create_cell(FILLER)
    for gds_layer, y in ((71, 0), (72, 2000)):
        filler.shapes(layout.layer(gds_layer, 20)).insert(kdb.Box(0, y, 1000, y + 1000))
        if case != "missing-gds-labels":
            name = "OTHER" if case == "foreign-label" and gds_layer == 72 else "VSSA"
            filler.shapes(layout.layer(gds_layer, 5)).insert(kdb.Text(name, 500, y + 500))
    path = tmp_path / "io.gds"
    layout.write(str(path))
    ports = FILLER_PORTS if case != "missing-lef-port" else {"VSSA": FILLER_PORTS["VSSA"][:1]}

    def measure():
        return G.measure_ring_track_joins([path], LAYER_MAP, TECH_LEF, FILLER, ports,
                                          {FILLER: (1, 4)}, [FILLER])

    if case == "intact":
        assert len(measure()["tracks"]["VSSA"]) == 2
    else:
        with pytest.raises(G.Refusal, match="LEF/GDS conductor disagreement") as caught:
            measure()
        assert caught.value.rule == "RING_TRACKS_UNMEASURED"


@pytest.mark.parametrize("case", ["intact", "left-only", "right-only", "broken-middle", "separate"])
def test_native_joiner_must_connect_both_abutments(tmp_path, case):
    try:
        import klayout.db as kdb
    except ImportError:
        kdb = pytest.importorskip("pya")
    layout = kdb.Layout()
    filler = layout.create_cell(FILLER)
    joiner = layout.create_cell(JOINER)
    left, right = (0, 1000), (3000, 4000)
    spans = {
        "intact": [(0, 4000)],
        "left-only": [left],
        "right-only": [right],
        "broken-middle": [left, right],
        "separate": [(0, 4000)],
    }[case]
    for number in (71, 72):
        layer = layout.layer(number, 20)
        filler.shapes(layer).insert(kdb.Box(0, 0, 1000, 1000))
        filler.shapes(layout.layer(number, 5)).insert(kdb.Text("VSSA", 500, 500))
        for start, end in spans:
            joiner.shapes(layer).insert(kdb.Box(start, 0, end, 1000))
    if case != "separate":
        for start, end in spans:
            joiner.shapes(layout.layer(71, 44)).insert(kdb.Box(start + 100, 100, end - 100, 900))
    path = tmp_path / "io.gds"
    layout.write(str(path))
    ports = {"VSSA": [("met4", (0, 0, 1, 1)), ("met5", (0, 0, 1, 1))]}

    def measure(_masters):
        # The scheduled cells carry both tracks separately; only the candidate
        # comes from this GDS. Leave other rails out of the fixture.
        native = G.measure_ring_track_joins(
            [path], LAYER_MAP, TECH_LEF, FILLER, ports, {FILLER: (1, 1), JOINER: (4, 1)}, [JOINER])
        native["joins"].update({master: {"VSSA": [[0], [1]]} for master in (P, GND, CONN)})
        return native

    plan = _run(_plan(), _library(JOINER), measure)
    if case == "intact":
        G.require_joined_ring_tracks(plan)
        assert plan["supplemental_supply_pads"][0]["master"] == JOINER
    else:
        assert plan["ring_track_joins"]["VSSA"]["carried_tracks"] == [0, 1]
        with pytest.raises(G.Refusal, match="VSSA") as caught:
            G.require_joined_ring_tracks(plan)
        assert caught.value.rule == "RING_RAIL_TRACKS_SPLIT"
        assert not plan["supplemental_supply_pads"]


def test_native_scheduled_master_without_routing_metal_is_unmeasured(tmp_path):
    try:
        import klayout.db as kdb
    except ImportError:
        kdb = pytest.importorskip("pya")
    layout = kdb.Layout()
    for master in (FILLER, P, GND):
        cell = layout.create_cell(master)
        cell.shapes(layout.layer(71, 20)).insert(kdb.Box(0, 0, 1000, 1000))
        cell.shapes(layout.layer(72, 20)).insert(kdb.Box(0, 2000, 1000, 3000))
        if master == FILLER:
            cell.shapes(layout.layer(71, 5)).insert(kdb.Text("VSSA", 500, 500))
            cell.shapes(layout.layer(72, 5)).insert(kdb.Text("VSSA", 500, 2500))
    foreign = layout.create_cell(CONN)
    foreign.shapes(layout.layer(123, 20)).insert(kdb.Box(0, 0, 1000, 1000))
    path = tmp_path / "io.gds"
    layout.write(str(path))

    sizes = dict.fromkeys([FILLER, P, GND, CONN], (1, 4))

    def measure(masters):
        return G.measure_ring_track_joins([path], LAYER_MAP, TECH_LEF, FILLER,
                                          FILLER_PORTS, sizes, masters)

    plan = _plan()
    with pytest.raises(G.Refusal, match=CONN) as caught:
        _run(plan, _library(), measure)
    assert caught.value.rule == "RING_TRACKS_UNMEASURED"
    assert not plan["supplemental_supply_pads"]


def test_missing_scheduled_master_cannot_hide_a_split_track():
    plan = _plan()
    joins = {m: value for m, value in JOINS.items() if m != CONN}
    with pytest.raises(G.Refusal, match="missing physical views") as caught:
        _run(plan, _library(JOINER), _measure(joins=joins))
    assert caught.value.rule == "RING_TRACKS_UNMEASURED"
    assert not plan["supplemental_supply_pads"]


def test_track_components_merge_overlapping_groups():
    assert G._track_components(4, [[0, 2], [2, 3]]) == [[0, 2, 3], [1]]


def test_a_filler_port_no_scheduled_member_carries_is_not_a_ring_track():
    tracks = dict(TRACKS, VSSA=TRACKS["VSSA"] + [[["met5", 173.75, 197.965]]])
    plan = _run(_plan(), _library(JOINER), _measure(tracks=tracks))
    assert [e["master"] for e in plan["supplemental_supply_pads"]] == [JOINER]
    assert plan["ring_track_joins"]["VSSA"]["carried_tracks"] == [0, 1]
    assert plan["ring_rails_split"] == []


def test_flow_records_an_unmeasured_ring_as_not_measured_not_a_pass():
    import flow_chip_inputs as chip
    gap = "ring tracks not measured: no IO GDS"
    status = chip.ring_track_status(_plan(), gap)
    assert status == {"status": "NOT_MEASURED", "ring_tracks_not_measured": gap}
    assert chip.ring_track_status({"supplemental_supply_pads": []}, gap)["status"] == "NOT_APPLICABLE"
    plan = _run(_plan(), _library(JOINER), _measure())
    measured = chip.ring_track_status(plan, None)
    assert measured["status"] == "MEASURED" and measured["split"] == []
    assert measured["joins"]["VSSA"]["added"] == JOINER


SIGNAL = "lib__signal_pad"
SPLIT_TRACKS = {"VSSA": [[["met4", 34.7, 38.15]], [["met5", 34.8, 38.05]], [["met5", 45.7, 54.7]],
                         [["met4", 45.7, 46.03]], [["met4", 54.37, 54.7]]],
                "VDDA": TRACKS["VDDA"], "VCCD": TRACKS["VCCD"]}


def _split_joins():
    joins = copy.deepcopy(JOINS)
    for m in (P, GND):
        joins[m]["VSSA"] = [[0, 1], [2], [3], [4]]
    joins[CONN]["VSSA"] = [[0, 1]]
    joins[SIGNAL] = {"VSSA": [[0, 1], [2, 3, 4]], "VDDA": [[0, 1]]}
    joins[JOINER]["VSSA"] = [[0, 1, 2, 3, 4]]
    joins[PARTIAL]["VSSA"] = [[0, 1, 2], [3], [4]]
    joins[EXTRA_PIN]["VSSA"] = [[0, 1, 2, 3, 4]]
    return joins


def test_a_signal_pad_on_the_ring_merges_filler_track_groups():
    calls = []
    plan = _run_with_members(_plan(), _library(JOINER, PARTIAL, EXTRA_PIN),
                             _measure(tracks=SPLIT_TRACKS, joins=_split_joins(), calls=calls), [SIGNAL])
    assert SIGNAL in calls[0]
    record = plan["ring_track_joins"]["VSSA"]
    assert record["member_joins"][SIGNAL] == [[0, 1], [2, 3, 4]]
    # PARTIAL joins lower+upper met5 and needs the signal pad for the edge
    # strips; JOINER ties all five by itself and is preferred.
    assert "with the ring members" in record["candidates"][PARTIAL]
    assert "by this cell alone" in record["candidates"][JOINER]
    assert record["added"] == JOINER
    assert plan["ring_rails_split"] == []


def test_without_the_signal_pad_the_partial_cell_does_not_join():
    plan = _run_with_members(_plan(), _library(PARTIAL),
                             _measure(tracks=SPLIT_TRACKS, joins=_split_joins()), [])
    assert plan["ring_rails_split"] == ["VSSA"]
    assert f"{PARTIAL}: joins" in plan["ring_track_joins"]["VSSA"]["reason"]


def test_unproved_cells_are_named_with_their_reason():
    library = _library(PARTIAL)
    library["pool"] = [JOINER, PARTIAL]
    library["declines"] = {JOINER: "bond terminal not determined (is_pad on no pin)"}
    plan = _run_with_members(_plan(), library, _measure(tracks=SPLIT_TRACKS, joins=_split_joins()), [])
    reason = plan["ring_track_joins"]["VSSA"]["reason"]
    assert f"{JOINER}: bond/fed rail not proved (bond terminal not determined" in reason


def _run_with_members(plan, library, measure, members):
    G._join_ring_tracks(_pair(), plan, PIN_ROLES, library, {}, measure, ring_members=members)
    return plan


RING = {"VSSA", "VDDA", "VCCD", "VSSD"}


def _netlist(cell, ports, body):
    import _pad_ring as PR
    text = f".SUBCKT {cell} {' '.join(ports)}\n" + "\n".join(body) + "\n.ENDS\n"
    return PR.parse_spice_subckts(text)


def test_netlist_only_bond_is_the_single_non_ring_port_reaching_one_ring_rail():
    roles = _roles("VSSA_PAD", "GROUND")
    roles.update({"AMUXBUS_A": ("INOUT", "SIGNAL")})
    subckts = _netlist(JOINER, ["AMUXBUS_A", "VSSA_PAD", *sorted(RING)],
                       ["R0 VSSA_PAD VSSA short w=1 l=1", "R1 VDDA VCCD short w=1 l=1"])
    assert G.netlist_bond_terminals(subckts, JOINER, roles, RING) == {"VSSA_PAD": "VSSA"}


def test_netlist_only_bond_with_two_qualifying_ports_is_not_one_bond():
    roles = _roles("VSSA_PAD", "GROUND")
    roles["SRC_BDY"] = ("INOUT", "GROUND")
    subckts = _netlist(EXTRA_PIN, ["VSSA_PAD", "SRC_BDY", *sorted(RING)],
                       ["R0 VSSA_PAD VSSA short w=1 l=1", "R1 SRC_BDY VSSD short w=1 l=1"])
    proofs = G.netlist_bond_terminals(subckts, EXTRA_PIN, roles, RING)
    assert proofs == {"SRC_BDY": "VSSD", "VSSA_PAD": "VSSA"} and len(proofs) != 1


@pytest.mark.parametrize("kind", ["same-file-conflict", "two-file-conflict",
                                  "truncated", "foreign-end", "agree"])
def test_netlist_only_bond_requires_all_same_master_definitions_to_agree(kind):
    import _pad_ring as PR

    source = f".SUBCKT {JOINER} VSSA_PAD {' '.join(sorted(RING))}\n"
    source += "R0 VSSA_PAD VSSA short w=1 l=1\n.ENDS\n"
    alternate = source.replace("PAD VSSA short", "PAD VSSD short")
    inputs = {
        "same-file-conflict": [source + alternate],
        "two-file-conflict": [source, alternate],
        "truncated": [source, source.removesuffix(".ENDS\n")],
        "foreign-end": [source, source.replace(".ENDS", ".ENDS " + PARTIAL)],
        "agree": [source, source.replace("R0 ", "R1 ")],
    }[kind]
    views = {}
    for netlist in inputs:
        PR.parse_spice_subckts(netlist, views=views)
    proofs = G.agreed_netlist_bond_terminals(
        views, JOINER, _roles("VSSA_PAD", "GROUND"), RING)
    assert proofs == ({"VSSA_PAD": "VSSA"} if kind == "agree" else {})


@pytest.mark.parametrize("kind", [
    "companion-view", "missing", "empty", "truncated", "conflicting-duplicate",
    "foreign-master", "stale-base", "wrong-instance-arity", "duplicate-ports",
    "truncated-resistor", "nan-resistor", "duplicate-resistor", "case-variant-duplicate",
])
def test_netlist_only_bond_uses_the_wrappers_pdk_subcircuit(kind):
    import _pad_ring as PR

    wrapper = (f".SUBCKT {JOINER} VSSA_PAD {' '.join(sorted(RING))}\n"
               "Xpad VSSA VSSA_PAD ground_base\n.ENDS\n")
    base = ".SUBCKT ground_base G_CORE G_PAD\nR1 G_PAD G_CORE metal w=1 l=1\n.ENDS\n"
    companion = {
        "companion-view": base,
        "missing": "",
        "empty": ".SUBCKT ground_base G_CORE G_PAD\n.ENDS\n",
        "truncated": base.removesuffix(".ENDS\n"),
        "conflicting-duplicate": base + base.replace("G_PAD G_CORE metal", "G_PAD open metal"),
        "case-variant-duplicate": base + base.replace("ground_base", "GROUND_BASE")
        .replace("G_PAD G_CORE metal", "G_PAD open metal"),
        "foreign-master": base.replace("ground_base", "different_base"),
        "stale-base": base.replace("G_PAD G_CORE metal", "G_PAD old_core metal"),
        "wrong-instance-arity": base.replace("G_CORE G_PAD\n", "G_CORE G_PAD OTHER\n"),
        "duplicate-ports": base.replace("G_CORE G_PAD\n", "G_PAD G_PAD\n"),
        "truncated-resistor": base.replace(" metal w=1 l=1", ""),
        "nan-resistor": base.replace("w=1", "w=NaN"),
        "duplicate-resistor": base.replace(".ENDS", "R1 G_PAD old_core metal\n.ENDS"),
    }[kind]
    views = {}
    for source in (wrapper, companion):
        PR.parse_spice_subckts(source, views=views)
    proofs = G.agreed_netlist_bond_terminals(views, JOINER, _roles("VSSA_PAD", "GROUND"), RING)
    assert proofs == ({"VSSA_PAD": "VSSA"} if kind == "companion-view" else {})


def test_a_liberty_less_ring_master_reaches_synthesis_as_its_pdk_ports(tmp_path):
    """MEASURED (p21, 0.5.9): the joiner vssa_hvc_clamped_pad has no Liberty, so
    synthesis failed "module ... is not part of the design". It now gets a
    port-only model taken from the PDK Verilog. A master no model declares is
    left to synthesis (prepare-only fixtures carry such masters)."""
    pytest.importorskip("pyosys")
    model = tmp_path / "io.v"
    model.write_text("module lib__rail_joiner (PAD, VSSA, VDDA);\n  inout PAD; inout VSSA; inout VDDA;\n"
                     "  inner u (.A(PAD));\nendmodule\n"
                     "module lib__other (X); inout X; endmodule\n")
    out = G.liberty_less_blackbox([JOINER], [model], tmp_path / "bb" / "pad-blackbox.v")
    text = out.read_text()
    assert "module lib__rail_joiner(PAD, VSSA, VDDA);" in text
    assert "lib__other" not in text and "inner" not in text
    both = G.liberty_less_blackbox([JOINER, "lib__missing"], [model], tmp_path / "both.v").read_text()
    assert "module lib__rail_joiner(" in both and "lib__missing" not in both
    assert G.liberty_less_blackbox(["lib__missing"], [model], tmp_path / "x.v") is None
    assert G.liberty_less_blackbox([JOINER], [], tmp_path / "y.v") is None
    assert G.liberty_less_blackbox([], [model], tmp_path / "none.v") is None
    # A previous model's output is not published when the current source
    # at the same path declares a different master.
    model.write_text("module lib__other (X); inout X; endmodule\n")
    assert G.liberty_less_blackbox([JOINER], [model], out) is None


def test_liberty_less_pad_survives_resynthesis_without_instance_attributes(tmp_path):
    ys = pytest.importorskip("pyosys.libyosys")
    pytest.importorskip("librelane.scripts.pyosys.ys_common")

    model = tmp_path / "pad.v"
    model.write_text("module lib__rail_joiner(inout PAD, input VDDA); endmodule\n")
    blackbox = G.liberty_less_blackbox([JOINER], [model], tmp_path / "pad-blackbox.v")
    # The scan-inserted netlist carries no cell attributes. Like the installed
    # resynthesis frontend, load the generated model as a Verilog black box.
    netlist = tmp_path / "scan.nl.v"
    netlist.write_text("module chip(inout pad); lib__rail_joiner u_pad(.PAD(pad)); endmodule\n")
    design = ys.Design()
    design.add_blackbox_models([str(blackbox)], includes=[], defines=[])
    ys.Pass.call(design, ["read_verilog", str(netlist)])
    ys.Pass.call(design, ["hierarchy", "-check", "-top", "chip"])
    ys.Pass.call(design, ["opt_clean"])
    out = tmp_path / "result.json"
    ys.Pass.call(design, ["write_json", str(out)])
    modules = json.loads(out.read_text())["modules"]
    assert modules["chip"]["cells"]["u_pad"]["type"] == JOINER
    assert modules[JOINER]["ports"].keys() == {"PAD", "VDDA"}
