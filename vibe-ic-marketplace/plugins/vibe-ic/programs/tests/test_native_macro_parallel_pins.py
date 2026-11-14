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


@pytest.mark.parametrize("horizontal,pad_access,bind_later",
                         [(False, False, False), (True, False, False), (False, True, False), (False, True, True),
                          (True, True, False), (True, True, True)],
                         ids=["False", "True", "pad_lower_bound", "pad_lower_prefix", "pad_same_bound", "pad_same_prefix"])
def test_native_supply_pin_reaches_the_core_grid(tmp_path, horizontal, pad_access, bind_later):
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
    lef = ["VERSION 5.8 ;", 'BUSBITCHARS "[]" ; DIVIDERCHAR "/" ;',
           f"MACRO supply_cell CLASS {'PAD' if pad_access else 'BLOCK'} ; ORIGIN 0 0 ; SIZE 100 BY 100 ;",
           f"PIN VP DIRECTION INOUT ; USE POWER ; PORT LAYER {layer} ; RECT {' '.join(map(str, rect))} ; END END VP", "OBS"]
    level = db.getTech().findLayer(layer).getRoutingLevel()
    for lower in db.getTech().getLayers():
        if 0 < lower.getRoutingLevel() < level:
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
    script.write_text(f"read_db {{{source}}}\n" + recipe.read_text() + "\npdngen\ncheck_power_grid -net SUPPLY\ncheck_power_grid -net RETURN\n")
    ran = subprocess.run([tool, "-no_splash", "-no_init", "-exit", "-threads", "1", str(script)], capture_output=True, text=True)
    (tmp_path / "native.log").write_text(ran.stdout + ran.stderr)
    assert ran.returncode == 0, ran.stdout + ran.stderr
    for name in ("SUPPLY", "RETURN"):
        assert f"All shapes on net {name} are connected." in ran.stdout
