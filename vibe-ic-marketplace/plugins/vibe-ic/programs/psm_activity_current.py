"""Prepare native OpenSTA window-power commands for PSM instance currents.

Single-supply cells retain OpenSTA's Liberty model. Cells needing a per-supply
allocation can be excluded for the native SPICE current producer.
"""
from decimal import Decimal
from pathlib import Path
from bisect import bisect_left, bisect_right
import json
import gzip
import math
import re

from ate_pattern_gen import vcd_header, vcd_changes


def pg_current_cells(powered_netlist, libraries):
    """Identify cells whose whole-cell power lacks a multi-net allocation."""
    if powered_netlist is None:
        return {}
    from libparse import LibertyParser
    from sdf_gate_sim import _instances

    instances = _instances(Path(powered_netlist).read_text())
    used = {master for master, pins in instances.values()}
    models = {}

    def whole_cell_power(group):
        if group.id in ("internal_power", "leakage_power"):
            return not any(child.id == "related_pg_pin" for child in group.children)
        return any(whole_cell_power(child) for child in group.children)

    for path in libraries:
        with (gzip.open(path, "rt") if str(path).endswith(".gz") else open(path)) as stream:
            library = LibertyParser(stream).ast
        for cell in library.children:
            if cell.id != "cell" or cell.args[0].strip('"') not in used:
                continue
            pins = {pin.args[0].strip('"') for pin in cell.children if pin.id == "pg_pin"
                    and any(child.id == "pg_type" and child.value.strip().strip('"').endswith("_power")
                            for child in pin.children)}
            models[cell.args[0].strip('"')] = (pins, whole_cell_power(cell), str(path))
    unresolved = {}
    for instance, (master, connected) in instances.items():
        pins, whole, source = models.get(master, (set(), False, None))
        nets = {connected[pin].strip().lstrip("\\") for pin in pins if connected.get(pin)}
        if len(nets) > 1 and whole:
            unresolved[instance] = {"master": master, "library": source, "nets": sorted(nets)}
    return unresolved


def require_pg_current_data(powered_netlist, libraries):
    """Reject whole-cell power when native connected supplies need a split."""
    from librelane.steps import StepException

    for instance, cell in pg_current_cells(powered_netlist, libraries).items():
        raise StepException(f"NOT_MEASURED: Liberty {cell['library']} has whole-cell power without related_pg_pin; "
                            f"no per-supply current allocation for {instance} ({cell['master']}) on {cell['nets']}")


def previous_gls_activity(project, corner):
    """Use the first native SDF-replayed workload at the requested corner."""
    if project is None:
        return None
    result = Path(project) / "steps/candidate_gate_level_simulation/result.json"
    if not result.is_file():
        return None
    for row in json.loads(result.read_text()).get("native_steps", []):
        if row.get("name") == "Icarus.GLS" and row.get("status") == "PASS" and row.get("corner") == corner:
            activity = row.get("activity")
            if activity and activity.get("status") == "PASS" and activity.get("scope_verified"):
                return Path(activity["vcd"]).with_name("activity.json")
    return None


def any_gls_activity(project):
    """The first native SDF-replayed workload at any corner: its input states bias the
    on-die capacitance measurement of a corner that has no trace of its own."""
    if project is None:
        return None
    result = Path(project) / "steps/candidate_gate_level_simulation/result.json"
    if not result.is_file():
        return None
    for row in json.loads(result.read_text()).get("native_steps", []):
        activity = row.get("activity")
        if (row.get("name") == "Icarus.GLS" and row.get("status") == "PASS" and activity
                and activity.get("status") == "PASS" and activity.get("scope_verified")):
            return Path(activity["vcd"]).with_name("activity.json")
    return None


def _finer_vcd(path, coefficient, unit, destination):
    from librelane.steps import StepException

    units = ("s", "ms", "us", "ns", "ps", "fs")
    if coefficient not in (1, 10, 100):
        raise ValueError("VCD timebase coefficient is not a standard 1, 10 or 100")
    if coefficient == 1 and unit == "fs":
        raise StepException("NOT_MEASURED: VCD has no finer standard timebase for native inclusive power windows")
    scale = (f"{coefficient // 10}{unit}" if coefficient > 1
             else "100" + units[units.index(unit) + 1])
    refined = destination / (path.stem + "-finer.vcd")
    with path.open() as source, refined.open("w") as output:
        header = []
        for line in source:
            header.append(line)
            if line.lstrip().startswith("$enddefinitions"):
                break
        output.write(re.sub(r"(\$timescale\s*)\d+\s*(?:s|ms|us|ns|ps|fs)(\s*\$end)",
                            lambda match: match[1] + scale + match[2], ''.join(header)))
        for line in source:
            output.write(re.sub(r"^(\s*#)(\d+)",
                                lambda match: match[1] + str(int(match[2]) * 10), line))
    return refined


def window_power_tcl(vcd, scope, voltage, period_ns, steps, destination, *, exclude_instances=()):
    """Return Tcl for an already linked, constrained, parasitic-annotated design.

    `steps` is the native PSM steps-per-period setting. The entire VCD interval
    is sampled. Window boundaries use integer VCD ticks as OpenSTA requires.
    """
    from librelane.common import TclUtils

    vcd, destination = Path(vcd), Path(destination)
    timescale, names = vcd_header(vcd, scope)
    match = re.fullmatch(r"(\d+)\s*(s|ms|us|ns|ps|fs)", timescale)
    if not match or not names:
        raise ValueError("VCD needs a native timescale and the declared DUT scope")
    unit = {"s": "1", "ms": "1e-3", "us": "1e-6", "ns": "1e-9",
            "ps": "1e-12", "fs": "1e-15"}[match[2]]
    tick_s = Decimal(match[1]) * Decimal(unit)
    last = None
    timestamps = set()
    for last, _ in vcd_changes(vcd, set()):
        timestamps.add(last)
    if last is None or last <= 0:
        raise ValueError("VCD has no positive simulation duration")
    if not math.isfinite(float(voltage)) or voltage <= 0 or period_ns <= 0 or steps <= 0:
        raise ValueError("Native supply voltage, clock period and steps must be positive")
    interval_ticks = Decimal(str(period_ns)) * Decimal("1e-9") / steps / tick_s
    count = math.ceil(Decimal(last) / interval_ticks)
    if count > last:
        refined = _finer_vcd(vcd, int(match[1]), match[2], destination)
        return window_power_tcl(refined, scope, voltage, period_ns, steps, destination,
                                exclude_instances=exclude_instances)
    boundaries = [round(Decimal(last) * index / count) for index in range(count + 1)]
    # OpenSTA includes both filter endpoints; shared cuts must carry no event.
    for index in range(1, count):
        boundary = boundaries[index]
        while boundary in timestamps and boundary < boundaries[index + 1]:
            boundary += 1
        if boundary >= boundaries[index + 1]:
            refined = _finer_vcd(vcd, int(match[1]), match[2], destination)
            return window_power_tcl(refined, scope, voltage, period_ns, steps, destination,
                                    exclude_instances=exclude_instances)
        boundaries[index] = boundary
    times = sorted(timestamps)
    groups = []
    for begin, end in zip(boundaries, boundaries[1:]):
        idle = bisect_right(times, end) == bisect_left(times, begin)
        width = end - begin
        if idle and groups and groups[-1][3:] == [True, width]:
            groups[-1][1] = end
            groups[-1][2] += 1
        else:
            groups.append([begin, end, 1, idle, width])
    windows = " ".join(f"{begin} {end}" for begin, end, *_ in groups)
    spans = " ".join(str(row[2]) for row in groups)
    quote = TclUtils.escape
    excluded = " ".join(quote(name) for name in exclude_instances)
    exclude_command = f"    if {{$name in {{{excluded}}}}} {{continue}}\n" if excluded else ""
    script = f"""
read_vcd -scope {quote(scope)} {quote(str(vcd))}
report_activity_annotation -report_annotated
set profile_instances {{}}
set energy {{}}
set scene [sta::cmd_scene]
set ::env(_VIBEIC_ACTIVITY_PERIOD) [sta::time_sta_ui [expr {{{last} * {tick_s}}}]]
set native_dt [expr {{[sta::time_ui_sta $::env(_VIBEIC_ACTIVITY_PERIOD)] / {count}}}]
set native_end [expr {{{count} * $native_dt}}]
set currents [open {quote(str(destination / 'instance-current.txt'))} w]
puts $currents "# instance begin_seconds end_seconds amperes; native OpenSTA window power / supply voltage"
foreach inst [sta::network_leaf_instances] {{
    set name [get_full_name $inst]
{exclude_command}    set power [lindex [sta::instance_power $inst $scene] 3]
    set outputs [get_pins -of_objects [get_cells $name] -filter {{direction == output || direction == inout}}]
    dict set energy $name 0.0
    if {{$power != 0.0 || [llength $outputs]}} {{
        set db_inst [[ord::get_db_block] findInst $name]
        set pg_only [expr {{$db_inst ne "NULL"}}]
        if {{$pg_only}} {{
            foreach terminal [$db_inst getITerms] {{
                if {{[[$terminal getMTerm] getSigType] ni {{POWER GROUND}}}} {{
                    set pg_only 0
                    break
                }}
            }}
        }}
        if {{$pg_only}} {{
            # No signal terminal can change this cell's Liberty power within the trace.
            puts $currents [format "%s 0 %.17g %.17g" $name $native_end [expr {{$power / {voltage}}}]]
            dict set energy $name [expr {{$power * $native_end}}]
            continue
        }}
        lappend profile_instances $inst
    }} else {{
        puts $currents [format "%s 0 %.17g 0" $name $native_end]
    }}
}}
set pending {{}}
set index 0
set group_index 0
set spans {{{spans}}}
foreach {{begin end}} {{{windows}}} {{
    set span [lindex $spans $group_index]
    read_vcd -scope {quote(scope)} -begin_time $begin -end_time $end {quote(str(vcd))}
    set begin_s [expr {{$index * $native_dt}}]
    set end_s [expr {{($index + $span) * $native_dt}}]
    set raw_dt [expr {{($end - $begin) * {tick_s}}}]
    foreach inst $profile_instances {{
        set name [get_full_name $inst]
        set watts [lindex [sta::instance_power $inst $scene] 3]
        set joules [expr {{$watts * $raw_dt}}]
        set sampled_watts [expr {{$joules / ($span * $native_dt)}}]
        if {{[dict exists $pending $name]}} {{
            lassign [dict get $pending $name] start previous
            if {{$sampled_watts != $previous}} {{
                puts $currents [format "%s %.17g %.17g %.17g" $name $start $begin_s [expr {{$previous / {voltage}}}]]
                dict set pending $name [list $begin_s $sampled_watts]
            }}
        }} else {{
            dict set pending $name [list $begin_s $sampled_watts]
        }}
        dict set energy $name [expr {{[dict get $energy $name] + $joules}}]
    }}
    incr index $span
    incr group_index
}}
dict for {{name window}} $pending {{
    lassign $window start watts
    puts $currents [format "%s %.17g %.17g %.17g" $name $start $end_s [expr {{$watts / {voltage}}}]]
}}
close $currents
set means [open {quote(str(destination / 'mean-power.tcl'))} w]
dict for {{name joules}} $energy {{
    puts $means [list set_pdnsim_inst_power -inst $name -power [expr {{$joules / $native_end}}]]
}}
close $means
"""
    return script, {"duration_s": str(last * tick_s), "windows": count,
                    "power_intervals": len(groups),
                    "steps_per_period": steps, "clock_period_ns": period_ns, "scope": scope,
                    "model": "OpenSTA Liberty power per VCD time window"}


NEGATIVE_POWER_REFUSAL = re.compile(
    r"\[ERROR PSM-0183\] Instance power must be finite, non-negative, and within the float range: (-\d+(?:\.\d*)?(?:[eE][-+]?\d+)?)\.")


def run_psm_subprocess(step, run, cmd, *args, **kwargs):
    """Keep known PSM capability limits of older images unmeasured before exception wrapping."""
    from subprocess import CalledProcessError
    from librelane.steps import StepException

    if not cmd or Path(cmd[0]).name != "openroad":
        return run(cmd, *args, **kwargs)

    def check_capability(code, log_path):
        if code != 1:
            return
        log = Path(log_path)
        if not log.is_file():
            return
        text = log.read_text()
        errors = [line.strip() for line in text.splitlines()
                  if line.startswith("[ERROR ")]
        if errors and errors[-1] == "[ERROR STA-0562] analyze_power_grid -instance_current_file is not a known keyword or flag.":
            raise StepException(f"NOT_MEASURED: {errors[-1]}")
        refused = errors and NEGATIVE_POWER_REFUSAL.fullmatch(errors[-1])
        if refused:
            # OpenSTA's instance_power is negative when a cell's Liberty internal
            # energy is; upstream PSM and vibeic/OpenROAD e470397cb8 accept that
            # value unchanged, as getInstancePower already does without an override.
            instance = re.search(r"set_pdnsim_inst_power -inst (\S+) -power " + re.escape(refused[1]), text)
            raise StepException(
                f"NOT_MEASURED: {errors[-1]} This OpenROAD PSM refuses the negative instance power "
                f"OpenSTA reports{f' for {instance[1]}' if instance else ''}; PSM fork e470397cb8 accepts it.")

    try:
        outcome = run(cmd, *args, **kwargs)
    except CalledProcessError as exc:
        log_path = kwargs.get("log_to") or (args[0] if args else None) or step.get_log_path()
        check_capability(exc.returncode, log_path)
        raise
    check_capability(outcome["returncode"], outcome["log_path"])
    return outcome
