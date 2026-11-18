"""Retain operating activity after the input-declared initial reset release."""
import json
from pathlib import Path

from librelane.steps import StepException

from ate_pattern_gen import vcd_changes, vcd_header
from psm_native_capacitance import _normal, _vcd_slots


def after_initial_reset(project, activity, destination):
    layer = Path(project) / 'phase1/generated_docs/L8_TIMING_WAVEFORM.json'
    document = json.loads(layer.read_text()) if layer.is_file() else {}
    contract = document.get('clock_and_reset_waveform')
    resets = contract.get('resets') if isinstance(contract, dict) else None
    if not isinstance(resets, list) or not resets:
        raise StepException('NOT_MEASURED: design input declares no reset/init analysis interval; electrical startup cannot be omitted')
    waveform = Path(activity['vcd'])
    slots = _vcd_slots(waveform, activity['scope'])
    records, declarations = [], []
    for index, reset in enumerate(resets):
        if not isinstance(reset, dict):
            raise StepException('NOT_MEASURED: design reset/init analysis interval declaration is unreadable')
        name, polarity = reset.get('name'), reset.get('polarity')
        if not name or polarity not in ('active_low', 'active_high'):
            raise StepException('NOT_MEASURED: design reset declaration has no explicit name/polarity for an analysis interval')
        slot = slots.get(_normal(name))
        if slot is None or slot[2] != 1:
            raise StepException(f'NOT_MEASURED: declared reset {name} is not observed as a scalar in the DUT activity')
        records.append({'name': name, 'tag': slot[0], 'asserted': '0' if polarity == 'active_low' else '1',
                        'previous': None, 'release': None})
        declarations.append({'file': str(layer), 'field': f'clock_and_reset_waveform.resets[{index}]',
                             'name': name, 'polarity': polarity})
    end = None
    for tick, updates in vcd_changes(waveform, {row['tag'] for row in records}):
        end = tick
        for row in records:
            if row['release'] is not None or row['tag'] not in updates:
                continue
            value = updates[row['tag']]
            if row['previous'] is None:
                if value in ('0', '1'):
                    if value != row['asserted']:
                        raise StepException(f"NOT_MEASURED: declared reset {row['name']} has no initial assertion before operation")
                    row['previous'] = value
            elif value not in ('0', '1'):
                raise StepException(f"NOT_MEASURED: initial reset release for {row['name']} is electrically unknown")
            elif value != row['asserted']:
                row['release'] = tick
    if any(row['release'] is None for row in records):
        raise StepException('NOT_MEASURED: activity has no observed release of every input-declared initial reset')
    begin = max(row['release'] for row in records)
    if end is None or end <= begin:
        raise StepException('NOT_MEASURED: input-declared reset release leaves no operating activity')
    rebase(waveform, begin, None, destination)
    interval = {'kind': 'after_input_declared_initial_reset_release', 'source_vcd': str(waveform),
                'source_timescale': vcd_header(waveform, activity['scope'])[0],
                'begin_tick': begin, 'end_tick': end,
                'reset_releases': {row['name']: row['release'] for row in records},
                'declarations': declarations, 'bench': activity.get('tb')}
    derived = dict(activity, vcd=str(destination), analysis_interval=interval)
    if activity.get('simulation_end_s') is not None and activity.get('vcd_sha256'):
        from sim_activity_dump import waveform_sha256
        import re
        from decimal import Decimal
        match = re.fullmatch(r'(\d+)\s*(s|ms|us|ns|ps|fs)', interval['source_timescale'])
        tick = Decimal(match[1]) * Decimal({'s':'1','ms':'1e-3','us':'1e-6','ns':'1e-9','ps':'1e-12','fs':'1e-15'}[match[2]])
        derived['simulation_end_s'] = str(Decimal(str(activity['simulation_end_s'])) - begin*tick)
        derived['vcd_sha256'] = waveform_sha256(destination)
    return derived


def rebase(waveform, begin, end, destination):
    """Write the trace from tick `begin` (to `end`, else the end) with time starting at 0.

    The first timestamp carries every signal's value at `begin`, so the cut starts from
    the native state, not from unknowns."""
    last = None
    for last, _ in vcd_changes(Path(waveform), set()):
        pass
    if last is None or begin < 0 or begin >= last or (end is not None and not begin < end <= last):
        raise StepException('NOT_MEASURED: requested VCD interval extends beyond the observed source')
    header, widths = [], {}
    with Path(waveform).open() as stream:
        for line in stream:
            header.append(line)
            words = line.split()
            if words[:1] == ['$var']:
                widths[words[3]] = int(words[2])
            if words[:1] == ['$enddefinitions']:
                break
    snapshot = {}
    started = False
    ended = False
    with Path(destination).open('w') as output:
        output.write(''.join(header))
        for tick, updates in vcd_changes(Path(waveform), set(widths)):
            if end is not None and tick > end:
                break
            if tick <= begin:
                snapshot.update(updates)
                continue
            if not started:
                if snapshot.keys() != widths.keys():
                    raise StepException('NOT_MEASURED: native VCD has no complete boundary snapshot')
                output.write('#0\n$dumpvars\n')
                for tag, value in snapshot.items():
                    output.write((value + tag if widths[tag] == 1 else 'b' + value + ' ' + tag) + '\n')
                output.write('$end\n')
                started = True
            output.write(f'#{tick - begin}\n')
            for tag, value in updates.items():
                output.write((value + tag if widths[tag] == 1 else 'b' + value + ' ' + tag) + '\n')
            ended = tick == end
        if end is not None:
            if not started:
                if snapshot.keys() != widths.keys():
                    raise StepException('NOT_MEASURED: native VCD has no complete boundary snapshot')
                output.write('#0\n$dumpvars\n')
                for tag, value in snapshot.items():
                    output.write((value + tag if widths[tag] == 1 else 'b' + value + ' ' + tag) + '\n')
                output.write('$end\n')
            if not ended:
                output.write(f'#{end - begin}\n')
