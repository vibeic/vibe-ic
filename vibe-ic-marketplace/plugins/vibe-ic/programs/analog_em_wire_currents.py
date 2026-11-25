#!/usr/bin/env python3
"""Measured current in every extracted wire segment of an analog block.

`extract` runs Magic's `extresist segments` on the block's A5 layout: the
unsimplified resistance network and, from the same run, `<cell>.res.geom.jsonl`
with every resistor segment's layer, exact width/length (or via cut array) and
the node names ext2spice writes. `measure` runs ngspice OP on the caller's deck
with its A3 DUT include replaced by that network; each segment's current is the
native (Va-Vb)/R of its own SPICE resistor. An OP is the deck at t=0, so a deck
with a clock or any other time-varying source is refused there: a clocked
block's workload is `measure_tran`, a transient of the deck's own stimulus
(sources brought up from zero with the deck's own power-on ramp, clock
running). Its window (analog_native_em.transient_workload, re-run by the
grader on the executed deck) runs to the bench's own declared stop, or holds
one complete conversion of an incremental block between two starts of its
declared reset (count and reset each with a project path:line source, input
held DC); a caller budget is an observation run that can FAIL, never PASS.
Average, RMS and peak are recorded per segment over the window and each half.

The outputs are one `analog_native_em` case (receipt, geometry, spice,
extraction_receipt) in the shape `grade_case` reads. No limit is read or
written here; grading belongs to the consumer. Tools run under the shared
progress-stall supervisor, with no wall-clock bound.
"""
from __future__ import annotations

import argparse
import math
from fractions import Fraction
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import _analog_a8_extraction_wrapper as wrapper  # noqa: E402
import analog_a7_post_layout_emit as a7  # noqa: E402
import analog_a8_hardmacro_emit as a8  # noqa: E402
import analog_bound_measurements as measured  # noqa: E402
import analog_native_em as em  # noqa: E402
import magic_extract_spice_emit as mx  # noqa: E402

_SKIP = re.compile(r"(?i)^\.(?:end|op|tran|ac|dc|noise|tf|pz|sens|disto|save|temp|"
                   r"meas\w*|print|plot|probe|four)\b")


def _write(path: Path, value: dict) -> None:
    path.write_text(json.dumps(value, indent=2) + "\n")


def _outputs(work: Path) -> dict:
    return {str(p): {"path": str(p)} for p in sorted(work.iterdir())
            if p.is_file() and p.name != "command.json"}


def extract(project: Path, block: str, *, container: str, pdk_root: str,
            out_dir: Path) -> dict:
    """One unsimplified extraction of the block layout, with segment geometry."""
    project, work = Path(project).resolve(), Path(out_dir).resolve()
    work.mkdir(parents=True, exist_ok=False)
    bdir = project / "phase3" / "analog" / block
    native = block + "__em"
    record = {"block": block, "native_subckt": native, "status": "NOT_MEASURED"}
    try:
        layout = bdir / "layout.mag"
        if not layout.is_file():
            raise ValueError(f"no A5 layout at {layout}")
        tech = a8.layout_tech(bdir)
        rcfile = a8.magicrc_for(pdk_root, container, tech)
        ok, why = a8._stage_layout_subtree(layout, work, block)
        if not ok:
            raise ValueError(why)
        options = mx.MagicResimExtractOptions(extresist_segments=True, extresist_mindelay_ps=0)
        script = work / "em_extract.tcl"
        script.write_text("\n".join([f"load {block}", "select top cell",
                                     f"flatten -dotoplabels {native}", ""])
                          + mx.build_extraction_tcl(native, f"{native}.spice", options)
                          # the same extraction without resistors: the net names netgen compares
                          + f"ext2spice extresist off\next2spice cthresh infinite\n"
                          f"ext2spice -o {native}_nets.spice\n"
                          + "quit -noprompt\n")
        record.update(magic_rc=rcfile, magic_tech=f"{Path(rcfile).parent}/{tech}.tech",
                      netgen_setup=f"{Path(rcfile).parent.parent}/netgen/{tech}_setup.tcl",
                      nets_spice=str(work / f"{native}_nets.spice"),
                      layout=str(layout), script=str(script))
        rc, out, err = a8._docker_exec(
            container, f"cd {shlex.quote(str(work))} && magic -dnull -noconsole "
            f"-rcfile {shlex.quote(rcfile)} {shlex.quote(str(script))}", marker=str(script))
        (work / "magic.log").write_text((out or "") + (err or ""))
        spice, geometry = work / f"{native}.spice", work / f"{native}.res.geom.jsonl"
        record.update(returncode=rc, spice=str(spice), geometry=str(geometry))
        if rc == 0 and spice.is_file() and geometry.is_file():
            record["status"] = "PASS"
        else:
            record["detail"] = f"Magic rc={rc}; see magic.log"
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        record["detail"] = str(exc)
    record["outputs"] = _outputs(work)
    _write(work / "command.json", record)
    return {**record, "receipt": str(work / "command.json")}


_SOURCE = re.compile(r"(?i)^([vi]\S*)\s+(\S+)\s+(\S+)\s+(.*)$")


def _deck(project: Path, block: str, testbench: Path, post: Path) -> tuple[list, list]:
    """The caller's deck, its one A3 DUT include replaced by `post`.

    Returns the circuit lines (analyses, saves and .temp removed) and the
    lines of its .control block (where a deck may state its own `tran`)."""
    source = (Path(project) / "phase3" / "analog" / block / f"{block}.sp").resolve()
    include = re.compile(r'''(?i)^\s*\.(?:include|inc)\s+"([^"]+)"''')
    body, control_lines, replaced, control = [], [], 0, False
    text = measured.contextual_template(Path(testbench).read_text(), Path(testbench).parent)
    for line in wrapper.logical_lines(text):
        stripped = line.strip()
        if re.match(r"(?i)^\.control\b", stripped):
            control = True
        if control:
            control = not re.match(r"(?i)^\.endc\b", stripped)
            control_lines.append(stripped)
            continue
        found = include.match(stripped)
        if found and Path(found.group(1)).resolve() == source:
            body.append(f'.include "{post}"')
            replaced += 1
            continue
        if _SKIP.match(stripped):
            continue
        body.append(line)
    if replaced != 1:
        raise ValueError(f"deck must include the A3 DUT {source} exactly once")
    return body, control_lines


def _sources(body: list) -> list:
    """Top-level independent sources: (index, name, n+, n-, kind, values)."""
    found, depth = [], 0
    for index, line in enumerate(body):
        stripped = line.strip()
        if re.match(r"(?i)^\.subckt\b", stripped):
            depth += 1
        elif re.match(r"(?i)^\.ends\b", stripped):
            depth -= 1
        match = _SOURCE.match(stripped)
        if depth or not match:
            continue
        name, plus, minus, value = match.groups()
        value = re.sub(r"(?i)^dc\s+", "", value.strip())
        function = em.TIME_FUNCTION.search(value)
        if function:
            numbers = [a7.spice_number(v) for v in re.split(r"[\s,]+", function.group(2).strip()) if v]
            found.append((index, name, plus, minus, function.group(1).lower(), numbers))
        else:
            number = a7.spice_number(value)
            found.append((index, name, plus, minus, "dc" if number is not None else "other",
                          [number] if number is not None else [value]))
    return found


def _workload_convention() -> dict:
    table = Path(__file__).resolve().parent.parent / "flow" / "rtl_conventions.json"
    entry = json.loads(table.read_text())["analog_em_workload_window"]
    return {"table": "flow/rtl_conventions.json#analog_em_workload_window", "label": entry["label"]}


def op_deck(project: Path, block: str, testbench: Path, post: Path,
            temperature_c: float) -> str:
    """An OP deck: the caller's DC deck, its A3 DUT replaced by `post`."""
    body, _ = _deck(project, block, testbench, post)
    # Any time function on any source line (also `dc 0 pulse(...)`, and in a
    # testbench subcircuit), and any B-source of time, varies in time.
    varying = [line.split()[0] for line in body if line.split()
               and line.split()[0][0].lower() in "vib"
               and (em.TIME_FUNCTION.search(line) or
                    (line.split()[0][0].lower() == "b" and re.search(r"(?i)\btime\b", line)))]
    if varying:
        raise ValueError("an OP is this deck at t=0, not its workload: time-varying sources "
                         + ", ".join(varying) + " (a clocked block's case is measure_tran)")
    precision, _ = a8._native_op_precision(body)
    solver, _ = a8._native_op_solver(body)
    return "\n".join([*body, *precision, *solver, f".temp {temperature_c:.17g}",
                      ".save all", ".op", ".end", ""])


def tran_deck(project: Path, block: str, testbench: Path, post: Path, temperature_c: float,
              periods: int | None = None, *, step_s: float | None = None,
              clock_source: str | None = None, workload: dict | None = None) -> tuple[str, dict]:
    """The deck's own stimulus as a transient from zero.

    Every DC source is brought up from 0 V/A with the deck's own power-on
    ramp (the time its PWL rails reach their first nonzero point), so the
    t=0 operating point is the all-zero state. The run stops at the end of
    the declared conversion when `workload` = {"periods": clock periods,
    "source": "<document>:<line>"} comes from the case file (whole common
    periods covering it), else at the bench's own declared stop. `periods`
    alone is a caller budget: an observation run that can FAIL, never PASS.
    Window and coverage come from analog_native_em.transient_workload, the
    same function the grader re-runs on the executed deck.
    """
    body, control = _deck(project, block, testbench, post)
    sources = _sources(body)
    other = [s[1] for s in sources if s[4] not in ("dc", "pwl", "pulse")]
    if other:
        raise ValueError("unsupported transient sources: " + ", ".join(other))
    for _, name, _, _, kind, values in sources:
        if kind == "pwl" and (len(values) < 4 or len(values) % 2 or values[1] != 0 or values[0] != 0):
            raise ValueError(f"PWL source {name} must start at (0, 0)")
        if kind == "pulse" and (len(values) < 7 or values[0] != 0):
            raise ValueError(f"PULSE source {name} must start at 0 and state its period")
    frame = em.workload_frame("\n".join(body), clock_source)
    ramp = frame["ramp"]
    if any(s[4] == "dc" and s[5][0] != 0 for s in sources) and not ramp:
        raise ValueError("deck declares no power-on ramp (a PWL from 0) to bring its DC sources up with")
    stated = em.deck_tran("\n".join([*body, *control]))
    if step_s is None:
        step_s = float(stated[0]) if stated else None
    if not step_s or step_s <= 0:
        raise ValueError("deck states no transient step")
    begin, common, clock = frame["begin"], frame["common"], frame["clock"]
    if workload is not None:
        count = workload.get("periods")
        if clock is None or isinstance(count, bool) or not isinstance(count, int) or count < 1 \
                or not workload.get("source") or not isinstance(workload.get("reset"), dict):
            raise ValueError("declared workload needs one running PULSE clock, a positive integer periods, "
                             "its source and the declared reset {node, active, source}")
        # long enough to hold one complete conversion whatever the reset phase:
        # 2 x count + 1 clock periods after begin, in whole common periods
        span = (2 * count + 1) * clock["period"]
        stop = begin + (math.ceil(span / common) * common if common else span)
        workload = {**workload, **({"clock_source": clock_source} if clock_source else {})}
    elif periods:
        if clock is None:
            raise ValueError("a period budget needs exactly one running PULSE clock (or clock_source)")
        stop = clock["start"] + periods * clock["period"]
    elif stated and stated[1] is not None:
        stop = stated[1]
    else:
        raise ValueError("workload length not declared: no declared conversion length and no deck stop")
    for index, name, plus, minus, kind, values in sources:
        if kind == "dc" and values[0] != 0:
            body[index] = f"{name} {plus} {minus} pwl(0 0 {float(ramp)!r} {values[0]!r})"
    text = "\n".join([*body, ".options klu", f".temp {temperature_c:.17g}", ".save all",
                      f".tran {float(step_s)!r} {float(stop)!r} 0.0", ".end", ""])
    graded = em.transient_workload(text, Path(testbench).read_text(), workload, project=project)
    rule = {**graded["workload_rule"], "convention": _workload_convention(),
            "stop_rule": ("one complete declared conversion (reset to reset)" if workload is not None else
                          f"observation run: caller budget of {periods} clock periods" if periods else
                          "bench's own declared stop")}
    analysis = {"kind": "TRAN", "step_s": float(step_s), "stop_s": float(stop), "start_s": 0.0,
                "temperature_c": float(temperature_c),
                "clock_source": clock["source"] if clock else None,
                "clock_period_s": float(clock["period"]) if clock else None,
                "clock_start_s": float(clock["start"]) if clock else None,
                "power_on_ramp_s": float(ramp), "workload": workload, "workload_rule": rule,
                "window_s": graded["window_s"]}
    return text, analysis


def _prepare(project: Path, block: str, extraction: dict, work: Path) -> dict:
    if extraction.get("status") != "PASS":
        raise ValueError("extraction did not pass: " + str(extraction.get("detail")))
    bdir = project / "phase3" / "analog" / block
    raw, geometry = Path(extraction["spice"]), Path(extraction["geometry"])
    source = bdir / f"{block}.sp"
    ports = wrapper.native_ports(source.read_text(), block)
    text, interface = wrapper.build_wrapper(raw.read_text(), extraction["native_subckt"], ports)
    interface_sp, post = work / "interface.sp", work / "post.sp"
    interface_sp.write_text(text)
    post.write_text("\n".join([
        *a7.model_binding_lines(source.read_text(), bdir, work),
        f'.include "{raw}"', f'.include "{interface_sp}"',
        f".subckt {block} {' '.join(ports)}",
        f"Xrcx {' '.join(ports)} {interface['wrapper_subckt']}", f".ends {block}", ""]))
    return {"raw": raw, "geometry": geometry, "source": source, "interface": interface,
            "interface_sp": interface_sp, "post": post}


def _with_body_saves(text: str, block: str, prepared: dict) -> str:
    """The deck plus a .save card for the body current of every extracted
    resistor whose PDK model states one (analog_native_em.library_body_elements):
    the grader grades a PDK-rated body from that native current."""
    outer = [line.split()[0].lower() for line in wrapper.logical_lines(text)
             if line.lower().startswith("x") and line.split()[-1].lower() == block.lower()]
    if len(outer) != 1:
        return text
    elements = em.library_body_elements(prepared["post"], skip=(prepared["raw"],))
    cards = [card for card, _ in em.saved_body_vectors(
        prepared["raw"].read_text(), f"{outer[0]}.xrcx.xnative.", elements).values()]
    return text.replace("\n.save all\n", "\n.save all\n" + "".join(c + "\n" for c in cards), 1)


def _body_capture_vectors(prepared: dict, resolve, spice_text: str) -> set:
    elements = em.library_body_elements(prepared["post"], skip=(prepared["raw"],))
    return {vector for _, vector in em.saved_body_vectors(
        spice_text, resolve.native_prefix, elements).values()}


def _run(project: Path, block: str, work: Path, deck: Path, capture: Path, container: str,
         ngspice_bin: str | None, record: dict, prepared: dict, testbench: Path) -> str | None:
    """Run ngspice on `deck`; returns the native failure detail, if any."""
    inputs = [prepared["source"], prepared["raw"], prepared["geometry"], Path(testbench),
              prepared["interface_sp"], prepared["post"], deck]
    views = {str(p): {"path": str(p)} for p in inputs}
    views.update({v["path"]: v for v in measured.consumed_input_views(project, deck).values()})
    record.update(interface=prepared["interface"], deck=str(deck), inputs_before=views)
    binary, why = a8._selected_native_binary(container, ngspice_bin)
    if binary is None:
        raise ValueError(why)
    startup = {}
    if container in ("", "host"):
        from analog_native_flow import _local_ngspice_startup
        startup, _ = _local_ngspice_startup(project, project / "phase3" / "analog" / block,
                                            os.environ.get("VIBEIC_EDA_IMAGE"))
    env = " ".join(f"{k}={shlex.quote(str(v))}" for k, v in startup.items())
    log = work / "native.log"
    rc, out, err = a8._docker_exec(
        container, f"cd {shlex.quote(str(work))} && {env} OMP_NUM_THREADS=1 "
        f"OMP_WAIT_POLICY=PASSIVE GOMP_SPINCOUNT=0 {shlex.quote(binary['path'])} -b "
        f"-o {log.name} -r {capture.name} {shlex.quote(str(deck))}", marker=str(deck))
    if not log.is_file():
        log.write_text((out or "") + (err or ""))
    record.update(returncode=rc, native_binary=binary)
    import analog_real_corner_sweep as sweep
    transcript = log.read_text(errors="replace")
    failures = [str(f) for f in sweep._scan_analysis_failures(transcript) if f]
    if failures or a8._INVALID_OP_RE.search(transcript) or re.search(
            r"(?i)fatal error|simulation(?:\(s\))? aborted|timestep too small", transcript):
        record.update(status="FAIL", native_failures=failures,
                      detail="native analysis failed; see native.log")
        return record["detail"]
    if rc != 0 or not capture.is_file():
        record["detail"] = f"ngspice rc={rc} wrote no {capture.name}; see native.log"
        return record["detail"]
    return None


def _match_reset_net(project: Path, block: str, extraction: dict, reset: dict, work: Path,
                     container: str) -> None:
    """netgen LVS of the unresistored extraction against the A3 source, then
    netgen's own `matching` query for the declared reset node; the transcript
    (verdict + VIBEIC_MATCH line) is netgen_reset.log, read by the grader."""
    bdir = project / "phase3" / "analog" / block
    source = bdir / f"{block}.lvs.cdl"
    source = source if source.is_file() else bdir / f"{block}.sp"
    node = reset["node"].split(".", 1)[-1]
    # The PDK setup, then series merging for every resistor device class the
    # source uses (the layout draws one schematic resistor as series units).
    setup = work / "netgen_reset_setup.tcl"
    resistors = sorted({[tok for tok in line.split() if "=" not in tok][-1]
                        for line in wrapper.logical_lines(source.read_text())
                        if line[:1].lower() == "r" and len([tok for tok in line.split() if "=" not in tok]) >= 4
                        and a7.spice_number([tok for tok in line.split() if "=" not in tok][-1]) is None})
    setup.write_text(f"source {extraction['netgen_setup']}\n" + "".join(
        f"catch {{property \"-circuit{side} {name}\" series enable}}\n" for name in resistors for side in (1, 2)))
    script = work / "netgen_reset.tcl"
    script.write_text(
        f"lvs {{{extraction['nets_spice']} {extraction['native_subckt']}}} {{{source} {block}}} "
        f"{setup} {work / 'netgen_reset.out'}\n"
        f"if {{[catch {{netgen::matching nodes {node}}} found]}} "
        f"{{puts \"VIBEIC_NOMATCH {node} $found\"}} else {{puts \"VIBEIC_MATCH {node} $found\"}}\n"
        "quit\n")
    rc, out, err = a8._docker_exec(container, f"cd {shlex.quote(str(work))} && netgen -batch source "
                                   f"{shlex.quote(str(script))}", marker=str(script))
    report = work / "netgen_reset.out"
    verdict = report.read_text(errors="replace") if report.is_file() else ""
    (work / "netgen_reset.log").write_text((out or "") + (err or "") + f"\nnetgen rc={rc}\n" + verdict)


def _case(work: Path, extraction: dict, record: dict, name: str | None, **setting) -> dict:
    record["outputs"] = _outputs(work)
    _write(work / "command.json", record)
    case = {"receipt": str(work / "command.json"), "geometry": extraction.get("geometry"),
            "spice": extraction.get("spice"), "extraction_receipt": extraction.get("receipt")}
    if name:
        case["name"] = name
    case.update({k: v for k, v in setting.items() if v is not None})
    return {"status": record["status"], "detail": record.get("detail"), "case": case,
            "magic_tech": extraction.get("magic_tech")}


def measure(project: Path, block: str, extraction: dict, *, testbench: Path,
            temperature_c: float, container: str, out_dir: Path,
            conditions: dict | None = None, ngspice_bin: str | None = None,
            name: str | None = None) -> dict:
    """Native OP on the extracted network; one current per resistor segment."""
    project, work = Path(project).resolve(), Path(out_dir).resolve()
    work.mkdir(parents=True, exist_ok=False)
    analysis = {"kind": "OP", "temperature_c": float(temperature_c)}
    record = {"status": "NOT_MEASURED", "analysis": analysis,
              "source_binding": {"source_testbench": str(testbench),
                                 "conditions": {**(conditions or {}),
                                                "temperature_c": analysis["temperature_c"]}},
              "scope": "native OP of the supplied deck on the unsimplified extracted network"}
    try:
        prepared = _prepare(project, block, extraction, work)
        deck, capture = work / "op.sp", work / "op.raw"
        deck.write_text(_with_body_saves(op_deck(project, block, Path(testbench), prepared["post"],
                                                 analysis["temperature_c"]), block, prepared))
        if _run(project, block, work, deck, capture, container, ngspice_bin, record,
                prepared, testbench) is None:
            raw, geometry = prepared["raw"], prepared["geometry"]
            header, *rows = [json.loads(line) for line in geometry.read_text().splitlines()]
            spice_text = raw.read_text()
            resistors = em.bind_native_resistors(header, rows, spice_text)
            resolve, _ = em._vector_resolver(project, block, record, raw)
            values = em.read_op_capture(
                capture, optional_vectors=_body_capture_vectors(prepared, resolve, spice_text))
            currents = []
            for parts, row, resistance in resistors:
                a, b = resolve(parts[1]), resolve(parts[2])
                va, vb = values[a.lower()], values[b.lower()]
                currents.append({**row, "spice_resistor": parts[0], "spice_nodes": parts[1:3],
                                 "spice_resistance_ohm": resistance, "voltage_vectors": [a, b],
                                 "voltage_v": [va, vb], "current_a": (va - vb) / resistance})
            (work / "currents.jsonl").write_text("".join(json.dumps(r) + "\n" for r in currents))
            record.update(status="PASS", measured_segments=len(currents),
                          ideal_segments=len(rows) - len(resistors))
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        record["detail"] = str(exc)
    return _case(work, extraction, record, name)


def measure_tran(project: Path, block: str, extraction: dict, *, testbench: Path,
                 temperature_c: float, container: str, out_dir: Path, periods: int | None = None,
                 conditions: dict | None = None, ngspice_bin: str | None = None,
                 step_s: float | None = None, clock_source: str | None = None,
                 workload: dict | None = None, name: str | None = None) -> dict:
    """A clocked block's workload case: per-segment average/RMS/peak current
    over the whole workload after the power-on ramp, and over each half."""
    project, work = Path(project).resolve(), Path(out_dir).resolve()
    work.mkdir(parents=True, exist_ok=False)
    record = {"status": "NOT_MEASURED",
              "source_binding": {"source_testbench": str(testbench),
                                 "conditions": {**(conditions or {}),
                                                "temperature_c": float(temperature_c)}},
              "scope": "native transient of the supplied deck's own stimulus on the unsimplified "
                       "extracted network; the whole workload after its power-on ramp and each half"}
    try:
        prepared = _prepare(project, block, extraction, work)
        deck, capture = work / "tran.sp", work / "tran.raw"
        text, analysis = tran_deck(project, block, Path(testbench), prepared["post"],
                                   temperature_c, periods, step_s=step_s, clock_source=clock_source,
                                   workload=workload)
        text = _with_body_saves(text, block, prepared)
        deck.write_text(text)
        record["analysis"] = analysis
        settings = work / "settings.json"
        if isinstance((workload or {}).get("reset"), dict):
            _match_reset_net(project, block, extraction, workload["reset"], work, container)
        if _run(project, block, work, deck, capture, container, ngspice_bin, record,
                prepared, testbench) is None:
            raw, geometry = prepared["raw"], prepared["geometry"]
            header, *rows = [json.loads(line) for line in geometry.read_text().splitlines()]
            spice_text = raw.read_text()
            resistors = em.bind_native_resistors(header, rows, spice_text)
            resolve, _ = em._vector_resolver(project, block, record, raw)
            expressions = [(resolve(p[1]), resolve(p[2]), r) for p, _, r in resistors]
            native = em.NativeRaw(
                capture, optional_vectors=_body_capture_vectors(prepared, resolve, spice_text))
            if isinstance((workload or {}).get("reset"), dict):
                times, values, _ = em._reset_trace(native, record, [str(work / "netgen_reset.log")],
                                                   workload["reset"], geometry,
                                                   resolver_for=(project, block, raw))
                graded = em.transient_workload(text, Path(testbench).read_text(), analysis["workload"],
                                               project=project,
                                               reset_trace=(times, values) if times is not None else None)
                analysis["window_s"] = graded["window_s"]
                analysis["workload_rule"] = {**analysis["workload_rule"], **graded["workload_rule"]}
            start, stop = analysis["window_s"]
            middle = (start + stop) / 2
            whole, first, second = em.window_statistics_many(
                native, [(start, stop), (start, middle), (middle, stop)], expressions)
            with (work / "currents.jsonl").open("w") as stream:
                for (parts, row, resistance), (a, b, _), stats, h1, h2 in zip(
                        resistors, expressions, whole, first, second):
                    stream.write(json.dumps({**row, "spice_resistor": parts[0],
                        "spice_nodes": parts[1:3], "spice_resistance_ohm": resistance,
                        "voltage_vectors": [a, b], "current_statistics_a": stats,
                        "current_statistics_halves_a": [h1, h2]}) + "\n")
            record.update(status="PASS", measured_segments=len(resistors),
                          ideal_segments=len(rows) - len(resistors))
        _write(settings, {"analysis": analysis})
        record.setdefault("inputs_before", {})[str(settings)] = {"path": str(settings)}
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        record["detail"] = str(exc)
    return _case(work, extraction, record, name, testbench=str(testbench),
                 workload=(record.get("analysis") or {}).get("workload"))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("project", type=Path)
    ap.add_argument("--block", required=True)
    ap.add_argument("--container", default="")
    ap.add_argument("--pdk-root", required=True)
    ap.add_argument("--testbench", type=Path, help="default: phase3/analog/<block>/tb_<block>.sp")
    ap.add_argument("--temperature-c", type=float, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--name")
    ap.add_argument("--tran", action="store_true", help="clocked block: transient workload case")
    ap.add_argument("--tran-periods", type=int,
                    help="observation run: caller clock-period budget (never PASS or FAIL)")
    ap.add_argument("--workload-periods", type=int, help="declared conversion length in clock periods")
    ap.add_argument("--workload-source", help="project path:line stating --workload-periods")
    ap.add_argument("--reset-node", help="declared per-conversion reset node (e.g. xdut.nrstb)")
    ap.add_argument("--reset-active", choices=("low", "high"), help="the reset node's active level")
    ap.add_argument("--reset-source", help="project path:line naming --reset-node")
    args = ap.parse_args(argv)
    project = args.project.resolve()
    testbench = args.testbench or project / "phase3/analog" / args.block / f"tb_{args.block}.sp"
    extraction = extract(project, args.block, container=args.container,
                         pdk_root=args.pdk_root, out_dir=args.out / "extract")
    workload = ({"periods": args.workload_periods, "source": args.workload_source,
                 "reset": {"node": args.reset_node, "active": args.reset_active, "source": args.reset_source}}
                if args.workload_periods else None)
    if args.tran or args.tran_periods or workload:
        result = measure_tran(project, args.block, extraction, testbench=testbench.resolve(),
                              temperature_c=args.temperature_c, periods=args.tran_periods,
                              workload=workload,
                              container=args.container, out_dir=args.out / "tran", name=args.name)
    else:
        result = measure(project, args.block, extraction, testbench=testbench.resolve(),
                         temperature_c=args.temperature_c, container=args.container,
                         out_dir=args.out / "op", name=args.name)
    print(json.dumps(result, indent=2))
    return {"PASS": 0, "FAIL": 1}.get(result["status"], 2)


if __name__ == "__main__":
    raise SystemExit(main())
