"""A documented chip top with its own port table publishes only its own ports.

The documents of a reused core stay among the chip's inputs. Its interface table describes the core
inside the chip, so ports that end inside the chip top must not become chip ports."""
import json
from pathlib import Path

import pytest

import phase1_doc_one_shot_runner as phase1
from flow_native_adapters import _PROJECT_CHIP_L9, declared_async_input_ports
from phase1_port_extract import TIMING_CLASS_INPUT, annotate_timing_ports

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
CORE_TIMING = CORE_DOC + """
### Local timing

| Port | Direction | Timing class |
|---|---|---|
| `link_i` | input | {timing} |
"""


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


@pytest.mark.parametrize("source", ["input/rtl/top.sv", "input/design_src/unit.sv"])
def test_rtl_top_cannot_be_masked_by_a_documented_wrapper(tmp_path, source):
    rtl = tmp_path / source
    rtl.parent.mkdir(parents=True)
    rtl.write_text("/*\nmodule chip_top(input clk_i); endmodule\n*/\n" + CORE_RTL)
    core = CORE_TIMING.format(timing="synchronous to `clk_i`")
    top, ports = interface(tmp_path, chip=CHIP_DOC, core=core)
    assert top == "widget"
    l1 = json.loads((tmp_path / "phase1/generated_docs/L1_DATASHEET.json").read_text())
    assert "key_i" in {p["name"] for p in l1["pin_table"]}
    assert ports["key_i"]["width"] == 8
    assert ports["key_i"]["declared_by_staged_top"] is True
    assert ports["link_i"]["timing_class"] == "synchronous"
    assert ports["link_i"]["timing_class_clock"] == "clk_i"
    assert ports["link_i"]["timing_class_sources"] == [
        {"file": "input/docs/core.md", "line": len(core.splitlines())}]


def test_ambiguous_staged_roots_leave_the_documented_top_in_charge(tmp_path):
    rtl = tmp_path / "input/design_src"
    rtl.mkdir(parents=True)
    (rtl / "unit.sv").write_text(CORE_RTL + "module other(input clk_i); endmodule\n")
    top, ports = interface(tmp_path, chip=CHIP_DOC, core=CORE_DOC)
    assert top == "chip_top"
    assert set(ports) == set(Netlist.ports)


@pytest.mark.parametrize("combined", [False, True])
@pytest.mark.parametrize("chip_class,child_class", [
    ("asynchronous", "unused"), ("unused", "asynchronous"), ("", "asynchronous"),
    ("asynchronous", "asynchronous"),
])
def test_same_named_child_input_cannot_classify_the_chip(
        tmp_path, combined, chip_class, child_class):
    chip = CHIP_DOC.replace("asynchronous", chip_class)
    core = CORE_TIMING.format(timing=child_class)
    docs = {"both": core + "\n" + chip} if combined else {"core": core, "chip": chip}
    top, ports = interface(tmp_path, **docs)
    assert top == "chip_top"
    declared = declared_async_input_ports(tmp_path, Netlist, chip_l9=_PROJECT_CHIP_L9)
    assert declared["problem"] is None
    assert set(declared["ports"]) == ({"link_i"} if chip_class == "asynchronous" else set())
    assert ("link_i" in declared["undeclared"]) == (not chip_class)
    # The carrythrough pass reads the original files again without extracted text.
    refreshed = {"top_module": top, "top_ports": [{"name": "link_i", "direction": "input"}]}
    annotate_timing_ports(tmp_path, refreshed)
    for port in (ports["link_i"], refreshed["top_ports"][0]):
        assert port.get("timing_class") == (chip_class or None)
        if chip_class:
            source = "both" if combined else "chip"
            line = next(i for i, row in enumerate(docs[source].splitlines(), 1)
                        if "Link from another board" in row)
            assert port["timing_class_sources"] == [{"file": f"input/docs/{source}.md", "line": line}]


def test_child_quote_cannot_fill_an_unclassified_chip_input(tmp_path):
    core = CORE_TIMING.format(timing="asynchronous")
    answer = tmp_path / TIMING_CLASS_INPUT
    answer.parent.mkdir()
    answer.write_text(json.dumps({"ports": [{
        "name": "link_i", "timing_class": "asynchronous",
        "basis": [{"file": "input/docs/core.md", "line": len(core.splitlines()),
                   "quote": core.splitlines()[-1]}],
    }]}))
    _, ports = interface(tmp_path, chip=CHIP_DOC.replace("asynchronous", ""), core=core)
    assert "timing_class" not in ports["link_i"]
    body = json.loads((tmp_path / "phase1/generated_docs/L9_INTEGRATION_SPEC.json").read_text())
    assert body["timing_class_authoring"]["refused"][0]["port"] == "link_i"


def test_child_section_does_not_hide_an_invalid_clock_binding(tmp_path):
    core = CORE_DOC + """
| Instance | Clock port | Top clock pin |
|---|---|---|
| lane_a | clk_i | missing_i |
"""
    with pytest.raises(ValueError, match="undeclared top input"):
        interface(tmp_path, chip=CHIP_DOC, core=core)


def test_child_timing_cannot_clear_a_chip_interface_mismatch(tmp_path):
    chip = CHIP_DOC.replace("state_o` | 4", "state_o` | 1")
    interface(tmp_path, chip=chip, core=CORE_TIMING.format(timing="unused"))
    declared = declared_async_input_ports(tmp_path, Netlist, chip_l9=_PROJECT_CHIP_L9)
    assert declared["problem"] == "incomplete chip top port list"
    assert declared["explicit_async"] == {"link_i"}


@pytest.mark.parametrize("source", ["input/rtl/top.sv", "input/design_src/unit.sv", "rtl/top.sv"])
def test_helper_before_wrapper_uses_unique_hierarchy_root_for_l1_l9_cdc(tmp_path, source):
    rtl = tmp_path / source
    rtl.parent.mkdir(parents=True)
    # Filename and file order do not decide the top. The wrapper has an
    # ordinary inline instance of the helper; its interface is not the chip's.
    rtl.write_text(CORE_RTL + """module chip_top(input clk_i, rst_ni, link_i, output [3:0] state_o);
      widget u(.clk_i(clk_i), .rst_ni(rst_ni), .link_i(link_i), .key_i(8'b0), .state_o(state_o));
    endmodule
    """)
    expected_strategy = ("staged_rtl_structural_top" if "design_src" in source else "rtl_filesystem_scan")
    assert phase1._rtl_input_top(tmp_path) == ("chip_top", expected_strategy)
    core = CORE_TIMING.format(timing="unused")
    top, ports = interface(tmp_path, core=core, chip=CHIP_DOC)
    assert top == "chip_top"
    assert set(ports) == set(Netlist.ports)
    l1 = json.loads((tmp_path / "phase1/generated_docs/L1_DATASHEET.json").read_text())
    assert "key_i" not in {p["name"] for p in l1["pin_table"]}
    expected_line = next(i for i, row in enumerate(CHIP_DOC.splitlines(), 1)
                         if "Link from another board" in row)
    assert ports["link_i"]["timing_class"] == "asynchronous"
    assert ports["link_i"]["timing_class_sources"] == [{"file": "input/docs/chip.md", "line": expected_line}]
    declared = declared_async_input_ports(tmp_path, Netlist, chip_l9=_PROJECT_CHIP_L9)
    assert declared["problem"] is None and set(declared["ports"]) == {"link_i"}


def test_filename_top_with_two_independent_rtl_roots_defers_to_explicit_document(tmp_path):
    rtl = tmp_path / "input/rtl/top.sv"
    rtl.parent.mkdir(parents=True)
    rtl.write_text(CORE_RTL + """module chip_top(input clk_i, rst_ni, link_i, output [3:0] state_o);
    endmodule
    """)
    assert phase1._rtl_input_top(tmp_path) == (None, None)
    top, ports = interface(tmp_path, core=CORE_TIMING.format(timing="unused"), chip=CHIP_DOC)
    assert top == "chip_top" and ports["link_i"]["timing_class"] == "asynchronous"
    body = json.loads((tmp_path / "phase1/generated_docs/L9_INTEGRATION_SPEC.json").read_text())
    assert body["top_module_extraction_strategy"] == "doc_module_decl_or_heading"


@pytest.mark.parametrize("mode", ["legacy-file-alias", "legacy-root-alias", "input-ancestor-alias"])
def test_rtl_top_scan_refuses_redirected_sources(tmp_path, mode):
    project = tmp_path / "project"
    project.mkdir()
    if mode == "legacy-file-alias":
        root = project / "rtl"
        target = root / "golden" / "reference.v"
        target.parent.mkdir(parents=True)
        alias = root / "neutral.v"
    else:
        target = tmp_path / "external" / "rtl" / "neutral.v"
        target.parent.mkdir(parents=True)
        alias = project / ("rtl" if mode == "legacy-root-alias" else "input")
    target.write_text("module unrelated(input x); endmodule\n")
    alias.symlink_to(target if mode == "legacy-file-alias" else
                     target.parent if mode == "legacy-root-alias" else target.parent.parent)
    assert phase1._rtl_input_top(project) == (None, None)
    if mode == "legacy-file-alias":
        (root / "real.sv").write_text("module real_top(input x); endmodule\n")
        assert phase1._rtl_input_top(project) == ("real_top", "rtl_filesystem_scan")
