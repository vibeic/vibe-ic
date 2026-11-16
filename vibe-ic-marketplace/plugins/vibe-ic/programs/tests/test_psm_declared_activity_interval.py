import json

import pytest
from librelane.steps import StepException

from ate_pattern_gen import vcd_changes
from psm_activity_interval import after_initial_reset


def inputs(tmp_path, *, resets=None):
    layer = tmp_path / 'phase1/generated_docs/L8_TIMING_WAVEFORM.json'
    layer.parent.mkdir(parents=True)
    layer.write_text(json.dumps({'clock_and_reset_waveform': {'resets': resets if resets is not None else [
        {'name': 'reset_n', 'polarity': 'active_low'}]}}))
    waveform = tmp_path / 'activity.vcd'
    waveform.write_text('''$timescale 1ps $end
$scope module bench $end
$scope module dut $end
$var wire 1 ! reset_n $end
$var wire 2 " payload [1:0] $end
$upscope $end
$upscope $end
$enddefinitions $end
#0
0!
bx "
#3
b00 "
#10
1!
#15
b01 "
#18
bx "
#20
b10 "
#30
''')
    return {'vcd': str(waveform), 'scope': 'bench/dut', 'tb': 'declared-generated-bench.v'}


def test_reset_release_selects_boundary_not_first_known_or_last_unknown(tmp_path):
    activity = inputs(tmp_path)
    result = after_initial_reset(tmp_path, activity, tmp_path / 'operating.vcd')
    interval = result['analysis_interval']
    assert (interval['begin_tick'], interval['end_tick']) == (10, 30)
    assert list(vcd_changes(result['vcd'], {'!', '"'})) == [
        (0, {'!': '1', '"': '00'}), (5, {'"': '01'}),
        (8, {'"': 'x'}), (10, {'"': '10'}), (20, {})]
    assert interval['reset_releases'] == {'reset_n': 10}
    assert interval['declarations'][0]['field'] == 'clock_and_reset_waveform.resets[0]'


@pytest.mark.parametrize('contract', [None, {}, {'resets': []}])
def test_no_declared_initialization_does_not_select_a_known_window(tmp_path, contract):
    activity = inputs(tmp_path, resets=[])
    layer = tmp_path / 'phase1/generated_docs/L8_TIMING_WAVEFORM.json'
    layer.write_text(json.dumps({'clock_and_reset_waveform': contract}))
    with pytest.raises(StepException, match='design input declares no reset/init analysis interval'):
        after_initial_reset(tmp_path, activity, tmp_path / 'operating.vcd')


def test_already_released_reset_cannot_select_a_later_midworkload_reset(tmp_path):
    activity = inputs(tmp_path)
    path = tmp_path / 'activity.vcd'
    path.write_text(path.read_text().replace('#0\n0!', '#0\n1!').replace('#3\n', '#3\n0!\n'))
    with pytest.raises(StepException, match='no initial assertion before operation'):
        after_initial_reset(tmp_path, activity, tmp_path / 'operating.vcd')


def test_active_high_reset_uses_the_declared_release_edge(tmp_path):
    activity = inputs(tmp_path, resets=[{'name': 'reset_n', 'polarity': 'active_high'}])
    path = tmp_path / 'activity.vcd'
    path.write_text(path.read_text().replace('0!', 'temporary').replace('1!', '0!').replace('temporary', '1!'))
    result = after_initial_reset(tmp_path, activity, tmp_path / 'operating.vcd')
    assert result['analysis_interval']['begin_tick'] == 10
