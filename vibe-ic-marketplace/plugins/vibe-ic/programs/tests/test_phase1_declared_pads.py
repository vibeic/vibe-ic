"""Source columns may supply pad facts; declarations own logical ports."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from phase1_doc_one_shot_runner import _explicit_pad_rows, gen_l1_datasheet, gen_l9_integration_spec

LOGIC = """# Aurora peripheral

## Top-level RTL interface

```verilog
module aurora(input wire [7:0] payload, input wire reset_n, output wire ready);
endmodule
```
"""
TABLE = """
## Analog pads

| Pad | Direction | Type | Voltage class | Width | Reset state | Description |
| --- | --- | --- | --- | --- | --- | --- |
"""


def produce(tmp_path, text):
    docs = tmp_path / "input/docs"
    docs.mkdir(parents=True)
    (docs / "spec.md").write_text(text)
    inp = {"spec.md": text}
    l1 = json.loads(gen_l1_datasheet(tmp_path, inp).path.read_text())
    l9 = json.loads(gen_l9_integration_spec(tmp_path, inp, {}).path.read_text())
    return l1, {row["name"]: row for row in l9["top_ports"]}


@pytest.mark.parametrize("text", [
    "Pad VREF should be used as input.",
    "Pad NC is not bonded.",
    "The return pad resets to high.",
    "The selected package is a 24-lead QFN with a 4 × 4 mm body.",
    "The selected package is a 32-lead QFN with a 5 × 5 mm body.",
    "Do not use 28 die pads.",
    "Pins look like: input VREF, output READY.",
    "The VREF pad must never be an input.",
    "A 2-cycle reset controls the sample pad.",
    "An alternate package has 14 pins.",
])
def test_prose_does_not_supply_pad_facts(text):
    assert list(_explicit_pad_rows({"spec.md": "# Package notes\n\n" + text})) == []


@pytest.mark.parametrize(("row", "missing"), [
    ("| NC | input | analog | 1.8 V | 1 | hi-z | test |", None),
    ("| VREF | input (NC) | analog | 1.8 V | 1 | hi-z | test |", None),
    ("| VREF | input | NC | 1.8 V | 1 | hi-z | test |", None),
    ("| VREF | input | reserved | 1.8 V | 1 | hi-z | test |", None),
    ("| VREF | unused | analog | 1.8 V | 1 | hi-z | test |", None),
    ("| VREF | must be input | analog | 1.8 V | 1 | hi-z | test |", None),
    ("| VREF | input | analog | 2 cycles | 1 | hi-z | test |", "voltage_class"),
    ("| VREF | input | analog | 1.8 V | 2 cycles | hi-z | test |", "width"),
    ("| VREF | input | analog | 1.8 V | 1 | not high | test |", "reset_state"),
    ("| VREF | input | 1.8 V analog | 1.8 V | 1 | hi-z | test |", None),
])
def test_closed_pad_columns(row, missing):
    claims = list(_explicit_pad_rows({"spec.md": TABLE + row}))
    if missing:
        assert len(claims) == 1
        assert missing not in claims[0]
    else:
        assert claims == []


def test_partial_pad_table_preserves_hdl(tmp_path):
    l1, ports = produce(tmp_path, LOGIC + TABLE
                        + "| VREF | input | analog | 1.8 V | 1 | hi-z | Reference |\n"
                        + "| TST_NC | input (NC) | analog | 1.8 V | 1 | hi-z | Factory test |\n")
    pins = {row["name"].lower(): row for row in l1["pin_table"]}
    assert {"payload", "reset_n", "ready", "vref"} <= pins.keys()
    assert {"payload", "reset_n", "ready", "vref"} <= ports.keys()
    assert "tst_nc" not in pins and "tst_nc" not in ports
    assert ports["payload"]["width"] == 8
    assert ports["ready"]["direction"] == "output"
    assert pins["vref"]["voltage_class"] == ports["vref"]["voltage_class"] == "1.8 V"


def test_hdl_direction_and_width_are_authoritative(tmp_path):
    l1, ports = produce(tmp_path, LOGIC + TABLE
                        + "| ready | input | digital | 1.8 V | 1 | hi-z | External ready pad |\n"
                        + "| payload | input | digital | 1.8 V | 1 | hi-z | External payload pad |\n")
    assert ports["payload"]["width"] == 8
    assert ports["ready"]["direction"] == "output"
    assert {item["pad"] for item in l1["pad_table_conflicts"]} == {"payload", "ready"}


def test_conflicting_pads_report_both_rows(tmp_path):
    l1, ports = produce(tmp_path, LOGIC + TABLE
                        + "| VREF | input | analog | 1.8 V | 1 | hi-z | Reference |\n"
                        + "| VREF | output | analog | 1.8 V | 1 | hi-z | Reference |\n")
    assert {row["mode"] for row in l1["pad_table_conflicts"][0]["rows"]} == {"input", "output"}


def test_description_is_carried_as_text(tmp_path):
    description = "The reference must not drive the other pad during reset."
    l1, _ = produce(tmp_path, LOGIC + TABLE
                    + f"| VREF | input | analog | 1.8 V | 1 | hi-z | {description} |")
    assert next(row for row in l1["pin_table"] if row["name"] == "VREF")["pad_description"] == description


def test_pad_description_does_not_supply_reset_domain(tmp_path):
    table = """
| Pad | Direction | Voltage class | Description |
| --- | --- | --- | --- |
| POR_N | input | 1.8 V | Asynchronous active-low reset |
"""
    _, ports = produce(tmp_path, LOGIC + table)
    assert "por_n" in ports
    l9 = json.loads((tmp_path / "phase1/generated_docs/L9_INTEGRATION_SPEC.json").read_text())
    assert "por_n" not in {row["name"] for row in l9.get("reset_domains", [])}


def test_pad_width_cannot_replace_unresolved_hdl_range(tmp_path):
    logic = LOGIC.replace("output wire ready", "output wire [BUS_WIDTH-1:0] echo")
    l1, ports = produce(tmp_path, logic + TABLE
                        + "| echo | input | digital | 1.8 V | 5 | low | Diagnostic |")
    assert ports["echo"]["direction"] == "output"
    assert ports["echo"]["width"] == 0
    assert ports["echo"]["width_symbolic"] == "[BUS_WIDTH-1:0]"
    assert any(row["pad"] == "echo" for row in l1["pad_table_conflicts"])


def test_unmatched_markdown_quotes_do_not_create_pad():
    text = TABLE + "| `ECHO | output` | digital | 1.8 V | `3 | high` | Test |"
    assert list(_explicit_pad_rows({"spec.md": text})) == []


def test_pad_typed_cells_require_complete_code_spans(tmp_path):
    table = """
| Pad | Direction | Width | Reset | Function |
| --- | --- | --- | --- | --- |
| `ECHO | output` | `3 | high` | Test |
| ` POR_N ` | ` input ` | **3** | `low` | Asynchronous active-low reset |
"""
    _, ports = produce(tmp_path, LOGIC + table)
    assert "echo" not in ports
    assert ports["por_n"]["reset_state"] == "low"
    assert ports["por_n"].get("width") != 3
    l9 = json.loads((tmp_path / "phase1/generated_docs/L9_INTEGRATION_SPEC.json").read_text())
    assert "por_n" not in {row["name"] for row in l9.get("reset_domains", [])}


def test_post_emit_does_not_derive_reset_polarity_from_new_pad_name(tmp_path):
    from phase1_doc_one_shot_runner import _post_emit_mirror_clock_resets_to_l9_v1_6_311

    table = """
| Pad | Direction | Reset state | Function |
| --- | --- | --- | --- |
| RST_N | input | Hi-Z | Asynchronous reset, active low |
"""
    _, ports = produce(tmp_path, "# Peripheral\n" + table)
    assert ports["rst_n"]["reset_state"].lower() == "hi-z"
    _post_emit_mirror_clock_resets_to_l9_v1_6_311(tmp_path)
    l9 = json.loads((tmp_path / "phase1/generated_docs/L9_INTEGRATION_SPEC.json").read_text())
    assert "rst_n" not in {row["name"] for row in l9.get("resets", [])}


@pytest.mark.parametrize("name", ["_X_", "*X*", "__X__", "~X~", "X_Y", "X__Y__Z", "`DATA[3:0]`"])
def test_pad_name_uses_identifier_grammar(name):
    text = TABLE + f"| {name} | output | digital | 1.8 V | 3 | high | Test |"
    rows = list(_explicit_pad_rows({"spec.md": text}))
    assert [row["name"] for row in rows] == ([name] if name in {"X_Y", "X__Y__Z"} else [])


@pytest.mark.parametrize(("width", "expected"), [
    (9999, 9999),
    (10000, 10000),
    pytest.param("0001", None, id="leading-zeros"),
    pytest.param("1" * 5000, None, id="unconvertible-width"),
])
def test_positive_pad_width_has_no_digit_cutoff(width, expected):
    text = TABLE + f"| WIDE | output | digital | 1.8 V | {width} | | Test |"
    pad, = _explicit_pad_rows({"spec.md": text})
    assert pad.get("width") == expected
    assert f"| {width} |" in pad["quote"]


def test_range_suffixed_pad_leaves_the_hdl_port_unchanged(tmp_path):
    logic = LOGIC.replace("input wire [7:0] payload", "output wire [3:0] DATA")
    l1, ports = produce(tmp_path, logic + TABLE
                        + "| DATA[3:0] | output | digital | 1.8 V | 4 | high | Data |")
    pin, = [pin for pin in l1["pin_table"] if pin["name"].lower().startswith("data")]
    assert pin["name"].lower() == "data"
    assert pin["width"] == 4
    assert set(ports) & {"data", "data[3:0]"} == {"data"}
    assert ports["data"]["width"] == 4
    assert "pad_type" not in pin
    assert "pad_type" not in ports["data"]
