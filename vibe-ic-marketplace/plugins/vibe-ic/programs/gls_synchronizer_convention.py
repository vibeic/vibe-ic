"""First-stage synchroniser flops in SDF gate-level simulation (convention).

flow/rtl_conventions.json#gls_synchroniser_first_stage. The first flop of a
two-flop synchroniser that samples an input the design declares asynchronous
can violate its D setup/hold window by construction; its cell model's
notifier then drives X. For the D-pin $setup/$hold checks of exactly those
flops the simulator keeps running and reporting each check but leaves the
notifier unchanged (vvp -tchk-notifier-off, "instance pin" lines), so the flop
takes the newly sampled value. Reset recovery/removal, clock width/period and
every other flop keep their notifiers, so a failure to synchronise or a reset
violation still shows. AMD UG900 disables X propagation for such registers
differently (the previous value is retained) and warns that simulation may not
match silicon; the convention discloses both.

The flop set is evidence, never a name: only the records the
implemented-netlist CDC row wrote in its cdc.json `async_input_synchronisers`
(an L9 port declared ``timing_class: asynchronous``, captured by exactly one
flop in the domain, whose Q feeds only the D of one second-stage flop), from a
CDC row that PASSed with a complete traversal. Each record is bound to the
simulated netlist structurally: the listed pin is the one pin of that instance
whose net reaches the declared port through single-input cells, and exactly one
other pin reaches only the recorded second-stage instance. Bus ports never bind
(the record names the port, the simulated net names a bit), so they are never
relieved. Without that
evidence nothing is exempted. A simulator without the option prints no
acknowledgement; the run is then exactly the unexempted run and is reported so.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple

CONVENTION = "flow/rtl_conventions.json#gls_synchroniser_first_stage"
CDC_ROW = "implemented_netlist_cdc_and_rdc"
OPTION = "-tchk-notifier-off="
_INFO_RE = re.compile(r"^TCHK INFO: notifier off for (\d+) \$setup/\$hold check\(s\) in (\d+) of (\d+) "
                      r"listed instance\(s\) from (.+)$", re.M)
_ERROR_RE = re.compile(r"^TCHK ERROR: (.+)$", re.M)
VIOLATION_PREFIX = "Timing violation:"
_VIOLATION_RE = re.compile(r"^\s*\$(setup|hold)\s+at\s+[^,]+,\s+"
                           r"interval=\S+\s+limit=[^,]+,\s+[^,]+:\d+,\s+"
                           r"scope=([^\n]+?)\s+\(notifier off\)[ \t]*(?=\n|$)")
_SIMPLE = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*")
_INSTANCE_RE = re.compile(r"^\s*([A-Za-z_][\w$]*)\s+(\\\S+|[A-Za-z_][\w$]*)\s*\((.*?)\)\s*;",
                          re.MULTILINE | re.DOTALL)
_CONN_RE = re.compile(r"\.\s*(\\\S+|[A-Za-z_][\w$]*)\s*\(\s*([^()]*?)\s*\)")
_SUPPLIES = {"VDD", "VSS", "VNW", "VPW", "VPWR", "VGND", "VPB", "VNB", "vccd1", "vssd1", "vdd", "vss"}


def label() -> str:
    path = Path(__file__).resolve().parent.parent / "flow" / "rtl_conventions.json"
    try:
        return json.loads(path.read_text())["gls_synchroniser_first_stage"]["label"]
    except (OSError, ValueError, KeyError):
        return "first-stage synchroniser D-pin notifier off in SDF GLS (convention)"


def _plain(name: str) -> str:
    name = name.strip()
    return name[1:].rstrip() if name.startswith("\\") else name


def qualified_first_stages(project: Path) -> Dict[str, object]:
    """The CDC row's qualified first-stage records, or why there are none."""
    result_path = Path(project) / "steps" / CDC_ROW / "result.json"
    try:
        result = json.loads(result_path.read_text())
    except (OSError, ValueError):
        return {"records": [], "reason": f"no {CDC_ROW} result"}
    if result.get("status") != "PASS":
        return {"records": [], "reason": f"{CDC_ROW} is {result.get('status')}, not PASS",
                "cdc_result": str(result_path)}
    reports = [Path(p) for p in result.get("reports", []) if str(p).endswith("cdc.json")]
    report = next((p for p in reports if p.is_file()), None)
    if report is None:
        return {"records": [], "reason": f"{CDC_ROW} cdc.json is not available",
                "cdc_result": str(result_path)}
    try:
        section = json.loads(report.read_text()).get("async_input_synchronisers") or {}
    except (OSError, ValueError):
        section = {}
    if not section.get("traversal_complete"):
        return {"records": [], "reason": "the CDC record has no complete asynchronous-input traversal",
                "cdc_result": str(result_path), "cdc_report": str(report)}
    records = [r for r in section.get("synchronisers", [])
               if isinstance(r, dict) and r.get("stage1_cell") and len(r.get("stage2_cells") or []) == 1
               and r.get("declaration_sources")]
    return {"records": records, "reason": None if records else
            "the CDC row qualified no synchroniser on a declared asynchronous input",
            "cdc_result": str(result_path), "cdc_report": str(report),
            "cdc_netlist": section.get("netlist"),
            "declaration": section.get("declaration"), "cdc_rejected": section.get("rejected", [])}


def _instances(netlist_text: str) -> Dict[str, Dict[str, str]]:
    return {_plain(m[2]): {_plain(pin): _plain(net) for pin, net in _CONN_RE.findall(m[3]) if net.strip()}
            for m in _INSTANCE_RE.finditer(netlist_text)}


def data_pin(netlist_text: str, instance: str, port: str, depth: int = 8) -> Optional[str]:
    """The one pin of `instance` whose net reaches `port` through single-input cells."""
    cells = _instances(netlist_text)
    pins = cells.get(instance)
    if not pins:
        return None
    by_net: Dict[str, List[Tuple[str, Dict[str, str]]]] = {}
    for name, conns in cells.items():
        for net in set(conns.values()):
            by_net.setdefault(net, []).append((name, conns))

    def reaches(net: str) -> bool:
        seen, frontier = {net}, [net]
        for _ in range(depth + 1):
            if port in frontier:
                return True
            following = []
            for current in frontier:
                for name, conns in by_net.get(current, ()):
                    if name == instance:
                        continue
                    signals = {n for n in conns.values() if n not in _SUPPLIES and not re.fullmatch(r"\d*'[bh][01xz]+|[01]", n)}
                    if len(signals) == 2 and current in signals:
                        other = next(iter(signals - {current}))
                        if other not in seen:
                            seen.add(other)
                            following.append(other)
            frontier = following
        return False

    found = [pin for pin, net in pins.items() if net not in _SUPPLIES and reaches(net)]
    return found[0] if len(found) == 1 else None


def _signal_nets(conns: Dict[str, str]) -> set:
    return {n for n in conns.values() if n not in _SUPPLIES and not re.fullmatch(r"\d*'[bh][01xz]+|[01]", n)}


def feeds_only(netlist_text: str, instance: str, data: str, stage2: str) -> bool:
    """Exactly one non-data pin of `instance` reaches, through single-input
    cells, exactly one other instance: `stage2` (the first stage's Q feeds only
    the second stage in the simulated netlist)."""
    cells = _instances(netlist_text)
    pins = cells.get(instance)
    if not pins or stage2 not in cells:
        return False
    by_net: Dict[str, List[str]] = {}
    for name, conns in cells.items():
        for net in set(conns.values()):
            by_net.setdefault(net, []).append(name)

    inputs = {_plain(name) for decl in re.findall(r"\binput\b\s*(?:wire\s*)?(?:\[[^\]]*\]\s*)?([^;]+);", netlist_text)
              for name in decl.split(",")}

    def terminals(net: str) -> set:
        """Instances reached through single-input cells; None if an input port is reached."""
        seen_nets, seen_cells, found, frontier = {net}, {instance}, set(), [net]
        while frontier:
            current = frontier.pop()
            if current in inputs:
                return None
            for name in by_net.get(current, ()):
                if name in seen_cells:
                    continue
                seen_cells.add(name)
                signals = _signal_nets(cells[name])
                if len(signals) == 2 and current in signals:
                    other = next(iter(signals - {current}))
                    if other not in seen_nets:
                        seen_nets.add(other)
                        frontier.append(other)
                else:
                    found.add(name)
        return found

    # The output (Q) is the one non-data pin whose net reaches no input port:
    # clock and reset pins trace back to their ports. It must reach only stage 2.
    driven = {pin: terminals(net) for pin, net in pins.items() if pin != data and net not in _SUPPLIES}
    outputs = [found for found in driven.values() if found is not None]
    return len(outputs) == 1 and outputs[0] == {stage2}


def instance_path(tb_module: str, dut_instance: str, cell: str) -> str:
    leaf = cell if _SIMPLE.fullmatch(cell) else "\\" + cell + " "
    return f"{tb_module}.{dut_instance.lstrip(chr(92)).strip()}.{leaf}"


def bind(selection: Dict[str, object], netlist_text: str, netlist_path: Optional[Path]) -> Dict[str, object]:
    """Bind each record to the simulated netlist; unbound records are not exempted."""
    bound, unbound = [], []
    for record in selection.get("records", []):
        cell = record.get("stage1_instance") or record["stage1_cell"]
        pin = data_pin(netlist_text, cell, record["port"])
        stage2 = (record.get("stage2_instances") or record["stage2_cells"])[0]
        if pin and not feeds_only(netlist_text, cell, pin, stage2):
            pin = None  # the simulated netlist does not show the recorded single second stage
        (bound if pin else unbound).append({**record, "gls_instance": cell, "gls_data_pin": pin})
    return {**selection, "records": bound, "unbound": unbound,
            "gls_netlist": str(netlist_path) if netlist_path else None,
            "reason": selection.get("reason") or (None if bound else
                      "no qualified first stage could be bound to a data pin of the simulated netlist")}


def write_list(records: List[dict], tb_module: str, dut_instance: str, path: Path) -> List[str]:
    lines, names = [], []
    for r in records:
        name = instance_path(tb_module, dut_instance, r["gls_instance"])
        lines.append(f"# {r['port']}[{r['port_bit_index']}] -> {r['stage1_label']} -> {', '.join(r['stage2_labels'])}\n"
                     f"{name} {r['gls_data_pin']}\n")
        names.append(name)
    path.write_text("".join(lines))
    return names


def observe(transcript: str, selection: Dict[str, object], names: List[str],
            list_path: Optional[Path]) -> Dict[str, object]:
    """What the simulator applied and what the relieved first stages saw."""
    info = _INFO_RE.findall(transcript)
    row = {"convention": CONVENTION, "label": label(),
           "cdc_result": selection.get("cdc_result"), "cdc_report": selection.get("cdc_report"),
           "cdc_netlist": selection.get("cdc_netlist"), "gls_netlist": selection.get("gls_netlist"),
           "instances": [{"instance": name, "data_pin": record["gls_data_pin"], "cdc_record": record}
                         for name, record in zip(names, selection.get("records", []))],
           "unbound": selection.get("unbound", []), "list": str(list_path) if list_path else None}
    if not names:
        row.update(applied=False, reason=selection.get("reason"))
    elif not info:
        row.update(applied=False, reason="the simulator does not support -tchk-notifier-off; "
                                         "every notifier stayed in force")
    else:
        checks, done, listed, _file = info[-1]
        # The native marker is emitted only after vvp binds the list's data pin
        # to a standalone setup/hold check. Match the same bound scope here.
        bound = {name.strip(): record["gls_data_pin"]
                 for name, record in zip(names, selection.get("records", []))}
        violations = [match[1] for record in transcript.split(VIOLATION_PREFIX)[1:]
                      if (match := _VIOLATION_RE.match(record)) and bound.get(match[2].strip())]
        row.update(applied=True, notifier_off_checks=int(checks), instances_applied=int(done),
                   instances_listed=int(listed), errors=_ERROR_RE.findall(transcript),
                   first_stage_violations=len(violations),
                   first_stage_violation_kinds=sorted(set(violations)))
    return row


def row_disclosure(native_steps: List[dict]) -> Tuple[Dict[str, int], str]:
    """Row-level metrics and detail sentence for the runs that applied the convention."""
    applied = [r["synchroniser_first_stage"] for r in native_steps
               if (r.get("synchroniser_first_stage") or {}).get("applied")]
    if not applied:
        return {}, ""
    flops = sorted({f"{i['cdc_record']['gls_instance']} {i['data_pin']}" for row in applied for i in row["instances"]})
    count = sum(row["first_stage_violations"] for row in applied)
    kinds = sorted({k for row in applied for k in row["first_stage_violation_kinds"]})
    metrics = {"synchroniser_first_stage_relieved_flops": len(flops),
               "synchroniser_first_stage_violations": count}
    detail = (f"Convention {applied[0]['label']} ({CONVENTION}) applied in {len(applied)} run(s): D-pin "
              f"$setup/$hold notifiers off on {len(flops)} CDC-qualified first-stage flop(s) "
              f"[{'; '.join(flops)}] from {applied[0]['cdc_report']}; {count} timing-check violation(s) "
              f"observed on them ({', '.join(kinds) or 'none'}). Their recovery/removal/width/period checks "
              "and all other flops keep their notifiers. ")
    return metrics, detail
