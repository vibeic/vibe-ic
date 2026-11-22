#!/usr/bin/env python3
"""Measured current in every extracted wire segment of an analog block.

`extract` runs Magic's `extresist segments` on the block's A5 layout: the
unsimplified resistance network and, from the same run, `<cell>.res.geom.jsonl`
with every resistor segment's layer, exact width/length (or via cut array) and
the node names ext2spice writes. `measure` runs ngspice OP on the caller's deck
with its A3 DUT include replaced by that network; each segment's current is the
native (Va-Vb)/R of its own SPICE resistor.

The outputs are one `analog_native_em` case (receipt, geometry, spice,
extraction_receipt) in the shape `grade_case` reads. No limit is read or
written here; grading belongs to the consumer. Tools run under the shared
progress-stall supervisor, with no wall-clock bound.
"""
from __future__ import annotations

import argparse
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
                          + "quit -noprompt\n")
        record.update(magic_rc=rcfile, magic_tech=f"{Path(rcfile).parent}/{tech}.tech",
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


def op_deck(project: Path, block: str, testbench: Path, post: Path,
            temperature_c: float) -> str:
    """The caller's deck, its one A3 DUT include replaced by `post`."""
    source = (Path(project) / "phase3" / "analog" / block / f"{block}.sp").resolve()
    include = re.compile(r'''(?i)^\s*\.(?:include|inc)\s+"([^"]+)"''')
    body, replaced, control = [], 0, False
    text = measured.contextual_template(Path(testbench).read_text(), Path(testbench).parent)
    for line in wrapper.logical_lines(text):
        stripped = line.strip()
        if re.match(r"(?i)^\.control\b", stripped):
            control = True
        if control:
            control = not re.match(r"(?i)^\.endc\b", stripped)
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
    precision, _ = a8._native_op_precision(body)
    solver, _ = a8._native_op_solver(body)
    return "\n".join([*body, *precision, *solver, f".temp {temperature_c:.17g}",
                      ".save all", ".op", ".end", ""])


def measure(project: Path, block: str, extraction: dict, *, testbench: Path,
            temperature_c: float, container: str, out_dir: Path,
            conditions: dict | None = None, ngspice_bin: str | None = None,
            name: str | None = None) -> dict:
    """Native OP on the extracted network; one current per resistor segment."""
    project, work = Path(project).resolve(), Path(out_dir).resolve()
    work.mkdir(parents=True, exist_ok=False)
    bdir = project / "phase3" / "analog" / block
    analysis = {"kind": "OP", "temperature_c": float(temperature_c)}
    record = {"status": "NOT_MEASURED", "analysis": analysis,
              "source_binding": {"source_testbench": str(testbench),
                                 "conditions": {**(conditions or {}),
                                                "temperature_c": analysis["temperature_c"]}},
              "scope": "native OP of the supplied deck on the unsimplified extracted network"}
    try:
        if extraction.get("status") != "PASS":
            raise ValueError("extraction did not pass: " + str(extraction.get("detail")))
        raw, geometry = Path(extraction["spice"]), Path(extraction["geometry"])
        source = bdir / f"{block}.sp"
        ports = wrapper.native_ports(source.read_text(), block)
        text, interface = wrapper.build_wrapper(raw.read_text(), extraction["native_subckt"], ports)
        interface_sp, post, deck = work / "interface.sp", work / "post.sp", work / "op.sp"
        interface_sp.write_text(text)
        post.write_text("\n".join([
            *a7.model_binding_lines(source.read_text(), bdir, work),
            f'.include "{raw}"', f'.include "{interface_sp}"',
            f".subckt {block} {' '.join(ports)}",
            f"Xrcx {' '.join(ports)} {interface['wrapper_subckt']}", f".ends {block}", ""]))
        deck.write_text(op_deck(project, block, Path(testbench), post, analysis["temperature_c"]))
        inputs = [source, raw, geometry, Path(testbench), interface_sp, post, deck]
        views = {str(p): {"path": str(p)} for p in inputs}
        views.update({v["path"]: v for v in measured.consumed_input_views(project, deck).values()})
        record.update(interface=interface, deck=str(deck), inputs_before=views)
        binary, why = a8._selected_native_binary(container, ngspice_bin)
        if binary is None:
            raise ValueError(why)
        startup = {}
        if container in ("", "host"):
            from analog_native_flow import _local_ngspice_startup
            startup, _ = _local_ngspice_startup(project, bdir, os.environ.get("VIBEIC_EDA_IMAGE"))
        env = " ".join(f"{k}={shlex.quote(str(v))}" for k, v in startup.items())
        log, capture = work / "native.log", work / "op.raw"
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
                          detail="native operating point failed; see native.log")
        elif rc != 0 or not capture.is_file():
            record["detail"] = f"ngspice rc={rc} wrote no operating point; see native.log"
        else:
            header, *rows = [json.loads(line) for line in geometry.read_text().splitlines()]
            resistors = em.bind_native_resistors(header, rows, raw.read_text())
            resolve, _ = em._vector_resolver(project, block, record, raw)
            values = em.read_op_capture(capture)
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
    record["outputs"] = _outputs(work)
    _write(work / "command.json", record)
    case = {"receipt": str(work / "command.json"), "geometry": extraction.get("geometry"),
            "spice": extraction.get("spice"), "extraction_receipt": extraction.get("receipt")}
    if name:
        case["name"] = name
    return {"status": record["status"], "detail": record.get("detail"), "case": case,
            "magic_tech": extraction.get("magic_tech")}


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
    args = ap.parse_args(argv)
    project = args.project.resolve()
    testbench = args.testbench or project / "phase3/analog" / args.block / f"tb_{args.block}.sp"
    extraction = extract(project, args.block, container=args.container,
                         pdk_root=args.pdk_root, out_dir=args.out / "extract")
    result = measure(project, args.block, extraction, testbench=testbench.resolve(),
                     temperature_c=args.temperature_c, container=args.container,
                     out_dir=args.out / "op", name=args.name)
    print(json.dumps(result, indent=2))
    return {"PASS": 0, "FAIL": 1}.get(result["status"], 2)


if __name__ == "__main__":
    raise SystemExit(main())
