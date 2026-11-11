"""Model qualification decks that follow from a delivered block netlist.

One deck per PDK device the block instantiates, per process corner and
temperature of the analog corner grid. Device name, terminal count and geometry
are those of the netlist's first instance of the device; the bias is the steady
value of the block's delivered supply rail. A nominal section with no
process-corner counterpart by name is kept unless the project declares one
(``model_corner_sections``: nominal section -> process -> section). The decks
measure that the model loads and evaluates; they carry no performance target.
"""
from __future__ import annotations

import json
from pathlib import Path
import re

ROLE_NODES = {'nmos': ('d', 'g', '0', '0'), 'pmos': ('d', 'g', 's', 's'), 'res': ('r', '0'), 'cap': ('c', '0')}
MEASUREMENTS = {'nmos': ['drain_current'], 'pmos': ['drain_current'],
                'res': ['resistor_current', 'resistance'], 'cap': ['capacitor_current', 'capacitance']}
_LIB = re.compile(r'(?im)^\s*\.lib\s+(\S+)\s+(\S+)\s*$')


def _defines(lib: Path, section: str, device: str) -> bool:
    """Does this section, or a file it includes, define the device?"""
    text = lib.read_text(errors='replace')
    body = re.search(r'(?ims)^\s*\.lib\s+' + re.escape(section) + r'\s*$(.*?)^\s*\.endl\b', text)
    texts = [body[1] if body else '']
    for include in re.findall(r'(?im)^\s*\.include\s+["\']?([^"\'\s]+)', texts[0]):
        path = lib.parent / include
        if path.is_file():
            texts.append(path.read_text(errors='replace'))
    return any(re.search(r'(?im)^\s*\.subckt\s+' + re.escape(device) + r'\s', t) for t in texts)


def block_devices(project: Path, block: str) -> tuple[list[dict], float]:
    """PDK devices the delivered netlist instantiates, and the block's rail bias."""
    from analog_a7_post_layout_emit import _joined_lines
    from analog_poweron_sequence import op_supply_bias

    directory = project / 'phase3/analog' / block
    netlist = (directory / f'{block}.sp').read_text()
    topology = json.loads((directory / 'topology.json').read_text())
    roles = {str(d.get('name', '')).casefold(): d.get('role') for d in topology.get('devices') or []}
    lines = _joined_lines(netlist)
    local = {m.casefold() for m in re.findall(r'(?im)^\s*\.subckt\s+(\S+)', netlist)}
    libraries = [((directory / lib).resolve(), section) for lib, section in _LIB.findall(netlist)]
    found: dict[str, dict] = {}
    for line in lines:
        fields = line.split()
        if not fields or not fields[0].casefold().startswith('x'):
            continue
        positional = [f for f in fields[1:] if '=' not in f]
        device, role = positional[-1], roles.get(fields[0][1:].casefold())
        if device.casefold() in local or device in found:
            continue
        if role not in ROLE_NODES:
            raise ValueError(f'no declared device role for {fields[0]} ({device})')
        library = next(((lib, section) for lib, section in libraries
                        if lib.is_file() and _defines(lib, section, device)), None)
        if library is None:
            raise ValueError(f'no declared model library defines {device}')
        found[device] = {'device': device, 'role': role, 'terminals': len(positional) - 1,
                         'parameters': ' '.join(f for f in fields[1:] if '=' in f),
                         'instance': fields[0], 'library': library[0], 'nominal_section': library[1]}
    testbench = '\n'.join(_joined_lines((directory / f'tb_{block}.sp').read_text()))
    ports = [p.casefold() for p in topology.get('ports') or []]
    rail = str((topology.get('rails') or {}).get('vdd', '')).casefold()
    instance = next((f for f in (l.split() for l in testbench.splitlines())
                     if f and f[0].casefold().startswith('x') and len(f) > len(ports)
                     and f[len(ports) + 1].casefold() == block.casefold()), None)
    if instance is None or rail not in ports:
        raise ValueError('delivered testbench does not bias a declared supply rail')
    node = instance[1 + ports.index(rail)]
    source = re.search(r'(?im)^\s*v\S*\s+' + re.escape(node) + r'\s+0\s+(.+?)\s*$', testbench)
    if not source:
        raise ValueError('delivered testbench has no supply source on ' + node)
    bias, _ = op_supply_bias(source[1])
    supply = float(re.sub(r'(?i)^dc\s+', '', bias if bias is not None else source[1]))
    return list(found.values()), supply


def _section(library: Path, nominal: str, process: str, declared: dict) -> str:
    """This library's section for the process corner; nominal when it names none."""
    from analog_pdk_deck_context import map_corner_sections, parse_sections

    chosen = (declared.get(nominal) or {}).get(process)
    if chosen:
        return chosen
    _, grid = map_corner_sections(parse_sections(library.read_text(errors='replace')))
    wanted = {'ss': -1, 'tt': 0, 'ff': 1}[process]
    family = nominal.rsplit('_', 1)[0]
    return next((section for section, offset in grid
                 if (offset > 0) - (offset < 0) == wanted and section.rsplit('_', 1)[0] == family), nominal)


def deck(item: dict, library: str, section: str, supply: float, temperature: float) -> str:
    """One device, one corner: a native sweep that ends exactly on its measured point."""
    role, v = item['role'], f'{supply:.10g}'
    nodes = list(ROLE_NODES[role]) + ['0'] * (item['terminals'] - len(ROLE_NODES[role]))
    lines = [f'* Model qualification: {item["device"]} as instance {item["instance"]}, {section}, {temperature:g} C',
             f'.lib {library} {section}', f'.temp {temperature:g}']
    device = f'Xdevice {" ".join(nodes[:item["terminals"]])} {item["device"]} {item["parameters"]}'.rstrip()
    if role in ('nmos', 'pmos'):
        lines += ([f'Vsource s 0 {v}', 'Vdrain d 0 0'] if role == 'pmos' else [f'Vdrain d 0 {v}'])
        lines += ['Vgate g 0 0', device, f'.dc Vgate 0 {v} {supply / 4:.10g}',
                  f'.measure dc drain_current find i(Vdrain) at={0 if role == "pmos" else v}']
    elif role == 'res':
        lines += ['Vres r 0 0', device, f'.dc Vres 0 {v} {supply / 4:.10g}',
                  f'.measure dc resistor_current find i(Vres) at={v}',
                  f".measure dc resistance param='abs({v}/resistor_current)'"]
    else:
        lines += [f'Vcap c 0 PWL(0 0 10n {v})', device, '.tran 0.1n 10n',
                  '.measure tran capacitor_current find i(Vcap) at=5n',
                  f".measure tran capacitance param='abs(capacitor_current)/({v}/10n)'"]
    return '\n'.join(lines + ['.end', ''])


def emit(project: Path, block: str, declared_sections: dict | None = None) -> list[dict]:
    """Write the block's decks and return their declarations for the model consumer."""
    from analog_real_corner_sweep import PVT_PROCESS, PVT_TEMPS

    project = Path(project).resolve()
    items, supply = block_devices(project, block)
    directory = project / 'sim/model_smokes' / block
    directory.mkdir(parents=True, exist_ok=True)
    smokes = []
    for item in items:
        library = item['library'].relative_to(project).as_posix()
        for process, _ in PVT_PROCESS:
            section = _section(item['library'], item['nominal_section'], process, declared_sections or {})
            for label, temperature, _ in PVT_TEMPS:
                ident = f'{item["device"]}_{process}_{label}'
                path = directory / f'{ident}.sp'
                path.write_text(deck(item, library, section, supply, temperature))
                smokes.append({'id': ident, 'device': item['device'],
                               'corner': f'{process.upper()}_{temperature}C', 'section': section,
                               'model': {'path': library}, 'deck': {'path': path.relative_to(project).as_posix()},
                               'required_measurements': MEASUREMENTS[item['role']]})
    return smokes
