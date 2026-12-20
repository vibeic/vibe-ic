"""A recorded implementation decision adds scan only where the documents declare no chain."""
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from l20_dft_scan_topology_extract import DECISIONS_REL, extract_dft_scan_topology  # noqa: E402

DENIAL = "- This revision has no scan chain and no DFT insertion is requested.\n"
DECISION = {"dft": {"reason": "Declared >= 98 % stuck-at; functional set grades below it; not requested is not forbidden.",
                    "scan_chains": [{"scan_enable": "scan_en", "scan_in": "scan_in", "scan_out": "scan_out",
                                     "clock": "clk"}],
                    "test_mode": {"reset": {"signal": "rst", "shift_value": 0},
                                  "functional_values": {"scan_en": 0}}}}
DOCUMENTED = ("## Production test\n\nThis revision requires production test by full scan.\nProvide one serial scan chain.\n"
              "The scan enable is `se`. The scan input is `si`. The scan output is `so`.\n"
              "Use the functional `clk` pin as the scan shift and capture clock.\n"
              "During scan shifting, hold the active-high functional reset `rst` at 0.\n")


def _project(tmp_path, body, decision=DECISION):
    docs = tmp_path / "input/docs"
    docs.mkdir(parents=True)
    (docs / "spec.md").write_text(f"# Chip\n\nA chip.\n\n{body}")
    if decision is not None:
        (tmp_path / DECISIONS_REL).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / DECISIONS_REL).write_text(json.dumps(decision))
    return extract_dft_scan_topology(tmp_path)


def test_without_a_decision_the_documents_alone_decide(tmp_path):
    assert _project(tmp_path, "## Production test\n\n" + DENIAL, decision=None)["dft_intent_status"] == "NOT_REQUIRED"


def test_a_decision_adds_the_chain_with_its_reason_where_the_documents_declare_none(tmp_path):
    found = _project(tmp_path, "## Production test\n\n" + DENIAL)
    assert found["dft_intent_status"] == "REQUIRED" and found["scan_required"] is True
    (chain,) = found["scan_chains"]
    assert {k: chain[k] for k in ("scan_enable", "scan_in", "scan_out", "clock")} == DECISION["dft"]["scan_chains"][0]
    assert chain["source"] == DECISIONS_REL + "#/dft"
    assert found["test_mode"]["reset"] == {"signal": "rst", "shift_value": 0}
    assert found["test_mode"]["functional_values"] == {"scan_en": 0}
    assert found["scan_decision"]["by"] == "implementation decision"
    assert found["scan_decision"]["reason"] == DECISION["dft"]["reason"]


def test_a_chain_the_documents_declare_always_wins(tmp_path):
    found = _project(tmp_path, DOCUMENTED)
    assert [chain.get("scan_enable") for chain in found["scan_chains"]] == ["se"]
    assert "scan_decision" not in found


def test_a_decision_without_reason_or_chain_is_refused_visibly(tmp_path):
    bad = {"dft": {**DECISION["dft"], "reason": " "}}
    found = _project(tmp_path, "## Production test\n\n" + DENIAL, decision=bad)
    assert found["dft_intent_status"] == "NOT_REQUIRED" and not found["scan_chains"]
    assert "no reason" in found["scan_decision_refused"]


def test_a_decision_without_the_functional_scan_enable_level_is_refused(tmp_path):
    bad = {"dft": {**DECISION["dft"], "test_mode": {"reset": {"signal": "rst", "shift_value": 0}}}}
    found = _project(tmp_path, "## Production test\n\n" + DENIAL, decision=bad)
    assert not found["scan_chains"] and "functional level of the scan enable" in found["scan_decision_refused"]


def test_a_record_holding_only_other_decisions_is_silent(tmp_path):
    found = _project(tmp_path, "## Production test\n\n" + DENIAL, decision={"reset_test": {"reason": "<reason>"}})
    assert found["dft_intent_status"] == "NOT_REQUIRED" and "scan_decision_refused" not in found
