import pytest

import _plugin_tree  # noqa: F401
import analog_native_route as route


ROUTING = {"routing_layers": [1, 4], "threads": 8, "detailed_route_iterations": 40,
           "rail": {"width_um": 1.64, "via_pitch_um": 40}}


def test_the_layer_map_gives_the_drawn_numbers():
    text = "Metal1 NET,SPNET,PIN,LEFPIN,VIA 8 0\nMetal1 PIN,LEFPIN 8 2\nVia1 VIA 19 0\nDIEAREA ALL 189 4\n"
    assert route.layer_numbers(text) == {"Metal1": (8, 0), "Via1": (19, 0)}


def test_the_lef_stack_lists_routing_and_cut_layers_bottom_up():
    text = ("LAYER Cont\n TYPE CUT ;\nEND Cont\nLAYER Metal1\n TYPE ROUTING ;\n PITCH 0.48 0.42 ;\nEND Metal1\n"
            "LAYER Via1\n TYPE CUT ;\nEND Via1\nLAYER Top\n TYPE ROUTING ;\n PITCH 3.28 ;\nEND Top\n")
    assert route.lef_stack(text) == (["Metal1", "Top"], ["Via1"], {"Metal1": (.48, .42), "Top": (3.28, 3.28)})


def test_keepout_devices_form_their_own_first_group_and_the_upper_plane_is_apart():
    banks = [{"members": ["c1"], "plane": "above"}, {"members": ["m1", "m2"], "plane": "base"},
             {"members": ["m3"], "plane": "base"}]
    assert route.group_devices(banks, ["m2"]) == ([["m2"], ["m1"], ["m3"]], ["c1"])


def test_wrapping_keeps_order_and_the_width_limit():
    widths = {"a": 40, "b": 40, "c": 40}
    assert route.wrap_by_width("abc", widths.get, 90, 5) == [["a", "b"], ["c"]]


def test_shelves_place_macros_and_report_their_extent():
    macros = [{"w": 60, "h": 10}, {"w": 60, "h": 20}, {"w": 60, "h": 5}]
    assert route.shelf_pack(macros, 10, 0, 130, 2) == (132, 27)
    assert [(m["x"], m["y"]) for m in macros] == [(10, 0), (72, 0), (10, 22)]


def test_columns_stay_below_the_declared_height():
    assert route.columns_by_height([("a", 40), ("b", 40), ("c", 40)], 90, 5) == [
        [("a", 5), ("b", 45)], [("c", 5)]]


def test_route_violations_are_counted_from_the_native_report():
    assert route.route_violations("violation type: Short\n x\nviolation type: EOL\n") == 2
    assert route.route_violations("") == 0


def test_the_site_comes_from_the_lef():
    assert route.site_name("SITE CoreSite\n CLASS CORE ;\nEND CoreSite\n") == "CoreSite"
    assert route.site_name("MACRO x\nEND x\n") is None


LEF_LAYERS = [{"name": "M1", "dc_density": 1.0}, {"name": "V1", "dc_density": .4},
              {"name": "M2", "dc_density": 2.0}, {"name": "T", "dc_density": 15.0}]


def test_supply_width_comes_from_the_declared_current_and_the_lef_density():
    rule = route.supply_rule(.9, LEF_LAYERS, ["M1", "M2"], 1, 2, lambda level, width: .24)
    assert rule["M2"] == {"width_um": .45, "space_um": .24}


def test_every_supply_layer_meets_the_lef_density():
    rule = route.supply_rule(.9, LEF_LAYERS, ["M1", "M2"], 1, 2, lambda level, width: .24)
    assert rule["M1"]["width_um"] == .9 and rule["M2"]["width_um"] == .45


def test_a_tap_leaves_its_rail_for_its_own_net():
    instances = [("bank", {"r0__t0": "vref", "r0__t1": "n1", "m0__t0": "vref"})]
    route.split_taps(instances, [{"rail": "vref", "tap_device": "r0"}])
    assert instances[0][1] == {"r0__t0": "vref_div", "r0__t1": "n1", "m0__t0": "vref"}


def test_a_tap_not_on_its_rail_is_refused():
    with pytest.raises(route.RouteRefused):
        route.split_taps([("bank", {"r0__t0": "x"})], [{"rail": "vref", "tap_device": "r0"}])


def test_a_tap_pin_sits_beside_its_port_with_the_gap_blocked():
    taps = route.tap_sites([{"rail": "vref", "tap_device": "r0"}], [("vref", 16.8, .4)], .96)
    assert taps == [{"net": "vref_div", "port_x": 16.8, "x": 17.76, "y": .4}]
    text = route.route_tcl("top", "t.lef", "c.lef", "Site", {}, ["M1", "M2"], (10, 10), [], [], "M2",
                           {**ROUTING, "routing_layers": [1, 2]}, [], taps)
    assert "place_pin -pin_name vref_div -layer M2 -location [list 17.76 0.4]" in text
    assert "findLayer M2] 16950 0 17610 300" in text


def test_declared_ports_sit_on_the_far_edge():
    sites = route.signal_pin_sites(["vin", "clk", "vref", "bit"], ["clk", "bit"], 12, 5, 100)
    assert sites == [("vin", 12, .4), ("vref", 17, .4), ("clk", 12, 99.6), ("bit", 17, 99.6)]


def test_strap_pairs_spread_through_the_columns():
    assert route.strap_gaps(17, 1) == [7]
    assert route.strap_gaps(18, 2) == [5, 11]
    assert route.strap_gaps(17, 0) == [] and route.strap_gaps(1, 3) == []


def test_the_route_script_assigns_the_supply_rule_to_supply_nets_only():
    supply = {"Metal1": {"width_um": .4, "space_um": .22}, "Metal2": {"width_um": .45, "space_um": .25}}
    cfg = {**ROUTING, "routing_layers": [1, 2]}
    text = route.route_tcl("top", "t.lef", "c.lef", "Site", {}, ["Metal1", "Metal2"], (10, 10), [], [], "Metal2",
                           cfg, [{"name": "SUPPLY", "nets": ["vdd", "vss"], "rule": supply}])
    assert "create_ndr -name SUPPLY -spacing {Metal1 0.22 Metal2 0.25} -width {Metal1 0.4 Metal2 0.45}" in text
    assert text.count("assign_ndr") == 2 and "-net vdd" in text and "-net vss" in text


def _centroids(columns, sets, column_pitch=20):
    place = {n: (index * column_pitch, y) for index, column in enumerate(columns) for n, y in column}
    return route.centroid_distance_um(sets, place), place


def test_a_one_to_five_ratio_shares_a_centroid_within_a_fraction_of_a_unit():
    small = [f"s{i}" for i in range(5)]
    big = [f"b{i}" for i in range(25)]
    columns = route.common_centroid_columns(
        [[(n, 30) for n in small], [(n, 30) for n in big]], 180, 0, 5)
    distance, place = _centroids(columns, [small, big])
    assert set(place) == set(small + big)
    assert len(set(place.values())) == 30
    assert distance <= 30 / 5 + 30 / 25


@pytest.mark.parametrize("counts", [(4, 4), (3, 5), (3, 3, 3), (2, 6), (1, 1, 1), (8, 16)])
def test_every_unit_gets_its_own_slot(counts):
    sets = [[f"d{k}_{i}" for i in range(c)] for k, c in enumerate(counts)]
    columns = route.common_centroid_columns([[(n, 30) for n in g] for g in sets], 95, 5, 5)
    _, place = _centroids(columns, sets)
    assert sorted(place) == sorted(n for g in sets for n in g)
    assert len(set(place.values())) == sum(counts)


def test_even_devices_sit_exactly_on_one_centroid():
    sets = [[f"a{i}" for i in range(4)], [f"b{i}" for i in range(12)]]
    columns = route.common_centroid_columns([[(n, 30) for n in g] for g in sets], 120, 0, 5)
    assert _centroids(columns, sets)[0] == 0.0


def test_a_shorter_unit_is_centred_in_its_slot():
    columns = route.common_centroid_columns([[("a", 30), ("b", 20)]], 100, 0, 5)
    assert dict(n for c in columns for n in c)["b"] % 30 == 5


def test_a_net_class_is_named_with_wider_spacing_at_minimum_width():
    rule = route.spaced_rule([{"name": "M1", "width": .16}, {"name": "M2", "width": .2}], ["M1", "M2"], 1, 2, 2,
                             lambda level, width: .21)
    assert rule == {"M1": {"width_um": .16, "space_um": .42}, "M2": {"width_um": .2, "space_um": .42}}


def test_a_rail_keeps_its_declared_position():
    kdb = pytest.importorskip("klayout.db")
    builder = route.MacroBuilder.__new__(route.MacroBuilder)
    builder.kdb = kdb
    builder.layout = kdb.Layout()
    builder.routing = ["M1", "M2", "M3", "M4", "M5", "M6"]
    builder.cuts = ["V1", "V2", "V3", "V4", "V5"]
    builder.numbers = {name: (i, 0) for i, name in enumerate(builder.routing + builder.cuts, 1)}
    builder.lef, builder.instances = [], []
    stem = {"top_via_um": .42, "island_um": .62, "lower_via_um": .19, "top_pad_um": .4}
    rail = builder.rail("vdd", 5000, 100000, ROUTING["rail"], stem, (4, 5, 6), suffix="_a", y=7000)
    assert (rail["x"], rail["y"], rail["name"], rail["net"]) == (5000, 7000, "rail_vdd_a", "vdd")


def test_streamout_places_device_contacts_in_the_routing_parent(tmp_path):
    """A wrapper between routing and the device can hide a substrate connection."""
    kdb = pytest.importorskip("klayout.db")
    layout = kdb.Layout()
    metal = layout.layer(7, 0)
    top = layout.create_cell("block")
    group = layout.create_cell("group")
    device = layout.create_cell("device")
    device.shapes(metal).insert(kdb.Box(0, 0, 100, 100))
    group.insert(kdb.CellInstArray(device.cell_index(), kdb.Trans(20, 30)))
    top.insert(kdb.CellInstArray(group.cell_index(), kdb.Trans(200, 300)))
    top.shapes(metal).insert(kdb.Box(250, 350, 500, 420))
    expected = kdb.Region(top.begin_shapes_rec(metal)).merged()
    assert expected.count() == 1
    # Exercise stream-out with the hierarchy already resolved by the reader.
    layout.write(str(tmp_path / "resolved.gds"))
    (tmp_path / "resolved.gds").rename(tmp_path / "routed.def")
    output = tmp_path / "block.gds"
    route.merge_routed(kdb, tmp_path, "", "", "block", output, [], "metal", 500,
                       {"metal": (7, 0)})
    result = kdb.Layout()
    result.read(str(output))
    parent = result.top_cell()
    assert (kdb.Region(parent.begin_shapes_rec(result.layer(7, 0))) ^ expected).is_empty()
    assert [result.cell(i).name for i in parent.each_child_cell()] == ["device"]


def test_current_carrying_signal_uses_actual_wire_width_for_spacing():
    layers = [{"name": "M1", "width": .2, "dc_density": 1.0},
              {"name": "M2", "width": .3, "dc_density": 5.0}]
    rule = route.spaced_rule(layers, ["M1", "M2"], 1, 2, 2,
                             lambda level, width: .3 if width >= .5 else .2, current_ma=.9)
    assert rule["M1"] == {"width_um": .9, "space_um": .6}
    assert rule["M2"] == {"width_um": .3, "space_um": .4}


@pytest.mark.parametrize("current", [0, -1, True, float("nan"), float("inf")])
def test_invalid_signal_current_is_refused(current):
    with pytest.raises(route.RouteRefused):
        route.spaced_rule(LEF_LAYERS, ["M1", "M2"], 1, 2, 1,
                          lambda level, width: .24, current_ma=current)


@pytest.mark.parametrize("nets,edges", [(["sense"], "2500 0 3850 300"),
                                        (["sense_div"], "2150 0 3500 500"),
                                        (["sense", "sense_div"], "2500 0 3500 500")])
def test_current_sized_tap_routes_clear_the_bridge_obstruction(nets, edges):
    sites = [("sense", 2, .4)]
    taps = route.tap_sites([{"rail": "sense", "tap_device": "r0"}], sites, 2)
    classes = [{"name": "BIAS", "nets": nets, "current_ma": 1, "rule": {"M2": {"width_um": .5, "space_um": .25}}}]
    text = route.route_tcl("top", "tech", "cell", "Site", {}, ["M1", "M2"], (10, 10), [], sites, "M2",
                           {**ROUTING, "routing_layers": [1, 2]}, classes, taps)
    assert f"findLayer M2] {edges}" in text
    for name in ("sense", "sense_div"):
        line, = [s for s in text.splitlines() if s.startswith(f"place_pin -pin_name {name} ")]
        assert line.endswith("-pin_size {0.5 0.8}" if name in nets else "-pin_size {0.3 0.8}")


def test_only_declared_current_widens_signal_access():
    cfg = {**ROUTING, "routing_layers": [1, 2]}
    classes = [{"name": "S", "nets": ["ref", "ref_div"], "rule": {"M2": {"width_um": .5, "space_um": 1.0}}}]
    sites = [("ref", 2, .4)]
    taps = route.tap_sites([{"rail": "ref", "tap_device": "r0"}], sites, .96)
    text = route.route_tcl("top", "tech", "cell", "Site", {}, ["M1", "M2"], (10, 10), [], sites, "M2",
                           cfg, classes, taps)
    assert text.count("-pin_size {0.3 0.8}") == 2
    assert "findLayer M2] 2150 0 2810 300" in text


def test_tap_bridge_matches_access_and_signal_report(tmp_path):
    kdb = pytest.importorskip("klayout.db")
    classes = [{"name": "B", "nets": ["ref", "ref_div"], "current_ma": 1, "spacing_factor": 4,
                "rule": {"M2": {"width_um": .5, "space_um": 1.0}}}]
    sites = [("ref", 2, .4)]
    taps = route.tap_sites([{"rail": "ref", "tap_device": "r0"}], sites, 2)
    text = route.route_tcl("top", "tech", "cell", "Site", {}, ["M1", "M2"], (10, 10), [], sites, "M2",
                           {**ROUTING, "routing_layers": [1, 2]}, classes, taps)
    assert "findLayer M2] 2500 0 3500 500" in text
    widths = route.signal_widths(classes, "M2")
    assert route.signal_box("ref", 2, .4, widths) == [1.75, 0, 2.25, .8]
    layout = kdb.Layout()
    top = layout.create_cell("block")
    top.shapes(layout.layer(7, 0)).insert(kdb.Box(1750, 0, 2250, 800))
    layout.write(str(tmp_path / "resolved.gds"))
    (tmp_path / "resolved.gds").rename(tmp_path / "routed.def")
    output = tmp_path / "block.gds"
    route.merge_routed(kdb, tmp_path, "", "", "block", output, [], "M2", 10000,
                       {"M2": (7, 0)}, taps, "M2", widths)
    result = kdb.Layout()
    result.read(str(output))
    region = kdb.Region(result.top_cell().begin_shapes_rec(result.layer(7, 0)))
    assert (kdb.Region(kdb.Box(2000, 0, 4000, 500)) - region).is_empty()


def test_current_class_selects_a_generated_cut_array_only_when_needed():
    tech = """LAYER V
 TYPE CUT ;
 WIDTH 0.2 ;
 DCCURRENTDENSITY AVERAGE 10 ;
END V
VIARULE transition GENERATE
 LAYER M1 ;
 ENCLOSURE 0.05 0.04 ;
 LAYER M2 ;
 ENCLOSURE 0.04 0.05 ;
 LAYER V ;
 RECT -0.1 -0.1 0.1 0.1 ;
 SPACING 0.5 BY 0.4 ;
END transition
END LIBRARY
"""
    group = {"name": "OUT", "nets": ["out"], "rule": {
        name: {"width_um": .7, "space_um": .25} for name in ["M1", "M2"]}}
    assert route.signal_via_lef(tech, None, [group]) == tech
    group["current_ma"] = .39
    assert route.signal_via_lef(tech, None, [group]) == tech
    group["current_ma"] = 1.4
    expanded = route.signal_via_lef(tech, None, [group])
    via, = group["vias"]
    body = expanded.split(f"VIA {via}\n")[1].split(f"END {via}\n")[0]
    assert body.count("RECT") == 6
    assert body.count("RECT -0.4 -0.35 0.4 0.35 ;") == 2
    assert "RECT -0.35 -0.3 -0.15 -0.1 ;" in body
    assert "RECT 0.15 0.1 0.35 0.3 ;" in body
    cfg = {**ROUTING, "routing_layers": [1, 2]}
    text = route.route_tcl("top", "tech", "cell", "Site", {}, ["M1", "M2"], (10, 10), [],
                           [("out", 2, .4)], "M2", cfg, [group], [])
    assert f"create_ndr -name OUT -via {{{via}}}" in text


def test_missing_signal_via_rating_reports_affected_transition():
    group = {"name": "BIAS", "current_ma": .1, "rule": {"M1": {}, "M2": {}}}
    tech = "END LIBRARY\n"
    assert route.signal_via_lef(tech, None, [group]) == tech
    assert group["unrated_transitions"] == [["M1", "M2"]]
    assert "vias" not in group


def test_rail_current_is_separate_from_local_access_current():
    layers = [{"name": "A", "dc_density": 1, "width": .1}, {"name": "B", "dc_density": 2, "width": .2}]
    rule = route.supply_rule(1.2, layers, ["A", "B"], 1, 2, lambda i, w: w / 2, local_current_ma=.4)
    assert rule == {"A": {"width_um": .4, "space_um": .2}, "B": {"width_um": .6, "space_um": .3}}
    with pytest.raises(route.RouteRefused):
        route.supply_rule(1., layers, ["A", "B"], 2, 2, lambda i, w: .2, local_current_ma=.4)
    for bad in [0, -1, True, float("nan")]:
        with pytest.raises(route.RouteRefused):
            route.supply_rule(1., layers, ["A", "B"], 1, 2, lambda i, w: .2, local_current_ma=bad)


def test_only_selected_rail_keeps_full_width():
    cfg = {**ROUTING, "routing_layers": [1, 2]}
    group = {"name": "SUPPLY", "nets": ["vp", "vn"], "rule": {"M1": {"width_um": .5, "space_um": .2}},
             "full_width_nets": ["vp"]}
    args = ("top", "a", "b", "site", {}, ["M1", "M2"], (10, 10), [], [], "M2", cfg, [group])
    text = route.route_tcl(*args)
    assert text.count("set_routing_auto_taper") == 1
    assert text.index("assign_ndr") < text.index("set_routing_auto_taper -net vp -disable") < text.index("global_route ")
    group["full_width_nets"] = ["other"]
    with pytest.raises(route.RouteRefused):
        route.route_tcl(*args)


def _access_builder():
    kdb = pytest.importorskip("klayout.db")
    layers = ["M1", "M2", "M3", "M4", "M5", "M6"]
    cuts = ["V1", "V2", "V3", "V4", "V5"]
    return route.MacroBuilder(kdb, [], {s: (i, 0) for i, s in enumerate(layers + cuts, 1)},
                              layers, cuts, {"space_dbu": 200})


def test_continuous_access_joins_stack_pads_and_keeps_all_cuts():
    b = _access_builder()
    stem = {"top_via_um": .42, "island_um": .62, "lower_via_um": .19, "top_pad_um": .4}
    rail = b.rail("p", 0, 130000, dict(ROUTING["rail"], continuous_access=True), stem, (4, 5, 6))
    cell = b.layout.cell(rail["name"])
    assert len(b.instances[0][1]) == 1
    assert cell.shapes(b.out("V4")).size() == cell.shapes(b.out("V5")).size() == rail["stacks"] == 3
    metal = b.kdb.Region(cell.begin_shapes_rec(b.out("M4"))).merged()
    assert metal.count() == 1 and metal.bbox().width() == 1640


def test_collinear_access_stays_with_one_device_and_avoids_other_metal():
    b = _access_builder()
    k = b.kdb
    cell = b.layout.create_cell("bank")
    metal = cell.shapes(b.out("M2"))
    pins = {}
    for key, y in [("a__t0", 0), ("a__t1", 1000), ("b__t0", 2000)]:
        box = k.Box(500, y, 700, y + 300)
        metal.insert(box)
        pins[key] = ("out", {"M2": [box]})
    obstruction = metal.insert(k.Box(0, 500, 1200, 700))
    with pytest.raises(route.RouteRefused):
        b.join_contacts(cell, 1200, pins, {"out": 500})
    metal.erase(obstruction)
    b.join_contacts(cell, 1200, pins, {"out": 500})
    assert set(pins) == {"a__t0", "b__t0"}
    joined = k.Region(cell.begin_shapes_rec(b.out("M2"))).merged()
    assert joined.count() == 2 and joined.bbox().width() >= 500


@pytest.mark.parametrize("size", [200, 1000])
def test_bar_can_equal_contact_width_or_span_both_sides(size):
    b = _access_builder()
    cell = b.layout.create_cell("bank")
    pins = {}
    for i, y in enumerate([0, 1000]):
        box = b.kdb.Box(500, y, 700, y + 300)
        cell.shapes(b.out("M2")).insert(box)
        pins[f"a__t{i}"] = ("out", {"M2": [box]})
    b.join_contacts(cell, 1200, pins, {"out": size})
    assert len(pins) == 1
    assert b.kdb.Region(cell.begin_shapes_rec(b.out("M2"))).merged().bbox().width() == size


@pytest.mark.parametrize("rated,shape", [(420, 200), (200, 420)])
def test_bar_respects_class_and_parallel_spacing(rated, shape):
    b = _access_builder()
    b.rules["contact_spacing"] = {"out": rated}
    b.rules["shape_spacing"] = lambda bar, other: shape
    cell = b.layout.create_cell("bank")
    pins = {}
    for i, y in enumerate([0, 2000]):
        box = b.kdb.Box(0, y, 200, y + 300)
        cell.shapes(b.out("M2")).insert(box)
        pins[f"a__t{i}"] = ("out", {"M2": [box]})
    cell.shapes(b.out("M2")).insert(b.kdb.Box(800, 800, 1100, 1500))
    with pytest.raises(route.RouteRefused):
        b.join_contacts(cell, 1200, pins, {"out": 500})


@pytest.mark.parametrize("order", ["ab", "ba"])
def test_contact_spacing_preserves_stricter_neighbors_in_either_order(order):
    b = _access_builder()
    b.rules["contact_spacing"] = {"a": 420, "b": 210}
    cell = b.layout.create_cell("bank")
    pins = {}
    for net in order:
        x, ys = (500, [0, 3000]) if net == "a" else (1300, [1000, 2000])
        for i, y in enumerate(ys):
            box = b.kdb.Box(x, y, x + 200, y + 300)
            cell.shapes(b.out("M2")).insert(box)
            pins[f"{net}__t{i}"] = (net, {"M2": [box]})
    b.join_contacts(cell, 2000, pins, {"a": 500, "b": 500})
    assert set(pins) == {"a__t0", "b__t0"}
    a = max(box.right for box in pins["a__t0"][1]["M2"])
    b_left = min(box.left for box in pins["b__t0"][1]["M2"])
    assert b_left - a >= 420


def test_nonjoining_supply_still_requires_its_own_clearance():
    b = _access_builder()
    classes = [{"name": "SUPPLY", "nets": ["p", "n"], "rule": {"M2": {"space_um": .42}}},
               {"name": "SIGNAL", "nets": ["out"], "rule": {"M2": {"space_um": .21}}}]
    b.rules["contact_spacing"] = route.contact_spacing(classes, "M2")
    cell = b.layout.create_cell("bank")
    pins = {}
    for key, net, x, y in [("a__t0", "p", 500, 1200), ("b__t0", "out", 1300, 1000),
                           ("b__t1", "out", 1300, 2000)]:
        box = b.kdb.Box(x, y, x + 200, y + 300)
        cell.shapes(b.out("M2")).insert(box)
        pins[key] = (net, {"M2": [box]})
    b.join_contacts(cell, 2000, pins, {"out": 500})
    assert set(pins) == {"a__t0", "b__t0"}
    assert min(box.left for box in pins["b__t0"][1]["M2"]) >= 700 + 420


def test_dual_voltage_rail_offsets_preserve_each_declared_supply():
    ports = {"low": {"use": "power"}, "high": {"use": "power"},
             "return": {"use": "ground"}, "sense": {"use": "signal"}}
    assert route.rail_offsets(["low", "return"], ports, 1900, 1640) == [0, 3540]
    assert route.rail_offsets(["low", "high", "return"], ports, 1900, 1640) == [0, 3540, 7080]
    with pytest.raises(route.RouteRefused, match="ROUTE_RAILS"):
        route.rail_offsets(["low", "high", "sense"], ports, 1900, 1640)
    with pytest.raises(route.RouteRefused, match="ROUTE_RAILS"):
        route.rail_offsets(["low"], ports, 1900, 1640)
