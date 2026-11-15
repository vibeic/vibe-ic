"""Signal terminals on supply nets retain the native connectivity verdict."""
import shutil
import subprocess

import pytest

import analog_macro_top_pdn as pdn


@pytest.mark.parametrize("peer, routed", [(False, True), (False, False), (True, False)])
def test_signal_supply_port_uses_native_connectivity(tmp_path, peer, routed):
    odb = pytest.importorskip("odb")
    source = tmp_path / "pad.lef"
    lef = """VERSION 5.8 ;
BUSBITCHARS "[]" ; DIVIDERCHAR "/" ;
UNITS DATABASE MICRONS 1000 ; END UNITS
LAYER M1
 TYPE ROUTING ; DIRECTION HORIZONTAL ; PITCH 2 ; WIDTH 1 ; MINWIDTH 1 ; SPACING 1 ;
 RESISTANCE RPERSQ 1 ; CAPACITANCE CPERSQDIST 0.01 ;
END M1
MACRO supply_port
 CLASS PAD ; ORIGIN 0 0 ; SIZE 10 BY 10 ;
 PIN BOND
  DIRECTION INOUT ; USE SIGNAL ; PORT LAYER M1 ; RECT 0 0 2 2 ; END
 END BOND
 PIN SENSE
  DIRECTION INOUT ; USE SIGNAL ; PORT LAYER M1 ; RECT 4 4 6 6 ; END
 END SENSE
"""
    if peer:
        lef += " PIN VP\n DIRECTION INOUT ; USE POWER ; PORT LAYER M1 ; RECT 8 0 10 2 ; END\n END VP\n"
    source.write_text(lef + "END supply_port\nEND LIBRARY\n")
    db = odb.dbDatabase.create()
    odb.read_lef(db, str(source))
    block = odb.dbBlock.create(odb.dbChip.create(db, db.getTech()), "supply_ports")
    block.setDefUnits(1000)
    block.setDieArea(odb.Rect(0, 0, 100000, 100000))
    block.setCoreArea(odb.Rect(5000, 5000, 95000, 95000))
    net = odb.dbNet.create(block, "renamed_supply")
    net.setSigType("POWER")
    net.setSpecial()
    inst = odb.dbInst.create(block, db.findMaster("supply_port"), "output_pad")
    inst.setLocation(10000, 10000)
    inst.setPlacementStatus("FIRM")
    for term in inst.getITerms():
        term.connect(net)
    layer = db.getTech().findLayer("M1")
    bterm = odb.dbBTerm.create(net, "renamed_supply")
    bterm.setSigType("POWER")
    bterm.setIoType("INOUT")
    bpin = odb.dbBPin.create(bterm)
    bpin.setPlacementStatus("FIRM")
    odb.dbBox.create(bpin, layer, 10000, 10000, 12000, 12000)
    wire = odb.dbSWire.create(net, "ROUTED")
    odb.dbSBox.create(wire, layer, 10000, 10000, 20000 if peer else 12000, 12000, "STRIPE")
    if routed:
        odb.dbSBox.create(wire, layer, 11000, 10000, 16000, 12000, "STRIPE")
        odb.dbSBox.create(wire, layer, 14000, 10000, 16000, 16000, "STRIPE")
    intent = {"rails": {"renamed_supply": "POWER"}, "pads": [
        {"name": "output_pad", "terminal": "BOND", "port": "renamed_supply", "side": "south"}]}
    pdn.connect_pad_ties(db, intent, {"PDN_VERTICAL_LAYER": "M1", "PDN_VWIDTH": 1})
    result = tmp_path / "final.odb"
    odb.write_db(db, str(result))
    openroad = shutil.which("openroad")
    assert openroad, "The EDA image must provide the native checker"
    if peer or routed:
        pdn.check(result, ["renamed_supply"], tmp_path, openroad)
    else:
        with pytest.raises(subprocess.CalledProcessError):
            pdn.check(result, ["renamed_supply"], tmp_path, openroad)
        assert "PSM-0069" in (tmp_path / "check-final-pdn.log").read_text()
