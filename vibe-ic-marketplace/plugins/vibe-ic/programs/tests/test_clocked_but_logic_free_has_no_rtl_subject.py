"""A CLOCK IS NOT A DATAPATH — the authoring handoff must not be declared for a
design whose input contains nothing to author.

Lane czadcrtl, 2026-09-08. Measured on the live tip (main e2b3c08170b5, tree
75d478b34c17, host 8HD-4, load 6.7, image
`192.168.1.112:5000/vibeic-eda@sha256:89a8fd72…`), a `data_converter` front-door
run: `rtl_gen` WAIVEs to `spec-to-rtl` FOUR times — once plus three RTL-repair
retries, every one byte-identical — `phase2/stage1/rtl/` is never created, and
`rtl_validate` / `sim` / `reference_tb` / `yosys_synth` are all REFUSED-TO-RUN
on the absent tree. Phase 2 FAILs. The runner declared a handoff and then
charged the design with the fact that nobody took it.

`analog_interface_classify` already routes an ALL-ANALOG interface to the
analog track (#141) and its own source named the case it could not express:

    "A clocked-but-logic-free SC modulator (clock in, bitstream out, no data,
     no reset) is exactly the case that predicate cannot express."

`digital_datapath_absent` was `not (has_clk or has_rst or has_data)`, so ONE
clock pin re-asserted a digital datapath the rest of the pinout denied.

Chip-AGNOSTIC: every fixture below is a synthetic port list and a synthetic
L-doc set. No design name, PDK, vendor or class keyword is tested for.

THE POLARITY CONTROL IS THE POINT. `test_any_single_census_field_flips_it`
populates EACH census field alone and asserts the verdict flips — a check that
cannot fail is not a check, and a census that answered ABSENT regardless of its
inputs would satisfy the positive test and break every real design.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import analog_interface_classify as AIC                # noqa: E402
import design_one_shot_runner as DOR                   # noqa: E402
import digital_rtl_subject_census as CEN               # noqa: E402

# The shape the defect was measured on: analog inputs, analog refs, raw 1-bit
# bitstream OUTPUTs, and clock INPUTs. No digital data input, no reset.
_CLOCKED_LOGIC_FREE = (
    [{"name": f"in{i}", "direction": "input"} for i in range(1, 7)]
    + [{"name": n, "direction": "inout"} for n in ("vhi", "vlo", "vldo", "vref")]
    + [{"name": f"out{i}", "direction": "output"} for i in range(1, 7)]
    + [{"name": "dout", "direction": "output"}]
    + [{"name": n, "direction": "input"} for n in ("ck4", "ck5", "ck6")]
)

# The same pinout plus ONE digital data input — the fail-safe direction.
_CLOCKED_WITH_DATA = _CLOCKED_LOGIC_FREE + [
    {"name": "start", "direction": "input"}]

#: Every census doc, empty. A field that is PRESENT in the doc and empty is a
#: measured emptiness; a field missing from the doc is NOT_MEASURED.
_EMPTY_DOCS = {
    "L5_ADI_SPEC": {"analog_blocks": []},
    "L3_CMD_PROTOCOL": {"opcodes": []},
    "L4_REGMAP": {"registers": []},
    "L6_CONTROL_LOGIC": {"fsm_states": [], "fsm_machines": [],
                         "pipeline_stages": []},
    "L9_INTEGRATION_SPEC": {"internal_wires": [], "memories": [],
                            "memory_map": []},
}


def _mk_project(tmp_path: Path, ports: list, docs: dict | None = None,
                omit: tuple = (), with_blocks: bool = True) -> Path:
    """A project carrying an L9 interface, the census L docs, and (as #141's
    own fixture does) a canonical analog block list — `_digital_backend_is_na`
    requires one before it will consider any interface signal at all."""
    gd = tmp_path / "phase1" / "generated_docs"
    gd.mkdir(parents=True, exist_ok=True)
    merged = {k: dict(v) for k, v in (docs or _EMPTY_DOCS).items()}
    l9 = merged.setdefault("L9_INTEGRATION_SPEC", {})
    l9["top_module"] = "dut"
    l9["top_ports"] = ports
    for stem, body in merged.items():
        if stem in omit:
            continue
        (gd / f"{stem}.json").write_text(json.dumps(body))
    if with_blocks:
        ad = tmp_path / "phase3" / "analog"
        ad.mkdir(parents=True, exist_ok=True)
        (ad / "analog_block_list.json").write_text(
            json.dumps({"blocks": ["modulator"]}))
    return tmp_path


def _with_field(stem: str, field: str, value) -> dict:
    docs = {k: dict(v) for k, v in _EMPTY_DOCS.items()}
    docs[stem][field] = value
    return docs


# ── A. the census program ──────────────────────────────────────────────────

def test_clocked_logic_free_has_no_rtl_subject(tmp_path):
    absent, why, ev = CEN.digital_rtl_subject_absent(
        _mk_project(tmp_path, _CLOCKED_LOGIC_FREE))
    assert absent is True, why
    assert ev["interface"]["has_digital_clock_input"] is True, (
        "the fixture must actually carry a clock — otherwise this test is "
        "passing through the pre-existing #141 disjunct, not the new one")
    assert ev["content_census"]["content_absent"] is True
    assert ev["content_census"]["unreadable"] == []


@pytest.mark.parametrize("stem,field", CEN.CENSUS_FIELDS)
def test_any_single_census_field_flips_it(tmp_path, stem, field):
    """THE POLARITY CONTROL. Each census field, populated ALONE, must return
    the verdict to PRESENT. A field nobody reads is not part of a census."""
    p = _mk_project(tmp_path / f"{stem}_{field}", _CLOCKED_LOGIC_FREE,
                    docs=_with_field(stem, field, [{"name": "x"}]))
    absent, why, _ev = CEN.digital_rtl_subject_absent(p)
    assert absent is False, f"{stem}.{field} populated but still ABSENT: {why}"
    assert f"{stem}.{field}" in why


@pytest.mark.parametrize("stem", sorted(_EMPTY_DOCS))
def test_an_unreadable_doc_is_not_an_empty_one(tmp_path, stem):
    """"Could not read it" is NOT "read it and it was empty". A missing census
    doc must keep the RTL track, never grant an emptiness it never saw."""
    if stem == "L9_INTEGRATION_SPEC":
        pytest.skip("L9 carries top_ports; its absence is the #141 fail-safe")
    p = _mk_project(tmp_path / stem, _CLOCKED_LOGIC_FREE, omit=(stem,))
    absent, why, ev = CEN.digital_rtl_subject_absent(p)
    assert absent is False, why
    assert "NOT_MEASURED" in why
    assert any(k.startswith(stem) for k in ev["content_census"]["unreadable"])


def test_a_data_input_keeps_the_rtl_track(tmp_path):
    p = _mk_project(tmp_path, _CLOCKED_WITH_DATA)
    absent, why, _ = CEN.digital_rtl_subject_absent(p)
    assert absent is False, why
    assert "information input" in why


def test_no_l9_is_failsafe_present(tmp_path):
    absent, why, _ = CEN.digital_rtl_subject_absent(tmp_path)
    assert absent is False, why


def test_census_cli_exit_codes(tmp_path):
    assert CEN.main([str(_mk_project(
        tmp_path / "a", _CLOCKED_LOGIC_FREE))]) == 0
    assert CEN.main([str(_mk_project(
        tmp_path / "b", _CLOCKED_WITH_DATA))]) == 1
    (tmp_path / "c").mkdir()
    assert CEN.main([str(tmp_path / "c")]) == 2


def test_submodules_is_deliberately_not_a_census_field():
    """Measured on the design that produced this defect: `L9.submodules` held
    ONE entry whose own `extraction_strategy` was
    `analog_block_multiplicity_v1_6_403` — an ANALOG block. A non-empty
    submodule list is not evidence of DIGITAL content, and counting it would
    have answered PRESENT for a design with no digital content at all."""
    assert ("L9_INTEGRATION_SPEC", "submodules") not in CEN.CENSUS_FIELDS


# ── B. the classifier's second disjunct ────────────────────────────────────

def test_classifier_reports_the_new_disjunct(tmp_path):
    absent, why, ev = AIC.digital_datapath_absent(
        _mk_project(tmp_path, _CLOCKED_LOGIC_FREE))
    assert absent is True, why
    assert "no digital RTL subject" in why
    assert ev["rtl_subject_census"]["absent"] is True


def test_classifier_port_field_is_unchanged():
    """(ii) must not have widened the PORT-level predicate. A clocked pinout is
    still `digital_datapath_absent=False` at `classify_top_ports`; only the
    project-level function, with its second signal, can say otherwise."""
    r = AIC.classify_top_ports(_CLOCKED_LOGIC_FREE)
    assert r["has_digital_clock_input"] is True
    assert r["digital_datapath_absent"] is False


def test_classifier_keeps_rtl_when_content_exists(tmp_path):
    p = _mk_project(tmp_path, _CLOCKED_LOGIC_FREE,
                    docs=_with_field("L4_REGMAP", "registers",
                                     [{"name": "CTRL", "offset": 0}]))
    absent, why, _ = AIC.digital_datapath_absent(p)
    assert absent is False, why
    assert "keep spec-to-rtl" in why


def _all_analog_project(root, *, omit=()):
    project = _mk_project(root, [
        {"name": "vin", "direction": "input", "description": "analog voltage input"},
        {"name": "vout", "direction": "output"},
    ], omit=omit)
    (project / "phase1/generated_docs/L5_ADI_SPEC.json").write_text(json.dumps({
        "analog_blocks": [{"name": "converter", "spec": {"specs": []}}]}))
    (project / "reports").mkdir()
    (project / "reports/ic_class.json").write_text(json.dumps({
        "has_analog": True, "is_pure_analog": False, "is_data_converter": True}))
    return project


def _assert_digital_subject_and_selection(project, target):
    import flow_engine
    absent, reason, evidence = AIC.digital_datapath_absent(project)
    assert absent is False, reason
    assert evidence["digital_datapath_absent"] is False
    table = flow_engine.read_json(flow_engine.TABLE)
    route = {"delivery_target": target,
             "entry_step": table["steps"][0]["name"],
             "verify_through": table["steps"][-1]["name"]}
    features = flow_engine.design_features(project, route, table)
    assert features["has_digital"] is True
    rows = flow_engine.select_steps(table, route, features, None, None)
    assert any(row["name"] == "rtl_authoring" for row in rows)


@pytest.mark.parametrize("target", ["shippable_gds", "ip_hardmacro"])
@pytest.mark.parametrize("stem", ["L3_CMD_PROTOCOL", "L4_REGMAP", "L6_CONTROL_LOGIC"])
def test_all_analog_missing_behavior_doc_keeps_subject_and_selection(tmp_path, target, stem):
    project = _all_analog_project(tmp_path, omit=(stem,))
    _assert_digital_subject_and_selection(project, target)


@pytest.mark.parametrize("stem", ["L3_CMD_PROTOCOL", "L4_REGMAP", "L6_CONTROL_LOGIC"])
def test_all_analog_corrupt_behavior_doc_keeps_subject(tmp_path, stem):
    project = _all_analog_project(tmp_path)
    (project / "phase1/generated_docs" / f"{stem}.json").write_text("{invalid JSON")
    absent, reason, evidence = AIC.digital_datapath_absent(project)
    assert absent is False, reason
    assert evidence["digital_datapath_absent"] is False
    assert any(key.startswith(stem) for key in evidence["content_census"]["unreadable"])


@pytest.mark.parametrize("target", ["shippable_gds", "ip_hardmacro"])
@pytest.mark.parametrize("stem,field", CEN.CENSUS_FIELDS)
@pytest.mark.parametrize("missing", [True, False], ids=["missing", "null"])
def test_all_analog_unreadable_behavior_field_keeps_subject_and_selection(
        tmp_path, target, stem, field, missing):
    project = _all_analog_project(tmp_path)
    path = project / "phase1/generated_docs" / f"{stem}.json"
    document = json.loads(path.read_text())
    if missing:
        del document[field]
    else:
        document[field] = None
    path.write_text(json.dumps(document))
    _assert_digital_subject_and_selection(project, target)


@pytest.mark.parametrize("stem,field", CEN.CENSUS_FIELDS)
def test_all_analog_positive_behavior_has_consistent_present_evidence(tmp_path, stem, field):
    project = _all_analog_project(tmp_path)
    path = project / "phase1/generated_docs" / f"{stem}.json"
    document = json.loads(path.read_text())
    document[field] = [{"name": "digital_behavior"}]
    path.write_text(json.dumps(document))
    absent, reason, evidence = AIC.digital_datapath_absent(project)
    assert absent is False, reason
    assert evidence["digital_datapath_absent"] is False
    assert f"{stem}.{field}" in evidence["content_census"]["present"]


@pytest.mark.parametrize("target", ["shippable_gds", "ip_hardmacro"])
@pytest.mark.parametrize("stem,field", CEN.CENSUS_FIELDS)
@pytest.mark.parametrize("value", ["", False, 0, {}, "unknown", {"name": "behavior"}])
def test_all_analog_malformed_behavior_field_keeps_subject_and_selection(
        tmp_path, target, stem, field, value):
    project = _all_analog_project(tmp_path)
    path = project / "phase1/generated_docs" / f"{stem}.json"
    document = json.loads(path.read_text())
    document[field] = value
    path.write_text(json.dumps(document))
    _assert_digital_subject_and_selection(project, target)


@pytest.mark.parametrize("target", ["shippable_gds", "ip_hardmacro"])
@pytest.mark.parametrize("document", [
    None, {}, {"analog_blocks": None}, {"analog_blocks": {}},
    {"analog_blocks": [None]}, {"analog_blocks": [{}]},
    {"analog_blocks": [{"spec": None}]},
    {"analog_blocks": [{"spec": {}}]},
    {"analog_blocks": [{"spec": {"specs": None}}]},
    {"analog_blocks": [{"spec": {"specs": {}}}]},
    {"analog_blocks": [{"spec": {"specs": [None]}}]},
    *[{"analog_blocks": [{"spec": {"specs": [row]}}]} for row in (
        {}, {"target": 3}, {"name": None}, {"name": ""}, {"name": "  "},
        {"name": {}}, {"name": []}, {"name": False}, {"name": 0})],
])
def test_all_analog_unreadable_converter_behavior_keeps_subject_and_selection(
        tmp_path, target, document):
    project = _all_analog_project(tmp_path)
    path = project / "phase1/generated_docs/L5_ADI_SPEC.json"
    if document is None:
        path.unlink()
    else:
        path.write_text(json.dumps(document))
    _assert_digital_subject_and_selection(project, target)


# ── C. the runner: the handoff is no longer declared ───────────────────────

def test_step_rtl_gen_stops_declaring_an_unservable_handoff(tmp_path):
    res = DOR.step_rtl_gen(_mk_project(tmp_path, _CLOCKED_LOGIC_FREE),
                           "data_converter")
    assert res.status == "PASS_WITH_WAIVERS"
    assert res.extras.get("fallback_skill") is None
    assert res.extras.get("deferred_to") == "analog_track"


def test_step_rtl_gen_still_declares_it_when_there_is_a_subject(tmp_path):
    """The control that matters most: a converter whose input DOES declare
    digital content keeps a DIGITAL path — it is not routed to analog.

    vibe-ic#2197 gave `data_converter` a deterministic generator, so the
    digital path this test guards is now reached in one of two ways: the
    generator emits (declared parameters present), or it refuses BY NAME and
    the class's declared author is offered. Both are the digital path; neither
    is `analog_track`. The assertion that was always load-bearing — "this
    design is NOT deferred to analog" — is unchanged and is checked first.
    This fixture declares no decimator parameters, so the refusal arm is the
    one it exercises."""
    p = _mk_project(tmp_path, _CLOCKED_LOGIC_FREE,
                    docs=_with_field("L4_REGMAP", "registers",
                                     [{"name": "CTRL", "offset": 0}]))
    res = DOR.step_rtl_gen(p, "data_converter")
    assert res.extras.get("deferred_to") != "analog_track"
    assert res.extras.get("fallback_skill") == "spec-to-rtl"
    assert res.status in ("PASS_WITH_WAIVERS", "FAIL"), res.detail
    if res.status == "FAIL":
        assert "does not state" in (res.detail or ""), res.detail


# ── D. the halting step, and every consumer of the one resolver ────────────


def _declared_supply_project(root, *, extra_port=None, cic=None, digital=None):
    ports = [*_CLOCKED_LOGIC_FREE,
             {"name": "rail_alpha", "direction": "inout"},
             {"name": "return_beta", "direction": "inout"}]
    if extra_port:
        ports.append(extra_port)
    project = _mk_project(root, ports)
    docs = project / "phase1/generated_docs"
    (docs / "L8_TIMING_WAVEFORM.json").write_text(json.dumps({
        "clock_domains": [{"name": "ck4", "source_pin": "ck4", "freq_hz": 1_000_000}]}))
    (docs / "L21_POWER_INTENT.json").write_text(json.dumps({"fields": {
        "power_domains": [{"name": "analog_domain", "power_net": "RAIL_ALPHA",
                           "ground_net": "RETURN_BETA", "derived_from": {
                               "evidence": {"file": "input/docs/constraints.md", "line": 4,
                                            "matched_text": "Supplies: RAIL_ALPHA; return: RETURN_BETA"}}}]}}))
    (docs / "L5_ADI_SPEC.json").write_text(json.dumps({"analog_blocks": [{
        "name": "modulator", "spec": {"specs": [
            {"name": key, "target": value} for key, value in (cic or {}).items()]}}]}))
    (project / "reports").mkdir(exist_ok=True)
    (project / "reports/ic_class.json").write_text(json.dumps({
        "has_analog": True, "is_pure_analog": False, "is_data_converter": True}))
    if digital is not None:
        path = docs / "L9_INTEGRATION_SPEC.json"
        document = json.loads(path.read_text())
        document["features"] = {"has_digital": digital}
        path.write_text(json.dumps(document))
    return project


@pytest.mark.parametrize("target", ["shippable_gds", "ip_hardmacro"])
def test_declared_supplies_do_not_create_a_digital_subject(tmp_path, target):
    import flow_engine
    project = _declared_supply_project(tmp_path)
    absent, reason, _ = AIC.digital_datapath_absent(project)
    assert absent, reason
    actual = flow_engine.design_features(
        project, {"delivery_target": target}, flow_engine.read_json(flow_engine.TABLE))
    assert actual["has_analog"] and actual["analog_physical"]
    assert actual["physical"] and actual["die_physical"]
    assert not any(actual[key] for key in (
        "has_digital", "digital_physical", "digital_netlist", "mixed", "mixed_physical"))
    assert not actual["requires_spares"]
    assert not actual["requires_cts"]


def test_declared_supply_subject_defers_before_the_class_generator(tmp_path):
    result = DOR.step_rtl_gen(_declared_supply_project(tmp_path), "data_converter")
    assert result.extras.get("deferred_to") == "analog_track", result.detail
    assert not list((tmp_path / "phase2/stage1/rtl").glob("*"))


@pytest.mark.parametrize("extra_port", [
    {"name": "start", "direction": "input"},
    {"name": "reset_n", "direction": "input"},
    {"name": "sample_data", "direction": "input"},
    {"name": "control", "direction": "input"},
])
def test_declared_supplies_do_not_hide_information_inputs(tmp_path, extra_port):
    project = _declared_supply_project(tmp_path, extra_port=extra_port)
    absent, reason, _ = AIC.digital_datapath_absent(project)
    assert not absent, reason


@pytest.mark.parametrize("missing", ["L21_POWER_INTENT.json", "L4_REGMAP.json"])
def test_unreadable_electrical_or_behavior_contract_keeps_rtl(tmp_path, missing):
    project = _declared_supply_project(tmp_path)
    (project / "phase1/generated_docs" / missing).unlink()
    absent, reason, _ = AIC.digital_datapath_absent(project)
    assert not absent, reason


def test_explicit_digital_feature_keeps_subject_and_selection(tmp_path):
    import flow_engine
    project = _declared_supply_project(tmp_path, digital=True)
    absent, reason, _ = AIC.digital_datapath_absent(project)
    assert not absent, reason
    actual = flow_engine.design_features(
        project, {"delivery_target": "ip_hardmacro"}, flow_engine.read_json(flow_engine.TABLE))
    assert actual["has_digital"] and actual["digital_physical"]


def test_a_digital_subject_keeps_the_ic_spare_default(tmp_path):
    import flow_engine
    project = _declared_supply_project(tmp_path, extra_port={"name": "start", "direction": "input"})
    actual = flow_engine.design_features(
        project, {"delivery_target": "shippable_gds"}, flow_engine.read_json(flow_engine.TABLE))
    assert actual["has_digital"] and actual["digital_physical"] and actual["mixed_physical"]
    assert not actual["requires_spares"]

    declaration = project / "phase1/generated_docs/L24_SIGNOFF.json"
    declaration.write_text(json.dumps({"fields": {"spare_cells_required": True}}))
    declared = flow_engine.design_features(
        project, {"delivery_target": "shippable_gds"}, flow_engine.read_json(flow_engine.TABLE))
    assert declared["has_digital"] and declared["requires_spares"]


@pytest.mark.parametrize("field", ["type", "kind", "class", "signal_type", "description"])
@pytest.mark.parametrize("role", ["digital_data", "digital-data"])
def test_explicit_digital_port_role_is_not_overridden_by_a_supply_name(tmp_path, field, role):
    project = _declared_supply_project(tmp_path)
    path = project / "phase1/generated_docs/L9_INTEGRATION_SPEC.json"
    doc = json.loads(path.read_text())
    next(port for port in doc["top_ports"] if port["name"] == "rail_alpha")[field] = role
    path.write_text(json.dumps(doc))
    absent, reason, _ = AIC.digital_datapath_absent(project)
    assert not absent, reason


def test_conflicting_supply_and_digital_description_keeps_a_digital_input():
    assert AIC.classify_port({"name": "control", "direction": "input",
                             "signal_type": "power", "description": "digital control input"}) == "digital_data_input"


def test_unreadable_cic_document_is_not_an_all_analog_deferral(tmp_path):
    project = _mk_project(tmp_path, [{"name": "vin", "direction": "input"},
                                     {"name": "vout", "direction": "output"}])
    (project / "phase1/generated_docs/L5_ADI_SPEC.json").write_text("{not valid JSON")
    absent, reason, _ = AIC.digital_datapath_absent(project)
    assert not absent, reason
    result = DOR.step_rtl_gen(project, "data_converter")
    assert result.status == "FAIL", result.detail
    assert result.extras.get("deferred_to") != "analog_track"


@pytest.mark.parametrize("cic", [
    {"osr": 32, "decimator_stages": 3, "decimator_differential_delay": 1,
     "bitstream_width": 1},
    {"cic_stages": 3},
    {"cic_stages": "not_a_number"},
    {"cic_differential_delay": 0},
])
def test_declared_cic_structure_keeps_rtl_with_clock_only_interface(tmp_path, cic):
    project = _declared_supply_project(tmp_path, cic=cic)
    absent, reason, _ = AIC.digital_datapath_absent(project)
    assert not absent, reason
    result = DOR.step_rtl_gen(project, "data_converter")
    assert result.extras.get("deferred_to") != "analog_track", result.detail
    if len(cic) == 4:
        assert result.status == "PASS", result.detail
        assert result.output_files


def test_analog_osr_and_raw_bitstream_width_do_not_declare_a_cic(tmp_path):
    project = _declared_supply_project(tmp_path, cic={"osr": 32, "bitstream_width": 1})
    absent, reason, _ = AIC.digital_datapath_absent(project)
    assert absent, reason


@pytest.mark.parametrize("retained", [False, True])
def test_actual_supplied_or_retained_rtl_keeps_the_digital_subject(tmp_path, retained):
    project = _declared_supply_project(tmp_path)
    directory = project / ("phase2/stage1/rtl" if retained else "input/vendor_rtl")
    directory.mkdir(parents=True)
    rtl = "module supplied(input wire clk, input wire data, output wire q); assign q=data; endmodule\n"
    (directory / "supplied.v").write_text(rtl)
    absent, reason, _ = AIC.digital_datapath_absent(project)
    assert not absent, reason
    result = DOR.step_rtl_gen(project, "data_converter")
    assert result.status == "PASS", result.detail
    assert result.extras.get("deferred_to") != "analog_track"


def _typed_analog_interconnect(tmp_path):
    docs = {k: dict(v) for k, v in _EMPTY_DOCS.items()}
    docs['L5_ADI_SPEC']['analog_blocks'] = [{'name': 'front_end', 'type': 'amplifier', 'spec': {'specs': []}}]
    l9 = docs['L9_INTEGRATION_SPEC']
    l9['instances'] = [{'name': 'u_front', 'block': 'front_end', 'block_type': 'amplifier',
                        'ports': [{'name': 'inp', 'net': 'in1', 'type': 'analog',
                                   'direction': 'input'}]}]
    l9['internal_wires'] = [{'parent': '<TOP>', 'child_inst': 'u_front',
                             'child_module': 'amplifier', 'child_port': 'inp', 'net': 'in1'}]
    return _mk_project(tmp_path, _CLOCKED_LOGIC_FREE, docs=docs)


def test_analog_macro_terminal_bindings_do_not_create_an_rtl_subject(tmp_path):
    project = _typed_analog_interconnect(tmp_path)
    absent, why, evidence = CEN.digital_rtl_subject_absent(project)
    assert absent is True, why
    assert evidence['content_census']['fields']['L9_INTEGRATION_SPEC.internal_wires'] == 0
    l9 = json.loads((project / 'phase1/generated_docs/L9_INTEGRATION_SPEC.json').read_text())
    assert len(l9['internal_wires']) == 1


@pytest.mark.parametrize('field,value', [('child_inst', 'u_logic'), ('child_port', 'unknown'),
                                         ('net', 'digital_net'), ('parent', 'u_nested')])
def test_other_wiring_still_requires_rtl(tmp_path, field, value):
    project = _typed_analog_interconnect(tmp_path)
    path = project / 'phase1/generated_docs/L9_INTEGRATION_SPEC.json'
    l9 = json.loads(path.read_text())
    l9['internal_wires'][0][field] = value
    path.write_text(json.dumps(l9))
    absent, why, _ = CEN.digital_rtl_subject_absent(project)
    assert absent is False, why
    assert 'L9_INTEGRATION_SPEC.internal_wires' in why


def test_analog_name_without_a_declared_typed_binding_does_not_drop_rtl(tmp_path):
    project = _typed_analog_interconnect(tmp_path)
    path = project / 'phase1/generated_docs/L9_INTEGRATION_SPEC.json'
    l9 = json.loads(path.read_text())
    l9['instances'][0]['ports'][0].pop('type')
    path.write_text(json.dumps(l9))
    absent, why, _ = CEN.digital_rtl_subject_absent(project)
    assert absent is False, why
