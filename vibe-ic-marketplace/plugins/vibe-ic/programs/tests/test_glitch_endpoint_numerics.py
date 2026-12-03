import pytest

from test_glitch_two_stage import TS, _deck, _settle


@pytest.mark.parametrize("level,status", [(1.01, "FAIL"), (0.98, "PASS")])
def test_distributed_circuit_uses_ref_b_and_judges_only_the_native_level(monkeypatch, tmp_path, level, status):
    case = {"net": "v", "state": "low", "bound_v": 0.90, "margin_v": 1.0, "verdict": "NOT_MEASURED",
            "reason": "pending", "aggressors": [], "endpoint_gaps": {"source": {"terminals": ["p", "q"]}},
            "receivers": [{"cell": "INV", "inst": "u_r", "pin": "A", "node": "u_r:A",
                           "margin_v": 1.0, "bound_v": 0.90, "state_changing_input": False}]}
    settled, _, calls = _settle(monkeypatch, tmp_path,
                                {"candidate": _deck(0.50), "deck_0000": _deck(level)}, TS, case=case)
    assert [entry[1]["tmax"] for entry in calls] == ["2p"]
    assert settled["simulation"]["numerics"] == "REF-B"
    assert settled["verdict"] == status and not settled["bound_exceeded"]
