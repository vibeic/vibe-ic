"""Supply pins need a native landing transverse to their drawn direction."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import analog_macro_top_pdn as pdn


def misaligned_cuts(odb, path):
    """Pairs of overlapping via cuts that do not coincide: every such pair breaks the PDK via size or space rules."""
    db = odb.dbDatabase.create()
    odb.read_db(db, str(path))
    cuts = {}
    for net in db.getChip().getBlock().getNets():
        for wire in net.getSWires():
            for shape in wire.getWires():
                if not shape.isVia():
                    continue
                x, y = shape.getViaXY()
                for box in (shape.getBlockVia() or shape.getTechVia()).getBoxes():
                    if box.getTechLayer().getType() == "CUT":
                        cuts.setdefault(box.getTechLayer().getName(), set()).add(
                            (box.xMin() + x, box.yMin() + y, box.xMax() + x, box.yMax() + y))
    found = []
    for layer, boxes in cuts.items():
        ordered = sorted(boxes)
        for index, first in enumerate(ordered):
            for second in ordered[index + 1:]:
                if second[0] >= first[2]:
                    break
                if second[1] < first[3] and first[1] < second[3]:
                    found.append((layer, first, second))
    return found


@pytest.mark.parametrize("horizontal,pad_access,bind_later,landing",
                         [(False, False, False, False), (True, False, False, False), (False, True, False, False),
                          (False, True, True, False), (True, True, False, False), (True, True, True, False),
                          (False, True, False, True)],
                         ids=["False", "True", "pad_lower_bound", "pad_lower_prefix", "pad_same_bound",
                              "pad_same_prefix", "pad_two_layer_landing"])
def test_native_supply_pin_reaches_the_core_grid(tmp_path, horizontal, pad_access, bind_later, landing):
    odb = pytest.importorskip("odb")
    from librelane.config import Config
    from librelane.steps import Step

    pdk_root = os.environ.get("PDK_ROOT")
    if not pdk_root or not (Path(pdk_root) / "ihp-sg13g2").is_dir():
        pytest.skip("Selected native PDK is unavailable")
    tool = shutil.which("openroad")
    assert tool is not None
    settings = tmp_path / "config.json"
    settings.write_text(json.dumps({"meta": {"version": 2, "step": "OpenROAD.GeneratePDN"},
                                  "DESIGN_NAME": "supply_top", "PDK": "ihp-sg13g2"}))
    _, step = Step.factory.from_step_config(str(settings))
    config, _ = Config.load(str(settings), step.get_all_config_variables(),
                            design_dir=str(tmp_path), pdk_root=pdk_root)
    config = json.loads(config.dumps())
    db = odb.dbDatabase.create()
    odb.read_lef(db, str(next(iter(config["TECH_LEFS"].values()))))
    units = db.getTech().getDbUnitsPerMicron()
    layer = "Metal3" if pad_access and not horizontal else config["PDN_VERTICAL_LAYER"]
    width = float(config["PDN_VWIDTH"])
    rect = (100-2*width, 50-width/2, 100, 50+width/2) if horizontal else (50-width/2, 100-2*width, 50+width/2, 100)
    if pad_access:
        rect = (0, -2*width, 100, -width)
    # A landing drawn on two layers runs from the pad's supply band into the core; the
    # band is drawn on every upper layer and is joined to the landing inside the pad.
    more = "" if not landing else "".join(
        f" LAYER {name} ; RECT {box} ;" for name, box in (
            ("Metal2", f"40 {-2*width} {40+width} 62.5"), ("Metal3", f"40 {-2*width} {40+width} 65.5"),
            ("Metal3", "0 40 100 65.5"), ("Metal4", "0 40 100 65.5"), ("Metal5", "0 40 100 65.5"),
            ("TopMetal1", "0 41.5 100 64"), ("TopMetal2", "0 41.5 100 64")))
    lef = ["VERSION 5.8 ;", 'BUSBITCHARS "[]" ; DIVIDERCHAR "/" ;',
           f"MACRO supply_cell CLASS {'PAD' if pad_access else 'BLOCK'} ; ORIGIN 0 0 ; SIZE 100 BY 100 ;",
           f"PIN VP DIRECTION INOUT ; USE POWER ; PORT LAYER {layer} ; RECT {' '.join(map(str, rect))} ;{more} END END VP", "OBS"]
    level = db.getTech().findLayer(layer).getRoutingLevel()
    for lower in db.getTech().getLayers():
        if not landing and 0 < lower.getRoutingLevel() < level:
            lef.append(f"LAYER {lower.getName()} ; RECT 0 0 100 100 ;")
    lef.append("END END supply_cell END LIBRARY")
    macro = tmp_path / "supply.lef"
    macro.write_text("\n".join(lef) + "\n")
    odb.read_lef(db, str(macro))
    block = odb.dbBlock.create(odb.dbChip.create(db, db.getTech()), "supply_top")
    block.setDefUnits(units)
    block.setDieArea(odb.Rect(0, 0, 1000*units, 1000*units))
    block.setCoreArea(odb.Rect(200*units, 200*units, 800*units, 800*units))
    inst = odb.dbInst.create(block, db.findMaster("supply_cell"), "supply_load")
    inst.setLocation(300*units, (800 if pad_access else 400)*units)
    inst.setPlacementStatus("FIRM")
    for name, kind in (("SUPPLY", "POWER"), ("RETURN", "GROUND")):
        net = odb.dbNet.create(block, name)
        net.setSigType(kind)
        net.setSpecial()
        if name == "SUPPLY" and not bind_later:
            inst.findITerm("VP").connect(net)
    source = tmp_path / "input.odb"
    odb.write_db(db, str(source))
    intent = {"rails": {"SUPPLY": "POWER", "RETURN": "GROUND"}, "core_instances": [] if pad_access else ["supply_load"], "pads": []}
    recipe = tmp_path / "pdn.tcl"
    prefix = ("add_global_connection -net SUPPLY -inst_pattern {^supply_load$} -pin_pattern {^VP$} -power\n"
              "global_connect") if bind_later else ""
    pdn.prepare_recipe(source, config, intent, prefix, recipe)
    script = tmp_path / "run.tcl"
    script.write_text(f"read_db {{{source}}}\n" + recipe.read_text() + "\npdngen\ncheck_power_grid -net SUPPLY\ncheck_power_grid -net RETURN\n"
                      + f"write_db {{{tmp_path / 'pdn.odb'}}}\n")
    ran = subprocess.run([tool, "-no_splash", "-no_init", "-exit", "-threads", "1", str(script)], capture_output=True, text=True)
    (tmp_path / "native.log").write_text(ran.stdout + ran.stderr)
    assert ran.returncode == 0, ran.stdout + ran.stderr
    for name in ("SUPPLY", "RETURN"):
        assert f"All shapes on net {name} are connected." in ran.stdout
    assert misaligned_cuts(odb, tmp_path / "pdn.odb") == []


@pytest.mark.parametrize("upper_covers", [True, False])
def test_a_supply_via_inside_a_pad_pin_is_not_drawn_twice(tmp_path, upper_covers):
    """The pad already joins its own pin's metals; its LEF does not show the cuts."""
    odb = pytest.importorskip("odb")
    lef = tmp_path / "pad.lef"
    lef.write_text(f"""VERSION 5.8 ;
UNITS DATABASE MICRONS 1000 ; END UNITS
LAYER lower TYPE ROUTING ; DIRECTION HORIZONTAL ; PITCH 1 ; WIDTH 1 ; END lower
LAYER cut TYPE CUT ; END cut
LAYER upper TYPE ROUTING ; DIRECTION VERTICAL ; PITCH 1 ; WIDTH 1 ; END upper
VIA join DEFAULT LAYER lower ; RECT -1 -1 1 1 ; LAYER cut ; RECT -.5 -.5 .5 .5 ; LAYER upper ; RECT -1 -1 1 1 ; END join
MACRO bond CLASS PAD ; ORIGIN 0 0 ; SIZE 20 BY 20 ;
PIN VP DIRECTION INOUT ; USE POWER ; PORT LAYER lower ; RECT 0 0 20 20 ;
LAYER upper ; RECT 0 0 {20 if upper_covers else 4} 20 ; END END VP
END bond
END LIBRARY
""")
    db = odb.dbDatabase.create()
    odb.read_lef(db, str(lef))
    block = odb.dbBlock.create(odb.dbChip.create(db, db.getTech()), "pad_top")
    inst = odb.dbInst.create(block, db.findMaster("bond"), "pad_supply")
    inst.setPlacementStatus("FIRM")
    net = odb.dbNet.create(block, "SUPPLY")
    net.setSigType("POWER")
    inst.findITerm("VP").connect(net)
    wire = odb.dbSWire.create(net, "ROUTED")
    for x in (10000, 40000):  # inside the pad, and out in the core
        odb.dbSBox.create(wire, db.getTech().findVia("join"), x, 10000, "STRIPE")
    assert pdn.drop_vias_inside_pads(block, {"SUPPLY": "POWER"}) == upper_covers
    assert sorted(shape.getViaXY()[0] for shape in wire.getWires()) == ([40000] if upper_covers else [10000, 40000])


@pytest.mark.parametrize("bound", [False, True])
@pytest.mark.parametrize("power,ground,expected", [
    (["M2"], ["M3"], ["M2", "M3"]),
    (["M2", "M3"], [], ["M3"]),
    (["M2"], ["M2"], ["M2"]),
])
def test_pad_recipe_selects_top_layer_per_terminal(tmp_path, monkeypatch, bound, power, ground, expected):
    from unittest.mock import Mock

    layers = {f"M{i}": Mock(getRoutingLevel=lambda i=i: i, getName=lambda i=i: f"M{i}",
                           getDirection=lambda i=i: "V" if i % 2 == 0 else "H")
              for i in range(1, 6)}
    db = Mock()
    db.getTech().findLayer.side_effect = layers.get
    db.getTech().getLayers.return_value = list(layers.values())
    block = db.getChip().getBlock.return_value
    block.getDbUnitsPerMicron.return_value = 1000
    block.getCoreArea.return_value = Mock(xMin=lambda: 0, yMin=lambda: 0, xMax=lambda: 100, yMax=lambda: 100)
    pad = Mock(getName=lambda: "pad")
    pad.getMaster().isPad.return_value = True
    block.getInsts.return_value = [pad]
    block.findInst.return_value = pad

    def terminal(kind, x, levels):
        rect = Mock(xMin=lambda: x, xMax=lambda: x+10, yMin=lambda: -10, yMax=lambda: 10)
        net = Mock(getName=lambda: kind[0]) if bound else None
        term = Mock(getNet=lambda: net, getGeometries=lambda: [(layers[level], rect) for level in levels])
        term.getMTerm().getSigType.return_value = kind
        return term

    # Global connections can bind the rails after recipe generation.
    terms = [terminal("POWER", 10, power), terminal("SIGNAL", 30, ["M1"]),
             terminal("GROUND", 100, ["M1"])]
    if ground:
        terms.append(terminal("GROUND", 50, ground))
    pad.getITerms.return_value = terms
    odb = Mock()
    odb.dbDatabase.create.return_value = db
    monkeypatch.setitem(sys.modules, "odb", odb)
    config = dict.fromkeys(["PDN_"+axis+key for axis in "VH" for key in ("WIDTH", "PITCH", "OFFSET", "SPACING")], 1)
    config.update(PDN_VERTICAL_LAYER="M4", PDN_HORIZONTAL_LAYER="M5", PDN_CORE_RING_VWIDTH=1, PDN_CORE_RING_HWIDTH=1)
    recipe = tmp_path / "pdn.tcl"
    pdn.prepare_recipe("input.odb", config, {"rails": {"P": "POWER", "G": "GROUND"},
                                            "core_instances": [], "pads": []}, "", recipe)
    prefix = "add_pdn_connect -grid a18_pad_access -layers "
    assert [line for line in recipe.read_text().splitlines() if line.startswith(prefix)] == [
        f"{prefix}{{{layer} M4}}" for layer in expected]
    assert "-instances {pad} -grid_over_pg_pins" in recipe.read_text()
