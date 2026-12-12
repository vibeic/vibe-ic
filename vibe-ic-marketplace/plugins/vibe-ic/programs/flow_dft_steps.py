"""Native scan replacement, stitching and serial replay on LibreLane State."""
from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess

from librelane.state import DesignFormat, State
from librelane.steps import Step, StepError, StepException
from librelane.steps.openroad import OpenROADStep


def _l20(project):
    from l_doc_consumer_contract import load_l_doc, l_doc_fields

    _, document = load_l_doc(Path(project), "L20")
    return l_doc_fields(document) if isinstance(document, dict) else None


def declared_tap(project):
    """The IEEE 1149.1 TAP the design documents declare in L20, or None."""
    document = _l20(project)
    tap = document.get("jtag_tap") if document else None
    return tap if isinstance(tap, dict) and tap.get("pins") else None


def scan_intent(project, *, allow_mbist=False):
    document = _l20(project)
    if document is None:
        raise StepException("NOT_MEASURED: L20 scan controls are missing")
    chains = document.get("scan_chains") or []
    if not chains and declared_tap(project):
        return None, None
    if not chains and allow_mbist and ("scan_required" not in document or document["scan_required"] is False):
        from flow_mbist import declared_memories

        if declared_memories(document):
            return None, None
    if len(chains) != 1 or not isinstance(chains[0], dict):
        raise StepException("NOT_MEASURED: serial replay needs one documented scan chain")
    chain = chains[0]
    if any(not chain.get(key) for key in ("scan_in", "scan_out", "scan_enable", "clock")):
        raise StepException("NOT_MEASURED: L20 scan input/output/enable/clock is missing")
    reset = document.get("test_mode", {}).get("reset")
    if not isinstance(reset, dict) or reset.get("shift_value") not in (0, 1) or not reset.get("signal"):
        raise StepException("NOT_MEASURED: L20 reset level during scan shift is missing")
    return chain, reset


def functional_level(project, chain):
    """The scan-enable level L20 documents for functional (capture) operation
    (test_mode.functional_values), or None when it is not documented."""
    document = _l20(project) or {}
    values = (document.get("test_mode") or {}).get("functional_values")
    level = values.get(chain["scan_enable"]) if isinstance(values, dict) else None
    return level if type(level) is int and level in (0, 1) else None


def shift_level(project, chain):
    """The scan-enable level that shifts: the opposite of the functional level L20 documents
    (test_mode.functional_values); 1 when no functional level is documented (active-high)."""
    level = functional_level(project, chain)
    return 1 - level if level is not None else 1


_SCAN_FLUSH_PATTERNS = 4
_SCAN_FLUSH_SHIFTS_PER_BIT = 2


def serial_bench(top, ports, chain, reset, bits, period, supplies=None, bridged=(), shift_level=1):
    """``bridged``: receiver pads whose chip port is inout; the bench drives each through a wire."""
    from flow_chip_inputs import _identifier

    supplies = supplies or {}
    groups = {}
    for name, direction in ports.items():
        match = re.fullmatch(r"(.+)\[(\d+)\]", name)
        base, index = (match[1], int(match[2])) if match else (name, None)
        group = groups.setdefault(base, {"direction": direction, "bits": [], "supplied": False})
        group["bits"].append(index)
        group["supplied"] |= name in supplies
    helper_names = ("expected", "i", "p", "errors", "checked", "bit_in", "pulse", "dut")
    used = {name.lstrip("\\").rstrip() for name in groups}
    prefix = "__vibeic_scan"
    while any(f"{prefix}_{name}" in used or name.startswith(f"{prefix}_pad_") for name in [*helper_names, *used]):
        prefix += "_"
    declarations, connections = [], []
    for name, group in groups.items():
        indices = group["bits"]
        width = "" if indices == [None] else f"[{max(indices)}:{min(indices)}] "
        kind = "reg" if group["direction"] == "INPUT" and not group["supplied"] else "wire"
        declarations.append(f"{kind} {width}{_identifier(name)}" + ("=0;" if kind == "reg" else ";"))
        if kind == "reg" and name in bridged:
            pad = f"{prefix}_pad_{len(connections)}"
            declarations.append(f"wire {width}{pad};\nassign {pad}={_identifier(name)};")
            connections.append(f".{_identifier(name)}({pad})")
        else:
            connections.append(f".{_identifier(name)}({_identifier(name)})")

    def expression(name):
        match = re.fullmatch(r"(.+)(\[\d+\])", name)
        return _identifier(match[1]) + match[2] if match else _identifier(name)

    expected, index, pattern, errors, checked, bit_in, pulse, instance = (
        f"{prefix}_{name}" for name in helper_names)
    clock, enable, source, output = (expression(chain[key]) for key in
                                     ("clock", "scan_enable", "scan_in", "scan_out"))
    return ("`timescale 1ns/1ps\nmodule tb;\n" + "\n".join(declarations)
        + "\n" + "\n".join(f"assign {expression(name)}=1'b{level};" for name, level in supplies.items())
        + f"\n{_identifier(top)} {instance}({','.join(connections)});\n"
        + f"reg [{bits-1}:0] {expected}; integer {index},{pattern},{errors}=0,{checked}=0;reg {bit_in};\n"
        + f"task {pulse};begin #{period/2};{clock}=1;#{period/2};{clock}=0;end endtask\n"
        + f"initial begin {enable}={shift_level};{expression(reset['signal'])}={reset['shift_value']};{source}=0;\n"
        + f"for({index}=0;{index}<{bits};{index}={index}+1) {pulse}; {expected}=0;\n"
        + f"for({pattern}=0;{pattern}<{_SCAN_FLUSH_PATTERNS};{pattern}={pattern}+1) "
        + f"for({index}=0;{index}<{_SCAN_FLUSH_SHIFTS_PER_BIT * bits};{index}={index}+1) begin\n"
        + f"if({output} !== {expected}[{bits-1}]) {errors}={errors}+1;\n"
        + f"{bit_in}=({pattern}==0)?0:({pattern}==1)?1:({pattern}==2)?({index}%2):!({index}%2);\n"
        + f"{source}={bit_in};{pulse};{expected}=({expected}<<1)|{bit_in};\n"
        + f"if({output} !== {expected}[{bits-1}]) {errors}={errors}+1;{checked}={checked}+1;end\n"
        + f'$display("SCAN_FLUSH checked=%0d errors=%0d",{checked},{errors});\n'
        + f'if({errors}) $fatal(1,"scan flush mismatch");$finish;end\nendmodule\n')


def simulate(step, state, bench_text, prefix):
    """Compile and run one Icarus bench on the current gate netlist; return the log."""
    from sdf_gate_sim import netlist_used_cells, verilog_model_closure

    folder = Path(step.step_dir)
    bench = folder / f"{prefix}_tb.v"
    bench.write_text(bench_text)
    text = Path(state[DesignFormat.NETLIST]).read_text()
    models = [Path(str(path)) for key in ("CELL_VERILOG_MODELS", "PAD_VERILOG_MODELS")
              for path in step.config.get(key) or []]
    models = verilog_model_closure(models, netlist_used_cells(text))["files"]
    if not models:
        raise StepException("NOT_MEASURED: native cell simulation models are missing")
    executable = folder / f"{prefix}.vvp"
    commands = [("compile", ["iverilog", "-g2012", "-DFUNCTIONAL", "-s", "tb", "-o", str(executable),
                              *map(str, models), str(state[DesignFormat.NETLIST]), str(bench)]),
                ("simulate", ["vvp", str(executable)])]
    for name, command in commands:
        try:
            process = subprocess.run(command, capture_output=True, text=True)
        except FileNotFoundError as exc:
            raise StepException(f"NOT_MEASURED: {exc}") from exc
        log = process.stdout + process.stderr
        (folder / f"{prefix}_{name}.log").write_text(log)
        if process.returncode:
            raise StepError(f"Native {prefix} {name} exited {process.returncode}; see {prefix}_{name}.log")
    return log


def _block(path):
    import odb

    database = odb.dbDatabase.create()
    odb.read_db(database, str(path))
    return database, database.getChip().getBlock()


def _interface(step, state, block):
    """The netlist's package ports with directions, and the supply levels a bench ties."""
    from testbench_gen import _parse_ports

    text = Path(state[DesignFormat.NETLIST]).read_text()
    declared = {name for _, _, name in _parse_ports(text, step.config["DESIGN_NAME"])}
    supplies = {str(name): level for key, level in (("VDD_NETS", 1), ("GND_NETS", 0))
                for name in step.config.get(key) or []}
    supplies.update({port.getName(): int(port.getSigType() == "POWER")
                     for port in block.getBTerms() if port.getSigType() in ("POWER", "GROUND")})
    ports = {port.getName(): port.getIoType() for port in block.getBTerms()
             if port.getName() not in supplies or re.sub(r"\[\d+\]$", "", port.getName()) in declared}
    return ports, {name: level for name, level in supplies.items() if name in ports}


def bench_directions(ports, supplies, inputs, supply_bonds):
    """The scan bench's view of the chip pins: (ports, bridged).

    An inout pin the declared binding names as a logical input is an input, driven through a
    bridge. An inout pin the chip producer records as a supply pad's bond terminal
    (``supply_bond_ports``) carries no core function and is left undriven, as the GLS bench
    leaves it. Every other inout pin refuses: the bench has no bidirectional stimulus, and an
    unrecorded pin is never assumed to be pad-only."""
    ports, bridged = dict(ports), set()
    for name, direction in list(ports.items()):
        base = re.sub(r"\[\d+\]$", "", name)
        if direction in ("INPUT", "OUTPUT") or name in supplies:
            continue
        if base in inputs:
            ports[name] = "INPUT"
            bridged.add(base)
        elif base not in supply_bonds:
            raise StepException("NOT_MEASURED: native serial replay has no bidirectional-port stimulus")
    return ports, bridged


def replay(step, state, metric):
    chain, reset = scan_intent(step.config["DESIGN_DIR"], allow_mbist=metric == "scan_test_protocol_integrity")
    if chain is None:
        return {}
    _, block = _block(state[DesignFormat.ODB])
    dft = block.getDft()
    native_chains = list(dft.getScanChains()) if dft else []
    bits = sum(cell.getBits() for item in native_chains for part in item.getScanPartitions()
               for group in part.getScanLists() for cell in group.getScanInsts())
    ports, supplies = _interface(step, state, block)
    endpoints = [chain[key] for key in ("scan_in", "scan_out", "scan_enable", "clock")]
    if not bits or any(name not in ports for name in [*endpoints, reset["signal"]]):
        raise StepException("NOT_MEASURED: native scan chain or documented endpoint is missing")
    bridged = set()
    if any(direction not in ("INPUT", "OUTPUT") and name not in supplies for name, direction in ports.items()):
        # Receiver pads are inout at the chip boundary; the declared DUT binding (the chip
        # producer's logical directions, as the GLS and fault-grading benches use) names them.
        from sdf_gate_sim import declared_dut_binding
        try:
            binding = declared_dut_binding(Path(step.config["DESIGN_DIR"]), None,
                                           Path(state[DesignFormat.NETLIST]).read_text())
        except (OSError, ValueError, KeyError) as exc:
            raise StepException(f"NOT_MEASURED: native serial replay has no bidirectional-port stimulus: {exc}") from exc
        ports, bridged = bench_directions(ports, supplies, binding.get("input_ports") or {},
                                          set(binding.get("supply_bond_ports") or ()))
    folder = Path(step.step_dir)
    log = simulate(step, state, serial_bench(step.config["DESIGN_NAME"], ports, chain, reset,
                                             bits, float(step.config["CLOCK_PERIOD"]), supplies, bridged,
                                             shift_level(step.config["DESIGN_DIR"], chain)), "scan")
    match = re.search(r"^SCAN_FLUSH checked=(\d+) errors=(\d+)[ \t]*\r?$", log, re.MULTILINE)
    if not match:
        raise StepException("NOT_MEASURED: Icarus produced no scan-flush result")
    checked, errors = map(int, match.groups())
    expected = _SCAN_FLUSH_PATTERNS * _SCAN_FLUSH_SHIFTS_PER_BIT * bits
    if errors == 0 and checked != expected:
        raise StepException(f"NOT_MEASURED: Icarus scan flush checked {checked} of {expected} edges")
    report = {"chain_bits": bits, "checked_edges": checked, "errors": errors}
    (folder / "scan_flush.json").write_text(json.dumps(report, indent=2) + "\n")
    return {metric: errors, "dft__scan__bits": bits, "dft__scan__checked_edges": checked}


def _synthesize(step, folder, source, top):
    """Map the generated RTL to the step's standard cells with Yosys; return its JSON module."""
    from librelane.common import process_list_file

    libraries = [str(path) for path in step.toolbox.filter_views(step.config, step.config["LIB"])]
    excluded = set(step.config.get("EXTRA_EXCLUDED_CELLS") or [])
    for key in ("SYNTH_EXCLUDED_CELL_FILE", "PNR_EXCLUDED_CELL_FILE"):
        if step.config.get(key):
            excluded.update(process_list_file(step.config[key]))
    mapped = step.toolbox.remove_cells_from_lib(frozenset(libraries), excluded_cells=frozenset(excluded))
    liberty = " ".join(f"-liberty {path}" for path in mapped)
    high, low = (step.config[key].split("/") for key in ("SYNTH_TIEHI_CELL", "SYNTH_TIELO_CELL"))
    script = folder / f"{top}.ys"
    script.write_text("\n".join([
        *(f"read_liberty -lib -ignore_miss_dir {path}" for path in mapped),
        f"read_verilog -sv {source}", f"synth -flatten -top {top}",
        f"dfflibmap {liberty}", f"abc {liberty}",
        f"hilomap -singleton -hicell {high[0]} {high[1]} -locell {low[0]} {low[1]}",
        "opt_clean -purge", f"stat {liberty}",
        f"write_json {folder / (top + '.json')}", f"write_verilog -noattr {folder / (top + '.nl.v')}", ""]))
    process = subprocess.run(["yosys", "-q", "-l", str(folder / f"{top}.yosys.log"), "-s", str(script)],
                             capture_output=True, text=True)
    if process.returncode:
        raise StepError(f"Yosys {top} synthesis exited {process.returncode}; see {top}.yosys.log")
    return json.loads((folder / f"{top}.json").read_text())["modules"][top]


def _merge(block, module, bindings, prefix):
    """Instantiate the mapped cells in the chip block and connect the bound ports."""
    import odb

    database = block.getDataBase()
    nets = {}
    for name, port in module["ports"].items():
        for index, bit in enumerate(port["bits"]):
            net = bindings[(name, index)]
            if bit in nets and nets[bit] is not net:
                raise StepError(f"Mapped port {name} aliases another port")
            nets[bit] = net
    create_net = getattr(odb.dbNet, "create", None) or odb.dbNet_create
    create_inst = getattr(odb.dbInst, "create", None) or odb.dbInst_create
    for number, (name, cell) in enumerate(module["cells"].items()):
        master = database.findMaster(cell["type"])
        if master is None:
            raise StepError(f"Mapped cell type {cell['type']} has no LEF master")
        instance = create_inst(block, master, f"{prefix}{number}")
        for pin, bits in cell["connections"].items():
            for bit in bits:
                if bit in ("0", "1", "x", "z"):
                    raise StepError(f"Mapped cell {name} pin {pin} has a constant {bit}")
                if bit not in nets:
                    nets[bit] = create_net(block, f"{prefix}n{bit}")
                instance.findITerm(pin).connect(nets[bit])
    return len(module["cells"])


class _BoundaryViews(OpenROADStep):
    id = "VibeIC.BoundaryScanViews"
    inputs = [DesignFormat.ODB, DesignFormat.SDC.mkOptional()]
    outputs = [DesignFormat.ODB, DesignFormat.NETLIST, DesignFormat.POWERED_NETLIST]

    def prepare_env(self, env, state):
        env = super().prepare_env(env, state)
        env.pop("_SDC_IN", None)
        if sdc := state.get(DesignFormat.SDC):
            env["_SDC_IN"] = str(sdc)
        return env

    def get_script_path(self):
        path = Path(self.step_dir) / "views.tcl"
        path.write_text("source $::env(SCRIPTS_DIR)/openroad/common/io.tcl\nread_current_odb\nwrite_views\n")
        return str(path)


def boundary_scan(step, state, tap):
    """Insert the declared TAP and boundary register, write its BSDL and replay its SVF.

    Returns the updated views and the metrics. The register sits between each
    functional pad's core terminal and the core; with the TAP in reset the
    pads connect straight through to the core.
    """
    import boundary_scan as bsc

    project = Path(step.config["DESIGN_DIR"])
    asked = bsc.questions(tap)
    if asked:
        raise StepException("NOT_MEASURED: boundary scan is declared but not complete: " + " ".join(asked))
    try:
        preparation = json.loads((project / "work/flow/chip/preparation.json").read_text())
        pads = preparation["pads"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise StepException("NOT_MEASURED: boundary scan needs the chip pad ring preparation") from exc
    chain, _ = scan_intent(project)
    clocks = step.config.get("CLOCK_PORT") or []
    clocks = {clocks} if isinstance(clocks, str) else set(clocks)
    clocks |= {chain["clock"]} if chain else set()
    register, unsupported = bsc.cells(pads, tap["pins"], clocks)
    if unsupported:
        raise StepException("NOT_MEASURED: boundary cells for these pads are not built: " + ", ".join(unsupported))
    tdo_pad = next((name for name, pad in pads.items() if pad.get("port") == tap["pins"]["TDO"]), None)
    enable = (pads.get(tdo_pad) or {}).get("output_enable")
    owned = (pads.get(tdo_pad) or {}).get("enable_connections")
    if owned:
        raise StepException("NOT_MEASURED: the TDO pad's output enable (" + ", ".join(sorted(owned)) + ") is already "
                            "bound by an L9 output-enable declaration; IEEE 1149.1 needs the TAP to drive it. "
                            "Which one owns the TDO enable?")
    if not enable:
        raise StepException("NOT_MEASURED: IEEE 1149.1 needs TDO released outside Shift-DR/Shift-IR, but the TDO "
                            "pad master declares no single three_state enable pin. Which tri-state pad drives TDO?")
    folder = Path(step.step_dir) / "boundary_scan"
    folder.mkdir(parents=True, exist_ok=True)
    source = folder / "vibeic_bscan.v"
    source.write_text(bsc.rtl(tap, register, enable_level=enable["level"]))
    module = _synthesize(step, folder, source, "vibeic_bscan")

    import odb

    database, block = _block(state[DesignFormat.ODB])
    create_net = getattr(odb.dbNet, "create", None) or odb.dbNet_create

    def terminal(port):
        instance = next(name for name, pad in pads.items() if pad.get("port") == port)
        item = block.findInst(instance)
        if item is None:
            raise StepException(f"NOT_MEASURED: pad {instance} for {port} is not in the netlist")
        return item.findITerm(pads[instance]["core_pin"])

    def net(name, iterm=None):
        current = iterm.getNet() if iterm is not None else None
        if current is None:
            current = create_net(block, name)
            if iterm is not None:
                iterm.connect(current)
        return current

    def split(iterm, name):
        old = net(name + "_core", iterm)
        fresh = create_net(block, name + "_pad")
        iterm.disconnect()
        iterm.connect(fresh)
        return old, fresh

    bindings = {}
    roles = {"tck": "TCK", "tms": "TMS", "tdi": "TDI", "trst_n": "TRST", "tdo": "TDO"}
    for port, role in roles.items():
        bindings[(port, 0)] = net(f"vibeic_jtag_{port}", terminal(tap["pins"][role]))
    # The TDO pad's enable pin leaves its tie and follows the TAP's tdo_enable.
    pin = block.findInst(tdo_pad).findITerm(enable["pin"])
    tie = pin.getNet()
    pin.disconnect()
    bindings[("tdo_enable", 0)] = net("vibeic_jtag_tdo_enable", pin)
    if tie is not None and not tie.getBTerms() and all(item.isOutputSignal() for item in tie.getITerms()):
        # The tie cell drove only that enable pin; nothing reads it any more.
        drivers = [item.getInst() for item in tie.getITerms()]
        (getattr(odb.dbNet, "destroy", None) or odb.dbNet_destroy)(tie)
        for cell in drivers:
            (getattr(odb.dbInst, "destroy", None) or odb.dbInst_destroy)(cell)
    for index, cell in enumerate(register):
        iterm = terminal(cell["port"])
        if cell["kind"] == "observe":
            bindings[(f"obs_pad_{index}", 0)] = net(f"vibeic_bsr_{index}", iterm)
        elif cell["kind"] == "input":
            core, pad = split(iterm, f"vibeic_bsr_{index}")
            bindings[(f"in_pad_{index}", 0)], bindings[(f"in_core_{index}", 0)] = pad, core
        else:
            core, pad = split(iterm, f"vibeic_bsr_{index}")
            bindings[(f"out_core_{index}", 0)], bindings[(f"out_pad_{index}", 0)] = core, pad
    count = _merge(block, module, bindings, "vibeic_bscan_")
    merged = folder / "merged.odb"
    odb.write_db(database, str(merged))
    views = _BoundaryViews(step.config, State(state, overrides={DesignFormat.ODB: Path(merged)})).start(
        toolbox=step.toolbox, step_dir=str(folder / "views"))
    final = State(state, overrides={key: views[key] for key in _BoundaryViews.outputs})

    _, block = _block(final[DesignFormat.ODB])
    ports, supplies = _interface(step, final, block)
    kinds = {name: {"INPUT": "in", "OUTPUT": "out"}.get(direction, "linkage")
             for name, direction in ports.items()}
    kinds.update({name: "linkage" for name in supplies})
    pins = bsc.package_pins(project, tap.get("package_pins") or {})
    top = step.config["DESIGN_NAME"]
    description = bsc.bsdl(top, kinds, register, tap, pins, pads)
    (folder / f"{top}.bsdl").write_text(description)
    info = bsc.read_bsdl(description)
    program = bsc.svf(info, tap["tck_max_hz"])
    (folder / f"{top}.svf").write_text(program)
    steps = bsc.vectors(program, ports)
    period = 1e9 / tap["tck_max_hz"]
    log = simulate(step, final, bsc.bench(top, ports, supplies, tap, steps, period,
                                          enable=("vibeic_jtag_tdo_enable", enable["level"])), "bscan")
    match = re.search(r"BSCAN_REPLAY checked=(\d+) errors=(\d+)", log)
    if not match:
        raise StepException("NOT_MEASURED: Icarus produced no boundary-scan replay result")
    checked, errors = map(int, match.groups())
    counts = re.search(r"BSCAN_COUNTS (.*)", log)
    counts = {key: int(value) for key, value in re.findall(r"(\w+)=(\d+)", counts[1])} if counts else {}
    report = {"cells": len(register), "mapped_instances": count, "idcode": f"0x{tap['idcode']:08X}",
              "tdo_and_pad_checks": checked, "errors": errors, "checks_by_kind": counts,
              "not_measured": "masked shift samples check only that TDO is not Z; their value, drive source "
                              "and contention with another driver are not measured",
              "files": [f"boundary_scan/{top}.bsdl", f"boundary_scan/{top}.svf"],
              "register": register}
    (folder / "boundary_scan.json").write_text(json.dumps(report, indent=2) + "\n")
    return {key: final[key] for key in _BoundaryViews.outputs}, final, {
        "boundary_scan_errors": errors, "dft__bscan__cells": len(register),
        "dft__bscan__checked": checked, "dft__bscan__instances": count}


class ScanTool(OpenROADStep):
    outputs = [DesignFormat.ODB, DesignFormat.NETLIST, DesignFormat.POWERED_NETLIST]
    metric = "scan_test_protocol_integrity"
    physical = False

    def get_script_path(self):
        from flow_chip_inputs import _tcl_word

        chain, _ = scan_intent(self.config["DESIGN_DIR"], allow_mbist=not self.physical)
        if chain is None:
            path = Path(self.step_dir) / "scan.tcl"
            path.write_text("source $::env(SCRIPTS_DIR)/openroad/common/io.tcl\n"
                            + ("read_current_odb\n" if self.physical else
                               "read_pnr_libs\nread_lefs\nread_current_netlist\n") + "write_views\n")
            return str(path)
        kind = self.config.meta.flow
        if kind not in ("Chip", "Classic"):
            raise StepException("NOT_MEASURED: native scan needs a Chip or Classic run context")
        chip = kind == "Chip"
        endpoints = {key: chain[key] for key in ("scan_enable", "scan_in", "scan_out")}
        prepared = Path(self.config["DESIGN_DIR"]) / "work/flow/chip/preparation.json"
        if chip:
            try:
                document = json.loads(prepared.read_text())
            except (OSError, ValueError) as exc:
                raise StepException("NOT_MEASURED: chip scan pad preparation is missing or unusable") from exc
            chip_pads = document.get("pads") if isinstance(document, dict) else None
            if not isinstance(chip_pads, dict):
                raise StepException("NOT_MEASURED: chip scan pad mappings are missing or unusable")
            pins = {}
            for instance, pad in chip_pads.items():
                if not isinstance(pad, dict):
                    raise StepException("NOT_MEASURED: chip scan pad mapping is unusable")
                port, pin = pad.get("port"), pad.get("core_pin")
                if port is None or pin is None:
                    continue
                if not all(isinstance(value, str) and value.strip() for value in (instance, port, pin)):
                    raise StepException("NOT_MEASURED: chip scan pad mapping is unusable")
                pins[port] = instance + "/" + pin
            for role, port in endpoints.items():
                if port not in pins:
                    raise StepException(f"NOT_MEASURED: {port} has no chip pad core pin")
                endpoints[role] = pins[port]
        commands = ['source $::env(SCRIPTS_DIR)/openroad/common/io.tcl']
        commands += (["read_current_odb"] if self.physical else
                     ["read_pnr_libs", "read_lefs", "read_current_netlist", "scan_replace"])
        commands += ["set_dft_config -max_chains 1 -scan_enable_name_pattern " + _tcl_word(endpoints["scan_enable"])
                     + " -scan_in_name_pattern " + _tcl_word(endpoints["scan_in"])
                     + " -scan_out_name_pattern " + _tcl_word(endpoints["scan_out"])]
        if not chip:
            commands += ["set scan_block [ord::get_db_block]",
                         "set scan_out_name " + _tcl_word(chain["scan_out"]),
                         'if {[$scan_block findBTerm $scan_out_name] eq "NULL"} {',
                         "    set scan_out_net [$scan_block findNet $scan_out_name]",
                         '    if {$scan_out_net eq "NULL"} {',
                         "        set scan_out_net [odb::dbNet_create $scan_block $scan_out_name]",
                         "    }",
                         "    set scan_out_port [odb::dbBTerm_create $scan_out_net $scan_out_name]",
                         "    $scan_out_port setIoType OUTPUT",
                         "    $scan_out_port setSigType SCAN",
                         "}"]
        commands += ["report_dft_config", "report_dft_plan -verbose", "execute_dft_plan", "write_views"]
        path = Path(self.step_dir) / "scan.tcl"
        path.write_text("\n".join(commands) + "\n")
        return str(path)

    def run(self, state_in, **kwargs):
        from flow_mbist import ATTACHED, attach, declared_memories

        project = self.config["DESIGN_DIR"]
        tap = None if self.physical else declared_tap(project)
        document = None if self.physical else _l20(project)
        memories = declared_memories(document)
        if memories and (tap or (document or {}).get("jtag_tap")
                         or scan_intent(project, allow_mbist=True)[0]):
            raise StepException("NOT_MEASURED: combined scan/TAP and MBIST replay is unsupported")
        views, metrics = super().run(state_in, **kwargs)
        state = State(state_in, overrides=views)
        if tap:
            views, state, inserted = boundary_scan(self, state, tap)
            metrics.update(inserted)
        metrics.update(replay(self, state, self.metric))
        if memories:
            views = attach(self, state, memories)
            metrics[ATTACHED] = len(memories)
        return views, metrics


@Step.factory.register()
class ScanInsertion(ScanTool):
    id = "VibeIC.ScanInsertion"
    name = "Native scan replacement and logical stitching"
    inputs = [DesignFormat.NETLIST, DesignFormat.SDC]


@Step.factory.register()
class PhysicalScan(ScanTool):
    id = "VibeIC.PhysicalScan"
    name = "Native physical scan stitching and replay"
    inputs = [DesignFormat.ODB, DesignFormat.NETLIST, DesignFormat.SDC]
    outputs = [DesignFormat.ODB, DesignFormat.NETLIST, DesignFormat.DEF, DesignFormat.POWERED_NETLIST]
    physical = True
    metric = "scan_flush_errors"


class _ScanViews(OpenROADStep):
    id = "VibeIC.ScanPoweredViews"
    inputs = [DesignFormat.NETLIST, DesignFormat.ODB, DesignFormat.SDC.mkOptional()]
    outputs = [DesignFormat.ODB, DesignFormat.POWERED_NETLIST]
    from_netlist = False

    def prepare_env(self, env, state):
        env = super().prepare_env(env, state)
        env.pop("_SDC_IN", None)
        if sdc := state.get(DesignFormat.SDC):
            env["_SDC_IN"] = str(sdc)
        return env

    def get_script_path(self):
        commands = ['source $::env(SCRIPTS_DIR)/openroad/common/io.tcl']
        commands += (["read_pnr_libs", "read_lefs", "read_current_netlist"]
                     if self.from_netlist else ["read_current_odb"])
        path = Path(self.step_dir) / "powered.tcl"
        path.write_text("\n".join([*commands, "write_views"]) + "\n")
        return str(path)


@Step.factory.register()
class ScanPreservation(Step):
    id = "VibeIC.ScanPreservation"
    name = "Native post-resynthesis serial scan replay"
    inputs = [DesignFormat.NETLIST, DesignFormat.ODB]
    outputs = [DesignFormat.POWERED_NETLIST]

    def run(self, state_in, **kwargs):
        metrics = replay(self, state_in, "scan_preservation_errors")
        folder = Path(self.step_dir)
        current = _ScanViews(self.config, state_in)
        current.from_netlist = True
        state = current.start(toolbox=self.toolbox, step_dir=str(folder / "current_netlist"))
        if state.get(DesignFormat.JSON_HEADER):
            power = Step.factory.get("Odb.SetPowerConnections")(self.config, state)
            state = power.start(toolbox=self.toolbox, step_dir=str(folder / "power_connections"))
        powered = _ScanViews(self.config, state).start(
            toolbox=self.toolbox, step_dir=str(folder / "powered_view"))
        return {DesignFormat.POWERED_NETLIST: powered[DesignFormat.POWERED_NETLIST]}, metrics
