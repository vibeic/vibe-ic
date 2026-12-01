"""Compare native OpenSTIL readback with the TVInfo that Fault exported."""
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import re
import shutil


def read_expanded(path, *, compact_required=False):
    """OpenSTIL expansion in tester order, sharing repeated compact records."""
    def unique_fields(pairs):
        fields = dict(pairs)
        if len(fields) != len(pairs):
            raise ValueError("Duplicate field in native expansion")
        return fields

    native = json.loads(Path(path).read_text(), object_pairs_hook=unique_fields)
    if not isinstance(native, dict):
        raise ValueError("Incomplete native expansion")
    if "cycle_table" not in native and not compact_required:
        return native
    table = native.pop("cycle_table", None)
    cycles = native.get("cycles")
    if (not isinstance(table, list) or not table or not all(isinstance(cycle, dict) for cycle in table)
            or not isinstance(cycles, list) or not cycles
            or not all(type(index) is int and 0 <= index < len(table) for index in cycles)):
        raise ValueError("Incomplete native compact cycle table or index")
    native["cycles"] = [table[index] for index in cycles]
    return native


def _integer(value):
    if type(value) is int and value >= 0:
        return value
    if (isinstance(value, list) and len(value) >= 2 and value[0] == "+"
            and all(type(word) is int and 0 <= word < 2**64 for word in value[1:])):
        number = 0
        for word in value[1:]:
            number = (number << 64) | word
        return number
    raise ValueError("Unsupported native BigUInt value")


def _bits(port, output=False):
    if (not isinstance(port, dict) or not isinstance(port.get("name"), str)
            or not port["name"] or any(ord(c) < 32 or ord(c) == 127 for c in port["name"])
            or type(port.get("from")) is not int or type(port.get("to")) is not int):
        raise ValueError("Malformed source TVInfo port")
    left, right, name = port["from"], port["to"], port["name"]
    width = abs(left - right) + 1
    if width == 1 and left == 0:
        return [name]
    if output and width > 1:
        if min(left, right) != 0:
            raise ValueError("Native golden output is not representable for this range")
        return [f"{name}[{index}]" for index in range(width)]
    step = 1 if left >= right else -1
    return [f"{name}[{right + index * step}]" for index in range(width)]


def _source(document):
    if not isinstance(document, dict):
        raise ValueError("No source TVInfo object")
    inputs, outputs, rows = (document.get(key) for key in ("inputs", "outputs", "coverageList"))
    if not all(isinstance(value, list) for value in (inputs, outputs, rows)) or not rows:
        raise ValueError("No complete source TVInfo population")
    input_bits = [_bits(port) for port in inputs]
    output_bits = [bit for port in outputs for bit in _bits(port, output=True)]
    signals = [(bit, "In") for bits in input_bits for bit in bits] + [(bit, "Out") for bit in output_bits]
    if not signals or len({name for name, _role in signals}) != len(signals):
        raise ValueError("Source scalar names are empty or collide")
    cycles = []
    for row in rows:
        values = row.get("vector") if isinstance(row, dict) else None
        golden = row.get("goldenOutput") if isinstance(row, dict) else None
        if (not isinstance(values, list) or len(values) != len(inputs)
                or not isinstance(golden, str) or not re.fullmatch(r"[0-9a-fA-F]+", golden)):
            raise ValueError("Incomplete native TVInfo vector")
        cycle = {}
        for bits, value in zip(input_bits, values):
            number = _integer(value)
            if number.bit_length() > len(bits):
                raise ValueError("Source input exceeds native port width")
            cycle.update({name: "1" if (number >> index) & 1 else "0" for index, name in enumerate(bits)})
        number = int(golden, 16)
        if number.bit_length() > len(output_bits):
            raise ValueError("Source golden output exceeds native port width")
        cycle.update({name: "H" if (number >> index) & 1 else "L" for index, name in enumerate(output_bits)})
        cycles.append(cycle)
    return dict(signals), cycles


def _name(value):
    if not isinstance(value, str) or not value:
        raise ValueError("No native signal identity")
    # The native API retains the identifier's quoted representation.
    return json.loads(value) if value.startswith('"') else value


def _time(value):
    if not isinstance(value, str):
        raise ValueError("No native numeric timing")
    if value.startswith("'") and value.endswith("'"):
        value = value[1:-1]
    match = re.fullmatch(r"\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*(fs|ps|ns|us|ms|s)\s*", value)
    if not match:
        raise ValueError("Unsupported native timing expression")
    number = Decimal(match[1])
    if not number.is_finite():
        raise ValueError("Nonfinite native timing")
    return number * {"fs": Decimal("1e-6"), "ps": Decimal("1e-3"), "ns": Decimal(1),
                     "us": Decimal("1e3"), "ms": Decimal("1e6"), "s": Decimal("1e9")}[match[2]]


def compare(document, native, *, period_ns, sample_ns):
    """Count vector-count differences plus scalar, timing and role differences."""
    signals, expected = _source(document)
    if not isinstance(native, dict) or not all(isinstance(native.get(key), list) for key in ("signals", "cycles")):
        raise ValueError("Incomplete native parser result")
    declared = {}
    for item in native["signals"]:
        name = _name(item["name"])
        if name in declared or item["role"] not in {"In", "Out"}:
            raise ValueError("Ambiguous native signal declarations")
        declared[name] = item["role"]
    errors = sum(signals.get(name) != declared.get(name) for name in signals.keys() | declared.keys())
    actual = []
    period = _time(str(period_ns) + "ns")
    sample = _time(str(sample_ns) + "ns")
    if not period > 0 or not 0 <= sample < period:
        raise ValueError("Invalid caller timing")
    for cycle in native["cycles"]:
        if not isinstance(cycle.get("pins"), list):
            raise ValueError("No native evaluated pin population")
        errors += _time(cycle["period"]) != period
        pins = {}
        for pin in cycle["pins"]:
            name, wfc, events = _name(pin["name"]), pin["wfc"], pin["events"]
            if (name in pins or name not in declared or not isinstance(wfc, str)
                    or len(wfc) != 1 or ord(wfc) <= 32):
                raise ValueError("Unknown or ambiguous native waveform data")
            if not isinstance(events, list) or not events:
                raise ValueError("No native evaluated events")
            normalized = [(event["event"], _time(event["time"])) for event in events]
            allowed = {"D", "U"} if declared[name] == "In" else {"L", "H"}
            target_time = Decimal(0) if declared[name] == "In" else sample
            errors += (len(normalized) != 1 or normalized[0][0] not in allowed
                       or normalized[0][1] != target_time)
            pins[name] = ({"D": "0", "U": "1", "L": "L", "H": "H"}.get(normalized[0][0])
                          if len(normalized) == 1 else None)
        actual.append(pins)
    errors += abs(len(expected) - len(actual))
    for index in range(max(len(expected), len(actual))):
        old = expected[index] if index < len(expected) else {}
        new = actual[index] if index < len(actual) else {}
        errors += sum(old.get(name) != new.get(name) for name in old.keys() | new.keys())
    return {"errors": errors, "vectors": len(expected), "signals": len(signals),
            "readback_vectors": len(actual)}


def measure(source, stil, directory, *, period_ns, sample_ns):
    from flow_native_adapters import Commands

    directory.mkdir(parents=True, exist_ok=True)
    report = {"measured": False, "model": "stuck_at", "source": str(source), "stil": str(stil),
              "scope": "Actual exported cut-parallel STIL only; other fault models are not exported."}
    path = directory / "stil_roundtrip.json"
    try:
        document = json.loads(source.read_text())
        _source(document)
        reader = shutil.which("openstil-read")
        if not reader:
            raise ValueError("Image OpenSTIL reader unavailable")
        commands = Commands(directory)
        decoded = directory / "native_stil_decoded.json"
        process = commands.run([reader, "--input", stil, "--output", decoded])
        if process is None or process.returncode or not decoded.is_file():
            raise ValueError("Native OpenSTIL parse/evaluation unavailable; see command log")
        report.update(compare(document, json.loads(decoded.read_text()), period_ns=period_ns, sample_ns=sample_ns))
        report["measured"] = True
    except (OSError, ValueError, TypeError, KeyError, InvalidOperation) as exc:
        report["reason"] = str(exc)
    path.write_text(json.dumps(report, indent=2) + "\n")
    return report
