"""A routed setup failure gets one delay-oriented synthesis trial.

Measured on one authored datapath (same RTL, same window, same 25.9 ns limit):
the default area mapping rebuilt a wide parallel-prefix adder, written as its
own module, as a word-long majority-gate ripple, and routed slow-corner setup
failed. Under the delay mapping the worst path had no majority chain and every
corner met setup. Level 1/2 exploration had only an AREA 2 synthesis move, so
it could not find that arm. These tests pin the trigger and its bounds; adoption
remains the ordinary native measurement against the original limits.
"""
from __future__ import annotations

import json


def _activity(**extra):
    return {"steps": ["Yosys.Synthesis", "OpenROAD.GlobalPlacement"], **extra}


def test_the_two_delay_scripts_are_both_proposed_because_neither_wins_everywhere():
    """Measured: DELAY 1 closed one datapath and was worse than the area mapping on
    another (pre-layout slow-corner setup -80.8 ns against -70.7 ns for the area
    mapping), where DELAY 4 left -2.0 ns; on a second design the area mapping
    left -1.46 ns, DELAY 1 -1.18 ns and DELAY 4 +2.54 ns. Proposing only one
    would send half the designs to the wrong script, and DELAY 4 goes first."""
    from flow_ppa_variants import native_candidates
    import tempfile, pathlib
    with tempfile.TemporaryDirectory() as tmp:
        named = dict(native_candidates(pathlib.Path(tmp), {}, {"SYNTH_STRATEGY": "AREA 0"}, level=1,
                                       activity=_activity(setup_violated=True)))
    assert {named["synthesis_delay"]["SYNTH_STRATEGY"], named["synthesis_delay_4"]["SYNTH_STRATEGY"]} == {"DELAY 1", "DELAY 4"}


def test_native_activity_records_the_final_routed_setup_result():
    from flow_explore import native_activity
    pre_layout_then_routed = [{"native_metrics": {"timing__setup__ws": -112.6}},
                              {"native_metrics": {"timing__setup__ws": -4.7}}]
    assert native_activity(pre_layout_then_routed)["setup_violated"] is True
    closed = [{"native_metrics": {"timing__setup__ws": -112.6}},
              {"native_metrics": {"timing__setup__ws": 0.0}}]
    assert native_activity(closed)["setup_violated"] is False
    assert "setup_violated" not in native_activity([{"native_metrics": {}}])


def test_a_setup_failure_proposes_one_delay_synthesis_trial(tmp_path):
    from flow_ppa_variants import native_candidates
    resolved = {"SYNTH_STRATEGY": "AREA 0"}
    for level, budget in ((1, 7), (2, 24)):
        candidates = native_candidates(tmp_path, {}, resolved, level=level,
                                       activity=_activity(setup_violated=True))
        named = dict(candidates)
        assert named["synthesis_delay"] == {"SYNTH_STRATEGY": "DELAY 1"}, level
        assert sum(name == "synthesis_delay" for name, _ in candidates) == 1
        assert named["synthesis_delay_4"] == {"SYNTH_STRATEGY": "DELAY 4"}, level
        assert sum(name == "synthesis_delay_4" for name, _ in candidates) == 1
        names = [name for name, _ in candidates]
        assert names.index("synthesis_delay_4") < names.index("synthesis_delay"), level
        assert len(candidates) <= budget
    level1 = dict(native_candidates(tmp_path, {}, resolved, level=1,
                                    activity=_activity(setup_violated=True)))
    assert level1["synthesis_area_2"] == {"SYNTH_STRATEGY": "AREA 2"}


def test_no_delay_trial_without_a_measured_setup_failure(tmp_path):
    from flow_ppa_variants import native_candidates
    resolved = {"SYNTH_STRATEGY": "AREA 0"}
    for activity in (_activity(), _activity(setup_violated=False)):
        for level in (0, 1, 2):
            proposed = dict(native_candidates(
                tmp_path, {}, resolved, level=level, activity=activity))
            assert "synthesis_delay" not in proposed and "synthesis_delay_4" not in proposed
    no_synthesis = {"steps": ["OpenROAD.GlobalPlacement"], "setup_violated": True}
    assert "synthesis_delay" not in dict(native_candidates(
        tmp_path, {}, resolved, level=1, activity=no_synthesis))


def test_a_delay_mapping_or_a_document_pin_is_left_alone(tmp_path):
    from flow_ppa_variants import native_candidates
    activity = _activity(setup_violated=True)
    already = native_candidates(tmp_path, {}, {"SYNTH_STRATEGY": "DELAY 3"}, level=1, activity=activity)
    assert "synthesis_delay" not in dict(already) and "synthesis_delay_4" not in dict(already)
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L19_CONSTRAINTS_PDK.json").write_text(json.dumps({"fields": {
        "constraint_declarations": [{"kind": "flow_setting", "token": "SYNTH_STRATEGY",
                                     "value": "AREA 0"}]}}))
    pinned = native_candidates(tmp_path, {}, {"SYNTH_STRATEGY": "AREA 0"}, level=2, activity=activity)
    assert all("SYNTH_STRATEGY" not in settings for _, settings in pinned)
