"""Production scan requirements reach the existing layer and native consumers."""
import json
from pathlib import Path

import pytest

import flow_engine
import l20_dft_scan_topology_extract as extractor
import phase1_doc_one_shot_runner as phase1


PRODUCTION_TEST = """# Production test requirements

This revision requires production test by full scan of all functional flip-flops.
Provide one serial scan chain. Determine its length from the implemented design.

The test interface adds three dedicated pins. `scan_enable` is an active-high
input, `scan_in` is a serial input, and `scan_out` is a serial output. Use the
functional `clk` pin as the scan shift and capture clock. Shift on rising edges.
During scan shifting, hold the {polarity} functional reset `{reset}` at {level}.

With `scan_enable` at 0, the chip must retain all functional behaviour, reset
behaviour and timing requirements in the other design documents. Changing
`scan_in` must not affect functional outputs or state in this mode. With
`scan_enable` at 1, rising `clk` edges shift serial data through every functional
flip-flop and expose the chain output on `scan_out`. Return to functional mode
for capture. Apply the existing functional reset before normal operation resumes.

Production test must generate and replay patterns for {models}.
Report the achieved fault coverage. No numeric coverage requirement is specified.
"""

DFT_ROWS = {
    "dft_architecture_and_insertion", "post_dft_optimization",
    "early_transition_atpg", "physical_scan_stitching", "path_delay_atpg",
    "small_delay_defect_atpg", "final_test_patterns_and_test_activity",
    "final_test_pattern_replay",
}


def project(tmp_path, text):
    docs = tmp_path / "input/docs"
    docs.mkdir(parents=True)
    (docs / "production_test.md").write_text(text)
    return tmp_path


def emitted_layer(project, monkeypatch):
    monkeypatch.setitem(phase1.__dict__, "_CLI_PDK", None)
    phase1._emit_l19_to_l23_skeletons(project)
    return json.loads((project / "phase1/generated_docs/L20_DFT_SCAN_TOPOLOGY.json").read_text())


def selected_test_rows(project):
    table = flow_engine.read_json(flow_engine.TABLE)
    route = {"entry_step": "D1", "verify_through": "37.5ip", "delivery_target": "ip_hardmacro"}
    features = flow_engine.design_features(project, route, table)
    return features, DFT_ROWS.intersection(
        row["name"] for row in flow_engine.select_steps(table, route, features, None, None))


@pytest.mark.parametrize("polarity,reset,level,models,delay_models", [
    ("active-high", "rst", 0,
     "stuck-at faults, transition faults, path-delay faults and small-delay defects", True),
    ("active-low", "rst_n", 1, "stuck-at faults and transition faults", False),
])
def test_production_scan_prose_reaches_the_normal_layer_and_native_selection(
        tmp_path, monkeypatch, polarity, reset, level, models, delay_models):
    from flow_dft_steps import scan_intent

    source = project(tmp_path, PRODUCTION_TEST.format(
        polarity=polarity, reset=reset, level=level, models=models))
    layer = emitted_layer(source, monkeypatch)
    fields = layer["fields"]
    assert fields["dft_present"] is True and fields["scan_required"] is True
    chain, reset_control = scan_intent(source)
    assert {key: chain[key] for key in ("scan_enable", "scan_in", "scan_out", "clock")} == {
        "scan_enable": "scan_enable", "scan_in": "scan_in", "scan_out": "scan_out", "clock": "clk"}
    assert reset_control["signal"] == reset and reset_control["shift_value"] == level
    assert "length" not in chain and "name" not in chain
    assert not {"early_fault_coverage", "path_fault_coverage", "sdd_graded_fault_coverage",
                "final_test_pattern_coverage"}.intersection(fields)
    features, selected = selected_test_rows(source)
    assert features["requires_scan"] and features["early_atpg"]
    expected = DFT_ROWS if delay_models else DFT_ROWS - {"path_delay_atpg", "small_delay_defect_atpg"}
    assert selected == expected
    assert layer["source_documents"] == ["input/docs/production_test.md"]


def test_prose_pin_roles_do_not_depend_on_conventional_port_names(tmp_path, monkeypatch):
    from flow_dft_steps import scan_intent

    source = project(tmp_path, """# Production test

Production test requires full scan of all functional flip-flops.
Provide one serial scan chain.
The scan enable input is `SHIFT_CTRL` and is active-high.
The scan input is `DATA_IN`. The scan output is `DATA_OUT`.
Use `TEST_CLK` as the scan shift and capture clock.
During scan shifting, hold the active-low reset `clear_n` at 1.
Required fault models are stuck-at faults and transition faults.
""")
    emitted_layer(source, monkeypatch)
    chain, reset = scan_intent(source)
    assert {key: chain[key] for key in ("scan_enable", "scan_in", "scan_out", "clock")} == {
        "scan_enable": "SHIFT_CTRL", "scan_in": "DATA_IN", "scan_out": "DATA_OUT", "clock": "TEST_CLK"}
    assert reset["signal"] == "clear_n" and reset["shift_value"] == 1
    assert selected_test_rows(source)[1] == DFT_ROWS - {"path_delay_atpg", "small_delay_defect_atpg"}


def test_incomplete_scan_controls_keep_the_declared_requirement_visible(tmp_path, monkeypatch):
    from flow_dft_steps import scan_intent
    from librelane.steps import StepException

    source = project(tmp_path, """# Production test

Production test requires full scan of all functional flip-flops.
Required fault models are stuck-at faults and transition faults.
""")
    fields = emitted_layer(source, monkeypatch)["fields"]
    assert fields["dft_present"] is True and fields["scan_required"] is True
    assert selected_test_rows(source)[0]["requires_scan"] is True
    with pytest.raises(StepException, match="NOT_MEASURED"):
        scan_intent(source)


@pytest.mark.parametrize("text", [
    "# Test plan\n\nNo full scan is required for production test.\n",
    "# Test plan\n\nFull scan may be considered for a future revision.\n",
    "# Tutorial\n\nThis example demonstrates full scan of all functional flip-flops.\n",
    "```markdown\n" + PRODUCTION_TEST.format(polarity="active-high", reset="rst", level=0,
        models="stuck-at faults and transition faults") + "```\n",
])
def test_nonrequirements_do_not_declare_production_scan(tmp_path, text):
    assert extractor.extract_dft_scan_topology(project(tmp_path, text)) is None


def test_negated_delay_models_do_not_enable_delay_rows(tmp_path, monkeypatch):
    text = PRODUCTION_TEST.format(polarity="active-high", reset="rst", level=0,
                                 models="stuck-at faults and transition faults")
    source = project(tmp_path, text + "\nPath-delay faults are not required. Small-delay defects are not required.\n")
    emitted_layer(source, monkeypatch)
    assert selected_test_rows(source)[1] == DFT_ROWS - {"path_delay_atpg", "small_delay_defect_atpg"}


def test_conflicting_pin_controls_are_not_arbitrarily_selected(tmp_path, monkeypatch):
    from flow_dft_steps import scan_intent
    from librelane.steps import StepException

    text = PRODUCTION_TEST.format(polarity="active-high", reset="rst", level=0,
                                 models="stuck-at faults and transition faults")
    source = project(tmp_path, text + "\nThe scan input is `alternate_input`.\n")
    fields = emitted_layer(source, monkeypatch)["fields"]
    assert fields["scan_required"] is True
    with pytest.raises(StepException, match="NOT_MEASURED"):
        scan_intent(source)
