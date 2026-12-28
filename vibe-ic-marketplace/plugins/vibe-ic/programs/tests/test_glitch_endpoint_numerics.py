from itertools import permutations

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


UNBOUNDED = "INF -INF INF -INF"
OVERLAP_ARRIVALS = "ARR a/Y 1 1.9 1 1.9\nARR b/Y 1 1.9 1 1.9\n"
SEPARATED_ARRIVALS = "ARR a/Y 1 1.9 1 1.9\nARR b/Y 12 12.9 12 12.9\n"
UNBOUNDED_ARRIVALS = f"ARR a/Y {UNBOUNDED}\nARR b/Y {UNBOUNDED}\n"


def _sta_output(argv, cwd, arrivals):
    from types import SimpleNamespace

    assert argv[0] == "sta"
    (cwd / "glitch_resolved.sdc").write_text("set_propagated_clock [get_clocks clk]\n")
    return SimpleNamespace(returncode=0, stdout=f"CLK_COUNT 1\nCLK clk 30\n{arrivals}", stderr="")


@pytest.mark.parametrize("arrivals,reading,count", [
    (UNBOUNDED_ARRIVALS, OVERLAP, 1),
    (UNBOUNDED_ARRIVALS, SEPARATED, None),
    (f"ARR a/Y 1 1.9 1 1.9\nARR b/Y {UNBOUNDED}\n", OVERLAP, None),
    (f"ARR a/Y {UNBOUNDED}\n", OVERLAP, None),
    ("ARR a/Y NA 1.9 NA 1.9\nARR b/Y NA 1.9 NA 1.9\n", OVERLAP, None),
    ("ARR a/Y -1e+30 1e+30\nARR b/Y -1e+30 1e+30\n", OVERLAP, None),
    (f"ARR a/Y INF -INF NA NA\nARR b/Y {UNBOUNDED}\n", OVERLAP, None),
    (OVERLAP_ARRIVALS + "ARR b/Y 1\n", OVERLAP, 1),
    ("ARR b/Y 1\n" + OVERLAP_ARRIVALS, OVERLAP, 1),
    (OVERLAP_ARRIVALS + "ARR b/Y 1.0 1.9 1 1.9\n", OVERLAP, 1),
    (OVERLAP_ARRIVALS + "ARR b/Y 12 12.9 12 12.9\n", OVERLAP, None),
    ("ARR b/Y 12 12.9 12 12.9\n" + OVERLAP_ARRIVALS, OVERLAP, None),
    (OVERLAP_ARRIVALS + UNBOUNDED_ARRIVALS, OVERLAP, 1),
    (UNBOUNDED_ARRIVALS + OVERLAP_ARRIVALS, OVERLAP, 1),
    ("ARR a/Y 1.9 1 1.9 1\nARR b/Y 1.9 1 1.9 1\n", OVERLAP, None),
    ("ARR a/Y -INF INF -INF INF\nARR b/Y -INF INF -INF INF\n", OVERLAP, None),
    ("ARR a/Y -1e999 1e999 -1e999 1e999\nARR b/Y -1e999 1e999 -1e999 1e999\n", OVERLAP, None),
    ("ARR \n", OVERLAP, None),
], ids=["both-unbounded", "unbounded-below-limit", "mixed-bounded", "missing-driver",
        "malformed-both", "truncated-both", "malformed-other-edge", "truncated-after-valid",
        "truncated-before-valid", "equivalent-repeat", "contradictory-before-separated",
        "contradictory-after-separated", "bounded-then-unavailable",
        "unavailable-then-bounded", "reversed-finite", "reversed-inf", "overflow", "missing-pin"])
def test_opensta_arrivals_preserve_retained_row_decision(tmp_path, arrivals, reading, count):
    slews = glitch.sta_slews(["fixture.lib"], "fixture.v", "fixture.sdc", "fixture.spef", "top", 1e-9,
                             lambda argv, cwd: _sta_output(argv, cwd, arrivals), tmp_path)
    if arrivals == UNBOUNDED_ARRIVALS:
        assert slews["_windows"] == {pin: {"rise": None, "fall": None} for pin in ("a/Y", "b/Y")}

    case = _case()
    glitch._decide(case, glitch.window_resolve(case, reading, _unexpected, SPEF, slews))
    actual, _ = glitch.row_verdict([glitch.summary([case], 1.8)])
    assert actual == count
    assert case["verdict"] == ("FAIL" if count else "NOT_MEASURED")


def _run_public_arrival_adapter(monkeypatch, tmp_path, arrivals, replay):
    from functools import partial
    import json
    from types import SimpleNamespace

    pytest.importorskip("librelane")
    from flow_ic_checks import DesignFormat, GlitchNoise

    case = _case()
    monkeypatch.delenv("VIBEIC_GLITCH_SHARDS", raising=False)
    monkeypatch.delenv("VIBEIC_GLITCH_JUDGEMENT_SHADOW", raising=False)
    monkeypatch.setattr("flow_native_adapters.Commands.run",
                        lambda self, argv, cwd=None: _sta_output(argv, cwd or self.directory, arrivals))
    monkeypatch.setattr(glitch, "read_liberty",
                        lambda _: {"path": "fixture.lib", "cells": {}, "time_s": 1e-9, "voltage": 1.8})
    monkeypatch.setattr(glitch, "characterizer", lambda *args: _unexpected)
    monkeypatch.setattr(glitch, "analyze_corner",
                        lambda *args, **kwargs: (SPEF, [case], {"stage_seconds": {"openroad": 0.0},
                                                               "linear": {"seconds": 0.0}}))
    monkeypatch.setattr(glitch, "spice_views", lambda *_: ("cells", "models", {}))
    monkeypatch.setattr(glitch, "deck_gap", lambda *_: None)
    monkeypatch.setattr(glitch, "stepped_aggressors", lambda *_: set())
    monkeypatch.setattr(glitch, "simulate_case", lambda *args, **kwargs: OVERLAP if kwargs.get("offsets") is None
                        else replay(kwargs["offsets"]))

    (tmp_path / "fixture/libs.tech/ngspice").mkdir(parents=True)
    config = {"DEFAULT_CORNER": "fixture", "STA_CORNERS": ["fixture"], "PDK_ROOT": tmp_path,
              "PDK": "fixture", "CELL_SPICE_MODELS": ["cells"], "VDD_PIN": "VPWR", "GND_PIN": "VGND",
              "DESIGN_NAME": "fixture"}
    toolbox = SimpleNamespace(get_timing_files_categorized=lambda *_: ([], ["fixture.lib"], [], []),
                              filter_views=lambda *_: ["fixture.spef"])
    step = SimpleNamespace(step_dir=tmp_path, config=config, toolbox=toolbox)
    step.measure = partial(GlitchNoise.measure, step)
    state = {DesignFormat.SPEF: {"fixture": "fixture.spef"}, DesignFormat.NETLIST: "fixture.v",
             DesignFormat.SDC: "fixture.sdc"}
    _, metrics = GlitchNoise.run(step, state)
    return metrics, json.loads((tmp_path / "glitch_noise.json").read_text())


def test_public_adapter_keeps_violation_with_explicit_unbounded_opensta_arrivals(monkeypatch, tmp_path):
    metrics, report = _run_public_arrival_adapter(monkeypatch, tmp_path, UNBOUNDED_ARRIVALS, _unexpected)
    assert metrics.get("glitch__margin_violation__count") == 1
    assert report["verdict"]["status"] == "FAIL"
    (violation,) = report["corners"]["fixture"]["violation_list"]
    assert violation["failing_receivers"][0]["simulated_level_v"] == 0.57407492


def test_public_adapter_keeps_separated_sample_unresolved_after_malformed_repeats(monkeypatch, tmp_path):
    visited = []

    def replay(offsets):
        assert offsets == pytest.approx({"alpha": 0, "beta": 11e-9})
        visited.append(offsets)
        return SEPARATED

    # A numeric overflow must not replace either bounded arrival record.
    arrivals = SEPARATED_ARRIVALS + "ARR a/Y -1e999 1e999 -1e999 1e999\nARR b/Y 12\n"
    metrics, report = _run_public_arrival_adapter(monkeypatch, tmp_path, arrivals, replay)
    assert "glitch__margin_violation__count" not in metrics
    assert report["verdict"]["status"] == "NOT_MEASURED"
    assert report["verdict"]["unresolved_by_reason"] == {"distributed_window_unresolved": 1}
    assert len(visited) == 1



@pytest.mark.parametrize("reverse", [False, True], ids=["duplicate-after", "duplicate-before"])
@pytest.mark.parametrize("arrivals,repeat,count,samples", [
    (OVERLAP_ARRIVALS, "ARR b/Y 1 1.9 12 12.9\n", 1, 0),
    ("ARR a/Y 1 1.9 NA NA\nARR b/Y 12 12.9 NA NA\n", UNBOUNDED_ARRIVALS, None, 1),
    (OVERLAP_ARRIVALS, "ARR b/Y 12 12.9 NA NA\n", None, 0),
], ids=["unused-fall-conflict", "unavailable-repeat", "decision-rise-conflict"])
def test_public_adapter_reconciles_duplicate_arrivals_per_decision_edge(
        monkeypatch, tmp_path, arrivals, repeat, count, samples, reverse):
    visited = []

    def replay(offsets):
        assert offsets == pytest.approx({"alpha": 0, "beta": 11e-9})
        visited.append(offsets)
        return SEPARATED

    transcript = repeat + arrivals if reverse else arrivals + repeat
    metrics, report = _run_public_arrival_adapter(monkeypatch, tmp_path, transcript, replay)
    assert metrics.get("glitch__margin_violation__count") == count
    assert report["verdict"]["status"] == ("FAIL" if count else "NOT_MEASURED")
    assert len(visited) == samples
    if count:
        (violation,) = report["corners"]["fixture"]["violation_list"]
        assert violation["failing_receivers"][0]["simulated_level_v"] == 0.57407492


@pytest.mark.parametrize("rows", [
    pytest.param(order, id=f"{control}-{index}")
    for control, records in (
        ("omitted-fall-conflict", ("1 1.9 1 1.9", "12 12.9")),
        ("omitted-fall-with-stock", ("1 1.9 1 1.9", "12 12.9", UNBOUNDED)),
        ("split-nonfinite", ("INF -INF NA NA", "NA NA INF -INF")),
        ("split-nonfinite-with-overflow", ("INF -INF NA NA", "NA NA INF -INF", "-1e999 1e999 NA NA")),
    )
    for index, order in enumerate(permutations(records), 1)
])
def test_public_adapter_keeps_incomplete_arrival_evidence_unresolved(monkeypatch, tmp_path, rows):
    alpha = UNBOUNDED if "INF -INF NA NA" in rows else "1 1.9 1 1.9"
    arrivals = f"ARR a/Y {alpha}\n" + "".join(f"ARR b/Y {row}\n" for row in rows)
    metrics, report = _run_public_arrival_adapter(monkeypatch, tmp_path, arrivals, _unexpected)
    assert (report["verdict"]["status"], metrics.get("glitch__margin_violation__count")) == ("NOT_MEASURED", None)
    assert "glitch__margin_violation__count" not in metrics


def test_public_adapter_uses_complete_rise_with_omitted_fall(monkeypatch, tmp_path):
    visits = []

    def replay(offsets):
        assert offsets == pytest.approx({"alpha": 0, "beta": 11e-9})
        visits.append(offsets)
        return SEPARATED

    arrivals = "ARR a/Y 1 1.9\nARR b/Y 12 12.9\n"
    metrics, report = _run_public_arrival_adapter(monkeypatch, tmp_path, arrivals, replay)
    assert (report["verdict"]["status"], metrics.get("glitch__margin_violation__count")) == ("NOT_MEASURED", None)
    assert len(visits) == 1


@pytest.mark.parametrize("reverse", [False, True], ids=["forward", "reverse"])
@pytest.mark.parametrize("rows,count", [
    pytest.param(("ARR a/Y 1 1.9 1 1.9", "ARR b/Y 1 1.9 1 1.9 NA"), None,
                 id="overlong-without-valid-beta"),
    pytest.param(tuple(OVERLAP_ARRIVALS.splitlines()), 1, id="complete-overlap"),
    pytest.param((*OVERLAP_ARRIVALS.splitlines(), "ARR b/Y 12 12.9 12 12.9 NA"), 1,
                 id="overlong-after-valid-window"),
    pytest.param((*UNBOUNDED_ARRIVALS.splitlines(), "ARR b/Y 1 1.9 1 1.9 NA"), 1,
                 id="overlong-with-stock-sentinels"),
    pytest.param((f"ARR a/Y {UNBOUNDED}", f"ARR b/Y {UNBOUNDED} NA"), None,
                 id="overlong-sentinel"),
    pytest.param(("ARR a/Y 1 1.9", "ARR b/Y 1 1.9"), 1, id="complete-rise-only"),
])
def test_public_adapter_bounds_arrival_record_length(monkeypatch, tmp_path, rows, count, reverse):
    order = rows[::-1] if reverse else rows
    metrics, report = _run_public_arrival_adapter(monkeypatch, tmp_path, "\n".join(order) + "\n", _unexpected)
    assert report["verdict"]["status"] == ("FAIL" if count else "NOT_MEASURED")
    assert metrics.get("glitch__margin_violation__count") == count
    if count is None:
        assert "glitch__margin_violation__count" not in metrics
    else:
        (violation,) = report["corners"]["fixture"]["violation_list"]
        (receiver,) = violation["failing_receivers"]
        assert receiver["simulated_level_v"] == 0.57407492
        assert receiver["margin_v"] == 0.390
