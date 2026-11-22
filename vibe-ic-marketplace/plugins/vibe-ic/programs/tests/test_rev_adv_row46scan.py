"""Independent review (row 46 scan decision), inverted: each case must refuse the recorded decision."""
import json

from l20_dft_scan_topology_extract import DECISIONS_REL, extract_dft_scan_topology
from test_l20_scan_implementation_decision import DECISION, DOCUMENTED


def _write(tmp_path, docs, decision_text):
    root = tmp_path / "input/docs"
    root.mkdir(parents=True)
    for name, data in docs.items():
        (root / name).write_bytes(data if isinstance(data, bytes) else data.encode())
    (tmp_path / DECISIONS_REL).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / DECISIONS_REL).write_text(decision_text)
    return extract_dft_scan_topology(tmp_path)


def test_a_decision_does_not_override_a_document_that_forbids_scan(tmp_path):
    found = _write(tmp_path, {"spec.md": "# Chip\n\n## Production test\n\nScan insertion is prohibited in this revision.\n"},
                   json.dumps(DECISION))
    assert "scan_decision" not in found and found["dft_intent_status"] == "NOT_REQUIRED"
    assert "forbid" in found["scan_decision_refused"]


def test_a_decision_does_not_replace_a_documented_chain_when_another_document_is_unreadable(tmp_path):
    found = _write(tmp_path, {"spec.md": "# Chip\n\nA chip.\n\n" + DOCUMENTED, "zz.md": b"\xff\xfe bad utf-8"},
                   json.dumps(DECISION))
    assert found is None   # the documents decide, exactly as without a record


def test_an_unparseable_decision_file_is_refused_visibly(tmp_path):
    found = _write(tmp_path, {"spec.md": "# Chip\n\n## Production test\n\n- This revision has no scan chain and no DFT "
                              "insertion is requested.\n"}, "{not json")
    assert found["dft_intent_status"] == "NOT_REQUIRED"
    assert "unreadable" in found["scan_decision_refused"]


def test_a_decision_file_that_is_not_an_object_is_refused_visibly(tmp_path):
    found = _write(tmp_path, {"spec.md": "# Chip\n\n## Production test\n\n- This revision has no scan chain and no DFT "
                              "insertion is requested.\n"}, json.dumps([DECISION]))
    assert "not an object" in found["scan_decision_refused"] and not found["scan_chains"]
