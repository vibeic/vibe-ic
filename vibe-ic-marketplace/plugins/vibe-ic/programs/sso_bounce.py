#!/usr/bin/env python3
"""Simultaneous switching output noise with the declared package / bond RLC.

Runs only on a declaration (``sso`` in the package-electrical requirements):
supply-pad R, L, C per pad, output load, corner, voltage, temperature and input
edge. Nothing is defaulted: a missing value is NOT_MEASURED naming it.

From the final powered netlist: the output pad cells (data, pad and enable pins
of the IO library), grouped by the IO ground net they return through, and the
pads bonding that net. The worst group (most switching outputs per ground pad)
is simulated with ngspice on the IO library's own transistor-level cells: all
but one output fall together, one output stays low, and its peak rise at the
die pad (ideal declared load to ground, no receiver modelled) is the bounce.
The limit is the IO library's own margin VIL(max) - VOL(max), applied only
inside the supply and temperature range and to the cells its document states
(``pdk_registry.json`` ``io_sso.noise_margin``). Rising aggressors and a quiet
high output (VOH, supply bounce) are not simulated.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import shutil
import subprocess
import _progress_run as _pr  # no clock on tool work (vibe-ic#2051)
import sys

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

REQUIRED = ("supply_pad_rlc", "output_load_f", "corner", "voltage_v", "temperature_c", "input_edge_s")
NUMBERS = ("output_load_f", "voltage_v", "temperature_c", "input_edge_s")
MEASURES = ("vq0", "vqmax", "groundmax", "supplymin", "vqend")
NOT_SIMULATED = "rising-edge aggressors and a quiet high output (VOH, supply bounce)"
ABORT = re.compile(r"^.*(?:timestep too small|aborted|interrupted|error).*$", re.M | re.I)
INSTANCE = re.compile(r"^\s*(\S+)\s+(\\\S+\s|\S+)\s*\((.*?)\)\s*;", re.S | re.M)
PIN = re.compile(r"\.(\w+)\s*\(\s*([^()]*?)\s*\)")


def io_facts(pdk, registry=None):
    path = Path(registry) if registry else HERE / "pdk_registry.json"
    for entry in json.loads(path.read_text()).get("pdks", []):
        if entry.get("name") == pdk:
            return entry.get("io_sso")
    return None


def instances(text):
    """(master, name, {pin: net}) of every cell instance in a structural netlist."""
    body = re.sub(r"//.*", "", text)
    rows = []
    for master, name, pins in INSTANCE.findall(body):
        if master in ("module", "input", "output", "inout", "wire", "assign", "endmodule"):
            continue
        rows.append((master, name.strip(), {p: n.strip() for p, n in PIN.findall(pins)}))
    return rows


def constants(rows, power_nets, ground_nets):
    """Nets tied to logic 1 or 0: supply nets, literals and tie-cell outputs."""
    value = {**{n: 1 for n in power_nets}, **{n: 0 for n in ground_nets}}
    for master, _, pins in rows:
        low = master.lower()
        for pin, net in pins.items():
            if pin.upper() == "HI" or (re.search(r"tieh", low) and pin.upper() in ("Z", "ZN", "Y")):
                value[net] = 1
            elif pin.upper() == "LO" or (re.search(r"tiel", low) and pin.upper() in ("Z", "ZN", "Y")):
                value[net] = 0
    return value


def _level(net, value):
    if re.fullmatch(r"1'b1|1'h1", net or ""):
        return 1
    if re.fullmatch(r"1'b0|1'h0", net or ""):
        return 0
    return value.get(net)


def groups(rows, facts, terminals):
    """Output pad cells per IO ground net they return through, the pads bonding that net, the IO power
    nets the outputs sit on and the pads bonding those."""
    pins = facts["supply_pins"]
    outputs, bonded = {}, {}
    for master, name, conn in rows:
        if master not in terminals:
            continue
        net = conn.get(terminals[master])
        if terminals[master] == facts["pad_pin"]:
            if facts["enable_pin"] in conn:
                outputs.setdefault(conn.get(pins["io_ground"]), []).append(
                    {"instance": name, "master": master, "pad_net": net, "pins": conn,
                     "power_net": conn.get(pins["io_power"])})
        elif net:
            bonded.setdefault(net, []).append(name)
    found = []
    for ground, outs in outputs.items():
        power = sorted({o["power_net"] for o in outs if o["power_net"]})
        found.append({"ground_net": ground, "power_nets": power, "power_net": power[0] if len(power) == 1 else None,
                      "outputs": outs, "ground_pads": bonded.get(ground, []) if ground else [],
                      "power_pads": [pad for net in power for pad in bonded.get(net, [])]})
    return found


def _switching_per_ground_pad(group):
    return (len(group["outputs"]) - 1) / len(group["ground_pads"])


def _number(value):
    return type(value) in (int, float)


def invalid(declared):
    """Missing or ill-typed values of an SSO declaration, by name."""
    if not isinstance(declared, dict):
        return ["sso (not an object)"]
    problems = [key if declared.get(key) is None else f"{key} (not a number)"
                for key in NUMBERS if not _number(declared.get(key))]
    if declared.get("corner") is None or not isinstance(declared["corner"], str):
        problems.append("corner" if declared.get("corner") is None else "corner (not a string)")
    rlc = declared.get("supply_pad_rlc")
    if rlc is None:
        problems.append("supply_pad_rlc")
    elif not isinstance(rlc, dict):
        problems.append("supply_pad_rlc (not an object)")
    else:
        problems += [f"supply_pad_rlc.{k}" if rlc.get(k) is None else f"supply_pad_rlc.{k} (not a number)"
                     for k in ("r_ohm", "l_h", "c_f") if not _number(rlc.get(k))]
    return problems


def limit_for(margin, declared, masters):
    """VIL - VOL of the IO library inside its stated conditions, or the reason it does not apply."""
    keys = ("vil_max_v", "vol_max_v", "dvdd_min_v", "dvdd_max_v", "temperature_min_c", "temperature_max_c", "cells")
    if not isinstance(margin, dict) or any(margin.get(k) is None for k in keys):
        return None, "the PDK registry states no IO library VIL/VOL limit with its supply, temperature and cell range"
    outside = sorted(set(masters) - set(margin["cells"]))
    if outside:
        return None, f"no IO library VIL/VOL limit is stated for {', '.join(outside)}"
    if not margin["dvdd_min_v"] <= declared["voltage_v"] <= margin["dvdd_max_v"]:
        return None, (f"declared {declared['voltage_v']} V is outside the DVDD {margin['dvdd_min_v']}-"
                      f"{margin['dvdd_max_v']} V for which the IO library states VIL/VOL")
    if not margin["temperature_min_c"] <= declared["temperature_c"] <= margin["temperature_max_c"]:
        return None, (f"declared {declared['temperature_c']} C is outside the {margin['temperature_min_c']} to "
                      f"{margin['temperature_max_c']} C for which the IO library states VIL/VOL")
    return round(margin["vil_max_v"] - margin["vol_max_v"], 6), None


def _subckt_pins(spice_files, master):
    from _pad_ring import parse_spice_subckts
    for path in spice_files:
        parsed = parse_spice_subckts(Path(path).read_text(errors="replace"))
        if master in parsed:
            return parsed[master][0], path
    return None, None


def deck(group, facts, declared, value, spice, models, n_switching):
    """ngspice deck for one group: n_switching outputs fall, one output stays low.

    `.option wnflag=1`: ngspice bins a multi-finger MOSFET on W/nf only with this option or in
    HSPICE / Spectre compatibility mode (ngspice src/spicelib/parser/inpgmod.c, INPgetModBin); the
    PDK's binned models cover the width of one finger, and the IO cells' output devices are wider
    than the widest bin in total (pfet_06v0 w=120u nf=2 against wmax 100u).

    `.option method=gear`: the IO cells' decoupling MOS capacitors are voltage-dependent capacitors
    (`c='...tanh(v(1,2))'` in the PDK model); under the default trapezoidal integration their internal
    branch rings with the supply RLC until the timestep collapses."""
    rlc = declared["supply_pad_rlc"]
    supply = facts["supply_pins"]
    n_power, n_ground = len(group["power_pads"]), len(group["ground_pads"])
    v, edge, load = declared["voltage_v"], declared["input_edge_s"], declared["output_load_f"]
    t0, stop = 5e-9, 5e-9 + 40 * edge + 20e-9
    lines = ["* SSO: declared supply-pad RLC, IO library transistor-level cells", ".option wnflag=1", ".option method=gear",
             f'.include "{models}"', f'.include "{spice}"',
              f"vext ext_p 0 {v}",
              f"rp ext_p np {rlc['r_ohm'] / n_power}", f"lp np die_p {rlc['l_h'] / n_power}",
              f"cp die_p 0 {rlc['c_f'] * n_power}",
              f"rg 0 ng {rlc['r_ohm'] / n_ground}", f"lg ng die_g {rlc['l_h'] / n_ground}",
              f"cg die_g 0 {rlc['c_f'] * n_ground}",
              f"va a_sw die_g PWL(0 {v} {t0} {v} {t0 + edge} 0)"]
    victims = group["outputs"][:n_switching + 1]
    for index, out in enumerate(victims):
        quiet = index == n_switching
        ports, _ = out["subckt"]
        nodes = []
        for port in ports:
            net = out["pins"].get(port)
            if port == facts["data_pin"]:
                nodes.append("die_g" if quiet else "a_sw")
            elif port == facts["pad_pin"]:
                nodes.append("pad_q" if quiet else f"pad_{index}")
            elif port == facts["enable_pin"]:
                nodes.append("die_p")
            elif port in (supply["io_power"], supply["core_power"]):
                nodes.append("die_p")
            elif port in (supply["io_ground"], supply["core_ground"]):
                nodes.append("die_g")
            elif port in facts["output_levels"]:
                nodes.append("die_p" if facts["output_levels"][port] else "die_g")
            elif port in facts["worst_drive"]:
                level = _level(net, value)
                level = facts["worst_drive"][port] if level is None else level
                nodes.append("die_p" if level else "die_g")
            else:
                nodes.append(f"open_{index}_{port}")
        lines.append(f"x{index} " + " ".join(nodes) + " " + out["master"])
        node = "pad_q" if quiet else f"pad_{index}"
        lines.append(f"cl{index} {node} 0 {load}")
    lines += [f".tran {edge / 20} {stop}",
              f".meas tran vq0 find v(pad_q) at={t0 * 0.9}",
              f".meas tran vqmax max v(pad_q) from={t0} to={stop}",
              f".meas tran groundmax max v(die_g) from={t0} to={stop}",
              f".meas tran supplymin min v(die_p) from={t0} to={stop}",
              f".meas tran vqend find v(pad_q) at={stop}", ".end", ""]
    return "\n".join(lines)


def _measures(log):
    found = {}
    for name in MEASURES:
        match = re.search(rf"^\s*{name}\s*=\s*([-+0-9.eE]+)", log, re.M | re.I)
        if match:
            found[name] = float(match.group(1))
    return found


def execute(project, declared, *, netlist, config, pdk_root, directory, timeout_s=7200):
    """SSO verdict for the worst ground-return group, or NOT_MEASURED with the reason."""
    from bond_pad_map import terminal_map
    shown = declared if isinstance(declared, dict) else {}
    report = {"check": "simultaneous_switching_output_noise", "status": "NOT_MEASURED",
              "declaration": {k: shown.get(k) for k in ("name", "source", *REQUIRED)}, "not_simulated": NOT_SIMULATED}
    problems = invalid(declared)
    if problems:
        return {**report, "reason": "declaration incomplete or ill-typed: " + ", ".join(problems)}
    facts = io_facts(config.get("PDK"))
    if not facts:
        return {**report, "reason": f"the PDK registry declares no IO SSO facts for {config.get('PDK')!r}"}
    terminals = terminal_map(config)
    if not netlist or not Path(netlist).is_file() or not terminals:
        return {**report, "reason": "final powered netlist or PAD_PLACE_IO_TERMINALS unavailable"}
    rows = instances(Path(netlist).read_text(errors="replace"))
    found = groups(rows, facts, terminals)
    report["groups"] = [{"ground_net": g["ground_net"], "power_nets": g["power_nets"], "outputs": len(g["outputs"]),
                         "ground_pads": len(g["ground_pads"]), "power_pads": len(g["power_pads"])} for g in found]
    switchable = [g for g in found if len(g["outputs"]) > 1]
    if not switchable:
        return {**report, "status": "NOT_APPLICABLE",
                "reason": "no group of two or more outputs shares a ground return: nothing switches simultaneously"}
    unbonded = [g for g in switchable if not g["ground_pads"]]
    if unbonded:
        report["return_not_established"] = "no pad bonds the IO ground net these outputs return through: " + ", ".join(
            f"{g['ground_net'] or 'unconnected'} ({len(g['outputs'])} outputs)" for g in unbonded)
    ranked = [g for g in switchable if g["ground_pads"]]
    if not ranked:
        return {**report, "reason": report["return_not_established"]}
    worst = max(ranked, key=_switching_per_ground_pad)
    report["worst_group"] = {"ground_net": worst["ground_net"], "power_nets": worst["power_nets"],
                             "outputs": [o["pad_net"] for o in worst["outputs"]],
                             "power_pads": worst["power_pads"], "ground_pads": worst["ground_pads"]}
    if len(worst["power_nets"]) != 1:
        return {**report, "reason": (f"the {len(worst['outputs'])} outputs returning through {worst['ground_net']} sit "
                                     f"on IO power nets {', '.join(worst['power_nets']) or '(none)'}: the deck models "
                                     "one declared supply, not several IO power domains")}
    if not worst["power_pads"]:
        return {**report, "reason": f"no pad bonds the IO power net {worst['power_net']}"}
    limit, why = limit_for(facts.get("noise_margin"), declared, {o["master"] for o in worst["outputs"]})
    if limit is None:
        return {**report, "reason": why}
    spice_files = [path for path in config.get("PAD_SPICE_MODELS") or [] if Path(path).is_file()]
    spice_files = spice_files or [Path(pdk_root) / config["PDK"] / facts["spice"]]
    for out in worst["outputs"]:
        out["subckt"] = _subckt_pins(spice_files, out["master"])
        if out["subckt"][0] is None:
            return {**report, "reason": f"no SPICE subcircuit for {out['master']}"}
    if not shutil.which("ngspice"):
        return {**report, "reason": "ngspice is not installed"}
    value = constants(rows, {worst["power_net"]}, {worst["ground_net"]})
    n = len(worst["outputs"]) - 1
    try:
        report.update(simulate(worst, facts, declared, value, Path(pdk_root) / config["PDK"], Path(directory), n,
                               timeout_s=timeout_s))
    except (subprocess.TimeoutExpired, _pr.Stalled):
        return {**report, "reason": f"ngspice run budget {timeout_s} s reached"}
    except (RuntimeError, OSError) as exc:
        return {**report, "reason": f"ngspice deck not run: {exc}"}
    if "bounce_v" not in report:
        if report.get("abort"):
            return {**report, "reason": f"ngspice did not complete the transient: {report['abort']}"}
        absent = [name for name in MEASURES if name not in report.get("measured", {})]
        return {**report, "reason": "ngspice did not return " + (", ".join(absent) or f"exit {report.get('returncode')}")}
    margin = facts["noise_margin"]
    report.update(limit_v=limit, limit_source=margin["source"],
                  status="PASS" if report["bounce_v"] <= limit else "FAIL",
                  reason=(f"quiet output {report['quiet_output']} at the die pad (declared load to ground, no receiver "
                          f"modelled) rises {report['bounce_v']:.3f} V with {n} outputs falling through "
                          f"{len(worst['ground_pads'])} {worst['ground_net']} pad(s); IO library VIL-VOL {limit:.3f} V "
                          f"(DVDD {margin['dvdd_min_v']}-{margin['dvdd_max_v']} V); {NOT_SIMULATED} not simulated"))
    if unbonded:
        report.update(status="FAIL" if report["status"] == "FAIL" else "NOT_MEASURED",
                      reason=f"{report['reason']}; NOT_MEASURED: {report['return_not_established']}")
    return report


def simulate(group, facts, declared, value, pdk, directory, n_switching, *, timeout_s=7200):
    """One ngspice run of the group's deck; the corner's models come from the step-30 helper."""
    from path_spice_tool import device_names, model_file
    directory.mkdir(parents=True, exist_ok=True)
    spice = group["outputs"][0]["subckt"][1]
    tech = pdk / "libs.tech" / "ngspice"
    models = model_file(tech, str(tech), "ngspice", f"{declared['corner']}.lib",
                        device_names(Path(spice).read_text(errors="replace")), declared["temperature_c"],
                        directory / "models_ngspice.sp")
    sp = directory / "sso_worst_group.sp"
    sp.write_text(deck(group, facts, declared, value, spice, models["path"], n_switching))
    run = _pr.run(["ngspice", "-b", sp.name], capture_output=True, text=True, hard_ceiling_s=float(timeout_s), cwd=directory)
    log = directory / "sso_worst_group.log"
    log.write_text(run.stdout + run.stderr)
    measured = _measures(run.stdout + run.stderr)
    text = run.stdout + run.stderr
    abort = re.search(r"^.*timestep too small.*$", text, re.M | re.I) or ABORT.search(text)
    result = {"deck": str(sp), "log": str(log), "models": models["sections"], "returncode": run.returncode,
              "switching": n_switching, "quiet_output": group["outputs"][n_switching]["pad_net"],
              "measured": measured, "abort": abort.group(0).strip() if abort else None}
    if not run.returncode and not abort and all(name in measured for name in MEASURES):
        result["bounce_v"] = round(measured["vqmax"] - measured["vq0"], 6)
    return result
