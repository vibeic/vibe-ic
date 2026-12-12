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


def test_declared_pin_pair_uses_its_own_role_and_keeps_non_pin_slashes_out():
    text = ("## External interface\n"
            "- Output pins upper_o / `lower_o`; reference pins REF_P/REF_N.\n"
            "- Input pins I/O. See reference pins in docs/pins.txt.\n"
            "- Reference pins input/output.\n"
            "## Internal signals\n- Reference pins LOCAL_P/LOCAL_N.\n")
    assert pin_modes(text) == {"upper_o": "output", "lower_o": "output",
                               "REF_P": "inout", "REF_N": "inout"}
