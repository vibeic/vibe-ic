"""flow/rtl_conventions.json#reset_port_naming: rst_<domain>_n[i] is an active-low reset."""

import json

import phase1_doc_one_shot_runner as D


def derive(tmp_path, names):
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L9_INTEGRATION_SPEC.json").write_text(json.dumps({
        "top_module": "aes", "top_ports": [{"name": n, "direction": "input"} for n in names]}))
    D._post_emit_mirror_clock_resets_to_l9_v1_6_311(tmp_path)
    l9 = json.loads((docs / "L9_INTEGRATION_SPEC.json").read_text())
    return {r["name"]: (r["polarity"], r["semantic_provenance"]["polarity"]["rule"]) for r in l9.get("resets", [])}


def test_domain_resets_follow_the_convention_and_primary_keeps_its_rule(tmp_path):
    resets = derive(tmp_path, ["clk_i", "rst_ni", "rst_edn_ni", "rst_shadowed_ni", "rst_aon_n", "tl_i"])
    assert resets == {
        "rst_ni": ("active_low", "reset_port_name_polarity"),
        "rst_edn_ni": ("active_low", "reset_port_naming"),
        "rst_shadowed_ni": ("active_low", "reset_port_naming"),
        "rst_aon_n": ("active_low", "reset_port_naming"),
    }


def test_names_outside_the_convention_are_not_resets(tmp_path):
    resets = derive(tmp_path, ["rst_ni", "reset_value_i", "rst_count_o", "first_ni", "Rst_EDN_ni"])
    assert set(resets) == {"rst_ni"}


def test_convention_table_cites_its_sources():
    from pathlib import Path
    table = json.loads((Path(D.__file__).resolve().parents[1] / "flow/rtl_conventions.json").read_text())
    rule = table["reset_port_naming"]
    assert rule["polarity"] == "active_low" and rule["sources"] and rule["authority"]
