"""Serialize native ATPG vectors for the delivered internal scan interface.

Fault's assembler requires its boundary-chain metadata and its replay command
adds a TAP. Neither emits a bench for an existing OpenROAD internal-only scan
netlist. This adapter only orders native TVInfo or SAT bits and writes that
bench; native ATPG supplies every response and the existing Icarus step judges it.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import math
from pathlib import Path
import re

from librelane.steps import StepException


@dataclass(frozen=True)
class Port:
    name: str
    direction: str
    left: int
    right: int
    ranged: bool = False

    @property
    def width(self):
        return abs(self.left - self.right) + 1


@dataclass(frozen=True)
class NativeChain:
    cells: tuple[str, ...]
    supplies: dict[str, int]
    pg_only_masters: frozenset[str] = frozenset()


@dataclass(frozen=True)
class Field:
    port: Port
    offset: int


@dataclass(frozen=True)
class Frame:
    drive: tuple[Field, ...]
    observe: tuple[Field, ...]


@dataclass(frozen=True)
class ReplayContext:
    top: str
    ports: tuple[Port, ...]
    chain: NativeChain
    controls: dict[str, str]
    reset: dict
    period: float
    models: tuple[str, ...]
    pg_candidates: frozenset[str] = frozenset()
    sdc_text: str = ""


def _missing(reason):
    raise StepException("NOT_MEASURED: native ATPG replay " + reason)


def _name(value):
    value = str(value).rstrip()
    return value[1:] if value.startswith("\\") else value


def _ports(text, top):
    from testbench_gen import _parse_ports

    prefix = "__vibeic_escaped_port_"
    while prefix in text:
        prefix += "_"
    # The shared parser recognizes simple identifiers; preserve escaped tokens
    # through it without changing the implementation compiled for replay.
    escaped = {}
    def token(match):
        value = match.group()
        if not value.startswith("\\"):
            return value
        return escaped.setdefault(value, prefix + str(len(escaped)))
    parsed_text = re.sub(r'//[^\n]*|/\*[\s\S]*?\*/|"(?:\\.|[^"\\])*"|\\[^\s]+', token, text)
    restored = {alias: _name(name) for name, alias in escaped.items()}
    parsed_top = escaped.get("\\" + _name(top), top)
    ports = []
    for direction, width, name in _parse_ports(parsed_text, parsed_top):
        match = re.fullmatch(r"\[\s*(-?\d+)\s*:\s*(-?\d+)\s*\]", width.strip()) if width else None
        if width and not match:
            _missing(f"cannot resolve the implemented range of {name}")
        left, right = map(int, match.groups()) if match else (0, 0)
        ports.append(Port(restored.get(name, _name(name)), direction.lower(), left, right, bool(width)))
    if not ports or len({port.name for port in ports}) != len(ports):
        _missing("needs the implementation's unambiguous port declarations")
    return tuple(ports)


def _native_chain(database_path, config, controls):
    import odb

    if not database_path or not Path(str(database_path)).is_file():
        _missing("needs the implementation scan ODB")
    database = odb.dbDatabase.create()
    odb.read_db(database, str(database_path))
    block = database.getChip().getBlock()
    dft = block.getDft()
    chains = list(dft.getScanChains()) if dft else []
    if len(chains) != 1:
        _missing("has no single native scan chain to serialize")
    partitions = list(chains[0].getScanPartitions())
    groups = list(partitions[0].getScanLists()) if len(partitions) == 1 else []
    if len(groups) != 1:
        _missing("needs a native single ordered scan list")
    cells = list(groups[0].getScanInsts())
    if not cells or any(cell.getBits() != 1 for cell in cells):
        _missing("has no supported single-bit scan population")
    if any(not hasattr(cell, "getClockEdgeString") for cell in cells):
        _missing("needs the native scan clock-edge export")
    if any(cell.getClockEdgeString().lower() != "rising" for cell in cells):
        _missing("has no rising-edge scan protocol supported by the current flow")
    if len({cell.getScanClock() for cell in cells}) != 1:
        _missing("has multiple native scan clock domains")
    names = tuple(cell.getInst().getName() for cell in cells)
    if len(set(names)) != len(names):
        _missing("has multiple scan bits in one instance")
    ports = {port.getName(): port for port in block.getBTerms()}
    if any(name not in ports for name in controls.values()):
        _missing("cannot bind its documented scan endpoints to the implementation")
    supplies = {str(name): level for key, level in (("VDD_NETS", 1), ("GND_NETS", 0))
                for name in config.get(key) or []}
    supplies.update({port.getName(): int(port.getSigType() == "POWER")
                     for port in ports.values() if port.getSigType() in ("POWER", "GROUND")})
    pg_masters = {}
    for instance in block.getInsts():
        master = instance.getMaster()
        terms = list(master.getMTerms())
        pg_masters[master.getName()] = (pg_masters.get(master.getName(), True) and bool(terms)
                                       and all(term.getSigType() in ("POWER", "GROUND") for term in terms))
    return NativeChain(names, supplies, frozenset(name for name, pg in pg_masters.items() if pg))


def _tv_port(raw, direction):
    if not isinstance(raw, dict) or raw.get("polarity") != direction:
        _missing("contains a malformed TVInfo port")
    left, right = raw.get("from"), raw.get("to")
    if type(left) is not int or type(right) is not int or not raw.get("name"):
        _missing("contains a TVInfo port without a native range")
    return Port(_name(raw["name"]), direction, left, right)


def _integer(value):
    if type(value) is int and value >= 0:
        return value
    if (isinstance(value, list) and len(value) == 2 and value[0] == "+"
            and type(value[1]) is int and value[1] >= 0):
        return value[1]
    _missing("contains an unsupported native BigInt encoding")


def _vectors(document, ports, chain, controls, pairs, bypassing=()):
    if not isinstance(document, dict):
        _missing("contains no TVInfo object")
    inputs = [_tv_port(raw, "input") for raw in document.get("inputs") or []]
    outputs = [_tv_port(raw, "output") for raw in document.get("outputs") or []]
    rows = document.get("coverageList") or []
    if not inputs or not outputs or not rows:
        _missing("has no complete native stuck-at vector population")
    if len({port.name for port in inputs}) != len(inputs) or len({port.name for port in outputs}) != len(outputs):
        _missing("contains duplicate TVInfo port names")
    input_map = {port.name: (index, port) for index, port in enumerate(inputs)}
    output_map = {port.name: port for port in outputs}
    pairs = {_name(instance): (_name(pi), _name(po)) for instance, pi, po in pairs}
    if set(pairs) != set(chain.cells):
        _missing("cut-state ports do not cover the implementation scan list")
    state_inputs, state_outputs = set(), set()
    for cell in chain.cells:
        pi, po = pairs[cell]
        if pi not in input_map or po not in output_map or input_map[pi][1].width != 1 or output_map[po].width != 1:
            _missing(f"has no native single-bit state pair for {cell}")
        state_inputs.add(pi)
        state_outputs.add(po)
    native = {port.name: port for port in ports}
    for port in [port for port in inputs if port.name not in state_inputs] + [port for port in outputs if port.name not in state_outputs]:
        actual = native.get(port.name)
        if (actual is None or actual.direction != port.direction
                or (actual.left, actual.right) != (port.left, port.right)):
            _missing(f"TVInfo port {port.name} does not match the implementation")
    direct_inputs = [port for port in inputs if port.name not in state_inputs]
    direct_outputs = [port for port in outputs if port.name not in state_outputs]
    clock = controls["clock"]
    fixed_zero = {_name(str(value).rsplit("=", 1)[0]) for value in bypassing if str(value).endswith("=0")}
    omitted_controls = {controls[key] for key in ("scan_enable", "scan_in") if controls[key] not in input_map}
    if not omitted_controls <= fixed_zero:
        _missing("omitted scan controls have no native zero-valued bypass declaration")
    required_inputs = {port.name for port in ports if port.direction == "input"
                       and port.name not in chain.supplies and port.name != clock}
    required_inputs -= omitted_controls
    required_outputs = {port.name for port in ports if port.direction == "output" and port.name not in chain.supplies}
    if {port.name for port in direct_inputs} != required_inputs or {port.name for port in direct_outputs} != required_outputs:
        _missing("native vectors do not cover all implementation primary ports")
    if any(port.direction == "inout" and port.name not in chain.supplies for port in ports):
        _missing("has no bidirectional-port stimulus")
    output_offsets, offset = {}, 0
    for port in outputs:
        output_offsets[port.name] = offset
        offset += port.width
    golden_width = offset
    offset = len(chain.cells)
    drive_fields = []
    for port in direct_inputs:
        drive_fields.append(Field(port, offset))
        offset += port.width
    observe_fields = []
    for port in direct_outputs:
        observe_fields.append(Field(port, offset))
        offset += port.width
    state_offset = offset
    width = state_offset + len(chain.cells)
    encoded = []
    for row in rows:
        if not isinstance(row, dict):
            _missing("contains a malformed native vector record")
        vector = row.get("vector")
        if not isinstance(vector, list) or len(vector) != len(inputs):
            _missing("contains an incomplete native input vector")
        values = {}
        for port, value in zip(inputs, vector):
            number = _integer(value)
            if number >= 1 << port.width:
                _missing(f"native input {port.name} exceeds its declared width")
            values[port.name] = number
        if any(values.get(controls[key], 0 if controls[key] in fixed_zero else None) != 0
               for key in ("scan_enable", "scan_in")):
            _missing("vectors conflict with functional capture controls; regenerate native ATPG with scan controls bypassed")
        golden = row.get("goldenOutput")
        if not isinstance(golden, str) or not re.fullmatch(r"[0-9a-fA-F]+", golden):
            _missing("contains no known native good-machine response")
        golden = int(golden, 16)
        if golden >= 1 << golden_width:
            _missing("native good-machine response exceeds its output width")
        word = sum(values[pairs[cell][0]] << index for index, cell in enumerate(chain.cells))
        for field in drive_fields:
            word |= values[field.port.name] << field.offset
        for field in observe_fields:
            word |= ((golden >> output_offsets[field.port.name]) & ((1 << field.port.width) - 1)) << field.offset
        for index, cell in enumerate(chain.cells):
            word |= ((golden >> output_offsets[pairs[cell][1]]) & 1) << (state_offset + index)
        encoded.append(f"{word:0{width}b}")
    return encoded, tuple(drive_fields), tuple(observe_fields), state_offset, width


def _bench(context, frames, state_offset, width, count, pattern, case_id):
    from flow_chip_inputs import _identifier
    from sdc_constraints import bench_output_deadline

    top, ports, chain = context.top, context.ports, context.chain
    controls, reset, period = context.controls, context.reset, context.period
    prefix = "__vibeic_atpg"
    used = {port.name for port in ports} | {top}
    while any(name.startswith(prefix) for name in used):
        prefix += "_"
    helper = lambda name: prefix + "_" + name
    declarations, connections = [], []
    for port in ports:
        kind = "reg" if port.direction == "input" and port.name not in chain.supplies else "wire"
        span = f"[{port.left}:{port.right}] " if port.ranged else ""
        declarations.append(f"{kind} {span}{_identifier(port.name)}" + ("=0;" if kind == "reg" else ";"))
        connections.append(f".{_identifier(port.name)}({_identifier(port.name)})")
    signal = lambda key: _identifier(controls[key])
    clock, enable, source, output = (signal(key) for key in ("clock", "scan_enable", "scan_in", "scan_out"))
    words, row, index, errors, checked, completed, pulse, dut, module = map(helper,
        ("words", "row", "bit", "errors", "checked_bits", "vectors", "pulse", "dut", "tb"))
    try:
        timing = bench_output_deadline(context.sdc_text, controls["scan_out"], controls["clock"], period)
    except ValueError as exc:
        _missing(f"cannot resolve its scan output deadline: {exc}")
    period = timing["clock_period_ns"]
    sample = f"{timing['sample_offset_ns']:.12g}"
    half = f"{period / 2:.12g}"
    lines = ["`timescale 1ns/1ps", f"module {module};", *declarations]
    lines.extend(f"assign {_identifier(name)}=1'b{level};" for name, level in chain.supplies.items() if name in used)
    lines += [f"{_identifier(top)} {dut}({','.join(connections)});",
              f"reg [{width-1}:0] {words} [0:{count-1}];",
              f"integer {row},{index},{errors}=0,{checked}=0,{completed}=0;",
              f"task {pulse}; begin #{half}; {clock}=1; #{half}; {clock}=0; end endtask",
              "initial begin", f"$readmemb({json.dumps(str(pattern))},{words});",
              f"for({row}=0;{row}<{count};{row}={row}+1) begin",
              f"{clock}=0; {enable}=1; {_identifier(reset['signal'])}=1'b{reset['shift_value']}; {source}=0;",
              f"for({index}={len(chain.cells)-1};{index}>=0;{index}={index}-1) begin",
              f"{source}={words}[{row}][{index}]; {pulse}; end",
              f"{enable}=0; {source}=0;"]
    for frame_index, frame in enumerate(frames):
        for field in frame.drive:
            lines.append(f"{_identifier(field.port.name)}={words}[{row}][{field.offset}+:{field.port.width}];")
        lines.append(f"#{half};")
        for output_index, field in enumerate(frame.observe):
            lines += [f"if({_identifier(field.port.name)} !== {words}[{row}][{field.offset}+:{field.port.width}]) begin",
                      f'$display("VIBEIC_PATTERN_REPLAY FAIL {case_id} vector=%0d frame={frame_index} output_index={output_index}",{row});',
                      f"{errors}={errors}+1; end {checked}={checked}+{field.port.width};"]
        lines.append(f"{clock}=1;" + (f" #{half}; {clock}=0;" if frame_index + 1 < len(frames) else ""))
    lines += [f"for({index}={len(chain.cells)-1};{index}>=0;{index}={index}-1) begin",
              "fork", f"begin #{sample};",
              f"if({output} !== {words}[{row}][{state_offset}+{index}]) begin",
              f'$display("VIBEIC_PATTERN_REPLAY FAIL {case_id} vector=%0d state_bit=%0d",{row},{index});',
              f"{errors}={errors}+1; end {checked}={checked}+1; end",
              f"begin #{half}; {clock}=0; {enable}=1; "
              f"{_identifier(reset['signal'])}=1'b{reset['shift_value']}; #{half}; end",
              f"join {clock}=1; end",
              f"#{half}; {clock}=0; {completed}={completed}+1; end",
              f'$display("ATPG_REPLAY vectors=%0d checked_bits=%0d errors=%0d",{completed},{checked},{errors});',
              f'if({errors}) $fatal(1,"manufacturing pattern mismatch");',
              f'$display("VIBEIC_PATTERN_REPLAY PASS {case_id} %0d",{completed}); $finish;',
              "end", "endmodule", ""]
    return "\n".join(lines), module, dut


def _pg_models_without_outputs(files, candidates, directory, compile_flags):
    if not candidates:
        return set()
    from flow_native_adapters import Commands

    directory.mkdir(parents=True, exist_ok=True)
    commands = Commands(directory)
    active, ast = directory / "active.v", directory / "ast.json"
    preprocessed = commands.run(["iverilog", *compile_flags, "-E", "-o", active, *files],
                                cwd=Path.cwd())
    if preprocessed is None or preprocessed.returncode:
        return set()
    ast.unlink(missing_ok=True)
    tops = [argument for name in sorted(candidates) for argument in ("--top", name)]
    ignored = [argument for name in ("suppress_faults", "nosuppress_faults",
                                    "enable_portfaults", "disable_portfaults")
               for argument in ("--ignore-directive", name)]
    result = commands.run(["slang", *tops, "--ast-json", ast, *ignored, active])
    if result is None or result.returncode:
        return set()
    try:
        instances = json.loads(ast.read_text())["design"]["members"]
        return {node["name"] for node in instances
                if node.get("kind") == "Instance" and node.get("name") in candidates
                and node.get("body", {}).get("kind") == "InstanceBody"
                and isinstance(node["body"].get("members"), list)
                and not any(port.get("direction") == "Out"
                            for port in node["body"]["members"])}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return set()


def _context(project, state, config):
    from flow_dft_steps import scan_intent
    from sdf_gate_sim import netlist_used_cells, verilog_model_closure

    controls, reset = scan_intent(project)
    controls = {key: controls[key] for key in ("scan_in", "scan_out", "scan_enable", "clock")}
    period = config.get("CLOCK_PERIOD")
    if not isinstance(period, (int, float)) or not math.isfinite(period) or period <= 0:
        try:
            period = float(period)
        except (TypeError, ValueError):
            _missing("needs its native positive clock period")
        if not math.isfinite(period) or period <= 0:
            _missing("needs its native positive clock period")
    netlist = Path(str(state.get("nl") or ""))
    if not netlist.is_file():
        _missing("needs the implementation netlist")
    text = netlist.read_text()
    ports = _ports(text, config["DESIGN_NAME"])
    chain = _native_chain(state.get("odb"), config, {**controls, "reset": reset["signal"]})
    for key in ("scan_in", "scan_enable", "clock"):
        if not any(port.name == controls[key] and port.direction == "input" and port.width == 1 for port in ports):
            _missing(f"has no scalar input for documented {key}")
    if not any(port.name == controls["scan_out"] and port.direction == "output" and port.width == 1 for port in ports):
        _missing("has no scalar scan output")
    if not any(port.name == reset["signal"] and port.direction == "input" and port.width == 1 for port in ports):
        _missing("has no scalar documented reset input")
    declared = [Path(str(path)) for key in ("CELL_VERILOG_MODELS", "PAD_VERILOG_MODELS")
                for path in config.get(key) or []]
    closure = verilog_model_closure(declared, netlist_used_cells(text))
    pg_candidates = set(closure["blackboxed"]) & getattr(chain, "pg_only_masters", frozenset())
    if closure["unresolved"] or set(closure["blackboxed"]) - pg_candidates or closure["clashes"]:
        _missing("has no complete native simulation models: " + str(closure))
    sdc = state.get("sdc")
    try:
        from sdc_constraints import without_reset_window
        sdc_text = without_reset_window(Path(str(sdc)).read_text(), config.get("DESIGN_DIR")) if sdc else ""
    except OSError as exc:
        _missing(f"cannot read its implementation SDC: {exc}")
    return ReplayContext(config["DESIGN_NAME"], ports, chain, controls, reset, period,
                         tuple(map(str, closure["files"])), frozenset(pg_candidates), sdc_text)


def _write_replay(context, directory, rows, frames, state_offset, width, case_id):
    directory.mkdir(parents=True, exist_ok=True)
    pattern = directory / (case_id + ".mem")
    pattern.write_text("\n".join(rows) + "\n")
    bench, module, instance = _bench(context, frames, state_offset, width, len(rows), pattern, case_id)
    bench_path = directory / (case_id + "_tb.v")
    bench_path.write_text(bench)
    manifest = directory / "pattern_replay.json"
    manifest.write_text(json.dumps({"models": list(context.models),
        "compile_flags": "-g2012 -DFUNCTIONAL", "cases": [{"id": case_id, "module": module,
        "dut_instance": instance, "pattern": str(pattern), "testbench": str(bench_path),
        "vector_count": len(rows)}]}, indent=2) + "\n")
    return manifest


def _check_pg_models(context, manifest, state, project):
    if not context.pg_candidates:
        return manifest
    document = json.loads(manifest.read_text())
    for case in document["cases"]:
        files = [str(case["testbench"]), str(state["nl"]), *map(str, document.get("models") or [])]
        flags = [*(document.get("compile_flags") or "-g2012").split(), "-s", str(case["module"])]
        exempt = _pg_models_without_outputs(files, context.pg_candidates,
            project / "reports/phase2/dft/pg_only_models", flags)
        if context.pg_candidates - exempt:
            manifest.unlink()
            _missing("has no complete native simulation models: " + str(sorted(context.pg_candidates - exempt)))
    return manifest


def prepare_stuck_at_replay(project, directory, *, state, config, document=None, case_id="stuck_at") -> Path:
    """The bench of Fault's TVInfo, or of `document` (TVInfo rows not yet published) when given."""
    from transition_fault_atpg_run import parse_cut_ports

    project, directory = Path(project).resolve(), Path(directory).resolve()
    source = project / "phase2/stage2/dft"
    if (document is None and not (source / "tv.json").is_file()) or not (source / "cut_netlist.v").is_file():
        _missing("needs the native cut view and Fault TVInfo")
    context = _context(project, state, config)
    _, _, _, pairs = parse_cut_ports((source / "cut_netlist.v").read_text())
    if document is None:
        document = json.loads((source / "tv.json").read_text())
    coverage = project / "reports/phase2/dft/coverage.json"
    bypassing = json.loads(coverage.read_text()).get("bypassed_inputs", []) if coverage.is_file() else []
    rows, drive, observe, state_offset, width = _vectors(document, context.ports, context.chain,
                                                      context.controls, pairs, bypassing)
    manifest = _write_replay(context, directory, rows, (Frame(drive, observe),), state_offset, width, case_id)
    return _check_pg_models(context, manifest, state, project)


def _model_ports(items, direction, key="name"):
    if not isinstance(items, list):
        _missing("has no native model port mapping")
    ports = []
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get(key), str):
            _missing("contains a malformed native model port mapping")
        span = item.get("range")
        match = re.fullmatch(r"\[\s*(-?\d+)\s*:\s*(-?\d+)\s*\]", span) if isinstance(span, str) else None
        if span != "" and not match:
            _missing(f"has no resolved native range for {item[key]}")
        left, right = map(int, match.groups()) if match else (0, 0)
        ports.append(Port(_name(item[key]), direction, left, right, bool(span)))
    if len({port.name for port in ports}) != len(ports):
        _missing("contains duplicate native model ports")
    return tuple(ports)


def _wave_values(path, required):
    try:
        document = json.loads(path.read_text())
    except (OSError, ValueError) as error:
        _missing(f"cannot read native SAT model {path}: {error}")
    signals = document.get("signal") if isinstance(document, dict) else None
    if not isinstance(signals, list):
        _missing("contains no native WaveJSON signal population")
    samples = {}
    for signal in signals:
        if not isinstance(signal, dict) or not isinstance(signal.get("name"), str):
            _missing("contains an unsupported native WaveJSON signal record")
        name = _name(signal["name"])
        if name in samples:
            _missing(f"contains duplicate native WaveJSON signal {name}")
        samples[name] = signal
    values = {}
    for name, width in required.items():
        signal = samples.get(name, {})
        wave, data = signal.get("wave"), signal.get("data")
        if width == 1 and wave in ("04", "14"):
            bits = wave[0]
        elif wave == "=4" and isinstance(data, list) and data and isinstance(data[0], str):
            bits = data[0]
        else:
            _missing(f"has no known native sample for {name}")
        if len(bits) != width or re.fullmatch("[01]+", bits) is None:
            _missing(f"native sample {name} has unknown bits or a mismatched width")
        values[name] = int(bits, 2)
    return values


def _two_pattern_vectors(project, context, metadata):
    from transition_fault_atpg_run import parse_cut_ports

    if not isinstance(metadata, dict) or metadata.get("format") != "yosys_wavejson":
        _missing("needs native full launch/capture SAT models")
    models = metadata.get("models")
    if metadata.get("missing_models") or not isinstance(models, list) or not models:
        _missing("has missing or no detecting native launch/capture models")
    # The cut the models were generated on (recorded by the run), else the flow's canonical cut.
    recorded = metadata.get("cut_netlist")
    if recorded is not None and (not isinstance(recorded, str) or Path(recorded).is_absolute()
                                 or ".." in Path(recorded).parts):
        _missing("names an unusable native cut view")
    cut = project / (recorded or "phase2/stage2/dft/cut_netlist.v")
    if not cut.is_file():
        _missing("needs the native cut-state port identities")
    _, cut_inputs, cut_outputs, pairs = parse_cut_ports(cut.read_text())
    inputs = _model_ports(metadata.get("primary_inputs"), "input")
    outputs = _model_ports(metadata.get("primary_outputs"), "output")
    for ports, native_ports, direction in ((inputs, cut_inputs, "input"), (outputs, cut_outputs, "output")):
        expected = _model_ports([{"name": name, "range": span} for name, span in native_ports], direction)
        if {port.name: port for port in ports} != {port.name: port for port in expected}:
            _missing("native model primary ports do not match the cut view")
    actual = {port.name: port for port in context.ports}
    for port in inputs + outputs:
        implemented = actual.get(port.name)
        if (implemented is None or implemented.direction != port.direction
                or (implemented.left, implemented.right) != (port.left, port.right)):
            _missing(f"native model port {port.name} does not match the implementation")
    controls = context.controls
    fixed = metadata.get("capture_controls")
    if not isinstance(fixed, dict) or any(type(value) is not int or value not in (0, 1) for value in fixed.values()):
        _missing("needs native binary capture-control declarations")
    fixed = {_name(name): value for name, value in fixed.items()}
    input_names = {port.name for port in inputs}
    zero_controls = {controls[key] for key in ("scan_enable", "scan_in", "clock")}
    if any(fixed.get(name) != 0 for name in zero_controls):
        _missing("needs native zero-valued scan and pre-edge clock constraints")
    required_inputs = {port.name for port in context.ports if port.direction == "input" and port.name not in context.chain.supplies}
    if required_inputs - input_names - zero_controls or input_names - required_inputs:
        _missing("native models do not cover all implementation inputs")
    required_outputs = {port.name for port in context.ports if port.direction == "output" and port.name not in context.chain.supplies}
    if {port.name for port in outputs} != required_outputs:
        _missing("native models do not cover all implementation outputs")
    if any(port.direction == "inout" and port.name not in context.chain.supplies for port in context.ports):
        _missing("has no bidirectional-port stimulus")
    states = metadata.get("scan_state")
    if not isinstance(states, list) or not all(isinstance(item, dict) for item in states):
        _missing("needs exact native scan-state mappings")
    state_map = {_name(item.get("instance", "")): item for item in states}
    native_pairs = {_name(cell): (_name(pi), _name(po)) for cell, pi, po in pairs}
    if len(state_map) != len(states) or set(state_map) != set(context.chain.cells) or set(native_pairs) != set(state_map):
        _missing("native model state does not cover the implementation scan list")
    for cell, item in state_map.items():
        if (_name(item.get("input", "")), _name(item.get("output", ""))) != native_pairs[cell]:
            _missing(f"native model state ports do not match cut instance {cell}")
    output_signals = metadata.get("primary_output_signals")
    if _model_ports(output_signals, "output", "port") != outputs:
        _missing("native model output signals do not match its primary ports")
    aliases = [port.name for port in inputs]
    aliases += [item.get(key) for item in states for key in ("initial", "launch", "capture")]
    aliases += [item.get(key) for item in output_signals for key in ("launch", "capture")]
    if not all(isinstance(name, str) and name for name in aliases):
        _missing("contains an incomplete native frame mapping")
    aliases = [_name(name) for name in aliases]
    if len(set(aliases)) != len(aliases):
        _missing("contains ambiguous native frame signal identities")
    required = {port.name: port.width for port in inputs}
    required.update({_name(item[key]): 1 for item in states for key in ("initial", "launch", "capture")})
    required.update({_name(item[key]): port.width for item, port in zip(output_signals, outputs) for key in ("launch", "capture")})
    offset, drive = len(context.chain.cells), []
    for port in inputs:
        if port.name != controls["clock"]:
            drive.append(Field(port, offset))
            offset += port.width
    frames = []
    for _ in range(2):
        observe = []
        for port in outputs:
            observe.append(Field(port, offset))
            offset += port.width
        frames.append(Frame(tuple(drive), tuple(observe)))
    state_offset, width = offset, offset + len(context.chain.cells)
    rows = []
    for model in models:
        if not isinstance(model, dict) or not isinstance(model.get("path"), str) or model.get("variant", "nr") != "nr":
            _missing("needs native full-LOC model files rather than held-state variants")
        path = (project / model["path"]).resolve()
        if not path.is_relative_to(project):
            _missing("native model path is outside its producing project")
        values = _wave_values(path, required)
        if any(values.get(name, fixed.get(name)) != value for name, value in fixed.items()):
            _missing("native samples conflict with their capture-control constraints")
        if any(values.get(name, fixed[name]) != 0 for name in zero_controls):
            _missing("native samples conflict with the scan or pre-edge clock protocol")
        word = sum(values[_name(state_map[cell]["initial"])] << index for index, cell in enumerate(context.chain.cells))
        for field in drive:
            word |= values[field.port.name] << field.offset
        for frame, key in zip(frames, ("launch", "capture")):
            for field, item in zip(frame.observe, output_signals):
                word |= values[_name(item[key])] << field.offset
        for index, cell in enumerate(context.chain.cells):
            word |= values[_name(state_map[cell]["capture"])] << (state_offset + index)
        rows.append(f"{word:0{width}b}")
    return rows, tuple(frames), state_offset, width


def prepare_two_pattern_replay(project, directory, *, state, config, report, model_name) -> Path:
    """Replay every native detecting LOC model through the delivered scan DUT."""
    if not isinstance(model_name, str) or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", model_name) is None:
        _missing("needs a valid replay case identifier")
    project, directory = Path(project).resolve(), Path(directory).resolve()
    context = _context(project, state, config)
    metadata = report.get("native_two_pattern_models") if isinstance(report, dict) else None
    rows, frames, state_offset, width = _two_pattern_vectors(project, context, metadata)
    manifest = _write_replay(context, directory, rows, frames, state_offset, width, model_name)
    return _check_pg_models(context, manifest, state, project)
