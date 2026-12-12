"""Extract the grounded capacitance and split routed resistance for A18."""
from decimal import Decimal, InvalidOperation
from fnmatch import fnmatchcase
import math
from pathlib import Path
import re
import subprocess

from _native_postroute_timing import _q


def _spef_terms(path, nets):
    try:
        text = path.read_text()
    except (OSError, UnicodeError):
        return {}, dict.fromkeys(nets, "A18_SPEF_UNREADABLE")
    if not (re.search(r"^\*C_UNIT\s+1\s+PF\s*$", text, re.M)
            and re.search(r"^\*R_UNIT\s+1\s+OHM\s*$", text, re.M)):
        return {}, dict.fromkeys(nets, "A18_SPEF_UNSUPPORTED_UNITS")

    names, terms, refusals, seen = {}, {}, {}, set()
    section, net = None, None
    absent_reason = "A18_SPEF_NET_ABSENT"

    def number(token):
        try:
            value = float(token)
        except ValueError:
            return None
        return value if 0 <= value < math.inf else None

    def cap_number(token):
        try:
            value = Decimal(token)
        except InvalidOperation:
            return None
        if not value.is_finite() or value < 0:
            return None
        native = float(value)
        return value if math.isfinite(native * 1000) and (native or not value) else None

    def print_radius(value):
        # %g omits trailing zeroes but rounds to six significant digits.
        return Decimal(5).scaleb(value.adjusted() - 6) if value else Decimal(0)

    for line in text.splitlines():
        fields = line.split()
        if not fields:
            continue
        key = fields[0]
        if key == "*D_NET":
            if net in nets:
                refusals.setdefault(net, "A18_SPEF_NET_INCOMPLETE")
            net = names.get(fields[1], fields[1]).replace(chr(92), "") if len(fields) >= 2 else None
            section = None
            if net is None:
                absent_reason = "A18_SPEF_NET_HEADER_MALFORMED"
            if net not in nets:
                continue
            total = cap_number(fields[2]) if len(fields) == 3 else None
            if net in seen or total is None:
                terms.pop(net, None)
                refusals[net] = "A18_SPEF_NET_HEADER_MALFORMED"
            seen.add(net)
            ground, capacitances, resistors = [], [], []
        elif key == "*END":
            if net in nets and net not in refusals:
                if len(fields) != 1:
                    refusals[net] = "A18_SPEF_NET_MALFORMED"
                else:
                    radius = print_radius(total) + sum(map(print_radius, capacitances))
                    subtotal = sum(capacitances, Decimal(0))
                    matches = abs(subtotal - total) <= radius and math.isfinite(float(subtotal) * 1000)
                    if matches:
                        terms[net] = (ground, resistors)
                    else:
                        refusals[net] = "A18_SPEF_CAP_TOTAL_MISMATCH"
            net, section = None, None
        elif key in {"*NAME_MAP", "*CAP", "*RES", "*CONN", "*PORTS"}:
            if len(fields) == 1:
                section = key
            elif net is None:
                return {}, dict.fromkeys(nets, "A18_SPEF_SECTION_MALFORMED")
            else:
                section = None
                if net in nets:
                    refusals[net] = "A18_SPEF_SECTION_MALFORMED"
        elif section == "*NAME_MAP" and len(fields) == 2 and re.fullmatch(r"\*\d+", key):
            names[key] = fields[1]
        elif net in nets and net not in refusals and section in {"*CAP", "*RES"}:
            widths = (3, 4) if section == "*CAP" else (4,)
            parse = cap_number if section == "*CAP" else number
            value = parse(fields[-1]) if len(fields) in widths and key.isascii() and key.isdecimal() else None
            if value is None:
                refusals[net] = "A18_SPEF_NET_MALFORMED"
            elif section == "*RES":
                resistors.append(value)
            else:
                capacitances.append(value)
                if len(fields) == 3:
                    ground.append(float(value) * 1000)
    if net in nets:
        refusals.setdefault(net, "A18_SPEF_NET_INCOMPLETE")
    for name in nets - terms.keys():
        refusals.setdefault(name, absent_reason)
    return terms, refusals


def _split_resistance(net, spef_resistors, odb):
    segments = []
    for segment in net.getRSegs():
        tagged = odb.dbIntProperty.find(net, f"RC_{segment.getId()}")
        segments.append((tagged.getValue() if tagged else None, segment.getResistance(0)))
    values = sorted(value for _, value in segments)
    if (not values or len(values) != len(spef_resistors)
            or not all(a >= 0 and math.isfinite(a) and math.isclose(a, b, rel_tol=1e-5, abs_tol=1e-5)
                       for a, b in zip(values, sorted(spef_resistors)))):
        return {}
    iterator = odb.dbWirePathItr()
    iterator.begin(net.getWire())
    path, shape = odb.dbWirePath(), odb.dbWirePathShape()
    via_count = 0
    while iterator.getNextPath(path):
        while iterator.getNextShape(shape):
            via_count += shape.shape.isVia()
    # RCX via tags refer to extraction order. The routed wire is restored after extraction.
    tags = [tag for tag, _ in segments if tag is not None]
    if len(set(tags)) != len(tags) or len(tags) != via_count:
        return {}
    return {
        "via_R_ohm": math.fsum(value for tag, value in segments if tag is not None),
        "wire_R_ohm": math.fsum(value for tag, value in segments if tag is None),
    }


def extract(odb_path, directory, openroad, config, selection, nets):
    from librelane.config import Config, universal_flow_config_variables
    from librelane.steps.openroad import RCX

    rules_var = next(var for var in RCX.config_vars if var.name == "RCX_RULESETS")
    pdk, _ = Config.load({"DESIGN_NAME": config["DESIGN_NAME"]},
                         [*universal_flow_config_variables, rules_var], design_dir=str(directory),
                         pdk_root=str(config["PDK_ROOT"]),
                         pdk=selection["pdk"], scl=selection["scl"],
                         **({"pad": selection["pad"]} if "pad" in selection else {}))
    corner = config["DEFAULT_CORNER"]
    matches = [Path(path) for pattern, path in pdk["RCX_RULESETS"].items()
               if fnmatchcase(corner, pattern)]
    if len(matches) != 1 or not matches[0].is_file():
        raise ValueError(f"No unique installed OpenRCX rules for {corner}")

    import odb

    spef, extracted = directory / "route-electrical.spef", directory / "route-electrical.odb"
    script, log = directory / "route-electrical.tcl", directory / "route-electrical.log"
    script.write_text(
        f"read_db {_q(odb_path)}\n"
        f"extract_parasitics -ext_model_file {_q(matches[0])} -max_res 0 "
        "-no_merge_via_res -coupling_threshold 0.000000001\n"
        f"write_spef {_q(spef)}\nwrite_db {_q(extracted)}\n"
    )
    with log.open("w") as stream:
        subprocess.run([openroad, "-no_init", "-exit", "-threads", "1", str(script)],
                       stdout=stream, stderr=subprocess.STDOUT, check=True)
    labels = re.findall(r"Defined process_corner (\S+) with ext_model_index (\d+)", log.read_text())
    if len(labels) != 1:
        raise ValueError("OpenRCX did not report one extraction model")
    terms, refusals = _spef_terms(spef, nets)
    db = odb.dbDatabase.create()
    odb.read_db(db, str(extracted))
    block = db.getChip().getBlock()
    values = {}
    for name, (ground, resistors) in terms.items():
        net = block.findNet(name)
        if not net or not net.getWire():
            continue
        values[name] = _split_resistance(net, resistors, odb)
        if ground and all(math.isfinite(value) and value >= 0 for value in ground):
            values[name]["grounded_C_fF"] = math.fsum(ground)
    model, index = labels[0]
    extracted.unlink()
    return {"corner": {"pdk_default_corner": corner, "model": model, "index": int(index),
                       "rules": str(matches[0])},
            "report": str(spef), "nets": values,
            **({"net_refusals": refusals} if refusals else {})}
