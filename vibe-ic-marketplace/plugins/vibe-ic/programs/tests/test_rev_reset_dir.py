import json, phase1_doc_one_shot_runner as D
def test_output_named_like_domain_reset_is_not_a_reset(tmp_path):
    docs = tmp_path / "phase1/generated_docs"; docs.mkdir(parents=True)
    (docs / "L9_INTEGRATION_SPEC.json").write_text(json.dumps({"top_module": "t", "top_ports": [
        {"name": "rst_ni", "direction": "input"}, {"name": "rst_sync_n", "direction": "output"}]}))
    D._post_emit_mirror_clock_resets_to_l9_v1_6_311(tmp_path)
    l9 = json.loads((docs / "L9_INTEGRATION_SPEC.json").read_text())
    assert {r["name"] for r in l9.get("resets", [])} == {"rst_ni"}, l9.get("resets")
