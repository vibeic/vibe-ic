"""Replay multi-supply cells and map native branch charge onto PSM windows."""
import gzip
import json
import math
import re
from pathlib import Path

from libparse import LibertyParser
from librelane.common import TclUtils
from librelane.steps import StepException

from ate_pattern_gen import _extend, vcd_changes, vcd_header
from lec_post_layout_check import _LibertyFn
from path_spice_tool import supply_voltages
from psm_native_capacitance import _normal, _vcd_slots
from psm_native_pg_characterization import _attributes, _groups, characterize


class UnknownActivityInput(StepException):
    """A native input has no complete electrical voltage stimulus."""


def replay_inputs(native, library, activity, instance, profile=None):
    """Build electrical stimuli from known VCD bits and native pin conditions."""
    with (gzip.open(library, 'rt') if str(library).endswith('.gz') else open(library)) as stream:
        ast = LibertyParser(stream).ast
    terminals = {}
    for line in (native / 'terminals.tsv').read_text().splitlines():
        name, master, pin, role, net = line.split('\t')
        if _normal(name) == instance:
            terminals[pin] = _normal(net)
            cell_name = master
    cell = next(cell for cell in _groups(ast, 'cell') if cell.args[0].strip('"') == cell_name)
    pins = {pin.args[0].strip('"'): _attributes(pin) for pin in _groups(cell, 'pin')}
    supplies = {pin.args[0].strip('"'): _attributes(pin) for pin in cell.children if pin.id == 'pg_pin'}
    volts = supply_voltages([ast])
    rails = {terminals[pin]: volts[a.get('voltage_name', pin)] for pin, a in supplies.items()}
    slots = _vcd_slots(activity['vcd'], activity['scope'])
    references = {}
    histories = {}
    for pin, net in terminals.items():
        if net in rails:
            histories[pin] = [(0, '1' if rails[net] else '0')]
        elif net in slots:
            tag, position, width = slots[net]
            references.setdefault(tag, []).append((pin, position, width))
            histories[pin] = []
    timescale, _ = vcd_header(activity['vcd'], activity['scope'])
    scale = re.fullmatch(r'(\d+)\s*(s|ms|us|ns|ps|fs)', timescale)
    seconds = int(scale[1]) * {'s': 1, 'ms': 1e-3, 'us': 1e-6, 'ns': 1e-9, 'ps': 1e-12, 'fs': 1e-15}[scale[2]]
    for tick, updates in vcd_changes(activity['vcd'], set(references)):
        for tag, value in updates.items():
            for pin, position, width in references[tag]:
                bit = _extend(value, width)[position]
                if not histories[pin] or histories[pin][-1][1] != bit:
                    histories[pin].append((tick * seconds, bit))
    initial = {pin: values[0][1] for pin, values in histories.items() if values and values[0][0] == 0}
    required = {pin for pin, a in pins.items() if a.get('direction') == 'input'}
    for pin in required:
        if initial.get(pin) not in ('0', '1'):
            raise UnknownActivityInput(f'NOT_MEASURED: GLS has no known initial electrical input {instance}/{pin} on {terminals[pin]}; native SPICE replay cannot replace X/Z with a voltage')
    external = set()
    for pin, a in pins.items():
        if a.get('direction') == 'inout' and a.get('three_state'):
            environment = {name: int(bit) for name, bit in initial.items() if bit in ('0', '1')}
            expression = _LibertyFn(a['three_state'])
            if expression(environment):
                external.add(pin)
            for tick, updates in vcd_changes(activity['vcd'], set(references)):
                for tag, value in updates.items():
                    for name, position, width in references[tag]:
                        bit = _extend(value, width)[position]
                        if bit in ('0', '1'):
                            environment[name] = int(bit)
                if bool(expression(environment)) != (pin in external):
                    raise StepException(f'NOT_MEASURED: {instance}/{pin} changes external-drive mode in GLS; native replay needs switched external drive')
    for pin in required | external:
        values = histories.get(pin, [])
        if not values or values[0][0] != 0 or any(bit not in ('0', '1') for _, bit in values):
            raise UnknownActivityInput(f'NOT_MEASURED: GLS has unknown electrical input {instance}/{pin} on {terminals[pin]}; no complete native voltage waveform')
    if profile is None:
        return
    conditions = {}
    for line in (native / 'pin-conditions.tsv').read_text().splitlines():
        name, rise, fall, cap, intrinsic = line.split('\t')
        if name.rsplit('/', 1)[0] == instance:
            conditions[name.rsplit('/', 1)[1]] = tuple(map(float, (rise, fall, cap, intrinsic)))
    attributes = _attributes(ast)
    thresholds = {edge: (float(attributes[f'slew_lower_threshold_pct_{edge}']) / 100,
                         float(attributes[f'slew_upper_threshold_pct_{edge}']) / 100)
                  for edge in ('rise', 'fall')}
    points = {}
    for pin in required | external:
        values = histories.get(pin, [])
        a = pins[pin]
        related = a.get('related_power_pin')
        net = terminals[pin]
        if net in rails:
            high = rails[net]
        elif related not in supplies:
            raise StepException(f'NOT_MEASURED: native Liberty gives no signal supply for {instance}/{pin}')
        else:
            high = volts[supplies[related].get('voltage_name', related)]
        points[pin] = [(0.0, high if values[0][1] == '1' else 0.0)]
        for time, bit in values[1:]:
            edge = 'rise' if bit == '1' else 'fall'
            native_slew = conditions[pin][0 if edge == 'rise' else 1]
            lower, upper = thresholds[edge]
            ramp = native_slew * float(attributes.get("slew_derate_from_library", "1")) / (upper - lower)
            if not math.isfinite(ramp) or ramp < 0:
                raise StepException(f'NOT_MEASURED: no finite native {edge} slew for {instance}/{pin}')
            threshold = float(attributes[f"input_threshold_pct_{edge}"]) / 100
            begin = time - ramp * (threshold if edge == "rise" else 1 - threshold)
            end = begin + ramp
            if begin < points[pin][-1][0]:
                raise StepException(f'NOT_MEASURED: native slew overlaps a prior GLS transition at {instance}/{pin}')
            points[pin] += [(begin, points[pin][-1][1]), (end, high if bit == '1' else 0.0)]
    loads = {}
    for pin, a in pins.items():
        if a.get('direction') not in ('output', 'inout') or pin in external:
            continue
        capacitances = {float(a[key]) for key in ('capacitance', 'rise_capacitance', 'fall_capacitance') if key in a}
        if len(capacitances) > 1:
            raise StepException(f'NOT_MEASURED: native slew-dependent intrinsic capacitance at {instance}/{pin} needs edge-specific load separation')
        # The transistor circuit already includes this pin's intrinsic capacitance.
        loads[pin] = conditions[pin][2] - conditions[pin][3]
    if any(not math.isfinite(cap) or cap < 0 for cap in loads.values()):
        raise StepException(f'NOT_MEASURED: native output capacitance is unavailable for {instance}')
    duration = float(profile['duration_s'])
    return {'initial_bits': initial, 'points': points, 'loads_f': loads,
            'duration_s': duration, 'step_s': duration / profile['windows']}


def write_current_files(results, nets, directory, reference_voltage):
    """Sum native pin charge by connected net, without power redistribution."""
    directory = Path(directory)
    files = {}
    for index, net in enumerate(nets):
        profile = directory / f'pg-current-{index}.txt'
        means = directory / f'pg-mean-{index}.tcl'
        files[net] = {'current': str(profile), 'mean': str(means)}
        voltages = {pin['voltage_v'] for result in results for pin in result['supplies']
                    if pin['connected_native_net'] == net and pin['voltage_v'] != 0}
        if len(voltages) > 1:
            raise StepException(f'NOT_MEASURED: conflicting native supply voltages on {net}')
        power_voltage = next(iter(voltages), reference_voltage)
        with profile.open('w') as output, means.open('w') as average:
            for result in results:
                connected = [(index, -1 if pin['voltage_v'] == 0 else 1)
                             for index, pin in enumerate(result['supplies'])
                             if pin['connected_native_net'] == net]
                if not connected:
                    continue
                with open(result['native_charge_samples']) as stream:
                    columns = next(stream).split()
                    previous = None
                    for line in stream:
                        row = dict(zip(columns, map(float, line.split())))
                        time = row['time']
                        charge = sum(sign * row[f'q_samples{index}'] for index, sign in connected)
                        if previous is None:
                            if time != 0:
                                raise StepException('NOT_MEASURED: native integrated-current samples do not start at zero')
                            initial = charge
                        else:
                            begin, prior = previous
                            current = (charge - prior) / (time - begin)
                            if not math.isfinite(current):
                                raise StepException('NOT_MEASURED: native current window is nonfinite')
                            output.write(f"{result['instance']} {begin:.17g} {time:.17g} {current:.17g}\n")
                        previous = time, charge
                duration = result['transient']['stop_s']
                if previous is None or not math.isclose(previous[0], duration, rel_tol=0, abs_tol=math.ulp(duration)):
                    raise StepException('NOT_MEASURED: native integrated-current samples do not cover the GLS duration')
                watts = (previous[1] - initial) / duration * power_voltage
                if watts < 0:
                    raise StepException('NOT_MEASURED: native PSM static instance-power API requires non-negative mean power; signed native current is retained')
                average.write(f"set_pdnsim_inst_power -inst {TclUtils.escape(result['instance'])} -power {watts:.17g}\n")
    return files


def characterize_currents(native, cells, activity, profile, nets, directory, voltage, run):
    native, directory = Path(native), Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    results = []
    for index, (instance, cell) in enumerate(cells.items()):
        replay = replay_inputs(native, cell['library'], activity, instance, profile)
        result = characterize(native, cell['library'], activity, instance, directory / str(index), run,
                              replay=replay)
        results.append(result)
    files = write_current_files(results, nets, directory, voltage)
    (directory / 'current-files.json').write_text(json.dumps(files, indent=2) + '\n')
    return files


def merge_current_tcl(files, base, directory):
    """Append native PG samples using the same Tcl time grid as OpenSTA/PSM."""
    script, mapping = '', {}
    quote = TclUtils.escape
    for index, (net, paths) in enumerate(files.items()):
        destination = Path(directory) / f'instance-current-{index}.txt'
        mapping[net] = str(destination)
        script += f'''
file copy -force {quote(str(base))} {quote(str(destination))}
set extra [open {quote(paths['current'])} r]
set combined [open {quote(str(destination))} a]
set counts {{}}
while {{[gets $extra line] >= 0}} {{
    lassign $line name raw_begin raw_end amperes
    if {{![dict exists $counts $name]}} {{dict set counts $name 0}}
    set index [dict get $counts $name]
    puts $combined [format "%s %.17g %.17g %.17g" $name [expr {{$index * $native_dt}}] [expr {{($index + 1) * $native_dt}}] $amperes]
    dict incr counts $name
}}
dict for {{name count}} $counts {{
    if {{$count != $::env(_VIBEIC_ACTIVITY_STEPS)}} {{error "Incomplete native PG current samples for $name"}}
}}
close $extra
close $combined
'''
    return script, mapping
