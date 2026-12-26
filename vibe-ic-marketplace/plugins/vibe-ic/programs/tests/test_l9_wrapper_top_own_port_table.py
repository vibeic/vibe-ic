"""A documented chip top with its own port table publishes only its own ports.

The documents of a reused core stay among the chip's inputs. Its interface table describes the core
inside the chip, so ports that end inside the chip top must not become chip ports."""
import json
from pathlib import Path

import pytest

import phase1_doc_one_shot_runner as phase1
from flow_native_adapters import _PROJECT_CHIP_L9, declared_async_input_ports

CORE_RTL = """module widget (
  input  wire       clk_i,
  input  wire       rst_ni,
  input  wire       link_i,
  input  wire [7:0] key_i,
  output wire [3:0] state_o
);
endmodule
"""
CORE_DOC = """# Hardware Interfaces
The module **`widget`** has the following hardware interfaces defined
- Primary Clock: **`clk_i`**

| Port Name | Package::Struct | Type | Act | Width | Description |
|:---|:---|:---|:---|---:|:---|
| link | link_pkg::link | req_rsp | rsp | 1 | |

### Other Signals

Signal    | Direction | Type             | Description
----------|-----------|------------------|------------
`key_i`   | `input`   | `key_pkg::key_t` | Key from another unit
`state_o` | `output`  | `logic`          | Multi-bit state
"""
CHIP_DOC = """# External interface

`chip_top` is the single top module.

| Port | Width | Direction | Timing class | Description |
|---|---|---|---|---|
| `clk_i` | 1 | input | clock | Clock |
| `rst_ni` | 1 | input | reset | Reset |
| `link_i` | 1 | input | asynchronous | Link from another board |
| `state_o` | 4 | output | | State |
"""
CHIP_TOP_ONLY = "# External interface\n\n`chip_top` is the single top module.\n"


class Netlist:
    top = "chip_top"
    ports = {"clk_i": ("input", [2]), "rst_ni": ("input", [3]), "link_i": ("input", [4]),
             "state_o": ("output", [5, 6, 7, 8])}


def interface(root, **documents):
    documents = {name + ".md": text for name, text in documents.items()}
    (root / "input/docs").mkdir(parents=True)
    (root / "input/vendor_rtl").mkdir()
    (root / "input/vendor_rtl/widget.sv").write_text(CORE_RTL)
    (root / "reports").mkdir()
    (root / "reports/ic_class.json").write_text(json.dumps({"ic_class": "crypto_accelerator"}))
    for name, text in documents.items():
        (root / "input/docs" / name).write_text(text)
    phase1.gen_l1_datasheet(root, documents)
    body = json.loads(Path(phase1.gen_l9_integration_spec(root, documents, {}).path).read_text())
    return body["top_module"], {port["name"]: port for port in body["top_ports"]}


def test_chip_port_table_is_the_chip_interface(tmp_path):
    top, ports = interface(tmp_path, chip=CHIP_DOC, core=CORE_DOC)
    assert top == "chip_top"
    assert {name: port["width"] for name, port in ports.items()} == {
        "clk_i": 1, "rst_ni": 1, "link_i": 1, "state_o": 4}
    declared = declared_async_input_ports(tmp_path, Netlist, chip_l9=_PROJECT_CHIP_L9)
    assert declared["problem"] is None
    assert set(declared["ports"]) == {"link_i"}


def test_chip_without_its_own_port_table_keeps_the_core_interface(tmp_path):
    top, ports = interface(tmp_path, chip=CHIP_TOP_ONLY, core=CORE_DOC)
    assert top == "chip_top"
    assert {"key_i", "state_o"} <= ports.keys()


def test_core_documented_as_the_top_keeps_every_port(tmp_path):
    top, ports = interface(tmp_path, core=CORE_DOC)
    assert top == "widget"
    assert {"clk_i", "rst_ni", "link_i", "key_i", "state_o"} <= ports.keys()


def test_enclosed_declaration_cannot_retype_a_chip_port(tmp_path):
    chip = CHIP_DOC.replace("state_o` | 4", "state_o` | 1")
    top, ports = interface(tmp_path, chip=chip, core=CORE_DOC)
    assert top == "chip_top"
    assert ports["state_o"]["width"] == 1
    assert "rtl_declaration_evidence" not in ports["state_o"]
    assert "declared_by_staged_top" not in ports["state_o"]
    assert "key_i" not in ports


@pytest.mark.parametrize("combined", [False, True])
def test_unrelated_table_does_not_establish_chip_port_ownership(tmp_path, combined):
    neighbor = """# Peripheral interface

| Port | Width | Direction | Description |
|---|---|---|---|
| `busy_o` | 1 | output | Busy |
"""
    docs = {"chip": CHIP_TOP_ONLY + neighbor} if combined else {
        "chip": CHIP_TOP_ONLY, "neighbor": neighbor}
    top, ports = interface(tmp_path, core=CORE_DOC, **docs)
    assert top == "chip_top"
    assert "key_i" in ports


def test_chip_and_core_sections_in_one_document(tmp_path):
    top, ports = interface(tmp_path, combined=CHIP_DOC + "\n" + CORE_DOC)
    assert top == "chip_top"
    assert set(ports) == {"clk_i", "rst_ni", "link_i", "state_o"}


def test_sparse_chip_interface_excludes_enclosed_port_bullets(tmp_path):
    chip = CHIP_DOC.split("| `link_i`")[0]
    core = CORE_DOC + "\n- `secret_i`: input signal\n"
    top, ports = interface(tmp_path, chip=chip, core=core)
    assert top == "chip_top"
    assert set(ports) == {"clk_i", "rst_ni"}
