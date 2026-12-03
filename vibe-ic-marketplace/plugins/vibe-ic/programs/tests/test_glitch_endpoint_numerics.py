import pytest

from test_glitch_two_stage import TS, _deck, _settle, glitch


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


# Circuit measurements retained from the stock-0.5.22 SKY130 two-aggressor fixture.
# The tests replay the measurements through production logic without launching a tool.
OVERLAP = {
    "receiver_max_v": 0.5740749173234218,
    "receivers_v": {"rx/A": 0.5740749173234218},
    "receivers_level_v": {"rx/A": 0.57407492},
    "aggressor_crossings_s": {"alpha": 6.0666816243503056e-9, "beta": 6.065654103130637e-9},
    "shifts": {"alpha": 0.0, "beta": -8.190273898573274e-12},
}
SEPARATED = {
    "receiver_max_v": 0.2927211373234217,
    "receivers_v": {"rx/A": 0.2927211373234217},
    "receivers_level_v": {"rx/A": 0.29272114},
    "aggressor_crossings_s": {"alpha": 6.070551486456844e-9, "beta": 1.7069157490060903e-8},
}
SPEF = {"nets": {"alpha": {"driver": {"inst": "a", "pin": "Y"}},
                 "beta": {"driver": {"inst": "b", "pin": "Y"}}}}
EARLY = (1e-9, 1.9e-9)
LATE = (12e-9, 12.9e-9)


def _case():
    return {"scope": "core", "net": "victim", "state": "low", "reason": "pending", "verdict": "NOT_MEASURED",
            "margin_v": .390, "margin_basis": "noise margin stated by the design documents",
            "bound_v": 1.8, "peak_v": .380,
            "endpoint_gaps": {"alpha": {"terminals": ["a:Y", "alpha:1"]}},
            "aggressors": [{"net": "alpha", "cc_f": 3e-15}, {"net": "beta", "cc_f": 3e-15}],
            "receivers": [{"cell": "sky130_fd_sc_hd__inv_1", "inst": "rx", "pin": "A", "node": "rx:A",
                           "margin_v": .390, "bound_v": 1.8, "state_changing_input": False}]}


def _timing(windows):
    return {"_windows": windows, "_clocks": {"clk": 30e-9}, "_propagated": {"clk"}}


def _unexpected(*args, **kwargs):
    pytest.fail("our retained measurement must not be generated again")


@pytest.mark.parametrize("slews", [None, {}, _timing({}), _timing({"other/Y": {"rise": EARLY}})],
                         ids=["no-sta", "no-arrivals", "empty-arrivals", "unrelated-arrivals"])
def test_retained_aligned_violation_without_applicable_windows(slews):

    case = _case()
    glitch._decide(case, glitch.window_resolve(case, OVERLAP, _unexpected, SPEF, slews))
    assert case["verdict"] == "FAIL"
    assert case["failing_receivers"][0]["simulated_level_v"] == 0.57407492


@pytest.mark.parametrize("slews", [
    _timing({"a/Y": {"rise": EARLY}}),
    _timing({"a/Y": {"fall": EARLY}}),
    _timing({"a/Y": {"rise": EARLY}, "b/Y": {"rise": None}}),
    _timing({"a/Y": {"rise": "invalid"}}),
    _timing({"a/Y": {"rise": {"lo": 1e-9, "hi": 1.9e-9}}}),
    _timing({"a/Y": {"rise": EARLY}, "b/Y": {"rise": LATE[::-1]}}),
    {"_windows": {"a/Y": {"rise": EARLY}}},
    {"_windows": {"a/Y": {"rise": EARLY}, "b/Y": {"rise": EARLY}},
     "_clocks": {"clk": float("inf")}, "_propagated": {"clk"}},
], ids=["partial", "wrong-edge", "unconstrained", "malformed", "malformed-mapping", "reversed", "unbound-clock", "invalid-period"])
def test_partial_or_invalid_windows_do_not_admit_an_aligned_failure(slews):

    case = _case()
    glitch._decide(case, glitch.window_resolve(case, OVERLAP, _unexpected, SPEF, slews))
    assert case["verdict"] == "NOT_MEASURED"


def test_below_limit_without_windows_does_not_clear_distributed_case():

    case = _case()
    glitch._decide(case, glitch.window_resolve(case, SEPARATED, _unexpected, SPEF, None))
    assert case["verdict"] == "NOT_MEASURED"


@pytest.mark.parametrize("beta,verdict", [(EARLY, "FAIL"), (LATE, "NOT_MEASURED")],
                         ids=["legal-overlap", "legal-separated"])
def test_replay_retained_window_witness(beta, verdict):

    case = _case()
    slews = _timing({"a/Y": {"rise": EARLY}, "b/Y": {"rise": beta}})
    simulate = _unexpected if beta == EARLY else lambda *_: SEPARATED
    glitch._decide(case, glitch.window_resolve(case, OVERLAP, simulate, SPEF, slews))
    assert case["verdict"] == verdict


def test_public_adapter_keeps_sole_retained_no_window_violation(monkeypatch, tmp_path):
    from functools import partial
    import json
    from types import SimpleNamespace

    pytest.importorskip("librelane")
    from flow_ic_checks import DesignFormat, GlitchNoise

    case = _case()
    monkeypatch.delenv("VIBEIC_GLITCH_SHARDS", raising=False)
    monkeypatch.delenv("VIBEIC_GLITCH_JUDGEMENT_SHADOW", raising=False)
    monkeypatch.setattr(GlitchNoise, "prepare", lambda *_: {
        "analysed": [("fixture", SPEF, [case], [{"voltage": 1.8}], ("fixture",), {}, None)],
        "report": {"corners": {}, "stage_seconds": {}}, "extra": {},
        "default": "fixture", "spef_paths": {"fixture": "retained"}, "spice_available": True,
        "settings": {"cell_sources": [], "tech_dir": "fixture", "power": "VPWR", "ground": "VGND",
                     "two_stage": None},
    })
    monkeypatch.setattr(glitch, "spice_views", lambda *_: ("cells", "models", {}))
    monkeypatch.setattr(glitch, "deck_gap", lambda *_: None)
    monkeypatch.setattr(glitch, "stepped_aggressors", lambda *_: set())
    monkeypatch.setattr(glitch, "simulate_case", lambda *args, **kwargs: OVERLAP if kwargs.get("offsets") is None
                        else _unexpected())
    monkeypatch.setattr("flow_native_adapters.Commands.run", _unexpected)

    step = SimpleNamespace(step_dir=tmp_path, config={})
    step.measure = partial(GlitchNoise.measure, step)
    _, metrics = GlitchNoise.run(step, {DesignFormat.SPEF: {"fixture": "retained"}})
    report = json.loads((tmp_path / "glitch_noise.json").read_text())
    assert metrics.get("glitch__margin_violation__count") == 1
    assert report["verdict"]["status"] == "FAIL"
    (violation,) = report["corners"]["fixture"]["violation_list"]
    assert violation["failing_receivers"][0]["simulated_level_v"] == 0.57407492
