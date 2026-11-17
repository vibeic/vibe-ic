"""Prepare source intervals selected by native OpenSTA total power."""
from decimal import Decimal
from pathlib import Path
import json
import math
import re

from ate_pattern_gen import vcd_changes, vcd_header
from psm_activity_interval import rebase


def rank_inputs(waveform, scope, period_ns, directory, *, context_periods):
    waveform, directory = Path(waveform), Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    scale, names = vcd_header(waveform, scope)
    match = re.fullmatch(r'(\d+)\s*(s|ms|us|ns|ps|fs)', scale)
    if not match or not names:
        raise ValueError('Window ranking needs a VCD timescale and DUT scope')
    unit = {'s':'1','ms':'1e-3','us':'1e-6','ns':'1e-9','ps':'1e-12','fs':'1e-15'}[match[2]]
    tick_s = Decimal(match[1]) * Decimal(unit)
    last = None
    for last, _ in vcd_changes(waveform, set()):
        pass
    period_ticks = Decimal(str(period_ns)) * Decimal('1e-9') / tick_s
    if last is None or last <= 0 or period_ticks <= 0:
        raise ValueError('Window ranking needs a positive trace and a resolved clock period')
    if period_ticks < 1:
        from psm_activity_current import _finer_vcd
        refined = _finer_vcd(waveform, int(match[1]), match[2], directory)
        return rank_inputs(refined, scope, period_ns, directory, context_periods=context_periods)
    env = {'_VIBEIC_RANK_VCD': str(waveform), '_VIBEIC_RANK_SCOPE': scope,
           '_VIBEIC_RANK_PERIOD_TICKS': str(period_ticks), '_VIBEIC_RANK_END_TICK': str(last),
           '_VIBEIC_RANK_PERIODS': str(math.ceil(Decimal(last)/period_ticks)),
           '_VIBEIC_RANK_DIRECTORY': str(directory)}
    return env, {'source_vcd': str(waveform), 'timescale': scale,
                 'source_duration_s': str(last*tick_s), 'vcd_scope':scope, 'end_tick':last,
                 'period_ticks':str(period_ticks), 'clock_period_ns':str(period_ns),
                 'ranking':'native OpenSTA mean total power, three-interval beam refinement',
                 'context_clock_periods_per_side':context_periods, 'probes':str(directory/'probes.tsv')}


def selected_activity(info, directory):
    directory = Path(directory)
    period = Decimal(info['period_ticks'])
    ranges = []
    for line in (directory/'selected.tsv').read_text().splitlines():
        first,last = map(int,line.split())
        begin = round(max(0,first-info['context_clock_periods_per_side'])*period)
        end = min(info['end_tick'],round((last+info['context_clock_periods_per_side'])*period))
        if not 0 <= begin < end <= info['end_tick']:
            raise ValueError('Native power ranking returned an invalid source interval')
        ranges.append((begin,end))
    merged=[]
    for begin,end in sorted(ranges):
        if merged and begin<=merged[-1][1]:
            merged[-1]=(merged[-1][0],max(end,merged[-1][1]))
        else:
            merged.append((begin,end))
    if not merged:
        raise ValueError('Native power ranking selected no interval')
    windows=[]
    for index,(begin,end) in enumerate(merged):
        path=directory/f'window-{index}.vcd'
        rebase(Path(info['source_vcd']),begin,end,path)
        windows.append({'index':index,'begin_tick':begin,'end_tick':end,'vcd':str(path)})
    result=dict(info,windows=windows,measurement_scope='worst of solved windows; unselected intervals are not solved')
    (directory/'selection.json').write_text(json.dumps(result,indent=2)+'\n')
    return result
