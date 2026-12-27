import json
import gzip
from pathlib import Path

import pytest

import flow_pdn_current
from flow_pdn_current import (coherent_geometry, current_settings, em_derating, estimated_current,
                              sized_widths, via_widths)


LEF = """MANUFACTURINGGRID 0.005 ;
LAYER upper_vertical
 TYPE ROUTING ;
 WIDTH 0.28 ;
 THICKNESS 0.54 ;
 DCCURRENTDENSITY AVERAGE 0.67 ;
END upper_vertical
LAYER upper_horizontal
 TYPE ROUTING ;
 WIDTH 0.44 ;
 THICKNESS 0.9 ;
 DCCURRENTDENSITY AVERAGE 1.5 ;
END upper_horizontal
"""


def config():
    return {"PDN_VERTICAL_LAYER": "upper_vertical", "PDN_HORIZONTAL_LAYER": "upper_horizontal",
            "PDN_VWIDTH": 1.6, "PDN_HWIDTH": 1.6,
            "PDN_CORE_RING_VWIDTH": 1.6, "PDN_CORE_RING_HWIDTH": 1.6}


@pytest.mark.parametrize("current, expected", [(0.001793, 2.68), (0.001440, 2.15), (0.001167815, 1.75)])
def test_current_floor_uses_native_per_width_units_and_legal_centered_grid(current, expected):
    widths = sized_widths(config(), current, LEF)
    assert widths["PDN_VWIDTH"] == expected
    assert widths["PDN_CORE_RING_VWIDTH"] == expected
    assert widths["PDN_CORE_RING_HWIDTH"] >= widths["PDN_HWIDTH"]


def test_wider_strap_setting_also_widens_ring_without_an_estimate():
    native = config()
    native["PDN_VWIDTH"] = 3.2
    assert sized_widths(native, None, LEF)["PDN_CORE_RING_VWIDTH"] == 3.2


def test_missing_native_grid_does_not_invent_a_width():
    assert sized_widths(config(), 0.01, LEF.replace("MANUFACTURINGGRID 0.005 ;", "")) == {}


@pytest.mark.parametrize("compressed", [False, True])
def test_current_is_maximum_matched_corner_power_over_voltage(tmp_path, compressed):
    libs = {}
    for name, voltage in (("slow", 4.5), ("fast", 5.5)):
        path = tmp_path / (name + (".lib.gz" if compressed else ".lib"))
        with (gzip.open if compressed else open)(path, "wt") as stream:
            stream.write(f"library ({name}) {{ nom_voltage : {voltage}; }}")
        libs[name + "*"] = [str(path)]
    native = {"LIB": libs, "VDD_NETS": ["supply"], "GND_NETS": ["ground"]}
    current, samples = estimated_current(native, {"power__total__corner:slow": .009,
                                                  "power__total__corner:fast": .0099})
    assert current == pytest.approx(.002)
    assert len(samples) == 2
    native["LIB"]["slow*"] += native["LIB"]["fast*"]
    assert estimated_current(native, {"power__total__corner:slow": .009})[0] is None


@pytest.mark.parametrize("script", ["custom.tcl", "work/flow/pdn_cfg.tcl", "work/flow/chip/pdn_cfg.tcl"])
@pytest.mark.parametrize("selection", ["plugin_output/declaration.json", "work/flow/native_overrides.json"])
def test_declared_custom_pdn_script_keeps_its_control(tmp_path, script, selection):
    source = tmp_path / script
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("custom PDN configuration\n")
    native = {"PDN_CFG": str(source), "PDN_VWIDTH": 1.6}
    declaration = tmp_path / selection
    declaration.parent.mkdir(parents=True, exist_ok=True)
    declaration.write_text(json.dumps({"PDN_CFG": str(source)}))
    assert current_settings(tmp_path, native) == {}
    assert native == {"PDN_CFG": str(source), "PDN_VWIDTH": 1.6}
    assert source.read_text() == "custom PDN configuration\n"


@pytest.mark.parametrize("current, vertical, horizontal, voffset, hoffset", [
    (.001793, 2.68, 1.6, 7.34, 7.),
    (.006871, 10.26, 4.59, 11.13, 8.495),
])
@pytest.mark.parametrize("default_supplies", [False, True])
@pytest.mark.parametrize("supplied_power", [False, True])
def test_native_geometry_uses_producing_power(tmp_path, current, vertical, horizontal, voffset, hoffset, default_supplies, supplied_power):
    pytest.importorskip("odb")
    native = config()
    library, tech = tmp_path / "corner.lib", tmp_path / "technology.lef"
    library.write_text("library (corner) { nom_voltage : 5; }")
    text = "VERSION 5.8 ;\nUNITS\n DATABASE MICRONS 2000 ;\nEND UNITS\n" + LEF
    text = text.replace(" TYPE ROUTING ;", " TYPE ROUTING ;\n DIRECTION VERTICAL ;\n PITCH 1 ;\n SPACING 0.28 ;")
    text = text.replace(" WIDTH 0.28 ;", " WIDTH 0.28 ;\n SPACING 0.30 RANGE 10.005 999 ;")
    tech.write_text(text + "\nEND LIBRARY\n")
    native.update(PDK="technology", LIB={"nom_*": [str(library)]}, TECH_LEFS={"nom_*": str(tech)},
                  DEFAULT_CORNER="nom_corner", VDD_NETS=["supply"], GND_NETS=["ground"],
                  PDN_CFG=str(tmp_path / "work/flow/pdn_cfg.tcl"), PDN_CORE_RING=True,
                  PDN_VPITCH=4, PDN_HPITCH=4, PDN_VSPACING=1.7, PDN_HSPACING=1.7,
                  PDN_VOFFSET=6.8, PDN_HOFFSET=7, PDN_CORE_RING_VSPACING=1.7, PDN_CORE_RING_HSPACING=1.7)
    power = tmp_path / "steps/pre_layout_timing/result.json"
    power.parent.mkdir(parents=True)
    power.write_text(json.dumps({"native_metrics": {"power__total__corner:nom_corner": (.0001 if supplied_power else current) * 5}}))
    if default_supplies:
        native.update(VDD_NETS=None, GND_NETS=None, VDD_PIN="supply", GND_PIN="ground", PDN_CFG=None)
    metrics = {"metrics": {"power__total__corner:nom_corner": current * 5}} if supplied_power else {}
    values = current_settings(tmp_path, native, **metrics)
    assert values["PDN_VWIDTH"] == vertical
    assert values["PDN_CORE_RING_VWIDTH"] == vertical
    assert values["PDN_HWIDTH"] == horizontal
    assert values["PDN_VOFFSET"] == voffset
    assert values["PDN_HOFFSET"] == hoffset
    assert values["PDN_VPITCH"] >= 2 * (vertical + values["PDN_VSPACING"]) - 1e-12
    assert values["PDN_HPITCH"] >= 2 * (horizontal + values["PDN_HSPACING"]) - 1e-12
    assert not (tmp_path / "work/flow/chip/pdn_current.tcl").exists()




def test_native_parallel_run_length_rules_and_explicit_geometry(tmp_path):
    odb = pytest.importorskip("odb")
    text = "VERSION 5.8 ;\nUNITS\n DATABASE MICRONS 2000 ;\nEND UNITS\nMANUFACTURINGGRID 0.005 ;\n"
    for layer, direction in (("vertical", "VERTICAL"), ("horizontal", "HORIZONTAL")):
        text += f"""LAYER {layer}
 TYPE ROUTING ;
 DIRECTION {direction} ;
 PITCH 1 ;
 WIDTH 0.28 ;
 SPACINGTABLE PARALLELRUNLENGTH 0 10 100
 WIDTH 0 0.28 0.5 2.0
 WIDTH 10 0.3 1.0 3.0 ;
END {layer}
"""
    path = tmp_path / "rules.lef"
    path.write_text(text + "END LIBRARY\n")
    database = odb.dbDatabase.create()
    try:
        odb.read_lef(database, str(path))
        native = config()
        native.update(PDN_VERTICAL_LAYER="vertical", PDN_HORIZONTAL_LAYER="horizontal",
            VDD_NETS=["power"], GND_NETS=["ground"], PDN_CORE_RING=True,
            PDN_VSPACING=1.7, PDN_HSPACING=1.7, PDN_VPITCH=153.6, PDN_HPITCH=153.6,
            PDN_VOFFSET=7, PDN_HOFFSET=7, PDN_CORE_RING_VSPACING=1.7, PDN_CORE_RING_HSPACING=1.7)
        widths = {key: 10.26 for key in ("PDN_VWIDTH", "PDN_HWIDTH", "PDN_CORE_RING_VWIDTH", "PDN_CORE_RING_HWIDTH")}
        values = coherent_geometry(native, widths, database.getTech(), 200)
        assert values["PDN_VSPACING"] == 3
        assert values["PDN_CORE_RING_VSPACING"] == 3
        known = coherent_geometry(native, widths, database.getTech(), 80, {"PDN_VSPACING"})
        assert known["PDN_VSPACING"] == 1.7
        bound = coherent_geometry(native, widths, database.getTech(), None)
        assert bound["PDN_VSPACING"] == 3
        assert bound["PDN_CORE_RING_VSPACING"] == 3
        with pytest.raises(ValueError, match="Declared PDN_VSPACING"):
            coherent_geometry(native, widths, database.getTech(), 200, {"PDN_VSPACING"})
        native["PDN_VSPACING"] = 3.0015
        with pytest.raises(ValueError, match="manufacturing grid"):
            coherent_geometry(native, widths, database.getTech(), 200, {"PDN_VSPACING"})
        native["PDN_VSPACING"] = 3
        values = coherent_geometry(native, widths, database.getTech(), 200, {"PDN_VSPACING", "PDN_VOFFSET"})
        assert values["PDN_VOFFSET"] == 7
    finally:
        odb.dbDatabase.destroy(database)


@pytest.mark.parametrize('view', ['LIB', 'PAD_LIBS', 'EXTRA_LIBS', 'MACROS'])
def test_core_supply_voltage_bounds_the_core_rail_current(tmp_path, view):
    core = tmp_path / 'core.lib'
    core.write_text('library (core) { nom_voltage : 1.8; }')
    io = tmp_path / 'io.lib'
    io.write_text('''library (io) {
 nom_voltage : 1.8;
 voltage_map("core_supply", 1.8);
 voltage_map("io_supply", 3.3);
 voltage_map("ground", 0);
}
''')
    native = {'LIB': {'nom_*': [str(core)]}, 'VDD_NETS': ['core_supply'], 'GND_NETS': ['ground']}
    if view == 'LIB':
        native['LIB']['nom_*'].append(str(io))
    elif view == 'MACROS':
        native['MACROS'] = {'io': {'lib': {'nom_*': [str(io)]}}}
    elif view == 'EXTRA_LIBS':
        native[view] = [str(io)]
    else:
        native[view] = {'nom_*': [str(io)]}
    current, samples = estimated_current(native, {'power__total__corner:nom_corner': 9.0})
    if view == 'LIB':
        # The core cells themselves span two supplies: no single core-rail voltage.
        assert current is None, (current, samples)
        assert samples[-1]['current_a'] is None
        assert samples[-1]['supply_voltages_v'] == [1.8, 3.3]
    else:
        # Other rails' power is nonnegative: total power over the core voltage bounds the
        # core-rail current from above (a padded chip is sized, not left at its default grid).
        assert current == pytest.approx(9.0 / 1.8), (current, samples)


def test_ground_voltage_map_preserves_a_single_supply_estimate(tmp_path):
    lib = tmp_path / 'single.lib'
    lib.write_text('''library (single) {
 nom_voltage : 1.8;
 voltage_map("supply", 1.8);
 voltage_map("ground", 0);
}
''')
    native = {'LIB': {'nom_*': [str(lib)]}, 'VDD_NETS': ['supply'], 'GND_NETS': ['ground']}
    current, _ = estimated_current(native, {'power__total__corner:nom_corner': .018})
    assert current == pytest.approx(.01)


def test_post_cts_multivoltage_power_retains_native_grid_and_explains_scope(tmp_path):
    lib = tmp_path / 'mixed.lib'
    lib.write_text('''library (mixed) {
 nom_voltage : 1.8;
 voltage_map("core", 1.8);
 voltage_map("io", 3.3);
}
''')
    native = {'LIB': {'nom_*': [str(lib)]}, 'DEFAULT_CORNER': 'nom_corner',
              'VDD_NETS': ['core'], 'GND_NETS': ['ground']}
    assert current_settings(tmp_path, native, metrics={'power__total__corner:nom_corner': 9.0}) == {}
    report = json.loads((tmp_path / 'work/flow/chip/pdn_sizing.json').read_text())
    assert report['estimated_current_a'] is None
    assert report['settings'] == {}
    assert report['corners'][0]['power_w'] == 9.0
    assert report['corners'][0]['current_a'] is None
    assert 'aggregate' in report['model'].lower()


VIA_LEF = """MANUFACTURINGGRID 0.005 ;
LAYER lower
 TYPE ROUTING ;
 WIDTH 0.3 ;
 THICKNESS 0.8 ;
 DCCURRENTDENSITY AVERAGE 6.8 ;
END lower
LAYER cut
 TYPE CUT ;
 WIDTH 0.8 ;
 DCCURRENTDENSITY AVERAGE 3.890625 ;
END cut
LAYER upper
 TYPE ROUTING ;
 WIDTH 1.6 ;
 THICKNESS 1.26 ;
 DCCURRENTDENSITY AVERAGE 10.17 ;
END upper
VIA lower_upper
  LAYER lower ;
  RECT -0.59 -0.59 0.59 0.59 ;
  LAYER cut ;
  RECT -0.4 -0.4 0.4 0.4 ;
  LAYER upper ;
  RECT -0.8 -0.8 0.8 0.8 ;
END lower_upper

VIARULE lower_upper GENERATE
  LAYER lower ;
  ENCLOSURE 0.19 0.19 ;
  LAYER upper ;
  ENCLOSURE 0.4 0.4 ;
  LAYER cut ;
  RECT -0.4 -0.4 0.4 0.4 ;
  SPACING 1.6 BY 1.6 ;
END lower_upper
"""


def via_config():
    return {"PDN_VERTICAL_LAYER": "lower", "PDN_HORIZONTAL_LAYER": "upper",
            "PDN_VWIDTH": 1.6, "PDN_HWIDTH": 1.6, "PDN_CORE_RING_VWIDTH": 1.6, "PDN_CORE_RING_HWIDTH": 1.6}


def test_strap_crossing_fits_enough_cuts_for_the_current():
    # Cut limit 3.890625 mA/um2 x 0.64 um2 = 2.49 mA. A 1.6 um crossing fits one cut
    # (0.8 cut + 2 x 0.4 enclosure), measured on SHA256 at 1.58 mA in one via4 cut.
    assert via_widths(VIA_LEF, None, "lower", "upper", .00249) == pytest.approx((1.6, 1.6))
    assert via_widths(VIA_LEF, None, "lower", "upper", .0025) == pytest.approx((3.2, 3.2))
    assert via_widths(VIA_LEF, None, "lower", "upper", .0105) == pytest.approx((4.8, 4.8))
    assert via_widths(VIA_LEF, None, "lower", "missing", .01) is None
    widths = sized_widths(via_config(), .0105, VIA_LEF)
    assert widths == {"PDN_VWIDTH": 4.8, "PDN_CORE_RING_VWIDTH": 4.8,
                      "PDN_HWIDTH": 4.8, "PDN_CORE_RING_HWIDTH": 4.8}
    assert sized_widths(via_config(), None, VIA_LEF)["PDN_VWIDTH"] == 1.6


@pytest.mark.parametrize("join_statements, join_rules", [(True, False), (False, True), (True, True)])
def test_generated_via_rule_preserves_cut_floor_under_equivalent_whitespace(join_statements, join_rules):
    equivalent = VIA_LEF
    if join_statements:
        equivalent = equivalent.replace("0.4 0.4 ;\n  SPACING", "0.4 0.4 ; SPACING")
    if join_rules:
        equivalent = equivalent.replace("END lower_upper\n\nVIARULE", "END lower_upper VIARULE")
    assert equivalent != VIA_LEF and equivalent.split() == VIA_LEF.split()
    assert via_widths(equivalent, None, "lower", "upper", .0105) == pytest.approx((4.8, 4.8))
    assert sized_widths(via_config(), .0105, equivalent) == sized_widths(via_config(), .0105, VIA_LEF)


def test_grid_is_sized_for_the_derated_limit_at_the_hottest_corner(tmp_path, monkeypatch):
    import em_current_density_check as em
    libs = {}
    for corner, celsius in (("tt_025C", 25), ("ff_100C", 100)):
        path = tmp_path / f"{corner}.lib"
        path.write_text(f"library ({corner}) {{\n nom_voltage : 1.8;\n nom_temperature : {celsius};\n}}\n")
        libs[f"*_{corner}"] = [str(path)]
    native = dict(via_config(), PDK="pdk", LIB=libs, STA_CORNERS=["nom_tt_025C", "max_ff_100C"])
    assert em_derating(native, VIA_LEF) == 1.0  # the PDK states no Jmax temperature
    monkeypatch.setattr(em, "pdk_em_basis_temperature_c", lambda text, pdk: 90.0)
    monkeypatch.setattr(em, "em_temperature_derating", lambda pdk, design=None: {
        "activation_energy_ev": 1.0, "current_exponent": 1})
    factor = em_derating(native, VIA_LEF)
    assert factor == pytest.approx(em.em_derating_factor(90.0, 100.0, {
        "activation_energy_ev": 1.0, "current_exponent": 1}))
    assert factor == pytest.approx(0.4245, abs=5e-4)
    # 2.0 mA fits one 2.49 mA cut at 90 C, but needs 2 cuts (a 2 x 2 array) at 100 C.
    assert sized_widths(native, .002, VIA_LEF)["PDN_VWIDTH"] == 3.2
    monkeypatch.setattr(em, "em_temperature_derating", lambda pdk, design=None: None)
    assert em_derating(native, VIA_LEF) == 1.0  # no law: the row stays unjudged, not sized


@pytest.mark.parametrize("views", [
    {},
    {"CELL_LIBS": {"different*": ["unmatched.lib"]}},
    {"CELL_LIBS": {"other*": ["unmatched.lib"]}, "LIB": {"nom*": ["stale.lib"]}},
    {"CELL_LIBS": "malformed", "LIB": {"nom*": ["stale.lib"]}},
    {"CELL_LIBS": {"nom*": ["current.lib"]}, "LIB": {"nom*": ["different.lib"]}},
])
def test_core_current_refuses_missing_conflicting_native_corner_authority(views):
    native = {**views, "VDD_NETS": ["supply"], "GND_NETS": ["ground"]}
    current, samples = estimated_current(native, {"power__total__corner:nom_corner": .009})
    assert current is None and len(samples) == 1
    assert samples[0]["current_a"] is None and samples[0]["voltage_v"] is None
    assert samples[0]["reason"]


@pytest.mark.parametrize("native_key", ["CELL_LIBS", "LIB", "same", "legacy_empty_native"])
def test_core_native_library_selection_matches_the_actual_corner(tmp_path, native_key):
    slow = tmp_path / "slow.lib"
    fast = tmp_path / "fast.lib"
    slow.write_text("library (slow) { nom_voltage : 1.6; }")
    fast.write_text("library (fast) { nom_voltage : 1.9; }")
    mapping = {"slow*": [str(slow)], "fast*": [str(fast)]}
    if native_key == "same":
        native = {"CELL_LIBS": mapping, "LIB": dict(mapping)}
    elif native_key == "legacy_empty_native":
        native = {"CELL_LIBS": {}, "LIB": mapping}
    else:
        native = {native_key: mapping}
    libraries, reason = flow_pdn_current._core_libraries(native, "slow_corner")
    assert libraries == [slow] and reason is None
    libraries, reason = flow_pdn_current._core_libraries(native, "fast_corner")
    assert libraries == [fast] and reason is None


@pytest.mark.parametrize("native_key", ["CELL_LIBS", "LIB"])
def test_native_current_abi_actual_liberty_maximum_and_corner_semantics(tmp_path, native_key):
    pytest.importorskip("libparse")
    slow = tmp_path / "slow.lib"
    fast = tmp_path / "fast.lib"
    slow.write_text("library (slow) { nom_voltage : 1.6; }")
    fast.write_text("library (fast) { nom_voltage : 1.9; }")
    native = {native_key: {"slow*": [str(slow)], "fast*": [str(fast)]},
              "VDD_NETS": ["supply"], "GND_NETS": ["ground"]}
    current, samples = estimated_current(native, {"power__total__corner:slow_one": .016,
                                                  "power__total__corner:fast_one": .019})
    assert current == pytest.approx(.01) and len(samples) == 2
    assert [sample["voltage_v"] for sample in samples] == [1.6, 1.9]
