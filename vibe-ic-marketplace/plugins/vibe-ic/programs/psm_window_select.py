"""Prepare validated source intervals selected by native OpenSTA total power."""
from decimal import Decimal, InvalidOperation
from pathlib import Path
import json
import math
import re

from ate_pattern_gen import vcd_changes, vcd_header
from psm_activity_interval import rebase


def trace_details(waveform, scope, activity):
    """Use the existing simulator endpoint/hash, never infer completion from EOF."""
    scale, names = vcd_header(Path(waveform), scope)
    match = re.fullmatch(r'(\d+)\s*(s|ms|us|ns|ps|fs)', scale)
    if not match or not names:
        raise ValueError('Window ranking needs a VCD timescale and DUT scope')
    tick = Decimal(match[1]) * Decimal({'s':'1','ms':'1e-3','us':'1e-6','ns':'1e-9','ps':'1e-12','fs':'1e-15'}[match[2]])
    if int(match[1]) not in (1,10,100):
        raise ValueError('VCD timebase coefficient is not a standard 1, 10 or 100')
    from sim_activity_dump import waveform_sha256
    if not activity or waveform_sha256(waveform) != activity.get('vcd_sha256'):
        raise ValueError('Activity VCD hash is missing or differs from the simulator manifest')
    try:
        stop = Decimal(str(activity.get('simulation_end_s')))
    except InvalidOperation as exc:
        raise ValueError('Activity has no simulator endpoint') from exc
    if not stop.is_finite() or stop <= 0 or activity.get('dump_limit_exceeded'):
        raise ValueError('Activity has no complete positive simulator endpoint')
    last = None
    for stamp, _ in vcd_changes(Path(waveform), set()):
        if last is not None and stamp < last:
            raise ValueError('Activity timestamps are reversed')
        last = stamp
    # Compare at the VCD writer's declared time resolution; real-valued simulator
    # endpoint strings may contain floating-point printing roundoff.
    if last is None or last <= 0 or last != round(stop / tick):
        raise ValueError('VCD stop does not match the simulator endpoint at VCD resolution')
    return scale, names, tick, last


def rank_inputs(waveform, scope, period_ns, directory, *, context_periods, activity=None):
    waveform, directory = Path(waveform), Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    scale, names, tick_s, last = trace_details(waveform, scope, activity)
    try:
        period_ticks = Decimal(str(period_ns)) * Decimal('1e-9') / tick_s
    except InvalidOperation as exc:
        raise ValueError('Window ranking has an invalid clock period') from exc
    if not period_ticks.is_finite() or period_ticks <= 0:
        raise ValueError('Window ranking needs a positive resolved clock period')
    if period_ticks < 1:
        from psm_activity_current import _finer_vcd
        match = re.fullmatch(r'(\d+)\s*(s|ms|us|ns|ps|fs)', scale)
        refined = _finer_vcd(waveform, int(match[1]), match[2], directory)
        from sim_activity_dump import waveform_sha256
        derived = dict(activity, vcd_sha256=waveform_sha256(refined))
        return rank_inputs(refined, scope, period_ns, directory,
                           context_periods=context_periods, activity=derived)
    env = {'_VIBEIC_RANK_VCD': str(waveform), '_VIBEIC_RANK_SCOPE': scope,
           '_VIBEIC_RANK_PERIOD_TICKS': str(period_ticks), '_VIBEIC_RANK_END_TICK': str(last),
           '_VIBEIC_RANK_PERIODS': str(math.ceil(Decimal(last)/period_ticks)),
           '_VIBEIC_RANK_DIRECTORY': str(directory)}
    return env, {'source_vcd': str(waveform), 'timescale': scale,
                 'vcd_sha256': activity['vcd_sha256'], 'simulation_end_s': activity['simulation_end_s'],
                 'source_duration_s': str(last*tick_s), 'vcd_scope':scope, 'end_tick':last,
                 'period_ticks':str(period_ticks), 'clock_period_ns':str(period_ns),
                 'ranking':'native OpenSTA mean total power, three-interval beam refinement',
                 'context_clock_periods_per_side':context_periods, 'probes':str(directory/'probes.tsv')}


def selected_activity(info, directory):
    directory = Path(directory)
    _, names, tick_s, end_tick = trace_details(info['source_vcd'], info['vcd_scope'], info)
    try:
        period = Decimal(info['period_ticks'])
    except InvalidOperation as exc:
        raise ValueError('Invalid selected clock period') from exc
    if not period.is_finite() or period <= 0:
        raise ValueError('Invalid selected clock period')
    lines = (directory/'probes.tsv').read_text().splitlines()
    if not lines or lines[0] != 'begin_tick\tend_tick\ttotal_w' or not re.fullmatch(r'# complete \d+', lines[-1]):
        raise ValueError('Native power probes are missing, malformed or incomplete')
    probes = {}
    for line in lines[1:-1]:
        values = line.split()
        if len(values) != 3:
            raise ValueError('Malformed native power probe')
        begin, end = map(int, values[:2]); watts = float(values[2])
        if not 0 <= begin < end <= end_tick or not math.isfinite(watts) or watts < 0 or (begin,end) in probes:
            raise ValueError('Invalid native power probe interval or power')
        probes[begin,end] = watts
    if not probes or len(probes) != int(lines[-1].split()[-1]):
        raise ValueError('Native power probe count is incomplete')
    selected = [tuple(map(int,line.split())) for line in (directory/'selected.tsv').read_text().splitlines()]
    periods = math.ceil(Decimal(end_tick)/period)
    if len(selected) != min(3, periods) or len(set(selected)) != len(selected):
        raise ValueError('Native power selected no interval or an incomplete/duplicate set')
    ranges = []
    for pair in selected:
        if len(pair) != 2 or not 0 <= pair[0] < pair[1] <= periods or pair[1] != pair[0]+1:
            raise ValueError('Native power ranking returned an invalid selected period')
        first, last = pair
        if (round(first*period), min(end_tick,round(last*period))) not in probes:
            raise ValueError('Selected period has no matching native power probe')
        begin = round(max(0,first-info['context_clock_periods_per_side'])*period)
        end = min(end_tick,round((last+info['context_clock_periods_per_side'])*period))
        ranges.append((begin,end))
    merged=[]
    for begin,end in sorted(ranges):
        if merged and begin<=merged[-1][1]:
            merged[-1]=(merged[-1][0],max(end,merged[-1][1]))
        else:
            merged.append((begin,end))
    transitions = [0] * len(merged)
    known = {}
    for tick, updates in vcd_changes(Path(info['source_vcd']), {tag for tag,_ in names.values()}):
        changed = any(tag in known and known[tag] != value for tag,value in updates.items())
        for index,(begin,end) in enumerate(merged):
            if begin < tick <= end and changed:
                transitions[index] += 1
        known.update(updates)
    if not all(transitions):
        raise ValueError('A selected window has zero observed DUT activity')
    windows=[]
    for index,(begin,end) in enumerate(merged):
        path=directory/f'window-{index}.vcd'
        rebase(Path(info['source_vcd']),begin,end,path)
        windows.append({'index':index,'begin_tick':begin,'end_tick':end,
                        'transitions':transitions[index], 'vcd':str(path)})
    result=dict(info,windows=windows,coverage_complete=merged==[(0,end_tick)],
                measurement_scope='worst of solved windows; unselected windows not solved')
    (directory/'selection.json').write_text(json.dumps(result,indent=2)+'\n')
    return result
