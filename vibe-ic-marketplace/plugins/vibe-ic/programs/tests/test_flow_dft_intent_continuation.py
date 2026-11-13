"""A prior deterministic layer cannot overrule the current document reader."""
import json
import phase1_doc_one_shot_runner as phase1


def test_prior_settled_program_result_does_not_hide_current_uncertainty(tmp_path, monkeypatch):
    docs = tmp_path / "input/docs"
    docs.mkdir(parents=True)
    text = "The DFT report shall include area estimates."
    (docs / "requirements.md").write_text(text)
    monkeypatch.setitem(phase1.__dict__, "_CLI_PDK", None)
    phase1._emit_l19_to_l23_skeletons(tmp_path)
    path = tmp_path / "phase1/generated_docs/L20_DFT_SCAN_TOPOLOGY.json"
    prior = json.loads(path.read_text())
    prior["fields"].update(dft_intent_status="REQUIRED", dft_present=True)
    prior["extraction_status"] = "EXTRACTED"
    path.write_text(json.dumps(prior))
    phase1._emit_l19_to_l23_skeletons(tmp_path)
    current = json.loads(path.read_text())
    assert current["fields"]["dft_intent_status"] == "UNDETERMINED"
    assert current["fields"]["dft_present"] is None
    assert current["fields"]["dft_intent_evidence"] == prior["fields"]["dft_intent_evidence"]
