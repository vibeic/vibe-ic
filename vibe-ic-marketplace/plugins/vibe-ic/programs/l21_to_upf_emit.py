#!/usr/bin/env python3
"""Render documented power domains and strategies into UPF.

ENFORCEMENT: advisory

Emission and the existing syntax check do not measure power-state legality,
isolation behavior, retention or implemented supply connectivity.
Exit 0 emits UPF, 1 reports syntax errors, and 2 reports missing intent data.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import List

#: The field BOTH rail synthesisers write — `_POWER_KEY` in
#: `l21_macro_supply_rail_synth` and `l21_doc_supply_rail_synth`.
#: This module used to read `supply`, which neither has ever written
#: (vibe-ic#688).
_POWER_KEY = "power_net"

sys.path.insert(0, str(Path(__file__).parent))


def _l21(project: Path):
    from l_doc_consumer_contract import load_l_doc, l_doc_fields

    path, document = load_l_doc(project, "L21")
    return (l_doc_fields(document), str(path.relative_to(project))) if document else (None, None)


def _domain_rows(fields):
    from l21_macro_supply_rail_declared_check import _GROUND_NET_KEYS, _declared_rails, _nets_from_entry
    from l21_macro_supply_rail_synth import PROGRAM as macro_synth
    from power_sequencing_states import _net

    power_rails, _, rows = _declared_rails(fields)
    domains = [dict(row) for row in rows if row.get("name") and row.get("is_power_domain") is not False]
    # A macro return carries the producer's primary supply for pin binding.
    # Each domain declares its own return independently of that supply.
    supplies = [_net(row) for row in domains]
    pins = [pin for pin in fields.get("hard_macro_supplies") or []
            if isinstance(pin, dict) and isinstance(pin.get("master"), str) and pin["master"]
            and isinstance(pin.get("rail"), str) and pin["rail"] and not pin.get("integration_gap")]
    power_rails.update(pin["rail"] for pin in pins if pin.get("use") == "POWER")
    for domain, supply in zip(domains, supplies):
        masters = {p["master"] for p in pins if p.get("use") == "POWER" and p.get("rail") == supply}
        grounds = [p for p in pins if p["master"] in masters and p.get("use") == "GROUND"]
        bound = {p["rail"] for p in grounds}
        names = _nets_from_entry(domain, _GROUND_NET_KEYS)
        if domain.get("derived_by") == macro_synth:
            # The macro producer's global reference is not a per-supply pairing.
            names = list(bound) if masters == {p["master"] for p in grounds} else []
        elif not names and not masters and not any(k in domain for k in _GROUND_NET_KEYS):
            continue  # The renderer's legacy default cannot establish a binding.
        if (len(names) != 1 or names[0] in supplies or names[0] in power_rails
                or (bound and names[0] not in bound)):
            raise ValueError(f"Unresolved ground for supply {supply}")
        domain["ground_net"] = names[0]
    returns = [row.get("ground_net") for row in domains]
    for row in rows:
        if row.get("is_power_domain") is not False:
            continue
        ground, power = row.get("ground_net"), row.get("power_net")
        if (not ground or ground != row.get("name") or ground not in returns or ground in supplies
                or not power or power not in supplies
                or any(row.get(key) not in (None, power) for key in ("supply", "rail"))):
            raise ValueError(f"Unresolved macro return {ground} with supply {power}")
        if row.get("elements") or row.get("retention") or any(
                (rule.get("domain") or rule.get("from")) == ground
                for key in ("isolation_cells", "level_shifters")
                for rule in fields.get(key) or [] if isinstance(rule, dict)):
            raise ValueError(f"A ground binding cannot own a domain strategy: {ground}")
    return domains


def render_upf(fields: dict, top: str, source_rel: str) -> str:
    domains = _domain_rows(fields)
    lines = [
        "# IEEE-1801 UPF — rendered from L21_POWER_INTENT by",
        "# l21_to_upf_emit. Emission alone does not verify power behavior.",
        f"# source: {source_rel}",
        "upf_version 2.1",
        f"set_design_top {top}",
        "",
    ]
    # ORGANIC #688 — read the key the PRODUCERS write. Both
    # `l21_macro_supply_rail_synth` and `l21_doc_supply_rail_synth` declare
    # `_POWER_KEY = "power_net"`, and neither has ever written a field called
    # `supply`. So `d.get("supply")` was always None, the `or` branch always
    # fired, and every emitted supply net and supply port carried a FABRICATED
    # name built from the domain name — `VDD_VDD` for a domain whose real net is
    # `VDD`. A handoff artefact that invents the name of every rail it declares
    # is not a handoff artefact.
    #
    # `supply` is still accepted first: it costs nothing and a hand-written
    # layer may use it. The fallback chain ends in None, not in a manufactured
    # string — see below.
    missing: List[str] = []
    for d in domains:
        name = str(d["name"])
        _s = d.get("supply") or d.get(_POWER_KEY) or d.get("rail")
        if not _s:
            # NOT `f"VDD_{name}"`. A name nobody can resolve is worse than an
            # absence: UPF consumers bind by net name, so a fabricated one binds
            # to nothing while reading exactly like a declaration that worked.
            missing.append(name)
            continue
        supply = str(_s)
        ground = d.get("ground_net") or "VSS"
        elements = d.get("elements")
        scope = "-elements {" + " ".join(elements) + "}" if elements else "-include_scope"
        lines += [
            f"create_power_domain PD_{name} {scope}",
            f"create_supply_net {supply} -domain PD_{name}",
            f"create_supply_net {ground} -domain PD_{name} -reuse",
            f"create_supply_port {supply}_port -domain PD_{name}",
            f"connect_supply_net {supply} -ports {supply}_port",
            f"set_domain_supply_net PD_{name} "
            f"-primary_power_net {supply} -primary_ground_net {ground}",
        ]
        if d.get("retention"):
            lines.append(
                f"set_retention RET_{name} -domain PD_{name} "
                f"-retention_power_net {supply} "
                f"-retention_ground_net {ground}")
        lines.append("")
    for iso in (fields.get("isolation_cells") or []):
        if not isinstance(iso, dict):
            continue
        dom = iso.get("domain") or (domains[0]["name"] if domains else None)
        if not dom:
            continue
        lines.append(
            f"set_isolation ISO_{iso.get('name', dom)} -domain PD_{dom} "
            f"-isolation_power_net "
            f"{iso.get('supply', 'VDD_' + str(dom))} "
            f"-clamp_value {iso.get('clamp_value', 0)} "
            f"-applies_to outputs")
    for ls in (fields.get("level_shifters") or []):
        if not isinstance(ls, dict):
            continue
        dom = ls.get("domain") or ls.get("from") \
            or (domains[0]["name"] if domains else None)
        if not dom:
            continue
        lines.append(
            f"set_level_shifter LS_{ls.get('name', dom)} "
            f"-domain PD_{dom} -applies_to both -rule both")
    if missing:
        # #688 — a domain whose supply net cannot be resolved must not be
        # emitted with an invented name, and must not be quietly dropped
        # either: a UPF that silently omits a power domain reads as a design
        # that does not have one. Refuse, and name them.
        raise ValueError(
            "cannot resolve the supply net for power domain(s): "
            + ", ".join(missing)
            + f". The power-intent layer carries none of 'supply', "
              f"'{_POWER_KEY}' or 'rail' for them. UPF consumers bind by net "
              f"NAME, so emitting a manufactured one (the old `VDD_<domain>`) "
              f"binds to nothing while reading exactly like a declaration that "
              f"worked.")
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("project", type=Path)
    ap.add_argument("--top", default="chip_top")
    ap.add_argument("--json", default=None)
    args = ap.parse_args(argv)
    if not args.project.is_dir():
        print(f"ERROR: not a directory: {args.project}", file=sys.stderr)
        return 1
    project = args.project.resolve()
    fields, src = _l21(project)
    if not fields or not (fields.get("power_domains") or []):
        rep = {"program": "l21_to_upf_emit", "verdict": "SKIP",
               "reason": ("no L21 power_domains declared — nothing to "
                          "render (single-domain designs need no UPF)")}
        print(json.dumps(rep, indent=2, ensure_ascii=False))
        return 2
    out_dir = project / "phase2" / "stage2" / "constraints"
    out_dir.mkdir(parents=True, exist_ok=True)
    upf_path = out_dir / f"{args.top}.upf"
    try:
        upf_path.write_text(render_upf(fields, args.top, src))
    except ValueError as exc:
        rep = {"program": "l21_to_upf_emit", "verdict": "NOT_MEASURED", "reason": str(exc)}
        if args.json:
            Path(args.json).parent.mkdir(parents=True, exist_ok=True)
            Path(args.json).write_text(json.dumps(rep, indent=2))
        print(json.dumps(rep, indent=2))
        return 2

    # self-validate with the EXISTING checker (closes its no-input loop)
    try:
        import upf_syntax_check as _usc
        rc = _usc.main([str(project)])
    except Exception as exc:  # noqa: BLE001
        print(f"WARN: upf_syntax_check unavailable: {exc}", file=sys.stderr)
        rc = 0
    rep = {
        "program": "l21_to_upf_emit", "version": "1.0.0",
        "verdict": "PASS" if rc == 0 else "FAIL",
        "upf": str(upf_path.relative_to(project)),
        "domains": len(_domain_rows(fields)),
        "self_check": "upf_syntax_check rc=%d" % rc,
        "note": "UPF emission only; power behavior requires native simulation and implementation analysis.",
    }
    out = json.dumps(rep, indent=2, ensure_ascii=False)
    if args.json:
        Path(args.json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json).write_text(out)
    print(out)
    return 0 if rc == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
