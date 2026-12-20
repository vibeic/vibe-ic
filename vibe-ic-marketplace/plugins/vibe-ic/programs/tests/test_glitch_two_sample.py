"""Standard B's two-sample rule: the all-aligned and linear worst all-alignment decks first; a PASS on those two alone
only when every receiver's higher level of the two x (1 + g_two_sample) + g_align is within its margin, on a PDK the
band's basis measured; else every sample and the decision exactly as before, with the reason recorded. A run (and a
shard merge) whose own every-sample cases show a relative shortfall above the band decides its two-sample PASSes
again with every sample."""
import json

import pytest

import glitch_noise as glitch
from glitch_shards import GlitchShards
from test_glitch_standard_b import CANDIDATE, LEGAL, SCREEN, TEST_ONLY, _case, _declare, _level, _windows

BAND = {"g_two_sample_level_fraction": 0.5, "g_two_sample_pdks": ["gf180mcuD"],
        "g_two_sample_authority": "TEST ONLY - not a declaration"}
# margin 1.0, g_align 0.05: two-sample PASS when level x 1.5 + 0.05 <= 1 (level <= 0.6333). The withdrawn
# margin-fraction key is kept in every test declaration: the rule must ignore it (it allowed level 0.85 here).
TWO = {**TEST_ONLY, **BAND, "g_two_sample_margin_fraction": 0.10}
ALL_FOUR = [None, 2e-9, 1e-10, 2.5e-9]  # all-aligned, window centres, linear worst all, linear worst window


def _tech(tmp_path, pdk="gf180mcuD"):
    path = tmp_path / pdk / "libs.tech" / "ngspice"
    path.mkdir(parents=True, exist_ok=True)
    return path


def test_the_declaration_carries_the_relative_band_with_its_scope_and_authority(tmp_path):
    shipped = glitch.declared_guards()
    assert shipped["g_two_sample_level_fraction"] == 1.0 and shipped["g_two_sample_pdks"] == ["gf180mcuD"]
    assert "basis" in shipped["g_two_sample_authority"].lower() and "g_two_sample_margin_fraction" not in shipped
    entry = {**TEST_ONLY, **BAND}
    assert {k: glitch.declared_guards(_declare(tmp_path, entry))[k] for k in BAND} == BAND
    for bad in ({"g_two_sample_level_fraction": -0.1}, {"g_two_sample_level_fraction": True},
                {"g_two_sample_pdks": []}, {"g_two_sample_pdks": "gf180mcuD"}, {"g_two_sample_pdks": [""]},
                {"g_two_sample_authority": " "}):
        assert glitch.declared_guards(_declare(tmp_path, {**entry, **bad})) is None
    for missing in BAND:  # all three or none
        assert glitch.declared_guards(_declare(tmp_path, {k: v for k, v in entry.items() if k != missing})) is None
    old = glitch.declared_guards(_declare(tmp_path, {**TEST_ONLY, "g_two_sample_margin_fraction": 0.10}))
    assert not any(k.startswith("g_two_sample") for k in old)  # the withdrawn margin band is no declaration


def _deck(levels, crossings=LEGAL, error=None):
    if error:
        return {"error": error, "passes": [{"attempt": "aligned", "retry": False, "reused_probe": False}]}
    return {**_level(0.0, crossings), "receivers_v": dict(levels), "receivers_level_v": dict(levels),
            "receiver_max_v": max(levels.values()) if levels else None}


def _settle(tmp_path, monkeypatch, guards, levels, two_stage=None, *, pdk="gf180mcuD", cases=None, screen=SCREEN):
    """settle() on distributed cases; `levels` {(net, arm, b offset): {receiver: level} or level or "error"}
    (default 0.2 at every receiver); returns ([(case, result)], calls)."""
    spef, slews = _windows()
    monkeypatch.setattr(glitch, "_offset_headroom", lambda workers: True)
    monkeypatch.setattr(glitch, "declared_guards", lambda: guards)
    monkeypatch.setattr(glitch, "screen_tier", lambda *args: (dict(screen), False))
    monkeypatch.setattr(glitch, "deck_gap", lambda *args: None)
    monkeypatch.setattr(glitch, "stepped_aggressors", lambda *args: set())
    calls = []

    def sample(case, *args, offsets=None, shifts=None, timing, numerics, **kwargs):
        arm = "candidate" if numerics.get("no_retry") else "ref_b"
        b = round(offsets["b"], 15) if offsets else None
        calls.append((case["net"], arm, b))
        keys = [f"{r['inst']}/{r['pin']}" for r in case["receivers"]]
        value = levels.get((case["net"], arm, b), 0.2)
        if value == "error":
            return _deck({}, error="ngspice did not complete")
        return _deck(value if isinstance(value, dict) else {k: value for k in keys})

    monkeypatch.setattr(glitch, "simulate_case", sample)
    cases = cases or [{**_case(), "bound_v": 1, "margin_v": 1}]
    pending = [(case, ("key", spef, [{"voltage": 1.8}], slews)) for case in cases]
    out = glitch.settle(pending, cell_sources=[], tech_dir=_tech(tmp_path, pdk), power="VDD", ground="VSS",
                        folder=tmp_path, run=None, seconds=None, workers=2, two_stage=two_stage,
                        prepared_views={"key": (tmp_path, None, None, {})}, collect_records=list)
    results = {index: result for index, result, _, _ in out}
    assert sorted(results) == list(range(len(cases)))  # every case once
    for index, case in enumerate(cases):
        glitch._decide(case, results[index])
    return [(case, results[i]) for i, case in enumerate(cases)], calls


def _one(tmp_path, monkeypatch, guards, levels, two_stage=None, **kw):
    (pair,), calls = _settle(tmp_path, monkeypatch, guards, {("v", *k): v for k, v in levels.items()}, two_stage, **kw)
    return pair[0], pair[1], [c[1:] for c in calls]


def test_two_samples_with_relative_room_pass_alone_and_keep_what_an_audit_needs(tmp_path, monkeypatch):
    case, result, calls = _one(tmp_path, monkeypatch, TWO, {("ref_b", 1e-10): 0.60})
    record = result["standard_b"]
    assert case["verdict"] == "PASS" and record["rule"] == "two_sample"
    assert sorted(b for _, b in calls if b is not None) == [1e-10] and len(calls) == 2  # two decks only
    assert [s["sample"] for s in record["samples"]] == ["all_aligned", "linear_worst_all"]
    assert record["bands_v"] == {"u_r/A": {"g_align_v": 0.05, "g_two_sample_v": pytest.approx(0.30)}}
    band = record["two_sample"]
    assert {k: band[k] for k in BAND} == BAND and record["guards"]["g_two_sample_authority"] == BAND[
        "g_two_sample_authority"]
    skipped = band["skipped"]
    assert skipped["worst_all"] is None or isinstance(skipped["worst_all"], str)
    assert skipped["offsets_win_s"] == SCREEN["offsets_win_s"] and skipped["offsets_all_s"] == SCREEN["offsets_all_s"]
    assert skipped["window_centres_offsets_s"] == pytest.approx({"a": 0.0, "b": 2e-9})  # the skipped sample's offsets
    assert skipped["window_spans_s"] == {"a": [1e-9, 2e-9], "b": [3e-9, 4e-9]}
    assert skipped["legality"] == "OpenSTA arrival windows"
    assert "two-sample rule" in case["verdict_basis"] and "(1 + declared g_two_sample)" in case["verdict_basis"]


@pytest.mark.parametrize("window, verdict", [(0.90, "PASS"), (0.98, "NOT_MEASURED"), (1.05, "FAIL")])
def test_a_level_past_the_relative_band_runs_every_sample_although_the_margin_band_had_room(
        tmp_path, monkeypatch, window, verdict):
    """Review finding 1: 0.70 + 0.05 + 0.10 x margin <= 1 passed two-sample under the withdrawn margin band, while the
    window centres reach `window`. Relative: 0.70 x 1.5 + 0.05 > 1, so every sample runs and decides as before."""
    case, result, calls = _one(tmp_path, monkeypatch, TWO, {("ref_b", 1e-10): 0.70, ("ref_b", 2e-9): window})
    assert case["verdict"] == verdict and len(calls) == len(set(calls))  # none simulated twice
    if verdict == "FAIL":  # the legal window-centre sample decides before the decision tier, exactly as before
        assert "standard_b" not in result and (result.get("alignment") or {}).get("mode") == "timing_window"
        return
    record = result["standard_b"]
    assert sorted(calls, key=str) == sorted([("ref_b", b) for b in ALL_FOUR], key=str)
    assert record["rule"] == "all_samples"
    assert record["two_sample"]["reason"].startswith("receiver u_r/A: two-sample level 0.7 V")
    assert record["bands_v"] == {"u_r/A": {"g_align_v": 0.05}}


def test_outside_the_measured_pdk_every_sample_runs_and_says_why(tmp_path, monkeypatch):
    case, result, calls = _one(tmp_path, monkeypatch, TWO, {("ref_b", 1e-10): 0.30}, pdk="sky130A")
    assert [b for _, b in calls] == ALL_FOUR and case["verdict"] == "PASS"
    assert result["standard_b"]["rule"] == "all_samples"
    assert "PDK sky130A is outside the two-sample basis (gf180mcuD)" in result["standard_b"]["two_sample"]["reason"]


def test_an_all_aligned_level_without_relative_room_runs_every_sample_in_the_old_order(tmp_path, monkeypatch):
    case, result, calls = _one(tmp_path, monkeypatch, TWO, {("ref_b", None): 0.70})
    assert [b for _, b in calls] == ALL_FOUR and case["verdict"] == "PASS"
    assert result["standard_b"]["rule"] == "all_samples"
    assert "all-aligned level at u_r/A leaves no room" in result["standard_b"]["two_sample"]["reason"]


def test_without_the_declaration_nothing_changes(tmp_path, monkeypatch):
    case, result, calls = _one(tmp_path, monkeypatch, TEST_ONLY, {("ref_b", 1e-10): 0.3})
    assert [b for _, b in calls] == ALL_FOUR and case["verdict"] == "PASS"
    assert not {"rule", "bands_v", "two_sample"} & set(result["standard_b"])


# --- negative controls (review (e)); each fails on the margin-band head 180a02b418

def test_an_errored_linear_worst_all_deck_never_passes_and_is_not_simulated_again(tmp_path, monkeypatch):
    case, result, calls = _one(tmp_path, monkeypatch, TWO, {("ref_b", 1e-10): "error"})
    record = result["standard_b"]
    assert case["verdict"] == "NOT_MEASURED" and record["rule"] == "all_samples"
    assert record["two_sample"]["reason"].startswith("the linear_worst_all deck did not complete")
    assert sorted(calls, key=str) == sorted([("ref_b", b) for b in ALL_FOUR], key=str)


def test_a_missing_receiver_level_never_passes(tmp_path, monkeypatch):
    case, result, calls = _one(tmp_path, monkeypatch, TWO, {("ref_b", 1e-10): {"other/A": 0.1}})
    record = result["standard_b"]
    assert case["verdict"] == "NOT_MEASURED" and record["rule"] == "all_samples"
    assert record["two_sample"]["reason"] == "the linear_worst_all deck gave no level at receiver u_r/A"


def _two_receivers():
    case = {**_case(), "bound_v": 1, "margin_v": 1}
    case["receivers"] = [*case["receivers"], {**case["receivers"][0], "inst": "u_s", "node": "s"}]
    return case


def test_a_receiver_the_linear_worst_all_deck_does_not_aim_at_needs_its_own_relative_room(tmp_path, monkeypatch):
    """Review finding 4: the deck is aimed at u_r/A (largest U_all/margin); u_s/A sits at 0.70 in both samples and
    reaches 0.98 in the window centres (all-aligned 0.50 leaves room, so the two decks run). The margin band passed it on two samples; the relative band runs them all."""
    aligned, aimed, high = {"u_r/A": 0.3, "u_s/A": 0.5}, {"u_r/A": 0.35, "u_s/A": 0.70}, {"u_r/A": 0.3, "u_s/A": 0.98}
    (pair,), calls = _settle(tmp_path, monkeypatch, TWO,
                             {("v", "ref_b", None): aligned, ("v", "ref_b", 1e-10): aimed, ("v", "ref_b", 2e-9): high},
                             cases=[_two_receivers()])
    case, result = pair
    assert result["standard_b"]["rule"] == "all_samples" and case["verdict"] == "NOT_MEASURED"
    assert "receiver u_s/A" in result["standard_b"]["two_sample"]["reason"] and len(calls) == 4


def test_an_io_pad_sink_case_presubmits_only_the_decks_it_has_not_run(tmp_path, monkeypatch):
    """The io_sink_nets path pre-submits its linear decks: the linear worst all-alignment deck the two-sample rule
    already ran is reused, never simulated twice, and the record names the pad sink and the reason."""
    screen = {**SCREEN, "io_sink_nets": ["a"]}
    case, result, calls = _one(tmp_path, monkeypatch, TWO, {("ref_b", 1e-10): 0.70}, screen=screen)
    record = result["standard_b"]
    assert sorted(calls, key=str) == sorted([("ref_b", b) for b in ALL_FOUR], key=str)
    assert record["rule"] == "all_samples" and "IO pad cell sink" in record["screen_excluded"]
    assert record["two_sample"]["reason"].startswith("receiver u_r/A") and case["verdict"] == "PASS"


# --- fail closed (leader ruling R4)

def _pair_of_cases():
    first = {**_case(), "bound_v": 1, "margin_v": 1}
    second = {**_case(), "net": "w", "bound_v": 1, "margin_v": 1}
    return [first, second]


def test_a_run_whose_own_cases_exceed_the_band_decides_its_two_sample_passes_again_with_every_sample(
        tmp_path, monkeypatch):
    # v passes on two samples (0.30); w has no room (0.65 x 1.5 + 0.05 > 1) and its window centres sit 52 % above
    # its two samples (0.99 / 0.65 - 1 > 0.5): v is decided again, with every sample, in the same run.
    levels = {("v", "ref_b", 1e-10): 0.30, ("w", "ref_b", None): 0.65, ("w", "ref_b", 1e-10): 0.65,
              ("w", "ref_b", 2e-9): 0.99}
    (v, w), calls = _settle(tmp_path, monkeypatch, TWO, levels, cases=_pair_of_cases())
    record = v[1]["standard_b"]
    assert record["rule"] == "all_samples" and v[0]["verdict"] == "PASS"
    witness = record["two_sample_withdrawn"]["witness"]
    assert witness["net"] == "w" and witness["level_fraction"] == pytest.approx(0.99 / 0.65 - 1)
    assert "decided with every sample" in record["two_sample"]["reason"]
    assert sorted((b for net, _, b in calls if net == "v"), key=str) == sorted([None, None, 1e-10, 1e-10, 2e-9, 2.5e-9], key=str)
    assert w[0]["verdict"] == "NOT_MEASURED" and w[1]["standard_b"]["rule"] == "all_samples"


def test_a_run_within_the_band_keeps_its_two_sample_passes(tmp_path, monkeypatch):
    levels = {("v", "ref_b", 1e-10): 0.30, ("w", "ref_b", None): 0.65, ("w", "ref_b", 1e-10): 0.65,
              ("w", "ref_b", 2e-9): 0.90}
    (v, w), calls = _settle(tmp_path, monkeypatch, TWO, levels, cases=_pair_of_cases())
    assert v[1]["standard_b"]["rule"] == "two_sample" and len([c for c in calls if c[0] == "v"]) == 2
    report = glitch.two_sample_shortfall([v[0], w[0]])
    assert report["level_fraction"] == pytest.approx(0.90 / 0.65 - 1) and report["band"] == 0.5
    assert report["net"] == "w"


def _merge(tmp_path, monkeypatch, records, simulate_missing=None):
    monkeypatch.setattr(glitch, "declared_guards", lambda: TWO)
    cases = _pair_of_cases()
    root = tmp_path / "shards"
    (root / "tier2" / "results").mkdir(parents=True)
    (root / "tier2" / "cases.json").write_text(json.dumps([[[0, 0], [1, 1]]]))
    (root / "tier2" / "results" / "range-0-0-2.json").write_text(json.dumps(
        ["tier2", 0, 0, 2, 2, [[i, r, 1.0, 0.0] for i, r in enumerate(records)]]))
    pending = [(case, ("key", None, [], {})) for case in cases]
    GlitchShards(root).merge("tier2", [(None, None, cases)], pending, {}, 2, simulate_missing=simulate_missing)
    return cases


def _record(rule, levels, verdict="PASS"):
    samples = [{"sample": name, "receivers_level_v": {"u_r/A": level}} for name, level in levels.items()]
    return {"receivers_v": {"u_r/A": max(levels.values())}, "receivers_level_v": {"u_r/A": max(levels.values())},
            "receiver_max_v": max(levels.values()), "passes": [],
            "standard_b": {"tier": "decision", "rule": rule, "verdict": verdict, "samples": samples,
                           "max_level_v": {"u_r/A": max(levels.values())}}}


SHORT = {"all_aligned": 0.65, "linear_worst_all": 0.65, "window_centres": 0.99, "linear_worst_window": 0.6}


def test_a_merged_round_above_the_band_decides_its_two_sample_passes_again_where_decks_can_run(tmp_path, monkeypatch):
    seen = []

    def simulate_missing(pending, collect_records, two_sample_withdrawn):
        seen.append(([case["net"] for case, _ in pending], two_sample_withdrawn["witness"]["net"]))
        collect_records([(0, _record("all_samples", {**SHORT, "window_centres": 0.3}), 2.0, 0.0)])
    two = _record("two_sample", {"all_aligned": 0.3, "linear_worst_all": 0.3})
    v, w = _merge(tmp_path, monkeypatch, [two, _record("all_samples", SHORT, "NOT_MEASURED")], simulate_missing)
    assert seen == [(["v"], "w")] and v["standard_b"]["rule"] == "all_samples"


def test_a_merged_round_above_the_band_without_decks_withdraws_its_two_sample_passes_as_not_measured(
        tmp_path, monkeypatch):
    two = _record("two_sample", {"all_aligned": 0.3, "linear_worst_all": 0.3})
    v, w = _merge(tmp_path, monkeypatch, [two, _record("all_samples", SHORT, "NOT_MEASURED")])
    assert v["verdict"] == "NOT_MEASURED" and "two-sample PASS withdrawn" in v["verdict_basis"]
    assert v["standard_b"]["two_sample_withdrawn"]["witness"]["net"] == "w"
    kept, _ = _merge(tmp_path / "b", monkeypatch, [two, _record("all_samples", {**SHORT, "window_centres": 0.9})])
    assert kept["verdict"] == "PASS" and kept["standard_b"]["rule"] == "two_sample"


def test_a_candidate_two_sample_pass_must_clear_the_relative_guard_and_its_band(tmp_path, monkeypatch):
    band = max(2 * CANDIDATE["candidate_error_v"], 0.01)
    clear = (1.0 - 0.05 - band - 1e-3) / 1.5
    case, result, calls = _one(tmp_path, monkeypatch, TWO, {("candidate", 1e-10): clear}, CANDIDATE)
    record = result["standard_b"]
    assert result["numerics"] == "C2" and record["rule"] == "two_sample" and all(a == "candidate" for a, _ in calls)
    assert record["candidate"]["u_r/A"]["guard_v"] == pytest.approx(0.05 + 0.5 * clear)
    assert "two-sample rule" in case["verdict_basis"] and "C2 candidate" in case["verdict_basis"]
    # inside the band: REF-B decides, again two samples first
    case, result, calls = _one(tmp_path, monkeypatch, TWO, {("candidate", 1e-10): clear + 2e-3}, CANDIDATE)
    assert result["numerics"] == "REF-B" and result["standard_b"]["rule"] == "two_sample"
    assert [b for arm, b in calls if arm == "ref_b"] == [None, 1e-10]
