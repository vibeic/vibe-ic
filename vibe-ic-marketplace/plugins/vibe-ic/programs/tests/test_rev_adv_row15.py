"""Independent review (row 15): the functional scan-enable tie cannot be vacuous or malformed."""
import json
import shutil

import pytest

from flow_native_adapters import Commands
from flow_native_verification import eqy
from test_l20_scan_implementation_decision import DECISION, DENIAL, _project


@pytest.mark.parametrize("values", [{}, {"scan_enable": 0}, {"SCAN_EN": 0}, {"scan_en": True}, {"scan_en": "0"},
                                    {"scan_en": 2}, [0]])
def test_a_missing_misnamed_or_non_binary_functional_level_is_refused(tmp_path, values):
    bad = {"dft": {**DECISION["dft"], "test_mode": {"reset": {"signal": "rst", "shift_value": 0},
                                                    "functional_values": values}}}
    found = _project(tmp_path, "## Production test\n\n" + DENIAL, decision=bad)
    assert not found["scan_chains"] and "functional level of the scan enable" in found["scan_decision_refused"]
    assert "functional_values" not in (found.get("test_mode") or {})


def _chip(tmp_path, enable_name, declared, gate_logic):
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L20_DFT_SCAN_TOPOLOGY.json").write_text(json.dumps({"fields": {
        "scan_chains": [{"scan_enable": enable_name, "scan_in": "serial", "scan_out": "serial_out"}],
        "test_mode": {"functional_values": {enable_name: declared}}}}))
    preparation = tmp_path / "work/flow/chip/preparation.json"
    preparation.parent.mkdir(parents=True)
    preparation.write_text(json.dumps({"pads": {
        "pe": {"port": "shift", "core_pin": "Y"}, "pi": {"port": "serial", "core_pin": "Y"},
        "po": {"port": "serial_out", "core_pin": "A"}}}))
    gold, gate, liberty, pads = [tmp_path / name for name in ("gold.v", "gate.v", "cells.lib", "pads.v")]
    pads.write_text("(* blackbox *) module INPAD(input PAD,output Y);endmodule\n"
                    "(* blackbox *) module OUTPAD(input A,output PAD);endmodule\n")
    wrapper = ("module unit(input a,shift,serial,output y,serial_out);wire ia,ie,ii,iy;\n"
               "INPAD pa(.PAD(a),.Y(ia)); OUTPAD py(.A(iy),.PAD(y));\n")
    gold.write_text(wrapper + "INPAD pe(.PAD(shift),.Y()); INPAD pi(.PAD(serial),.Y());\n"
                    "OUTPAD po(.A(),.PAD(serial_out));assign iy=ia;endmodule\n")
    gate.write_text(wrapper + "INPAD pe(.PAD(shift),.Y(ie)); INPAD pi(.PAD(serial),.Y(ii));\n"
                    + f"OUTPAD po(.A(ia),.PAD(serial_out));assign iy={gate_logic};endmodule\n")
    liberty.write_text("library(neutral) {}\n")
    config = {"DESIGN_NAME": "unit", "VERILOG_FILES": [str(gold)], "DEFAULT_CORNER": "typical",
              "LIB": {"typical": [str(liberty)]}, "PAD_VERILOG_MODELS": [str(pads)]}
    return eqy(tmp_path, tmp_path, {}, Commands(tmp_path), state={"nl": str(gate)}, config=config)


def _proved(result):
    rows = {row["name"]: row["status"] for row in result.get("native_steps", [])}
    return rows.get("Yosys.EQY.Core") == "PASS" and result.get("metrics", {}).get("unproved_equivalence") == 0


def test_a_tie_on_a_terminal_that_does_not_exist_never_proves(tmp_path):
    if not shutil.which("eqy"):
        pytest.skip("Native EQY is required")
    assert not _proved(_chip(tmp_path, "shift_typo", 0, "ie?ii:ia"))


def test_the_enable_used_as_a_functional_qualifier_at_its_functional_level_is_compared(tmp_path):
    # Functional level 0, but the gate ANDs the output with the enable: at the tie the output is 0 != gold.
    if not shutil.which("eqy"):
        pytest.skip("Native EQY is required")
    assert not _proved(_chip(tmp_path, "shift", 0, "ie & ia"))


def test_a_shift_only_difference_is_out_of_scope_and_proves_at_the_functional_level(tmp_path):
    # Documents the scope: a difference only reachable with the enable at its shift level is not EQY's
    # (the row 13 flush / ATPG rows check the shift path).
    if not shutil.which("eqy"):
        pytest.skip("Native EQY is required")
    assert _proved(_chip(tmp_path, "shift", 0, "ie?~ii:ia"))
