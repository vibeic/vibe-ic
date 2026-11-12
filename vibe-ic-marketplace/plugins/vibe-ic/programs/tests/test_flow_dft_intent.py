"""Source intent survives Phase 1 and the public table without guessed DFT."""
import json

import pytest

import flow_engine
import _path_layout as layout
import l20_dft_scan_topology_extract as extractor
import phase1_doc_one_shot_runner as phase1
import phase1_expert_parse_track as expert
import phase1_post_process as postprocess


def project(tmp_path, text):
    docs = tmp_path / "input/docs"
    docs.mkdir(parents=True)
    (docs / "requirements.md").write_text(text)
    return tmp_path


def emit(source, monkeypatch):
    monkeypatch.setitem(phase1.__dict__, "_CLI_PDK", None)
    phase1._emit_l19_to_l23_skeletons(source)
    return json.loads((source / "phase1/generated_docs/L20_DFT_SCAN_TOPOLOGY.json").read_text())


@pytest.mark.parametrize("text,scan", [
    ("Scan chains shall be inserted for manufacturing test, ATPG target stuck-at and transition faults.", True),
    ("The delivered design must carry DFT: every flip-flop is replaced by a scan flip-flop and stitched into one scan chain.", True),
    ("All sequential cells shall be scannable (mux-D scan).", True),
    ("交付的设计必须对所有触发器实施全扫描，以满足量产测试要求。", True),
    ("所有正反器均應替換為掃描正反器，並串接為掃描鏈。", True),
    ("Production ATPG is required for the delivered design.", False),
    ("The device shall include DFT for manufacturing test.", False),
])
def test_declarations_do_not_require_full_scan_phrase_or_controls(tmp_path, monkeypatch, text, scan):
    source = project(tmp_path, text)
    layer = emit(source, monkeypatch)
    fields = layer["fields"]
    assert fields["dft_intent_status"] == "REQUIRED"
    assert fields["dft_present"] is True
    assert fields.get("scan_required") is (True if scan else None)
    assert fields["scan_chains"] == []
    assert fields["dft_intent_evidence"][0]["literal"] == text
    assert layer["source_documents"] == ["input/docs/requirements.md"]
    assert any(record["literal"] == text for records in layer["extraction_evidence"].values()
               for record in records)


@pytest.mark.parametrize("text", [
    "No scan insertion or DFT is required for this revision.",
    "DFT shall not be included in the delivered device.",
    "Scan chains may be added in a future revision.",
    "For example, a tutorial design shall use scan flip-flops.",
    "本版本不需要扫描链或DFT。",
])
def test_explicit_exclusions_options_and_examples_are_not_requirements(tmp_path, text):
    fields = extractor.extract_dft_scan_topology(project(tmp_path, text))
    assert fields["dft_intent_status"] == "NOT_REQUIRED"
    assert fields["dft_present"] is False
    assert fields["scan_required"] is False
    assert fields["dft_intent_evidence"][0]["literal"] == text


def test_no_mention_is_distinct_from_declared_absence(tmp_path):
    assert extractor.extract_dft_scan_topology(project(tmp_path, "The counter shall increment on each clock edge.")) is None


@pytest.mark.parametrize("text", [
    "所有正反器均應替換為掃描正反器，並串接為掃描鏈。",
    "扫描测试方案待评审确认。",
])
def test_chinese_intent_cannot_be_declared_absent_by_english_term_scan(tmp_path, text):
    source = project(tmp_path, text)
    assert postprocess.declaration_corroboration("L20", source) is None


@pytest.mark.parametrize("text", [
    "The DFT strategy remains to be decided.",
    "Manufacturing test: ATPG scope pending review.",
    "扫描测试方案待评审确认。",
    "Scan insertion is required. Scan insertion shall not be included.",
])
def test_unresolved_mentions_keep_null_declarations_and_source(tmp_path, monkeypatch, text):
    calls = []
    monkeypatch.setattr(expert, "ai_subtrack", lambda *args, **kwargs: calls.append((args, kwargs)) or {"status": "HANDOFF_EMITTED"})
    source = project(tmp_path, text)
    layer = emit(source, monkeypatch)
    fields = layer["fields"]
    assert fields["dft_intent_status"] == "UNDETERMINED"
    assert fields["dft_present"] is None and fields["scan_required"] is None
    assert layer["extraction_status"] == "NOT_YET_EXTRACTED"
    assert fields["dft_intent_evidence"]
    assert len(calls) == 1
    assert calls[0][0][0] == source
    assert text in calls[0][0][1]
    assert calls[0][0][2] == layout.report_path(source, "phase1/expert_parse_track.json").parent / "expert_parse_track_pack"


def test_pending_l20_is_visible_in_existing_expert_pack(tmp_path, monkeypatch):
    source = project(tmp_path, "DFT scope remains under review.")
    emit(source, monkeypatch)
    pack = layout.report_path(source, "phase1/expert_parse_track.json").parent / "expert_parse_track_pack"
    handoff = json.loads((pack / "ic_expert_agent_handoff.json").read_text())
    assert handoff["output_target"] == "l_doc_expectations.json"
    schema = (pack / "authoring_schema.json").read_text()
    assert "dft_intent_status" in schema and "dft_intent_reason" in schema
    assert "DFT scope remains under review." in schema


def test_unresolved_rows_select_and_refuse_before_any_tool(tmp_path, monkeypatch):
    text = "The DFT strategy remains to be decided."
    source = project(tmp_path, text)
    monkeypatch.setattr(expert, "ai_subtrack", lambda *args, **kwargs: {"status": "HANDOFF_EMITTED"})
    layer = emit(source, monkeypatch)
    native_calls = []
    monkeypatch.setattr(flow_engine, "command_tool", lambda *args: native_calls.append(args))
    features = ("requires_dft", "requires_scan", "early_atpg", "requires_path_atpg", "requires_sdd")
    rows = [{"name": f"test_{index}", "title": "test", "when": feature,
             "legacy_id": {}, "tool": {"kind": "command", "command": ["unreachable"]}, "checks": []}
            for index, feature in enumerate(features)]
    route = {"entry_step": rows[0]["name"], "verify_through": rows[-1]["name"],
             "delivery_target": "rtl", "input_contract": "original"}
    report = flow_engine.run(source, table={"steps": rows}, route=route)
    assert len(report["steps"]) == len(rows)
    assert native_calls == []
    for row in report["steps"]:
        assert row["status"] == "NOT_MEASURED" and row["tool_ran"] is False
        assert layer["fields"]["dft_intent_reason"] in row["detail"]
        assert text in row["detail"]
    assert not {"early_atpg", "requires_path_atpg", "requires_sdd"}.intersection(layer["fields"])


def test_expert_resolved_layer_is_retained_on_continuation(tmp_path, monkeypatch):
    source = project(tmp_path, "DFT scope remains under review.")
    monkeypatch.setattr(expert, "ai_subtrack", lambda *args, **kwargs: {"status": "HANDOFF_EMITTED"})
    layer = emit(source, monkeypatch)
    layer["fields"].update(dft_intent_status="NOT_REQUIRED", dft_present=False,
                           scan_required=False, dft_intent_reason="Expert reading: no delivered DFT obligation.")
    layer["extraction_status"] = "EXTRACTED"
    path = source / "phase1/generated_docs/L20_DFT_SCAN_TOPOLOGY.json"
    path.write_text(json.dumps(layer))
    monkeypatch.setattr(expert, "ai_subtrack", lambda *args, **kwargs: pytest.fail("resolved layer was overwritten"))
    current = emit(source, monkeypatch)
    assert current["fields"]["dft_intent_status"] == "NOT_REQUIRED"
    assert current["fields"]["dft_present"] is False
