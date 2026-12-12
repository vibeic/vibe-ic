"""IEEE 1149.1 boundary scan for a chip whose documents ask for it.

The design documents declare the test access port: a table in a boundary-scan
(or JTAG / IEEE 1149.1) section names the signal that plays each TAP role, and a
Parameter / Value table in the same section binds ``IDCODE`` and ``TCK maximum
frequency``. Values are read only from those table cells, never from prose. Nothing is
inserted for a design whose documents do not declare it; a declared port with
a missing value is reported with the question, never filled in.

This module holds the parts that need no EDA tool: the declaration reader, the
TAP controller and boundary-register RTL, the BSDL description of the final
netlist, the SVF sequences derived from that BSDL and the gate-level replay
bench. ``flow_dft_steps`` runs Yosys, OpenROAD and Icarus on them.
"""
from __future__ import annotations

import re
from pathlib import Path

ROLES = ("TCK", "TMS", "TDI", "TDO", "TRST")
IR_LENGTH = 4
# EXTEST, SAMPLE/PRELOAD and BYPASS are mandatory (IEEE 1149.1-2013 clause 8);
# IDCODE is the optional device-identification instruction. BYPASS is all ones
# and every unused opcode also selects the bypass register.
OPCODES = {"EXTEST": 0b0000, "SAMPLE": 0b0001, "PRELOAD": 0b0001, "IDCODE": 0b0010, "BYPASS": 0b1111}
IR_CAPTURE = 0b0001

_SECTION_RE = re.compile(r"boundary[- ]scan|\bJTAG\b|1149\.1|test access port", re.I)
_HEADING_RE = re.compile(r"^\s*(#{1,6})\s+(.+?)\s*$")
_IDCODE_VALUE_RE = re.compile(r"0x([0-9A-Fa-f_]{1,11})")
_FREQUENCY_VALUE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(MHz|kHz|Hz)")
# Parameter-table keys (letters only, lower case) and what they bind.
_PARAMETERS = {"idcode": "idcode", "tckmaximumfrequency": "tck_max_hz", "maximumtckfrequency": "tck_max_hz"}
_UNIT = {"mhz": 1e6, "khz": 1e3, "hz": 1.0}


def _cells(line):
    line = line.strip()
    if not line.startswith("|") or re.fullmatch(r"[\s|:\-]+", line):
        return None
    return [cell.strip() for cell in line.strip("|").split("|")]


def _key(text):
    return re.sub(r"[^a-z]", "", text.lower())


def _documents(project):
    root = Path(project) / "input" / "docs"
    if not root.is_dir():
        return []
    return [path for path in sorted(root.rglob("*"))
            if path.is_file() and path.suffix.lower() in {".md", ".markdown", ".txt", ".rst"}]


def declared_tap(project):
    """The documented TAP, or None when no document declares one."""
    project = Path(project)
    found = None
    for path in _documents(project):
        headings, columns, parameters = [], None, None
        rows, values = {}, {}
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        source = path.relative_to(project).as_posix()

        def close():
            if rows:
                idcode = _IDCODE_VALUE_RE.fullmatch(values.get("idcode", ""))
                tck = _FREQUENCY_VALUE_RE.fullmatch(values.get("tck_max_hz", ""))
                unreadable = [f"{name} value {values[name]!r}" for name, match in
                              (("idcode", idcode), ("tck_max_hz", tck)) if name in values and not match]
                return {
                    "pins": {role: rows[role][0] for role in ROLES if role in rows},
                    "package_pins": {name: pin for name, pin in rows.values() if pin is not None},
                    "idcode": int(idcode[1].replace("_", ""), 16) if idcode else None,
                    "tck_max_hz": float(tck[1]) * _UNIT[tck[2].lower()] if tck else None,
                    "unreadable": unreadable,
                    "source": {"document": source, "section": " / ".join(headings)},
                }
            return None

        in_section = False
        for line in lines + ["# end"]:
            heading = _HEADING_RE.match(line)
            if heading:
                if in_section and rows:
                    if found is not None:
                        return {**found, "conflict": "More than one document section declares a TAP."}
                    found = close()
                title = heading[2]
                headings = [title]
                in_section, columns, parameters = bool(_SECTION_RE.search(title)), None, None
                rows, values = {}, {}
                continue
            if not in_section:
                continue
            cells = _cells(line)
            if cells is None:
                if line.strip().startswith("|"):
                    continue
                columns = parameters = None
                continue
            keys = [_key(cell) for cell in cells]
            if keys[0] in {"signal", "port", "pin"} and any("role" in key for key in keys):
                columns = (next(i for i, key in enumerate(keys) if "role" in key),
                           next((i for i, key in enumerate(keys) if key.startswith("packagepin")), None))
                parameters = None
                continue
            if keys[:2] == ["parameter", "value"]:
                columns, parameters = None, True
                continue
            if parameters and len(cells) >= 2 and keys[0] in _PARAMETERS:
                values[_PARAMETERS[keys[0]]] = cells[1].strip("` ")
                continue
            if columns is None or len(cells) <= columns[0]:
                continue
            role = re.sub(r"[^A-Z]", "", cells[columns[0]].upper())
            role = "TRST" if role.startswith("TRST") else role
            name = cells[0].strip("` ")
            if role in ROLES and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
                pin = cells[columns[1]].strip("` ") if columns[1] is not None and len(cells) > columns[1] else ""
                rows[role] = (name, int(pin) if pin.isdigit() else None)
    return found


def questions(tap):
    """What the documents still have to state before the TAP can be built."""
    asked = []
    if tap.get("conflict"):
        asked.append(tap["conflict"] + " Which one is current?")
    for role in ROLES:
        if role not in tap["pins"]:
            asked.append(f"Which chip pin is the TAP {role} signal?")
    for item in tap.get("unreadable") or []:
        asked.append(f"The TAP parameter table states {item}, which is not a value of that kind. What is it?")
    if tap.get("idcode") is None:
        asked.append("What IDCODE value (32 bits: version, part number, JEDEC manufacturer identity, "
                     "bit 0 = 1) does the device identification register hold?")
    elif tap["idcode"] >> 32 or not tap["idcode"] & 1:
        asked.append(f"The declared IDCODE 0x{tap['idcode']:X} is not 32 bits with bit 0 = 1 "
                     "(IEEE 1149.1 clause 12.1.1). What is the correct value?")
    if not tap.get("tck_max_hz"):
        asked.append("What is the maximum TCK frequency the board tester may use? "
                     "(Parameter table row `TCK maximum frequency`.)")
    return asked


def cells(pads, tap_pins, clocks):
    """Boundary-register cells in register order (cell 0 is next to TDO).

    One cell per signal pad bit that is not a TAP pin: an input pad gets a
    BC_1 input cell, an output pad a BC_1 two-state output cell, and a clock
    input an observe-only BC_4 cell so the core clock is never multiplexed.
    """
    result, unsupported = [], []
    for instance, pad in pads.items():
        port = pad.get("port")
        if port is None or pad.get("supply_connections") or port in tap_pins.values():
            continue
        direction = pad.get("direction")
        if direction not in ("input", "output"):
            unsupported.append(f"{port} ({instance}: {direction})")
            continue
        kind = "observe" if direction == "input" and port in clocks else direction
        result.append({"port": port, "pad": instance, "core_pin": pad["core_pin"], "kind": kind})
    return result, unsupported


def rtl(tap, register, module="vibeic_bscan", enable_level=1):
    """The TAP controller and boundary register as one synthesizable module.

    ``tdo_enable`` drives the TDO pad's output-enable pin: ``enable_level`` (the
    level the pad Liberty's ``three_state`` needs to drive) only while the TAP
    is in Shift-IR or Shift-DR, updated on the falling TCK edge like TDO itself
    (IEEE 1149.1 clause 4.5), and the released level otherwise and in reset.
    """
    n = len(register)
    ins = [i for i, cell in enumerate(register) if cell["kind"] == "input"]
    outs = [i for i, cell in enumerate(register) if cell["kind"] == "output"]
    obs = [i for i, cell in enumerate(register) if cell["kind"] == "observe"]
    ports = ["input tck", "input tms", "input tdi", "input trst_n", "output reg tdo", "output reg tdo_enable"]
    ports += [f"input in_pad_{i}" for i in ins] + [f"output in_core_{i}" for i in ins]
    ports += [f"input out_core_{i}" for i in outs] + [f"output out_pad_{i}" for i in outs]
    ports += [f"input obs_pad_{i}" for i in obs]
    parallel = {i: f"in_pad_{i}" for i in ins} | {i: f"out_core_{i}" for i in outs} | {i: f"obs_pad_{i}" for i in obs}
    capture = "{" + ", ".join(parallel[i] for i in reversed(range(n))) + "}"
    op = {name: f"{IR_LENGTH}'b{value:0{IR_LENGTH}b}" for name, value in OPCODES.items()}
    lines = [
        f"module {module} (", "    " + ",\n    ".join(ports), ");",
        "localparam TLR=4'hF, RTI=4'hC, SDS=4'h7, CDR=4'h6, SDR=4'h2, E1D=4'h1, PDR=4'h3, E2D=4'h0, UDR=4'h5,",
        "           SIS=4'h4, CIR=4'hE, SIR=4'hA, E1I=4'h9, PIR=4'hB, E2I=4'h8, UIR=4'hD;",
        "reg [3:0] state, next;",
        "always @* case (state)",
        "  TLR: next = tms ? TLR : RTI;  RTI: next = tms ? SDS : RTI;",
        "  SDS: next = tms ? SIS : CDR;  CDR: next = tms ? E1D : SDR;",
        "  SDR: next = tms ? E1D : SDR;  E1D: next = tms ? UDR : PDR;",
        "  PDR: next = tms ? E2D : PDR;  E2D: next = tms ? UDR : SDR;",
        "  UDR: next = tms ? SDS : RTI;  SIS: next = tms ? TLR : CIR;",
        "  CIR: next = tms ? E1I : SIR;  SIR: next = tms ? E1I : SIR;",
        "  E1I: next = tms ? UIR : PIR;  PIR: next = tms ? E2I : PIR;",
        "  E2I: next = tms ? UIR : SIR;  default: next = tms ? SDS : RTI;",
        "endcase",
        "always @(posedge tck or negedge trst_n) if (!trst_n) state <= TLR; else state <= next;",
        f"reg [{IR_LENGTH - 1}:0] ir_shift, ir;",
        f"always @(posedge tck) if (state == CIR) ir_shift <= {IR_LENGTH}'b{IR_CAPTURE:0{IR_LENGTH}b};",
        f"  else if (state == SIR) ir_shift <= {{tdi, ir_shift[{IR_LENGTH - 1}:1]}};",
        f"always @(negedge tck or negedge trst_n) if (!trst_n) ir <= {op['IDCODE']};",
        f"  else if (state == TLR) ir <= {op['IDCODE']}; else if (state == UIR) ir <= ir_shift;",
        f"wire extest = ir == {op['EXTEST']}, sample = ir == {op['SAMPLE']}, idsel = ir == {op['IDCODE']};",
        "wire boundary = extest | sample, bypass = !(boundary | idsel);",
        "reg bypass_reg; reg [31:0] id_reg;",
        "always @(posedge tck) if (state == CDR) bypass_reg <= 1'b0; else if (state == SDR) bypass_reg <= tdi;",
        f"always @(posedge tck) if (state == CDR) id_reg <= 32'h{tap['idcode']:08X};",
        "  else if (state == SDR) id_reg <= {tdi, id_reg[31:1]};",
        f"reg [{n - 1}:0] bsr_shift, bsr_update;",
        f"always @(posedge tck) if (boundary && state == CDR) bsr_shift <= {capture};",
        f"  else if (boundary && state == SDR) bsr_shift <= {{tdi, bsr_shift[{n - 1}:1]}};" if n > 1 else
        "  else if (boundary && state == SDR) bsr_shift <= tdi;",
        "always @(negedge tck or negedge trst_n) if (!trst_n) bsr_update <= 0;",
        "  else if (boundary && state == UDR) bsr_update <= bsr_shift;",
        "always @(negedge tck or negedge trst_n) if (!trst_n) tdo <= 1'b0;",
        "  else tdo <= state == SIR ? ir_shift[0] : bypass ? bypass_reg : idsel ? id_reg[0] : bsr_shift[0];",
        f"always @(negedge tck or negedge trst_n) if (!trst_n) tdo_enable <= 1'b{1 - enable_level};",
        f"  else tdo_enable <= (state == SIR || state == SDR) ? 1'b{enable_level} : 1'b{1 - enable_level};",
    ]
    lines += [f"assign in_core_{i} = extest ? bsr_update[{i}] : in_pad_{i};" for i in ins]
    lines += [f"assign out_pad_{i} = extest ? bsr_update[{i}] : out_core_{i};" for i in outs]
    return "\n".join(lines + ["endmodule", ""])


def _bit(name):
    match = re.fullmatch(r"(.+)\[(\d+)\]", name)
    return (match[1], int(match[2])) if match else (name, None)


def _bsdl_port(name):
    base, index = _bit(name)
    return base if index is None else f"{base}({index})"


def package_pins(project, declared):
    """Integer package pins the documents state per port bit."""
    pins = dict(declared)
    for path in _documents(project):
        columns = None
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            cells = _cells(line)
            if cells is None:
                columns = None if not line.strip().startswith("|") else columns
                continue
            keys = [_key(cell) for cell in cells]
            if keys[0] in {"signal", "port", "pin"} and any(key.startswith("packagepin") for key in keys):
                columns = next(i for i, key in enumerate(keys) if key.startswith("packagepin"))
                continue
            if columns is None or len(cells) <= columns:
                continue
            names = re.findall(r"`([^`]+)`", cells[0]) or [cells[0]]
            value = cells[columns]
            if re.fullmatch(r"\d+", value):
                for name in names:
                    if re.fullmatch(r"[A-Za-z_]\w*(?:\[\d+\])?", name):
                        pins.setdefault(name, int(value))
                continue
            indexed = re.fullmatch(r"([A-Za-z_]\w*)\[([a-z])\]", names[0])
            offset = re.match(r"`?\s*([a-z])\s*\+\s*(\d+)\s*`?", value)
            if indexed and offset and indexed[2] == offset[1]:
                pins.setdefault(f"{indexed[1]}[{{i}}]", ("offset", int(offset[2])))
    return pins


def bsdl(top, ports, register, tap, pins, pads):
    """BSDL (IEEE 1149.1-2001 syntax) for the final netlist and pad ring.

    ``ports`` maps each chip port bit to in / out / linkage; ``pins`` holds the
    stated package pins; a bit without a stated pin maps to its die pad.
    """
    groups = {}
    for name, kind in ports.items():
        base, index = _bit(name)
        groups.setdefault(base, {"kind": kind, "bits": []})["bits"].append(index)
    declarations, mapping = [], []
    pad_of = {pad["port"]: instance for instance, pad in pads.items() if pad.get("port")}
    supply_pads = {}
    for instance, pad in pads.items():
        if not pad.get("port"):
            for net in set((pad.get("power_connections") or {}).values()):
                supply_pads.setdefault(net, []).append(instance)
    for base, group in groups.items():
        bits = group["bits"]
        if bits == [None]:
            declarations.append(f"{base} : {group['kind']} bit")
        else:
            declarations.append(f"{base} : {group['kind']} bit_vector ({max(bits)} downto {min(bits)})")
        names = [base] if bits == [None] else [f"{base}[{bit}]" for bit in sorted(bits, reverse=True)]
        located = []
        for name in names:
            _, index = _bit(name)
            pin = pins.get(name)
            if pin is None and index is not None and isinstance(pins.get(f"{base}[{{i}}]"), tuple):
                pin = index + pins[f"{base}[{{i}}]"][1]
            located.append(str(pin) if pin is not None else pad_of.get(name) or None)
        if group["kind"] == "linkage" and None in located:
            located = supply_pads.get(base) or located
            if len(located) > 1:
                declarations[-1] = f"{base} : linkage bit_vector (1 to {len(located)})"
        if None in located:
            raise ValueError(f"No package pin or die pad for port {base}")
        mapping.append(f"{base}:" + (located[0] if len(located) == 1 else "(" + ",".join(located) + ")"))
    n = len(register)
    rows = []
    for index, cell in enumerate(register):
        port = _bsdl_port(cell["port"])
        kind = {"input": ("BC_1", "input"), "observe": ("BC_4", "input"), "output": ("BC_1", "output2")}[cell["kind"]]
        rows.append(f"{index} ({kind[0]}, {port}, {kind[1]}, X)")
    entity = re.sub(r"\W", "_", top)
    idcode = f"{tap['idcode']:032b}"
    def strings(items):
        return "\n".join(f'    "{item}' + ('," &' if i < len(items) - 1 else '"') for i, item in enumerate(items))

    pin_map = strings(mapping)
    opcodes = strings([f"{name} ({value:0{IR_LENGTH}b})" for name, value in OPCODES.items()])
    text = [
        f"entity {entity} is",
        '  generic (PHYSICAL_PIN_MAP : string := "DIE");',
        "  port (" + ";\n        ".join(declarations) + ");",
        "  use STD_1149_1_2001.all;",
        f'  attribute COMPONENT_CONFORMANCE of {entity} : entity is "STD_1149_1_2001";',
        f"  attribute PIN_MAP of {entity} : entity is PHYSICAL_PIN_MAP;",
        "  constant DIE : PIN_MAP_STRING :=",
        pin_map + ";",
        f"  attribute TAP_SCAN_IN of {tap['pins']['TDI']} : signal is true;",
        f"  attribute TAP_SCAN_MODE of {tap['pins']['TMS']} : signal is true;",
        f"  attribute TAP_SCAN_OUT of {tap['pins']['TDO']} : signal is true;",
        f"  attribute TAP_SCAN_RESET of {tap['pins']['TRST']} : signal is true;",
        f"  attribute TAP_SCAN_CLOCK of {tap['pins']['TCK']} : signal is ({tap['tck_max_hz']:.6e}, BOTH);",
        f"  attribute INSTRUCTION_LENGTH of {entity} : entity is {IR_LENGTH};",
        f"  attribute INSTRUCTION_OPCODE of {entity} : entity is",
        opcodes + ";",
        f'  attribute INSTRUCTION_CAPTURE of {entity} : entity is "{IR_CAPTURE:0{IR_LENGTH}b}";',
        f'  attribute IDCODE_REGISTER of {entity} : entity is "{idcode}";',
        f"  attribute REGISTER_ACCESS of {entity} : entity is",
        '    "BOUNDARY (EXTEST, SAMPLE, PRELOAD)," &',
        '    "BYPASS (BYPASS)," &',
        '    "DEVICE_ID (IDCODE)";',
        f"  attribute BOUNDARY_LENGTH of {entity} : entity is {n};",
        f"  attribute BOUNDARY_REGISTER of {entity} : entity is",
        strings(rows) + ";",
        f"end {entity};",
        "",
    ]
    return "\n".join(text)


def read_bsdl(text):
    """The facts the SVF sequences need, read back from the BSDL text."""
    flat = re.sub(r"--[^\n]*", "", text)
    flat = re.sub(r'"\s*&\s*"', "", flat)

    def attribute(name):
        match = re.search(rf"attribute\s+{name}\s+of\s+(\w+)\s*:\s*\w+\s+is\s+(.+?);", flat, re.I | re.S)
        if not match:
            raise ValueError(f"BSDL has no {name}")
        return match[1], match[2].strip()

    opcodes = {name.upper(): int(value, 2) for name, value in
               re.findall(r"(\w+)\s*\(([01]+)\)", attribute("INSTRUCTION_OPCODE")[1])}
    cells = []
    for number, kind, port, function in re.findall(
            r"(\d+)\s*\(\s*(BC_\d+)\s*,\s*([\w()]+)\s*,\s*(\w+)\s*,\s*\w+\s*\)", attribute("BOUNDARY_REGISTER")[1]):
        base, index = re.fullmatch(r"(\w+)(?:\((\d+)\))?", port).groups()
        cells.append({"number": int(number), "cell": kind, "port": base if index is None else f"{base}[{index}]",
                      "function": function.lower()})
    cells.sort(key=lambda cell: cell["number"])
    return {
        "ir_length": int(attribute("INSTRUCTION_LENGTH")[1]),
        "ir_capture": int(attribute("INSTRUCTION_CAPTURE")[1].strip('"'), 2),
        "opcodes": opcodes,
        "idcode": int(attribute("IDCODE_REGISTER")[1].strip('"'), 2),
        "boundary_length": int(attribute("BOUNDARY_LENGTH")[1]),
        "cells": cells,
        "pins": {name: attribute(f"TAP_SCAN_{name}")[0] for name in ("CLOCK", "MODE", "IN", "OUT", "RESET")},
    }


def _hex(bits):
    """SVF hex for a bit list, bit 0 first shifted (least significant)."""
    value = sum(bit << index for index, bit in enumerate(bits))
    return f"{value:0{(len(bits) + 3) // 4}X}"


def svf(info, tck_hz):
    """SVF that checks reset, IDCODE, BYPASS, SAMPLE/PRELOAD and EXTEST.

    PIO lines drive the input pads and expect the output pads, so the EXTEST
    sequence covers every boundary cell at 0 and 1.
    """
    cells = info["cells"]
    n = len(cells)
    inputs = [cell for cell in cells if cell["function"] == "input"]
    outputs = [cell for cell in cells if cell["function"] == "output2"]
    pattern = [index % 2 for index in range(len(inputs))]
    preload = [(index + 1) % 2 for index in range(len(outputs))]

    def boundary(drive, load):
        values, mask = [0] * n, [0] * n
        for cell, value in zip(inputs, drive):
            values[cell["number"]], mask[cell["number"]] = value, 1
        data = [0] * n
        for cell, value in zip(outputs, load):
            data[cell["number"]] = value
        return f"SDR {n} TDI({_hex(data)}) TDO({_hex(values)}) MASK({_hex(mask)});"

    def pio(drive, expect=None):
        return ("PIO (" + "".join("HL"[1 - value] for value in drive)
                + ("".join("HL"[1 - value] for value in expect) if expect is not None else "X" * len(outputs))
                + ");")

    width = info["ir_length"]
    ir = {name: f"SIR {width} TDI({info['opcodes'][name]:0{(width + 3) // 4}X}) "
                f"TDO({info['ir_capture']:0{(width + 3) // 4}X});" for name in ("IDCODE", "BYPASS", "SAMPLE", "EXTEST")}
    bypass = [1, 0, 1, 1, 0, 0, 1, 0]
    shifted = [0] + bypass[:-1]
    lines = [
        "! Generated from the BSDL by Vibe-IC boundary_scan.svf",
        f"FREQUENCY {tck_hz:.6E} HZ;",
        "PIOMAP (" + " ".join(f"IN {cell['port']}" for cell in inputs)
        + "".join(f" OUT {cell['port']}" for cell in outputs) + ");",
        "TRST ON;", "TRST OFF;", "STATE RESET;", "STATE IDLE;",
        "! After test-logic reset the instruction register selects IDCODE.",
        f"SDR 32 TDI(00000000) TDO({info['idcode']:08X});",
        "! TDO is released outside Shift-DR / Shift-IR: visit both pause and exit states.",
        "STATE DRPAUSE;", "STATE IDLE;", "STATE IRPAUSE;", "STATE IDLE;",
        ir["IDCODE"], f"SDR 32 TDI(00000000) TDO({info['idcode']:08X});",
        "! BYPASS is a one-bit register that captures 0.",
        ir["BYPASS"], f"SDR {len(bypass)} TDI({_hex(bypass)}) TDO({_hex(shifted)});",
        "! SAMPLE/PRELOAD captures the pads and preloads the output cells.",
        pio(pattern),
        ir["SAMPLE"], boundary(pattern, preload),
        "! EXTEST drives the preloaded values on the output pads.",
        ir["EXTEST"],
        pio([1 - value for value in pattern], preload),
        boundary([1 - value for value in pattern], [1 - value for value in preload]),
        pio([1 - value for value in pattern], [1 - value for value in preload]),
        "STATE RESET;",
    ]
    return "\n".join(lines) + "\n"


_PATHS = {  # (from, to): TMS bits, the SVF default state paths (IEEE 1149.1 Annex / SVF 4.0)
    ("RESET", "IDLE"): [0], ("IDLE", "IDLE"): [], ("RESET", "RESET"): [1],
    ("IDLE", "RESET"): [1, 1, 1], ("IDLE", "DRSHIFT"): [1, 0, 0], ("IDLE", "IRSHIFT"): [1, 1, 0, 0],
    ("DREXIT1", "IDLE"): [1, 0], ("IREXIT1", "IDLE"): [1, 0],
    ("IDLE", "DRPAUSE"): [1, 0, 1, 0], ("DRPAUSE", "IDLE"): [1, 1, 0],
    ("IDLE", "IRPAUSE"): [1, 1, 0, 1, 0], ("IRPAUSE", "IDLE"): [1, 1, 0],
}
# IEEE 1149.1 TAP controller: state -> (next with TMS=0, next with TMS=1).
_TAP = {"TLR": ("RTI", "TLR"), "RTI": ("RTI", "SDS"), "SDS": ("CDR", "SIS"), "CDR": ("SDR", "E1D"),
        "SDR": ("SDR", "E1D"), "E1D": ("PDR", "UDR"), "PDR": ("PDR", "E2D"), "E2D": ("SDR", "UDR"),
        "UDR": ("RTI", "SDS"), "SIS": ("CIR", "TLR"), "CIR": ("SIR", "E1I"), "SIR": ("SIR", "E1I"),
        "E1I": ("PIR", "UIR"), "PIR": ("PIR", "E2I"), "E2I": ("SIR", "UIR"), "UIR": ("RTI", "SDS")}


def vectors(text, ports):
    """Replay an SVF file as TCK cycles and pad actions (a minimal SVF player).

    Returns a list of ("cycle", tms, tdi, expected_tdo), ("trst", level),
    ("drive", port, value) and ("expect", port, value) steps. ``expected_tdo``
    follows the TAP state of that cycle: the SVF bit (0/1) or "driven" for an
    unmasked/masked Shift-DR or Shift-IR bit, and "z" in every other state.
    """
    steps, state, piomap = [], "RESET", []
    body = re.sub(r"!.*", "", text)
    for statement in [part.strip() for part in body.split(";") if part.strip()]:
        word = statement.split()[0].upper()
        if word == "FREQUENCY":
            continue
        if word == "TRST":
            steps.append(("trst", 0 if statement.split()[1].upper() == "ON" else 1))
            continue
        if word == "STATE":
            target = statement.split()[1].upper()
            steps += [("cycle", tms, 0, None) for tms in _PATHS[(state, target)]]
            state = target
            continue
        if word == "PIOMAP":
            piomap = re.findall(r"(IN|OUT)\s+(\S+?)(?=\s|\))", statement)
            continue
        if word == "PIO":
            for (kind, port), level in zip(piomap, re.search(r"\((\w+)\)", statement)[1]):
                if level in "HL":
                    steps.append(("drive" if kind == "IN" else "expect", port, int(level == "H")))
            continue
        if word in ("SIR", "SDR"):
            length = int(statement.split()[1])
            fields = {key.upper(): int(value, 16) for key, value in re.findall(r"(\w+)\s*\(\s*([0-9A-Fa-f]+)\s*\)", statement)}
            shift = "IRSHIFT" if word == "SIR" else "DRSHIFT"
            steps += [("cycle", tms, 0, None) for tms in _PATHS[(state, shift)]]
            mask = fields.get("MASK", (1 << length) - 1)
            for index in range(length):
                expected = (fields["TDO"] >> index) & 1 if "TDO" in fields and (mask >> index) & 1 else None
                steps.append(("cycle", int(index == length - 1), (fields.get("TDI", 0) >> index) & 1, expected))
            state = "IREXIT1" if word == "SIR" else "DREXIT1"
            steps += [("cycle", tms, 0, None) for tms in _PATHS[(state, "IDLE")]]
            state = "IDLE"
            continue
        raise ValueError(f"Unsupported SVF statement: {statement[:40]}")
    tap, annotated = None, []
    for step in steps:
        if step[0] == "trst":
            tap = "TLR" if step[1] == 0 else tap
        elif step[0] == "cycle" and tap is not None:
            shifting = tap in ("SDR", "SIR")
            expected = ("driven" if step[3] is None else step[3]) if shifting else "z"
            if not shifting and step[3] is not None:
                raise ValueError(f"SVF expects a TDO bit in TAP state {tap}")
            step = step[:3] + (expected,)
            tap = _TAP[tap][step[1]]
        annotated.append(step)
    steps = annotated
    missing = {step[1] for step in steps if step[0] in ("drive", "expect")} - set(ports)
    if missing:
        raise ValueError("SVF names ports the netlist lacks: " + ", ".join(sorted(missing)))
    return steps


REPLAY_COUNTERS = ("compared", "masked_non_z", "released", "enable", "stable", "pad")


def replay_counts(log):
    """Read the simulator's terminal count and its per-kind population."""
    rows = re.findall(r"^BSCAN_REPLAY checked=(\d+) errors=(\d+)[ \t]*\r?$", log, re.M)
    if len(rows) != 1:
        raise ValueError("Icarus produced no unambiguous boundary-scan replay result")
    checked, errors = map(int, rows[0])
    fields = " ".join(f"{name}=(\\d+)" for name in REPLAY_COUNTERS)
    buckets = re.findall(r"^BSCAN_COUNTS " + fields + r"[ \t]*\r?$", log, re.M)
    counts = dict(zip(REPLAY_COUNTERS, map(int, buckets[0]))) if len(buckets) == 1 else {}
    if errors == 0 and (checked == 0 or checked != sum(counts.values())):
        raise ValueError("Icarus produced an incomplete boundary-scan replay population")
    return checked, errors, counts


def bench(top, ports, supplies, tap, steps, period_ns, enable=None):
    """Icarus bench that applies the SVF steps to the chip's package pins.

    ``enable`` is ``(net, level)``: the TDO pad's output-enable net in the
    exported netlist and its driving level. In every cycle with a known TAP state
    the bench checks that net is at the driving level in Shift-DR/Shift-IR and
    at the released level otherwise. What each kind of check covers is printed
    as BSCAN_COUNTS: ``compared`` (TDO equals the SVF bit), ``masked_non_z``
    (a masked shift bit: TDO is not Z; its value, the drive source and any
    contention with another driver are not measured), ``released`` (TDO is Z
    outside shift and under TRST), ``enable`` (the pad enable net level),
    ``stable`` (TDO unchanged across the rising TCK edge) and ``pad`` (PIO).
    """
    def _identifier(name):
        return name if re.fullmatch(r"[A-Za-z_][A-Za-z_0-9$]*", name) else "\\" + name.lstrip("\\") + " "

    groups = {}
    for name, direction in ports.items():
        base, index = _bit(name)
        group = groups.setdefault(base, {"direction": direction, "bits": []})
        group["bits"].append(index)
    declarations, connections = [], []
    for base, group in groups.items():
        width = "" if group["bits"] == [None] else f"[{max(group['bits'])}:{min(group['bits'])}] "
        kind = "reg" if group["direction"] == "INPUT" and base not in supplies else "wire"
        # TRST starts inactive so the SVF's TRST ON is a real falling edge: an
        # edge-modelled asynchronous reset (RTL or a behavioural flop) sees it.
        start = "1" if base == _bit(tap["pins"]["TRST"])[0] else "0"
        declarations.append(f"{kind} {width}{_identifier(base)}" + (f"={start};" if kind == "reg" else ";"))
        connections.append(f".{_identifier(base)}({_identifier(base)})")

    def ref(name):
        base, index = _bit(name)
        return _identifier(base) + ("" if index is None else f"[{index}]")

    def fail(counter, condition, message, *values):
        args = "".join(f", {value}" for value in values)
        return (f" {counter}={counter}+1; if ({condition}) begin errors=errors+1; "
                f"$display(\"{message}\"{args}); end")

    pins = {role: ref(tap["pins"][role]) for role in ROLES}
    tdo = pins["TDO"]
    enable_ref = f"dut.{_identifier(enable[0])}" if enable else None
    body = []
    for step in steps:
        if step[0] == "trst":
            body.append(f"{pins['TRST']}={step[1]}; #{period_ns};" + ("" if step[1] else
                        fail("released", f"{tdo}!==1'bz", "TDO not released in reset: %b", tdo)))
        elif step[0] == "drive":
            body.append(f"{ref(step[1])}={step[2]};")
        elif step[0] == "expect":
            body.append(f"#{period_ns};" + fail("pad", f"{ref(step[1])}!==1'b{step[2]}",
                                                f"PAD {step[1]} expected {step[2]} got %b", ref(step[1])))
        else:
            _, tms, tdi, expected = step
            check = ""
            if expected == "driven":
                check = fail("masked_non_z", f"{tdo}===1'bz", "TDO released during shift at %0t", "$time")
            elif expected == "z":
                check = fail("released", f"{tdo}!==1'bz", "TDO expected z got %b at %0t", tdo, "$time")
            elif expected is not None:
                check = fail("compared", f"{tdo}!==1'b{expected}", f"TDO expected {expected} got %b at %0t",
                             tdo, "$time")
            if expected is not None and enable_ref:
                level = enable[1] if expected != "z" else 1 - enable[1]
                check += fail("enable", f"{enable_ref}!==1'b{level}",
                              f"TDO pad enable expected {level} got %b at %0t", enable_ref, "$time")
            # TDO (data and enable) may change only on the falling TCK edge: it must
            # hold its value across the rising edge.
            hold = ("" if expected is None else
                    fail("stable", f"{tdo}!==held", "TDO changed on rising TCK at %0t", "$time"))
            body.append(f"{pins['TMS']}={tms}; {pins['TDI']}={tdi}; #{period_ns / 4};{check} held={tdo}; "
                        f"#{period_ns / 4}; {pins['TCK']}=1; #{period_ns / 4};{hold} #{period_ns / 4}; "
                        f"{pins['TCK']}=0;")
    counters = REPLAY_COUNTERS
    return ("`timescale 1ns/1ps\nmodule tb;\n" + "\n".join(declarations) + "\n"
            + "\n".join(f"assign {ref(name)}=1'b{level};" for name, level in supplies.items())
            + f"\n{_identifier(top)} dut({','.join(connections)});\n"
            + f"integer errors=0, {', '.join(name + '=0' for name in counters)};\nreg held;\ninitial begin\n"
            + "\n".join(body)
            + '\n$display("BSCAN_COUNTS ' + " ".join(f"{name}=%0d" for name in counters) + '", '
            + ", ".join(counters) + ");\n"
            + '$display("BSCAN_REPLAY checked=%0d errors=%0d", ' + " + ".join(counters) + ", errors);\n"
            + 'if (errors) $fatal(1, "boundary-scan replay mismatch"); $finish;\nend\nendmodule\n')
