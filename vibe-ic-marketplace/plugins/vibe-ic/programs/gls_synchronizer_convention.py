"""First-stage synchroniser flops in SDF gate-level simulation (convention).

flow/rtl_conventions.json#gls_synchroniser_first_stage. The first flop of a
two-flop synchroniser that samples an input the design declares asynchronous
can violate its setup/hold window by construction; real silicon resolves the
metastability within the synchroniser, while a cell model's notifier turns the
flop into X. For exactly those flops the simulator keeps running and reporting
each timing check but leaves the notifier unchanged (vvp -tchk-notifier-off).

The flop set is evidence, never a name: only the `stage1_cell` records the
implemented-netlist CDC row wrote in its cdc.json `async_input_synchronisers`
(an L9 port declared ``timing_class: asynchronous``, sampled directly by a flop
whose Q is sampled directly by a second flop of the same clock and edge), from
a CDC row that PASSed with a complete traversal. Without that record nothing is
exempted. Second stages and every other flop keep their notifiers, so a failure
to synchronise still shows. A simulator without the option prints no
acknowledgement; the run is then exactly the unexempted run and is reported so.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Dict, List, Optional

CONVENTION = "flow/rtl_conventions.json#gls_synchroniser_first_stage"
CDC_ROW = "implemented_netlist_cdc_and_rdc"
OPTION = "-tchk-notifier-off="
_INFO_RE = re.compile(r"^TCHK INFO: notifier off for (\d+) timing check\(s\) in (\d+) of (\d+) "
                      r"listed instance\(s\) from (.+)$", re.M)
_ERROR_RE = re.compile(r"^TCHK ERROR: (.+)$", re.M)
_VIOLATION_RE = re.compile(r"^Timing violation: \$(\w+) at .*, scope=(\S+) \(notifier off\)$", re.M)
_SIMPLE = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*")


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
               if isinstance(r, dict) and r.get("stage1_cell") and r.get("stage2_cells")
               and r.get("declaration_sources")]
    return {"records": records, "reason": None if records else
            "the CDC row qualified no synchroniser on a declared asynchronous input",
            "cdc_result": str(result_path), "cdc_report": str(report),
            "declaration": section.get("declaration")}


def _instance(record: dict) -> str:
    return record.get("stage1_instance") or record["stage1_cell"]


def instance_path(tb_module: str, dut_instance: str, cell: str) -> str:
    leaf = cell if _SIMPLE.fullmatch(cell) else "\\" + cell + " "
    return f"{tb_module}.{dut_instance.lstrip(chr(92)).strip()}.{leaf}"


def write_list(records: List[dict], tb_module: str, dut_instance: str, path: Path) -> List[str]:
    names = list(dict.fromkeys(instance_path(tb_module, dut_instance, _instance(r)) for r in records))
    path.write_text("".join(
        f"# {r['port']}[{r['port_bit_index']}] -> {r['stage1_label']} -> {', '.join(r['stage2_labels'])}\n"
        f"{instance_path(tb_module, dut_instance, _instance(r))}\n" for r in records))
    return names


def observe(transcript: str, selection: Dict[str, object], names: List[str],
            list_path: Optional[Path]) -> Dict[str, object]:
    """What the simulator applied and what the exempted first stages saw."""
    info = _INFO_RE.findall(transcript)
    applied = bool(info)
    violations = _VIOLATION_RE.findall(transcript)
    row = {"convention": CONVENTION,
           "cdc_result": selection.get("cdc_result"), "cdc_report": selection.get("cdc_report"),
           "instances": [{"instance": name, "cdc_records": [
                              record for record in selection.get("records", [])
                              if _instance(record) == cell]}
                         for name, cell in zip(names, dict.fromkeys(
                             _instance(r) for r in selection.get("records", [])))],
           "list": str(list_path) if list_path else None}
    if not names:
        row.update(applied=False, reason=selection.get("reason"))
    elif not applied:
        row.update(applied=False, reason="the simulator does not support -tchk-notifier-off; "
                                         "every notifier stayed in force")
    else:
        checks, done, listed, _file = info[-1]
        row.update(applied=True, notifier_off_checks=int(checks), instances_applied=int(done),
                   instances_listed=int(listed), errors=_ERROR_RE.findall(transcript),
                   first_stage_violations=len(violations),
                   first_stage_violation_kinds=sorted({kind for kind, _scope in violations}))
    return row
