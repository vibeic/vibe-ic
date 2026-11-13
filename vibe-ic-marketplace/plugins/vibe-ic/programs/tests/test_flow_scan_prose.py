"""Production scan requirements reach the existing layer and native consumers."""
import json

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


@pytest.mark.parametrize("enable,value", [("scan_enable", 0), ("SHIFT_CTRL", 1)])
def test_functional_scan_level_reaches_its_owning_field(tmp_path, enable, value):
    text = PRODUCTION_TEST.format(polarity="active-low", reset="rst_n", level=1,
                                 models="stuck-at faults and transition faults")
    text = text.replace("`scan_enable`", f"`{enable}`").replace(
        f"With `{enable}` at 0,", f"With `{enable}` at {value},")
    if enable != "scan_enable":
        text += f"\nThe scan enable input is `{enable}`.\n"
    fields = extractor.extract_dft_scan_topology(project(tmp_path, text))
    assert fields["test_mode"]["functional_values"] == {enable: value}
    assert fields["test_mode"]["reset"] == {"signal": "rst_n", "shift_value": 1}


@pytest.mark.parametrize("declaration", [
    "",
    "For example, with `scan_enable` at 0, functional operation is retained.",
    "With `scan_enable` at 0, functional operation is retained. "
    "With `scan_enable` at 1, functional operation is retained.",
    "With `scan_enable` at 0, functional operation cannot be preserved.",
    "With `scan_enable` at 0, it is impossible to preserve functional operation.",
    "With `scan_enable` at 0, the chip fails to preserve functional operation.",
    "With `scan_enable` at 0, the chip is unable to preserve functional operation.",
])
def test_missing_or_conflicting_functional_scan_levels_are_not_invented(tmp_path, declaration):
    text = """# Production test
Production test requires full scan of all functional flip-flops.
Provide one serial scan chain.
`scan_enable` is an active-high input, `scan_in` is an input, and `scan_out` is an output.
Use `clk` as the scan shift and capture clock.
During scan shifting, hold the active-low reset `rst_n` at 1.
""" + declaration
    fields = extractor.extract_dft_scan_topology(project(tmp_path, text))
    assert "functional_values" not in fields.get("test_mode", {})


@pytest.mark.parametrize("rejected_level", [0, 1])
@pytest.mark.parametrize("rejection", [
    "functional operation cannot be preserved.",
    "it is impossible to preserve functional operation.",
    "the chip fails to preserve functional operation.",
    "the chip is unable to preserve functional operation.",
])
def test_rejected_functional_scan_level_does_not_override_an_affirmed_level(tmp_path, rejected_level, rejection):
    text = PRODUCTION_TEST.format(polarity="active-low", reset="rst_n", level=1,
                                 models="stuck-at faults and transition faults")
    text += f"\nWith `scan_enable` at {rejected_level}, {rejection}\n"
    fields = extractor.extract_dft_scan_topology(project(tmp_path, text))
    if rejected_level == 0:
        assert "functional_values" not in fields.get("test_mode", {})
    else:
        assert fields["test_mode"]["functional_values"] == {"scan_enable": 0}


@pytest.mark.parametrize("predicate,declared", [
    ("the chip must retain all functional behaviour, but functional operation cannot be preserved.", False),
    ("functional operation is preserved but is not preserved in production.", False),
    ("functional operation is preserved under no circumstances.", False),
    ("functional operation is preserved after boot.", False),
    ("the chip must retain all functional behaviour when the link is ready.", False),
    ("the chip shall preserve functional operation.", True),
    ("functional operation is preserved.", True),
    ("functional behaviour must be preserved.", True),
])
def test_complete_functional_mode_predicate_owns_the_assignment(tmp_path, predicate, declared):
    text = PRODUCTION_TEST.format(polarity="active-low", reset="rst_n", level=1,
                                 models="stuck-at faults and transition faults")
    text = text[:text.index("With `scan_enable` at 0,")] + f"With `scan_enable` at 0, {predicate}\n"
    fields = extractor.extract_dft_scan_topology(project(tmp_path, text))
    assert fields.get("test_mode", {}).get("functional_values") == ({"scan_enable": 0} if declared else None)


@pytest.mark.parametrize("heading,value,declared", [
    ("Rejected mode statements", 0, False),
    ("Excluded mode statements", 0, False),
    ("No functional mode declaration", 0, False),
    ("Future mode statements", 0, False),
    ("Production mode", 0, True),
    ("Production mode", 1, True),
])
def test_functional_scan_level_respects_its_source_section(tmp_path, heading, value, declared):
    from phase1_post_process import emit_l_doc_skeleton

    text = PRODUCTION_TEST.format(polarity="active-low", reset="rst_n", level=1,
                                 models="stuck-at faults and transition faults")
    text = text[:text.index("With `scan_enable` at 0,")] + (
        f"## {heading}\nWith `scan_enable` at {value}, functional operation is preserved.\n")
    source = project(tmp_path, text)
    direct = extractor.extract_dft_scan_topology(source)
    canonical = emit_l_doc_skeleton("L20", project_dir=source)["fields"]
    for fields in (direct, canonical):
        assert fields["dft_intent_status"] == "REQUIRED"
        assert fields.get("test_mode", {}).get("functional_values") == (
            {"scan_enable": value} if declared else None)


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
    result = extractor.extract_dft_scan_topology(project(tmp_path, text))
    if text.startswith("```"):
        assert result is None
    else:
        assert result["dft_intent_status"] == "NOT_REQUIRED"
        assert result["dft_present"] is False and result["scan_required"] is False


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


@pytest.mark.parametrize("mention", [
    "Transition faults may be required in a future revision.",
    "An example shall include path-delay faults.",
    "Small-delay defects are optional and might be required later.",
])
def test_optional_fault_model_mentions_do_not_select_atpg_rows(tmp_path, monkeypatch, mention):
    text = PRODUCTION_TEST.format(polarity="active-high", reset="rst", level=0,
                                 models="stuck-at faults")
    source = project(tmp_path, text + "\n" + mention + "\n")
    emitted_layer(source, monkeypatch)
    assert selected_test_rows(source)[1] == DFT_ROWS - {
        "early_transition_atpg", "path_delay_atpg", "small_delay_defect_atpg"}


def test_compatible_table_values_keep_their_declared_source(tmp_path, monkeypatch):
    text = PRODUCTION_TEST.format(polarity="active-high", reset="rst", level=0,
                                 models="stuck-at faults and transition faults")
    source = project(tmp_path, text)
    (source / "input/docs/topology.md").write_text("""# DFT scan topology

| name | length | scan_in | scan_out | clock |
| --- | --- | --- | --- | --- |
| control_chain | 64 | scan_in | scan_out | clk |
""")
    layer = emitted_layer(source, monkeypatch)
    chain = layer["fields"]["scan_chains"][0]
    assert chain["name"] == "control_chain" and chain["length"] == 64
    assert chain["source"]["document"] == "input/docs/topology.md"
    assert layer["source_documents"] == ["input/docs/production_test.md", "input/docs/topology.md"]


@pytest.mark.parametrize("chain_count,conflict", [(1, False), (2, False), (1, True)])
def test_table_supplies_chain_count_when_prose_is_silent(tmp_path, monkeypatch, chain_count, conflict):
    text = """# Production test

Production test requires full scan of all functional flip-flops.
The scan enable input is `scan_enable` and is active-high.
During scan shifting, hold the active-high reset `rst` at 0.
Required fault models are stuck-at faults and transition faults.
"""
    if conflict:
        text += "\nThe scan input is `alternate_input`.\n"
    source = project(tmp_path, text)
    rows = "\n".join(f"| control_{index} | {64 + index} | input_{index} | output_{index} | clk |"
                     for index in range(chain_count))
    (source / "input/docs/topology.md").write_text(
        "# DFT scan topology\n\n| name | length | scan_in | scan_out | clock |\n"
        "| --- | --- | --- | --- | --- |\n" + rows + "\n")
    layer = emitted_layer(source, monkeypatch)
    fields = layer["fields"]
    assert fields["dft_present"] and fields["scan_required"]
    chains = fields["scan_chains"]
    if conflict:
        assert chains == []
    else:
        assert len(chains) == chain_count
        for index, chain in enumerate(chains):
            assert {key: chain[key] for key in ("name", "length", "scan_in", "scan_out", "clock")} == {
                "name": f"control_{index}", "length": 64 + index,
                "scan_in": f"input_{index}", "scan_out": f"output_{index}", "clock": "clk"}
            assert chain["scan_enable"] == "scan_enable"
            assert chain["source"]["document"] == "input/docs/topology.md"
    assert "input/docs/topology.md" in layer["source_documents"]


def test_coordinated_negative_fault_list_does_not_enable_delay_rows(tmp_path, monkeypatch):
    text = PRODUCTION_TEST.format(polarity="active-high", reset="rst", level=0,
                                 models="stuck-at faults and transition faults")
    source = project(tmp_path, text + "\nNo path-delay faults or small-delay defects are required.\n")
    emitted_layer(source, monkeypatch)
    assert selected_test_rows(source)[1] == DFT_ROWS - {"path_delay_atpg", "small_delay_defect_atpg"}


@pytest.mark.parametrize("mention", [
    "An example scan input is `example_input`.",
    "In a future revision, the scan clock is `future_clock`.",
    "The scan output is `optional_output` and may be used as an example.",
])
def test_noncurrent_pin_assignments_neither_replace_nor_invent_controls(tmp_path, monkeypatch, mention):
    from flow_dft_steps import scan_intent

    text = PRODUCTION_TEST.format(polarity="active-high", reset="rst", level=0,
                                 models="stuck-at faults and transition faults")
    current = project(tmp_path / "current", text + "\n" + mention + "\n")
    emitted_layer(current, monkeypatch)
    chain, _ = scan_intent(current)
    assert {key: chain[key] for key in ("scan_in", "scan_out", "clock")} == {
        "scan_in": "scan_in", "scan_out": "scan_out", "clock": "clk"}
    missing = project(tmp_path / "missing", """# Production test

Production test requires full scan of all functional flip-flops.
Provide one serial scan chain.
""" + mention + "\n")
    fields = emitted_layer(missing, monkeypatch)["fields"]
    assert fields["scan_required"] is True
    assert not {"scan_in", "scan_out", "clock"}.intersection(fields["scan_chains"][0])
