from decimal import Decimal
from pathlib import Path
import re
import shlex

import pytest
from librelane.steps import StepException

from ate_pattern_gen import vcd_changes, vcd_header
from psm_activity_current import window_power_tcl


def waveform(path, coefficient=1, unit='ps', *, dense=True):
    path.write_text(f'''$timescale
 {coefficient} {unit}
$end
$scope module unit $end
$scope module dut $end
$var wire 1 ! clock $end
$upscope $end
$upscope $end
$enddefinitions $end
''' + ''.join(f' #{tick}\n{tick % 2}!\n' for tick in (range(81) if dense else (0, 80))))
    return path


def input_path(script):
    return Path(shlex.split(next(line for line in script.splitlines() if line.startswith('read_vcd ')))[-1])


def scale(path):
    text, _ = vcd_header(path, 'unit/dut')
    match = re.fullmatch(r'(\d+)\s*(ps|fs)', text)
    return Decimal(match[1]) * {'ps': Decimal('1e-12'), 'fs': Decimal('1e-15')}[match[2]]


@pytest.mark.parametrize('coefficient,unit', [(1, 'ps'), (10, 'ps'), (100, 'fs')])
@pytest.mark.parametrize('exclude', [(), ('io_pad',)])
def test_dense_ticks_keep_every_event_and_exclusion_at_the_physical_time(tmp_path, coefficient, unit, exclude):
    original = waveform(tmp_path / 'activity.vcd', coefficient, unit)
    seconds = scale(original)
    period_ns = seconds * 1000 / Decimal('1e-9')
    script, profile = window_power_tcl(original, 'unit/dut', 1.8, period_ns, 100, tmp_path,
                                     exclude_instances=exclude)
    refined = input_path(script)
    assert scale(refined) == seconds / 10
    assert [(tick * scale(refined), values) for tick, values in vcd_changes(refined, {'!'})] == [
        (tick * seconds, values) for tick, values in vcd_changes(original, {'!'})]
    assert Decimal(profile['duration_s']) == 80 * seconds
    assert profile['windows'] == 8
    assert ('if {$name in {io_pad}} {continue}' in script) == bool(exclude)
    cuts = re.search(r'foreach \{begin end\} \{([^}]+)\}', script)[1].split()
    events = {tick for tick, _ in vcd_changes(refined, set())}
    assert not ({int(tick) for tick in cuts[1:-1]} & events)


def test_sparse_trace_keeps_the_original_native_input(tmp_path):
    original = waveform(tmp_path / 'activity.vcd', dense=False)
    script, _ = window_power_tcl(original, 'unit/dut', 1.8, 1, 100, tmp_path)
    assert input_path(script) == original


def test_no_finer_standard_precision_is_explicitly_unmeasured(tmp_path):
    original = waveform(tmp_path / 'activity.vcd', 1, 'fs')
    with pytest.raises(StepException, match='NOT_MEASURED:.*no finer standard'):
        window_power_tcl(original, 'unit/dut', 1.8, Decimal('0.001'), 100, tmp_path)


def test_idle_intervals_keep_every_grid_step_with_fewer_native_power_queries(tmp_path):
    original=waveform(tmp_path/'idle.vcd',dense=False)
    script,profile=window_power_tcl(original,'unit/dut',1.8,1,100,tmp_path)
    assert profile['windows']==8
    assert profile['power_intervals']==3
    spans=list(map(int,re.search(r'set spans \{([^}]+)\}',script)[1].split()))
    assert sum(spans)==profile['windows']
    assert spans==[1,6,1]


def test_idle_rounding_widths_are_not_averaged_between_native_grid_steps(tmp_path):
    original=waveform(tmp_path/'idle.vcd',dense=False)
    original.write_text(original.read_text().replace('#80','#83'))
    script,profile=window_power_tcl(original,'unit/dut',1.8,1,100,tmp_path)
    cuts=list(map(int,re.search(r'foreach \{begin end\} \{([^}]+)\}',script)[1].split()))
    spans=list(map(int,re.search(r'set spans \{([^}]+)\}',script)[1].split()))
    assert sum(spans)==profile['windows']==9
    assert cuts[0]==0 and cuts[-1]==83
    assert all((end-begin)/span in (9,10) for begin,end,span in zip(cuts[::2],cuts[1::2],spans))
