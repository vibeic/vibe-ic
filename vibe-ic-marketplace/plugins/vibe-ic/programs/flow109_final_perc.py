"""Native CVC electrical screen over the selected netlist and extracted SPICE."""
from __future__ import annotations

import vibeic_temp as _vtmp

import gzip
import json
from pathlib import Path
import re
import shlex
import subprocess
from time import mktime, strptime, time
from typing import Any, Dict, Optional
import zlib

import _path_layout as _pl
from _atomic_artefact import write_json
import librelane_contract

REQUIRED_MANUAL = {"Latch-up / well-tap (spacing + device-physics)"}

_CVC_COUNT_RE = re.compile(r"^CVC:\s+([^:]+):\s+(\d+)\s*$", re.M)
_CVC_ELECTRICAL_CATEGORIES = (
    "Fuse Problems", "Min Voltage Conflicts", "Max Voltage Conflicts", "Leaks",
    "LDD drain->source", "HI-Z Inputs", "Forward Bias Diodes", "NMOS Source vs Bulk",
    "NMOS Gate vs Source", "NMOS Possible Leaks", "PMOS Source vs Bulk", "PMOS Gate vs Source",
    "PMOS Possible Leaks", "Overvoltage-VBG", "Overvoltage-VBS", "Overvoltage-VDS",
    "Overvoltage-VGS", "Model errors", "Unexpected voltage",
)


def _cvc_positive_count(text, categories=_CVC_ELECTRICAL_CATEGORIES, *, electrical=True):
    """Preserve a native finding even if the report cannot establish a zero."""
    counts = {}
    for name, value in _CVC_COUNT_RE.findall(text):
        name = name.strip()
        counts[name] = max(counts.get(name, 0), int(value))
    total = counts.get("Total", 0) if electrical else 0
    return max(total, sum(counts.get(name, 0) for name in categories))


def _cvc_report_text(report):
    try:
        return report.read_text()
    except (OSError, UnicodeError):
        return ""


def _cvc_complete_summary(text, cvcrc, report, started):
    """Return the native count and archive fields only for the current complete run."""
    for name in ("CVC_TOP", "CVC_NETLIST", "CVC_MODEL_FILE", "CVC_POWER_FILE", "CVC_REPORT_FILE", "CVC_SOI"):
        setting = rf"^{name}[ \t]*=[ \t]*([^\n]+)$"
        expected = re.findall(setting, cvcrc, re.M)
        if len(expected) != 1:
            return None
        value = expected[0].strip().strip("'")
        if not value or re.findall(setting, text, re.M) != [f"'{value}'"]:
            return None
    categories = (*_CVC_ELECTRICAL_CATEGORIES, "Total")
    if value == "true":
        categories = tuple(name for name in categories if not name.endswith("Source vs Bulk"))
    elif value != "false":
        return None
    if text.count("CVC: Error Counts\n") != 1:
        return None
    lines = text.split("CVC: Error Counts\n", 1)[1].splitlines()[:len(categories)]
    strict = [re.fullmatch(r"CVC:[ \t]+([^:]+):[ \t]+([0-9]+)[ \t]*", line) for line in lines]
    if len(strict) != len(categories) or not all(strict):
        return None
    fields = [(field[1].strip(), int(field[2])) for field in strict]
    whole_report = [(name.strip(), int(count)) for name, count in _CVC_COUNT_RE.findall(text)
                    if name.strip() in (*_CVC_ELECTRICAL_CATEGORIES, "Total")]
    if (tuple(name for name, _ in fields) != categories or whole_report != fields
            or fields[-1][1] != sum(count for _, count in fields[:-1])):
        return None
    population = re.findall(r"^CVC: (\d+)\((\d+)\) instances, (\d+)\((\d+)\) nets, "
                            r"(\d+)\((\d+)\) devices\.$", text, re.M)
    if len(population) != 1 or not all(map(int, population[0])):
        return None
    starts, ends = (re.findall(rf"^CVC: {name}: ([^\n]+)$", text, re.M) for name in ("Start", "End"))
    if len(starts) != 1 or len(ends) != 1:
        return None
    start, end = (mktime(strptime(stamp, "%a %b %d %H:%M:%S %Y")) for stamp in (starts[0], ends[0]))
    if not (int(started) <= start <= end <= int(time())):
        return None
    context = re.escape(f"CVC: Error archive for {report} (process ")
    context += r"[1-9][0-9]*" + re.escape(f", start {starts[0]})")
    archive = re.findall(rf"^({context})\nCVC: Error archive gzip bytes: ([0-9]+)\n"
                         r"CVC: Error archive gzip CRC32: ([0-9]+)\n", text, re.M)
    if len(archive) != 1 or text.count("CVC: Error archive for ") != 1:
        return None
    if not text.index("CVC: Error Counts\n") < text.index(archive[0][0]) < text.index("CVC: End: "):
        return None
    return population[0], fields, starts[0], ends[0], archive[0]


def _cvc_zero_supported(report, disk, stdout, cvcrc, started):
    """Only a zero requires corroboration from every native output."""
    try:
        summary = _cvc_complete_summary(disk, cvcrc, report, started)
        if not summary or summary != _cvc_complete_summary(stdout, cvcrc, report, started):
            return False
        context, size, crc = summary[-1]
        compressed = Path(f"{report}.error.gz").read_bytes()
        if len(compressed) != int(size):
            return False
        detail = gzip.decompress(compressed)
        return (zlib.crc32(detail) == int(crc)
                and detail.startswith((context + "\n\n").encode())
                and detail.endswith(b"CVC: Error archive finished\n"))
    except (OSError, EOFError, OverflowError, ValueError, zlib.error):
        return False


def _parse_native_cvc_report(text: str) -> Dict[str, Any]:
    """Grade the completed report; cvc_rv's process status is not a verdict."""
    text = text or ""
    population = re.search(
        r"CVC:\s+(\d+)\(\d+\) instances,\s+(\d+)\(\d+\) nets,\s+"
        r"(\d+)\(\d+\) devices\.", text)
    counts = {name.strip(): int(value)
              for name, value in _CVC_COUNT_RE.findall(text)}
    parsed = {
        "completed": "CVC: End:" in text,
        "instances": int(population.group(1)) if population else None,
        "nets": int(population.group(2)) if population else None,
        "devices": int(population.group(3)) if population else None,
        "counts": counts,
    }
    if not parsed["completed"]:
        return {**parsed, "result": "INCOMPLETE",
                "note": "cvc_rv did not emit CVC: End; rc is not completion"}
    if not population or any(parsed[name] <= 0
                             for name in ("instances", "nets", "devices")):
        return {**parsed, "result": "INCOMPLETE",
                "note": "completed CVC report has no non-empty design population"}
    if counts.get("Total") is None:
        return {**parsed, "result": "INCOMPLETE",
                "note": "completed CVC report has no Total count"}
    total = counts["Total"]
    return {**parsed, "result": "PASS" if total == 0 else "FAIL",
            "note": f"native cvc_rv completed with {total} electrical error(s)"}


def _native_cvc_category(project: Path, top: str, pdk: Any,
                         image: Optional[str], *, extracted_netlist: Optional[Path] = None,
                         adopted_netlist: Optional[Path] = None, pdk_dir: Optional[str] = None,
                         library: Optional[str] = None, power_nets=None,
                         ground_nets=None) -> Dict[str, Any]:
    """Run the selected PDK CVC recipe and read its native error counts."""
    base = {"category": "Native CVC electrical rules", "status": "AUTOMATED",
            "tool": "cvc_rv + PDK-declared libs.tech/librelane/cvc"}
    if not image:
        return {**base, "result": "INCOMPLETE",
                "note": "selected native image absent"}
    pdk_dir = pdk_dir or getattr(pdk, "pdk_path", None)
    library = library or getattr(pdk, "std_cell_library", None)
    if power_nets is None or ground_nets is None:
        power_nets = getattr(pdk, "power_nets", [])
        ground_nets = getattr(pdk, "ground_nets", [])
    extracted_dir = _pl.extracted_dir(project)
    extracted = extracted_netlist or next((path for pattern in ("*.spice", "*.cir", "*.sp", "*_pex.v")
                      for path in sorted(extracted_dir.glob(pattern))
                      if path.is_file()), None)
    adopted = adopted_netlist or _pl.pnr_dir(project) / f"{top}_pnr.v"
    if (not pdk_dir or not library or extracted is None or not adopted.is_file()
            or len(power_nets) != 1 or len(ground_nets) != 1):
        return {**base, "result": "INCOMPLETE",
                "note": "PDK CVC recipe, final netlists, or unique supply pair absent"}
    cvc_dir = f"{pdk_dir}/libs.tech/librelane/cvc"
    cell_cdl = f"{pdk_dir}/libs.ref/{library}/cdl/{library}.cdl"
    out = _pl.reports_phase3_dir(project) / "cvc_native"
    out.mkdir(parents=True, exist_ok=True)
    report = out / "report.rpt"
    receipt_path = out / "result.json"
    programs = Path(__file__).resolve().parent
    shell = f"""set -eu
cvc={shlex.quote(cvc_dir)}
out={shlex.quote(str(out))}
test -r "$cvc/cvcrc" -a -r "$cvc/models" -a -r "$cvc/power.awk" -a -r "$cvc/cdl.awk"
test -r {shlex.quote(cell_cdl)}
awk -f "$cvc/cdl.awk" {shlex.quote(str(extracted))} > "$out/extracted-clean.cdl"
awk '1' "$out/extracted-clean.cdl" {shlex.quote(cell_cdl)} > "$out/design.cdl"
python3 {shlex.quote(str(programs / '_cvc_pdk.py'))} --pdk {shlex.quote(pdk_dir)} \\
  --cdl "$out/design.cdl" --models "$cvc/models"
awk -v vdd={shlex.quote(next(iter(power_nets)))} -v gnd={shlex.quote(next(iter(ground_nets)))} \\
  -f "$cvc/power.awk" {shlex.quote(str(adopted))} > "$out/top.power"
sed -e "s|\\$CVC_SCRIPTS_DIR/models|$out/models|" \\
    -e "s|\\$DESIGN_NAME|{shlex.quote(top)}|g" \\
    -e "s|\\$signoff_tmpfiles/{shlex.quote(top)}.cdl|$out/design.cdl|" \\
    -e "s|\\$signoff_tmpfiles/\\$CVC_TOP.power|$out/top.power|" \\
    -e "s|\\$signoff_reports/\\$CVC_TOP.rpt|$out/report.rpt|" \\
    "$cvc/cvcrc" > "$out/cvcrc"
cd "$out"
cvc_rv cvcrc > cvc.stdout 2> cvc.stderr
"""
    import _docker_memory as _dmem
    import librelane_contract as _ll
    network, command = _ll.native_tool_command(image, ["bash", "-lc", shell])
    argv = ["docker", "run", *_vtmp.docker_mounts(), *_dmem.docker_memory_flags(
            {"VIBEIC_DOCKER_MEMORY": "16g"}), "--rm", "--network", network,
            "--cpus", "4",
            "-v", f"{programs}:{programs}:ro",
            "-v", f"{Path(project).resolve()}:{Path(project).resolve()}",
            "-v", f"{Path(pdk_dir).resolve()}:{Path(pdk_dir).resolve()}:ro",
            image, "--skip", *command]
    # A fixed output name is part of the Step-28 contract, so invalidate both
    # prior authority files before this invocation.  cvc_rv can return without
    # touching its report; existence after launch must therefore mean THIS
    # launch wrote it, never that an older PASS survived.
    report.unlink(missing_ok=True)
    receipt_path.unlink(missing_ok=True)
    try:
        import _container_exec
        if _container_exec.no_container_route():
            proc = subprocess.run(['bash', '-lc', shell], capture_output=True, text=True)
            (out / 'docker.log').write_text(proc.stdout + proc.stderr)
        else:
            proc = _ll.run_container(argv, supervised=True, log=out / "docker.log")
    except Exception as exc:
        return {**base, "result": "INCOMPLETE",
                "note": f"native CVC launch failed: {exc}"}
    if proc.returncode != 0:
        return {**base, "result": "INCOMPLETE", "native_rc": proc.returncode,
                "note": "native CVC invocation failed; report is not evidence"}
    if not report.is_file():
        return {**base, "result": "INCOMPLETE", "native_rc": proc.returncode,
                "note": "cvc_rv wrote no report"}
    parsed = _parse_native_cvc_report(report.read_text(errors="replace"))
    result = {**base, **parsed, "native_rc": proc.returncode,
              "evidence": str(report)}
    write_json(receipt_path, result)
    return result


def execute(project, context):
    project = Path(project).resolve()
    state = context.get("state") or {}
    config = context.get("config") or {}
    netlist = state.get("nl") or context.get("netlist")
    extracted = state.get("spice") or context.get("extracted_netlist")
    pdk, library = config.get("PDK"), config.get("STD_CELL_LIBRARY")
    root = config.get("PDK_ROOT")
    top = config.get("DESIGN_NAME") or context.get("top")
    if not all((netlist, extracted, pdk, library, root, top)):
        return {"component_status": "NOT_MEASURED", "native_started": False,
                "reason": "Native netlist, extracted SPICE, top or PDK configuration is absent.",
                "manual_review_pending": sorted(REQUIRED_MANUAL)}
    image = context.get("image") or librelane_contract.resolve_image(project)
    native = _native_cvc_category(project, top, None, image,
        adopted_netlist=Path(netlist), extracted_netlist=Path(extracted),
        pdk_dir=str(Path(root) / pdk), library=library,
        power_nets=config.get("VDD_NETS", []), ground_nets=config.get("GND_NETS", []))
    status = native["result"] if native["result"] in {"PASS", "FAIL"} else "NOT_MEASURED"
    report = {"component_status": status, "native_cvc": native,
              "manual_review_pending": sorted(REQUIRED_MANUAL),
              "scope": "CVC electrical rules only. Step 90 VibeIC.EsdTopology measures IO-library pad/supply topology and VibeIC.LatchupRules measures PDK layout rules. ESD stress, physical supply-pad presence/count, bondability, current capacity and substrate/latch-up device physics remain unmeasured."}
    write_json(project / "reports/native_tools/final_perc.json", report)
    return report
