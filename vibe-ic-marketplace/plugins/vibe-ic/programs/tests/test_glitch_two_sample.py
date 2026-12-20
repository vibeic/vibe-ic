"""Standard B's two-sample rule: the all-aligned and linear worst all-alignment decks first; a PASS on those two alone
only with g_align + g_two_sample clear of every margin, else every sample and the decision exactly as before."""
import pytest

import glitch_noise as glitch
from test_glitch_standard_b import CANDIDATE, LEGAL, SCREEN, TEST_ONLY, _case, _declare, _level, _windows

TWO = {**TEST_ONLY, "g_two_sample_margin_fraction": 0.10}  # margin 1.0: g_align 0.05 + g_two_sample 0.10


def test_the_declaration_carries_g_two_sample(tmp_path):
    assert glitch.declared_guards()["g_two_sample_margin_fraction"] == 0.1  # shipped
    assert glitch.declared_guards(_declare(tmp_path, TWO))["g_two_sample_margin_fraction"] == 0.10
    assert glitch.declared_guards(_declare(tmp_path, {**TWO, "g_two_sample_margin_fraction": -0.01})) is None
    assert "g_two_sample_margin_fraction" not in glitch.declared_guards(_declare(tmp_path, TEST_ONLY))


def _settle(tmp_path, monkeypatch, guards, levels, two_stage=None):
    """settle() on one distributed case; `levels` {(arm, b offset): level} (default 0.2); returns (result, calls)."""
    spef, slews = _windows()
    monkeypatch.setattr(glitch, "_offset_headroom", lambda workers: True)
    monkeypatch.setattr(glitch, "declared_guards", lambda: guards)
    monkeypatch.setattr(glitch, "screen_tier", lambda *args: (dict(SCREEN), False))
    monkeypatch.setattr(glitch, "deck_gap", lambda *args: None)
    monkeypatch.setattr(glitch, "stepped_aggressors", lambda *args: set())
    calls = []

    def sample(*args, offsets=None, shifts=None, timing, numerics, **kwargs):
        arm = "candidate" if numerics.get("no_retry") else "ref_b"
        b = round(offsets["b"], 15) if offsets else None
        calls.append((arm, b))
        return _level(levels.get((arm, b), 0.2), LEGAL)

    monkeypatch.setattr(glitch, "simulate_case", sample)
    case = {**_case(), "bound_v": 1, "margin_v": 1}
    pending = [(case, ("key", spef, [{"voltage": 1.8}], slews))]
    (_, result, _, _), = glitch.settle(pending, cell_sources=[], tech_dir=tmp_path, power="VDD", ground="VSS",
                                       folder=tmp_path, run=None, seconds=None, workers=2, two_stage=two_stage,
                                       prepared_views={"key": (tmp_path, None, None, {})}, collect_records=list)
    glitch._decide(case, result)
    return case, result, calls


ALL_FOUR = [None, 2e-9, 1e-10, 2.5e-9]  # all-aligned, window centres, linear worst all, linear worst window


def test_two_samples_clear_of_both_guards_pass_alone(tmp_path, monkeypatch):
    case, result, calls = _settle(tmp_path, monkeypatch, TWO, {("ref_b", 1e-10): 0.84})
    record = result["standard_b"]
    assert case["verdict"] == "PASS" and record["rule"] == "two_sample"
    assert sorted(b for _, b in calls if b is not None) == [1e-10] and len(calls) == 2  # two decks only
    assert [s["sample"] for s in record["samples"]] == ["all_aligned", "linear_worst_all"]
    assert record["max_level_v"] == {"u_r/A": 0.84}
    assert record["bands_v"] == {"u_r/A": {"g_align_v": 0.05, "g_two_sample_v": pytest.approx(0.10)}}
    assert "two-sample rule" in case["verdict_basis"] and "g_two_sample" in case["verdict_basis"]


@pytest.mark.parametrize("lwa, verdict", [(0.90, "PASS"), (0.96, "NOT_MEASURED"), (1.2, "FAIL")])
def test_otherwise_every_sample_runs_and_decides_as_before(tmp_path, monkeypatch, lwa, verdict):
    case, result, calls = _settle(tmp_path, monkeypatch, TWO, {("ref_b", 1e-10): lwa})
    record = result["standard_b"]
    assert sorted(calls, key=str) == sorted([("ref_b", b) for b in ALL_FOUR], key=str)  # none simulated twice
    assert case["verdict"] == verdict and record["rule"] == "all_samples"
    assert [s["sample"] for s in record["samples"]] == [
        "all_aligned", "window_centres", "linear_worst_all", "linear_worst_window"]
    assert record["bands_v"] == {"u_r/A": {"g_align_v": 0.05}}
    if verdict == "FAIL":
        assert record["decided_by"] == "linear_worst_all"  # its legal witness


def test_an_all_aligned_level_without_room_for_both_guards_runs_every_sample_in_the_old_order(tmp_path, monkeypatch):
    case, result, calls = _settle(tmp_path, monkeypatch, TWO, {("ref_b", None): 0.92})
    assert [b for _, b in calls] == ALL_FOUR and case["verdict"] == "PASS"
    assert result["standard_b"]["rule"] == "all_samples"


def test_without_g_two_sample_nothing_changes(tmp_path, monkeypatch):
    case, result, calls = _settle(tmp_path, monkeypatch, TEST_ONLY, {("ref_b", 1e-10): 0.3})
    assert [b for _, b in calls] == ALL_FOUR and case["verdict"] == "PASS"
    assert "rule" not in result["standard_b"] and "bands_v" not in result["standard_b"]


def test_a_candidate_two_sample_pass_must_clear_both_guards_and_its_band(tmp_path, monkeypatch):
    band = max(2 * CANDIDATE["candidate_error_v"], 0.01)
    clear = 1.0 - 0.05 - 0.10 - band - 1e-3
    case, result, calls = _settle(tmp_path, monkeypatch, TWO, {("candidate", 1e-10): clear}, CANDIDATE)
    record = result["standard_b"]
    assert result["numerics"] == "C2" and record["rule"] == "two_sample" and all(a == "candidate" for a, _ in calls)
    assert record["candidate"]["u_r/A"]["guard_v"] == pytest.approx(0.15)
    assert "two-sample rule" in case["verdict_basis"] and "C2 candidate" in case["verdict_basis"]
    # inside the band: REF-B decides, again two samples first
    case, result, calls = _settle(tmp_path, monkeypatch, TWO, {("candidate", 1e-10): clear + 2e-3}, CANDIDATE)
    assert result["numerics"] == "REF-B" and result["standard_b"]["rule"] == "two_sample"
    assert [b for arm, b in calls if arm == "ref_b"] == [None, 1e-10]



@pytest.mark.parametrize("level, verdict", [(0.84, "PASS"), (0.95, "NOT_MEASURED")])
def test_with_the_shipped_bands_a_two_sample_level_past_g_align_plus_ten_percent_runs_every_sample(
        tmp_path, monkeypatch, level, verdict):
    """Shipped declaration (g_align 0.07, g_two_sample 0.10 of margin): 0.84 + 0.07 + 0.10 > 1, so the remaining
    samples run and the case is decided exactly as today (0.84 + 0.07 <= 1 PASS; 0.95 + 0.07 > 1 NOT_MEASURED)."""
    shipped = glitch.declared_guards()
    case, result, calls = _settle(tmp_path, monkeypatch, shipped, {("ref_b", 1e-10): level})
    assert sorted(calls, key=str) == sorted([("ref_b", b) for b in ALL_FOUR], key=str)
    assert case["verdict"] == verdict and result["standard_b"]["rule"] == "all_samples"
    assert result["standard_b"]["max_level_v"] == {"u_r/A": level}
    today, _, _ = _settle(tmp_path, monkeypatch, {k: v for k, v in shipped.items()
                                                  if k != "g_two_sample_margin_fraction"}, {("ref_b", 1e-10): level})
    assert (today["verdict"], today["reason"]) == (case["verdict"], case["reason"])


def test_the_round_reports_its_own_largest_two_sample_shortfall(tmp_path, monkeypatch):
    # 0.86 + 0.05 + 0.10 > 1: every sample runs; the window centres reach 0.90, 0.04 above the two samples
    case, result, _ = _settle(tmp_path, monkeypatch, TWO, {("ref_b", 1e-10): 0.86, ("ref_b", 2e-9): 0.90})
    assert result["standard_b"]["rule"] == "all_samples" and case["verdict"] == "PASS"
    shortfall = glitch.two_sample_shortfall([case])
    assert shortfall["margin_fraction"] == pytest.approx(0.04) and shortfall["receiver"] == "u_r/A"
    assert shortfall["band"] == 0.10
    two, _, _ = _settle(tmp_path, monkeypatch, TWO, {("ref_b", 1e-10): 0.30})
    assert two["standard_b"]["rule"] == "two_sample" and glitch.two_sample_shortfall([two]) is None
    monkeypatch.setattr(glitch, "_brief", lambda c: {"net": c["net"]})
    assert glitch._standard_b_summary([case])["standard_b"]["two_sample_shortfall"] == shortfall
