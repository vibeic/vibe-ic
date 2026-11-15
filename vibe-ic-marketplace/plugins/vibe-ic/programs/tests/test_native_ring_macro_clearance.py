"""A pad-facing supply ring must retain continuity past nearby macro bodies."""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

import analog_macro_top_pdn as pdn


def test_native_unbanded_ring_keeps_all_declared_supplies_connected(tmp_path):
    odb = pytest.importorskip("odb")
    from librelane.config import Config
    from librelane.steps import Step

    pdk_root = os.environ.get("PDK_ROOT")
    assert pdk_root and (Path(pdk_root) / "ihp-sg13g2").is_dir()
    tool = shutil.which("openroad")
    assert tool
    settings = tmp_path / "config.json"
    settings.write_text(json.dumps({"meta": {"version": 2, "step": "OpenROAD.GeneratePDN"},
                                    "DESIGN_NAME": "ring_top", "PDK": "ihp-sg13g2"}))
    _, step = Step.factory.from_step_config(str(settings))
    config, _ = Config.load(str(settings), step.get_all_config_variables(),
                            design_dir=str(tmp_path), pdk_root=pdk_root)
    config = json.loads(config.dumps())
    for axis in ("V", "H"):
        config["PDN_CORE_RING_" + axis + "WIDTH"] = 5
        config["PDN_CORE_RING_" + axis + "SPACING"] = 2
        config["PDN_CORE_RING_" + axis + "OFFSET"] = 4.5
    db = odb.dbDatabase.create()
    odb.read_lef(db, str(next(iter(config["TECH_LEFS"].values()))))
    units = db.getTech().getDbUnitsPerMicron()
    vertical = config["PDN_VERTICAL_LAYER"]
    width = float(config["PDN_VWIDTH"])
    rect = (284-width/2, 100-2*width, 284+width/2, 100)
    lef = ["VERSION 5.8 ;", 'BUSBITCHARS "[]" ; DIVIDERCHAR "/" ;',
           "MACRO row_load CLASS BLOCK ; ORIGIN 0 0 ; SIZE 568 BY 100 ;",
           f"PIN VP DIRECTION INOUT ; USE POWER ; PORT LAYER {vertical} ; RECT {' '.join(map(str, rect))} ; END END VP",
           "OBS"]
    for layer in db.getTech().getLayers():
        if 0 < layer.getRoutingLevel() < db.getTech().findLayer(vertical).getRoutingLevel():
            lef.append(f"LAYER {layer.getName()} ; RECT 0 0 568 100 ;")
    lef += [f"LAYER {vertical} ; RECT 0 0 568 {100-2*width} ;", "END END row_load",
            "MACRO terminal_cell CLASS PAD ; ORIGIN 0 0 ; SIZE 20 BY 20 ;",
            "PIN TERMINAL DIRECTION INOUT ; USE SIGNAL ; PORT LAYER Metal2 ; RECT 0 0 20 20 ; END END TERMINAL",
            "END terminal_cell END LIBRARY"]
    library = tmp_path / "cells.lef"
    library.write_text("\n".join(lef) + "\n")
    odb.read_lef(db, str(library))
    block = odb.dbBlock.create(odb.dbChip.create(db, db.getTech()), "ring_top")
    block.setDefUnits(units)
    block.setDieArea(odb.Rect(0, 0, 1000*units, 1000*units))
    block.setCoreArea(odb.Rect(200*units, 200*units, 800*units, 800*units))
    nets = {}
    for name, kind in (("SUPPLY", "POWER"), ("RETURN", "GROUND")):
        net = odb.dbNet.create(block, name)
        net.setSigType(kind)
        net.setSpecial()
        nets[name] = net
    loads = []
    for index, y in enumerate((350, 600)):
        name = f"load_{index}"
        inst = odb.dbInst.create(block, db.findMaster("row_load"), name)
        inst.setLocation(216*units, y*units)
        inst.setPlacementStatus("FIRM")
        inst.findITerm("VP").connect(nets["SUPPLY"])
        loads.append(name)
    pads = []
    for side, x, y, rail in (("south", 400, 179, "SUPPLY"), ("north", 400, 801, "RETURN"),
                             ("west", 179, 500, "RETURN"), ("east", 801, 500, "SUPPLY")):
        name = "terminal_" + side
        inst = odb.dbInst.create(block, db.findMaster("terminal_cell"), name)
        inst.setLocation(x*units, y*units)
        inst.setPlacementStatus("FIRM")
        inst.findITerm("TERMINAL").connect(nets[rail])
        pads.append({"name": name, "terminal": "TERMINAL", "port": rail, "side": side})
    source = tmp_path / "input.odb"
    odb.write_db(db, str(source))
    intent = {"rails": {"SUPPLY": "POWER", "RETURN": "GROUND"}, "core_instances": loads, "pads": pads}
    recipe = tmp_path / "pdn.tcl"
    pdn.prepare_recipe(source, config, intent, "", recipe)
    script = tmp_path / "run.tcl"
    script.write_text(f"read_db {{{source}}}\n" + recipe.read_text()
                      + "\npdngen\ncheck_power_grid -net SUPPLY\ncheck_power_grid -net RETURN\n")
    ran = subprocess.run([tool, "-no_splash", "-no_init", "-exit", "-threads", "1", str(script)],
                          capture_output=True, text=True)
    (tmp_path / "native.log").write_text(ran.stdout + ran.stderr)
    assert ran.returncode == 0, ran.stdout + ran.stderr
    for rail in nets:
        assert f"All shapes on net {rail} are connected." in ran.stdout
