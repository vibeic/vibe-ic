from decimal import Decimal
from pathlib import Path

import pytest

from ate_pattern_gen import vcd_changes
from psm_window_select import rank_inputs, selected_activity


def trace(path):
    path.write_text('''$timescale 1ns $end
$scope module tb $end
$scope module dut $end
$var wire 1 ! clock $end
$var wire 4 # data $end
$upscope $end
$upscope $end
$enddefinitions $end
#0
0!
b0011 #
#10
1!
#80
b1010 #
#90
0!
#100
''')
    return path


def test_native_selection_retains_late_interval_snapshot_and_duration(tmp_path):
    waveform=trace(tmp_path/'input.vcd')
    env,info=rank_inputs(waveform,'tb/dut',Decimal('10'),tmp_path/'ranking',context_periods=1)
    assert env['_VIBEIC_RANK_PERIODS']=='10'
    assert env['_VIBEIC_RANK_PERIOD_TICKS']=='10'
    (tmp_path/'ranking/selected.tsv').write_text('9\t10\n')
    selected=selected_activity(info,tmp_path/'ranking')
    row=selected['windows'][0]
    assert (row['begin_tick'],row['end_tick'])==(80,100)
    changes=list(vcd_changes(Path(row['vcd']),{'!','#'}))
    assert changes[0]==(0,{'!':'1','#':'1010'})
    assert changes[1:]==[(10,{'!':'0'}),(20,{})]


def test_quiet_selected_interval_has_native_initial_state_and_stop(tmp_path):
    waveform=trace(tmp_path/'input.vcd')
    _,info=rank_inputs(waveform,'tb/dut',10,tmp_path/'ranking',context_periods=1)
    (tmp_path/'ranking/selected.tsv').write_text('5\t6\n')
    row=selected_activity(info,tmp_path/'ranking')['windows'][0]
    assert list(vcd_changes(Path(row['vcd']),{'!','#'}))==[(0,{'!':'1','#':'0011'}),(30,{})]


def test_selected_context_overlaps_are_merged_without_omitting_tail(tmp_path):
    waveform=trace(tmp_path/'input.vcd')
    _,info=rank_inputs(waveform,'tb/dut',10,tmp_path/'ranking',context_periods=1)
    (tmp_path/'ranking/selected.tsv').write_text('8\t9\n9\t10\n')
    rows=selected_activity(info,tmp_path/'ranking')['windows']
    assert len(rows)==1
    assert (rows[0]['begin_tick'],rows[0]['end_tick'])==(70,100)


def test_missing_native_selection_is_rejected(tmp_path):
    waveform=trace(tmp_path/'input.vcd')
    _,info=rank_inputs(waveform,'tb/dut',10,tmp_path/'ranking',context_periods=1)
    (tmp_path/'ranking/selected.tsv').write_text('')
    with pytest.raises(ValueError,match='selected no interval'):
        selected_activity(info,tmp_path/'ranking')
