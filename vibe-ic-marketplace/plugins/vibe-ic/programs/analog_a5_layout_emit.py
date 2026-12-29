#!/usr/bin/env python3
"""Emit A5 layout and source-bound provenance through native Magic gencells.

Read the A3 SPICE netlist, PDK generators/rules and measured device geometry.
Reject subminimum dimensions and unavailable inputs with named typed failures.
Place bounded rows with local rails and shared trunks; preserve high-plane
access corridors. Record measured geometry, deviations and actual die fit.
Outputs are layout.mag, the streamed block GDS and layout_provenance.json.
Clearance predictions never establish signoff: A6 owns native DRC/LVS verdicts.
Return nonzero for drawn shorts, unavailable tools or refused geometry.
Routing dimensions and their source facts remain recorded in provenance.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import os
import re
import shlex
import shutil
import sys
import vibeic_temp as tempfile
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _atomic_artefact as _aa  # noqa: E402 — vibe-ic#1082
import _gate_denominator as _den  # noqa: E402 — no clean list without a denominator
import _path_layout as _pl  # noqa: E402
import analog_a5_pdk_device_limits as _lim  # noqa: E402
import pdk_family_identity as _pdk_identity  # noqa: E402
from _analog_a_check_common import load_block_list  # noqa: E402
import magic_gencell_layout_lib as _gl  # noqa: E402
from analog_hardmacro_gds_emit import Stage  # noqa: E402

PRODUCER = "analog_a5_layout_emit"
SCHEMA = 1

RC_OK = 0
RC_FORBIDDEN = 1
RC_ENV_UNAVAILABLE = 2
RC_REFUSED = 3

# The adjudicator of every clearance this emitter predicts. Named in each
# deviation so a reader never mistakes a prediction for a verdict.
ADJUDICATOR = "A6 per-block sign-off DRC deck (analog_a6_block_pv_check)"


class Refusal(RuntimeError):
    """I5 — a structure this emitter cannot draw. Named, with what was
    measured, and never an assertion tuple."""


# The two numbers the PDK does not state, because they are this generator's
# own choice of routing style. CLI-overridable; recorded in the provenance.
DEFAULT_WIRE_W_UM = 0.30
DEFAULT_VIA_PAD_HALF_UM = 0.15


def _resolved_tech_lef(stage: Stage, pdk_root: str, family: str,
                       *, asset_key: str = "tech_lef_glob"
                       ) -> Optional[str]:
    """Resolve the installed PDK's technology LEF through its registry.

    Phase 3/LibreLane already treats ``pdk_registry.json``'s
    ``tech_lef_glob`` as the authority for ``TECH_LEFS``.  A5 used a separate
    ``*tech*.lef`` probe, which missed the Sky130 registry asset (the shipped
    file is a ``.tlef``) and silently left every port at its zero-area label.
    Reuse the same declared relative glob here, including Ciel's
    content-addressed ``container_path_glob`` roots.  Multiple matches follow
    the registry resolver's deterministic sorted-first selection; no guessed
    filename or alternate PDK path is introduced.
    """
    try:
        registry = json.loads(
            (Path(__file__).with_name("pdk_registry.json")).read_text(
                encoding="utf-8"))
    except (OSError, ValueError):
        return None
    entries = registry.get("pdks") if isinstance(registry, dict) else None
    if not isinstance(entries, list):
        return None
    entry = next((row for row in entries
                  if isinstance(row, dict) and row.get("name") == family),
                 None)
    if entry is None:
        # Preserve the shared family aliases before considering legacy paths.
        _canonical, entry = _pdk_identity.canonical_entry(family)
    if not entry:
        if asset_key != "tech_lef_glob":
            return None
        # A synthetic/legacy caller may provide a family that is deliberately
        # absent from the shipped registry (the unit seam uses ``x``).  Keep
        # that caller's existing explicit tech-LEF probe; production PDK names
        # still take the registry path above and never guess an asset.
        legacy_prefix = (pdk_root.rstrip("/") + "/" + family
                         + "/libs.ref/")
        legacy_arg = shlex.quote(legacy_prefix) + "*/lef/*tech*.lef"
        rc, out, _err = stage.sh(
            f"ls -1 {legacy_arg} 2>/dev/null | sort", timeout=120)
        if rc != 0:
            return None
        root_prefix = pdk_root.rstrip("/") + "/"
        for raw in sorted(out.splitlines()):
            candidate = raw.strip()
            if (candidate.startswith(root_prefix)
                    and stage.sh(f"test -f {shlex.quote(candidate)}",
                                 timeout=120)[0] == 0):
                return candidate
        return None
    if not isinstance(entry, dict):
        return None
    pattern = str(entry.get(asset_key) or "").strip()
    if not pattern:
        return None
    declared_root = str(entry.get("container_path_glob") or
                        entry.get("container_path") or "").strip()
    if not declared_root:
        return None
    # The command-line root is the mounted PDK root.  Preserve a registry
    # Ciel version suffix while replacing only its conventional /foss/pdks
    # prefix when tests or a caller mount the same image elsewhere.
    if declared_root.startswith("/foss/pdks/"):
        root = pdk_root.rstrip("/") + declared_root[len("/foss/pdks"):]
    else:
        root = declared_root
    full = root.rstrip("/") + "/" + pattern.lstrip("/")
    if not any(ch in full for ch in "*?["):
        rc, _out, _err = stage.sh(
            f"test -f {shlex.quote(full)}", timeout=120)
        return full if rc == 0 else None
    # The registry's suffix is shell glob syntax, but the caller-supplied PDK
    # root is a literal path and may contain spaces.  Quote that literal
    # prefix only, leaving the registry-owned suffix's ``*``/``?``/``[...]``
    # active.  Quoting the complete path would make a present Ciel asset look
    # absent; leaving the complete path raw would split a root such as
    # ``/tmp/pdk root``.  The canonical resolver uses the same composition.
    caller_prefix = pdk_root.rstrip("/") + "/"
    if full.startswith(caller_prefix):
        glob_arg = (shlex.quote(caller_prefix)
                    + full[len(caller_prefix):])
    else:
        # Registry entries normally compose below the command-line root.  For
        # an absolute registry root, quote its literal prefix through the first
        # metacharacter while preserving only the declared glob suffix.
        first_meta = min((i for i, ch in enumerate(full)
                          if ch in "*?["), default=-1)
        glob_arg = (shlex.quote(full) if first_meta < 0 else
                    shlex.quote(full[:first_meta]) + full[first_meta:])
    rc, out, _err = stage.sh(
        f"ls -1d {glob_arg} 2>/dev/null | sort", timeout=120)
    if rc != 0:
        return None
    mount_root = pdk_root.rstrip("/") + "/"
    for raw in sorted(out.splitlines()):
        candidate = raw.strip()
        if not candidate.startswith(mount_root):
            continue
        rc2, _o2, _e2 = stage.sh(
            f"test -f {shlex.quote(candidate)}", timeout=120)
        if rc2 == 0:
            return candidate
    return None


# ──────────────────────────────────────────────────────────────────────
# 1. the A3 netlist — design INPUT, and the only design this program reads
# ──────────────────────────────────────────────────────────────────────
_SUBCKT_RE = re.compile(r"(?is)^\.subckt\s+(\S+)([^\n]*)\n(.*?)^\.ends",
                        re.M)
_NUM_RE = re.compile(r"^([-+]?[0-9.]+(?:[eE][-+]?\d+)?)\s*([a-zA-Z]*)$")

# SPICE magnitude suffixes. A bare number in a device parameter is read as
# microns, which is what every analog netlist in this flow writes; the
# assumption is recorded in the provenance rather than left implicit.
_SUFFIX_UM = {"": 1.0, "u": 1.0, "um": 1.0, "n": 1e-3, "nm": 1e-3,
              "m": 1e3, "p": 1e-6, "meg": 1e6, "k": 1e9}


def _param_value(raw: str) -> Optional[float]:
    m = _NUM_RE.match(raw.strip())
    if not m:
        return None
    scale = _SUFFIX_UM.get(m.group(2).lower())
    if scale is None:
        return None
    return float(m.group(1)) * scale


def parse_netlist(sp: Path) -> Tuple[str, List[str], List[dict]]:
    """(subckt name, port order, devices). A device line is
    `x<name> <net>... <model> [k=v]...`: the parameters are the trailing
    `k=v` tokens, the model is the token before them, the rest are nets."""
    text = sp.read_text(errors="replace")
    m = _SUBCKT_RE.search(text)
    if not m:
        raise ValueError(f"{sp} declares no .subckt/.ends pair")
    block, portstr, body = m.group(1), m.group(2), m.group(3)
    ports = portstr.split()
    devs: List[dict] = []
    for line in body.splitlines():
        line = line.split("$")[0].strip()
        if not line or line[0] in "*.+":
            continue
        toks = line.split()
        if not toks[0].lower().startswith("x") or len(toks) < 3:
            continue
        pars: Dict[str, float] = {}
        i = len(toks)
        while i > 1 and "=" in toks[i - 1]:
            k, _, v = toks[i - 1].partition("=")
            val = _param_value(v)
            if val is not None:
                pars[k.lower()] = val
            i -= 1
        if i < 3:
            continue
        devs.append({"name": toks[0][1:], "model": toks[i - 1],
                     "nets": toks[1:i - 1], "pars": pars})
    return block, ports, devs


# ──────────────────────────────────────────────────────────────────────
# 2. the PDK — every number in this section comes out of a PDK file
# ──────────────────────────────────────────────────────────────────────
class PdkFacts:
    """What the PDK says, and which file said it."""

    def __init__(self) -> None:
        self.gencells: Dict[str, dict] = {}     # model -> defaults record
        self.mos_limits: Dict[str, Tuple[float, float]] = {}
        self.m1_space_um: Optional[float] = None
        self.deck: Dict[str, Dict] = {}
        self.sources: Dict[str, str] = {}
        self.width_prl_authority: dict = {
            "status": "NOT_DECLARED", "rules": {}, "sources": {}}
        # WHAT A DRAWN TYPE IS, out of the technology file that declares it.
        # See `analog_a5_pdk_device_limits.layer_identity` for the defect
        # this closes; `read_pdk` refuses rather than leave it None.
        self.layers: Optional["_lim.LayerIdentity"] = None
        # the tech LEF's ROUTING/CUT table (`tech_lef_layers`), or None
        self.tech_lef: Optional[List[dict]] = None
        self.tech_lef_sha256: Optional[str] = None
        self.core_pg: dict = {"result": "NOT_MEASURED",
                             "reason": "no resolved standard-cell LEF"}
        self.cell_lef_text: Optional[str] = None

    def limits_for(self, model: str) -> Tuple[Optional[float], Optional[float],
                                              Optional[str]]:
        """(lmin_um, wmin_um, file that stated them) or (None, None, None)."""
        rec = self.gencells.get(model)
        lmin = rec.get("lmin") if rec else None
        wmin = rec.get("wmin") if rec else None
        src = rec.get("source") if rec else None
        if model in self.mos_limits:
            # `fet_limits` takes the MINIMUM across every gencell block a
            # model appears in, which is what the PDK actually permits. It is
            # the authority wherever it speaks.
            flmin, fwmin = self.mos_limits[model]
            lmin = flmin if lmin is None else min(lmin, flmin)
            wmin = fwmin if wmin is None else min(wmin, fwmin)
            src = self.sources.get("gencell_tcl", src)
        return lmin, wmin, src


def _parse_width_prl_rules(configuration: str, source: str) -> dict:
    """Read the supported native width/parallel-run spacing predicate.

    This is deliberately not a Ruby evaluator.  The numeric declarations and
    the exact KLayout construction must agree; changed predicates are refused
    and remain under the native DRC authority.
    """
    config = json.loads(configuration).get("drc_rules", {})
    if not isinstance(config, dict):
        raise ValueError("native DRC rules must be an object")
    source = "\n".join(line for line in source.splitlines()
                       if not line.lstrip().startswith("#"))
    lines = source.splitlines()

    def statements(pattern: str) -> list:
        return [match for line in lines
                if (match := re.fullmatch(
                    r"[ \t]*" + pattern + r"[ \t]*(?:#[^\r\n]*)?", line))]

    layers = statements(r"mets_lay\s*=\s*\[([^]]+)\]")
    assignments = r"\s*(?:[+\-*/%&|^]?=|<<)"
    layer_writes = re.findall(
        r"(?m)^[ \t]*mets_lay(?:\s*\[[^\n]*?\])?" + assignments, source)
    if len(layers) != 1 or len(layer_writes) != 1:
        raise ValueError("native metal layer declaration is unsupported")
    metals = [re.fullmatch(r"metal(\d+)_drw", name.strip())
              for name in layers[0][1].split(",")]
    if not metals or any(match is None for match in metals):
        raise ValueError("native metal layer declaration is unsupported")

    result: dict = {}
    for suffix in ("e", "f"):
        stem, key = "mn_" + suffix, "Mn_" + suffix
        required = [
            rf"{stem}_value\s*=\s*drc_rules\['{key}'\]\.to_f",
            rf"{stem}_length\s*=\s*drc_rules\['{key}_cr'\]\.to_f",
        ]
        width = rf"{stem}_width\s*=\s*drc_rules\['{key}_w'\]\.to_f"
        width_forms = (
            (width + r"\s*/\s*2\b",
             rf"{stem}_l1\s*=\s*met_lay\.sized\(-1\s*\*\s*{stem}_width\.um\)\.sized\({stem}_width\.um\)"),
            (width,
             rf"{stem}_l1\s*=\s*met_lay\.sized\(-0\.5\s*\*\s*{stem}_width\.um\)\.sized\(0\.5\s*\*\s*{stem}_width\.um\)"),
        )
        predicate = statements(
            rf"({stem}_l\s*=\s*)?met_lay\.sep\({stem}_l1,\s*{stem}_value\.um,\s*projection_limits\({stem}_length\.um\s*\+\s*0\.001\.um,\s*nil\)\)")
        if (any(len(statements(pattern)) != 1 for pattern in required)
                or len(predicate) != 1
                or not any(all(len(statements(pattern)) == 1 for pattern in form)
                           for form in width_forms)):
            raise ValueError("unsupported native width/parallel predicate: " + key)
        required_writes = any(
            len(re.findall(r"(?m)^[ \t]*" + stem + ending + assignments,
                           source)) != 1
            for ending in ("_value", "_width", "_length", "_l1"))
        result_writes = len(re.findall(
            r"(?m)^[ \t]*" + stem + r"_l" + assignments, source))
        expected_result_writes = 1 if predicate[0][1] is not None else 0
        if required_writes or result_writes != expected_result_writes:
            raise ValueError(
                "native width/parallel predicate was reassigned: " + key)
        values = [config.get(key + ending) for ending in ("", "_w", "_cr")]
        if any(isinstance(value, bool) or not isinstance(value, (int, float))
               or not math.isfinite(value) or value <= 0 for value in values):
            raise ValueError(
                "native width/parallel spacing values are absent or invalid")
        rule = {"source_rule": key, "spacing_um": values[0],
                "width_gt_um": values[1], "parallel_gt_um": values[2]}
        for match in metals:
            result.setdefault(int(match[1]), []).append(dict(rule))
    return result


def _read_width_prl_rules(stage: Stage, drc_source: str) -> dict:
    """Read one co-located public JSON/deck pair with byte identities.

    No pair means the selected PDK declares no supported conditional here.
    A partial, ambiguous, changed, or hash-incoherent pair is a refusal: it
    must not silently collapse to the unconditional spacing floor.
    """
    parts = Path(drc_source).parts
    if "libs.tech" not in parts:
        return {"status": "NOT_DECLARED", "rules": {}, "sources": {}}
    root = Path(*parts[:parts.index("libs.tech") + 1]) / Path(
        "klayout/tech/drc/rule_decks")
    script = (
        "import json;from pathlib import Path;"
        "r=Path(" + repr(str(root)) + ");"
        "a=sorted(r.glob('*tech_default.json'));"
        "b=sorted(r.glob('**/*metaln.drc'));p=a+b;"
        "print(json.dumps({str(x):{'text':x.read_text()}for x in p}))")
    rc, output, error = stage.sh(
        "python3 -c " + shlex.quote(script), timeout=120)
    if rc:
        return {"status": "REFUSED", "rules": {}, "sources": {},
                "detail": "native conditional-spacing sources unreadable: "
                          + (error or output).strip()[:160]}
    if not output.strip():
        return {"status": "NOT_DECLARED", "rules": {}, "sources": {}}
    try:
        files = json.loads(output)
        if not isinstance(files, dict):
            raise ValueError("native conditional-spacing payload is not an object")
        configs = [(path, value) for path, value in files.items()
                   if path.endswith("tech_default.json")]
        decks = [(path, value) for path, value in files.items()
                 if path.endswith("metaln.drc")]
        if not configs and not decks:
            return {"status": "NOT_DECLARED", "rules": {}, "sources": {}}
        if len(configs) != 1 or len(decks) != 1:
            raise ValueError(
                "native conditional spacing requires exactly one JSON and one metaln deck")
        for path, value in configs + decks:
            if not isinstance(value, dict) or not isinstance(value.get("text"), str):
                raise ValueError("native conditional-spacing source payload is malformed")
        rules = _parse_width_prl_rules(configs[0][1]["text"],
                                       decks[0][1]["text"])
        return {"status": "READ", "rules": rules,
                "sources": {path: {"path": path}
                            for path, value in configs + decks}}
    except (ValueError, TypeError, KeyError, json.JSONDecodeError) as exc:
        return {"status": "REFUSED", "rules": {}, "sources": {},
                "detail": str(exc)}


def _maxima_for(facts: "PdkFacts", model: str
                ) -> Tuple[Optional[float], Optional[float], Optional[str]]:
    """(lmax_um, wmax_um, the file that stated them) or (None, None, None).

    The mirror of `PdkFacts.limits_for`. A maximum the PDK does not state is
    ABSENT and nothing is checked against it — never a default."""
    rec = facts.gencells.get(model)
    if not rec:
        return None, None, None
    return rec.get("lmax"), rec.get("wmax"), rec.get("source")


def over_maxima(devs: Sequence[dict], facts: PdkFacts) -> List[dict]:
    """Every device the PDK's own gencell CANNOT DRAW AT THE SIZE ASKED FOR.

    THE DEFECT THIS CLOSES, MEASURED (u_hawaii_adc / ihp-sg13g2, image
    0.3.46).  `forbidden_geometries` above reads the PDK's stated MINIMA and
    refuses a device below them.  The same `_defaults` proc states MAXIMA and
    nobody read them.  A magic gencell asked for a geometry above its maximum
    does not refuse — it CLAMPS and draws.  So `delta_sigma`'s eight large
    MiM capacitors, asked for at l = 34.75 .. 629.08 um against the gencell's
    `lmax 30.0`, were every one of them drawn at l = 30 um: twelve netlist
    capacitors collapsed into TWO drawn cells, the largest device 21x smaller
    than the netlist asks for, DRC clean, the A5 gate PASS, magic
    DEVICE_ONLY — and the per-block LVS answering `mismatch` with no flow
    artefact able to say why.  The witness, from the PDK's own LVS
    cross-reference: 8 device pairs `MatchWithWarning`, every one a
    `cap_cmim`, differing in `l` alone, and the 11 mismatched nets are
    EXACTLY the nets those eight capacitors sit on.

    Returned as records, not raised: the layout is still drawn, because a
    reader repairing this needs the geometry.  The caller makes it BLOCKING
    (`blocking_deviations`), which is the difference between a wrong chip
    that looks right and one that says so."""
    out: List[dict] = []
    for dev in devs:
        lmax, wmax, src = _maxima_for(facts, dev["model"])
        for key, cap in (("l", lmax), ("w", wmax)):
            got = dev["pars"].get(key)
            if got is None or cap is None or got <= cap + 1e-9:
                continue
            out.append({
                "device": dev["name"], "model": dev["model"], "parameter": key,
                "requested_um": got, "pdk_maximum_um": cap, "source": src,
                # q6-a2-cap-osr: the bound is the Magic GENCELL's, which is
                # what this emitter draws through — on ihp-sg13g2 the foundry
                # states no side-length maximum at all (only MIM.g, an area),
                # so "PDK maximum" named the wrong authority.
                "detail": (f"{dev['name']} ({dev['model']}): {key}={got}u is "
                           f"above the Magic gencell maximum {key}max={cap}u "
                           f"({src}). The gencell does not refuse it — it "
                           f"CLAMPS to {cap}u and draws, so the drawn device "
                           f"is not the one this netlist asks for."),
            })
    return out


def read_pdk(stage: Stage, pdk_root: str, family: str,
             gencell_tcl: Optional[str], drc_tech: Optional[str],
             magic_tech: Optional[str] = None,
             tech_lef: Optional[str] = None
             ) -> Tuple[Optional[PdkFacts], str]:
    """Read every PDK fact this emitter needs, or say which file was
    unreadable. Never a default: a limit that cannot be read is ABSENT."""
    def read_source(paths: Sequence[str]) -> Tuple[str, str, str]:
        errors = []
        for path in paths:
            rc, text, err = stage.sh(f"cat {shlex.quote(path)}", timeout=120)
            if rc == 0 and text.strip():
                return path, text, ""
            errors.append(f"{path}: {(err or text).strip()[:160]}")
        return paths[0], "", "; ".join(errors)

    gp_paths = ([gencell_tcl] if gencell_tcl else
                _lim.pdk_file_candidates(pdk_root, family, "gencell"))
    dp_paths = ([drc_tech] if drc_tech else
                _lim.pdk_file_candidates(pdk_root, family, "drc"))
    tp_paths = ([magic_tech] if magic_tech else
                _lim.pdk_file_candidates(pdk_root, family, "magic"))
    gp, gtext, gerr = read_source(gp_paths)
    dp, dtext, derr = read_source(dp_paths)
    tp, ttext, terr = read_source(tp_paths)
    tech_dir = str(Path(gp).parent)

    facts = PdkFacts()
    facts.sources["gencell_tcl"] = gp
    facts.sources["drc_tech"] = dp
    facts.sources["magic_tech"] = tp

    if not gtext:
        return None, (f"ENV_UNAVAILABLE: the PDK gencell definitions are "
                      f"unreadable at {gp} ({gerr[:160]}). "
                      f"Device limits are DERIVED from the PDK; a limit this "
                      f"program cannot read is ABSENT, never a default.")
    facts.mos_limits = _lim.fet_limits(gtext)
    facts.gencells.update(_lim.gencell_defaults(gtext, gp))

    if not dtext:
        return None, (f"ENV_UNAVAILABLE: the PDK DRC deck is unreadable at "
                      f"{dp} ({derr[:160]}). The Metal1 "
                      f"spacing rule is DERIVED from it, never assumed.")
    facts.m1_space_um = _lim.m1_space_um(dtext)
    if facts.m1_space_um is None and ttext:
        # Split Magic PDKs put types/aliases and CIF units in the root
        # technology's includes, outside the selected DRC fragment.
        def tech_source(path: str) -> str:
            if path == tp:
                return ttext
            if path == dp:
                return dtext
            return read_source([path])[1]
        try:
            context = _lim.magic_technology_text(tp, tech_source)
        except (OSError, ValueError) as exc:
            return None, f"ENV_UNAVAILABLE: Magic technology context is unreadable: {exc}"
        facts.m1_space_um = _lim.m1_space_um(dtext, technology_text=context)
    facts.deck = _lim.deck_rules(dtext)
    facts.width_prl_authority = _read_width_prl_rules(stage, dp)
    if facts.width_prl_authority["status"] == "REFUSED":
        return None, ("ENV_UNAVAILABLE: native width/parallel-run spacing "
                      "authority is unusable: "
                      + facts.width_prl_authority.get("detail", "unknown refusal"))
    if facts.width_prl_authority["status"] == "READ":
        facts.deck["metal_width_spacing_um"] = \
            facts.width_prl_authority["rules"]
    if facts.m1_space_um is None:
        return None, (f"ENV_UNAVAILABLE: {dp} states no Metal1 minimum-space "
                      f"rule this program can read. The bulk-tap clearance "
                      f"floor is built on it and is not guessed.")

    # THE LAYER TABLE. Which conductor a gencell delivered a terminal on is
    # a question about what the drawn type IS, and the technology file is
    # the only thing that knows. It is required for the same reason the two
    # files above are: without it this emitter reads a TYPE NAME, and a PDK
    # that spells a capacitor's top plate `mimcapcontact` gets both of that
    # device's terminals painted onto its bottom plate.
    if not ttext:
        return None, (f"ENV_UNAVAILABLE: the PDK technology file is "
                      f"unreadable at {tp} ({terr[:160]}). "
                      f"Which conductor plane each drawn type occupies is "
                      f"DERIVED from it; reading the type's NAME instead is "
                      f"what shorts a capacitor whose plates are not spelled "
                      f"metalN.")
    facts.layers = _lim.layer_identity(ttext, tp)
    # Preserve the technology's raw contact heads.  LayerIdentity deliberately
    # canonicalises aliases for plane reasoning; the .mag writer still needs
    # the declared wiring-contact token (for example Sky130's mcon) so a body
    # tap reaches metal1 through the PDK interface.
    contact_heads = []
    for line in _lim._tech_sections(ttext).get("contact", []):
        toks = line.split()
        if len(toks) >= 3 and toks[0] != "stackable":
            contact_heads.append((toks[0], tuple(toks[1:])))
    facts.layers.contact_heads = contact_heads
    if not facts.layers.plane_of:
        return None, (f"ENV_UNAVAILABLE: {tp} declares no `types` section "
                      f"this program can read, so no drawn type has a plane. "
                      f"A conductor level is DERIVED, never assumed.")

    # Every OTHER gencell file the same technology directory ships — the
    # resistors and capacitors live there, and their `_defaults` procs state
    # their own minima and parameter names. Failing to list the directory is
    # not fatal: the MOS file above already answered, and a model with no
    # gencell entry is refused BY NAME later rather than silently drawn.
    # A selected MOS override is not the whole PDK. Keep its declarations
    # authoritative, while discovering passive generators beside the actual
    # Magic technology as well as beside that override.
    for directory in dict.fromkeys((tech_dir, str(Path(tp).parent))):
        rc, out, _ = stage.sh(f"ls {shlex.quote(directory)}/*.tcl", timeout=120)
        if rc == 0:
            for path in sorted(set(out.split())):
                if path == gp:
                    continue
                rc2, txt, _ = stage.sh(f"cat {shlex.quote(path)}", timeout=120)
                if rc2 == 0 and txt.strip():
                    for model, rec in _lim.gencell_defaults(txt, path).items():
                        facts.gencells.setdefault(model, rec)

    # THE TECH LEF: which routing layers exist, their preferred directions and
    # their DC current density — what the macro's pins are placed and sized
    # by. Resolve the same registry-declared asset LibreLane records in
    # TECH_LEFS. NOT fatal: without it the pins cannot be derived, and the
    # record says so (`pins_basis`) instead of this emitter guessing a layer.
    lp = tech_lef
    if not lp and pdk_root:
        lp = _resolved_tech_lef(stage, pdk_root, family)
    if lp:
        rc, out, _ = stage.sh(f"cat {shlex.quote(lp)}", timeout=120)
        if rc == 0 and tech_lef_layers(out):
            facts.tech_lef = tech_lef_layers(out)
            facts.sources["tech_lef"] = lp
            facts.tech_lef_sha256 = hashlib.sha256(out.encode()).hexdigest()
    cp = (_resolved_tech_lef(stage, pdk_root, family,
                             asset_key="cell_lef_glob") if pdk_root else None)
    if cp:
        rc, text, _ = stage.sh(f"cat {shlex.quote(cp)}", timeout=120)
        if rc == 0 and text:
            import phase3_one_shot_runner as p3
            # Discovery reads the exact Stage bytes through the existing
            # normal-core parser. The snapshot is retained with the layout
            # so a portable A8 check can re-read it without a mounted PDK.
            import pdk_analog_layout_minima as families
            _canonical, entry = families.resolve_family(family)
            prefix = entry.get("metal_prefix")
            if prefix:
                with tempfile.TemporaryDirectory(prefix="a5_core_pg.") as tmp:
                    captured = Path(tmp) / "stdcell.lef"
                    captured.write_text(text, encoding="utf-8")
                    pg = p3._discover_pg_from_lef(str(captured), prefix)
                if pg:
                    power, ground, followpin, width = pg
                    facts.sources["cell_lef"] = cp
                    facts.cell_lef_text = text
                    facts.core_pg = {
                        "result": "MEASURED",
                        "method": "phase3_one_shot_runner._discover_pg_from_lef",
                        "source": cp,
                        "source_sha256": hashlib.sha256(text.encode()).hexdigest(),
                        "metal_prefix": prefix,
                        "power_pin": power, "ground_pin": ground,
                        "followpin_layer": followpin, "rail_width_um": width,
                    }
    return facts, ""


def forbidden_geometries(devs: Sequence[dict], facts: PdkFacts) -> List[str]:
    """I2 — every sub-minimum geometry, named, with the rule and the FILE.

    Runs BEFORE any probe. A width this emitter has never drawn is not in
    here; only a width the PDK itself forbids is."""
    bad: List[str] = []
    for dev in devs:
        lmin, wmin, src = facts.limits_for(dev["model"])
        w, l = dev["pars"].get("w"), dev["pars"].get("l")
        if w is not None and wmin is not None and w < wmin - 1e-9:
            bad.append(f"{dev['name']}: w={w}u is below the PDK minimum "
                       f"wmin={wmin}u for {dev['model']} ({src})")
        if l is not None and lmin is not None and l < lmin - 1e-9:
            bad.append(f"{dev['name']}: l={l}u is below the PDK minimum "
                       f"lmin={lmin}u for {dev['model']} ({src})")
    return bad


# ──────────────────────────────────────────────────────────────────────
# 3. Magic — the tool handle, and the cell geometry it reports back
# ──────────────────────────────────────────────────────────────────────
_METAL_RE = re.compile(r"^m(?:etal)?(\d+)$")
_VIA_RE = re.compile(r"^(?:via|v)(\d+)$")
_SECTION_RE = re.compile(r"^<< (\S+) >>\n(.*?)(?=^<<)", re.S | re.M)
_FIXED_BBOX_RE = re.compile(
    r"string FIXED_BBOX (-?\d+) (-?\d+) (-?\d+) (-?\d+)")
_MAG_NAME_RE = re.compile(r"(?m)^([A-Za-z0-9_.+-]+\.mag)$")


def parse_cell(text: str, layers: Optional["_lim.LayerIdentity"] = None
               ) -> dict:
    """Geometry of one gencell child, in LAMBDA.

    The two coordinate spaces inside a `.mag` — `rect`/`use` following the
    file's own `magscale` header while `rlabel` is always internal units —
    are `magic_gencell_layout_lib`'s LAW #22, measured in the same campaign
    this emitter comes from. They are read THROUGH that library rather than
    re-derived here: a second copy of one measured fact is a second thing to
    keep true."""
    scale = _gl.mag_scale(text)

    sections: Dict[str, List[Tuple[int, int, int, int]]] = {}
    for sm in _SECTION_RE.finditer(text):
        name = sm.group(1)
        if name in ("checkpaint", "labels", "properties"):
            continue          # bookkeeping, not geometry
        # OUTWARD, never toward zero. A `magscale 1 2` gencell puts edges on
        # the HALF lambda, and `int()` pulls both of them toward zero: the
        # low edge rises, the high edge falls, and every rectangle this
        # emitter reads is up to a lambda SMALLER than the one the deck will
        # grade. That is the wrong direction for a number used as an
        # obstacle. MEASURED, after the island placer was already clearing
        # everything it could see: 30 M2.b violations left on one block, all
        # of them at a gap of 0.205 um against a 0.21 um rule — one half
        # lambda, and the placer had computed 0.21 and was satisfied. The
        # same law as `Geo.L`: a minimum is never rounded down, and neither
        # is the size of the thing you have to stay away from.
        sections[name] = [(int(math.floor(r[0])), int(math.floor(r[1])),
                           int(math.ceil(r[2])), int(math.ceil(r[3])))
                          for r in _gl.parse_rects_lambda(sm.group(2), scale)]

    def metal_level_at(x: int, y: int) -> int:
        """The HIGHEST metal the gencell itself already delivers at this
        label, read out of the gencell's own output.

        A terminal either sits on a conductor plane, or on a CONTACT type —
        and in Magic a contact IS its two residues plus the cut, so a
        contact carries the terminal up to the HIGHER of the two planes it
        joins.

        WHICH IS WHICH IS THE **PDK'S** ANSWER, not this file's. `layers` is
        the technology file's own `types`/`contact` table
        (`_lim.layer_identity`), and asking it is the whole repair: reading
        the section NAME instead gave every type this PDK does not spell
        `metalN`/`viaN` no level at all, so a MiM capacitor's top plate —
        delivered on `mimcapcontact`, a contact from the cap plate to metal6
        — read as the metal5 plane its BOTTOM plate occupies. Both terminals
        then landed on one conductor and the capacitor was shorted: 13 of
        them across u_hawaii_adc's two blocks, and the sign-off LVS answered
        `mismatch` with nothing in the flow able to say why. The same table
        answers `via4 metal4 metal5` -> 5, which is what the name-reading
        code already returned, so a PDK that does spell its conductors that
        way is unchanged.

        WITHOUT a table the NAMES are read, exactly as before. That path is
        unreachable from the producer — `read_pdk` refuses ENV_UNAVAILABLE
        when the technology file cannot be read — and exists so that the
        parser stays a pure function of one `.mag`.

        MEASURED, and the reason this takes the HIGHEST rather than the
        lowest: the PDK's own MOS gencell brings drain, source and gate up to
        metal2 through a stack of via1 cuts. Reading the terminal as metal1
        and painting a fresh via1 pad on top of those cuts produced 1096
        `exact_overlap v1/m1` errors — "this layer can't abut or partially
        overlap between subcells" — for connections the gencell had already
        made. Connecting at the top of what is already there makes no via at
        all where none is needed."""
        levels = []
        for name, rects in sections.items():
            if not any(r[0] <= x <= r[2] and r[1] <= y <= r[3]
                       for r in rects):
                continue
            if layers is not None and layers.knows(name):
                lvl = layers.level(name)
                if lvl is not None:
                    levels.append(lvl)
                continue
            mm = _METAL_RE.match(name)
            if mm:
                levels.append(int(mm.group(1)))
            vm = _VIA_RE.match(name)
            if vm:
                levels.append(int(vm.group(1)) + 1)
        return max(levels) if levels else 1

    labels = []
    port_numbers = []
    for match in _gl._RLABEL_RE.finditer(text):
        following = text[match.end():].splitlines()
        port = re.fullmatch(r"\s*port\s+(\d+)(?:\s+.*)?", following[1]) if len(following) > 1 else None
        port_numbers.append(int(port.group(1)) if port else None)
    for lab, port in zip(_gl.parse_rlabels(text), port_numbers):
        lab = dict(lab)
        lab["level"] = metal_level_at(lab["x"], lab["y"])
        if port is not None:
            lab["port"] = port
        labels.append(lab)

    xs, ys = [], []
    for rects in sections.values():
        for r in rects:
            xs += [r[0], r[2]]
            ys += [r[1], r[3]]
    bbox = (min(xs), min(ys), max(xs), max(ys)) if xs else (0, 0, 0, 0)
    fb = _FIXED_BBOX_RE.search(text)
    if fb:
        f = [int(_gl.to_lambda(int(v), scale)) for v in fb.groups()]
        bbox = (min(bbox[0], f[0]), min(bbox[1], f[1]),
                max(bbox[2], f[2]), max(bbox[3], f[3]))
    return {"labels": labels, "bbox": bbox, "sections": sections,
            "layers": layers}


def config_key(dev: dict) -> tuple:
    p = dev["pars"]
    return (dev["model"], p.get("w"), p.get("l"), int(p.get("m", 1) or 1),
            p.get("ng", 1), p.get("nf", 1))


def gencell_call(dev: dict, inst: str, facts: PdkFacts) -> str:
    """`magic::gencell <ns>::<model> <inst> ...`, passing ONLY the parameters
    this gencell declares. The namespace and the parameter list are the PDK's
    own, read from its `_defaults` proc."""
    rec = facts.gencells[dev["model"]]
    accepted = set(rec["params"])
    fingers = {}
    for key in ("ng", "nf"):
        count = dev["pars"].get(key, 1)
        if not math.isfinite(count) or count < 1 or int(count) != count:
            raise Refusal(f"{dev['model']}: invalid {key} finger count {count}")
        if count > 1:
            if key not in accepted:
                raise Refusal(f"{dev['model']}: PDK gencell does not declare {key}")
            fingers[key] = int(count)
    args = []
    for key in ("w", "l"):
        if key in accepted and dev["pars"].get(key) is not None:
            args += [key, _fmt(dev["pars"][key]) + ("u" if fingers else "")]
    if "m" in accepted:
        args += ["m", str(int(dev["pars"].get("m", 1) or 1))]
    if "guard" in accepted:
        args += ["guard", "1"]
    if fingers:
        for key, count in fingers.items():
            args += [key, str(count)]
        if dev.get("join_gates"):
            args += ["conn_gates", "1"]
        converter = f"{rec['namespace']}::{dev['model']}_convert"
        # The PDK owns whether source width is total or per finger.
        return (f"if {{![llength [info procs {converter}]]}} {{error "
                f"{{PDK conversion is absent for declared fingers: {converter}}}}}\n"
                f"magic::gencell {rec['namespace']}::{dev['model']} {inst} "
                f"{{*}}[{converter} [list {' '.join(args)}]]")
    return (f"magic::gencell {rec['namespace']}::{dev['model']} {inst} "
            + " ".join(args))


def _fmt(v: float) -> str:
    return f"{v:g}"


class MagicError(RuntimeError):
    pass


def magic_run(stage: Stage, magicrc: str, script: str, tag: str,
              marker: str, timeout: int = 3600) -> str:
    ok, err = stage.put_text(script, f"{tag}.tcl")
    if not ok:
        raise MagicError(f"cannot stage {tag}.tcl: {err}")
    rc, out, serr = stage.sh(
        f"cd {shlex.quote(stage.path or '.')} && "
        f"magic -dnull -noconsole -rcfile {shlex.quote(magicrc)} {tag}.tcl",
        timeout=timeout)
    blob = (out or "") + (serr or "")
    if marker not in blob:
        raise MagicError(f"magic did not reach {marker} (rc={rc}):\n"
                         f"{blob[-1800:]}")
    return blob


_LAMBDA_RE = re.compile(r"^A5SCALE (\d+) (\d+) (\d+)", re.M)


_USE_CELL_RE = re.compile(r"^use (\S+)\s+(\S+)\s*$", re.M)


def read_scale(blob: str) -> int:
    """Lambda per micron, from Magic's own answer.

    `box values` reports internal units and `tech lambda` reports the
    internal-to-lambda ratio, so the product of the two is the only place
    this program learns its working unit. There is no fallback: a scale this
    program cannot measure is ABSENT."""
    m = _LAMBDA_RE.search(blob)
    if not m:
        raise MagicError("magic did not report its own coordinate scale; "
                         "this emitter does not assume one")
    internal_per_1000um, la, lb = (int(m.group(1)), int(m.group(2)),
                                   int(m.group(3)))
    return (internal_per_1000um * la) // (lb * 1000)


def probe(stage: Stage, magicrc: str, devs: Sequence[dict], facts: PdkFacts,
          tag: str = "a5probe") -> Tuple[int, Dict[tuple, dict]]:
    """Pass 1. Generate every unique device configuration once, save the
    children, and read back their real geometry. Also asks Magic for its own
    lambda-per-micron, so no scale constant lives in this file.

    Returns (lambda_per_um, {config: cell record}). Each record carries the
    placement DELTA — the offset between the box position a gencell is
    invoked at and where the child actually lands — MEASURED from the probe
    block's own transforms rather than assumed."""
    layers = facts.layers
    order: List[tuple] = []
    seen = set()
    for dev in devs:
        k = config_key(dev)
        if k not in seen:
            seen.add(k)
            order.append(k)
    by_key = {config_key(d): d for d in devs}

    # The probe pitch is stated in microns so it does not need the scale the
    # same run is about to measure.
    pitch_um = 400
    lines = ["drc off",
             f"cellname create {tag}", f"load {tag}",
             "box 0um 0um 1000um 1000um",
             'puts "A5SCALE [lindex [box values] 2] [lindex [tech lambda] 0]'
             ' [lindex [tech lambda] 1]"']
    for i, key in enumerate(order):
        x = i * pitch_um
        lines.append(f"box {x}um 0um {x}um 0um")
        lines.append(gencell_call(by_key[key], f"p{i}", facts))
    lines += [f"set cl [cellname list children {tag}]",
              "foreach c $cl { load $c ; save $c.mag }",
              f"load {tag}", f"save {tag}.mag",
              'puts "A5_PROBE_OK"', "quit -noprompt"]
    blob = magic_run(stage, magicrc, "\n".join(lines), tag,
                     "A5_PROBE_OK")
    lam = read_scale(blob)

    host = Path(stage.host_tmp)
    ok, err = stage.get(f"{tag}.mag", host / f"{tag}.mag")
    if not ok:
        raise MagicError(f"the probe block did not come back: {err}")
    ptext = (host / f"{tag}.mag").read_text(errors="replace")
    # The probe block carries its OWN `magscale`, and whether Magic writes
    # one at all depends on the cells inside it — a block of MOS children
    # gets `magscale 1 2` and a block of capacitor children gets none. That
    # is the library's LAW #22 again, and reading the transforms raw made
    # every placement delta twice its true value, which put each device on
    # top of its neighbour.
    by_inst = _gl.parse_use_transforms(ptext)
    inst_cell = {inst: cell for cell, inst in _USE_CELL_RE.findall(ptext)}

    cells: Dict[tuple, dict] = {}
    for i, key in enumerate(order):
        if f"p{i}" not in by_inst or f"p{i}" not in inst_cell:
            raise MagicError(
                f"the PDK gencell for {key[0]} (w={key[1]} l={key[2]} "
                f"m={key[3]}) produced no cell in the probe block")
        tx, ty = by_inst[f"p{i}"]
        name = Path(inst_cell[f"p{i}"]).name
        dst = host / f"{name}.mag"
        ok, err = stage.get(f"{name}.mag", dst)
        if not ok:
            raise MagicError(f"gencell child {name}.mag did not come "
                             f"back: {err}")
        rec = parse_cell(dst.read_text(errors="replace"), layers)
        rec["cell"] = name
        rec["delta"] = (int(tx) - i * pitch_um * lam, int(ty))
        cells[key] = rec
    return lam, cells


# ──────────────────────────────────────────────────────────────────────
# 4. terminals — which drawn label answers to which netlist net
# ──────────────────────────────────────────────────────────────────────
def _base(name: str) -> str:
    """A gencell numbers the labels of a multi-finger device (`D0`, `D1`,
    ...); the finger index is not a terminal."""
    # A repeated multifinger cell numbers each diffusion by finger and copy.
    if re.fullmatch(r"[DS][0-9]+_[0-9]+", name):
        return name[0]
    return re.sub(r"\d+$", "", name)


# The four SPICE MOS terminal letters, in SPICE's own terminal order. This is
# the SPICE/Magic device convention, not a chip, PDK or design fact: a
# subcircuit call `x<name> d g s b <model>` names them in this order and the
# gencell labels them with these letters.
_MOS_LETTERS = ("D", "G", "S", "B")

#: A terminal the gencell numbered — `R1`, `R2`, `C1`, `C2`. It is the
#: gencell saying "this one is in the sequence"; a label WITHOUT a number,
#: where every other label has one, is the terminal outside it. See
#: `terminal_map`.
_ORDINAL_TERMINAL_RE = re.compile(r"\d$")


def _extent(rects: Sequence[Tuple[int, int, int, int]]
            ) -> Tuple[int, int, int, int]:
    """The bounding box of a set of rectangles."""
    return (min(r[0] for r in rects), min(r[1] for r in rects),
            max(r[2] for r in rects), max(r[3] for r in rects))


def body_contact_layers(cell: dict) -> List[str]:
    """Every section of this gencell child that the PDK's OWN layer map
    declares to be a BODY connection, sorted.

    A body connection is a CONTACT — the technology file's `contact` section
    gives it two residues — at least one of whose residues sits on a plane
    that carries no routing level: diffusion, a well, a device plate. That is
    `LayerIdentity.device_electrode_contact`, and it is the technology file's
    answer rather than a name this program recognises. Measured on the three
    open PDKs in the pinned image, straight from each one's own `.tech`, with
    no name pattern anywhere: ihp-sg13g2 selects 20 of 26 declared contact
    types and declines its 6 vias; gf180mcuD 22 of 27; sky130A 24 of 28. The
    families disagree about the borderline cases — gf180mcuD calls its MiM
    contact metal-to-metal and ihp-sg13g2 does not — which is exactly the
    point: each PDK's file answers for itself.

    Empty when the cell carries no layer table, which is `ring_layer_of`'s
    signal to fall back to the geometry-only rule (see there)."""
    layers = cell.get("layers")
    if layers is None:
        return []
    return sorted(ly for ly in cell["sections"]
                  if layers.knows(ly) and layers.device_electrode_contact(ly))


def _ring_by_cell_coverage(cell: dict) -> Optional[str]:
    """The ORIGINAL rule, unchanged, kept for a cell with no layer table.

    It asks one geometric question of every section — does this layer's
    extent cover >= 90% of the CELL bounding box in both axes while filling
    only a fraction of its area? — and it is right about a bare ring and
    wrong about a ring inside a wider well (vibe-ic#2056 item 3). It is
    UNREACHABLE FROM THE PRODUCER, which always has the table (`read_pdk`
    refuses ENV_UNAVAILABLE without it), and exists so that `parse_cell`
    stays a pure function of one `.mag`: the same arrangement `parse_cell`
    already makes for metal levels."""
    bx1, by1, bx2, by2 = cell["bbox"]
    span_x, span_y = bx2 - bx1, by2 - by1
    if span_x <= 0 or span_y <= 0:
        return None
    best = None
    for layer, rects in cell["sections"].items():
        if len(rects) < 3:
            continue
        xs = [v for r in rects for v in (r[0], r[2])]
        ys = [v for r in rects for v in (r[1], r[3])]
        cover_x = (max(xs) - min(xs)) / span_x
        cover_y = (max(ys) - min(ys)) / span_y
        if cover_x >= 0.9 and cover_y >= 0.9:
            area = sum((r[2] - r[0]) * (r[3] - r[1]) for r in rects)
            if area < 0.5 * span_x * span_y and (best is None
                                                 or area < best[1]):
                best = (layer, area)
    return best[0] if best else None


def ring_layer_of(cell: dict) -> Optional[str]:
    """The layer the device's guard ring is drawn on, or None.

    TWO QUESTIONS, AND ONLY ONE OF THEM IS GEOMETRY.

      1. WHICH LAYERS COULD BE A RING — the PDK's answer, through
         `body_contact_layers`: a ring is a body connection, so it is drawn
         on a contact type whose residues reach a non-routing plane.
      2. WHICH OF THOSE IS THE RING — geometry, asked only of that short
         list, and a different question from the one below: a ring is drawn
         as several BARS (>= 3 rectangles) that fill only a fraction of their
         own extent, and it ENCLOSES the cell's other body contacts, because
         that is what a guard ring is for.

    THE DEFECT THIS REPLACES, measured (vibe-ic#2129, the ROOT of #2056
    item 3). The old rule is `_ring_by_cell_coverage` above: it asked one
    geometric question of every section — does this layer cover >= 90% of the
    CELL bounding box in both axes? — and on this PDK's own gencell children
    the answer is no for the ring and yes for nothing, because the WELL
    rectangle the ring sits in is WIDER than the ring. It returned None on
    34 of 34 children across u_hawaii_adc's two analog blocks (8 in `ldo`,
    26 in `delta_sigma`; ihp-sg13g2, image sha256:1463dac58116, lambda
    100/um), so `build_plan`'s bulk-tap block never entered on ANY device and
    `choose_tap`, the tap-clearance floor and `bulk_tap_row_separation_lambda`
    were unreachable code on real silicon.

    The ring's coverage of the CELL was never the property that identifies
    it; the numbers say so. On `sg13_lv_nmos w=2 l=0.5` the substrate ring
    covers 0.730 x 0.815 of the cell — under the old 0.9 in both axes — while
    it covers 1.000 x 1.000 of the drain, source and gate contacts it
    encloses. ENCLOSURE OF THE OTHER BODY CONTACTS is the property, and it is
    scale-free: the well can be as wide as it likes.

    NOT A LABEL. The attempt refused at 8353c69a2 anchored the ring on the
    layer the bulk LABEL sits on; it ran the search and added 240 bulk-tap
    shortfalls the sign-off deck then contradicted, because a label is a name
    the gencell chose and not a statement about what the geometry IS. Nothing
    here reads a label. Measured through the general A1..A9 flow with this
    resolver in place: 560 rules graded, 0 violations, on BOTH blocks.

    NO PDK IS NAMED. Every input is either the technology file's own
    types/contact table or the gencell's own rectangles.

    Returns None when the child carries no such frame. A device with no body
    connection at all — this PDK's MiM capacitor draws one body contact as
    one solid rectangle — is a legitimate None, and `build_plan` records the
    difference between "no ring" and "not searched" rather than reporting
    either as silence."""
    cands = body_contact_layers(cell)
    if not cands:
        # No table (or a table that declares none of these types): the cell
        # is not a PDK gencell child this program probed, and the old
        # geometry-only rule is the only honest answer available.
        return _ring_by_cell_coverage(cell)
    frames: List[Tuple[str, int]] = []
    for layer in cands:
        rects = cell["sections"].get(layer) or []
        if len(rects) < 3:
            continue                       # a ring is drawn as bars
        ex = _extent(rects)
        span = (ex[2] - ex[0]) * (ex[3] - ex[1])
        if span <= 0:
            continue
        area = sum((r[2] - r[0]) * (r[3] - r[1]) for r in rects)
        if area >= 0.5 * span:
            continue                       # a frame is hollow, not a plate
        others = [_extent(cell["sections"][o]) for o in cands
                  if o != layer and cell["sections"].get(o)]
        if not all(ex[0] <= o[0] and ex[1] <= o[1]
                   and ex[2] >= o[2] and ex[3] >= o[3] for o in others):
            continue                       # it does not enclose them
        frames.append((layer, area))
    if not frames:
        return None
    # Two frames can only both enclose each other with identical extents;
    # take the smaller-area one so the answer is a function of the bytes.
    return min(frames, key=lambda t: (t[1], t[0]))[0]


def terminal_map(dev: dict, cell: dict
                 ) -> Tuple[Dict[str, List[dict]], Optional[str], List[str]]:
    """({net: [labels]}, ring layer, unmapped netlist terminals).

    Two conventions, and both are read rather than assumed:

      * a device the PDK CLASSIFIES as a mosfet has its four terminals named
        by the SPICE MOS letters, matched by letter;
      * every other device's gencell emits its ports in the netlist's own
        terminal order, with the guard-ring terminal last — which is what the
        PDK's resistor and capacitor gencells were measured to do.

    WHICH LABEL IS THE TRAILING ONE, and the defect that rule had. It was
    found by asking `ring_layer_of` which layer the guard ring is on and
    taking the label sitting there. On this PDK's own gencell children that
    answer is NONE — the ring is inside a WELL rectangle wider than itself,
    so the ring fails the "encloses the cell" test it is judged by — and with
    no trailing label the netlist's terminals were zipped against the labels
    in the order the `.mag` happens to list them. The PDK's resistor lists
    them B, R1, R2 while SPICE calls it R1, R2, B, so every resistor's
    SUBSTRATE TAP was wired to a signal net and its two body terminals were
    each one position out.

    MEASURED on u_hawaii_adc (ihp-sg13g2, image 0.3.46). `xr1 vout vfb vss`
    mapped B->vout, R1->vfb, R2->vss, and `xr_bias vin nbias vss` mapped
    B->vin: the substrate is ONE node, so vin, vout, vfb and vss extracted
    as a single net carrying 20 device terminals — exactly |vin|+|vout|+|vss|
    of the source netlist — with a block-spanning substrate polygon on it.
    `ldo` extracted 6 nets and 10 devices for a netlist of 9 and 11, and the
    per-block LVS answered `mismatch`.

    So the trailing terminal is identified from the LABELS THEMSELVES, which
    is where the gencell already says it: a device whose terminals are named
    with an ORDINAL (`R1`, `R2`, `C1`, `C2`) and which has exactly ONE label
    without one has named that odd label as the terminal outside the
    sequence, and SPICE puts it last. A gencell whose labels are all ordinal
    (the capacitor's `C1`/`C2`) has no such label and is unchanged; a device
    whose ring `ring_layer_of` DOES find is unchanged; a mosfet never reaches
    here. After it: `ldo` extracts 9 nets and 11 devices and the LVS says
    `match`; `delta_sigma` goes 119 nets -> 122 for a netlist of 122, with
    294 devices on both sides and no merged net left.
    """
    ring = ring_layer_of(cell)
    labels = cell["labels"]
    nets = dev["nets"]
    out: Dict[str, List[dict]] = {}
    unmapped: List[str] = []

    if dev.get("class") == "mosfet" and len(nets) >= 4:
        for letter, net in zip(_MOS_LETTERS, nets):
            hits = [l for l in labels if _base(l["name"]) == letter]
            if hits:
                out.setdefault(net, []).extend(hits)
            else:
                unmapped.append(f"{letter}->{net}")
        return out, ring, unmapped

    if dev.get("class") == "diode":
        ports = {l.get("port") for l in labels}
        if len(labels) != len(nets) or ports != set(range(1, len(nets) + 1)):
            return out, ring, [f"?->{net}" for net in nets]
        for lab in labels:
            out.setdefault(nets[lab["port"] - 1], []).append(lab)
        return out, ring, unmapped

    ring_labels = [l for l in labels if ring and l["layer"] == ring]
    if not ring_labels:
        odd = [l for l in labels if not _ORDINAL_TERMINAL_RE.search(l["name"])]
        if len(odd) == 1 and len(labels) == len(nets) > 1:
            ring_labels = odd
    rest = [l for l in labels if l not in ring_labels]
    order = list(nets)
    if ring_labels and len(order) == len(rest) + 1:
        out.setdefault(order[-1], []).extend(ring_labels)
        order = order[:-1]
    for net, lab in zip(order, rest):
        out.setdefault(net, []).append(lab)
    for net in order[len(rest):]:
        unmapped.append(f"?->{net}")
    return out, ring, unmapped


def body_tap_contact_layer(layers) -> Optional[str]:
    """Return the PDK contact that joins local interconnect to metal1.

    Sky130 guard-ring labels are on ``psubdiffcont``/``nsubdiffcont``.
    Those device-contact types are not the metal1 routing plane: the gencell
    already supplies the local-interconnect residue, and the route needs the
    technology's own local-interconnect-to-metal1 contact before the normal
    via1 stack can leave the ring.  Derive that contact from the loaded tech
    table; never name ``mcon`` or another PDK alias here.
    """
    if layers is None:
        return None
    for contact, residues in layers.connects.items():
        planes = {layers.plane_of.get(r) for r in residues}
        if "locali" in planes and "metal1" in planes:
            return contact
    return None


def body_tap_metal_contact_layer(layers) -> Optional[str]:
    """Return the raw Magic contact that joins the tap's local residue to M1.

    ``LayerIdentity`` canonicalises Magic type aliases (Sky130 calls the
    locali plane ``viali``), but a wiring ``contact`` is a separate tile
    declared by the tech file.  Keep that declaration's head token so the
    emitted .mag contains the actual M1 contact rather than merely another
    locali tile.
    """
    if layers is None:
        return None
    for head, residues in getattr(layers, "contact_heads", ()):
        planes = {layers.plane_of.get(layers.canon.get(r, r))
                  for r in residues}
        if "locali" in planes and "metal1" in planes:
            return head
    return None


def body_tap_local_layer(layers) -> Optional[str]:
    """Return the local-interconnect residue required under the tap."""
    if layers is None:
        return None
    for contact, residues in layers.connects.items():
        planes = {layers.plane_of.get(r) for r in residues}
        if "locali" in planes and "metal1" in planes:
            return next((r for r in residues
                         if layers.plane_of.get(r) == "locali"), None)
    return None


def body_tap_direct_m1_layer(layers, ring_layer) -> Optional[str]:
    """Return a body-ring contact that already reaches Metal1.

    Some Magic technologies put the body contact directly between a device
    electrode (for example, diffusion) and ``metal1``.  Such a gencell needs
    no separate local-interconnect-to-M1 bridge.  This answer is derived from
    the loaded technology's canonical contact table and the ring layer found
    in the child cell; no contact or PDK alias is named here.
    """
    if layers is None or not ring_layer:
        return None
    ring = layers.canon.get(ring_layer, ring_layer)
    residues = layers.connects.get(ring)
    if not residues:
        return None
    ring_plane = layers.plane_of.get(ring)
    planes = {layers.plane_of.get(layers.canon.get(r, r))
              for r in residues}
    if (ring_plane and not _lim._PLANE_LEVEL_RE.match(ring_plane)
            and "metal1" in planes):
        return ring
    return None


# ──────────────────────────────────────────────────────────────────────
# 5. the bulk tap — I3, the search that must cover the whole structure
# ──────────────────────────────────────────────────────────────────────
def choose_tap(ring_rects: Sequence[Tuple[int, int, int, int]],
               others: Sequence[Tuple[int, int, int, int]],
               forbidden_rows: Sequence[Tuple[int, int]],
               pad_half: int) -> Optional[Tuple[int, int, int, bool]]:
    """(x, y, centre-to-centre clearance, row_constraint_met) — where on the
    guard ring to put the bulk tap.

    THE ROUND-20 DEFECT, and why this looks the way it does. The generator
    that failed searched in ONE direction — up from the bulk label — and on a
    narrow device that label sits at the BOTTOM of the ring leg, so two
    thirds of the leg was never examined. It then stepped in a 25-lambda
    stride anchored on that same label, and missed the one legal band by ONE
    lambda. Both are quantisation, not rules.

    So every bar of the ring is a candidate structure, the scan walks its
    full extent on the PDK's own grid (one lambda), and the position taken is
    the one of MAXIMUM clearance — never the first that clears a threshold,
    because a first-hit search cannot report how much room the structure
    actually had.

    `forbidden_rows` are the height bands the device's other terminals will
    escape through. A tap that lands inside one is legal against the tap
    clearance floor and still unroutable, so the scan prefers a position
    outside them; when the ring offers none it takes the best position
    anyway and says so, rather than refusing a device the PDK permits.

    The clearance returned is CENTRE-TO-CENTRE, which is what the limits
    program's floor (`m1_space + tap_pad_half + terminal_pad_half`) measures.
    """
    def scan(respect_rows: bool) -> Optional[Tuple[int, int, int]]:
        best: Optional[Tuple[int, int, int]] = None
        for (rx1, ry1, rx2, ry2) in ring_rects:
            vertical = (ry2 - ry1) >= (rx2 - rx1)
            cx, cy = (rx1 + rx2) // 2, (ry1 + ry2) // 2
            lo, hi = (ry1, ry2) if vertical else (rx1, rx2)
            # the pad must sit ON the bar, so its centre stays a pad-half in
            lo, hi = lo + pad_half, hi - pad_half
            if lo > hi:
                continue
            for pos in range(lo, hi + 1):
                x, y = (cx, pos) if vertical else (pos, cy)
                if respect_rows and any(r0 <= y <= r1
                                        for r0, r1 in forbidden_rows):
                    continue
                pad = (x - pad_half, y - pad_half, x + pad_half, y + pad_half)
                clear = min((box_separation(pad, o) + 2 * pad_half
                             for o in others), default=10 ** 9)
                if best is None or clear > best[2]:
                    best = (x, y, clear)
        return best

    hit = scan(True)
    if hit is not None:
        return hit[0], hit[1], hit[2], True
    hit = scan(False)
    if hit is None:
        return None
    return hit[0], hit[1], hit[2], False


def box_separation(a: Tuple[int, int, int, int],
                   b: Tuple[int, int, int, int]) -> int:
    """Separation between two rectangles, 0 when they touch or overlap.

    `max(dx, dy)` is deliberately CONSERVATIVE: it never exceeds the true
    corner-to-corner distance, so a clearance this program reports as short
    is never long in the deck. Reporting more shortfalls than the deck will
    is the safe direction for a producer that does not grade."""
    dx = max(b[0] - a[2], a[0] - b[2], 0)
    dy = max(b[1] - a[3], a[1] - b[3], 0)
    return max(dx, dy)


# ──────────────────────────────────────────────────────────────────────
# 5b. the routing geometry — every number the deck states, in lambda
# ──────────────────────────────────────────────────────────────────────
def _rail_half(geo, level):
    return max(getattr(geo, "rail_wire", 0) // 2, geo.wire[level] // 2, 1)


def _row_rail_centres(nets, y, pitch, geo):
    """Rail centres from the row's first track, and the height a wide rail added."""
    centres, extra = {}, 0
    for index, net in enumerate(nets):
        profile = _net_geo(geo, net)
        grow = (max(0, _rail_half(profile, 2) - max(profile.wire[2] // 2, 1))
                if getattr(profile, "rail_wire", 0) else 0)
        reach = (profile.spacing_reach("metal2") - profile.metal_space("metal2")
                 if grow else 0)
        centres[net] = y + pitch * (index + 1) + extra + grow + reach
        extra += 2 * (grow + reach)
    return centres, extra


def _net_geo(geo, net):
    return getattr(geo, "intent_profiles", {}).get(net, geo)


class Geo:
    """Resolve PDK routing rules to lambda; wire/pad style stays explicit.
    Preserve the existing Metal1-spacing fallback when a rule is unstated.
    """

    def __init__(self, rules: dict, m1_space_um: float, lam: int,
                 wire_w_um: float, pad_half_um: float) -> None:
        self.lam = lam
        self.rules = rules
        self._fallback_space = m1_space_um

        def L(um: float) -> int:
            """A deck MINIMUM in lambda, always rounded UP.

            MEASURED: `round()` here turns the deck's 0.045 um via surround
            into 4 lambda on a 100-lambda/um grid — Python rounds 4.5 to the
            even 4 — and 4 lambda is 0.04 um, which is under the rule. That
            single half-lambda produced 1436 `metal overlap of via` errors on
            an 11-device block. A minimum is never rounded down."""
            return max(1, int(math.ceil(um * lam - 1e-9)))

        self.space = {n: L(v) for n, v in rules["metal_space_um"].items()}
        self.default_space = L(m1_space_um)
        self.wire = {}
        for n in (1, 2, 3, 4, 5, 6, 7):
            need = rules["metal_width_um"].get(n, 0.0)
            self.wire[n] = max(L(wire_w_um), L(need) if need else 1)
        self.via_pad = {}
        self.patch = {}
        self.short_half: Dict[int, int] = {}
        self.long_half: Dict[int, int] = {}
        self.enc_half: Dict[int, int] = {}
        self.via_pad_min: Dict[int, int] = {}
        self.area_lam2: Dict[int, int] = {}
        for k in range(1, 8):
            side = max(2 * pad_half_um, rules["via_width_um"].get(k, 0.0))
            half = max(1, int(round(side * lam / 2)))
            self.via_pad[k] = half
            enc = max(rules["via_surround_um"].get((k, k), 0.0),
                      rules["via_surround_um"].get((k, k + 1), 0.0))
            enc_dir = max(rules.get("via_surround_dir_um", {}).get((k, k), 0.0),
                          rules.get("via_surround_dir_um", {}).get((k, k + 1),
                                                                   0.0))
            area = max(rules["metal_area_um2"].get(k, 0.0),
                       rules["metal_area_um2"].get(k + 1, 0.0))
            # A via island must clear the cut by the surround the deck
            # demands AND be large enough for the minimum-area rule, because
            # an island connected to nothing else is its own area region.
            #
            # THE TWO SURROUNDS ARE NOT ONE. This PDK states an ALL-AROUND
            # surround of 0.005 um and a DIRECTIONAL one of 0.045 um, and
            # `deck_rules` now hands them over separately. Applying the
            # directional distance on every side is not caution: it is a
            # different rule, nine times the stated all-around one, and it
            # is what made every island a 0.4 um square. MEASURED on
            # ihp-sg13g2: the square is wider than the 0.16 um terminal
            # metal a device gencell offers, so it overhangs into the
            # 0.185 um gap the gencell leaves above that terminal, and the
            # sign-off deck answers M1.b / M2.b / V1.b — 2242 of them across
            # two blocks, every one of them this island's own edge.
            #
            # So the island is ANISOTROPIC by construction: the all-around
            # surround on the SHORT axis, the directional one on the LONG
            # axis, and the minimum area met by lengthening the long axis
            # rather than by growing both. Which axis is long is decided per
            # site, by where the neighbouring geometry leaves room.
            # At least ONE lambda of metal past the cut on every side even
            # where the deck states no all-around surround at all: a metal
            # island exactly the size of the cut it covers is a drawing this
            # generator will not make, and saying so here is cheaper than a
            # rule nobody wrote down. It is the generator's choice, like the
            # wire width, and it is recorded with the rest of them.
            short = half + max(L(enc) if enc else 0, 1)
            long_by_enc = half + (L(enc_dir) if enc_dir else 0)
            # one lambda of margin on the area island: the rule is an
            # inequality on a quantised grid, and a patch drawn at exactly
            # the minimum has nowhere to lose a half-lambda
            long_by_area = (int(math.ceil(area * lam * lam
                                          / (4.0 * short))) + 1
                            if area else 0)
            self.short_half[k] = short
            self.long_half[k] = max(long_by_enc, long_by_area, short)
            self.enc_half[k] = max(long_by_enc, short)
            # The painted via is the GENERATOR's size; the deck's own via
            # width is the FLOOR. Where the preferred pad leaves no legal
            # island, the floor is what the deck actually asks for, and
            # falling back to it is reading the deck rather than overruling
            # it. Recorded per site in the provenance when it is used.
            floor = max(1, int(math.ceil(
                rules["via_width_um"].get(k, 0.0) * lam / 2 - 1e-9))) \
                if rules["via_width_um"].get(k) else half
            self.via_pad_min[k] = min(half, floor)
            self.area_lam2[k] = int(round(
                rules["metal_area_um2"].get(k, 0.0) * lam * lam))
            # `patch` stays the widest half this generator can paint at a
            # via, because `pitch()` sizes its corridors from it.
            self.patch[k] = self.long_half[k]

    @property
    def intent_strict(self) -> bool:
        return getattr(self, "_intent_strict", False)

    @intent_strict.setter
    def intent_strict(self, enabled: bool) -> None:
        self._intent_strict = enabled
        if enabled:
            for level, width_um in self.rules["via_width_um"].items():
                floor = max(1, int(math.ceil(width_um * self.lam / 2)))
                increase = max(0, floor - self.via_pad[level])
                self.via_pad[level] += increase
                self.via_pad_min[level] = max(self.via_pad_min[level], floor)
                for sizes in (self.short_half, self.long_half, self.enc_half, self.patch):
                    sizes[level] += increase

    def for_net(self, net: str) -> "Geo":
        return getattr(self, "intent_profiles", {}).get(net, self)

    def metal_space(self, layer: str, box=None, other=None) -> int:
        m = _METAL_RE.match(layer) or _VIA_RE.match(layer)
        if m:
            n = int(m.group(1))
            if _VIA_RE.match(layer) and not _METAL_RE.match(layer):
                return self.rules_via_space(n)
            distance = self.space.get(n, self.default_space)
            if box is not None and other is not None:
                width = max(min(box[2] - box[0], box[3] - box[1]),
                            min(other[2] - other[0], other[3] - other[1])) / self.lam
                parallel = max(0, min(box[2], other[2]) - max(box[0], other[0]),
                               min(box[3], other[3]) - max(box[1], other[1])) / self.lam
                for rule in self.rules.get("metal_width_spacing_um", {}).get(n, []):
                    if (width > rule["width_gt_um"]
                            and parallel > rule["parallel_gt_um"]):
                        distance = max(
                            distance,
                            int(math.ceil(rule["spacing_um"] * self.lam - 1e-9)))
            return distance
        return self.default_space

    def spacing_reach(self, layer: str) -> int:
        """Largest source-declared spacing that may apply on this layer."""
        match = _METAL_RE.match(layer)
        rules = (self.rules.get("metal_width_spacing_um", {}).get(
            int(match.group(1)), []) if match else [])
        return max([self.metal_space(layer)] + [
            int(math.ceil(rule["spacing_um"] * self.lam - 1e-9))
            for rule in rules])

    def rules_via_space(self, k: int) -> int:
        um = self.rules["via_space_um"].get(k)
        if um and getattr(self, "intent_strict", False):
            return max(1, int(math.ceil(um * self.lam)))
        return (max(1, int(round(um * self.lam))) if um
                else self.default_space)

    def pitch(self) -> int:
        """Return the low-metal routing pitch; high-plane escapes size separately."""
        # Device access uses metal1/2/3 and the cross-row trunks metal4.
        # Unused thick top-metal widths must not set every local corridor's
        # pitch. Pin stripes retain their separately measured width/spacing.
        routed = (1, 2, 3, 4)
        widest = max([self.wire[k] for k in routed]
                     + [2 * self.patch[k] for k in routed])
        return widest + max([self.space.get(k, self.default_space) for k in routed]
                            + [self.default_space])


# ──────────────────────────────────────────────────────────────────────
# 6. the plan — placement, straps, escape lanes, rails
# ──────────────────────────────────────────────────────────────────────
# All coordinates below are in LAMBDA, the unit Magic's own `box`/`paint`
# commands take, and the scale that turns microns into it was measured from
# Magic in the probe pass.
class Plan:
    """Collect drawn shapes, local row rails, shared trunks and deviations.

    Native signoff adjudicates the recorded clearance predictions.
    """

    def __init__(self) -> None:
        self.shapes: List[dict] = []      # {net, layer, box}
        self.sites: Optional["Sites"] = None
        self.tcl: List[str] = []
        self.deviations: List[dict] = []
        self.ports: List[Tuple[str, int, int]] = []
        self.port_nets: List[str] = []
        # the declared ports as PINS: one record per port, with the
        # rectangle its label covers (see `_draw_pins`)
        self.pins: List[dict] = []
        # `floating_metal_patches` census, and each patch's own device
        self.island_patches: dict = {}
        self.patch_of: Dict[Tuple[str, tuple], str] = {}
        self.row_base = 0
        self.access_necks: List[dict] = []
        # the gencells' OWN geometry, placed. The emitter does not draw it
        # and cannot change it, but its routing runs beside it, and a
        # clearance record that cannot see the thing the routing is closest
        # to is not a record.
        self.device_shapes: List[dict] = []
        # ── the bulk-tap check's own denominator (vibe-ic#2056 item 3) ────
        # An empty `deviations` list is read as "the bulk-tap clearance floor
        # was met". On this PDK it means the floor was NEVER EVALUATED:
        # `ring_layer_of` answers None on every one of its gencell children,
        # because the ring sits inside a WELL rectangle wider than itself and
        # so fails the "encloses the cell" test it is judged by — so
        # `choose_tap`, `bulk_tap_clearance_lambda` and
        # `bulk_tap_row_separation_lambda` never run on a real device. That
        # was MEASURED and reported (lanes czadc28/czadc29, u_hawaii_adc,
        # ihp-sg13g2) and the correction was measured NOT to buy a verdict
        # (v1.17.93: a label-anchored ring runs the search and adds 240 bulk-
        # tap shortfalls the sign-off deck then contradicts). What is left is
        # the SILENCE, and that is what these three fields end: a run in
        # which the check examined nothing says so, in the repo's own
        # zero-denominator shape, instead of publishing an empty shortfall
        # list that reads as cleanliness.
        self.bulk_tap_considered = 0
        self.bulk_tap_examined = 0
        self.bulk_tap_unexamined: List[dict] = []
        # MEMBERSHIP, added with the resolver that made the search run at
        # all (vibe-ic#2129). A count says how many; only a NAME lets a
        # reader check that every shortfall the record publishes came from a
        # device the search actually entered. Without it "177 shortfalls"
        # and "177 shortfalls of a search that never ran" are the same line.
        self.bulk_tap_searched: List[str] = []          # device names
        self.bulk_tap_ring_layer: Dict[str, str] = {}   # device -> layer

    def paint(self, net: str, layer: str, x1: int, y1: int, x2: int, y2: int
              ) -> None:
        x1, x2 = min(x1, x2), max(x1, x2)
        y1, y2 = min(y1, y2), max(y1, y2)
        row = {"net": net, "layer": layer, "box": (x1, y1, x2, y2)}
        self.shapes.append(row)
        if self.sites is not None:
            self.sites.add(row)
        self.tcl.append(f"box {x1} {y1} {x2} {y2}")
        self.tcl.append(f"paint {layer}")

    def deviate(self, dev: dict, quantity: str, required, achieved,
                detail: str = "") -> None:
        """I4 — a shortfall is a STRUCTURED record, never prose and never a
        verdict. The floor is this emitter's prediction; the adjudicator
        named here is the one that actually grades the geometry."""
        rec = {
            "device": dev.get("name"), "model": dev.get("model"),
            "w": dev.get("pars", {}).get("w"),
            "l": dev.get("pars", {}).get("l"),
            "quantity": quantity, "required": required, "achieved": achieved,
            "shortfall": (round(required - achieved, 6)
                          if isinstance(required, (int, float))
                          and isinstance(achieved, (int, float)) else None),
            "adjudicator": ADJUDICATOR,
        }
        if detail:
            rec["detail"] = detail
        self.deviations.append(rec)


_CONTACT_SECTION = re.compile(r"cont|c$")


def carried_planes(section: str,
                   layers: Optional["_lim.LayerIdentity"] = None
                   ) -> List[str]:
    """Which CONDUCTOR planes a gencell section's tiles actually occupy.

    In Magic a contact type IS its two conductors plus the cut, so the metal
    a contact carries is NOT in the metal section — the tiles there stop at
    the contact's edge, and the GDS the sign-off deck grades has metal
    everywhere the contact is. A reader that takes `<< metal2 >>` at face
    value is blind to every metal2 rectangle a via1 tile generates.
    `magic_gencell_layout_lib.implicit_metal_sections` measured the same law
    for metal1 (a `psubdiffcont` neighbour a metal1-only reader could not
    see, and 30 notch violations from not seeing it); this is that law
    applied to every level, from the section NAME, so no PDK layer is
    named here.

    MEASURED on delta_sigma, with the island placer already clearing every
    metal2 rectangle it could see: 80 M2.b violations left, all of them
    against device metal2 that exists only in the GDS a via1 tile writes.
    """
    if layers is not None and layers.knows(section):
        # THE PDK'S OWN ANSWER. A contact carries the planes of BOTH its
        # residues; a plain type carries its own. The heuristics below
        # reproduce this for a PDK that spells its conductors `metalN` /
        # `viaN` and get it WRONG for one that does not: on ihp-sg13g2 the
        # `mimcapcontact` a MiM capacitor's top plate is drawn on ends in
        # `cont`, so the guess below registered a metal6 plate as metal1
        # geometry — 960x960 lambda of conductor in the wrong place, and
        # the island placer could not see the plate it had to clear.
        return [section] + [p for p in layers.conductor_planes(section)
                            if p != section]
    out = [section]
    vm = _VIA_RE.match(section)
    if vm and not _METAL_RE.match(section):
        k = int(vm.group(1))
        out += [f"metal{k}", f"metal{k + 1}"]
    elif not _METAL_RE.match(section) and _CONTACT_SECTION.search(section):
        out.append("metal1")
    return out


def device_planes(cell: dict) -> Dict[str, List[Tuple[int, ...]]]:
    """The gencell's geometry as the DECK will see it: one entry per
    conductor plane, with every contact's implied metal folded in."""
    planes: Dict[str, List[Tuple[int, ...]]] = {}
    for section, rects in cell["sections"].items():
        for layer in carried_planes(section, cell.get("layers")):
            if not (_METAL_RE.match(layer) or _VIA_RE.match(layer)):
                continue
            planes.setdefault(layer, []).extend(rects)
    return planes


def own_metal_spacing_shortfalls(cell: dict, geo: "Geo") -> int:
    """Pairs of separate same-layer metal polygons a gencell drew closer than
    the deck's spacing. Polygons, not rectangles: Magic writes one polygon as
    many abutting tiles."""
    polygon = cell_components(cell)
    pairs = set()
    for layer, rects in device_planes(cell).items():
        if not _METAL_RE.match(layer):
            continue
        for i, a in enumerate(rects):
            for j, b in enumerate(rects[:i]):
                first, second = polygon[(layer, i)][1], polygon[(layer, j)][1]
                if first == second:
                    continue
                dx = max(a[0] - b[2], b[0] - a[2], 0)
                dy = max(a[1] - b[3], b[1] - a[3], 0)
                if dx * dx + dy * dy < geo.metal_space(layer, a, b) ** 2:
                    pairs.add((layer, min(first, second), max(first, second)))
    return len(pairs)


def join_gates_that_need_it(stage: Stage, magicrc: str, devs: Sequence[dict],
                            cells: Dict[tuple, dict], facts: PdkFacts,
                            geo: "Geo") -> List[dict]:
    """Draw a multi-finger device with its gates joined only where its own
    gate contacts break the deck and the joined drawing has fewer shortfalls.

    The gencell decides per configuration which metal joins the gates, and on
    that metal the join can itself be too close to the source and drain, so
    the two drawings are measured instead of assuming one is better."""
    candidates: Dict[tuple, dict] = {}
    for dev in devs:
        key = config_key(dev)
        fingered = dev["pars"].get("ng", 1) > 1 or dev["pars"].get("nf", 1) > 1
        if (fingered and key not in candidates
                and "conn_gates" in facts.gencells[dev["model"]]["params"]
                and own_metal_spacing_shortfalls(cells[key], geo)):
            candidates[key] = {**dev, "join_gates": True}
    if not candidates:
        return []
    _, joined = probe(stage, magicrc, list(candidates.values()), facts,
                      tag="a5probe_join")
    decisions = []
    for key, dev in candidates.items():
        separate = own_metal_spacing_shortfalls(cells[key], geo)
        together = own_metal_spacing_shortfalls(joined[key], geo)
        decisions.append({"model": dev["model"], "w": dev["pars"].get("w"),
                          "l": dev["pars"].get("l"),
                          "fingers": max(dev["pars"].get("ng", 1), dev["pars"].get("nf", 1)),
                          "shortfalls_separate": separate,
                          "shortfalls_joined": together,
                          "joined": together < separate})
        if together < separate:
            cells[key] = joined[key]
            for other in devs:
                if config_key(other) == key:
                    other["join_gates"] = True
    return decisions


def resistor_folds(devs: Sequence[dict], cells: Dict[tuple, dict], lam: int,
                   facts: PdkFacts) -> Tuple[List[dict], List[dict]]:
    """Fold every resistor whose drawn cell is taller than the tallest other
    device of the block into near-equal series segments no taller than it.

    The row placer stacks rows by their tallest member, so one straight
    resistor longer than everything else sets a row height on its own (a
    1758 um bias resistor drew a 2097 um tall block). The segments are the same
    PDK device at the same width; their lengths sum to the netlist length on
    the gencell's half-length grid, and the PDK's own LVS combines series
    resistors back into the one netlist device. Returns (devices, folds)."""
    others = [cells[config_key(d)]["bbox"] for d in devs
              if d.get("class") != "resistor"]
    if not others:
        return list(devs), []
    budget = max(b[3] - b[1] for b in others)
    taken = {d["name"] for d in devs} | {n for d in devs for n in d["nets"]}
    out: List[dict] = []
    folds: List[dict] = []
    for dev in devs:
        box = cells[config_key(dev)]["bbox"]
        length = dev["pars"].get("l")
        if (dev.get("class") != "resistor" or length is None
                or len(dev["nets"]) < 2 or box[3] - box[1] <= budget):
            out.append(dev)
            continue
        drawn = round(length * lam)
        head = box[3] - box[1] - drawn
        lmin = facts.limits_for(dev["model"])[0] or 0.0
        half, odd = divmod(drawn, 2)
        count = math.ceil(drawn / max(budget - head, 1))
        while True:
            base, extra = divmod(half, count)
            parts = [2 * (base + 1)] * extra + [2 * base] * (count - extra)
            parts[-1] += odd
            if max(parts) + head <= budget or base == 0:
                break
            count += 1
        if 2 * base < lmin * lam or max(parts) + head > budget:
            out.append(dev)
            folds.append({"device": dev["name"], "folded": False,
                          "reason": (f"segments no taller than {budget / lam} um "
                                     f"would be below the PDK minimum length "
                                     f"{lmin} um")})
            continue
        names = [f"{dev['name']}__fold{i}" for i in range(count)]
        inner = [f"{dev['name']}__fold_n{i}" for i in range(count - 1)]
        if taken.intersection(names + inner):
            raise Refusal(f"{dev['name']}: fold names already in use: "
                          f"{sorted(taken.intersection(names + inner))}")
        ends = [dev["nets"][0], *inner, dev["nets"][1]]
        out.extend({**dev, "name": name, "folded_from": dev["name"],
                    "nets": [ends[i], ends[i + 1], *dev["nets"][2:]],
                    "pars": {**dev["pars"], "l": part / lam}}
                   for i, (name, part) in enumerate(zip(names, parts)))
        folds.append({"device": dev["name"], "folded": True, "model": dev["model"],
                      "w_um": dev["pars"].get("w"), "l_um": length,
                      "segments_um": [part / lam for part in parts],
                      "internal_nets": inner,
                      "row_height_budget_um": budget / lam,
                      "cell_overhead_um": head / lam})
    return out, folds


def fold_tall_resistors(stage: Stage, magicrc: str, devs: Sequence[dict],
                        cells: Dict[tuple, dict], lam: int, facts: PdkFacts
                        ) -> Tuple[List[dict], List[dict]]:
    """`resistor_folds`, with the segment cells drawn by the gencell and the
    replaced straight cells removed from the stage."""
    folded, folds = resistor_folds(devs, cells, lam, facts)
    if not any(f["folded"] for f in folds):
        return folded, folds
    new = [d for d in folded if config_key(d) not in cells]
    if new:
        _, drawn = probe(stage, magicrc, new, facts, tag="a5probe_fold")
        cells.update(drawn)
    used = {config_key(d) for d in folded}
    for dev in devs:
        key = config_key(dev)
        if key not in used and cells.get(key, {}).get("cell"):
            stage.sh(f"cd {shlex.quote(stage.path or '.')} && rm -f "
                     f"{shlex.quote(cells[key]['cell'] + '.mag')}", timeout=120)
    return folded, folds


def _linked(a: str, b: str) -> bool:
    """Two layers a current can cross between: the same metal, the same via,
    or a via and either metal it joins. Derived from the layer NAMES, so a
    PDK with more or fewer levels needs no entry anywhere."""
    if a == b:
        return True
    va, vb = _VIA_RE.match(a), _VIA_RE.match(b)
    ma, mb = _METAL_RE.match(a), _METAL_RE.match(b)
    if va and mb and not _VIA_RE.match(b):
        k = int(va.group(1))
        return int(mb.group(1)) in (k, k + 1)
    if vb and ma and not _VIA_RE.match(a):
        k = int(vb.group(1))
        return int(ma.group(1)) in (k, k + 1)
    return False


def cell_components(cell: dict) -> Dict[Tuple[str, int], int]:
    """Two ids per rectangle: (conductor, same-layer polygon).

    Union-find over the cell's metal and via rectangles: two that touch or
    overlap on electrically linked layers are the same conductor. Magic
    writes a conductor as a TILE DECOMPOSITION, so a terminal's metal is
    many abutting rectangles and a scan that treats each rectangle as its
    own obstacle would call a terminal's own metal foreign to itself."""
    items: List[Tuple[str, int, Tuple[int, ...]]] = []
    for layer, rects in sorted(device_planes(cell).items()):
        for j, r in enumerate(rects):
            items.append((layer, j, tuple(r)))
    parent = list(range(len(items)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(len(items)):
        la, _ja, ra = items[i]
        for j in range(i + 1, len(items)):
            lb, _jb, rb = items[j]
            if not _linked(la, lb):
                continue
            if ra[0] > rb[2] or rb[0] > ra[2] or ra[1] > rb[3] or rb[1] > ra[3]:
                continue
            a, b = find(i), find(j)
            if a != b:
                parent[a] = b
    # A SECOND partition, on ONE layer at a time. The first says what is
    # electrically the same conductor; this one says what MERGES INTO ONE
    # POLYGON on the layer the deck is grading. They are not the same
    # question and the deck only ever asks the second: two rectangles of one
    # conductor that meet only through a via are still two polygons on the
    # metal between them, and the spacing rule applies between them exactly
    # as it does between strangers. Exempting a whole conductor from spacing
    # because the island touched it SOMEWHERE is how an island lands two
    # lambda from its own terminal's other metal and the deck answers M2.b.
    lparent = list(range(len(items)))

    def lfind(i: int) -> int:
        while lparent[i] != i:
            lparent[i] = lparent[lparent[i]]
            i = lparent[i]
        return i

    for i in range(len(items)):
        la, _ja, ra = items[i]
        for j in range(i + 1, len(items)):
            lb, _jb, rb = items[j]
            if la != lb:
                continue
            if ra[0] > rb[2] or rb[0] > ra[2] or ra[1] > rb[3] or rb[1] > ra[3]:
                continue
            a, b = lfind(i), lfind(j)
            if a != b:
                lparent[a] = b

    return {(la, ja): (find(i), lfind(i))
            for i, (la, ja, _r) in enumerate(items)}


def floating_device_metal(cell: dict, geo: "Geo") -> List[dict]:
    """Every metal polygon of a gencell child that NO terminal label reaches
    and that is smaller than the deck's minimum area on its own layer.

    A gencell polygon this emitter routes to merges with the routing and is
    graded as part of it. One no label reaches is left exactly as the gencell
    drew it, and the minimum-area rule grades it alone. The two are told apart
    by CONDUCTOR (`cell_components`), and a conductor is reached when a label
    point lies on any of its rectangles — the same containment the router
    uses to find a terminal. Areas are summed over the polygon's rectangles,
    which Magic writes as non-overlapping tiles.

    Each record also names the label LAYER(S) of the sections its conductor
    is drawn over (`sections`): a gate contact the gencell did not label is
    drawn on the same contact type as the one it did, and that is how
    `floating_metal_patches` finds which terminal, and so which net, it is.

    MEASURED, and it is why this exists: the PDK's MOS gencell draws a gate
    contact at BOTH ends of the gate, carries each to metal2 through its own
    via1, and labels only the top one (the bottom is labelled only when there
    is no top contact). Unrouted, the bottom contact's metal2 is the gate
    length times one via pad: 20 (ldo) and 302 (delta_sigma) islands of
    0.0812 and 0.058 um2 under the 0.144 um2 Mn.d rule on u_hawaii_adc, and
    nothing in this emitter looked at geometry it did not route. Returns
    records, never raises."""
    comps = cell_components(cell)
    rects = [(layer, j, r) for layer, rs in sorted(device_planes(cell).items())
             for j, r in enumerate(rs)]
    reached = set()
    for lab in cell.get("labels", []):
        for layer, j, r in rects:
            if r[0] <= lab["x"] <= r[2] and r[1] <= lab["y"] <= r[3]:
                reached.add(comps.get((layer, j), (None, None))[0])
    area: Dict[Tuple[str, int], int] = {}
    boxes: Dict[Tuple[str, int], List[Tuple[int, int, int, int]]] = {}
    conductor: Dict[Tuple[str, int], int] = {}
    for layer, j, r in rects:
        mm = _METAL_RE.match(layer)
        if not mm or _VIA_RE.match(layer):
            continue
        c, lc = comps.get((layer, j), (None, None))
        key = (layer, lc)
        area[key] = area.get(key, 0) + (r[2] - r[0]) * (r[3] - r[1])
        boxes.setdefault(key, []).append(tuple(r))
        conductor[key] = c
    label_layers = {lab.get("layer") for lab in cell.get("labels", [])}
    out = []
    for (layer, lc), a in sorted(area.items(), key=str):
        need = geo.area_lam2.get(int(_METAL_RE.match(layer).group(1)), 0)
        c = conductor[(layer, lc)]
        if c in reached or not need or a >= need:
            continue
        mine = [r for (ly, j, r) in rects
                if comps.get((ly, j), (None, None))[0] == c]
        over = sorted(
            sec for sec, srs in cell["sections"].items()
            if sec in label_layers and any(
                s[0] < m[2] and m[0] < s[2] and s[1] < m[3] and m[1] < s[3]
                for s in srs for m in mine))
        out.append({"layer": layer, "area_lambda2": a,
                    "min_area_lambda2": need, "comp": c,
                    "bbox": _extent(boxes[(layer, lc)]), "sections": over})
    return out


def _clear_but(sites: "Sites", box: Sequence[int], layer: str,
               allowed: set, net: str,
               origin: Sequence[Sequence[int]] = (),
               joins: Sequence[Sequence[int]] = ()) -> bool:
    """`Sites.clear` for a box that is ALLOWED to join several conductors:
    every device conductor in `allowed` may touch it, every other conductor
    must keep the deck's space and must not touch, and this emitter's own
    paint of another net is an obstacle like any device's.

    EUCLIDEAN, where `Sites.clear` is per-axis. A patch sits INSIDE a
    gencell, next to the gencell's own metal at the gencell's own corner
    distances, and the per-axis reading refuses geometry the gencell already
    drew legally: MEASURED on the ldo pass device, every gate-contact island
    is 0.20 um across and 0.14 um up from its own finger's source/drain metal
    — 0.244 um apart against a 0.21 um rule, legal, and refused per-axis, so
    no patch that kept the island's own edge could ever pass. The distance
    here is the one the deck measures; the rectangles it is taken between are
    `parse_cell`'s, already rounded outward.

    `origin`: the polygons the box EXTENDS. A neighbour those already sit
    closer to than the rule (by `parse_cell`'s outward rounding, or because
    the gencell drew them so) is not made worse by a box that comes no
    closer to it than they do, so only a box that comes CLOSER is refused.

    `joins`: this net's own rectangles the caller is joining in the same
    stroke (a patch drawn as two rectangles is checked one at a time)."""
    reach = sites.geo.spacing_reach(layer)

    def d2(a, b) -> int:
        dx = max(b[0] - a[2], a[0] - b[2], 0)
        dy = max(b[1] - a[3], a[1] - b[3], 0)
        return dx * dx + dy * dy

    for r in sites.near(layer, box, reach):
        s = sites.geo.metal_space(layer, box, r["box"])
        if "lcomp" in r and r.get("comp") in allowed:
            continue
        got = d2(box, r["box"])
        if "lcomp" not in r and r["net"] == net and \
                tuple(r["box"]) in {tuple(j) for j in joins}:
            continue
        if "lcomp" not in r and r["net"] == net:
            # this emitter's own paint of the SAME net: joining it is fine,
            # standing short of it is not — two polygons of one net are
            # still two polygons to the spacing rule (MEASURED: a same-net
            # escape 0.11 um from a patch, M2.b on delta_sigma)
            if got and got < s * s:
                return False
            continue
        if got >= s * s:
            continue
        if got == 0 or not origin or got < min(d2(o, r["box"])
                                                for o in origin):
            return False
    return True


def floating_metal_patches(plan: "Plan", per_dev: Sequence[dict],
                           geo: "Geo", sites: "Sites") -> List[dict]:
    """PLAN a legal area for every unrouted, sub-minimum-area gencell polygon,
    and RESERVE it, before any routing is drawn. `commit_metal_patches`
    paints them after the routing.

    WHOSE IT IS. A polygon no label reaches still belongs to a terminal: it is
    drawn over a section of the same type as one of the device's labels (a
    gate contact on the gate-contact type). When exactly one netlist net's
    labels sit on that type, the polygon is that net's; otherwise it is the
    device's own and every other net keeps clear of the patch.

    HOW IT IS MADE LEGAL — every option that fits, in this order:
      1. GROWN along one axis until it holds the deck's minimum area, into
         space that keeps the deck's spacing from every other conductor;
      2. BRIDGED to the nearest polygon of the SAME net on the same layer —
         the case of a multiplied device, whose stacked gate contacts sit one
         minimum space apart with no room to grow between them.

    WHY TWO PASSES, MEASURED on u_hawaii_adc. Painted before the routing, 302
    of 302 delta_sigma islands grew — and one escape strap, which the plan's
    structure places without asking the index, landed 0.11 um from a patch
    (M2.b). Painted after the routing, 301 of 302 found no room: the escapes
    had taken it. So the first option is RESERVED in the index here — the
    island placer then steers every via island around it — and the options
    are re-checked against the finished routing when they are painted."""
    pending: List[dict] = []
    cache: Dict[int, List[dict]] = {}
    for d in per_dev:
        cell, dev = d["cell"], d["dev"]
        if id(cell) not in cache:
            cache[id(cell)] = floating_device_metal(cell, geo)
        if not cache[id(cell)]:
            continue
        tmap, _ring, _un = terminal_map(dev, cell)
        nets_on: Dict[str, set] = {}
        for net, labs in tmap.items():
            for lab in labs:
                nets_on.setdefault(lab.get("layer"), set()).add(net)
        ox, oy = d["origin"]
        name = dev["name"]
        # which placed device conductor each net's labels reach — a bridge
        # may only join the polygon to one of its OWN net's
        net_comps: Dict[str, set] = {}
        for net, labs in tmap.items():
            for lab in labs:
                lx, ly = ox + lab["x"], oy + lab["y"]
                for r in d["rows"]:
                    b = r["box"]
                    if b[0] <= lx <= b[2] and b[1] <= ly <= b[3]:
                        net_comps.setdefault(net, set()).add(r["comp"])
        for isl in cache[id(cell)]:
            owners = set()
            for sec in isl["sections"]:
                owners |= nets_on.get(sec, set())
            net = next(iter(owners)) if len(owners) == 1 else f"<device {name}>"
            layer = isl["layer"]
            need = isl["min_area_lambda2"]
            x1, y1, x2, y2 = isl["bbox"]
            x1, y1, x2, y2 = x1 + ox, y1 + oy, x2 + ox, y2 + oy
            w, h = x2 - x1, y2 - y1
            me = (name, isl["comp"])
            here = (x1, y1, x2, y2)
            options: List[tuple] = []
            hh = int(math.ceil(need / max(w, 1))) + 1
            ww = int(math.ceil(need / max(h, 1))) + 1
            for box in ((x1, y2 - hh, x2, y2), (x1, y1, x2, y1 + hh),
                        (x2 - ww, y1, x2, y2), (x1, y1, x1 + ww, y2)):
                if _clear_but(sites, box, layer, {me}, net, [here]):
                    options.append(("grown", box, {me}, [here]))
            if not net.startswith("<device "):
                reach = 2 * geo.metal_space(layer)
                best = None
                for r in sites.near(layer, here, reach):
                    if "lcomp" not in r or r.get("comp") == me \
                            or not r["net"].startswith(f"<device {name}>"):
                        continue
                    b = r["box"]
                    ox1, ox2 = max(x1, b[0]), min(x2, b[2])
                    oy1, oy2 = max(y1, b[1]), min(y2, b[3])
                    if ox2 - ox1 >= min(w, b[2] - b[0]):
                        box = (ox1, min(y1, b[1]), ox2, max(y2, b[3]))
                    elif oy2 - oy1 >= min(h, b[3] - b[1]):
                        box = (min(x1, b[0]), oy1, max(x2, b[2]), oy2)
                    else:
                        continue
                    gap = box_separation(here, b)
                    if gap > reach or (best and gap >= best[0]):
                        continue
                    best = (gap, box, r.get("comp"), tuple(b))
                if best and best[2] in net_comps.get(net, ()) \
                        and _clear_but(sites, best[1], layer, {me, best[2]},
                                       net, [here, best[3]]):
                    options.append(("bridged", best[1], {me, best[2]},
                                    [here, best[3]]))
            if options:
                sites.add({"net": net, "layer": layer, "box": options[0][1]})
            pending.append({"dev": dev, "name": name, "net": net,
                            "layer": layer, "here": here, "need": need,
                            "area": isl["area_lambda2"], "options": options})
    return pending


def commit_metal_patches(plan: "Plan", pending: Sequence[dict],
                         sites: "Sites", examined: int) -> dict:
    """Paint the first option of each planned patch that is still clear of
    everything the routing has drawn since; record the ones none is.

    The patches are drawn through `Plan.paint` under the owning net, so the
    short audit sees them. Returns the census for the provenance."""
    census = {"examined": examined, "below_min_area": len(pending),
              "grown": 0, "bridged": 0, "joined": 0, "left": 0,
              "patches": []}
    for p in pending:
        done = next(((kind, box) for kind, box, allowed, origin in p["options"]
                     if _clear_but(sites, box, p["layer"], allowed, p["net"],
                                   origin)), None)
        if done is None and not p["net"].startswith("<device "):
            # THE ROUTING OF THE SAME NET CAME CLOSE: join it instead. An
            # option refused only because this net's own wire now stands
            # short of it is extended over that wire, which makes the two
            # one polygon (MEASURED: one delta_sigma gate contact whose own
            # escape landed 0.11 um below the planned growth).
            s = sites.geo.metal_space(p["layer"])
            for kind, box, allowed, origin in p["options"]:
                near = [r for r in sites.near(p["layer"], box, s)
                        if "lcomp" not in r and r["net"] == p["net"]
                        and 0 < box_separation(box, r["box"]) < s]
                for r in sorted(near, key=lambda r: box_separation(
                        box, r["box"])):
                    b = r["box"]
                    # the patch is stretched along the wire's side to cover
                    # the wire's whole span, and the gap between them is
                    # filled across that span: two full-width rectangles, no
                    # neck thinner than either of them
                    if b[2] < box[0] or b[0] > box[2]:
                        ext = (box[0], min(box[1], b[1]), box[2],
                               max(box[3], b[3]))
                        gx = (b[2], box[0]) if b[2] < box[0] \
                            else (box[2], b[0])
                        fill = (gx[0], b[1], gx[1], b[3])
                    else:
                        ext = (min(box[0], b[0]), box[1], max(box[2], b[2]),
                               box[3])
                        gy = (b[3], box[1]) if b[3] < box[1] \
                            else (box[3], b[1])
                        fill = (b[0], gy[0], b[2], gy[1])
                    if all(_clear_but(sites, q, p["layer"], allowed,
                                      p["net"], list(origin) + [b, box],
                                      joins=[b])
                           for q in (ext, fill)):
                        done = ("joined", ext, fill)
                        break
                if done:
                    break
        if done is None:
            census["left"] += 1
            plan.deviate(p["dev"], "device_metal_island_area_lambda2",
                         p["need"], p["area"],
                         f"an unrouted {p['layer']} polygon of {p['name']} at "
                         f"{list(p['here'])} is below the deck's minimum area "
                         f"and no legal growth or same-net bridge exists; "
                         f"DRAWN as the gencell made it")
            continue
        kind, boxes = done[0], done[1:]
        census[kind] += 1
        for box in boxes:
            plan.paint(p["net"], p["layer"], *box)
            plan.patch_of[(p["layer"], tuple(box))] = p["name"]
        census["patches"].append({"device": p["name"], "net": p["net"],
                                  "layer": p["layer"], "how": kind,
                                  "box": [list(b) for b in boxes]
                                  if len(boxes) > 1 else list(boxes[0])})
    return census


def friendly_conductor(rows: Sequence[dict], layer: str, x: int, y: int,
                       reach: int = 0):
    """Which conductor a terminal at (x, y) belongs to.

    The label's own layer first, by containment; then, because a gencell may
    put a label on a contact layer whose metal begins a lambda away, the
    NEAREST conductor on that layer within `reach`. None when neither
    answers — and None means "no conductor claimed here", which the caller
    treats as "clear everything", never as "clear nothing"."""
    best = None
    for r in rows:
        if r["layer"] != layer:
            continue
        b = r["box"]
        if b[0] <= x <= b[2] and b[1] <= y <= b[3]:
            return r.get("comp")
        if reach:
            dx = max(b[0] - x, x - b[2], 0)
            dy = max(b[1] - y, y - b[3], 0)
            d = max(dx, dy)
            if d <= reach and (best is None or d < best[0]):
                best = (d, r.get("comp"))
    return best[1] if best else None


# ── where a via island may stand ────────────────────────────────────────
#
# THE DEFECT THIS CLOSES, MEASURED (ihp-sg13g2, u_hawaii_adc, image 0.3.46,
# the PDK's own KLayout sign-off deck, 560 rules graded):
#
#   delta_sigma  2780 violations   M2.b 1504  M3.b 654  V1.b 326  M1.b 296
#   ldo           264 violations   M2.b  210  V1.b  42  M1.b  12
#
# and, with the flow's own top-level paint stripped and the gencells left
# exactly where this emitter placed them, the SAME deck on the SAME
# placement reports ZERO. Not one violation on either block is the PDK's
# gencell or this emitter's placement of it; every one is this emitter's
# own paint, and every one is a MINIMUM-SPACING rule on a layer it routes
# on. Of the 2242 that involve a device, every single one has a via island
# as one of its two edges.
#
# The cause is that the island was drawn as a fixed square centred on the
# terminal label, with nothing consulted about what the label sits next to.
# A gencell hands over a terminal on a metal strip 0.16 um tall and leaves
# 0.185 um of legal space above it; a 0.4 um square centred on that strip
# overhangs 0.12 um into the gap at both ends. The emitter already HELD the
# geometry it needed — `Plan.device_shapes` is built before a single wire is
# drawn — and used it only to write the shortfall down afterwards.
#
# So the island is placed, not assumed: this index answers "may a box of
# this size stand here?" for the device geometry, and the search below takes
# the nearest position to the terminal where the answer is yes.
def _rectangle_union_area(boxes: Sequence[Sequence[int]]) -> int:
    """Exact area of axis-aligned native-grid rectangles, including overlaps."""
    boxes = [b for b in boxes if b[0] < b[2] and b[1] < b[3]]
    xs = sorted({x for b in boxes for x in (b[0], b[2])})
    area = 0
    for left, right in zip(xs, xs[1:]):
        intervals = sorted((b[1], b[3]) for b in boxes
                           if b[0] < right and left < b[2])
        low = high = None
        length = 0
        for bottom, top in intervals:
            if high is None or bottom > high:
                if high is not None:
                    length += high - low
                low, high = bottom, top
            else:
                high = max(high, top)
        if high is not None:
            length += high - low
        area += (right - left) * length
    return area


class Sites:
    """The device geometry an island must clear, indexed by layer and cell.

    A device is not ONE obstacle. It is one obstacle per CONDUCTOR, and the
    conductor the terminal sits on is the one the island must OVERLAP
    rather than clear — otherwise the only legal position for a terminal's
    island is off its own terminal. Conductors are found by union-find over
    the gencell's own rectangles on electrically linked layers, so nothing
    here names a device, a net or a PDK.
    """

    CELL = 400            # lambda per bucket side

    def __init__(self, rows: Sequence[dict], geo: Geo) -> None:
        self.geo = geo
        self.grid: Dict[tuple, List[dict]] = {}
        self.polygons: Dict[tuple, List[dict]] = {}
        for r in rows:
            self.add(r)

    def add(self, r: dict) -> None:
        """Index one more rectangle. The emitter's OWN paint goes in here as
        it is drawn: an island placed clear of every device and into the
        island of the terminal next door has not been placed either, and
        that is what a wider island makes possible where a narrower one
        could not reach."""
        b = r["box"]
        if "lcomp" in r:
            self.polygons.setdefault((r["layer"], r["lcomp"]), []).append(r)
        for gx in range(b[0] // self.CELL, b[2] // self.CELL + 1):
            for gy in range(b[1] // self.CELL, b[3] // self.CELL + 1):
                self.grid.setdefault((r["layer"], gx, gy), []).append(r)

    def near(self, layer: str, box: Sequence[int], m: int) -> List[dict]:
        out: List[dict] = []
        seen: set = set()
        for gx in range((box[0] - m) // self.CELL, (box[2] + m) // self.CELL + 1):
            for gy in range((box[1] - m) // self.CELL,
                            (box[3] + m) // self.CELL + 1):
                for r in self.grid.get((layer, gx, gy), ()):
                    if id(r) not in seen:
                        seen.add(id(r))
                        out.append(r)
        return out

    def clear(self, box: Sequence[int], layers: Sequence[str],
              friendly, net: Optional[str] = None) -> bool:
        """True when a box on `layers` keeps the deck's space from every
        conductor but `friendly`, and touches none of them.

        The test is per-axis (`dx < s and dy < s`), which is the CONSERVATIVE
        reading of a Euclidean spacing rule: every pair the deck would call a
        violation is rejected here, and a few diagonal pairs it would allow
        are rejected too. Refusing a legal position costs a lambda of travel;
        accepting an illegal one costs a violation."""
        for layer in layers:
            rows = self.near(layer, box, self.geo.spacing_reach(layer))
            merged = set()
            for r in rows:
                if "lcomp" not in r:
                    continue
                b = r["box"]
                if b[0] <= box[2] and box[0] <= b[2] \
                        and b[1] <= box[3] and box[1] <= b[3]:
                    merged.add(r["lcomp"])
            for r in rows:
                s = self.geo.metal_space(layer, box, r["box"])
                if "lcomp" not in r:
                    b = r["box"]
                    dx = max(b[0] - box[2], box[0] - b[2], 0)
                    dy = max(b[1] - box[3], box[1] - b[3], 0)
                    # A remote same-net connection does not excuse a local
                    # notch. Only overlap/touch is exempt from spacing.
                    if net is not None and r["net"] == net and not (dx or dy):
                        if (getattr(self.geo, "intent_strict", False) and _VIA_RE.match(layer)
                                and tuple(box) != tuple(b)):
                            return False
                        continue
                    if dx < s and dy < s:
                        if net is not None and r["net"] == net:
                            hull = (min(box[0],b[0]),min(box[1],b[1]),
                                    max(box[2],b[2]),max(box[3],b[3]))
                            fills = [box] + [
                                (max(hull[0],q["box"][0]),max(hull[1],q["box"][1]),
                                 min(hull[2],q["box"][2]),min(hull[3],q["box"][3]))
                                for q in self.near(layer,hull,0)
                                if "lcomp" not in q and q["net"] == net
                                and q["box"][0] < hull[2] and hull[0] < q["box"][2]
                                and q["box"][1] < hull[3] and hull[1] < q["box"][3]]
                            # The complete rectangle is real metal. A wire
                            # narrower than either pad leaves an unfilled
                            # notch and still fails this exact area check.
                            if _rectangle_union_area(fills) == (hull[2]-hull[0])*(hull[3]-hull[1]):
                                continue
                        return False
                    continue
                if r["lcomp"] in merged:
                    if friendly is None or r.get("comp") != friendly:
                        return False
                    # Joining one part does not excuse a narrow notch beside
                    # another part of the same native polygon.
                    b = r["box"]
                    dx = max(b[0] - box[2], box[0] - b[2], 0)
                    dy = max(b[1] - box[3], box[1] - b[3], 0)
                    if (dx or dy) and dx < s and dy < s:
                        return False
                    continue
                b = r["box"]
                dx = max(b[0] - box[2], box[0] - b[2], 0)
                dy = max(b[1] - box[3], box[1] - b[3], 0)
                if dx < s and dy < s:
                    return False
        return True

    def merged_area(self, box: Sequence[int], layer: str, friendly) -> int:
        """Area actually joined on this metal; another layer adds no area."""
        components = {r["lcomp"] for r in self.near(layer, box, 0)
                      if r.get("comp") == friendly and "lcomp" in r
                      and r["box"][0] < box[2] and box[0] < r["box"][2]
                      and r["box"][1] < box[3] and box[1] < r["box"][3]}
        boxes = [box] + [r["box"] for component in components
                        for r in self.polygons[(layer, component)]]
        return _rectangle_union_area(boxes)

    def touches(self, box: Sequence[int], layer: str, friendly) -> bool:
        """True when the box actually OVERLAPS the conductor it is there to
        connect to. A stack that clears everything by moving off its own
        terminal has not been placed; it has been lost."""
        if friendly is None:
            return True
        for r in self.near(layer, box, 0):
            if "lcomp" not in r or r.get("comp") != friendly:
                continue
            if (r["box"][0] < box[2] and box[0] < r["box"][2]
                    and r["box"][1] < box[3] and box[1] < r["box"][3]):
                return True
        return False


#: How far from its terminal an island may be moved before this emitter
#: stops looking. A stack that needs more than this is reported as a
#: deviation and DRAWN where it was asked for — the deck adjudicates.
ISLAND_SEARCH_LAMBDA = 120

#: The plane this generator runs its lanes and rails on. A terminal handed
#: over ABOVE it has to come down, and where it comes down is the question
#: `build_plan` answers.
ROUTE_LEVEL = 3


def _island_candidates(span: int):
    """Displacements, nearest first: along one axis, then the other, then
    the Manhattan rings. The one-axis passes come first because a terminal
    on a gencell's metal strip has room along that strip and none across
    it, and finding that with two scans instead of a ring saves the search
    from being quadratic in the span for the common case."""
    yield (0, 0)
    for d in range(1, span + 1):
        yield (0, -d)
        yield (0, d)
    for d in range(1, span + 1):
        yield (-d, 0)
        yield (d, 0)
    for r in range(2, span // 4 + 1):
        for dx in range(-r, r + 1):
            rest = r - abs(dx)
            if rest == 0 or dx == 0:
                continue
            yield (dx, rest)
            yield (dx, -rest)


def _via_stack(plan: Plan, net: str, x: int, y: int, level: int, geo: Geo,
               top: int = 3, sites: Optional["Sites"] = None,
               friendly=None, dev: Optional[dict] = None,
               compact_terminal: bool = False,
               exit_path: Optional[Tuple[int, int, int]] = None,
               search_lambda: int = ISLAND_SEARCH_LAMBDA,
               horizontal: bool = False,
               join_levels: Sequence[int] = ()) -> Tuple[int, int]:
    """Carry a terminal from the metal the gencell delivered it on to the
    routing layer, and give every cut the metal the deck demands around it.

    Magic paints a via type as the two metals it joins plus the cut, so the
    stack between any two levels is just the vias between them — in either
    direction, which is how a terminal that lands ABOVE the routing layer
    comes down to it without this file naming the device that put it there.
    The enclosing metal is painted explicitly because the cut alone does not
    satisfy `surround`, and it is sized to the deck's surround AND
    minimum-area rules, both read from the deck.

    The island is ANISOTROPIC (`Geo.short_half` / `Geo.long_half`) and it is
    PLACED: when a `Sites` index is supplied, both orientations are tried at
    the nearest displacement that clears every foreign conductor and still
    overlaps the terminal's own. When no such position exists the island is
    drawn where it was asked for and a deviation is written — this emitter
    records shortfalls, it does not refuse to draw.

    Returns the centre the stack was actually placed at, so the wire that
    leaves it starts where it is rather than where it was asked for."""
    geo = _net_geo(geo, net)
    cuts = getattr(geo, "intent_cuts", {}).get(net, 1)
    if cuts > 1:
        return _intent_via_array(plan, net, x, y, level, top, geo, sites,
                                 friendly, cuts, search_lambda, join_levels)
    lo, hi = min(level, top), max(level, top)
    if lo == hi:
        return x, y
    metals = list(range(lo, hi + 1))
    vias = list(range(lo, hi))
    layers = [f"metal{k}" for k in metals] + [f"via{k}" for k in vias]
    term_layer = f"metal{level}"

    pad = max(geo.via_pad[k] for k in vias)
    pad_min = max(geo.via_pad_min[k] for k in vias)
    if compact_terminal:
        pad = pad_min
    enc_short = max(geo.short_half[k] - geo.via_pad[k] for k in vias)
    enc_long = max(geo.enc_half[k] - geo.via_pad[k] for k in vias)

    # WHICH METAL OF THE STACK MUST CARRY THE MINIMUM AREA ON ITS OWN. The
    # rule is about a REGION, not about a rectangle, so an island that
    # merges into something bigger is not the region the rule grades:
    #   * the terminal metal merges with the conductor it lands on — that is
    #     what `touches` below is made to guarantee;
    #   * the top metal merges with the wire that leaves the stack, which is
    #     painted a few lines after this call and is never small;
    #   * a metal in BETWEEN merges with neither, so it is an island in the
    #     rule's own sense and must meet the area by itself.
    # Claiming the merge for the first two is not a waiver: if the merge does
    # not happen the deck says so, on the same layer, in the same run.
    inter = [k for k in metals if k not in (level, top)]
    area_full = max([geo.area_lam2.get(k, 0) for k in metals] or [0])
    area_min = max([geo.area_lam2.get(k, 0) for k in inter] or [0])

    def halves(p: int, area: int) -> Tuple[int, int]:
        hs = p + enc_short
        by_area = (int(math.ceil(area / (4.0 * hs))) + 1) if area else 0
        return hs, max(p + enc_long, by_area, hs)

    shapes: List[Tuple[int, int, int]] = []
    seen_shapes = set()
    ladder = [(pad, area_full)]
    if friendly is not None and area_min < area_full:
        ladder.append((pad, area_min))
    if pad_min < pad:
        ladder.append((pad_min, area_full))
        if friendly is not None and area_min < area_full:
            ladder.append((pad_min, area_min))
    for p, area in ladder:
        hs, hl = halves(p, area)
        for ax, ay in ((hl, hs), (hs, hl)):
            if horizontal and ay > ax:
                continue
            if (ax, ay, p) not in seen_shapes:
                seen_shapes.add((ax, ay, p))
                shapes.append((ax, ay, p))

    hx, hy, ph = shapes[0]
    cx, cy = x, y
    if sites is not None:
        placed = None
        for (ax, ay, p) in shapes:
            for (dx, dy) in _island_candidates(search_lambda):
                box = (x + dx - ax, y + dy - ay, x + dx + ax, y + dy + ay)
                if not sites.clear(box, layers, friendly, net):
                    continue
                if exit_path is not None:
                    lane, ey, half = exit_path
                    cx0, cy0 = x + dx, y + dy
                    jog = (cx0 - half, min(cy0, ey) - half,
                           cx0 + half, max(cy0, ey) + half)
                    escape = (min(cx0, lane) - half, ey - half,
                              max(cx0, lane) + half, ey + half)
                    if not all(sites.clear(path, [f"metal{top}"], friendly, net)
                               for path in (jog, escape)):
                        continue
                if not sites.touches(box, term_layer, friendly):
                    continue
                if any(not any(r["net"] == net and r["layer"] == f"metal{k}"
                               and r["box"][0] < box[2] and box[0] < r["box"][2]
                               and r["box"][1] < box[3] and box[1] < r["box"][3]
                               for r in sites.near(f"metal{k}", box, 0))
                       for k in join_levels):
                    continue
                if (friendly is not None and area < area_full
                        and sites.merged_area(box, term_layer, friendly)
                        < geo.area_lam2.get(level, 0)):
                    continue
                placed = (x + dx, y + dy, ax, ay, p)
                break
            if placed is not None:
                break
        if placed is None:
            if compact_terminal or exit_path is not None or join_levels or getattr(geo, "intent_strict", False):
                purpose = ("routing junction" if join_levels else
                           "compact terminal access" if compact_terminal else "body exit path")
                raise Refusal(
                    f"{(dev or {}).get('name', net)}: no source-legal {purpose} exists within "
                    f"{search_lambda} lambda of ({x}, {y}); refusing "
                    f"instead of drawing the colliding fallback island")
            plan.deviate(dev or {}, "via_island_clearance_lambda",
                         geo.metal_space(term_layer), 0,
                         f"no position within {search_lambda} lambda "
                         f"of ({x}, {y}) hosts any of the "
                         f"{len(shapes)} island shapes this deck permits "
                         f"(smallest {2 * shapes[-1][0]}x{2 * shapes[-1][1]} "
                         f"lambda) clear of the neighbouring device geometry "
                         f"while still overlapping this terminal's own "
                         f"metal; DRAWN at the terminal and recorded, never "
                         f"moved off it")
        else:
            cx, cy, hx, hy, ph = placed

    for k in vias:
        plan.paint(net, f"metal{k}", cx - hx, cy - hy, cx + hx, cy + hy)
        plan.paint(net, f"metal{k + 1}", cx - hx, cy - hy, cx + hx, cy + hy)
        plan.paint(net, f"via{k}", cx - ph, cy - ph, cx + ph, cy + ph)
    return cx, cy


def _intent_via_array(plan, net, x, y, level, top, geo, sites,
                      friendly, cuts, search_lambda, join_levels):
    lo, hi = min(level, top), max(level, top)
    if lo == hi:
        return x, y
    profiles = [geo]
    floor = copy.deepcopy(geo)
    floor.via_pad = dict(geo.via_pad_min)
    for k in range(lo, hi):
        floor.short_half[k] = max(geo.short_half[k] - geo.via_pad[k] + floor.via_pad[k], floor.via_pad[k])
        area = max(geo.area_lam2.get(k, 0), geo.area_lam2.get(k + 1, 0))
        floor.long_half[k] = max(geo.enc_half[k] - geo.via_pad[k] + floor.via_pad[k],
                                 math.ceil(area / (4 * floor.short_half[k])) + 1,
                                 floor.short_half[k])
    profiles.append(floor)
    for profile in profiles:
        for vertical in (False, True):
            for dx, dy in _island_candidates(search_lambda):
                cx, cy = x + dx, y + dy
                paint, bars = _pin_stack_boxes(cx, cy, lo, hi, profile, cuts)
                if vertical:
                    def rotate(box):
                        return (cx - (box[3] - cy), cy + box[0] - cx,
                                cx - (box[1] - cy), cy + box[2] - cx)
                    paint = [(layer, rotate(box)) for layer, box in paint]
                    bars = {layer: rotate(box) for layer, box in bars.items()}
                if sites is not None:
                    if any(not sites.clear(box, [layer], friendly, net) for layer, box in paint):
                        continue
                    if not sites.touches(bars[level], f"metal{level}", friendly):
                        continue
                    if any(not any(row["net"] == net and row["layer"] == f"metal{k}"
                                   and row["box"][0] < bars[k][2] and bars[k][0] < row["box"][2]
                                   and row["box"][1] < bars[k][3] and bars[k][1] < row["box"][3]
                                   for row in sites.near(f"metal{k}", bars[k], 0)) for k in join_levels):
                        continue
                for layer, box in paint:
                    plan.paint(net, layer, *box)
                return cx, cy
    raise Refusal(f"ROUTING_INTENT_VIA_SITE: {net} cannot host {cuts} cuts at ({x}, {y})")


def _terminal_needs_compact_access(group: dict, groups: Sequence[dict],
                                   geo: Geo) -> bool:
    """Whether the emitted preferred island violates a neighbouring stub."""
    requested = geo.wire[3]
    half = max((requested + 1) // 2, 1)
    for label in group["labels"]:
        level = label.get("level", group.get("level", 3))
        if level > ROUTE_LEVEL:
            continue
        preferred = Plan()
        _via_stack(preferred, group["net"], 0, 0, level, geo,
                   top=ROUTE_LEVEL)
        boxes = [r["box"] for r in preferred.shapes
                 if r["layer"] == "metal3"]
        footprint = ((min(b[0] for b in boxes), min(b[1] for b in boxes),
                      max(b[2] for b in boxes), max(b[3] for b in boxes))
                     if boxes else (-half, -half, half, half))
        island = (label["x"] + footprint[0], label["y"] + footprint[1],
                  label["x"] + footprint[2], label["y"] + footprint[3])
        for other in groups:
            if other.get("body_tap") or other["net"] == group["net"]:
                continue
            for peer in other["labels"]:
                stub = (peer["x"] - half, peer["y"] - half,
                        peer["x"] + half, peer["y"] + half)
                space = geo.metal_space("metal3", island, stub)
                dx = max(island[0] - stub[2], stub[0] - island[2], 0)
                dy = max(island[1] - stub[3], stub[1] - island[3], 0)
                if dx < space and dy < space:
                    return True
    return False


def _terminal_access_width(group: dict, groups: Sequence[dict], geo: Geo) -> int:
    """Return a source-declared legal neck width, or refuse missing authority."""
    requested = geo.wire[3]
    if group.get("body_tap") or not _terminal_needs_compact_access(
            group, groups, geo):
        return requested
    minimum_um = geo.rules.get("metal_width_um", {}).get(3)
    if minimum_um is None:
        raise Refusal(
            "compact metal3 terminal access is required, but the retained "
            "PDK source declares no metal3 minimum width")
    minimum = int(math.ceil(minimum_um * geo.lam - 1e-9))
    if minimum <= 0 or minimum >= requested:
        raise Refusal(
            f"compact metal3 terminal access is required, but source minimum "
            f"{minimum_um}um cannot narrow requested {requested / geo.lam}um")
    return minimum


def _collect_close_plain_rows(groups: List[dict], bbox: Sequence[int],
                              geo: Geo) -> bool:
    """Collect dense terminal rows outside, away from their contact row."""
    plain = [g for g in groups if not g.get("body_tap")]
    if not plain:
        return False
    route_space = geo.metal_space("metal3")
    for rule in geo.rules.get("metal_width_spacing_um", {}).get(3, []):
        if geo.wire[3] / geo.lam > rule["width_gt_um"]:
            route_space = max(
                route_space,
                int(math.ceil(rule["spacing_um"] * geo.lam - 1e-9)))
    spacing = geo.wire[3] + route_space
    close_rows = any(
        g["net"] != other["net"]
        and 0 < abs(g["escape_y"] - other["escape_y"]) < spacing
        for g in plain for other in groups)
    tight_islands = any(_terminal_needs_compact_access(g, plain, geo)
                        for g in plain)
    if not (close_rows or tight_islands or any(g["strapped"] for g in plain)):
        return False
    split = (min(g["y"] for g in plain) + max(g["y"] for g in plain)) / 2
    below = above = 0
    for g in sorted(plain, key=lambda item: (-len(item["labels"]), item["y"])):
        g["strapped"] = True
        if g["y"] <= split:
            below += 1
            g["escape_y"] = bbox[1] - below * geo.pitch()
        else:
            above += 1
            g["escape_y"] = bbox[3] + above * geo.pitch()
    return True


def _body_escape_side(group: dict, bbox: Sequence[int], dense: bool,
                      default: str) -> str:
    if not dense or not group.get("body_tap"):
        return default
    x = group["labels"][0]["x"]
    return "left" if abs(x - bbox[0]) <= abs(bbox[2] - x) else "right"


def _paint_terminal_stub(plan: Plan, group: dict, dev: dict, cx: int, cy: int,
                         ey: int, geo: Geo) -> None:
    requested = geo.wire[3]
    width = group.get("access_width", requested)
    minimum_um = geo.rules.get("metal_width_um", {}).get(3)
    minimum = (int(math.ceil(minimum_um * geo.lam - 1e-9))
               if minimum_um is not None else None)
    if width <= 0 or width > requested or (minimum is not None and width < minimum):
        raise Refusal(
            f"unsafe metal3 terminal neck width {width / geo.lam}um; "
            f"requested={requested / geo.lam}um source_minimum={minimum_um}um")
    half = max(requested // 2, 1)
    if width == requested:
        plan.paint(group["net"], "metal3", cx - half, min(cy, ey) - half,
                   cx + half, max(cy, ey) + half)
        return
    if minimum_um is None:
        raise Refusal("compact metal3 terminal access lacks source width authority")
    neck_half = max((width + 1) // 2, 1)
    ox, oy = dev["origin"]
    margin = half + geo.spacing_reach("metal3")
    boundary = oy + (dev["bbox"][1] - margin if ey < cy
                     else dev["bbox"][3] + margin)
    flare = max(ey, boundary) if ey < cy else min(ey, boundary)
    neck = (cx - neck_half, min(cy, flare) - neck_half,
            cx + neck_half, max(cy, flare) + neck_half)
    plan.paint(group["net"], "metal3", *neck)
    plan.paint(group["net"], "metal3", cx - half, min(flare, ey) - half,
               cx + half, max(flare, ey) + half)
    plan.access_necks.append({
        "device": dev["dev"]["name"], "net": group["net"],
        "layer": "metal3", "requested_width_um": requested / geo.lam,
        "actual_width_um": (2 * neck_half) / geo.lam,
        "neck_box_lambda": list(neck), "flare_y_lambda": flare,
        "native_cell_bbox_lambda": [ox + dev["bbox"][0], oy + dev["bbox"][1],
                                      ox + dev["bbox"][2], oy + dev["bbox"][3]],
        "source_minimum_width_um": minimum_um,
        "scope": ("native terminal access geometry; actual extracted "
                  "resistance/current still require EM grading"),
    })


def _shared_capacitor_key(device: dict):
    dev, groups = device["dev"], device["groups"]
    if (dev.get("class") != "capacitor" or len(groups) != 2
            or len(set(dev["nets"])) != 2
            or any(g.get("body_tap") or g["strapped"]
                   or g["level"] <= ROUTE_LEVEL or len(g["labels"]) != 1
                   for g in groups)):
        return None
    return (config_key(dev), tuple(dev["nets"]),
            tuple((g["net"], g["side"], g["level"], g["escape_y"])
                  for g in groups))


def _access_lanes(devices: Sequence[dict], *, share: bool = False) -> None:
    for d in devices:
        if share:
            for group in d["groups"]:
                group.pop("shared_escape_owner", None)
        for side, base, step in (("right", d["right_lo"], 1),
                                 ("left", d["gap_hi"], -1)):
            groups = sorted((g for g in d["groups"] if g["side"] == side),
                            key=lambda g: g["escape_y"])
            for k, g in enumerate(groups):
                g["lane_x"] = base + step * (k + 1) * d["access_pitch"]
    if not share:
        return
    arrays: Dict[int, List[dict]] = {}
    for d in devices:
        if d.get("shared_array") is not None:
            arrays.setdefault(d["shared_array"], []).append(d)
    for members in arrays.values():
        if len(members) < 2:
            continue
        members.sort(key=lambda d: d["box_x"])
        for index, group in enumerate(members[0]["groups"]):
            owner = members[0] if group["side"] == "left" else members[-1]
            lane = owner["groups"][index]["lane_x"]
            for d in members:
                g = d["groups"][index]
                g["lane_x"] = lane
                g["shared_escape_owner"] = owner["dev"]["name"]


def _interval_tracks(intervals: Dict[str, Tuple[int, int]],
                     clearance: int) -> Dict[str, int]:
    tracks: List[int] = []
    assigned = {}
    for net, (lo, hi) in sorted(intervals.items(),
                                key=lambda item: (item[1][0], item[0])):
        track = next((i for i, end in enumerate(tracks)
                      if end + clearance <= lo), len(tracks))
        if track == len(tracks):
            tracks.append(hi)
        else:
            tracks[track] = hi
        assigned[net] = track
    return assigned


def _local_rail_tracks(row: Sequence[dict], bus_x: dict,
                       geo: Geo) -> Dict[str, int]:
    pitch = geo.pitch()
    terminals: Dict[str, List[int]] = {}
    for d in row:
        for g in d["groups"]:
            terminals.setdefault(g["net"], []).append(g["lane_x"])
    intervals = {net: (bus_x.get(net, min(xs) - pitch), max(xs) + pitch)
                 for net, xs in terminals.items()}
    clearance = (2 * max(geo.long_half[2], geo.wire[2] // 2)
                 + geo.metal_space("metal2"))
    return _interval_tracks(intervals, clearance)


def _m4_trunk_envelope(geo: Geo, lower: int = 2, upper: int = 4) -> Tuple[int, int, int]:
    """Fixed-centre stack half-extent, edge spacing and track pitch."""
    prototype = Plan()
    for compact in ((False, True) if lower == 2 else (False,)):
        _via_stack(prototype, "<trunk>", 0, 0, lower, geo, top=upper,
                   compact_terminal=compact)
    # Either island orientation and pad size is legal at the fixed centre.
    half = max([max(geo.wire[upper] // 2, 1)]
               + [abs(v) for shape in prototype.shapes for v in shape["box"]])
    clearance = max(geo.rules_via_space(k) for k in range(lower, upper))
    for k in range(lower, upper + 1):
        layer = f"metal{k}"
        narrow = max([geo.wire[k]] + [min(r["box"][2] - r["box"][0],
                                         r["box"][3] - r["box"][1])
                                     for r in prototype.shapes if r["layer"] == layer])
        spacing = geo.metal_space(layer)
        for rule in geo.rules.get("metal_width_spacing_um", {}).get(k, []):
            if narrow / geo.lam > rule["width_gt_um"]:
                spacing = max(spacing, int(math.ceil(rule["spacing_um"] * geo.lam - 1e-9)))
        clearance = max(clearance, spacing)
    pitch = max(geo.pitch(), 2 * half + clearance)
    return half, clearance, pitch


def _m4_trunk_tracks(row_rails: Sequence[dict], geo: Geo,
                      lower: int = 2, upper: int = 4):
    """Reuse rail interval coloring for complete M4 trunk/via envelopes."""
    half, clearance, pitch = _m4_trunk_envelope(geo, lower, upper)
    ys: Dict[str, List[int]] = {}
    for rails in row_rails:
        for net, y in rails.items():
            ys.setdefault(net, []).append(y)
    intervals = {net: (min(values) - half, max(values) + half)
                 for net, values in ys.items() if len(values) > 1}
    tracks = _interval_tracks(intervals, clearance)
    bus_x = {net: (track + 1) * pitch for net, track in tracks.items()}
    margin = (len(set(tracks.values())) + 3) * pitch if tracks else 0
    return bus_x, margin


def _high_plane_descent(plan: Plan, net: str, x: int, y: int, level: int,
                        geo: Geo, sites: "Sites", dev: dict) -> Tuple[int,int]:
    """Place a complete high-plane descent in actual free vertical space."""
    prototype = Plan()
    _via_stack(prototype,net,0,0,level,geo,top=ROUTE_LEVEL)
    half = max(abs(v) for r in prototype.shapes for v in r["box"])
    ceiling = max(r["box"][3] for r in plan.shapes+plan.device_shapes)
    candidates = {y}
    for shape in prototype.shapes:
        layer,b = shape["layer"],shape["box"]
        zone = (x+b[0],0,x+b[2],ceiling)
        for row in sites.near(layer,zone,geo.spacing_reach(layer)):
            q=row["box"]
            box=(x+b[0],y+b[1],x+b[2],y+b[3])
            spacing=geo.metal_space(layer,box,q)
            if max(q[0]-box[2],box[0]-q[2],0) < spacing:
                candidates.update((q[1]-b[3]-spacing,q[3]-b[1]+spacing))
    wire_half=max(geo.wire[level]//2,half)
    for cy in sorted((v for v in candidates if half <= v <= ceiling-half),
                     key=lambda v:(abs(v-y),v)):
        rows=[dict(r,box=(x+r["box"][0],cy+r["box"][1],
                          x+r["box"][2],cy+r["box"][3])) for r in prototype.shapes]
        # The upper-plane stem physically joins the actual original escape
        # to the relocated stack; its M3 endpoint is propagated to the router.
        if cy != y:
            rows.append({"net":net,"layer":f"metal{level}",
                         "box":(x-wire_half,min(y,cy)-wire_half,
                                x+wire_half,max(y,cy)+wire_half)})
        if all(sites.clear(r["box"],[r["layer"]],None,net) for r in rows):
            for row in rows:
                plan.paint(net,row["layer"],*row["box"])
            return x,cy
    raise Refusal(f"{dev.get('name')}: no full-envelope high-plane descent "
                  f"at x={x} within the existing 0:{ceiling} vertical frame")


def _straight_m3_leg(plan: Plan, net: str, x: int, y0: int, y1: int,
                     geo: Geo, sites: "Sites") -> bool:
    """Realize a straight leg and its M4 landing when their union clears."""
    stack = Plan()
    _via_stack(stack, net, x, y0, 3, geo, top=4, horizontal=True)
    pad = next(r["box"] for r in stack.shapes if r["layer"] == "metal3")
    rail = next(r["box"] for r in stack.shapes if r["layer"] == "metal4")
    if not any(r["net"] == net and r["layer"] == "metal4"
               and r["box"][0] < rail[2] and rail[0] < r["box"][2]
               and r["box"][1] < rail[3] and rail[1] < r["box"][3]
               for r in sites.near("metal4",rail,0)):
        return False
    half = max(geo.wire[3]//2,1)
    for wide in (False,True):
        hx = max(half,x-pad[0]) if wide else half
        hy = max(half,y0-pad[1]) if wide else half
        rows = [{"net":net,"layer":"metal3",
                 "box":(x-hx,min(y0,y1)-hy,x+hx,max(y0,y1)+hy)}]
        rows += [r for r in stack.shapes if not (wide and r["layer"] == "metal3")]
        if all(r["box"][0] >= 0 and r["box"][1] >= 0
               and r["box"][2] <= getattr(plan,"routing_width_limit",math.inf)
               and sites.clear(r["box"],[r["layer"]],None,net) for r in rows):
            for r in rows:
                plan.paint(net,r["layer"],*r["box"])
            return True
    return False


def _route_notch_fills(rows: Sequence[dict], net: str, sites: "Sites",
                       geo: Geo) -> List[dict]:
    """Close small same-net bays formed by a new path's own bends/pads."""
    shadow = Sites([],geo)
    shadow.grid = {key:list(values) for key,values in sites.grid.items()}
    shadow.polygons = sites.polygons
    foreign = Sites([],geo)
    foreign.grid = {key:[r for r in values if r["net"] != net or "lcomp" in r]
                    for key,values in sites.grid.items()}
    foreign.polygons = sites.polygons
    for row in rows:
        shadow.add(row)
    added,queue,seen = [],list(rows),set()
    while queue:
        row=queue.pop()
        if row["layer"] not in ("metal2","metal3"):
            continue
        layer,b=row["layer"],row["box"]
        for other in shadow.near(layer,b,geo.spacing_reach(layer)):
            if other["net"] != net or "lcomp" in other:
                continue
            c=other["box"]
            key=(layer,tuple(sorted((tuple(b),tuple(c)))))
            if key in seen:
                continue
            seen.add(key)
            dx,dy=max(b[0]-c[2],c[0]-b[2],0),max(b[1]-c[3],c[1]-b[3],0)
            spacing=geo.metal_space(layer,b,c)
            if dx and dx < spacing and min(b[3],c[3]) > max(b[1],c[1]):
                gap=(min(b[2],c[2]),max(b[1],c[1]),max(b[0],c[0]),min(b[3],c[3]))
            elif dy and dy < spacing and min(b[2],c[2]) > max(b[0],c[0]):
                gap=(max(b[0],c[0]),min(b[3],c[3]),min(b[2],c[2]),max(b[1],c[1]))
            else:
                continue
            cover=[(max(gap[0],r["box"][0]),max(gap[1],r["box"][1]),
                    min(gap[2],r["box"][2]),min(gap[3],r["box"][3]))
                   for r in shadow.near(layer,gap,0)
                   if r["net"]==net and "lcomp" not in r
                   and r["box"][0]<gap[2] and gap[0]<r["box"][2]
                   and r["box"][1]<gap[3] and gap[1]<r["box"][3]]
            if _rectangle_union_area(cover)==(gap[2]-gap[0])*(gap[3]-gap[1]):
                continue
            # This rectangle is the real metal closing the measured own-net
            # gap. Check all foreign/native conductors; process its remaining
            # own-net bays through this same queue, rather than asking the
            # disconnected-rectangle test to approve a partially filled hull.
            if not foreign.clear(gap,[layer],None,net):
                raise Refusal(f"{net}: local bend notch cannot be filled clear of foreign geometry")
            patch={"net":net,"layer":layer,"box":gap}
            shadow.add(patch);added.append(patch);queue.append(patch)
    return added


def _route_m3_leg(plan: Plan, net: str, x: int, y0: int, y1: int,
                  geo: Geo, sites: "Sites") -> bool:
    """Join an actual escape to its row using local M2/M3 free space.

    Obstacle edges define the rectilinear coordinates; every wire and via
    keeps the source deck's spacing. No native cell geometry is changed.
    """
    import heapq

    if _straight_m3_leg(plan,net,x,y0,y1,geo,sites):
        return True
    rails = [r for r in plan.shapes if r["layer"] == "metal4"
             and r["net"] == net and r["box"][1] <= y0 <= r["box"][3]]
    goal_stack = Plan()
    _via_stack(goal_stack, net, 0, 0, 3, geo, top=4, horizontal=True)
    crossing = Plan()
    _via_stack(crossing, net, 0, 0, 2, geo, top=3)
    prototypes = [crossing.shapes,
                  [dict(r, box=(-r["box"][3], -r["box"][2],
                                 -r["box"][1], -r["box"][0]))
                   for r in crossing.shapes]]
    reach = max(geo.wire[k] + geo.space.get(k, geo.default_space)
                for k in geo.wire)
    pad = max(abs(v) for r in crossing.shapes + goal_stack.shapes
              for v in r["box"])
    limit = getattr(plan, "routing_width_limit", x + reach + pad)
    bounds = (max(pad, x - reach), max(pad, min(y0, y1) - reach),
              min(limit - pad, x + reach), max(y0, y1) + reach)

    def translate(rows, cx, cy):
        return [dict(r, box=(r["box"][0]+cx, r["box"][1]+cy,
                             r["box"][2]+cx, r["box"][3]+cy)) for r in rows]

    def clear(rows):
        return all(r["box"][0] >= 0 and r["box"][1] >= 0
                   and r["box"][2] <= limit
                   and sites.clear(r["box"], [r["layer"]], None, net)
                   for r in rows)

    def wire(plane, ax, ay, bx, by):
        half = max(geo.wire[plane]//2,geo.short_half[3],geo.short_half[4]) if plane == 4 else max(geo.wire[plane]//2,1)
        return {"net": net, "layer": f"metal{plane}",
                "box": (min(ax,bx)-half, min(ay,by)-half,
                        max(ax,bx)+half, max(ay,by)+half)}

    def landing(cx):
        rows = translate(goal_stack.shapes, cx, y0)
        if not rails:
            return None
        anchor = min((max(r["box"][0],min(cx,r["box"][2])) for r in rails),
                     key=lambda v:abs(v-cx))
        # A short interval-colored rail may need a legal extension to reach
        # the free landing beyond a foreign M3 stub. Check and paint it.
        rows.append(wire(4,anchor,y0,cx,y0))
        return rows if clear(rows) else None

    direct = wire(3, x, y1, x, y0)
    end = landing(x) if rails else []
    if clear([direct]) and end is not None:
        for row in [direct] + end:
            plan.paint(net, row["layer"], *row["box"])
        return bool(rails)

    xs, ys = {x}, {y0, y1}
    for plane in (2,3):
        layer = f"metal{plane}"
        for row in sites.near(layer, bounds, geo.spacing_reach(layer)):
            box = row["box"]
            for half in {geo.wire[plane] // 2, geo.short_half[2],
                         geo.long_half[2], geo.long_half[3]}:
                gap = half + geo.spacing_reach(layer)
                xs.update((box[0]-gap, box[2]+gap))
                ys.update((box[1]-gap, box[3]+gap))
    xs = sorted(v for v in xs if bounds[0] <= v <= bounds[2])
    ys = sorted(v for v in ys if bounds[1] <= v <= bounds[3] or v in (y0,y1))
    x_index = {v:i for i,v in enumerate(xs)}
    y_index = {v:i for i,v in enumerate(ys)}
    start = (3, x_index[x], y_index[y1])
    costs, parents = {start: 0}, {}
    queue = [(abs(y1-y0), 0, start)]
    via_cache, goal_cache, edge_cache = {}, {}, {}
    finish, final_stack = None, None
    while queue:
        _, cost, state = heapq.heappop(queue)
        if cost != costs[state]:
            continue
        plane, ix, iy = state
        cx, cy = xs[ix], ys[iy]
        if plane == 3 and cy == y0:
            if not rails and cx == x:
                finish, final_stack = state, []
                break
            if rails:
                if ix not in goal_cache:
                    goal_cache[ix] = landing(cx)
                if goal_cache[ix] is not None:
                    finish, final_stack = state, goal_cache[ix]
                    break
        neighbors = []
        # Whole visible segments are needed beside an existing own-net pad:
        # subdividing its exit makes a temporary gap look like a notch.
        here = wire(plane,cx,cy,cx,cy)["box"]
        own = [r for r in sites.near(f"metal{plane}",here,geo.spacing_reach(f"metal{plane}"))
               if r["net"] == net and "lcomp" not in r
               and box_separation(here,r["box"]) < geo.spacing_reach(f"metal{plane}")]
        moves = {(ix-1,iy),(ix+1,iy),(ix,iy-1),(ix,iy+1)}
        if own:
            moves.update(((xs.index(x),iy),(ix,ys.index(y0))))
            for row in own:
                b = row["box"]
                for half in {geo.wire[plane]//2,geo.short_half[2],geo.long_half[2],geo.long_half[3]}:
                    gap = half + geo.spacing_reach(f"metal{plane}")
                    for vx in (b[0]-gap,b[2]+gap):
                        if vx in x_index:
                            moves.add((x_index[vx],iy))
                    for vy in (b[1]-gap,b[3]+gap):
                        if vy in y_index:
                            moves.add((ix,y_index[vy]))
        moves.discard((ix,iy))
        for nx, ny in moves:
            if not (0 <= nx < len(xs) and 0 <= ny < len(ys)):
                continue
            other = (plane,nx,ny)
            key = tuple(sorted((state,other)))
            if key not in edge_cache:
                row = wire(plane,cx,cy,xs[nx],ys[ny])
                edge_cache[key] = [row] if clear([row]) else None
            if edge_cache[key] is not None:
                neighbors.append((other, abs(xs[nx]-cx)+abs(ys[ny]-cy),
                                  edge_cache[key]))
        key = (ix,iy)
        if key not in via_cache:
            via_cache[key] = next((rows for prototype in prototypes
                                   if clear(rows := translate(prototype,cx,cy))), None)
        if via_cache[key] is not None:
            neighbors.append(((5-plane,ix,iy), 2*geo.pitch(), via_cache[key]))
        for other, distance, rows in neighbors:
            candidate = cost + distance
            if candidate >= costs.get(other, math.inf):
                continue
            costs[other] = candidate
            parents[other] = (state,rows)
            heuristic = abs(ys[other[2]]-y0)
            if not rails:
                heuristic += abs(xs[other[1]]-x)
            heapq.heappush(queue,(candidate+heuristic,candidate,other))
    if finish is None:
        raise Refusal(f"no source-legal local M2/M3 path for {net} "
                      f"from ({x},{y1}) to row {y0} within {bounds}")
    segments = []
    while finish != start:
        finish, rows = parents[finish]
        segments.append(rows)
    realized = [row for group in reversed(segments) for row in group] + final_stack
    realized += _route_notch_fills(realized,net,sites,geo)
    for row in realized:
        plan.paint(net,row["layer"],*row["box"])
    return bool(rails)


def _complementary_groups(devices: Sequence[dict]) -> List[List[str]]:
    """Keep complementary transmission gates and inverter branches local."""
    mos = [d["dev"] for d in devices if d["dev"].get("class") == "mosfet"
           and len(d["dev"]["nets"]) == 4]
    candidates = []
    for i, first in enumerate(mos):
        for j in range(i + 1, len(mos)):
            second = mos[j]
            a, b = first["nets"], second["nets"]
            if a[3] == b[3]:
                continue
            transmission = {a[0], a[2]} == {b[0], b[2]}
            inverter = a[0] == b[0] and a[1] == b[1]
            if transmission or inverter:
                candidates.append((not transmission, j - i, i, j))
    used = set()
    groups = []
    for _, _, i, j in sorted(candidates):
        if i not in used and j not in used:
            groups.append([mos[i]["name"], mos[j]["name"]])
            used.update((i, j))
    return groups


def _access_gap(left: Optional[dict], right: Optional[dict], geo: Geo) -> int:
    """Facing lane offsets plus the painted stack envelopes and deck spacing."""
    pitch = geo.pitch()
    need = 0
    reach = 0
    for device, side in ((left, "right"), (right, "left")):
        if device is None:
            continue
        need += sum(g["side"] == side for g in device["groups"]) * device["access_pitch"]
        for group in device["groups"]:
            level = group["level"] + 1 if group["level"] > ROUTE_LEVEL else ROUTE_LEVEL
            prototype = Plan()
            _via_stack(prototype, "<access>", 0, 0, level, geo, top=ROUTE_LEVEL)
            for shape in prototype.shapes:
                if shape["layer"].startswith("metal"):
                    half = max(abs(shape["box"][0]), abs(shape["box"][2]))
                    reach = max(reach, 2 * half + geo.metal_space(shape["layer"]))
    return max(4 * pitch, need + max(pitch, reach))


def _place_shared_rows(per_dev: Sequence[dict], nets: Sequence[str], geo: Geo,
                       pin_spec: Optional[dict], width_um: float,
                       placement_groups: Sequence[Sequence[str]], *,
                       split_arrays: bool = False, reserve_bus: bool = True,
                       compact_rows: bool = False):
    pitch, width = geo.pitch(), int(width_um * geo.lam)
    high_pitch = (max(list(geo.wire.values())
                      + [2 * v for v in geo.patch.values()])
                  + max(list(geo.space.values()) + [geo.default_space]))
    parent = {d["dev"]["name"]: d["dev"]["name"] for d in per_dev}

    def root(name):
        while parent[name] != name:
            name = parent[name]
        return name

    def join(names):
        names = [n for n in names if n in parent]
        for name in names[1:]:
            parent[root(name)] = root(names[0])

    run: List[dict] = []
    arrays = []
    for d in per_dev:
        key = _shared_capacitor_key(d)
        if run and (key is None or key != _shared_capacitor_key(run[-1])):
            if len(run) > 1:
                arrays.append(run)
            run = []
        if key is not None:
            run.append(d)
    if len(run) > 1:
        arrays.append(run)
    for index, members in enumerate(arrays):
        if not split_arrays:
            join([d["dev"]["name"] for d in members])
        for d in members:
            d["shared_array"] = index
    for group in placement_groups:
        join(group)
    units: Dict[str, List[dict]] = {}
    for d in per_dev:
        units.setdefault(root(d["dev"]["name"]), []).append(d)

    def gap(left, right):
        if (left is not None and right is not None
                and left.get("shared_array") is not None
                and left.get("shared_array") == right.get("shared_array")):
            # The PCells retain a full high-plane wire-plus-space pitch;
            # only the duplicated private descent corridors are removed.
            return max(4 * pitch, high_pitch)
        if compact_rows:
            return _access_gap(left, right, geo)
        lp = left["access_pitch"] if left is not None else pitch
        rp = right["access_pitch"] if right is not None else pitch
        edge = max(lp, rp)
        need = ((sum(g["side"] == "right" for g in left["groups"]) * lp
                 if left is not None else 0)
                + (sum(g["side"] == "left" for g in right["groups"]) * rp
                   if right is not None else 0))
        return max(4 * pitch, 4 * edge, need + 2 * edge)

    margin = 0
    while True:
        rows: List[List[dict]] = [[]]
        order = list(units.values())
        if compact_rows:
            order.sort(key=lambda members: (
                -max(d["bbox"][3] - d["bbox"][1] for d in members),
                min(d.get("shared_array", -1) for d in members)))
        for members in order:
            body = (sum(d["bbox"][2] - d["bbox"][0] for d in members)
                    + sum(gap(a, b) for a, b in zip(members, members[1:])))
            alone = gap(None, members[0]) + body + gap(members[-1], None)
            if alone > width - margin:
                raise Refusal("matching group and its access corridors exceed the row width")
            chosen = None
            candidates = rows if compact_rows else rows[-1:]
            for row in candidates:
                last = row[-1] if row else None
                x = last["right_lo"] if last is not None else 0
                required = gap(last, members[0]) + body + gap(members[-1], None)
                if x + required <= width - margin:
                    chosen = row
                    break
            if chosen is None:
                chosen = []
                rows.append(chosen)
            x = chosen[-1]["right_lo"] if chosen else 0
            for d in members:
                x += gap(chosen[-1] if chosen else None, d)
                d["box_x"] = d["gap_hi"] = x
                x += d["bbox"][2] - d["bbox"][0]
                d["right_lo"] = x
                chosen.append(d)
        row_nets = [[net for net in nets
                     if any(g["net"] == net for d in row for g in d["groups"])]
                    for row in rows]
        shared = [net for net in nets if sum(net in ns for ns in row_nets) > 1]
        need = (len(shared) + 3) * pitch if shared and reserve_bus else 0
        if need <= margin:
            break
        margin = need
    bus_x = {net: (i + 1) * pitch for i, net in enumerate(shared)}
    for d in per_dev:
        for key in ("box_x", "gap_hi", "right_lo"):
            d[key] += margin
    for row in rows:
        _access_lanes(row, share=True)
    y = max([0] + [-box[1] - pitch
                  for spec in (pin_spec or {}).get("ports", {}).values()
                  for _, box in _pin_stack_boxes(
                      0, 0, 2, spec["level"], geo, max(1, spec["cuts"]))[0]])
    row_rails, descriptions = [], []
    for ri, (row, ns) in enumerate(zip(rows, row_nets)):
        tracks = _local_rail_tracks(row, bus_x, geo)
        rails = {net: y + pitch * (tracks[net] + 1) for net in ns}
        row_rails.append(rails)
        low, high, spacing = [], [], geo.default_space
        for d in row:
            low.append(d["cell"]["delta"][1] + d["bbox"][1])
            high.append(d["cell"]["delta"][1] + d["bbox"][3])
            for g in d["groups"]:
                top = g["level"] + 1 if g["level"] > ROUTE_LEVEL else ROUTE_LEVEL
                half = max([geo.wire[k] // 2 for k in range(2, top + 1)]
                           + [geo.long_half[k] for k in range(1, top)])
                low.append(d["cell"]["delta"][1] + g["escape_y"] - half)
                high.append(d["cell"]["delta"][1] + g["escape_y"] + half)
                spacing = max(spacing, *[geo.space.get(k, geo.default_space)
                                        for k in range(2, top + 1)])
        rail_half = max(geo.long_half[2], geo.wire[2] // 2)
        base = max(rails.values()) + rail_half + spacing - min(low)
        for d in row:
            d["row"], d["box_y"] = ri, base
        y = base + max(high) + spacing + rail_half
        descriptions.append({"devices": [d["dev"]["name"] for d in row],
                             "base_lambda": base, "nets": ns,
                             "rail_tracks": len(set(tracks.values()))})
    return rows, row_rails, bus_x, descriptions


def _place_left_right_rows(per_dev: Sequence[dict], nets: Sequence[str], geo: Geo,
                           pin_spec: Optional[dict], width_um: float,
                           placement_groups: Sequence[Sequence[str]]):
    fullspan = [d for d in per_dev if d.get("fullspan_pair")]
    ordinary = [d for d in per_dev if not d.get("fullspan_pair")]
    placement_groups = [*placement_groups, *_complementary_groups(ordinary)]
    columns = {
        "cmim": [d for d in ordinary if d["dev"].get("class") == "capacitor"],
        "ota": [d for d in ordinary if d["dev"].get("class") != "capacitor"],
    }
    if not all(columns.values()) and not fullspan:
        return _place_shared_rows(per_dev, nets, geo, pin_spec, width_um,
                                  placement_groups, split_arrays=True)
    external = {g["net"] for d in columns["cmim"] for g in d["groups"]}
    external.update((pin_spec or {}).get("ports", {}))
    pitch, width = geo.pitch(), int(width_um * geo.lam)
    high_pitch = (max(list(geo.wire.values())
                      + [2 * v for v in geo.patch.values()])
                  + max(list(geo.space.values()) + [geo.default_space]))
    channel = max(4 * pitch, high_pitch)
    by_name = {d["dev"]["name"]: d for d in ordinary}
    parent = {name: name for name in by_name}

    def root(name):
        while parent[name] != name:
            name = parent[name]
        return name

    for group in placement_groups:
        members = [n for n in group if n in parent]
        for name in members[1:]:
            parent[root(name)] = root(members[0])
    units: Dict[str, List[dict]] = {}
    for d in ordinary:
        units.setdefault(root(d["dev"]["name"]), []).append(d)

    def gap(left, right):
        if (left is not None and right is not None
                and _shared_capacitor_key(left) is not None
                and _shared_capacitor_key(left) == _shared_capacitor_key(right)):
            return channel
        return _access_gap(left, right, geo)

    minimum = {name: 0 for name in columns}
    for members in units.values():
        kinds = {"cmim" if d["dev"].get("class") == "capacitor" else "ota"
                 for d in members}
        if len(kinds) != 1:
            raise Refusal("a matching unit spans the CMIM and OTA placement regions")
        kind = next(iter(kinds))
        required = (gap(None, members[0]) + gap(members[-1], None)
                    + sum(d["bbox"][2] - d["bbox"][0] for d in members)
                    + sum(gap(a, b) for a, b in zip(members, members[1:])))
        minimum[kind] = max(minimum[kind], required)
    margin = 0
    while True:
        available = width - margin - channel
        # Keep indivisible matching units and legal access corridors intact.
        # An undersized target must still yield the complete routed frame;
        # its actual extent reports the overflow rather than clipping cells
        # or stopping before the routing geometry can be measured.
        available = max(available, sum(minimum.values()))
        cap_width = max(minimum["cmim"], min(available // 2,
                                             available - minimum["ota"]))
        widths = {"cmim": cap_width, "ota": available - cap_width}
        region_rows = {}
        for name, devices in columns.items():
            if not devices:
                region_rows[name] = []
                continue
            rows, _, _, _ = _place_shared_rows(
                devices, nets, geo, None, widths[name] / geo.lam,
                placement_groups, split_arrays=True, reserve_bus=False, compact_rows=True)
            region_rows[name] = rows
        rows = [[d] for d in fullspan] + [row for name in columns for row in region_rows[name]]
        row_nets = [[net for net in nets
                     if any(g["net"] == net for d in row for g in d["groups"])]
                    for row in rows]
        shared = [net for net in nets if sum(net in ns for ns in row_nets) > 1]
        need = (len(shared) + 3) * pitch if shared else 0
        if need <= margin:
            break
        margin = need

    def place_regions(rows, row_nets, shared, widths, margin, *, final=True):
        # All shared rails are booked from the bank's leftmost possible anchor.
        # Their final interval-colored trunk centres only shorten these spans.
        offsets = {"cmim": margin, "ota": margin + widths["cmim"] + channel,
                   "fullspan": margin}
        region_widths = {**widths, "fullspan": width - margin}
        local_origin = offsets["ota"] if columns["ota"] else margin
        bus_x = {net: pitch if net in external else local_origin + pitch
                 for net in shared}
        for d in fullspan:
            d["placement_region"] = "fullspan"
            d["box_x"] = d["gap_hi"] = margin + gap(None, d)
            d["right_lo"] = d["box_x"] + d["bbox"][2] - d["bbox"][0]
        for name, devices in columns.items():
            for d in devices:
                d["placement_region"] = name
                for key in ("box_x", "gap_hi", "right_lo"):
                    d[key] += offsets[name]
        for row in rows:
            _access_lanes(row, share=True)
        _, _, trunk_pitch = _m4_trunk_envelope(geo, 4, 5)
        local_width = widths["ota"] if columns["ota"] else width - margin
        candidates = set(range(local_origin + trunk_pitch,
                               local_origin + local_width - geo.long_half[4], trunk_pitch))
        targets = {}
        for net in shared:
            if net not in external:
                xs = sorted(g["lane_x"] for d in per_dev for g in d["groups"] if g["net"] == net)
                targets[net] = xs[len(xs) // 2]
        for net in sorted(targets, key=lambda n: (targets[n], n)):
            if not candidates:
                raise Refusal("regional M5 trunk columns exceed the available region")
            x = min(candidates, key=lambda v: (abs(v - targets[net]), v))
            bus_x[net] = x
            candidates.remove(x)

        rail_half = max(geo.short_half[3], geo.short_half[4], geo.wire[4] // 2)
        rail_pitch = 2 * rail_half + geo.metal_space("metal4")
        clearance = 2 * max(geo.long_half[3], geo.long_half[4]) + geo.metal_space("metal4")
        initial_y = max([0] + [-box[1] - rail_pitch
                              for spec in (pin_spec or {}).get("ports", {}).values()
                              for _, box in _pin_stack_boxes(
                                  0, 0, 2, spec["level"], geo,
                                  max(1, spec["cuts"]))[0]])
        cursors = {name: initial_y for name in (*columns, "fullspan")}
        booked = []
        row_rails, descriptions = [], []
        for ri, (row, ns) in enumerate(zip(rows, row_nets)):
            region = row[0]["placement_region"]
            intervals = {}
            for net in ns:
                xs = [g["lane_x"] for d in row for g in d["groups"] if g["net"] == net]
                lo = min(bus_x.get(net, min(xs) - pitch), min(xs) - pitch)
                hi = max(bus_x.get(net, max(xs) + pitch), max(xs) + pitch)
                if net in (pin_spec or {}).get("ports", {}):
                    lo = 0
                intervals[net] = (lo, hi)
            tracks = _interval_tracks(intervals, clearance)
            y = cursors[region]
            # The same normal M4 rails cross the CMIM region on the way to
            # the OTA region. Allocate their tracks jointly; native CMIM
            # plates remain on their original high planes.
            while True:
                after = y
                for net, (lo, hi) in intervals.items():
                    ty = y + rail_pitch * (tracks[net] + 1)
                    for other, ol, oh, oy in booked:
                        if net == other and ty == oy:
                            continue
                        dx = max(lo - oh, ol - hi, 0)
                        if dx < clearance and abs(ty - oy) < rail_pitch:
                            after = max(after, oy + rail_pitch - rail_pitch * (tracks[net] + 1))
                if after == y:
                    break
                y = after
            rails = {net: y + rail_pitch * (tracks[net] + 1) for net in ns}
            row_rails.append(rails)
            booked.extend((net, *intervals[net], rails[net]) for net in ns)
            low, high, spacing = [], [], geo.default_space
            for d in row:
                low.append(d["cell"]["delta"][1] + d["bbox"][1])
                high.append(d["cell"]["delta"][1] + d["bbox"][3])
                for g in d["groups"]:
                    top = g["level"] + 1 if g["level"] > ROUTE_LEVEL else ROUTE_LEVEL
                    half = max([geo.wire[k] // 2 for k in range(2, top + 1)]
                               + [geo.long_half[k] for k in range(1, top)])
                    low.append(d["cell"]["delta"][1] + g["escape_y"] - half)
                    high.append(d["cell"]["delta"][1] + g["escape_y"] + half)
                    spacing = max(spacing, *[geo.space.get(k, geo.default_space)
                                            for k in range(2, top + 1)])
            base = cursors[region] - min(low)
            for d in row:
                d["row"], d["box_y"] = ri, base
            cursors[region] = max(base + max(high), max(rails.values()) + rail_half) + spacing
            if region == "fullspan":
                for name in columns:
                    cursors[name] = cursors[region]
            descriptions.append({"devices": [d["dev"]["name"] for d in row],
                                 "region": region, "base_lambda": base, "nets": ns,
                                 "parallel_pair": list(row[0].get("fullspan_pair", ())),
                                 "rail_tracks": len(set(tracks.values())),
                                 "rail_level": 4,
                                 "rails_lambda": rails,
                                 "rail_intervals_lambda": intervals,
                                 "column_lambda": [offsets[region],
                                                   offsets[region] + region_widths[region]]})
        outer_rails = [{n: y for n, y in rail.items() if n in external}
                       for rail in row_rails]
        local_bus = {n: x for n, x in bus_x.items() if n not in external}
        bus_x, used_margin = _m4_trunk_tracks(outer_rails, geo, lower=4, upper=5)
        shift = used_margin - margin
        bus_x.update({n: x + shift for n, x in local_bus.items()})
        if final:
            for d in fullspan:
                required = gap(None, d) + d["bbox"][2] - d["bbox"][0] + gap(d, None)
                if required > width - used_margin:
                    raise Refusal(
                        "parallel resistor pair access envelope exceeds the full-span width: "
                        f"required={required / geo.lam:g}um "
                        f"available={(width - used_margin) / geo.lam:g}um "
                        f"colored_bank={used_margin / geo.lam:g}um")
        shift = used_margin - margin
        for d in per_dev:
            for key in ("box_x", "gap_hi", "right_lo"):
                d[key] += shift
        for row, description in zip(rows, descriptions):
            _access_lanes(row, share=True)
            description["column_lambda"] = [x + shift for x in description["column_lambda"]]
            for net in description["nets"]:
                xs = [g["lane_x"] for d in row for g in d["groups"] if g["net"] == net]
                lo = min(bus_x.get(net, min(xs) - pitch), min(xs) - pitch)
                hi = max(bus_x.get(net, max(xs) + pitch), max(xs) + pitch)
                if net in (pin_spec or {}).get("ports", {}):
                    lo = 0
                description["rail_intervals_lambda"][net] = (lo, hi)
        return rows, row_rails, bus_x, descriptions

    # The seed determines real y-span concurrency, rather than treating every
    # cross-row net as a simultaneous full-height trunk. Spend that measured
    # bank budget once on grouping-aware rows; this is not a width search.
    # The seed's obsolete one-track-per-net reservation may overflow; it
    # measures concurrency only. Enforce the full-span bound on the final
    # placement after that measured bank budget has been reclaimed.
    rows, row_rails, bus_x, descriptions = place_regions(
        rows, row_nets, shared, widths, margin, final=False)
    margin = min(r["column_lambda"][0] for r in descriptions)
    demand = {}
    for name, devices in columns.items():
        if not devices:
            demand[name] = 0
            continue
        bottom = min(d["box_y"] + d["cell"]["delta"][1] + d["bbox"][1]
                     for d in devices)
        top = max(d["box_y"] + d["cell"]["delta"][1] + d["bbox"][3]
                  for d in devices)
        demand[name] = widths[name] * (top - bottom)
    # Coloring can grow the bank after rows change. Reclaim that measured
    # overrun from the region budget before returning a complete placement.
    # The bank reservation only increases, with a finite number of tracks;
    # the demand ratio and indivisible-unit minima remain fixed.
    while True:
        available = max(width - margin - channel, sum(minimum.values()))
        total = sum(demand.values())
        cap_width = (available * demand["cmim"] // total
                     if total else available // 2)
        cap_width = max(minimum["cmim"], min(cap_width,
                                             available - minimum["ota"]))
        widths = {"cmim": cap_width, "ota": available - cap_width}
        region_rows = {}
        for name, devices in columns.items():
            if not devices:
                region_rows[name] = []
                continue
            region_rows[name], _, _, _ = _place_shared_rows(
                devices, nets, geo, None, widths[name] / geo.lam,
                placement_groups, split_arrays=True, reserve_bus=False, compact_rows=True)
        rows = [[d] for d in fullspan] + [row for name in columns for row in region_rows[name]]
        row_nets = [[net for net in nets
                     if any(g["net"] == net for d in row for g in d["groups"])]
                    for row in rows]
        shared = [net for net in nets if sum(net in ns for ns in row_nets) > 1]
        placed = place_regions(rows, row_nets, shared, widths, margin)
        actual_margin = min(r["column_lambda"][0] for r in placed[3])
        if actual_margin <= margin:
            return placed
        margin = actual_margin


def _series_resistor_pair(devs: Sequence[dict], ports: Sequence[str],
                          cells: Dict[tuple, dict]) -> List[str]:
    """Find the unique identical series divider with an internal midpoint."""
    pairs = []
    for first in devs:
        if first.get("class") != "resistor" or len(first["nets"]) != 3:
            continue
        box = cells[config_key(first)]["bbox"]
        if box[3] - box[1] <= box[2] - box[0]:
            continue
        for second in devs:
            if (second is first or second.get("class") != "resistor"
                    or len(second["nets"]) != 3
                    or config_key(first) != config_key(second)):
                continue
            a, midpoint, bulk = first["nets"]
            if (second["nets"][0] == midpoint
                    and second["nets"][2] == bulk
                    and second["nets"][1] not in (a, midpoint, bulk)
                    and midpoint not in ports):
                pairs.append([first["name"], second["name"]])
    return pairs[0] if len(pairs) == 1 else []


def _r90_cell(cell: dict) -> dict:
    """Counterclockwise native-instance orientation, with unchanged mask shapes."""
    def box(b):
        return (-b[3], b[0], -b[1], b[2])
    bbox = box(cell["bbox"])
    return {**cell, "bbox": bbox, "delta": (-bbox[0], -bbox[1]),
            "rotation": 90,
            "sections": {layer: [box(b) for b in shapes]
                         for layer, shapes in cell["sections"].items()},
            "labels": [{**lab, "x": -lab["y"], "y": lab["x"]}
                       for lab in cell["labels"]]}


def build_plan(devs: Sequence[dict], ports: Sequence[str],
               cells: Dict[tuple, dict], facts: PdkFacts, geo: Geo,
               tap_clear: int, pin_spec: Optional[dict] = None,
               max_row_width_um: float = 1000.0,
               shared_capacitor_escapes: bool = False,
               left_right_regions: bool = False,
               placement_groups: Sequence[Sequence[str]] = (),
               routing_intent=None) -> Plan:
    options = dict(max_row_width_um=max_row_width_um,
                   shared_capacitor_escapes=shared_capacitor_escapes,
                   left_right_regions=left_right_regions,
                   placement_groups=placement_groups)
    if routing_intent is None:
        return _build_plan(devs, ports, cells, facts, geo, tap_clear, pin_spec, **options)
    import analog_routing_intent as intent
    try:
        return intent.build_intent_plan(devs, ports, cells, facts, geo,
                                        tap_clear, pin_spec, routing_intent, options)
    except intent.IntentRefusal as exc:
        raise Refusal(str(exc)) from exc


def _build_plan(devs: Sequence[dict], ports: Sequence[str],
               cells: Dict[tuple, dict], facts: PdkFacts, geo: Geo,
               tap_clear: int, pin_spec: Optional[dict] = None,
               max_row_width_um: float = 1000.0,
               shared_capacitor_escapes: bool = False,
               left_right_regions: bool = False,
               placement_groups: Sequence[Sequence[str]] = ()) -> Plan:
    plan = Plan()
    rail_level = 4 if shared_capacitor_escapes and left_right_regions else 2
    trunk_level = 5 if rail_level == 4 else 4
    plan.rail_level = rail_level
    plan.routing_width_limit = round(max_row_width_um * geo.lam)
    body_tap_contact = body_tap_contact_layer(facts.layers)
    body_tap_metal_contact = body_tap_metal_contact_layer(facts.layers)
    body_tap_local = body_tap_local_layer(facts.layers)
    pitch = geo.pitch()
    pad_half = geo.via_pad[1]
    m1_space = geo.default_space
    hw2 = max(geo.wire[2] // 2, 1)
    hw3 = max(geo.wire[3] // 2, 1)
    min_gap = 4 * pitch

    # ── nets and their rails ──────────────────────────────────────────
    nets: List[str] = []
    for net in list(ports) + [n for d in devs for n in d["nets"]]:
        if net not in nets:
            nets.append(net)
    row_base = pitch * (len(nets) + 24)

    # ── per device: which terminals escape at which height, on which side ──
    parallel_pair = (_series_resistor_pair(devs, ports, cells)
                     if shared_capacitor_escapes and left_right_regions else [])
    per_dev: List[dict] = []
    for dev in devs:
        cell = cells[config_key(dev)]
        if shared_capacitor_escapes and left_right_regions:
            cell = {**cell, "delta": (-cell["bbox"][0], -cell["bbox"][1]),
                    "placement_origin_normalized": True}
        if (shared_capacitor_escapes and left_right_regions
                and dev.get("class") == "resistor"
                and cell["bbox"][3] - cell["bbox"][1] > cell["bbox"][2] - cell["bbox"][0]):
            cell = _r90_cell(cell)
        tmap, ring, unmapped = terminal_map(dev, cell)
        for term in unmapped:
            plan.deviate(dev, "terminal_mapped", 1, 0,
                         f"the gencell emitted no label for {term}; that "
                         f"netlist terminal is not connected in this layout")
        # a label sitting ON the ring layer is the bulk contact, identified
        # per LABEL and not per net: a device whose source and bulk share a
        # net (a diode-tied bias leg does) would otherwise lose its source
        # terminal along with its bulk one.
        ring_labels = [(n, l) for n, labs in tmap.items() for l in labs
                       if ring and l["layer"] == ring]
        plain = [(n, l) for n, labs in tmap.items() for l in labs
                 if not (ring and l["layer"] == ring)]

        groups: List[dict] = []
        by_ny: Dict[tuple, List[dict]] = {}
        for net, lab in plain:
            by_ny.setdefault((net, lab["y"]), []).append(lab)
        for (net, y), glabs in by_ny.items():
            groups.append({"net": net, "y": y, "labels": glabs,
                           "level": min(l["level"] for l in glabs)})

        # A group of ONE contact escapes at its own height. A group of SEVERAL
        # contacts on one row — the fingers of a multi-finger device — must
        # first be tied together, and the strap cannot sit on that row: the
        # other net's fingers are interleaved with it. So it is reserved a
        # height OUTSIDE the device, alternately below and above, one strap
        # per row of its own. Every stub then runs away from the shared
        # contact row in one direction only, which is what keeps a drain
        # strap clear of the source stubs it passes.
        bx1, by1, bx2, by2 = cell["bbox"]
        n_below = n_above = 0
        for g in sorted(groups, key=lambda g: (-len(g["labels"]), g["y"])):
            if len(g["labels"]) == 1:
                g["escape_y"] = g["y"]
                g["strapped"] = False
                continue
            g["strapped"] = True
            if n_below <= n_above:
                n_below += 1
                g["escape_y"] = by1 - n_below * pitch
            else:
                n_above += 1
                g["escape_y"] = by2 + n_above * pitch

        plan.bulk_tap_considered += 1
        if ring_labels:
            plan.bulk_tap_examined += 1
            plan.bulk_tap_searched.append(dev.get("name"))
            plan.bulk_tap_ring_layer[dev.get("name")] = ring or ""
        else:
            # TAPPABLE separates the two zeroes. A device whose gencell child
            # draws two or more of the body-contact types the technology file
            # declares has a body connection distinct from its own signal
            # contacts, so a ring it does not have is a MISS. One that draws
            # fewer has nothing to tap, and its zero is a property of the
            # device. Measured on u_hawaii_adc: every MOS draws 3, every
            # resistor 2, every MiM capacitor 1.
            cands = body_contact_layers(cell)
            plan.bulk_tap_unexamined.append({
                "device": dev.get("name"), "model": dev.get("model"),
                "ring_layer": ring,
                "body_contact_layers": cands,
                "tappable": len(cands) >= 2,
                "reason": ("ring_layer_of identifies no guard-ring layer in "
                           "this gencell's output" if ring is None else
                           f"the gencell emits no terminal label on the "
                           f"guard-ring layer {ring}"),
            })
        if ring_labels:
            others = [(l["x"] - pad_half, l["y"] - pad_half,
                       l["x"] + pad_half, l["y"] + pad_half)
                      for _, l in plain]
            rows = sorted({g["escape_y"] for g in groups})
            forbidden = [(y - pitch + 1, y + pitch - 1) for y in rows]
            best = choose_tap(cell["sections"].get(ring, []), others,
                              forbidden, pad_half)
            if best is None:
                # I5 — a structure that cannot host the connection at all is
                # REFUSED by name, with what was measured, not asserted.
                raise Refusal(
                    f"{dev['name']} ({dev['model']} "
                    f"w={dev['pars'].get('w')}u l={dev['pars'].get('l')}u): "
                    f"its guard ring on layer {ring} offers no position that "
                    f"can host a {2 * pad_half}-lambda bulk tap. The device "
                    f"is legal; the RING is too small to tap.")
            tx, ty, clear, rows_ok = best
            if clear < tap_clear:
                plan.deviate(dev, "bulk_tap_clearance_lambda", tap_clear,
                             clear,
                             f"the best position on the guard ring clears "
                             f"the nearest terminal by {clear} lambda "
                             f"centre-to-centre; the floor is Metal1 space "
                             f"{m1_space} + tap pad {pad_half} + terminal "
                             f"pad {pad_half}. DRAWN and recorded, never "
                             f"refused")
            if not rows_ok:
                plan.deviate(dev, "bulk_tap_row_separation_lambda", pitch, 0,
                             "every position on the guard ring lies in the "
                             "escape band of another terminal row; the tap "
                             "is drawn at the clearest of them")
            direct_m1 = body_tap_direct_m1_layer(facts.layers, ring)
            dev_body_tap_contact = None if direct_m1 else body_tap_contact
            if dev_body_tap_contact is None and direct_m1 is None:
                plan.deviate(
                    dev, "body_tap_contact_layer", 1, 0,
                    "the loaded Magic technology declares no contact joining "
                    "the gencell's local-interconnect residue to metal1; the "
                    "body tap is left unconnected rather than guessed")
            groups.append({"net": ring_labels[0][0], "y": ty,
                           "escape_y": ty, "strapped": False,
                           "labels": [{"x": tx, "y": ty, "level": 1,
                                       "name": "tap"}],
                           "body_tap_contact": dev_body_tap_contact,
                           "body_tap_metal_contact": (None
                                                       if direct_m1
                                                       else body_tap_metal_contact),
                           "body_tap_local": (None if direct_m1
                                               else body_tap_local),
                           "body_tap_direct_m1": direct_m1,
                           "body_tap": True,
                           "level": 1})

        dense_collection = _collect_close_plain_rows(groups, cell["bbox"], geo)
        for g in groups:
            g["access_width"] = _terminal_access_width(g, groups, _net_geo(geo, g["net"]))

        # two groups escaping at one height take opposite sides, so their
        # metal3 runs are on opposite sides of the device and never meet
        for y in sorted({g["escape_y"] for g in groups}):
            row = sorted([g for g in groups if g["escape_y"] == y],
                         key=lambda g: min(l["x"] for l in g["labels"]))
            for idx, g in enumerate(row):
                g["side"] = _body_escape_side(
                    g, cell["bbox"], dense_collection,
                    "left" if idx % 2 == 0 else "right")
                if idx >= 2:
                    plan.deviate(
                        dev, "escape_sides_available", 2, idx + 1,
                        f"{idx + 1} nets escape at height {y}; only two "
                        f"sides exist, so this group shares a side")

        # SAME SIDE, DIFFERENT HEIGHT IS NOT AUTOMATICALLY CLEAR. Opposite
        # sides were the only separation this plan had, and it was applied
        # only to groups at the SAME height. A group of one contact escapes
        # at its own label's height, and a gencell's label rows are on the
        # gencell's grid, not on this generator's: two nets whose contacts
        # sit 47 lambda apart both went left, and their escape wires ran
        # parallel 17 lambda apart against a 21 lambda rule.
        #
        # MEASURED on delta_sigma with the island placer already in: 246
        # M3.b and 125 M2.b left, every one of them two escapes of one
        # device on one side. So the heights on a side are SPREAD to the
        # pitch the deck's own width and spacing require, upward, in the
        # order they already had — an escape never crosses one that started
        # below it, which is the property the lane allocation below rests on.
        # THE WIRE IS NOT THE TALLEST THING AT AN ESCAPE HEIGHT. Spacing the
        # heights by wire-width-plus-space left exactly 20 lambda against a
        # 21 lambda rule wherever the neighbour was a via ISLAND rather than
        # a wire — the island is 48 lambda across its long axis, the wire is
        # 30, and the placer may point either axis along the escape. So the
        # pitch is built from the WIDEST thing this generator paints at a
        # height, which is the island's long side. Measured: the last 18
        # M3.b on delta_sigma, every one of them an island against the
        # escape one slot above it.
        esc_pitch = max(max(geo.wire[k], 2 * geo.long_half[k])
                        + geo.metal_space(f"metal{k}") for k in (2, 3))
        for side in ("left", "right"):
            prev = None
            for g in sorted([g for g in groups if g["side"] == side],
                            key=lambda g: g["escape_y"]):
                if prev is not None and g["escape_y"] - prev < esc_pitch:
                    g["escape_y"] = prev + esc_pitch
                prev = g["escape_y"]
        per_dev.append({"dev": dev, "cell": cell, "groups": groups,
                        "bbox": cell["bbox"],
                        "fullspan_pair": tuple(parallel_pair)
                        if dev["name"] in parallel_pair else ()})

    # ── corridors wide enough for the lanes they must carry ───────────
    n_left = [sum(1 for g in d["groups"] if g["side"] == "left")
              for d in per_dev]
    n_right = [sum(1 for g in d["groups"] if g["side"] == "right")
               for d in per_dev]
    high_pitch = max(list(geo.wire.values()) + [2 * v for v in geo.patch.values()]) \
        + max(list(geo.space.values()) + [geo.default_space])
    for d in per_dev:
        # High-plane terminals still use the original wide escape corridors.
        # Only local low-metal routing can use the smaller low-metal pitch.
        d["access_pitch"] = high_pitch if any(g["level"] > ROUTE_LEVEL
                                             for g in d["groups"]) else pitch
    gap_w = []
    for i in range(len(per_dev) + 1):
        left_pitch = per_dev[i - 1]["access_pitch"] if i > 0 else pitch
        right_pitch = per_dev[i]["access_pitch"] if i < len(per_dev) else pitch
        edge_pitch = max(left_pitch, right_pitch)
        need = (n_right[i - 1] * left_pitch if i > 0 else 0) + \
               (n_left[i] * right_pitch if i < len(per_dev) else 0)
        gap_w.append(max(min_gap, 4 * edge_pitch, need + 2 * edge_pitch))

    if shared_capacitor_escapes:
        placer = _place_left_right_rows if left_right_regions else _place_shared_rows
        placement_rows, row_rails, bus_x, plan.placement_rows = placer(
            per_dev, nets, geo, pin_spec, max_row_width_um, placement_groups)
        plan.shared_escape_arrays = {}
        for d in per_dev:
            if d.get("shared_array") is not None:
                plan.shared_escape_arrays.setdefault(d["shared_array"], []).append(
                    d["dev"]["name"])
    else:
        # Keep each device's existing access corridors intact; wrap only between
        # devices. Each row gets rails for its OWN nets, not the whole block.
        width_limit = int(max_row_width_um * geo.lam)
        if width_limit <= 0:
            raise Refusal("row width must be positive")
        placement_rows = [[]]
        x = 0
        for i, d in enumerate(per_dev):
            width = d["bbox"][2] - d["bbox"][0]
            if placement_rows[-1] and x + gap_w[i] + width + gap_w[i + 1] > width_limit:
                placement_rows.append([])
                x = 0
            if gap_w[i] + width + gap_w[i + 1] > width_limit:
                raise Refusal("device and its access corridors exceed the row width")
            x += gap_w[i]
            d["box_x"] = x
            d["gap_hi"] = x
            x += width
            d["right_lo"] = x
            placement_rows[-1].append(d)

        row_nets = [[net for net in nets if any(g["net"] == net for d in row for g in d["groups"])]
                    for row in placement_rows]
        shared = [net for net in nets if sum(net in ns for ns in row_nets) > 1]
        # Metal4 trunks live left of every row and its access corridors. Metal2
        # row rails cross trunks without contact except at their own via stack.
        bus_x = {net: (i + 1) * pitch for i, net in enumerate(shared)}
        margin = (len(shared) + 3) * pitch if shared else 0
        # The complete pin stack can extend below the first low-metal rail.
        y = max([0] + [-box[1] - pitch
                      for spec in (pin_spec or {}).get("ports", {}).values()
                      for _, box in _pin_stack_boxes(
                          0, 0, 2, spec["level"], geo,
                          max(1, spec["cuts"]))[0]])
        row_rails = []
        for ri, (row, ns) in enumerate(zip(placement_rows, row_nets)):
            rails, rail_growth = _row_rail_centres(ns, y, pitch, geo)
            row_rails.append(rails)
            base = y + pitch * (len(ns) + 24) + rail_growth
            for d in row:
                d["row"] = ri
                d["box_y"] = base
                for key in ("box_x", "gap_hi", "right_lo"):
                    d[key] += margin
            height = max([d["cell"]["delta"][1] + max(d["bbox"][3],
                          max([g["escape_y"] for g in d["groups"]] + [0])) for d in row] + [0])
            y = base + height + 4 * pitch
        plan.placement_rows = [{"devices": [d["dev"]["name"] for d in row],
                                "base_lambda": row[0]["box_y"] if row else 0,
                                "nets": ns} for row, ns in zip(placement_rows, row_nets)]

    # ── the layout pass, in the order Magic will execute it ───────────
    for i, d in enumerate(per_dev):
        plan.tcl.append(f"box {d['box_x']} {d['box_y']} "
                        f"{d['box_x']} {d['box_y']}")
        d["origin"] = (d["box_x"] + d["cell"]["delta"][0],
                       d["box_y"] + d["cell"]["delta"][1])
        if d["cell"].get("rotation") == 90 or d["cell"].get("placement_origin_normalized"):
            # probe() saved this exact PCell; use Magic's ordinary instance
            # orientation and explicit child-origin placement, not new masks.
            child = d["cell"]["cell"]
            ox, oy = d["origin"]
            orientation = "270 " if d["cell"].get("rotation") == 90 else ""
            plan.tcl.extend([
                f"set a5_rotated_instance [getcell {child} {orientation}child 0 0 parent {ox} {oy}]",
                "select cell $a5_rotated_instance", f"identify d{i}", "select clear"])
        else:
            plan.tcl.append(gencell_call(d["dev"], f"d{i}", facts))

    comp_cache: Dict[int, Dict[Tuple[str, int], int]] = {}
    for d in per_dev:
        ox, oy = d["origin"]
        cell = d["cell"]
        if id(cell) not in comp_cache:
            comp_cache[id(cell)] = cell_components(cell)
        comps = comp_cache[id(cell)]
        name = d["dev"]["name"]
        rows: List[dict] = []
        for layer, rects in sorted(device_planes(cell).items()):
            for j, r in enumerate(rects):
                c, lc = comps.get((layer, j), (-1, -1))
                rows.append(
                    {"net": f"<device {name}>", "layer": layer,
                     "comp": (name, c), "lcomp": (name, layer, lc),
                     "box": (ox + r[0], oy + r[1], ox + r[2], oy + r[3])})
        d["rows"] = rows
        plan.device_shapes.extend(rows)
        for g in d["groups"]:
            g["abs_labels"] = [(ox + l["x"], oy + l["y"], l["level"])
                               for l in g["labels"]]
            g["abs_escape_y"] = oy + g["escape_y"]

    if getattr(geo, "intent_strict", False):
        plan.intent_placed = per_dev

    # The index is built ONCE, after every device is placed and before a
    # single wire is drawn: the routing runs closest to the devices, and a
    # placer that cannot see them places into them.
    sites = Sites(plan.device_shapes, geo)
    plan.sites = sites
    routing_geo = geo
    if rail_level == 4:
        for net, bx in bus_x.items():
            geo = _net_geo(routing_geo, net)
            ys = [r[net] for r in row_rails if net in r]
            half = max(geo.wire[5] // 2, 1)
            plan.paint(net, "metal5", bx - half, min(ys), bx + half, max(ys))
        for row, rails in zip(placement_rows, row_rails):
            for net, ty in rails.items():
                geo = _net_geo(routing_geo, net)
                xs = [g["lane_x"] for d in row for g in d["groups"] if g["net"] == net]
                lo = min(bus_x.get(net, min(xs) - pitch), min(xs) - pitch)
                hi = max(bus_x.get(net, max(xs) + pitch), max(xs) + pitch)
                if net in ports:
                    lo = 0
                half = max(geo.wire[4]//2,geo.short_half[3],geo.short_half[4])
                plan.paint(net, "metal4", lo, ty-half, hi, ty+half)
        for rails in row_rails:
            for net,ty in rails.items():
                geo = _net_geo(routing_geo, net)
                if net in bus_x:
                    _via_stack(plan,net,bus_x[net],ty,4,geo,top=5,sites=sites,
                               search_lambda=0,horizontal=True,join_levels=(4,5))

    # What the gencells leave unrouted and too small: planned and reserved
    # now, painted after the routing (see `floating_metal_patches`).
    geo = routing_geo
    patches = floating_metal_patches(plan, per_dev, geo, sites)

    if not shared_capacitor_escapes:
        # Lanes are handed out in order of the height they come from: the lane
        # nearest the device serves the LOWEST escape. An escape therefore never
        # crosses the lane of an escape that started below it, and the lane of an
        # escape that started above it stops short of this one's height.
        for d in per_dev:
            for side, base, step in (("right", d["right_lo"], 1),
                                     ("left", d["gap_hi"], -1)):
                gs = sorted([g for g in d["groups"] if g["side"] == side],
                            key=lambda g: g["abs_escape_y"])
                for k, g in enumerate(gs):
                    g["lane_x"] = base + step * (k + 1) * d["access_pitch"]

    # Reserve every collected terminal's M3 access before lowering the
    # collection strap to M2. Later islands must see all neighbouring stubs.
    for d in per_dev:
        for g in d["groups"]:
            if not g["strapped"]:
                continue
            geo = _net_geo(routing_geo, g["net"])
            hw2, hw3 = max(geo.wire[2] // 2, 1), max(geo.wire[3] // 2, 1)
            endpoints = []
            ey = g["abs_escape_y"]
            for lx, ly, level in g["abs_labels"]:
                fr = friendly_conductor(d["rows"], f"metal{level}", lx, ly,
                                        reach=geo.default_space)
                cx, cy = _via_stack(
                    plan, g["net"], lx, ly, level, geo, top=ROUTE_LEVEL,
                    sites=sites, friendly=fr, dev=d["dev"],
                    compact_terminal=g["access_width"] < geo.wire[3])
                _paint_terminal_stub(plan, g, d, cx, cy, ey, geo)
                endpoints.append((cx, ey))
            g["stub_endpoints"] = endpoints

    pending_legs = []
    for d in per_dev:
        for g in d["groups"]:
            net, ey, lane = g["net"], g["abs_escape_y"], g["lane_x"]
            geo = _net_geo(routing_geo, net)
            hw2, hw3 = max(geo.wire[2] // 2, 1), max(geo.wire[3] // 2, 1)
            carry_level = ROUTE_LEVEL
            tap_contact = g.get("body_tap_contact")
            tap_metal_contact = g.get("body_tap_metal_contact")
            tap_local = g.get("body_tap_local")
            if tap_contact:
                tx, ty, _ = g["abs_labels"][0]
                # The gencell's body label is on a device-contact layer whose
                # local-interconnect residue is already present in the child.
                # Paint only the PDK-derived local-to-metal1 contact here;
                # `_via_stack` then carries that conductor through metal1/2/3.
                hp = geo.via_pad[1]
                if tap_local:
                    plan.paint(net, tap_local, tx - hp, ty - hp,
                               tx + hp, ty + hp)
                plan.paint(net, tap_contact, tx - hp, ty - hp,
                           tx + hp, ty + hp)
                if tap_metal_contact:
                    plan.paint(net, tap_metal_contact, tx - hp, ty - hp,
                               tx + hp, ty + hp)
            if g["strapped"]:
                xs = []
                landing_boxes = []
                for sx, sy in g["stub_endpoints"]:
                    first_paint = len(plan.shapes)
                    cx, cy = _via_stack(plan, net, sx, sy, 3, geo, top=2,
                                        sites=sites, dev=d["dev"])
                    landing_boxes.extend(
                        r["box"] for r in plan.shapes[first_paint:]
                        if r["layer"] == "metal2")
                    plan.paint(net, "metal3", min(sx, cx) - hw3, sy - hw3,
                               max(sx, cx) + hw3, sy + hw3)
                    plan.paint(net, "metal3", cx - hw3, min(sy, cy) - hw3,
                               cx + hw3, max(sy, cy) + hw3)
                    xs.append(cx)
                    plan.paint(net, "metal2", cx - hw2, min(cy, ey) - hw2,
                               cx + hw2, max(cy, ey) + hw2)
                plan.paint(
                    net, "metal2",
                    min([min(xs) - hw2] + [b[0] for b in landing_boxes]),
                    min([ey - hw2] + [b[1] for b in landing_boxes]),
                    max([max(xs) + hw2] + [b[2] for b in landing_boxes]),
                    max([ey + hw2] + [b[3] for b in landing_boxes]))
                joint = max(xs) if g["side"] == "right" else min(xs)
            elif g["level"] > ROUTE_LEVEL:
                # THE TERMINAL IS DELIVERED ABOVE THE ROUTING LAYER, and
                # every plane between the two is the DEVICE'S OWN.
                #
                # MEASURED on u_hawaii_adc (ihp-sg13g2, image 0.3.46). A MiM
                # capacitor hands its top plate over on metal6 and its
                # bottom plate on metal5, and the bottom plate is one
                # rectangle covering the WHOLE device. A stack dropped at
                # the top-plate terminal to come down to metal3 therefore
                # paints this net's metal5 island directly onto the other
                # terminal's plate: the two plates become one conductor, the
                # capacitor is shorted, and the sign-off LVS answers
                # `mismatch`. The island placer cannot rescue it — the plate
                # is 1120 lambda across and no position within
                # `ISLAND_SEARCH_LAMBDA` of the terminal is off it. The same
                # descent puts a via4 on the plate, which this PDK's deck
                # forbids outright (`spacing mimcap via4/m5`, 8 of them on
                # `delta_sigma` under Magic).
                #
                # So a terminal delivered above the routing layer LEAVES on
                # its own plane first and comes down at its lane, which is
                # outside the device by construction. Nothing here names a
                # device, a layer or a PDK: the level is the one the PDK's
                # layer table reported for the type the label sits on, and a
                # terminal at or below the routing layer is untouched.
                lx, ly, level = g["abs_labels"][0]
                esc, ex, ey0 = level, lx, ly
                sect = g["labels"][0].get("layer", "")
                if facts.layers is not None \
                        and facts.layers.device_electrode_contact(sect) \
                        and (level + 1) in geo.wire:
                    # AND WHEN THE PLANE IT ARRIVES ON IS THE DEVICE'S OWN
                    # ELECTRODE, IT GOES UP ONE MORE BEFORE IT LEAVES.
                    #
                    # A contact IS its residues, so this terminal's metal
                    # has exactly the electrode's footprint; a wire on that
                    # plane taken out of the contact crosses the
                    # electrode's edge, and that is the geometry a PDK
                    # writes an electrode-spacing rule about. MEASURED on a
                    # two-cell fixture (the PDK's own gencell child plus one
                    # painted stub, magic `drc style drc(full)`): the child
                    # alone 0, the contact covered but not left 0, a stub
                    # from the contact's own edge 1, from the plate centre
                    # 1, over the whole plate 4 — and the contact-sized pad
                    # plus one via up plus a stub on the plane ABOVE, 0. The
                    # rule is `analog_a5_pdk_device_limits.LayerIdentity.
                    # device_electrode_contact` and it names no device.
                    esc = level + 1
                    fr = friendly_conductor(d["rows"], f"metal{level}",
                                            lx, ly, reach=geo.default_space)
                    ex, ey0 = _via_stack(plan, net, lx, ly, level, geo,
                                         top=esc, sites=sites, friendly=fr,
                                         dev=d["dev"])
                hwt = max(geo.wire[esc] // 2, 1)
                plan.paint(net, f"metal{esc}",
                           min(ex, lane) - hwt, ey0 - hwt,
                           max(ex, lane) + hwt, ey0 + hwt)
                if (g.get("shared_escape_owner") is not None
                        and g["shared_escape_owner"] != d["dev"]["name"]):
                    # The common high-plane bus reaches the edge member's
                    # descent. Keep every PCell and its native plate distinct.
                    continue
                if rail_level == 4:
                    cx,cy = _high_plane_descent(plan,net,lane,ey0,esc,geo,sites,d["dev"])
                    ey = cy
                else:
                    cx,cy = _via_stack(plan,net,lane,ey0,esc,geo,
                                       top=ROUTE_LEVEL,sites=sites,dev=d["dev"])
                    if cy != ey:
                        plan.paint(net,"metal3",cx-hw3,min(cy,ey)-hw3,
                                   cx+hw3,max(cy,ey)+hw3)
                joint = cx
            else:
                lx, ly, level = g["abs_labels"][0]
                fr = friendly_conductor(d["rows"], f"metal{level}", lx, ly,
                                        reach=geo.default_space)
                if g.get("body_tap") and rail_level == 4:
                    for carry_level in (2, ROUTE_LEVEL):
                        try:
                            cx, cy = _via_stack(
                                plan, net, lx, ly, level, geo, top=carry_level,
                                sites=sites, friendly=fr, dev=d["dev"],
                                exit_path=(lane, ey, hw2 if carry_level == 2 else hw3))
                            break
                        except Refusal:
                            if carry_level == ROUTE_LEVEL:
                                raise
                else:
                    cx, cy = _via_stack(plan, net, lx, ly, level, geo,
                                        top=ROUTE_LEVEL, sites=sites, friendly=fr, dev=d["dev"],
                                        exit_path=(lane, ey, hw3)
                                        if g.get("body_tap") and any(
                                            p["strapped"] for p in d["groups"]
                                            if not p.get("body_tap")) else None)
                joint = cx
                if cy != ey:
                    # a metal3 jog back to the escape height. Metal3 is the
                    # one routed layer no gencell in this PDK paints, so the
                    # jog is free of the geometry the island had to leave —
                    # and keeping the escape at its own height is what stops
                    # one moved island from re-ordering every lane.
                    half = hw2 if carry_level == 2 else hw3
                    plan.paint(net, f"metal{carry_level}", cx - half, min(cy, ey) - half,
                               cx + half, max(cy, ey) + half)
            # Collections cross neighbouring M3 stubs on M2, then rise at
            # the already allocated lane. Singles retain their M3 escape.
            esc_layer, esc_half = (("metal2", hw2) if g["strapped"] or carry_level == 2
                                   else ("metal3", hw3))
            plan.paint(net, esc_layer, min(joint, lane) - esc_half,
                       ey - esc_half, max(joint, lane) + esc_half,
                       ey + esc_half)
            descent_x, descent_y = lane, ey
            if g["strapped"] or carry_level == 2:
                descent_x, descent_y = _via_stack(
                    plan, net, lane, ey, 2, geo, top=3, sites=sites,
                    join_levels=(2,) if rail_level == 4 else ())
            ry = row_rails[d["row"]][net]
            if rail_level == 4:
                if descent_x != lane:
                    bridge = (min(lane,descent_x)-hw3, ry-hw3, max(lane,descent_x)+hw3, ry+hw3)
                    if not sites.clear(bridge, ["metal4"], None, net):
                        raise Refusal(f"moved {net} landing cannot join its source M4 rail")
                    plan.paint(net, "metal4", *bridge)
                pending_legs.append((net, descent_x, ry, descent_y))
            else:
                plan.paint(net, "metal3", lane - hw3, ry, lane + hw3, ey)
                _via_stack(plan, net, lane, ry, 3, geo, top=rail_level, sites=sites)

    # All actual horizontal terminal escapes are present before a vertical
    # leg is routed. No predicted body plane is inserted as an obstacle.
    unresolved = [(net,lane,ry,ey) for net,lane,ry,ey in pending_legs
                  if not _straight_m3_leg(plan,net,lane,ry,ey,_net_geo(routing_geo, net),sites)]
    for net, lane, ry, ey in sorted(unresolved,key=lambda v:abs(v[2]-v[3])):
        geo = _net_geo(routing_geo, net)
        if not _route_m3_leg(plan, net, lane, ry, ey, geo, sites):
            _via_stack(plan, net, lane, ry, 3, geo, top=rail_level,
                       sites=sites, horizontal=True, join_levels=(3,4))

    plan.island_patches = commit_metal_patches(plan, patches, sites,
                                               len(per_dev))

    # ── one metal2 rail per net, and a label on each declared port ──────
    rail_box: Dict[str, Tuple[int, int, int, int]] = {}
    compact_bus = shared_capacitor_escapes and left_right_regions
    if compact_bus and rail_level != 4:
        # Fixed-centre via sites must see every trunk before they are drawn.
        for net, bx in bus_x.items():
            geo = _net_geo(routing_geo, net)
            ys = [r[net] for r in row_rails if net in r]
            half = max(geo.wire[trunk_level] // 2, 1)
            plan.paint(net, f"metal{trunk_level}", bx - half, min(ys), bx + half, max(ys))
    for row, rails in zip(placement_rows, row_rails):
        for net, ty in rails.items():
            geo = _net_geo(routing_geo, net)
            xs = [g["lane_x"] for d in row for g in d["groups"] if g["net"] == net]
            lo = min(bus_x.get(net, min(xs) - pitch), min(xs) - pitch)
            hi = max(bus_x.get(net, max(xs) + pitch), max(xs) + pitch)
            if rail_level == 4 and net in ports:
                lo = 0
            rail_half = (max(geo.wire[4]//2,geo.short_half[3],geo.short_half[4])
                         if rail_level == 4 else _rail_half(geo, rail_level))
            if rail_level != 4:
                plan.paint(net, f"metal{rail_level}", lo, ty - rail_half, hi, ty + rail_half)
            rail_box.setdefault(net, (lo, ty - rail_half, hi, ty + rail_half))
            if net in bus_x and rail_level != 4:
                _via_stack(plan, net, bus_x[net], ty, rail_level, geo, top=trunk_level, sites=sites,
                           search_lambda=0 if compact_bus else ISLAND_SEARCH_LAMBDA,
                           horizontal=rail_level == 4,
                           join_levels=(rail_level,trunk_level) if rail_level == 4 else ())
    for net, bx in bus_x.items():
        geo = _net_geo(routing_geo, net)
        if compact_bus:
            continue
        ys = [r[net] for r in row_rails if net in r]
        half = max(geo.wire[4] // 2, 1)
        plan.paint(net, "metal4", bx - half, min(ys), bx + half, max(ys))
    plan.rail_box = rail_box
    plan.row_rails = row_rails
    for net, box in rail_box.items():
        if net not in ports or not pin_spec:
            plan.ports.append((net, box[0] + pitch, (box[1] + box[3]) // 2))

    geo = routing_geo
    plan.row_base = placement_rows[0][0]["box_y"] if per_dev else row_base
    plan.port_nets = [n for n in nets if n in ports]
    if pin_spec:
        top_y = max([r["box"][3] for r in plan.shapes]
                    + [r["box"][3] for r in plan.device_shapes]
                    + [d["origin"][1] + d["cell"]["bbox"][3]
                       for d in per_dev] + [0])
        _draw_pins(plan, [n for n in ports if n in rail_box], rail_box,
                   pin_spec, geo, sites, top_y, pitch)
    return plan


# ──────────────────────────────────────────────────────────────────────
# 6b. the macro's pins — what the abstract is placed and powered by
# ──────────────────────────────────────────────────────────────────────
# THE DEFECT THIS CLOSES, MEASURED (u_hawaii_adc, ihp-sg13g2, vibeic-eda
# 0.3.79). Each declared port used to be labelled at a ZERO-AREA point on its
# metal2 rail, the point where the rail's via landing sits. Magic moved the
# label onto the via it sat on (DBPickLabelLayer), the GDS writer emits a pin
# boundary only for a label with area (CalmaWrite.c), and a GDS read turns
# text into a port only from a pin boundary (CalmaRdpt.c) — so the A8
# abstract, written by `gds read` + `lef write`, had SIZE and OBS and ZERO
# pins, on both blocks. A macro with no pins cannot be connected at all.
#
# The rule the pins follow now (analog decision q2-pin-layer):
#   * every declared port is a RECTANGULAR label on PURE routing metal —
#     never a point, never a cut layer, never the lowest metal;
#   * a signal port is a vertical stub on the lowest vertical routing layer
#     above this generator's own routing that is not a PDN strap layer,
#     running down to the macro's rail-side (bottom) boundary, so a router
#     reaches it from outside without crossing the obstruction;
#   * a supply port is a full-height stripe on the vertical layer of the
#     PDK's top strap pair, which is where the power grid's straps cross it.
# Which layers those are is read from the PDK's tech LEF (`pin_layers`); no
# layer is named here.
def tech_lef_layers(text: str) -> List[dict]:
    """`{name, type, direction, pitch, width, dc_density}` for every ROUTING and
    CUT layer of a tech LEF, in declaration order (bottom to top). Pure LEF
    grammar; an unparseable text gives `[]`, which callers read as ABSENT."""
    out: List[dict] = []
    cur: Optional[dict] = None
    for raw in (text or "").splitlines():
        s = raw.split("#", 1)[0].strip()
        m = re.match(r"^LAYER\s+(\S+)\s*$", s)
        if m:
            cur = {"name": m.group(1), "type": "", "direction": "",
                   "pitch": None, "width": None, "dc_density": None,
                   "resistance": None}
            out.append(cur)
            continue
        if cur is None:
            continue
        if re.match(r"^END\s+" + re.escape(cur["name"]) + r"\s*$", s):
            cur = None
            continue
        tok = s.rstrip(";").split()
        if not tok:
            continue
        key = tok[0].upper()
        try:
            if key == "TYPE" and len(tok) > 1 and not cur["type"]:
                cur["type"] = tok[1].upper()
            elif key == "DIRECTION" and len(tok) > 1 and not cur["direction"]:
                cur["direction"] = tok[1].upper()
            elif key == "PITCH" and len(tok) > 1 and cur["pitch"] is None:
                cur["pitch"] = float(tok[1])
            elif key == "WIDTH" and len(tok) == 2 and cur["width"] is None:
                cur["width"] = float(tok[1])
            elif key == "RESISTANCE" and len(tok) > 1 and cur["resistance"] is None:
                cur["resistance"] = float(tok[2] if tok[1].upper() == "RPERSQ" else tok[1])
            elif key == "DCCURRENTDENSITY" and len(tok) > 2 \
                    and tok[1].upper() == "AVERAGE" \
                    and cur["dc_density"] is None:
                cur["dc_density"] = float(tok[2])
        except ValueError:
            continue
    return [r for r in out if r["type"] in ("ROUTING", "CUT")]


def pin_layers(lef_layers: Sequence[dict], wired: Sequence[int],
               magic_layers: Optional["_lim.LayerIdentity"] = None
               ) -> Tuple[Optional[int], Optional[int], dict]:
    """(signal level, supply level, basis) from the tech LEF's layer table.

    Level k is the k-th ROUTING layer, which is Magic's `metal{k}` — the
    numbering this emitter already routes by. `wired` is the set of levels
    this generator can size (its deck read).

    SUPPLY: the vertical layer of the top two routing layers — the pair a
    power grid straps with, so a full-height stripe there is crossed by the
    other strap layer of the pair.
    SIGNAL: the lowest VERTICAL routing layer above ROUTE_LEVEL (so none of
    this generator's own lanes and rails are on it) that is not one of those
    two strap layers. Vertical, because the pin sits on the bottom edge and is
    approached along the layer's preferred direction.
    If there is no such vertical layer, a HORIZONTAL layer at ROUTE_LEVEL
    may carry a side-facing pin via an extension of the existing metal2 rail.
    None for either means the LEF does not offer one; the caller records it."""
    routing = [r for r in lef_layers if r["type"] == "ROUTING"]
    # The LEF may list a local-interconnect routing layer before the first
    # Magic ``metal1`` alias.  It is electrically real, but it is not the
    # ``metal1`` that the existing A5 writer paints.  Use the Magic
    # technology's own aliases to align the LEF rows with the writer's
    # ``metalN`` levels; only a leading run before the first matched alias is
    # removed.  Later unmatched rows (for example vendor top-metal aliases)
    # remain visible to the existing strap selection instead of being guessed
    # away.
    if magic_layers is not None:
        aliases = set()
        for alias, canonical in magic_layers.canon.items():
            plane = magic_layers.plane_of.get(canonical, "")
            if re.fullmatch(r"metal\d+", str(plane), re.IGNORECASE):
                aliases.add(str(alias).lower())
        first = next((i for i, row in enumerate(routing)
                      if str(row.get("name", "")).lower() in aliases), None)
        if first:
            dropped = routing[:first]
            routing = routing[first:]
        else:
            dropped = []
    else:
        dropped = []
    lvl = {i + 1: r for i, r in enumerate(routing)}
    top2 = sorted(lvl)[-2:]
    supply = next((k for k in sorted(top2, reverse=True)
                   if lvl[k]["direction"] == "VERTICAL" and k in wired), None)
    signal = next((k for k in sorted(lvl)
                   if k > ROUTE_LEVEL and k not in top2 and k in wired
                   and lvl[k]["direction"] == "VERTICAL"), None)
    if signal is None:
        # A downward signal stub on metal2 crosses the other metal2 rails.
        # A horizontal layer can instead face the side boundary, reached by
        # extending that port's own metal2 rail on its existing row.  Keep
        # the strap pair reserved and derive the direction from the same LEF.
        signal = next((k for k in sorted(lvl)
                       if k >= ROUTE_LEVEL and k not in top2 and k in wired
                       and lvl[k]["direction"] == "HORIZONTAL"), None)
    basis = {"routing_layers": [r["name"] for r in routing],
             "strap_pair": [lvl[k]["name"] for k in top2],
             "signal_layer": lvl[signal]["name"] if signal else None,
             "supply_layer": lvl[supply]["name"] if supply else None}
    if dropped:
        basis["leading_non_magic_routing_layers"] = [r["name"] for r in dropped]
    return signal, supply, basis


#: the block's declared rail ROLE -> the pin USE it is labelled with. The
#: same vocabulary A8's `annotate_pg_pins` reads, so both ends agree.
RAIL_ROLE_USE = {"vdd": "power", "vcc": "power", "vpwr": "power",
                 "vss": "ground", "gnd": "ground", "vgnd": "ground"}

_CURRENT_UNIT_MA = {"a": 1e3, "ma": 1.0, "ua": 1e-3, "µa": 1e-3,
                    "μa": 1e-3, "na": 1e-6}


def declared_current_ma(spec: Optional[dict]) -> Tuple[Optional[float], str]:
    """The largest current the block's A1 spec declares, in mA, and the row
    it came from — or (None, reason).

    A spec row states a current for the BLOCK, not for a port: nothing in the
    spec says which port carries `iout`. So the largest declared current is the
    bound every port is sized for — a port cannot be sized for a smaller
    current than one the block declares without knowing it does not carry it.
    The row's `max` is used where it has one, else its `target`."""
    best: Tuple[Optional[float], str] = (None, "")
    for row in (spec or {}).get("specs") or []:
        unit = str(row.get("unit") or "").strip().lower().replace(" ", "")
        mult = _CURRENT_UNIT_MA.get(unit)
        if mult is None:
            continue
        for field in ("max", "target"):
            v = row.get(field)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                ma = float(v) * mult
                if best[0] is None or ma > best[0]:
                    best = (ma, f"spec.json `{row.get('name')}`.{field} = "
                                f"{v} {row.get('unit')}")
                break
    if best[0] is None:
        return None, "the block spec declares no current"
    return best


def pin_spec_for(ports: Sequence[str], rails: Optional[dict],
                 spec: Optional[dict], facts: "PdkFacts", geo: "Geo"
                 ) -> Tuple[Optional[dict], dict]:
    """What every declared port becomes as a pin: its layer, USE, width and
    cuts per via, each with the source it came from. (None, basis) when the
    tech LEF offers no layer to put it on — recorded, never guessed."""
    basis: dict = {"tech_lef": facts.sources.get("tech_lef"),
                   "tech_lef_sha256": facts.tech_lef_sha256,
                   "core_pg": dict(facts.core_pg)}
    if not facts.tech_lef:
        basis["result"] = "NOT_DETERMINED"
        basis["reason"] = ("no tech LEF was readable, so the routing layers, "
                           "their directions and the PDK's strap layers are "
                           "unknown; the ports keep their rail labels")
        return None, basis
    signal, supply, lb = pin_layers(facts.tech_lef, sorted(geo.wire),
                                    facts.layers)
    basis.update(lb)
    # the PDK's own layer table, as read, so a reader of the abstract (the A8
    # gate) can ask the same PDN planner PnR uses without the PDK on its host
    basis["tech_lef_layers"] = [dict(r) for r in facts.tech_lef]
    routing = [r for r in facts.tech_lef if r["type"] == "ROUTING"
               and r["name"] in lb["routing_layers"]]
    # The cut BETWEEN routing layers k and k+1 is Magic's `via{k}`: the CUT
    # the LEF declares after its k-th ROUTING layer. A cut before the first
    # routing layer (the device contact) is no via of this stack.
    cut_of: Dict[int, dict] = {}
    seen = -len(lb.get("leading_non_magic_routing_layers", []))
    for r in facts.tech_lef:
        if r["type"] == "ROUTING":
            seen += 1
        elif seen > 0 and seen not in cut_of:
            cut_of[seen] = r
    if rails is None:
        basis["pin_roles_source"] = "absent"
        role_of: Dict[str, str] = {}
    else:
        basis["pin_roles_source"] = "topology.json rails"
        role_of = {str(v): str(k).strip().lower()
                   for k, v in (rails or {}).items()}
    i_ma, i_src = declared_current_ma(spec)
    basis["current_bound_mA"] = i_ma
    basis["current_source"] = i_src
    out: dict = {}
    for i, net in enumerate(ports):
        is_rail = net in role_of
        level = supply if is_rail else signal
        if level is None:
            basis["result"] = "NOT_DETERMINED"
            basis["reason"] = (f"the tech LEF offers no "
                               f"{'supply' if is_rail else 'signal'} pin "
                               f"layer by the rule in `pin_layers`")
            return None, basis
        lef = routing[level - 1]
        rec = {"index": i + 1, "rail": is_rail, "level": level,
               "lef_layer": lef["name"], "lef_type": lef["type"],
               "direction": lef["direction"],
               "use": (RAIL_ROLE_USE.get(role_of[net]) if is_rail
                       else "signal"),
               "width_lam": geo.wire.get(level, 1), "cuts": 1,
               "em": {"result": "NOT_MEASURED", "reason": i_src}}
        if is_rail:
            rec["width_lam"] = max(rec["width_lam"],
                                  2 * geo.enc_half.get(level - 1, 0),
                                  2 * geo.enc_half.get(level, 0))
        if i_ma is not None:
            # THE EM RULE: the tech LEF's own `DCCURRENTDENSITY AVERAGE` —
            # mA per um of width for a routing layer, mA per cut for a cut
            # layer — the table `em_current_density_check` grades. The pin
            # strip is at least I/J wide, and every via level of its stack
            # carries at least I/J_cut cuts. The deck minimum is the floor.
            j = lef.get("dc_density")
            em = {"current_mA": i_ma, "current_source": i_src,
                  "rule": (f"{basis['tech_lef']} LAYER {lef['name']} "
                           f"DCCURRENTDENSITY AVERAGE {j} (mA/um)")
                  if j else None}
            if j:
                w_um = i_ma / j
                rec["width_lam"] = max(rec["width_lam"],
                                       int(math.ceil(w_um * geo.lam - 1e-9)))
                em["width_um_required"] = round(w_um, 4)
            stack = [cut_of.get(k) for k in range(2, level)]
            if stack and all(c and c.get("dc_density") for c in stack):
                rec["cuts"] = max(int(math.ceil(i_ma / c["dc_density"] - 1e-9))
                                  for c in stack)
                em["cut_rule"] = [f"LAYER {c['name']} DCCURRENTDENSITY "
                                  f"AVERAGE {c['dc_density']} (mA/cut)"
                                  for c in stack]
            em["result"] = "SIZED" if j else "NOT_MEASURED"
            rec["em"] = em
        out[net] = rec
    basis["result"] = "DETERMINED"
    return {"ports": out, "resistance_ohm": {
        "metal_per_square": {i + 1: r["resistance"] for i, r in enumerate(routing)},
        "cut": {k: r["resistance"] for k, r in cut_of.items()}}}, basis


def _pin_stack_boxes(x: int, y: int, lo: int, hi: int, geo: "Geo",
                     cuts: int, horizontal_lo: bool = False) -> Tuple[List[Tuple[str, Tuple[int, ...]]],
                                         Dict[int, Tuple[int, int, int, int]]]:
    """The rectangles of a via stack from metal `lo` to metal `hi` at (x, y)
    carrying `cuts` cuts per level in a row along x: every via square, and one
    metal bar per level enclosing its cuts at the deck's surround and area
    (`Geo.long_half`, which is sized for both)."""
    vias = list(range(lo, hi))
    # A signal pin may legitimately land on the generator's metal2 rail.  In
    # that case the stack has no via levels; it still needs one real metal2
    # rectangle, but taking ``max`` over an empty via sequence would abort A5
    # before the geometry is emitted.
    p = (max(2 * geo.via_pad[k] + geo.rules_via_space(k) for k in vias)
         if vias else 1)
    offs = [i * p - ((cuts - 1) * p) // 2 for i in range(cuts)]
    paint: List[Tuple[str, Tuple[int, ...]]] = []
    bars: Dict[int, Tuple[int, int, int, int]] = {}
    for m in range(lo, hi + 1):
        # the bar is at least the layer's own minimum width across, or the
        # bar sticking out of a wide strip is a width violation (TM1.a,
        # measured: 4 on ldo before this floor)
        h = max([geo.long_half[k] for k in vias if k in (m - 1, m)]
                + [(geo.wire.get(m, 1) + 1) // 2])
        hy = (max(geo.short_half[lo], (geo.wire.get(m, 1) + 1) // 2)
              if horizontal_lo and m == lo and vias else h)
        bars[m] = (x + offs[0] - h, y - hy, x + offs[-1] + h, y + hy)
        paint.append((f"metal{m}", bars[m]))
    for k in vias:
        ph = geo.via_pad[k]
        for o in offs:
            paint.append((f"via{k}", (x + o - ph, y - ph, x + o + ph, y + ph)))
    return paint, bars


def _pure_supply_label(label, level, shapes, space):
    """Keep the declared stripe's full-width label on pure metal.

    A native cut shared by the pin's conductor is electrically legal, but
    Magic represents it as a different tile type. Labeling across that cut
    can shrink the whole port to a narrow sliver when GDS/LEF is emitted.
    Choose a contiguous cut-free interval without changing the conductor.
    """
    x0, y0, x1, y1 = label
    intervals = []
    for row in shapes:
        if row["layer"] not in (f"via{level - 1}", f"via{level}"):
            continue
        a, b, c, d = row["box"]
        if a < x1 and c > x0 and b - space < y1 and d + space > y0:
            intervals.append((max(y0, b - space), min(y1, d + space)))
    gaps, start = [], y0
    for lo, hi in sorted(intervals):
        if lo > start:
            gaps.append((start, lo))
        start = max(start, hi)
    if start < y1:
        gaps.append((start, y1))
    if not gaps:
        return None
    lo, hi = max(gaps, key=lambda pair: (pair[1] - pair[0], pair[1]))
    return x0, lo, x1, hi


def _draw_pins(plan: "Plan", ports: Sequence[str],
               rail_box: Dict[str, Tuple[int, int, int, int]], pin_spec: dict,
               geo: "Geo", sites: "Sites", top_y: int, pitch: int) -> None:
    """Bring each declared port from its metal2 rail to its pin layer, at the
    first position along the rail where the stack AND the stub or stripe keep
    the deck's space from every other conductor, and record the pin.

    Supplies first: a stripe spans the whole block and is the harder one to
    seat, and every signal stub is then placed clear of it. A port with no
    clear site is a producer refusal: emitting that fallback would make a
    known cross-net short part of the layout."""
    rail_level = getattr(plan, "rail_level", 2)
    routing_geo = geo
    order = sorted(ports, key=lambda n: (not pin_spec["ports"][n]["rail"],
                                         ports.index(n)))
    for net in order:
        geo = _net_geo(routing_geo, net)
        spec = pin_spec["ports"][net]
        level = spec["level"]
        rx1, ry1, rx2, ry2 = rail_box[net]
        y = (ry1 + ry2) // 2
        half = max((spec["width_lam"] + 1) // 2,
                   (geo.wire.get(level, 1) + 1) // 2, 1)
        cuts = max(1, spec["cuts"])
        if not spec["rail"] and rail_level == level:
            strip = (0, y - half, max(int(math.ceil(geo.area_lam2.get(level, 0) / (2 * half))), pitch), y + half)
            if not sites.clear(strip, [f"metal{level}"], None, net):
                raise Refusal(f"pin_site_clearance: no clear rail-edge pin for {net}")
            plan.paint(net, f"metal{level}", *strip)
            plan.pins.append({"net": net, "index": spec["index"],
                              "layer": f"metal{level}", "lef_layer": spec.get("lef_layer"),
                              "lef_type": spec.get("lef_type"), "use": spec["use"],
                              "rail": False, "label_box": strip, "strip_box": strip,
                              "cuts_per_via": 0, "width_lam": 2 * half})
            continue
        if not spec["rail"] and spec.get("direction") == "HORIZONTAL":
            # Leave on the port's own rail row, below the device routing,
            # then rise at the side margin.  A vertical metal2 pin would
            # electrically join every lower rail it crossed (R1c native).
            edge = min([0] + [r["box"][0] for r in plan.shapes]
                       + [r["box"][0] for r in plan.device_shapes])
            x = edge + pitch
            paint, bars = _pin_stack_boxes(x, y, rail_level, level, geo, cuts,
                                           horizontal_lo=rail_level == 4)
            hw2 = max(geo.wire[rail_level] // 2, 1)
            connection = (min(x, rx1) - hw2, y - hw2,
                          max(x, rx1) + hw2, y + hw2)
            strip = (edge, y - half, bars[level][2], y + half)
            objects = paint + [(f"metal{rail_level}", connection),
                               (f"metal{level}", strip)]
            if any(not sites.clear(box, [layer], None, net)
                   for layer, box in objects):
                raise Refusal(
                    f"pin_site_clearance: no clear side pin site for {net}; "
                    "refusing to emit a cross-net pin geometry")
            for layer, box in objects:
                plan.paint(net, layer, *box)
            label = (edge, y - half,
                     bars[level][0] - geo.space.get(level, geo.default_space),
                     y + half)
            if label[2] <= label[0]:
                raise Refusal(f"no positive pure-metal label length for {net}")
            plan.pins.append({
                "net": net, "index": spec["index"],
                "layer": f"metal{level}", "lef_layer": spec.get("lef_layer"),
                "lef_type": spec.get("lef_type"), "use": spec["use"],
                "rail": False, "label_box": tuple(label),
                "strip_box": tuple(strip), "cuts_per_via": cuts,
                "width_lam": strip[3] - strip[1],
            })
            continue
        stepv = max(1, pitch // 4)
        cands = list(range(rx1, rx2 + 1, stepv))
        # A supply's EM-sized multicut stack can be wider than its local
        # rail too. Search the existing block extent and check the connecting
        # rail metal exactly as for a signal pin; every upper plane and cut
        # still has to clear independently below.
        edge = max([rx2] + [r["box"][2] for r in plan.shapes]
                   + [r["box"][2] for r in plan.device_shapes])
        cands.extend(range(rx2 + stepv, edge + 1, stepv))
        chosen = None
        for x in cands:
            paint, bars = _pin_stack_boxes(x, y, rail_level, level, geo, cuts,
                                           horizontal_lo=rail_level == 4)
            connection = None
            if bars[rail_level][2] > rx2:
                hw2 = max(geo.wire[rail_level] // 2, 1)
                connection = (rx2 - hw2, y - hw2, bars[rail_level][2], y + hw2)
            # Only metal2 attaches to this rail; upper planes clear independently.
            if (min(box[0] for _, box in paint) < 0
                    or bars[rail_level][0] < rx1
                    or (bars[rail_level][2] > rx2 and connection is None)):
                continue
            if connection is not None and not sites.clear(connection, [f"metal{rail_level}"], None, net):
                continue
            if any(not sites.clear(box, [layer], None, net)
                   for layer, box in paint):
                continue
            top = bars[level]
            if spec["rail"]:
                strip = (x - half, 0, x + half, top_y)
                # Crossing another metal plane is insulated. A supply
                # stripe must clear its own plane and the cuts that actually
                # connect to it, including native cut-only rectangles.
                near = [f"metal{level}"] + [f"via{k}" for k in (level-1,level)
                                             if k in geo.via_pad]
            else:
                strip = (x - half, 0, x + half, top[3])
                near = [f"metal{level}"]
            if not sites.clear(strip, near, None, net):
                continue
            chosen = (x, paint, bars, strip, connection)
            break
        if chosen is None:
            raise Refusal(
                f"pin_site_clearance: no position along the {net} rail "
                f"seats its metal{level} pin and via stack clear of "
                "every other conductor; refusing to emit a cross-net "
                "pin geometry")
        x, paint, bars, strip, connection = chosen
        if connection is not None:
            plan.paint(net, f"metal{rail_level}", *connection)
        for layer, b in paint:
            plan.paint(net, layer, *b)
        plan.paint(net, f"metal{level}", *strip)
        sp = geo.space.get(level, geo.default_space)
        bar = bars[level]
        if spec["rail"]:
            label = (strip[0], bar[3] + sp, strip[2], strip[3])
        else:
            label = (strip[0], strip[1], strip[2], bar[1] - sp)
        if label[2] <= label[0] or label[3] <= label[1]:
            plan.deviate({"name": f"port {net}"}, "pin_label_length_lambda",
                         1, label[3] - label[1],
                         f"the pure metal{level} length left for {net}'s pin "
                         f"label is not positive; the label covers the whole "
                         f"strip instead")
            label = strip
        if spec["rail"]:
            pure = _pure_supply_label(label, level, plan.shapes + plan.device_shapes, sp)
            if pure is None:
                raise Refusal(f"no full-width pure metal{level} label interval for {net}")
            label = pure
        plan.pins.append({
            "net": net, "index": spec["index"],
            "layer": f"metal{level}", "lef_layer": spec.get("lef_layer"),
            "lef_type": spec.get("lef_type"),
            "use": spec["use"], "rail": spec["rail"],
            "label_box": tuple(label), "strip_box": tuple(strip),
            "cuts_per_via": cuts, "width_lam": strip[2] - strip[0],
        })


# ──────────────────────────────────────────────────────────────────────
# 7. what the plan actually achieved — measured on the plan, not asserted
# ──────────────────────────────────────────────────────────────────────
def _banded(manifest: Sequence[dict], margin: int) -> List[List[dict]]:
    """The manifest cut into overlapping vertical bands.

    The library's two geometry audits are exact and quadratic, which is the
    right shape for a wiring manifest and the wrong one for a manifest that
    also carries every rectangle of 256 placed devices. Banding preserves the
    audits' answer — two rectangles closer than `margin` share at least one
    band — and pays for it in memory instead of time. A shape wider than a
    band simply appears in each band it crosses, which is what a rail does."""
    if not manifest:
        return []
    lo = min(r["box"][0] for r in manifest)
    hi = max(r["box"][2] for r in manifest)
    width = max(margin * 8, 1)
    n = max(1, (hi - lo) // width + 1)
    bands: List[List[dict]] = [[] for _ in range(n)]
    for r in manifest:
        a = max(0, (int(r["box"][0]) - margin - lo) // width)
        b = min(n - 1, (int(r["box"][2]) + margin - lo) // width)
        for k in range(a, b + 1):
            bands[k].append(r)
    return [b for b in bands if len(b) > 1]


def clearance_deviations(plan: Plan, geo: Geo,
                         devs: Sequence[dict]) -> None:
    """Every clearance this emitter's own routing came up short on, recorded.

    This is I4 applied to the routing itself, and the two questions it asks
    are `magic_gencell_layout_lib`'s, not this file's:

      * `cross_net_overlaps` — is it SHORTED? Two different nets overlapping
        on electrically linked layers. Run over the routing manifest.
      * `cross_net_spacing_violations` — is it MANUFACTURABLE? Same-layer
        cross-net pairs closer than the deck's minimum space, touching and
        overlapping pairs excluded because those are the other audit's
        finding. Run over the routing manifest AND over the routing beside
        the gencells' own geometry, which is the neighbour the routing is
        actually closest to.

    MEASURED, and the reason the second manifest exists: comparing the
    routing only with itself reported ZERO deviations for a block whose
    sign-off deck found 1339 violations. Nearly all of them were between this
    emitter's metal and the device's. A record that cannot see the thing the
    routing runs closest to is not a record.

    The floors are the spacing rules the deck states PER LAYER, and the deck
    is named as the adjudicator in every record. This program never converts
    any of it into a verdict."""
    owner = {d["name"]: d for d in devs}
    anon = {"name": None, "model": None, "pars": {}}
    layers = {s["layer"] for s in plan.shapes}
    min_space = {ly: geo.metal_space(ly) for ly in layers}
    margin = max(list(min_space.values()) + [geo.default_space])

    seen = set()
    for band in _banded(plan.shapes, margin):
        for hit in _gl.cross_net_overlaps(band):
            key = ("short",) + tuple(map(str, hit))
            if key in seen:
                continue
            seen.add(key)
            na, la, ba, nb, _lb, bb = hit
            plan.deviate(owner.get(na, anon), f"{la}_cross_net_overlap",
                         0, 1,
                         f"nets {na} and {nb} overlap on electrically linked "
                         f"layers at {list(ba)} / {list(bb)}")
        for hit in _gl.cross_net_spacing_violations(band, min_space):
            na, nb, layer, gap, ba, bb = hit
            key = ("space",) + tuple(map(str, hit))
            if key in seen:
                continue
            seen.add(key)
            plan.deviate(owner.get(na, anon), f"{layer}_space_lambda",
                         min_space[layer], round(gap, 3),
                         f"nets {na} and {nb} are {gap:.3g} lambda apart on "
                         f"{layer} at {list(ba)} / {list(bb)}")

    # THE ROUTING BESIDE THE DEVICE. The device's own rectangles are entered
    # under a pseudo-net that no netlist net can spell, so the same cross-net
    # scan asks the question, and pairs of device rectangles are dropped
    # afterwards: what a PDK gencell draws is the PDK's business, and a bare
    # gencell was measured DRC-clean on its own.
    mixed = list(plan.shapes) + plan.device_shapes
    for band in _banded(mixed, margin):
        for hit in _gl.cross_net_spacing_violations(band, min_space):
            na, nb, layer, gap, ba, bb = hit
            dev_a, dev_b = na.startswith("<device "), nb.startswith("<device ")
            if dev_a == dev_b:
                continue          # routing/routing above, device/device not ours
            key = ("dev",) + tuple(map(str, hit))
            if key in seen:
                continue
            seen.add(key)
            who = (na if dev_a else nb)[len("<device "):-1]
            if plan.patch_of.get((layer, tuple(bb if dev_a else ba))) == who:
                # a patch on one of the device's OWN polygons, which by
                # construction comes no closer to the rest of that device than
                # the polygon it extends (`_clear_but`): the gencell's own
                # spacing, and what a gencell draws is the PDK's business
                continue
            plan.deviate(owner.get(who, anon),
                         f"{layer}_space_to_device_lambda",
                         min_space[layer], round(gap, 3),
                         f"net {(nb if dev_a else na)} runs {gap:.3g} lambda "
                         f"from {who}'s own {layer} at {list(ba)} / "
                         f"{list(bb)}")

    # THE SHORT AUDIT, TRANSITIVE AND OVER THE DEVICES. See `net_shorts`.
    for short in net_shorts(plan):
        na, nb = short["nets"]
        chain = " -> ".join(
            f"{s['net']}:{s['layer']}{s['box']}" for s in short["path"]) \
            or "(no path recovered)"
        plan.deviate(anon, "routed_nets_per_conductor", 1, 2,
                     f"nets {na} and {nb} are ONE conductor in this layout: "
                     f"{chain}")


# ── the short audit, run TRANSITIVELY and over the devices too ──────────
#
# THE DEFECT THIS CLOSES, MEASURED. `clearance_deviations` above asks
# `cross_net_overlaps` "is it shorted?" — PAIRWISE, and over `plan.shapes`
# ONLY. Both halves of that are holes:
#
#   * a short does not need two of THIS emitter's rectangles to touch. It
#     needs a PATH. On u_hawaii_adc's `ldo` the path is three shapes long —
#     our metal5 island on `vg`, the MiM capacitor's own metal5 plate, our
#     metal5 island on `vout` — and no PAIR in it is two routing rectangles
#     of different nets, so the pairwise scan over the routing manifest saw
#     nothing and the producer reported a clean sheet.
#   * the deck's own LVS then reported `mismatch` on that block and on its
#     sibling, five schematic nets extracting as ONE, and nothing in the
#     flow could say why.
#
# The cause, once the path is printed, is one line of `parse_cell`:
# `metal_level_at` recognises a conductor only if its section is called
# `metalN` or `viaN`, and this PDK delivers a MiM capacitor's TOP plate on a
# section called `mimcapcontact`. Both of that device's terminal labels
# therefore read as the metal5 plane the BOTTOM plate occupies, and the
# emitter drops a via stack for each of them onto the same plate. The
# capacitor is shorted, and every net downstream of it collapses.
#
# This scan does not fix that. It makes the producer SAY it, in the record
# it owns, with the path — which is what I4 already requires of every other
# thing this emitter cannot make clear.
def net_shorts(plan: Plan, limit: int = 8) -> List[dict]:
    """Every pair of routed nets that share one conductor, with a WITNESS.

    Union-find over the routing manifest AND the placed gencells' own
    geometry, joined wherever two rectangles on electrically linked layers
    touch or overlap. A component carrying two routed nets is a short, and
    the shortest chain of rectangles between them is reported with it: a
    reader who is told "vg and vout are one net" and not WHERE has been told
    the symptom, which is what the sign-off LVS already said.
    """
    rows = [dict(r, _own=True) for r in plan.shapes] \
        + [dict(r, _own=False) for r in plan.device_shapes]
    if not rows:
        return []
    cell = max(64, geo_bucket(rows))
    grid: Dict[tuple, List[int]] = {}
    for i, r in enumerate(rows):
        b = r["box"]
        for gx in range(b[0] // cell, b[2] // cell + 1):
            for gy in range(b[1] // cell, b[3] // cell + 1):
                grid.setdefault((gx, gy), []).append(i)

    parent = list(range(len(rows)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    adj: Dict[int, List[int]] = {}
    for i, r in enumerate(rows):
        b = r["box"]
        seen: set = set()
        for gx in range(b[0] // cell, b[2] // cell + 1):
            for gy in range(b[1] // cell, b[3] // cell + 1):
                for j in grid.get((gx, gy), ()):
                    if j <= i or j in seen:
                        continue
                    seen.add(j)
                    o = rows[j]
                    if not _linked(r["layer"], o["layer"]):
                        continue
                    ob = o["box"]
                    if b[0] > ob[2] or ob[0] > b[2] \
                            or b[1] > ob[3] or ob[1] > b[3]:
                        continue
                    adj.setdefault(i, []).append(j)
                    adj.setdefault(j, []).append(i)
                    a, c = find(i), find(j)
                    if a != c:
                        parent[a] = c

    by_comp: Dict[int, Dict[str, List[int]]] = {}
    for i, r in enumerate(rows):
        if not r["_own"]:
            continue
        by_comp.setdefault(find(i), {}).setdefault(r["net"], []).append(i)

    out: List[dict] = []
    for comp, nets in sorted(by_comp.items()):
        if len(nets) < 2:
            continue
        order = sorted(nets)
        for k in range(1, len(order)):
            a, b_net = order[0], order[k]
            out.append({"nets": (a, b_net),
                        "path": _short_path(rows, adj, nets[a], set(nets[b_net]),
                                            limit)})
    return out


def geo_bucket(rows: Sequence[dict]) -> int:
    """A bucket side that keeps the neighbour lists short without making the
    grid itself the cost: the median rectangle's larger side, floored."""
    sides = sorted(max(r["box"][2] - r["box"][0], r["box"][3] - r["box"][1])
                   for r in rows)
    return max(1, sides[len(sides) // 2])


def _short_path(rows: Sequence[dict], adj: Dict[int, List[int]],
                src: Sequence[int], dst: set, limit: int) -> List[dict]:
    """The shortest chain of rectangles joining two nets, breadth-first."""
    prev: Dict[int, int] = {}
    seen = set(src)
    queue = list(src)
    hit = None
    while queue:
        u = queue.pop(0)
        if u in dst:
            hit = u
            break
        for v in adj.get(u, ()):
            if v in seen:
                continue
            seen.add(v)
            prev[v] = u
            queue.append(v)
    if hit is None:
        return []
    chain = [hit]
    while chain[-1] in prev:
        chain.append(prev[chain[-1]])
    chain.reverse()
    return [{"net": rows[i]["net"], "layer": rows[i]["layer"],
             "box": list(rows[i]["box"])} for i in chain[:limit]]


def layout_tcl(block: str, plan: Plan, out_dir: str) -> str:
    """The Magic script that draws the block, streams it, and says so.

    `LAYOUT_OK` is printed LAST: a run that dies mid-way prints no marker and
    this program reports the failure rather than a partial layout."""
    L = ["drc off", f"cellname create {block}", f"load {block}"]
    L += plan.tcl
    # Magic promotes every label in the top cell to an extraction interface
    # name.  `plan.ports` also carries the emitter's rail-anchor bookkeeping;
    # the declared interface is emitted below from `plan.pins`.  Labelling an
    # undeclared anchor widens the extracted top .subckt (the prior native
    # run exposed names such as `vdd.n10` and `vg.n19`).  This is a metadata
    # correction only: the repaired native extraction must still establish
    # whether any physical conductor remains open.  Keep the label path only
    # for a declared-port entry and never promote an undeclared anchor.
    # An anchor shares its net's declared index. Magic numbers a bare `port make`
    # itself and then refuses a declared index already taken, which leaves that
    # pin's label without a port and the abstract without the pin.
    declared_index = {pin["net"]: pin["index"] for pin in plan.pins}
    for net, x, y in plan.ports:
        if net not in plan.port_nets:
            continue
        L.append(f"box {x} {y} {x} {y}")
        L.append(f"label {net} FreeSans 40 0 0 0 c metal2")
        L.append(f"port make {declared_index[net]}" if net in declared_index else "port make")
    # A DECLARED PORT IS A RECTANGLE ON PURE ROUTING METAL (see `_draw_pins`).
    # A point label does not survive the GDS the abstract is written from, and
    # a label on a via is moved by Magic onto the cut layer; both give an
    # abstract with no pin. Refused here rather than written.
    for pin in sorted(plan.pins, key=lambda p: p["index"]):
        x1, y1, x2, y2 = pin["label_box"]
        if x2 <= x1 or y2 <= y1 or not _METAL_RE.match(pin["layer"]):
            raise ValueError(f"port {pin['net']}: a pin label must be a "
                             f"rectangle on a metal layer, got {pin}")
        L += [f"box {x1} {y1} {x2} {y2}",
              f"label {pin['net']} FreeSans 40 0 0 0 c {pin['layer']}",
              f"port make {pin['index']}",
              "port class inout"]
        if pin["use"]:
            L.append(f"port use {pin['use']}")
    # Each gencell child is SAVED BY NAME rather than left to `writeall`: a
    # cell Magic generated has no filename of its own, so `writeall force`
    # silently writes none of them and `layout.mag` comes out naming children
    # that do not exist. That is what made the first version's layout
    # unreadable — and a layout Magic cannot load reports DRC 0.
    L += [f"load {block}",
          f"set a5kids [cellname list children {block}]",
          "foreach c $a5kids { load $c ; save $c.mag }",
          f"load {block}",
          f"gds write {shlex.quote(out_dir)}/{block}.gds",
          f"save {shlex.quote(out_dir)}/layout.mag",
          'puts "A5_LAYOUT_OK"', "quit -noprompt"]
    return "\n".join(L)


def add_placement_boundary(stage: Stage, magicrc: str, block: str,
                           gds_path: Path) -> Optional[str]:
    """Replace the published GDS only after Magic writes the bounded stream."""
    from analog_a8_hardmacro_emit import build_lef_tcl
    from analog_lef_gds_outline_check import parse_lef_frame_ll, parse_lef_size

    stem = f"a5placement_{block}"
    lef, gds = f"{stem}.lef", f"{stem}.gds"
    try:
        script = build_lef_tcl(block, f"{block}.gds", lef)
        magic_run(stage, magicrc, f"file delete -force {lef}\n{script}", stem, "A8_LEF_OK")
        rc, text, err = stage.sh(
            f"cd {shlex.quote(stage.path or '.')} && cat {shlex.quote(lef)}")
        size = parse_lef_size(text)
        if rc or size is None or min(size) <= 0:
            raise MagicError(f"native LEF placement size is unavailable: {err}")
        x, y, _ = parse_lef_frame_ll(text)
        coords = " ".join(f"{value:.12g}um" for value in (x, y, x + size[0], y + size[1]))

        script = ["drc off", "load layout"]
        if block != "layout":
            script.append(f"cellname rename layout {block}")
        script += [
            f"property FIXED_BBOX {coords}",
            f"file delete -force {gds}",
            f"gds write {gds}",
            f"if {{[file size {gds}] == 0}} {{error {{Magic wrote an empty placement stream}}}}",
            'puts "A5_PLACEMENT_STREAM_OK"', "quit -noprompt", "",
        ]
        magic_run(stage, magicrc, "\n".join(script), f"{stem}_write", "A5_PLACEMENT_STREAM_OK")
        fd, path = tempfile.atomic_mkstemp(prefix=f".{gds_path.name}.placement-",
                                           dir=gds_path.parent)
        candidate = Path(path)
        try:
            os.close(fd)
            ok, err = stage.get(gds, candidate)
            if not ok:
                raise MagicError(f"could not retrieve bounded stream: {err}")
            shutil.copymode(gds_path, candidate)
            candidate.replace(gds_path)
        finally:
            candidate.unlink(missing_ok=True)
    except (MagicError, OSError) as exc:
        return f"Placement boundary unavailable. Original GDS retained. {exc}"
    return None


# ──────────────────────────────────────────────────────────────────────
# 8. the producer
# ──────────────────────────────────────────────────────────────────────
def _read_json(path: Path) -> Optional[dict]:
    """A JSON document, or None when it is absent or unreadable."""
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


def floorplan_banks(raw: dict, names: Sequence[str]) -> List[dict]:
    """Declared banks with their devices. A device belongs to the first bank
    whose patterns match it. One no bank claims has nowhere to be placed."""
    banks, claimed = [], set()
    for bank in raw["banks"]:
        members = [name for name in names if name not in claimed
                   and any(fnmatchcase(name, pattern) for pattern in bank["devices"])]
        claimed.update(members)
        banks.append({"name": bank["name"], "members": members, "plane": bank.get("plane", "base")})
    unclaimed = [name for name in names if name not in claimed]
    if unclaimed:
        raise Refusal("FLOORPLAN_UNCLAIMED_DEVICES: " + ", ".join(unclaimed[:20]))
    return banks


def _emit_native_routed(project: Path, block: str, blockname: str, stage: Stage, magicrc: str,
                        facts: PdkFacts, args, devs: Sequence[dict], ports: Sequence[str],
                        cells: Dict[tuple, dict], pin_spec: dict, floorplan: dict,
                        report: dict, bdir: Path, lam: int, geo: "Geo",
                        refuse) -> Tuple[int, dict]:
    """A11 through declared banks as macros and OpenROAD's native routers."""
    import analog_native_route as route
    if stage.in_container:
        return refuse("ROUTE_NEEDS_LOCAL_TOOLS", "native routing runs inside the EDA image", RC_REFUSED)
    try:
        import klayout.db as kdb
    except ImportError as exc:
        return refuse("ENV_UNAVAILABLE", f"klayout.db is unavailable: {exc}", RC_ENV_UNAVAILABLE)
    try:
        cfg = floorplan["routing"]
        by_name = {d["name"]: d for d in devs}
        members_by_source = {}
        for dev in devs:
            members_by_source.setdefault(dev.get("folded_from", dev["name"]), []).append(dev["name"])
        banks = floorplan_banks(floorplan, list(members_by_source))
        groups, above = route.group_devices(banks, floorplan.get("keepout", []))
        groups = [[name for source in group for name in members_by_source[source]] for group in groups]
        above = [name for source in above for name in members_by_source[source]]
        lef_path = facts.sources.get("tech_lef")
        maps = sorted((Path(args.pdk_root) / args.family / "libs.tech/klayout/tech").glob("*.map"))
        cell_lef = facts.sources.get("cell_lef")
        if not lef_path or not cell_lef or len(maps) != 1:
            raise route.RouteRefused("ROUTE_PDK_INPUTS",
                                     f"tech LEF {lef_path!r}, cell LEF {cell_lef!r}, layer maps {maps}")
        lef_text = Path(lef_path).read_text()
        site = route.site_name(Path(cell_lef).read_text()) or route.site_name(lef_text)
        if site is None:
            raise route.RouteRefused("ROUTE_PDK_INPUTS", f"no SITE in {cell_lef} or {lef_path}")
        routing, cuts, pitch = route.lef_stack(lef_text)
        numbers = route.layer_numbers(maps[0].read_text())
        work = Path(stage.path)
        masters = sorted({cells[config_key(dev)]["cell"] for dev in devs})
        magic_run(stage, magicrc, "\n".join(
            ["drc off"] + [line for name in masters for line in (f"load {name}", f"gds write {name}.gds")]
            + ['puts "A5_DEVICES_OK"', "quit -noprompt"]), "a5devices", "A5_DEVICES_OK")

        def member(name):
            dev = by_name[name]
            cell = cells[config_key(dev)]
            tmap, _ring, unmapped = terminal_map(dev, cell)
            missing = [t for t in unmapped
                       if not (dev.get("guard_off") and t.endswith("->" + dev["nets"][-1]))]
            if missing:
                raise route.RouteRefused("TERMINAL_UNMAPPED", f"{name}: {missing}")
            return {"name": name, "cell": cell["cell"], "labels": tmap, "sections": cell["sections"]}

        gap = route.um(cfg["macro_gap_um"])

        def build_banks(access):
            rules = {"min_area_dbu2": int(geo.area_lam2[2] * (1000 // lam) ** 2 * 1.05),
                     "space_dbu": geo.metal_space("metal2") * (1000 // lam) + 10, **access}
            builder = route.MacroBuilder(kdb, [str(work / f"{name}.gds") for name in masters], numbers, routing, cuts, rules)
            macros = []
            for index, names in enumerate(groups):
                runs = route.wrap_by_width(names, lambda n: builder.bbox(cells[config_key(by_name[n])]["cell"]).width(),
                                           route.um(cfg["macro_width_um"]), gap)
                for part, run in enumerate(runs):
                    macros.append(builder.device_macro(f"bank{index}_{part}", [member(n) for n in run], gap))
            return builder, macros

        # Only joined contacts need the routing classes before bank formation.
        joining = any(item.get("join_collinear") is True for item in cfg.get("net_classes", []))
        if not joining:
            builder, macros = build_banks({})

        def supply_space(level, width):
            layer = f"metal{level}"
            box = (0, 0, round(width * lam), 10 * lam)
            return geo.metal_space(layer, box, (0, 0, 10 * lam, 10 * lam)) / lam + 0.01
        signals = [
            {"name": item["name"], "nets": item["nets"], "current_ma": item.get("current_ma"),
             "spacing_factor": item["spacing_factor"],
             "rule": route.spaced_rule(facts.tech_lef or [], routing, cfg["routing_layers"][0],
                                       cfg["routing_layers"][1], item["spacing_factor"], supply_space,
                                       current_ma=item.get("current_ma"))}
            for item in cfg.get("net_classes", [])]

        def shape_spacing(bar, neighbor):
            def box(rect):
                return (math.floor(rect.left * lam / 1000), math.floor(rect.bottom * lam / 1000),
                        math.ceil(rect.right * lam / 1000), math.ceil(rect.top * lam / 1000))
            return math.ceil(geo.metal_space("metal2", box(bar), box(neighbor)) * 1000 / lam)

        rail_cfg = cfg["rail"]
        rail_nets = [net for net, spec in pin_spec["ports"].items() if spec.get("rail")]
        offsets = route.rail_offsets(rail_nets, pin_spec["ports"], route.um(rail_cfg["width_um"]),
                                     route.um(rail_cfg["space_um"]))
        declared = pin_spec["ports"][rail_nets[0]].get("em", {}).get("current_mA")
        current = declared if declared else rail_cfg["current_ma"]

        trunk = rail_cfg.get("trunk_current_ma")
        if trunk is not None and (type(trunk) not in (int, float) or not math.isfinite(trunk)
                                  or trunk <= 0 or trunk < current):
            raise route.RouteRefused("RAIL_CURRENT", "trunk_current_ma must cover the declared current")
        supply = route.supply_rule(trunk or current, facts.tech_lef or [], routing, cfg["routing_layers"][0],
                                   cfg["routing_layers"][1], supply_space,
                                   local_current_ma=rail_cfg.get("local_current_ma"))
        supply_class = {"name": "SUPPLY", "nets": rail_nets, "rule": supply,
                        "full_width_nets": rail_cfg.get("full_width_nets", [])}
        if trunk is not None:
            supply_class["current_ma"] = trunk
        net_classes = [supply_class, *signals]
        if joining:
            spacing = route.contact_spacing(net_classes, routing[1])
            joined = {}
            for item, group in zip(cfg.get("net_classes", []), signals):
                if item.get("join_collinear") is True:
                    if group["current_ma"] is None or routing[1] not in group["rule"]:
                        raise route.RouteRefused("CONTACT_ACCESS", "joining pins needs a rated second routing layer")
                    for net in group["nets"]:
                        joined[net] = route.um(group["rule"][routing[1]]["width_um"])
            builder, macros = build_banks({"joined_widths": joined, "contact_spacing": spacing,
                                           "shape_spacing": shape_spacing})
        # The last rail stays on the far edge. Reserve the others before packing devices.
        left = offsets[-2] + route.um(rail_cfg["width_um"] + rail_cfg["space_um"] + cfg["inset_um"])
        edge = route.um(cfg["edge_um"])
        held = len(route.wrap_by_width(groups[0], lambda n: builder.bbox(
            cells[config_key(by_name[n])]["cell"]).width(), route.um(cfg["macro_width_um"]), gap)) \
            if floorplan.get("keepout") else 0
        right, dev_top = route.shelf_pack(macros, left, edge, route.um(cfg["shelf_width_um"]),
                                          route.um(cfg["shelf_gap_um"]))
        band_top = max([m["y"] + m["h"] for m in macros[:held]] + [0])
        stem = cfg["cap_stem"]
        plane = [member(n) for n in above]
        plates = {}
        for item in plane:
            levels = sorted((label["level"], net) for net, labels in item["labels"].items() for label in labels)
            if len({net for _, net in levels}) != 2:
                raise route.RouteRefused("CAP_TERMINALS", f"{item['name']}: {levels}")
            item["plate_nets"] = [levels[-1][1], levels[0][1]]
            plates[item["name"]] = item
        overhead = route.um(stem["island_gap_um"] + stem["island_um"] + stem["top_via_enclosure_um"]
                            + stem["top_metal_space_um"] - stem["tab_overlap_um"])
        height_of = {i["name"]: builder.bbox(i["cell"]).height() + overhead for i in plane}
        columns, matched, adjacent = [], [], []
        for patterns in cfg.get("common_centroid", []):
            sets = [[n for n in height_of if fnmatchcase(n, pattern)] for pattern in patterns]
            matched.append(sets)
            if max(map(len, sets)) > 1:
                columns += route.common_centroid_columns(
                    [[(n, height_of[n]) for n in group] for group in sets],
                    route.um(cfg["plane_height_um"]), route.um(stem["column_start_um"]), route.GRID)
            else:
                adjacent += [n for group in sets for n in group]
        arrayed = {n for column in columns for n, _ in column}
        rest = adjacent + [n for n in height_of if n not in arrayed and n not in adjacent]
        columns += route.columns_by_height([(n, height_of[n]) for n in rest],
                                           route.um(cfg["plane_height_um"]), route.um(stem["column_start_um"]))
        column_w = max([builder.bbox(i["cell"]).width() for i in plane] + [0])
        step = column_w + route.um(cfg["plane_column_gap_um"])
        plane_y = band_top + route.um(cfg["plane_gap_um"])
        levels = tuple(cfg["plane_levels"])
        strap_w = route.um(rail_cfg["width_um"])
        strap_clear = route.um(rail_cfg["plate_clearance_um"])
        gaps = route.strap_gaps(len(columns), rail_cfg["strap_pairs"])
        strap_at = []
        plate_centres = {}
        x = left
        for index, column in enumerate(columns):
            macro = builder.cap_column(f"plane_{index}", [(plates[n], y) for n, y in column],
                                       column_w, stem, levels)
            macro["x"], macro["y"] = x, plane_y
            macros.append(macro)
            for name, y in column:
                box = builder.bbox(plates[name]["cell"])
                plate_centres[name] = ((x + column_w / 2) / route.DBU_PER_UM,
                                       (plane_y + y + box.height() / 2) / route.DBU_PER_UM)
            x += column_w
            if index in gaps:
                x += strap_clear
                strap_at.append([x + dx for dx in offsets])
                x += offsets[-1] + strap_w + strap_clear
            else:
                x += route.um(cfg["plane_column_gap_um"])
            right = max(right, macro["x"] + macro["w"])
            dev_top = max(dev_top, macro["y"] + macro["h"])
        die_w = right + route.um(cfg["inset_um"] + rail_cfg["space_um"] + rail_cfg["width_um"])
        die_h = dev_top + edge
        rails = []
        for net, x in zip(rail_nets, [*offsets[:-1], die_w - strap_w]):
            rails.append(builder.rail(net, x, die_h, rail_cfg, stem, levels))
        for pair, xs in enumerate(strap_at):
            for net, x in zip(rail_nets, xs):
                rails.append(builder.rail(net, x, die_h - plane_y, rail_cfg, stem, levels,
                                          suffix=f"_strap{pair}", y=plane_y))
        macros.extend(rails)
        report["supply"] = {"current_ma": current, "source": "block spec" if declared else "floorplan.routing.rail",
                            "layers": supply, "stacks_per_net": {
                                net: sum(r["stacks"] for r in rails if r["net"] == net) for net in rail_nets},
                            "straps": len(strap_at)}
        report["common_centroid"] = [
            {"devices": sets, "centroid_distance_um": route.centroid_distance_um(sets, plate_centres)}
            for sets in matched]
        if trunk is not None:
            report["supply"]["trunk_current_ma"] = trunk
        if "local_current_ma" in rail_cfg:
            report["supply"]["local_current_ma"] = rail_cfg["local_current_ma"]
        signal = [p for p in ports if p not in rail_nets]
        pins_at = route.signal_pin_sites(signal, cfg.get("far_edge_ports", []), cfg["signal_pin_start_um"],
                                         cfg["signal_pin_pitch_um"], die_h / route.DBU_PER_UM)
        declared_taps = cfg.get("reference_taps", [])
        route.split_taps(builder.instances, declared_taps)
        taps = route.tap_sites(declared_taps, pins_at, cfg.get("tap_offset_um", 0.96))
        builder.write(work)
        (work / "top.v").write_text(builder.verilog(blockname, signal + [tap["net"] for tap in taps]))
        pin_layer = routing[pin_spec["ports"][signal[0]]["level"] - 1] if signal else routing[levels[0] - 1]
        expanded = route.signal_via_lef(lef_text, args.family, net_classes)
        unrated = {g["name"]: g["unrated_transitions"] for g in net_classes if g.get("unrated_transitions")}
        if unrated:
            report["unrated_signal_transitions"] = unrated
        if expanded != lef_text:
            lef_path = str(work / "signal_vias.lef")
            Path(lef_path).write_text(expanded)
        (work / "route.tcl").write_text(route.route_tcl(
            blockname, lef_path, cell_lef, site, pitch, routing, (die_w / route.DBU_PER_UM, die_h / route.DBU_PER_UM),
            macros, pins_at, pin_layer, cfg, net_classes, taps))
        rc, out, err = stage.sh(f"cd {shlex.quote(stage.path)} && openroad -no_splash -no_init -exit "
                                "-log route.log route.tcl", timeout=14400)
        log = (work / "route.log").read_text() if (work / "route.log").is_file() else ""
        bdir.mkdir(parents=True, exist_ok=True)
        (bdir / "native_route.log").write_text(log)
        if rc != 0 or "A11_ROUTE_DONE" not in out + log:
            errors = [line for line in log.splitlines() if line.startswith("[ERROR")]
            raise route.RouteRefused("ROUTE_FAILED", f"openroad rc={rc}: {errors[:3] or (err or out)[-400:]}")
        violations = route.route_violations((work / "drt_drc.rpt").read_text())
        report["native_route"] = {"tool": "openroad", "detailed_route_violations": violations,
                                  "macros": [{k: m.get(k) for k in ("name", "x", "y", "w", "h", "plane", "devices", "net")}
                                             for m in macros]}
        if violations:
            raise route.RouteRefused("ROUTE_NOT_CONVERGED", f"{violations} detailed-route violations left")
        gds_path = work / f"{blockname}.gds"
        widths = route.signal_widths(net_classes, pin_layer)
        merged = route.merge_routed(kdb, work, lef_path, str(maps[0]), blockname, gds_path, rails,
                                    routing[levels[2] - 1], die_h, numbers, taps, pin_layer, widths)
    except (route.RouteRefused, Refusal, KeyError) as exc:
        return refuse(getattr(exc, "code", "ROUTE_REFUSED"), str(exc), RC_REFUSED)
    report["bbox"] = merged
    magic_run(stage, magicrc, "\n".join([
        "drc off", f"gds read {blockname}.gds", f"load {blockname}", "writeall force",
        'puts "A5_ROUTED_MAG_OK"', "quit -noprompt"]), "a5routedmag", "A5_ROUTED_MAG_OK")
    bdir.mkdir(parents=True, exist_ok=True)
    for mag in sorted(work.glob("*.mag")):
        if mag.stem in ("a5probe", "a5probe_join", "a5probe_fold"):
            continue
        target = "layout.mag" if mag.stem == blockname else mag.name
        ok, detail = stage.get(mag.name, bdir / target)
        if not ok:
            return refuse("NO_ARTEFACT", f"{mag.name} did not come back: {detail}", RC_REFUSED)
    ok, detail = stage.get(gds_path.name, bdir / gds_path.name)
    if not ok:
        return refuse("NO_ARTEFACT", f"{gds_path.name} did not come back: {detail}", RC_REFUSED)
    report.update(result="OK", deviations=[], layout_mag=str(bdir / "layout.mag"),
                  layout_gds=str(bdir / gds_path.name))
    pins = []
    for rail in rails:
        if rail["y"]:
            continue
        spec = pin_spec["ports"][rail["net"]]
        box = [rail["x"] / route.DBU_PER_UM, 0.0, (rail["x"] + rail["w"]) / route.DBU_PER_UM,
               die_h / route.DBU_PER_UM]
        pins.append({"net": rail["net"], "index": spec["index"], "layer": f"metal{levels[2]}",
                     "lef_layer": routing[levels[2] - 1], "use": spec["use"], "rail": True,
                     "box_um": box, "strip_um": box, "width_um": rail_cfg["width_um"],
                     "cuts_per_via": 1, "em": spec.get("em")})
    for name, x, y in pins_at:
        spec = pin_spec["ports"][name]
        box = route.signal_box(name, x, y, widths)
        pins.append({"net": name, "index": spec["index"], "layer": f"metal{spec['level']}",
                     "lef_layer": pin_layer, "use": spec["use"], "rail": False,
                     "box_um": box, "strip_um": box, "width_um": widths.get(name, 0.3), "cuts_per_via": 1,
                     "em": spec.get("em")})
    report["pins"] = sorted(pins, key=lambda p: p["index"])
    return RC_OK, report


def emit_block(project: Path, block: str, stage: Stage, magicrc: str,
               facts: PdkFacts, args) -> Tuple[int, dict]:
    bdir = _pl.analog_dir(project) / block
    sp = bdir / f"{block}.sp"
    report: dict = {"producer": PRODUCER, "schema": SCHEMA, "block": block,
                    "netlist": str(sp)}
    if not sp.is_file():
        report["result"] = "NO_NETLIST"
        report["reason"] = (f"A3 has not produced {sp}; A5 draws the A3 "
                            f"netlist and nothing else")
        return RC_REFUSED, report

    # A REFUSAL DOES NOT ERASE AN EARLIER LAYOUT, and it must not be silent
    # about that. MEASURED on this program's own negative control: drawing a
    # legal device, then editing its width below the PDK minimum and
    # re-running, leaves the first run's `layout.mag` on disk — and the A5
    # gate reads geometry, not provenance, so it PASSes that layout for a
    # netlist the PDK forbids. Deleting someone else's artefact is not this
    # producer's call; saying so, in the record it owns, is.
    stale = bdir / "layout.mag" if (bdir / "layout.mag").is_file() else None
    if stale:
        report["layout_present_before_this_run"] = str(stale)

    def refuse(result: str, reason: str, rc: int) -> Tuple[int, dict]:
        report["result"] = result
        report["reason"] = reason
        if stale:
            report["stale_layout_warning"] = (
                f"{stale} is from an EARLIER run and this netlist was "
                f"refused; it was not produced from the netlist now on disk, "
                f"and nothing here deleted it")
        return rc, report

    try:
        blockname, ports, devs = parse_netlist(sp)
    except ValueError as exc:
        # a netlist this program cannot read is NAMED, like everything else it
        # cannot do — never a traceback out of a producer the runner calls
        return refuse("UNREADABLE_NETLIST", str(exc), RC_REFUSED)
    report["subckt"] = blockname
    report["ports"] = ports
    report["devices"] = len(devs)

    unknown = sorted({d["model"] for d in devs
                      if d["model"] not in facts.gencells})
    if unknown:
        return refuse(
            "NO_GENCELL",
            f"the PDK defines no gencell for {', '.join(unknown)} in "
            f"{facts.sources.get('gencell_tcl')} or its technology "
            f"directory; this emitter draws with the PDK's own gencells and "
            f"does not invent a device", RC_REFUSED)
    for d in devs:
        d["class"] = facts.gencells[d["model"]].get("class")

    # I2 — before any probe.
    bad = forbidden_geometries(devs, facts)
    if bad:
        report["refusals"] = bad
        return refuse("FORBIDDEN",
                      "the PDK forbids " + str(len(bad)) + " geometry(ies) in "
                      "this netlist; see `refusals`", RC_FORBIDDEN)

    limits_used = {}
    for model in sorted({d["model"] for d in devs}):
        lmin, wmin, src = facts.limits_for(model)
        lmax, wmax, _ = _maxima_for(facts, model)
        limits_used[model] = {"lmin_um": lmin, "wmin_um": wmin,
                              "lmax_um": lmax, "wmax_um": wmax,
                              "class": facts.gencells[model].get("class"),
                              "source": src}
    report["pdk_limits"] = limits_used
    report["pdk_sources"] = dict(facts.sources)
    report["width_prl_authority"] = dict(facts.width_prl_authority)
    report["m1_space_um"] = facts.m1_space_um

    lam, cells = probe(stage, magicrc, devs, facts)
    report["lambda_per_um"] = lam

    geo = Geo(facts.deck, facts.m1_space_um, lam,
              args.wire_width_um, args.via_pad_half_um)
    report["gate_contact_joins"] = join_gates_that_need_it(stage, magicrc, devs, cells, facts, geo)
    pad_half_um = geo.via_pad[1] / lam
    tap_clear_um = facts.m1_space_um + 2 * pad_half_um
    tap_clear = max(1, round(tap_clear_um * lam))
    report["deck_rules"] = {
        k: {str(a): b for a, b in sorted(v.items(), key=str)}
        for k, v in facts.deck.items()}
    report["generator_geometry_um"] = {
        "wire_width": args.wire_width_um,
        "via_pad_half": args.via_pad_half_um,
        "note": ("the PDK does not state a routing wire width or a via pad "
                 "size — they are this generator's own choice, which is why "
                 "the limits program takes the pad half-height as an "
                 "argument. Both are recorded here and both are CLI flags."),
    }
    report["tap_clearance_um"] = {
        "value": round(tap_clear_um, 6),
        "terms": {"m1_space_um": facts.m1_space_um,
                  "tap_pad_half_um": pad_half_um,
                  "terminal_pad_half_um": pad_half_um},
        "status": ("PREDICTION — the sign-off deck adjudicates, this "
                   "emitter does not"),
    }

    # THE PINS: layer, USE, width and cuts per port, from the block's own
    # rail declaration (A2 IR), its spec's declared current (A1) and the
    # PDK's tech LEF. Never a rail inferred from a net NAME.
    topo = _read_json(bdir / "topology.json")
    rails = topo.get("rails") if isinstance(topo, dict) and \
        isinstance(topo.get("rails"), dict) else None
    pin_spec, pins_basis = pin_spec_for(ports, rails,
                                        _read_json(bdir / "spec.json"),
                                        facts, geo)
    report["pins_basis"] = pins_basis
    if facts.cell_lef_text is not None:
        snapshot = bdir / "a5_stdcell_pg.lef"
        snapshot.write_text(facts.cell_lef_text, encoding="utf-8")
        pins_basis["core_pg"]["snapshot"] = str(snapshot.relative_to(project))
    report["max_row_width_um"] = args.max_row_width_um
    if args.floorplan:
        devs, report["resistor_folds"] = fold_tall_resistors(
            stage, magicrc, devs, cells, lam, facts)
        return _emit_native_routed(project, block, blockname, stage, magicrc, facts, args, devs,
                                   ports, cells, pin_spec, json.loads(args.floorplan), report, bdir,
                                   lam, geo, refuse)
    placement_groups = []
    if args.shared_capacitor_escapes:
        placement_groups = list((topo.get("folded_first_stage") or {}).get(
            "matched_pairs", []))
        placement_groups.extend(
            [name for member in group.get("members", [])
             for name in member.get("instances", [])]
            for group in (topo.get("ratio_matching_groups") or []))
    elif getattr(args, "routing_intent", None) is None:
        devs, report["resistor_folds"] = fold_tall_resistors(
            stage, magicrc, devs, cells, lam, facts)
    plan = build_plan(devs, ports, cells, facts, geo, tap_clear, pin_spec,
                      max_row_width_um=args.max_row_width_um,
                      shared_capacitor_escapes=args.shared_capacitor_escapes,
                      left_right_regions=args.left_right_regions,
                      placement_groups=placement_groups,
                      **({"routing_intent": json.loads(args.routing_intent)}
                         if getattr(args, "routing_intent", None) is not None else {}))
    if hasattr(plan, "routing_intent_evidence"):
        report["routing_intent"] = plan.routing_intent_evidence
    report["shared_capacitor_escapes"] = args.shared_capacitor_escapes
    report["left_right_regions"] = args.left_right_regions
    report["shared_escape_arrays"] = getattr(plan, "shared_escape_arrays", {})
    report["placement_rows"] = plan.placement_rows
    clearance_deviations(plan, geo, devs)
    # A GEOMETRY THE PDK'S GENCELL CLAMPED. Recorded like every other
    # measurement this emitter makes, and blocking like the short: see
    # `over_maxima`. The device is in `cells` already — magic drew the
    # clamped one — so this is written where the rest of the record is.
    owner = {d["name"]: d for d in devs}
    for hit in over_maxima(devs, facts):
        plan.deviate(owner[hit["device"]], OVER_MAXIMUM_QUANTITY,
                     hit["pdk_maximum_um"], hit["requested_um"], hit["detail"])

    bdir.mkdir(parents=True, exist_ok=True)
    magic_run(stage, magicrc,
              layout_tcl(blockname, plan, stage.path or "."),
              f"a5layout_{blockname}", "A5_LAYOUT_OK")
    ok_mag, err_mag = stage.get("layout.mag", bdir / "layout.mag")
    ok_gds, err_gds = stage.get(f"{blockname}.gds", bdir / f"{block}.gds")
    # A Magic layout is a CELL HIERARCHY: `layout.mag` names the gencell
    # children it instantiates, and without them beside it the file cannot be
    # read back at all. MEASURED: the first version of this producer shipped
    # `layout.mag` alone, and Magic answered
    #
    #     File .../sg13_hv_nmos_NXWZTH.mag couldn't be read
    #     Failure to read in entire subtree of cell.
    #
    # then reported `drc list count total` = 0 — a clean DRC verdict on a
    # layout it had not loaded. The children are not a third output; they are
    # the layout, and they travel with it.
    rc_ls, listing, _ = stage.sh(
        f"cd {shlex.quote(stage.path or '.')} && ls -1 *.mag", timeout=120)
    children: List[str] = []
    if rc_ls == 0:
        # An interactive-login shell in an EDA image prints a banner on
        # stdout, so the listing is filtered to plain file names in the stage
        # rather than trusted whole. An unfiltered token here is an absolute
        # path from that banner, and joining it to the block directory
        # escapes the project entirely.
        for name in sorted(_MAG_NAME_RE.findall(listing)):
            if name in ("layout.mag", "a5probe.mag", "a5probe_join.mag",
                        "a5probe_fold.mag"):
                continue
            got, _ = stage.get(name, bdir / name)
            if got:
                children.append(name)
    report["layout_cells"] = children
    if not ok_mag:
        report["result"] = "NO_ARTEFACT"
        report["reason"] = f"magic reported success but layout.mag did not " \
                           f"come back: {err_mag}"
        return RC_REFUSED, report
    if not ok_gds:
        report["gds_note"] = f"{blockname}.gds did not come back: {err_gds}"
    else:
        note = add_placement_boundary(stage, magicrc, blockname, bdir / f"{block}.gds")
        if note is not None:
            report["gds_note"] = note

    from analog_a5_layout_check import die_fit
    report["die_fit"] = die_fit(project, block)

    report["result"] = "OK"
    report["shapes_painted"] = len(plan.shapes)
    report["terminal_access_necks"] = list(plan.access_necks)
    # WHAT THE GENCELLS LEFT UNROUTED AND TOO SMALL, and what became of it.
    # See `floating_metal_patches`.
    fl = dict(plan.island_patches)
    fl["patches"] = fl.get("patches", [])[:50]
    report["floating_device_metal"] = fl
    report["pins"] = [{
        "net": p["net"], "index": p["index"], "layer": p["layer"],
        "lef_layer": p["lef_layer"], "lef_type": p["lef_type"],
        "use": p["use"], "rail": p["rail"],
        "box_um": [round(v / lam, 4) for v in p["label_box"]],
        "strip_um": [round(v / lam, 4) for v in p["strip_box"]],
        "width_um": round(p["width_lam"] / lam, 4),
        "cuts_per_via": p["cuts_per_via"],
        "em": (pin_spec or {}).get("ports", {}).get(p["net"], {}).get("em"),
    } for p in sorted(plan.pins, key=lambda q: q["index"])]
    report["deviations"] = plan.deviations
    report["deviation_summary"] = _summarise(plan.deviations)
    # Beside the shortfall list, never inside it: what the bulk-tap search
    # actually examined. An empty `deviations` with `examined == 0` is a
    # check that did not run, and the two must not read the same.
    report["bulk_tap"] = bulk_tap_denominator(plan)
    why_refused = bulk_tap_refusal(report["bulk_tap"])
    if why_refused:
        # The layout has been written by now; the record says the search that
        # was supposed to grade its bulk taps entered no device, so the exit
        # code says the same rather than leaving an empty shortfall list to
        # be read as a clean one (vibe-ic#2129).
        report["result"] = BULK_TAP_VACUOUS
        report["reason"] = why_refused
        return RC_REFUSED, report
    report["layout_mag"] = str(bdir / "layout.mag")
    report["layout_gds"] = str(bdir / f"{block}.gds") if ok_gds else None

    # A DRAWN SHORT IS BLOCKING. The layout is still written and still
    # reported — a reader repairing this needs the geometry — but the exit
    # code says the emitter did not draw this netlist. See `blocking_shorts`.
    shorts = blocking_shorts(plan.deviations)
    over = [d for d in plan.deviations
            if d.get("quantity") == OVER_MAXIMUM_QUANTITY]
    if shorts or over:
        report["result"] = "SHORTED" if shorts else "CLAMPED_GEOMETRY"
        if shorts:
            report["shorts"] = shorts
        if over:
            report["clamped_devices"] = over
        parts = []
        if shorts:
            parts.append(f"{len(shorts)} pair(s) of routed nets are ONE "
                         f"conductor in the layout this emitter drew, each "
                         f"recorded above with the chain of rectangles that "
                         f"joins them")
        if over:
            parts.append(f"{len(over)} device(s) were asked for above the "
                         f"PDK's own stated maximum, which the gencell does "
                         f"not refuse but CLAMPS, so the drawn device is not "
                         f"the one this netlist asks for")
        report["reason"] = (
            "; ".join(parts) + ". The layout and its GDS are written so the "
            "geometry can be read, and the exit code is non-zero because the "
            "netlist was not drawn.")
        return RC_FORBIDDEN, report
    if report["die_fit"]["status"] == "FAIL":
        report["result"] = "OUTSIDE_DOCUMENTED_DIE"
        report["reason"] = "actual layout footprint exceeds or cannot establish the documented die bound"
        return RC_FORBIDDEN, report
    return RC_OK, report


def bulk_tap_denominator(plan: "Plan") -> dict:
    """WHAT THE BULK-TAP CHECK ACTUALLY EXAMINED (vibe-ic#2056 item 3).

    `deviations` answers "did I find a shortfall?". It does not answer "did I
    look at anything?", and for this particular check the two have been
    conflated since the check was written: `choose_tap`, the clearance floor
    and `bulk_tap_row_separation_lambda` run only for a device whose guard
    ring `ring_layer_of` identifies, and on this PDK's gencell children it
    identifies none. Every such run published an empty shortfall list, which
    reads as "the floor was met" and means "the floor was never applied".

    So the count is stated in the repo's own zero-denominator shape
    (`_gate_denominator.Denominator`), whose constructor REFUSES a zero with
    no reason — a silence cannot be reintroduced by omission here, only by
    writing down a reason, and a written reason is reviewable.

    This is a DISCLOSURE, not a verdict: no exit code, no gate and no
    deviation depends on it. Nested under its own key rather than the
    canonical top-level `denominator`, because this producer is an emitter
    and does not claim to be one of the registered gates that key sweeps.

    chip-AGNOSTIC: nothing here names a device, a layer or a PDK; the reason
    quotes the layer the gencell itself emitted, when there was one."""
    considered = int(getattr(plan, "bulk_tap_considered", 0))
    examined = int(getattr(plan, "bulk_tap_examined", 0))
    unexamined = list(getattr(plan, "bulk_tap_unexamined", []))
    reason = ""
    if examined == 0:
        if considered == 0:
            reason = ("no device reached the bulk-tap search: this block "
                      "routed no device at all")
        else:
            why = sorted({str(r.get("reason")) for r in unexamined})
            reason = (
                f"the bulk-tap search ran on 0 of {considered} routed "
                f"device(s), so the clearance floor and the row-separation "
                f"check were NOT EVALUATED — which is not the same as met. "
                f"Reason(s) given by the devices themselves: "
                + "; ".join(why))
    searched = list(getattr(plan, "bulk_tap_searched", []))
    quantities = ("bulk_tap_clearance_lambda",
                  "bulk_tap_row_separation_lambda")
    shortfall = sorted({d.get("device") for d in getattr(plan, "deviations", ())
                        if d.get("quantity") in quantities})
    details: Dict[str, Any] = {
        # MEMBERSHIP (vibe-ic#2129): the population by name, so the shortfall
        # list is CHECKABLE as a subset of it rather than compared by count.
        "searched": searched,
        "ring_layer": dict(getattr(plan, "bulk_tap_ring_layer", {})),
        "shortfall_devices": shortfall,
        "shortfall_quantities": list(quantities),
        "tappable_not_searched": [r.get("device") for r in unexamined
                                  if r.get("tappable")],
        "not_tappable": [r.get("device") for r in unexamined
                         if not r.get("tappable")],
        "membership_note": (
            "`shortfall_devices` is a SUBSET of `searched` by construction; "
            "a name here that is not in `searched` would be a shortfall of a "
            "search that never ran"),
    }
    if unexamined:
        details["unexamined"] = unexamined
    return _den.Denominator(
        unit="routed devices whose guard ring the bulk-tap search could enter",
        examined=examined, considered=considered,
        not_applicable_reason=reason,
        details=details,
    ).as_dict()


#: The result A5 reports when the bulk-tap search examined nothing while a
#: device the PDK says HAS a body connection went unsearched.
BULK_TAP_VACUOUS = "BULK_TAP_SEARCH_EXAMINED_NOTHING"


def bulk_tap_refusal(bulk_tap: dict) -> str:
    """The reason A5 refuses this bulk-tap disclosure, or "" to accept it.

    THE ONE PLACE THE DISCLOSURE BECOMES A VERDICT, and only in the direction
    #2129 asks for. `bulk_tap_denominator` above is bookkeeping and stays
    that way: it moves no exit code on its own, which is what
    `test_the_disclosure_changes_no_verdict` holds. What moves here is
    narrower — a search that examined NOTHING while the PDK says at least one
    device HAS a body connection is the #2129 defect reproducing, and a run
    that writes a layout and exits 0 on it publishes an empty shortfall list
    that reads as a clean bulk-tap result. That is the shape this issue
    exists to make impossible.

    THE CONTROL is the other zero, and it is not refused: a block whose every
    device carries no body connection at all — a capacitor bank — examines
    nothing for a reason that is a property of the devices. It says so in the
    same record. Without that split the refusal would fire on every such
    block and could not be trusted anywhere."""
    if int(bulk_tap.get("examined", 0)) != 0:
        return ""
    if bulk_tap.get("details", {}).get("tappable_not_searched"):
        return str(bulk_tap.get("not_applicable_reason", ""))
    return ""


#: The deviation quantity `clearance_deviations` writes for a drawn short.
#: One name, used by the producer's exit code and by the A5 gate, so the two
#: cannot drift apart.
SHORT_QUANTITY = "routed_nets_per_conductor"

#: The deviation quantity `over_maxima` writes for a device the PDK's gencell
#: cannot draw at the size the netlist asks for.
OVER_MAXIMUM_QUANTITY = "device_geometry_above_pdk_maximum"

#: Every quantity that is NOT a clearance the sign-off deck adjudicates.
#: Each one says the emitter did not draw THIS netlist, so each one is
#: blocking, and the A5 gate reads the same set out of the same record.
BLOCKING_QUANTITIES = (SHORT_QUANTITY, OVER_MAXIMUM_QUANTITY)


def blocking_deviations(deviations: Sequence[dict]) -> List[dict]:
    """Every deviation that says the emitter did not draw THIS netlist.

    See `blocking_shorts` for why a short is not a clearance; a device the
    PDK's gencell silently CLAMPED is the same kind of statement, measured
    the same way and in the same record — the geometry on disk is not the
    geometry the netlist asked for, and no deck adjudicates that away."""
    return [d for d in deviations
            if d.get("quantity") in BLOCKING_QUANTITIES]


def blocking_shorts(deviations: Sequence[dict]) -> List[dict]:
    """The deviations that say this layout JOINS TWO ROUTED NETS.

    WHY THIS ONE IS NOT A DEVIATION LIKE THE OTHERS. Everything else this
    emitter records is a CLEARANCE it predicts and the sign-off deck
    adjudicates: drawn, recorded, and left to the deck, because the deck is
    the authority on whether 0.205 um is far enough. A short is not that
    kind of statement. It is not a distance the deck might yet permit; it is
    two nets of the netlist being one conductor in the layout, measured by
    union-find over this emitter's OWN manifest plus the placed gencells'
    own geometry, with the chain of rectangles that joins them printed
    beside it. No deck adjudicates it away, and the sign-off LVS that
    eventually says `mismatch` is telling the reader the symptom of a defect
    this emitter could already name.

    MEASURED on u_hawaii_adc (ihp-sg13g2, image 0.3.46): 13 of these — 1 on
    `ldo`, 12 on `delta_sigma` — while A5 exited 0 on both blocks and the
    per-block LVS answered `mismatch` with nothing in the flow able to say
    why. A design that carries none is untouched: this is the whole
    difference the rule makes to a clean block's exit code."""
    return [d for d in deviations if d.get("quantity") == SHORT_QUANTITY]


def _summarise(devs: Sequence[dict]) -> Dict[str, dict]:
    out: Dict[str, dict] = {}
    for d in devs:
        q = out.setdefault(d["quantity"], {"count": 0, "worst_shortfall": 0})
        q["count"] += 1
        sf = d.get("shortfall")
        if isinstance(sf, (int, float)) and sf > q["worst_shortfall"]:
            q["worst_shortfall"] = sf
    return out


def _plugin_version() -> str:
    for up in Path(__file__).resolve().parents:
        meta = up / ".claude-plugin" / "plugin.json"
        if meta.is_file():
            try:
                return json.loads(meta.read_text()).get("version", "unknown")
            except (OSError, ValueError):
                break
    return "unknown"


def _finish(out: dict, args, rc: int) -> int:
    """Print the report and, when asked, write it — on EVERY path.

    A run that ends in ENV_UNAVAILABLE is exactly the run whose report a
    reader most needs, so it is written like any other."""
    print(json.dumps(out, indent=2))
    if getattr(args, "json", None):
        _aa.write_text(Path(args.json), json.dumps(out, indent=2) + "\n")
    return rc


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("project_dir", type=Path)
    ap.add_argument("--block", action="append", default=[])
    ap.add_argument("--container", default="")
    ap.add_argument("--magicrc")
    ap.add_argument("--pdk-root")
    ap.add_argument("--family", default="ihp-sg13g2")
    ap.add_argument("--gencell-tcl")
    ap.add_argument("--drc-tech")
    ap.add_argument("--magic-tech")
    ap.add_argument("--tech-lef",
                    help="the PDK tech LEF the pins are placed and sized by "
                         "(default: <pdk-root>/<family>/libs.ref/*/lef/"
                         "*tech*.lef)")
    ap.add_argument("--wire-width-um", type=float,
                    default=DEFAULT_WIRE_W_UM)
    ap.add_argument("--via-pad-half-um", type=float,
                    default=DEFAULT_VIA_PAD_HALF_UM)
    ap.add_argument("--max-row-width-um", type=float, default=1000.0)
    ap.add_argument("--floorplan", help="declared banks and native routing, as JSON")
    ap.add_argument("--shared-capacitor-escapes", action="store_true",
                    help="share identical same-net capacitor escapes and allocate local rail tracks")
    ap.add_argument("--left-right-regions", action="store_true",
                    help="place CMIM and OTA rows in left/right regions with shared M2 track allocation")
    ap.add_argument("--routing-intent", help="versioned declared routing-intent JSON")
    ap.add_argument("--json")
    args = ap.parse_args(argv)
    if args.left_right_regions and not args.shared_capacitor_escapes:
        ap.error("--left-right-regions requires --shared-capacitor-escapes")
    if not math.isfinite(args.max_row_width_um) or args.max_row_width_um <= 0:
        ap.error("--max-row-width-um must be finite and positive")

    if args.routing_intent is not None:
        try:
            import analog_routing_intent as intent
            intent.parse_intent(json.loads(args.routing_intent))
        except (ValueError, intent.IntentRefusal) as exc:
            out = {"producer": PRODUCER, "schema": SCHEMA,
                   "result": "REFUSED", "reason": f"ROUTING_INTENT_SCHEMA: {exc}", "blocks": {}}
            return _finish(out, args, RC_REFUSED)

    project = args.project_dir.resolve()
    blocks = list(args.block) or list(load_block_list(project) or [])
    out: dict = {"producer": PRODUCER, "schema": SCHEMA,
                 "version": _plugin_version(),
                 "project": str(project), "blocks": {}}
    if not blocks:
        out["result"] = "NO_BLOCKS"
        out["reason"] = ("no analog block is declared and none was named; "
                         "there is nothing for A5 to draw")
        return _finish(out, args, RC_OK)

    host_tmp = Path(tempfile.mkdtemp(prefix="a5_layout_emit."))
    stage = Stage(args.container, host_tmp)
    opened, why = stage.open()
    if not opened:
        out["result"] = "ENV_UNAVAILABLE"
        out["tool"] = "docker/container"
        out["reason"] = (f"ENV_UNAVAILABLE: magic is reached through the EDA "
                         f"container and the container is not: {why}. A5 "
                         f"emits NO layout.mag rather than a fabricated one.")
        return _finish(out, args, RC_ENV_UNAVAILABLE)

    try:
        rc_tool, _, _ = stage.sh("command -v magic", timeout=120)
        if rc_tool != 0:
            out["result"] = "ENV_UNAVAILABLE"
            out["tool"] = "magic"
            out["reason"] = (
                f"ENV_UNAVAILABLE: `magic` is not on PATH in "
                f"{args.container or 'this host'}. A5 draws with Magic's own "
                f"PDK gencells; without it there is no layout, and a "
                f"fabricated layout.mag is worse than none.")
            return _finish(out, args, RC_ENV_UNAVAILABLE)

        if not args.pdk_root:
            rc_root, root, _ = stage.sh('printf "%s" "${PDK_ROOT:-}"', timeout=120)
            args.pdk_root = root.strip() if rc_root == 0 else ""
            if not args.pdk_root and not all((args.magicrc, args.gencell_tcl,
                                             args.drc_tech, args.magic_tech)):
                out["result"] = "ENV_UNAVAILABLE"
                out["tool"] = "pdk"
                out["reason"] = "ENV_UNAVAILABLE: selected runtime declares no PDK_ROOT"
                return _finish(out, args, RC_ENV_UNAVAILABLE)
        magicrc = args.magicrc or (
            f"{args.pdk_root}/{args.family}/libs.tech/magic/{args.family}.magicrc")
        facts, why = read_pdk(stage, args.pdk_root, args.family,
                              args.gencell_tcl, args.drc_tech,
                              args.magic_tech, args.tech_lef)
        if facts is None:
            out["result"] = "ENV_UNAVAILABLE"
            out["tool"] = "pdk"
            out["reason"] = why
            return _finish(out, args, RC_ENV_UNAVAILABLE)

        worst = RC_OK
        for block in blocks:
            try:
                rc, rep = emit_block(project, block, stage, magicrc, facts,
                                     args)
            except Refusal as exc:
                rc, rep = RC_REFUSED, {"block": block, "result": "REFUSED",
                                       "reason": str(exc)}
            except MagicError as exc:
                rc, rep = RC_REFUSED, {"block": block, "result": "TOOL_ERROR",
                                       "reason": str(exc)}
            rep["version"] = out["version"]
            out["blocks"][block] = rep
            worst = max(worst, rc)
            # the provenance is written on EVERY outcome, not only the good
            # one: a block directory that still holds a layout must also hold
            # this producer's latest word about it, or the newest thing on
            # disk is an artefact nobody has vouched for.
            bdir = _pl.analog_dir(project) / block
            if bdir.is_dir():
                (bdir / "layout_provenance.json").write_text(
                    json.dumps(rep, indent=2) + "\n")
            print(f"LAYOUT: {'OK' if rc == RC_OK else rep.get('result')} "
                  f"[{block}] "
                  f"{len(rep.get('deviations', []))} deviation(s)")
    finally:
        stage.close()
        shutil.rmtree(host_tmp, ignore_errors=True)

    out["result"] = "OK" if worst == RC_OK else "NOT_OK"
    return _finish(out, args, worst)


if __name__ == "__main__":
    sys.exit(main())
