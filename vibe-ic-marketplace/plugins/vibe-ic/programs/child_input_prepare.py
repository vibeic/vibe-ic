"""Prepare physical child inputs from the native, parent-bound port interface.

Keep authored pin locations. Complete missing bus bits on the edge containing
that bus's numerically highest placed bit; otherwise use the last declared
edge. Preserve SDC text except static get_ports names with an unambiguous
whole-port parent-to-child binding. Native tools still validate the result.
"""
from __future__ import annotations

import itertools
from pathlib import Path
import re


def instances(tree, module):
    if isinstance(tree, dict):
        if tree.get('kind') == 'Instance' and tree.get('body', {}).get('name') == module:
            yield tree
        for value in tree.values():
            yield from instances(value, module)
    elif isinstance(tree, list):
        for value in tree:
            yield from instances(value, module)


def port_bits(body):
    result = {}
    for port in body.get('members', []):
        if port.get('kind') != 'Port':
            continue
        dimensions = re.findall(r'\[(-?\d+):(-?\d+)\]', port['type'])
        indices = [range(min(int(a), int(b)), max(int(a), int(b)) + 1) for a, b in dimensions]
        result[port['name']] = [port['name'] + ''.join(f'[{n}]' for n in index)
                                for index in itertools.product(*indices)]
    return result


def port_bindings(tree, parent, child):
    """Only equal-width whole-port aliases, common to every child instance.

The native elaborator owns parameter evaluation and connection semantics.
Casts, slices, concatenations and internal parent nets are not aliases.
"""
    parents = list(instances(tree, parent))
    if len(parents) != 1:
        return {}
    body = parents[0]['body']
    ports = {p['internalSymbol']: p for p in body.get('members', []) if p.get('kind') == 'Port'}
    maps = []
    for instance in instances(body, child):
        aliases = {}
        child_names = port_bits(instance['body'])
        candidates = {}
        for connection in instance.get('connections', []):
            expression = connection.get('expr', {})
            if expression.get('kind') == 'Assignment':
                expression = expression.get('left', {})
            source = ports.get(expression.get('symbol')) if expression.get('kind') == 'NamedValue' else None
            target = connection['port']
            if source and source['type'] == target['type'] and source['name'] not in child_names:
                candidates.setdefault(source['name'], set()).add(target['name'])
        aliases = {name: next(iter(targets)) for name, targets in candidates.items() if len(targets) == 1}
        maps.append(aliases)
    return {name: target for name, target in maps[0].items()
            if all(mapping.get(name) == target for mapping in maps)} if maps else {}


def complete_pin_order(text, ports):
    lines = text.splitlines(keepends=True)
    sections, placed = [], {}
    edge = None
    for index, line in enumerate(lines):
        stripped = line.strip()
        if re.fullmatch(r'#[NSEW]R?', stripped):
            edge = len(sections)
            sections.append(index)
        elif stripped and not stripped.startswith(('#', '$')) and edge is not None:
            for pin in ports:
                if re.fullmatch(stripped, pin):
                    placed[pin] = edge
    if not sections:
        return text  # Native parser owns invalid / absent edge diagnostics.
    additions = {index: [] for index in range(len(sections))}
    for pin in ports:
        if pin in placed:
            continue
        base = pin.split('[', 1)[0]
        anchors = [name for name in placed if name.split('[', 1)[0] == base]
        anchor = max(anchors, key=lambda name: tuple(map(int, re.findall(r'\[(-?\d+)\]', name)))) if anchors else None
        selected = placed[anchor] if anchor is not None else len(sections) - 1
        additions[selected].append(re.escape(pin) + '\n')
    for section in reversed(range(len(sections))):
        insertion = sections[section + 1] if section + 1 < len(sections) else len(lines)
        if additions[section]:
            lines[insertion:insertion] = ['\n', *additions[section]]
    return ''.join(lines)


def remap_sdc(text, aliases):
    # Match static get_ports commands. Braced lists protect bus brackets;
    # quoted or bare scalar arguments are also accepted. Dynamic Tcl is left
    # untouched, to be diagnosed/evaluated by OpenSTA rather than guessed here.
    query = re.compile(r'\[get_ports\s+(?:-quiet\s+)?(?:\{[^}]*\}|"[^"\n]*"|[^\s\[\]]+)\s*\]')
    def replace(match):
        command = match[0]
        for source, target in aliases.items():
            command = re.sub(r'(?<![\w$])' + re.escape(source) + r'(?=\[|[\s}"\]]|$)',
                             lambda _: target, command)
        return command
    return query.sub(replace, text)


def prepare(config, hierarchy, top, directory, aliases=None):
    """Write derived inputs into this fresh child workspace, never input/."""
    bodies = list(instances(hierarchy, top))
    if len(bodies) != 1:
        raise ValueError(f'Cannot resolve child pin interface for {top}')
    supply = set(config.get('VDD_NETS') or []) | set(config.get('GND_NETS') or [])
    supply.update(config.get(key) for key in ('VDD_PIN', 'GND_PIN') if config.get(key))
    ports = [pin for name, bits in port_bits(bodies[0]['body']).items() if name not in supply for pin in bits]
    directory.mkdir(parents=True, exist_ok=True)
    # Current and deprecated LibreLane names are both accepted at the input.
    for key in ('IO_PIN_ORDER_CFG', 'FP_PIN_ORDER_CFG'):
        if config.get(key):
            value = config[key]
            # LibreLane's dir:: preprocessor returns a one-element glob list.
            # Its native Path variable accepts that form as well as a string.
            if isinstance(value, list):
                if len(value) != 1:
                    raise ValueError(f'{key} must identify one pin-order file')
                value = value[0]
            path = Path(value)
            target = directory / (key.lower() + '.cfg')
            target.write_text(complete_pin_order(path.read_text(), ports))
            config[key] = str(target)
    if aliases:
        for key in ('FALLBACK_SDC', 'FALLBACK_SDC_FILE', 'PNR_SDC_FILE', 'SIGNOFF_SDC_FILE', 'RCX_SDC_FILE'):
            value = config.get(key)
            if not value:
                continue
            sources = value if isinstance(value, list) else [value]
            targets = []
            for index, source in enumerate(sources):
                target = directory / f'{key.lower()}_{index}.sdc'
                target.write_text(remap_sdc(Path(source).read_text(), aliases))
                targets.append(str(target))
            config[key] = targets if isinstance(value, list) else targets[0]
