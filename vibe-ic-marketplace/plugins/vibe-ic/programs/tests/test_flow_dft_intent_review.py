"""Independent source-review counterexamples for production test intent."""
import json

import pytest
import _path_layout as layout

import l20_dft_scan_topology_extract as extractor
import phase1_doc_one_shot_runner as phase1


def project(tmp_path, text):
    docs = tmp_path / "input/docs"
    docs.mkdir(parents=True)
    (docs / "requirements.md").write_text(text)
    return tmp_path


@pytest.mark.parametrize("text,status", [
    ("The DFT report shall include area estimates.", "UNDETERMINED"),
    ("Scan chains shall not be present in the delivered design.", "NOT_REQUIRED"),
    ("本次交付不应包含扫描链。", "NOT_REQUIRED"),
    ("# Tutorial\n## Test structure\nThe device shall include DFT.", "NOT_REQUIRED"),
    ("Design for testability scope remains unresolved.", "UNDETERMINED"),
])
def test_source_review_does_not_invent_delivered_dft(tmp_path, text, status):
    fields = extractor.extract_dft_scan_topology(project(tmp_path, text))
    assert fields is not None
    assert fields["dft_intent_status"] == status
    assert fields["dft_present"] is (False if status == "NOT_REQUIRED" else None)
    assert fields["dft_intent_evidence"]


def test_existing_expert_answer_is_converged_and_reported(tmp_path, monkeypatch):
    source = project(tmp_path, "The DFT strategy remains to be decided.")
    monkeypatch.setitem(phase1.__dict__, "_CLI_PDK", None)
    phase1._emit_l19_to_l23_skeletons(source)
    pack = layout.report_path(source, "phase1/expert_parse_track.json").parent / "expert_parse_track_pack"
    handoff = json.loads((pack / "ic_expert_agent_handoff.json").read_text())
    answer = {
        "input_frame_sha256": handoff["input_frame_sha256"],
        "expectations": [{
            "id": "source-review::pending-test-intent",
            "layer": "L20_DFT_SCAN_TOPOLOGY",
            "field_path": "/fields/dft_intent_status",
            "requirement": "The unresolved source must remain visible to its reader.",
            "evidence": ["The DFT strategy remains to be decided."],
            "expected_tokens": ["UNDETERMINED"],
        }],
    }
    (pack / "l_doc_expectations.json").write_text(json.dumps(answer))
    phase1._emit_l19_to_l23_skeletons(source)
    report_path = layout.report_path(source, "phase1/expert_parse_track.json")
    assert report_path.is_file()
    report = json.loads(report_path.read_text())
    assert report["ai_subtrack"]["status"] == "CONSUMED"
    assert report["denominator"]["ai"] == 1
    assert report["producer"]["invoked_by"] == "phase1_doc_one_shot_runner"
