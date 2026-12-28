#!/usr/bin/env python3
"""Measure pad-side and bond-terminal geometry from native physical views."""
from __future__ import annotations

import fnmatch
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _pad_ring
import _submission_template as submission
import _tapeout_declaration as declaration
import pad_bterm_coincidence_check
import pad_side_constraint_check
import librelane_contract as contract

SCHEMA = "vibeic.flow109.package-ready.v1"
STEP = "D75"
NATIVE_STEP = "flow109.D75"
DECLARATION = Path(declaration.DECLARATION_REL)
OPERATOR_ANSWERS = Path("input/submission_template/operator_answers.json")
DESIGN_ANSWERS = Path(submission.DESIGN_ANSWERS_REL)
IO_REPORT = Path("reports/phase3/io_pad_chip_top.json")
PAD_DEF = Path(_pad_ring.PADRING_DEF_REL)
PROVIDER_TARGET = Path("input/submission_template/provider_target.json")
D67_REPORT = Path("reports/flow109/components/D67.json")


class D75Refusal(ValueError):
    def __init__(self, code, detail, *, failed=False):
        self.code, self.detail, self.failed = code, detail, failed
        super().__init__(f"{code}: {detail}")


def _read(path):
    try:
        value = json.loads(Path(path).read_text())
        if isinstance(value, dict):
            return value
    except (OSError, ValueError):
        pass
    raise D75Refusal("D75_REQUIRED_INPUT_ABSENT_OR_INVALID", str(path))


def _native_folder(project):
    from librelane_postroute import STEP23_RECORD
    path = project / STEP23_RECORD
    if not path.is_file():
        return None
    return contract.project_path(project, _read(path)["sta_state"]).parent


def _io_lefs(project, report):
    folder = _native_folder(project)
    config = _read(folder / "config.json") if folder else {}
    values = config.get("PAD_LEFS") or report.get("io_library_lefs")
    if not isinstance(values, list) or not values:
        raise D75Refusal("D75_IO_LIBRARY_UNBOUND", str(IO_REPORT))
    return list(dict.fromkeys(contract.project_path(project, raw) for raw in values))


def _current_native_geometry(project, io_lefs):
    """Use the DEF and technology named by this run's final STA State."""
    folder = _native_folder(project)
    if folder is None:
        return None
    state, config = _read(folder / "state_out.json"), _read(folder / "config.json")
    current_def = contract.project_path(project, state["def"])
    corner = config.get("DEFAULT_CORNER", "")
    choices = [raw for pattern, raw in config.get("TECH_LEFS", {}).items()
               if fnmatch.fnmatch(corner, pattern)]
    if len(choices) != 1:
        raise D75Refusal("D75_TECH_LEF_UNBOUND", str(choices))
    tech = contract.project_path(project, choices[0])
    inputs = [str(current_def), str(tech)]
    detail = {"source": str(folder / "state_out.json"), "top": config.get("DESIGN_NAME"),
              "def": inputs[0], "tech": inputs[1]}
    result = {"def": current_def, "tech": tech, "inputs": inputs, "detail": detail}
    for key, state_key in (("odb", "odb"), ("netlist", "nl")):
        if state.get(state_key):
            result[key] = contract.project_path(project, state[state_key])
            detail[key] = str(result[key])
    return result


def _check(name, status, detail):
    return {"check": name, "status": status, "detail": detail}


def _aggregate(checks):
    statuses = [row.get("status") for row in checks]
    return ("FAIL" if "FAIL" in statuses else "NOT_MEASURED"
            if not statuses or any(s not in ("PASS", "NOT_APPLICABLE", "OBSERVED") for s in statuses) else "PASS")


def _assembly_rules(project):
    """An assembly-house bond-pad rule set the owner declared, or None."""
    try:
        answers = json.loads((project / DESIGN_ANSWERS).read_text())
    except (OSError, ValueError):
        return None
    value = ((answers.get("answers") or {}).get("signoff_inputs") or {}).get("assembly_bond_pad_rules")
    if not isinstance(value, dict) or not value.get("name"):
        return None
    if isinstance(value.get("limits"), dict) or (value.get("bond") and value.get("use_manual_defaults") is True):
        return value
    return None


def observations(project, config):
    """Lines reported with the row that are not verdicts."""
    from flow109_package_electrical import BOUNDS
    lines = []
    if not (project / BOUNDS).is_file():
        lines.append("SSO not evaluated: no package or bond RLC declared (bare die)")
    return lines


def _bond_pads(project, def_path, odb_path, tech_lef, lefs, gds, config, directory, notes):
    """Bond-pad clauses and the bonding diagram from the final GDS and DEF."""
    import bond_pad_map
    import io_pad_chip_top_gen as declared
    pdk = config.get("PDK")
    rules = bond_pad_map.pdk_rules(pdk)
    if not rules:
        notes.append(f"bond-pad clauses observed only: the PDK registry declares none for {pdk!r}; "
                     "pad rules the PDK's own DRC deck codes are judged by DRC")
        return []
    if gds is None:
        return [_check("bond_pad_rules", "NOT_MEASURED", "Final GDS is missing from native State")]
    try:
        measured = bond_pad_map.measure(gds, config.get("DESIGN_NAME"), rules,
                                        assembly=_assembly_rules(project))
    except (OSError, ValueError, ImportError, RuntimeError) as exc:
        return [_check("bond_pad_rules", "NOT_MEASURED", f"KLayout measurement did not run: {exc}")]
    notes[:0] = measured["observed_below_default"]
    checks = [_check("bond_pad_rules", measured["verdict"], measured)]
    terminals = bond_pad_map.terminal_map(config)
    if not terminals:
        return checks + [_check("bonding_diagram", "NOT_MEASURED",
                                "PAD_PLACE_IO_TERMINALS names no pad bond terminal")]
    with _pad_ring.def_block(def_path, odb_path=odb_path, tech_lefs=[tech_lef], lefs=lefs) as block:
        pads, die = bond_pad_map.layout_pads(block, terminals)
    diagram = bond_pad_map.diagram(measured["openings"], pads, die, measured["die_um"])
    try:
        ports, why = declared._read_top_ports(project), None
    except (declared.Unavailable, declared.Refusal) as exc:
        ports, why = None, f"declared pin list unavailable: {exc}"
    result = bond_pad_map.check(diagram, pads, ports, config)
    if why:
        result["reason"] = why
    if directory is not None:
        result["files"] = [str(path) for path in bond_pad_map.write(diagram, directory)]
    return checks + [_check("bonding_diagram", result["verdict"], result)]


def _reported_extraction(project, gds, active=None):
    """Package input may be a routing State without the separate extraction view."""
    from flow_engine_evidence import bound_files

    if not gds:
        return None
    rows = ("final_physical_verification", "routed_candidate_physical_checks")
    if active:
        rows += ("candidate_reliability_and_esd",)
    for row in rows:
        try:
            result = json.loads((project / "steps" / row / "result.json").read_text())
            for report in result.get("reports", []):
                if not isinstance(report, str) or not report.endswith(".spice"):
                    continue
                path = Path(report)
                if active and path != Path(active):
                    continue
                state = json.loads(path.with_name("state_out.json").read_text())
                if state.get("gds") == str(gds) and state.get("spice") == report and path.is_file():
                    ext = path.parent / "extraction" / (path.stem + ".ext")
                    hashes = result.get("gate_evidence", {}).get("reports", {})
                    current = bound_files(project, [path, ext])
                    if any(not (parts[:2] == ("steps", row) or
                                (parts[:2] == ("reports", "native") and parts[3:4] == (row,)))
                           for parts in (Path(key).parts for key in current)):
                        continue
                    if all(hashes.get(key) == value for key, value in current.items()):
                        return path
        except (OSError, ValueError, AttributeError, TypeError):
            continue
    return None


def execute(project, context=None, *, def_path=None, tech_lef=None, io_lefs=None,
            odb_path=None, cell_lefs=(), gds_path=None, config=None, directory=None, spice_path=None):
    """Measure pad-side and signal bond-terminal geometry from native views."""
    project = Path(project).resolve()
    checks, notes = [], observations(project, config or {})
    try:
        if not def_path or not tech_lef or not io_lefs:
            raise ValueError("Pad readiness needs native DEF, technology LEF and IO LEFs")
        side = pad_side_constraint_check.check(project, Path(def_path))
        checks.append(_check("pad_side_constraint_check", side.get("verdict", "NOT_MEASURED"), side))
        rc, pads = pad_bterm_coincidence_check.run(
            Path(def_path), Path(tech_lef) if tech_lef else None,
            list(map(Path, io_lefs or [])), odb_path=odb_path,
            cell_lefs=list(map(Path, cell_lefs)), project=project,
            spice=_reported_extraction(project, gds_path, spice_path), gds=gds_path,
            bonds=(config or {}).get("PAD_PLACE_IO_TERMINALS"))
        pad_status = ("FAIL" if pads.get("not_connected_nets") else "NOT_MEASURED"
                      if rc or pads.get("undecided_nets") or not pads.get("connected_nets") else "PASS")
        checks.append(_check("pad_bterm_coincidence_check", pad_status, pads))
        checks.extend(_bond_pads(project, Path(def_path), odb_path, Path(tech_lef),
                                 [*map(Path, io_lefs or []), *map(Path, cell_lefs)],
                                 Path(gds_path) if gds_path else None, config or {}, directory, notes))
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
        checks.append(_check("missing_input", "NOT_MEASURED", str(exc)))
    status = _aggregate(checks)
    result = {"schema": SCHEMA, "step_id": STEP, "program": "flow109_package_ready",
              "component_status": status, "checks": checks,
              "native_started": any(row["check"] != "missing_input" for row in checks),
              "reason": "Native pad geometry: " + status, "observations": notes,
              "whole_flow_acceptance": "NOT_MEASURED", "delivery_accepted": False}
    return consume_default_row_completion(project, context, result)


def consume_default_row_completion(project, context, component):
    status = _aggregate(component.get("checks") or [])
    if component.get("default_row_status") == "FAIL":
        status = "FAIL"
    return {**component, "default_row_status": status, "flow109_acceptance": status,
            "metric_acceptance_status": status, "completed": status == "PASS"}
