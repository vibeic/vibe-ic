from decimal import Decimal
from pathlib import Path
import hashlib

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


def ranked(waveform, directory):
    activity = {'vcd_sha256': hashlib.sha256(waveform.read_bytes()).hexdigest(), 'simulation_end_s': '1e-7'}
    result = rank_inputs(waveform, 'tb/dut', Decimal('10'), directory,
                         context_periods=1, activity=activity)
    (directory/'probes.tsv').write_text('begin_tick\tend_tick\ttotal_w\n' +
        ''.join(f'{i*10}\t{(i+1)*10}\t0.001\n' for i in range(10)) + '# complete 10\n')
    return result


def test_native_selection_retains_late_interval_snapshot_and_duration(tmp_path):
    waveform=trace(tmp_path/'input.vcd')
    env,info=ranked(waveform,tmp_path/'ranking')
    assert env['_VIBEIC_RANK_PERIODS']=='10'
    assert env['_VIBEIC_RANK_PERIOD_TICKS']=='10'
    (tmp_path/'ranking/selected.tsv').write_text('7\t8\n8\t9\n9\t10\n')
    selected=selected_activity(info,tmp_path/'ranking')
    row=selected['windows'][0]
    assert (row['begin_tick'],row['end_tick'])==(60,100)
    changes=list(vcd_changes(Path(row['vcd']),{'!','#'}))
    assert changes[0]==(0,{'!':'1','#':'0011'})
    assert changes[1:]==[(20,{'#':'1010'}),(30,{'!':'0'}),(40,{})]


def test_quiet_selected_interval_is_not_a_dynamic_observation(tmp_path):
    waveform=trace(tmp_path/'input.vcd')
    _,info=ranked(waveform,tmp_path/'ranking')
    (tmp_path/'ranking/selected.tsv').write_text('2\t3\n3\t4\n4\t5\n')
    with pytest.raises(ValueError, match='zero observed DUT activity'):
        selected_activity(info,tmp_path/'ranking')


def test_selected_context_overlaps_are_merged_without_omitting_tail(tmp_path):
    waveform=trace(tmp_path/'input.vcd')
    _,info=ranked(waveform,tmp_path/'ranking')
    (tmp_path/'ranking/selected.tsv').write_text('6\t7\n8\t9\n9\t10\n')
    rows=selected_activity(info,tmp_path/'ranking')['windows']
    assert len(rows)==1
    assert (rows[0]['begin_tick'],rows[0]['end_tick'])==(50,100)


def test_missing_native_selection_is_rejected(tmp_path):
    waveform=trace(tmp_path/'input.vcd')
    _,info=ranked(waveform,tmp_path/'ranking')
    (tmp_path/'ranking/selected.tsv').write_text('')
    with pytest.raises(ValueError,match='selected no interval'):
        selected_activity(info,tmp_path/'ranking')
