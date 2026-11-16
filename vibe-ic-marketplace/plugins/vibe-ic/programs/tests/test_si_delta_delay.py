#!/usr/bin/env python3
"""Plugin SI estimates never substitute for native crosstalk-delay measurements."""
from __future__ import annotations

import sys
from pathlib import Path

_PROGRAMS = Path(__file__).resolve().parents[1]
if str(_PROGRAMS) not in sys.path:
    sys.path.insert(0, str(_PROGRAMS))

import si_signoff_timing_aware as S  # noqa: E402


# A coupled pair victim=*1 / aggressor=*2, high coupling (Cc=0.9, Cg=0.1 => ratio
# 0.9). Built as a pre-parsed SPEF dict (score_delta_delay accepts that shape).
def _spef():
    return {
        "name_map": {"*1": "vic", "*2": "agg"},
        "cg": {"*1": 0.1, "*2": 0.1},
        "cc": {"*1": 0.9, "*2": 0.9},
        "pair_cc": {frozenset(("*1", "*2")): 0.9},
        "net_driver_pins": {"*1": ["vic_drv/X"], "*2": ["agg_drv/X"]},
        "net_load_pins": {"*1": ["ff/D"], "*2": ["ff2/D"]},
        "node_net": {}, "c_unit_pf": 1.0, "delimiter": ":",
    }


def _timing(vic_slack=None, ff2_slack=5.0, overlap=True):
    agg_arr = (1.2, 2.2) if overlap else (10.0, 11.0)
    pins = {
        "vic_drv/X": {"arr_rise_min": 1.0, "arr_rise_max": 2.0,
                      "arr_fall_min": 1.0, "arr_fall_max": 2.0,
                      "slew_rise_max": 0.5, "slew_fall_max": 0.5},
        "agg_drv/X": {"arr_rise_min": agg_arr[0], "arr_rise_max": agg_arr[1],
                      "arr_fall_min": agg_arr[0], "arr_fall_max": agg_arr[1],
                      "slew_rise_max": 0.5, "slew_fall_max": 0.5},
        "ff/D": {"arr_rise_max": 2.0, "arr_fall_max": 2.0},
        "ff2/D": {"arr_rise_max": 2.2, "arr_fall_max": 2.2},
    }
    if vic_slack is not None:
        pins["ff/D"]["slack_max"] = vic_slack
    if ff2_slack is not None:
        pins["ff2/D"]["slack_max"] = ff2_slack
    return {"tool": "OpenSTA", "pins": pins}



import json
import subprocess

import pytest


@pytest.mark.parametrize('slack,other,overlap', [
    (0.3, 5.0, True), (2.0, 5.0, True), (None, None, True),
    (0.01, 0.01, False), (0.1, 0.1, True),
])
def test_delta_delay_numbers_are_estimates_without_verdict(slack, other, overlap):
    result = S.score_delta_delay(_spef(), _timing(slack, other, overlap))
    assert 'verdict' not in result and 'delta_delay_verdict' not in result
    assert result['source'] == 'plugin_formula'
    assert 'estimate' in result['scope'].lower()
    assert 'max_delta_delay_ns' not in result
    if overlap:
        assert result['max_estimated_delta_delay_ns'] == pytest.approx(0.45)
    else:
        assert result['max_estimated_delta_delay_ns'] == 0
        assert result['pairs_decoupled_by_window'] >= 1
    if slack is not None and slack < 0.45 and overlap:
        assert result['estimated_negative_slack_count'] > 0
        for estimate in result['estimated_negative_slack']:
            assert estimate['estimated_post_coupling_slack_ns'] < 0
            assert estimate['estimated_delta_delay_ns'] > 0
            assert 'delta_delay_ns' not in estimate
            assert 'post_coupling_slack_ns' not in estimate


def _files(root):
    spef = root / 'd.spef'
    spef.write_text(
        '*SPEF "ieee 1481-1999"\n*DELIMITER :\n*C_UNIT 1 PF\n'
        '*NAME_MAP\n*1 vic\n*2 agg\n*10 u0\n*11 u1\n'
        '*D_NET *1 1.0\n*CONN\n*I *10:Q O *D dfxtp\n*I *11:D I *D dfxtp\n'
        '*CAP\n1 vic 0.1\n2 vic *2:Q 0.9\n*END\n'
        '*D_NET *2 1.0\n*CONN\n*I *11:Q O *D dfxtp\n*CAP\n1 agg 0.1\n*END\n')
    timing = root / 't.json'
    timing.write_text(json.dumps({'tool': 'OpenSTA', 'pins': {
        'u0/Q': {'arr_rise_max': 2.0, 'arr_fall_max': 2.0,
                 'slew_rise_max': 0.6, 'slew_fall_max': 0.6, 'slack_max': 0.1},
        'u1/D': {'arr_rise_max': 2.0, 'arr_fall_max': 2.0, 'slack_max': 0.1},
        'u1/Q': {'arr_rise_max': 2.1, 'arr_fall_max': 2.1,
                 'slew_rise_max': 0.6, 'slew_fall_max': 0.6, 'slack_max': 5.0},
    }}))
    return spef, timing


def test_public_json_and_report_keep_estimates_and_missing_native_scope(tmp_path):
    spef, timing = _files(tmp_path)
    output, report = tmp_path / 'out.json', tmp_path / 'out.rpt'
    result = S.run_si_signoff_timing_aware(spef, timing, out_json=output, out_rpt=report)
    assert result == json.loads(output.read_text())
    assert 'delta_delay_verdict' not in result
    assert result['native_crosstalk_delay_status'] == 'NOT_MEASURED'
    assert result['delta_delay']['source'] == 'plugin_formula'
    assert result['delta_delay']['max_estimated_delta_delay_ns'] > 0
    text = report.read_text()
    assert 'plugin estimate' in text.lower()
    assert 'NOT_MEASURED' in text
    assert 'GENUINE PASS/FAIL' not in text
    assert 'VIOLATION victim=' not in text


@pytest.mark.parametrize('flags', [[], ['--strict-delta']])
def test_cli_formula_never_exits_as_native_failure(tmp_path, flags):
    spef, timing = _files(tmp_path)
    result = subprocess.run([sys.executable, str(_PROGRAMS / 'si_signoff_timing_aware.py'),
                             'score', *flags, str(spef), str(timing)], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    data = json.loads(result.stdout)
    assert 'delta_delay_verdict' not in data
    assert data['native_crosstalk_delay_status'] == 'NOT_MEASURED'
    assert data['max_estimated_delta_delay_ns'] > 0


def test_tcl_emitter_retains_original_pin_slack():
    tcl = S.build_opensta_si_tcl('lib.lib', 'n.v', 'top', 'c.sdc', 's.spef', 'out.json')
    assert 'report_required' in tcl
    assert 'slack_max' in tcl
    assert 'slack_max' in S.TIMING_JSON_SHAPE['pins']['<pin_full_name>']


@pytest.mark.parametrize('criterion,expected', [
    ({'min': 0.0}, 'NOT_MEASURED'), ({'min': 0.4}, 'FAIL'), ({'max': 0.2}, 'FAIL'),
])
def test_mixed_si_ignores_plugin_verdict_and_keeps_original_limits(tmp_path, monkeypatch, criterion, expected):
    import _mixed_signal_native as native
    (tmp_path / 'timing.json').write_text(json.dumps({
        'tool': 'OpenSTA', 'design': 'top', 'pins': {'endpoint/D': {'slack_max': 0.3}}}))
    monkeypatch.setattr(S, 'run_si_signoff_timing_aware', lambda *args, **kwargs: {
        'delta_delay_verdict': 'FAIL', 'delta_delay': {'source': 'plugin_formula',
            'max_estimated_delta_delay_ns': 0.45}})
    data = {'top': 'top', 'si': {'spef': 'declared.spef', 'vdd_v': 1.8, 'noise_margin_mv': 100,
        'interfaces': [{'pin': 'endpoint/D', 'criteria': [{'metric': 'slack_max', **criterion}]}]}}
    result = native.derive_si(tmp_path, data, tmp_path)
    assert result['verdict'] == expected, result
    assert result['interfaces'][0]['metrics']['slack_max']['measured'] == 0.3
    assert result['coverage']['crosstalk'] == 'NOT_MEASURED'
    assert result['all_interfaces_clean'] is False
    assert 'native_screen' not in result
    assert result['plugin_estimates']['delta_delay']['source'] == 'plugin_formula'
