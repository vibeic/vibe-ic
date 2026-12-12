"""External pin declarations retain their Markdown section ownership."""

import pytest

import phase1_doc_one_shot_runner as runner


def pin_modes(text):
    return {pin["name"]: pin["mode"] for pin in
            runner._v455_interface_pins({"interface.md": text})}


@pytest.mark.parametrize("internal_heading", [
    "## Internal Signals", "## 3. Internal Signals",
    "## Implementation details", "## Internal registers"])
def test_internal_sections_do_not_declare_external_pins(internal_heading):
    text = ("## 2. I/O Signals\n\n"
            "- Input `request_i`.\n- Output `response_o`.\n"
            + internal_heading + "\n"
            "- `phase_reg` stores the controller state.\n"
            "  - `WAITING`\n  - `RUNNING`\n"
            "- `scratch_reg` holds an intermediate value.\n"
            "### Register interface signals\n- Input `private_bus`.\n")
    assert pin_modes(text) == {"request_i": "input", "response_o": "output"}


def test_internal_child_cannot_reopen_a_port_scope():
    text = ("# External Interface\n- Input `enable_i`.\n"
            "## Internal Signals\n- `phase_reg` holds the state.\n"
            "### Register interface signals\n- Input `private_bus`.\n"
            "## Output ports\n- Output `internal_alarm_o`.\n")
    assert pin_modes(text) == {"enable_i": "input", "internal_alarm_o": "output"}


@pytest.mark.parametrize("heading", [
    "Pin table:", "Signals:", "Interface:", "PIN NAME I/O DESCRIPTION"])
def test_plain_text_port_headings_still_declare_pins(heading):
    text = heading + "\n- Input `enable_i`.\n- Output `done_o`.\n"
    assert pin_modes(text) == {"enable_i": "input", "done_o": "output"}


def test_plain_text_heading_inside_internal_section_stays_internal():
    text = ("## Internal implementation\nInterface:\n"
            "- Input `private_bus`.\n")
    assert pin_modes(text) == {}


def test_analog_pin_lists_preserve_role_directions():
    text = ("# Analog pin interface\n"
            "- `sample_clk` clock.\n"
            "- `reference_bias` reference voltage.\n"
            "- Analog output `sense_o`.\n")
    assert pin_modes(text) == {
        "sample_clk": "input", "reference_bias": "inout", "sense_o": "output"}


@pytest.mark.parametrize("declaration", [
    "Reference pins HIGH/LOW", "Reference pins: HIGH/`LOW`",
    "Reference pins `HIGH`/LOW (DC)", "Reference pins: HIGH / LOW (DC)",
    "Reference pins HIGH/LOW for the converter", "Reference pins `HIGH/LOW`",
])
def test_declared_references_do_not_depend_on_markdown_or_notes(declaration):
    text = ("## External interface\n"
            f"- {declaration}; output `result`.\n"
            "- Reference pins input/output. See reference pins in docs/pins.txt.\n"
            "- Reference pins: I/O.\n"
            "- Output pins unrelated/word.\n"
            "## Internal signals\n- Reference pins LOCAL_P/LOCAL_N.\n")
    assert pin_modes(text) == {"HIGH": "inout", "LOW": "inout", "result": "output"}


def test_reference_list_preserves_the_alias_on_its_quoted_member():
    text = "## Analog pin interface\n- Reference pins: HIGH / `LOW_REF` (or `return_pin`).\n"
    pins = runner._v455_interface_pins({"interface.md": text})
    assert [(p["name"], p["aliases"]) for p in pins] == [
        ("HIGH", []), ("LOW_REF", ["return_pin"])]


def test_reference_description_does_not_declare_block_pins():
    text = ("## External interface\n"
            "- Reference pins: `REF_P`/`REF_N`; the block reference pins "
            "biasp/biasn are internal only; supplies `VDD`, `VSS`.\n"
            "The modulator reference pins HIGH/LOW are internal only.\n")
    assert set(pin_modes(text)) == {"REF_P", "REF_N", "VDD", "VSS"}


def test_reference_alias_follows_the_last_name_even_when_bare():
    text = "## External interface\n- Reference pins (DC): `HIGH` and LOW (or `return_pin`).\n"
    pins = runner._v455_interface_pins({"interface.md": text})
    assert [(p["name"], p["aliases"]) for p in pins] == [
        ("HIGH", []), ("LOW", ["return_pin"])]


def test_reference_label_can_start_its_own_clause_after_supplies():
    text = "## External interface\n- Supplies `CORE`; reference pins (DC): HIGH and LOW.\n"
    assert set(pin_modes(text)) == {"CORE", "HIGH", "LOW"}
