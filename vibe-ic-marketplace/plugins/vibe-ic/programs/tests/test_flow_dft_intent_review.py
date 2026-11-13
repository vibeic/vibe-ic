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
    ("Acceptance requires only a cost estimate for scan insertion.", "UNDETERMINED"),
    ("Scan insertion is mandatory.\n\nWhether this revision includes scan is still undecided.", "UNDETERMINED"),
    ("The chip shall include scan; the number of chains may be chosen by implementation.", "REQUIRED"),
    ("Scan insertion is optional.\n\nWe have not decided whether to include it in this delivery.", "UNDETERMINED"),
    ("Do not deliver DFT in the implementation.", "NOT_REQUIRED"),
    ("Do not provide production ATPG patterns.", "NOT_REQUIRED"),
    ("Don't include scan in the delivered netlist.", "NOT_REQUIRED"),
    ("Scan chains shall not be present in the delivered design.", "NOT_REQUIRED"),
    ("本次交付不应包含扫描链。", "NOT_REQUIRED"),
    ("# Tutorial\n## Test structure\nThe device shall include DFT.", "NOT_REQUIRED"),
    ("Design for testability scope remains unresolved.", "UNDETERMINED"),
    ("Please provide a scan-inserted netlist for the delivered device.", "REQUIRED"),
    ("本芯片须具备DFT能力。", "REQUIRED"),
    ("本次不交付ATPG结果。", "NOT_REQUIRED"),
    ("DFT方案待定。", "UNDETERMINED"),
    ("Evaluate the cost of scan insertion.", "UNDETERMINED"),
    ("Manufacturing test shall exercise functional startup.", "UNDETERMINED"),
    ("Scan insertion is optional. We have not decided whether to include it.", "UNDETERMINED"),
    ("Remove DFT from the delivery scope.", "NOT_REQUIRED"),
    ("Scan insertion is required, but DFT is excluded.", "UNDETERMINED"),
    ("Scan logic shall be inserted and must not affect functional mode.", "REQUIRED"),
])
def test_source_review_does_not_invent_delivered_dft(tmp_path, text, status):
    fields = extractor.extract_dft_scan_topology(project(tmp_path, text))
    assert fields is not None
    assert fields["dft_intent_status"] == status
    assert fields["dft_present"] is (True if status == "REQUIRED" else False if status == "NOT_REQUIRED" else None)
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
