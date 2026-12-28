#!/usr/bin/env python3
"""sim_activity_dump.py — a DUT-scoped VCD for vector power, with its scope.

Step 4 simulates the design; Step 33 wants the switching activity of that
simulation. OpenSTA's `read_vcd` needs to be told WHICH VCD scope is the linked
top: MEASURED in the released image (OpenSTA 3.1.0) on a routed netlist with a
testbench VCD, `read_vcd tb.vcd` prints `Annotated 0 pin activities.`,
`read_vcd -scope <tb>/<wrong>` prints the same, and `read_vcd -scope <tb>/<dut>`
annotates the DUT's pins. The deprecated `read_power_activities -vcd` that the
power deck used raises `default is not a mode object` and annotates nothing at
all. So the scope is part of the artefact, not a guess made later: this program
writes the VCD and a manifest naming the scope it verified in the VCD header.

It adds a dump module as a second simulation top (`$dumpvars(0, <tb>.<inst>)`),
so the testbench source is never edited. The dump file is named relative to
the run directory, so the same deck works when the simulator runs in a
container that mounts the tree elsewhere. The testbench is the first one that
instantiates the design top; its instance name comes from the testbench text.

Manifest `activity.json`: vcd, scope (`<tb_top>/<inst>`), dut_module, tb,
vcd_sha256, scope_verified. Exit 0 written; 1 simulated but the VCD is empty or
does not carry the scope; 2 nothing to dump (no testbench instantiates the top).
chip-AGNOSTIC: module/instance names come from the design's own sources.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path
from uuid import uuid4
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _atomic_artefact import write_json  # noqa: E402
from ate_pattern_gen import sha256_file  # noqa: E402

MANIFEST = "activity.json"
DUMP_TOP = "vibeic_vcd_dump"
_MODULE = re.compile(r"^\s*module\s+([A-Za-z_][A-Za-z0-9_$]*)", re.M)
_COMMENTS = re.compile(r"//[^\n]*|/\*.*?\*/", re.S)


def dut_instance(tb_text: str, dut_module: str) -> Optional[Tuple[str, str]]:
    """(tb_top, instance) when the testbench's first module instantiates the DUT."""
    text = _COMMENTS.sub("", tb_text)
    top = _MODULE.search(text)
    if not top:
        return None
    inst = re.search(r"\b" + re.escape(dut_module)
                     + r"\s*(?:#\s*\((?:[^()]|\([^()]*\))*\)\s*)?"
                     r"([A-Za-z_][A-Za-z0-9_$]*)\s*\(", text[top.end():])
    return (top.group(1), inst.group(1)) if inst else None


def parameter_instances(text, module):
    from _hdl_code_text import strip_hdl_comments_and_strings
    from _specrtl_common import _skip_balanced_parens

    code = strip_hdl_comments_and_strings(text)
    found = []
    for match in re.finditer(r"\b" + re.escape(module) + r"\s*(#\s*\()", code):
        end = _skip_balanced_parens(code, match.end() - 1)
        instance = re.match(r"\s*([A-Za-z_][\w$]*)\s*\(", code[end:]) if end else None
        if instance:
            found.append((instance[1], match.start(1), end))
    return found


def _package_types(tree):
    # A Slang type reference includes an address local to this elaboration.
    # Resolve it in its own tree before comparing the two parameter lists.
    return {f"{item['addr']} {package['name']}::{item['name']}": item
            for unit in tree.get("members", []) if unit.get("kind") == "CompilationUnit"
            for package in unit.get("members", []) if package.get("kind") == "Package"
            for item in package.get("members", []) if item.get("kind") in ("TypeAlias", "EnumType")
            and item.get("addr") and item.get("name")}


def _parameter_type(dtype, types):
    if not isinstance(dtype, str) or not re.fullmatch(r"[0-9]+ [A-Za-z_][\w$]*::[A-Za-z_][\w$]*", dtype):
        return dtype
    item = types.get(dtype)
    if item is None:
        raise ValueError("Unresolved native package parameter type.")
    name = dtype.split(" ", 1)[1]
    if item["kind"] == "TypeAlias":
        return name, _parameter_type(item["target"], types)
    values = tuple((field["name"], field["value"]) for field in item["members"])
    return name, _parameter_type(item["baseType"], types), values


def _parameter_members(body, types):
    members = {}
    for member in body.get("members", []):
        if member.get("isLocal"):
            continue
        if member.get("kind") == "TypeParameter":
            raise ValueError("Native scalar parameter values are unavailable for a type parameter.")
        if member.get("kind") == "Parameter":
            members[member["name"]] = (_parameter_type(member["type"], types), member["value"])
    return members


def _parameter_root(files, top, parameters, arguments, directory, commands):
    directory.mkdir(parents=True, exist_ok=True)
    args = ["--top", top, "--dump-ast", "--ast-compilation-only", *arguments,
            *["-G" + name + "=" + value for name, value in parameters.items()], *map(str, files)]
    (directory / "arguments.f").write_text("\n".join(json.dumps(value) for value in args) + "\n")
    process = commands.run(["yosys", "-Q", "-T", "-p", "read_slang -f arguments.f"], cwd=directory)
    if process is None or process.returncode:
        raise ValueError("Native parameter elaboration did not complete; see the native command log.")
    start = re.search(r"(?m)^\{", process.stdout)
    tree = json.JSONDecoder().raw_decode(process.stdout[start.start():])[0] if start else {}
    (directory / "hierarchy.json").write_text(json.dumps(tree, indent=2) + "\n")
    roots = [node["body"] for node in tree.get("members", [])
             if node.get("kind") == "Instance" and node.get("body", {}).get("name") == top]
    if len(roots) != 1:
        raise ValueError("Native parameter elaboration left no unique selected root.")
    return roots[0], _package_types(tree)


def gate_parameters(project, top, config, directory, commands):
    """Read the realized DUT parameters in the native producer's context."""
    from flow_config import design_parameters, resolve_rtl_inputs

    project = Path(project)
    files = [Path(path) if Path(path).is_absolute() else project / path
             for path in config.get("VERILOG_FILES") or []]
    if not files:
        files = resolve_rtl_inputs(project).files
    parameters = design_parameters(project, config)
    includes = list(dict.fromkeys([*[Path(path) if Path(path).is_absolute() else project / path
                                    for path in config.get("VERILOG_INCLUDE_DIRS") or []],
                                   *(path.parent for path in files)]))
    defines = [*(config.get("VERILOG_DEFINES") or []), "__librelane__", "__pnr__"]
    if not config.get("USE_SLANG"):
        defines.append("YOSYS")
    for key, prefix in (("PDK", "PDK_"), ("STD_CELL_LIBRARY", "SCL_")):
        if config.get(key):
            defines.append(prefix + str(config[key]).replace("-", "_"))
    if config.get("VERILOG_POWER_DEFINE"):
        defines.append(config["VERILOG_POWER_DEFINE"])
    arguments = [*(config.get("SLANG_ARGUMENTS") or []),
                 *([] if config.get("USE_SLANG") else ["--single-unit"]),
                 *["-D" + value for value in defines], *["-I" + str(path) for path in includes]]
    body, types = _parameter_root(files, top, parameters, arguments, directory, commands)
    return {"project": project, "top": top, "files": files, "includes": includes, "selected": parameters,
            "realized": _parameter_members(body, types)}


def prepare_gate_testbench(bench, binding, directory, commands, simulator, flags=()):
    """Remove only parameter syntax already realized by the fixed gate model."""
    from flow_native_adapters import simulation_sources

    text = bench.read_text()
    spans = parameter_instances(text, binding["top"])
    if not spans:
        return text, {}
    root = _MODULE.search(_COMMENTS.sub("", text))
    if root is None:
        raise ValueError("The parameterized gate case has no testbench root.")
    directory.mkdir(parents=True, exist_ok=True)
    files, includes = simulation_sources(binding["project"], binding["files"], binding["top"], [bench])
    prepared = directory / "preprocessed.sv"
    include_flags = ["-I" + str(path) for path in dict.fromkeys([*binding["includes"], *includes])]
    argv = (["iverilog", *flags, "-E", "-o", prepared] if simulator == "iverilog"
            else ["verilator", "-E", *flags])
    process = commands.run([*argv, *include_flags, *files, bench], cwd=directory)
    if process is None or process.returncode:
        raise ValueError("Native testbench preprocessing did not complete; see the native command log.")
    if simulator == "verilator":
        prepared.write_text(process.stdout)
    arguments = ["--single-unit", "--no-synthesis-define", "--no-default-translate-off-format"]
    body, types = _parameter_root([prepared], root[1], binding["selected"], arguments,
                                  directory / "root_parameters", commands)
    names = {member["name"] for member in body.get("members", [])
             if member.get("kind") == "Parameter" and not member.get("isLocal")}
    retained = {name: value for name, value in binding["selected"].items() if name in names}
    if retained != binding["selected"]:
        body, types = _parameter_root([prepared], root[1], retained, arguments,
                                      directory / "selected_parameters", commands)
    instances = []
    def walk(node):
        if isinstance(node, dict):
            if node.get("kind") == "Instance" and node.get("body", {}).get("name") == binding["top"]:
                instances.append((node["name"], _parameter_members(node["body"], types)))
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)
    walk(body)
    aliases = {name for name, _ in instances}
    if (not aliases or any(values != binding["realized"] for _, values in instances)
            or any(sum(name == alias for name, _, _ in spans) != 1 for alias in aliases)):
        raise ValueError("The HDL case's native DUT binding differs from the fixed gate configuration.")
    for alias, start, end in sorted(spans, key=lambda span: span[1], reverse=True):
        if alias in aliases:
            text = text[:start] + "".join("\n" if char == "\n" else " " for char in text[start:end]) + text[end:]
    return text, retained


def module_ports(path: Path, module: str) -> List[Dict[str, Any]]:
    """Read a simple adopted-netlist top interface without changing its bytes."""
    text = _COMMENTS.sub("", Path(path).read_text(errors="replace"))
    found = re.search(r"\bmodule\s+" + re.escape(module)
                      + r"\s*\((.*?)\)\s*;(.*?)\bendmodule\b", text, re.S)
    if not found:
        raise ValueError(f"module {module} not found in {path}")
    ordered = [name.strip() for name in found.group(1).split(",") if name.strip()]
    declared: Dict[str, Dict[str, Any]] = {}
    for match in re.finditer(
            r"(?m)(?:^|(?<=;))\s*(input|output|inout)\s+"
            r"(?:(?:wire|reg|logic)\s+)?(?:signed\s+)?(\[[^\]]+\]\s*)?([^;]+);",
            found.group(2)):
        direction, packed, names = match.groups()
        width = 1
        if packed:
            bounds = re.fullmatch(r"\[\s*(-?\d+)\s*:\s*(-?\d+)\s*\]\s*", packed)
            if not bounds:
                raise ValueError(f"nonconstant port width in {module}: {packed}")
            width = abs(int(bounds[1]) - int(bounds[2])) + 1
        for name in names.split(","):
            name = name.strip()
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]*", name):
                raise ValueError(f"unsupported port declaration in {module}: {name}")
            declared[name] = {"name": name, "direction": direction,
                              "width": width, "packed": packed.strip() if packed else ""}
    if not ordered or set(ordered) != set(declared):
        raise ValueError(f"incomplete port declarations for {module}")
    return [declared[name] for name in ordered]


def _logical_wrapper(path: Path, logical: str, adopted: str,
                     ports: Sequence[Dict[str, Any]]) -> None:
    lines = [f"module {logical} ({', '.join(p['name'] for p in ports)});"]
    for port in ports:
        packed = (port["packed"] + " ") if port["packed"] else ""
        lines.append(f"  {port['direction']} {packed}{port['name']};")
    links = ", ".join(f".{p['name']}({p['name']})" for p in ports)
    lines += [f"  {adopted} vibeic_adopted ({links});", "endmodule"]
    path.write_text("\n".join(lines) + "\n")


def _settled_testbench(source: Path, destination: Path, clock: str,
                       sample_offset_ns: float) -> Dict[str, Any]:
    """Stage a generated oracle with its sample point moved to SDC authority."""
    text = source.read_text()
    if 'VIBEIC_TB_ORACLE: GENERATED' not in text:
        raise ValueError('GLS sample adjustment requires a generated oracle')
    pattern = re.compile(r'(@\(posedge\s+' + re.escape(clock)
                         + r'\)\s*;\s*)#([0-9]+(?:\.[0-9]+)?)\s*;')
    offsets = [float(match[2]) for match in pattern.finditer(text)]
    if not offsets or len(set(offsets)) != 1:
        raise ValueError('generated oracle has no unique positive-edge sample offset')
    if sample_offset_ns <= offsets[0]:
        raise ValueError('GLS sample authority must follow the original oracle sample')
    value = format(sample_offset_ns, '.12g')
    staged, count = pattern.subn(lambda match: match[1] + '#' + value + ';', text)
    destination.write_text(staged)
    return {'original': str(source), 'staged': str(destination), 'clock': clock,
            'original_sample_offset_ns': offsets[0],
            'gls_sample_offset_ns': sample_offset_ns, 'adjusted_sites': count,
            'original_sha256': hashlib.sha256(text.encode()).hexdigest(),
            'staged_sha256': hashlib.sha256(staged.encode()).hexdigest()}


def vcd_scopes(vcd: Path) -> List[str]:
    """Every `a/b/c` scope path declared in the VCD header."""
    stack: List[str] = []
    found: List[str] = []
    opener = gzip.open if vcd.suffix == ".gz" else open
    with opener(vcd, "rt", errors="replace") as fh:
        for line in fh:
            if line.startswith("$enddefinitions"):
                break
            words = line.split()
            if len(words) >= 3 and words[0] == "$scope":
                stack.append(words[2])
                found.append("/".join(stack))
            elif words[:1] == ["$upscope"] and stack:
                stack.pop()
    return found


def _local(argv: Sequence[str], cwd: str) -> Tuple[int, str, str]:
    r = subprocess.run(list(argv), cwd=cwd, capture_output=True, text=True)
    return r.returncode, r.stdout, r.stderr


def new_comparison_report(directory: Path) -> Path:
    return directory.resolve() / f"comparisons-{uuid4().hex}.json"


def comparison_record(path: Path) -> Dict[str, Any]:
    result = {"completed_checks": None, "check_count_source": None}
    if path.is_file():
        result["comparison_report"] = str(path)
        try:
            with path.open("rb") as stream:
                data = stream.read(4097)
            record = json.loads(data) if len(data) <= 4096 else None
            count = record.get("completed_checks") if isinstance(record, dict) else None
            if type(count) is int and count >= 0:
                result.update(completed_checks=count, check_count_source="self-reported by the bench")
        except (OSError, ValueError):
            pass
    return result


def completion_record(transcript, junit=None):
    """Record the simulator's own endpoint, independently of the dump's EOF."""
    from decimal import Decimal, InvalidOperation
    import xml.etree.ElementTree as ET
    ended = re.findall(r'^VIBEIC_ACTIVITY_END_S=(\S+)$', transcript, re.M)
    source = 'iverilog_final_realtime'
    try:
        if junit is not None and Path(junit).is_file():
            tests = list(ET.parse(junit).iter('testcase'))
            if not ended:
                stops = []
                for test in tests:
                    properties = {p.get('name'):p.get('value') for p in test.findall('properties/property')}
                    if properties.get('sim_time_unit') != 'ns' or 'sim_time_stop' not in properties:
                        stops = []
                        break
                    stop = Decimal(properties['sim_time_stop']) * Decimal('1e-9')
                    if not stop.is_finite():
                        raise ValueError('non-finite simulator endpoint')
                    stops.append(stop)
                ended = [str(max(stops))] if stops else []
                source = 'cocotb_junit_sim_time_stop'
        stop = Decimal(ended[0]) if len(ended) == 1 else None
    except (InvalidOperation, ET.ParseError, OSError, ValueError, TypeError):
        stop = None
    return {'simulation_end_s': str(stop) if stop is not None and stop.is_finite() and stop > 0 else None,
            'simulation_end_source': source,
            'dump_limit_exceeded': 'Dump file limit' in transcript}


def instrument_checks(text, report_name):
    from _hdl_code_text import strip_hdl_comments_and_strings
    from _specrtl_common import _skip_balanced_parens
    from handshake_livelock_result_stability_check import _consume_stmt

    code = strip_hdl_comments_and_strings(text)
    observer = 'vibeic_activity_check'
    while re.search(r'\b' + observer + r'\b', code):
        observer += '_'
    module = _MODULE.search(code)
    module_end = re.search(r'\bendmodule\b', code[module.end():]) if module else None
    guards, sites, edits = [], [], []
    for match in re.finditer(r'\b(if|assert)\s*\(', code):
        if not module_end or not module.end() <= match.start() < module.end() + module_end.start():
            continue
        opening = match.end() - 1
        end = _skip_balanced_parens(code, opening)
        if end is None:
            continue
        body_end = _consume_stmt(code, end)
        if match[1] == 'if' and re.search(r'\b(?:if\s*\(|initial\b|always\b)', code[end:body_end]):
            continue
        branch = re.match(r'\s*else\b', code[body_end:])
        if match[1] == 'if' and branch:
            else_end = _consume_stmt(code, body_end + branch.end())
            if not re.search(r'\b(?:if\s*\(|initial\b|always\b)', code[body_end:else_end]):
                body_end = else_end  # A verdict printed on the else branch belongs to this guard.
        body = text[end:body_end]
        failure = match[1] == 'assert' or bool(re.search(
            r'\$(?:fatal|error)\b|\$(?:display|write)\s*\(\s*"[^"\n]*\bFAIL\b', body, re.I))
        increments = {m[1] for m in re.finditer(
            r"\b([A-Za-z_]\w*)\s*(?:\+\+|\+=\s*1\b|=\s*\1\s*\+\s*1\b)", code[end:body_end])}
        summary = re.fullmatch(
            r"!?\s*([A-Za-z_]\w*)\s*(?:(?:[!=]==?|[<>]=?)\s*(?:\d+|\d*'[sS]?[bBdDhHoO][0-9a-fA-F_]+))?",
            code[opening + 1:end - 1].strip().strip('()').strip())
        guards.append((match, opening, end, failure, increments,
                       summary[1] if summary else None))
    incremented = {name for _, _, _, _, names, _ in guards for name in names}
    failure_counters = {name for _, _, _, failure, names, _ in guards if failure for name in names}
    failure_counters.update(name for _, _, _, failure, _, name in guards
                            if failure and name in incremented)
    for match, opening, end, failure, increments, summary in guards:
        if not failure and not increments & failure_counters:
            continue
        if summary in failure_counters:
            continue  # A count summary is not another completed comparison.
        sites.append({'line': text.count('\n', 0, match.start()) + 1, 'kind': match[1]})
        edits.append((opening + 1, end - 1))
    for a, b in reversed(edits):
        text = text[:a] + observer + '(!(!(' + text[a:b] + ')))' + text[b:]
    if sites:
        endmodule = re.search(r'\bendmodule\b', strip_hdl_comments_and_strings(text))
        counter = observer + '_count'
        monitor = (f'\ninteger {counter}=0;\n'
                   f'function automatic {observer}(input value);\n'
                   f'begin {counter}={counter}+1; {observer}=value; end\nendfunction\n'
                   f'final begin\n'
                   f'  integer report_fd;\n'
                   f'  report_fd = $fopen("{report_name}", "w");\n'
                   f'  if (report_fd != 0) begin\n'
                   f'    $fdisplay(report_fd, "{{\\"completed_checks\\":%0d}}", {counter});\n'
                   f'    $fclose(report_fd);\n'
                   f'  end\nend\n')
        text = text[:endmodule.start()] + monitor + text[endmodule.start():]
    return text, sites


def dump(rtl: Sequence[str], tbs: Sequence[str], dut_module: str,
         out_dir: Path,
         exec_fn: Optional[Callable[[Sequence[str], str],
                                    Tuple[int, str, str]]] = None,
         *, testbench_dut_module: Optional[str] = None,
         sample_clock: Optional[str] = None,
         sample_offset_ns: Optional[float] = None,
         testbench_parameters: Optional[Dict[str, str]] = None,
         observe_checks: bool = False
         ) -> Dict[str, Any]:
    """Simulate the first testbench that instantiates `dut_module`, dumping it."""
    exec_fn = exec_fn or _local
    out_dir.mkdir(parents=True, exist_ok=True)
    chosen = None
    logical_module = testbench_dut_module or dut_module
    for tb in tbs:
        try:
            found = dut_instance(Path(tb).read_text(errors="replace"), logical_module)
        except OSError:
            continue
        if found:
            chosen = (Path(tb), *found)
            break
    if chosen is None:
        return {"status": "NOT_APPLICABLE",
                "reason": f"no testbench instantiates {logical_module}"}
    tb, tb_top, inst = chosen
    driver_adjustment = None
    if sample_clock is not None or sample_offset_ns is not None:
        if sample_clock is None or sample_offset_ns is None:
            raise ValueError('sample clock and offset must be supplied together')
        staged = out_dir / f"{tb.stem}.gls-driver.v"
        driver_adjustment = _settled_testbench(
            tb, staged, sample_clock, float(sample_offset_ns))
        tb = staged
    bench_directory = tb.parent
    check_sites = []
    if observe_checks:
        comparison_report = new_comparison_report(out_dir)
        text, check_sites = instrument_checks(tb.read_text(), comparison_report.name)
        observed = out_dir / f"{tb.stem}.checks.v"
        observed.write_text(text)
        tb = observed
    vcd = out_dir / f"{tb.stem}.vcd"
    vcd.unlink(missing_ok=True)
    dumper = out_dir / f"{DUMP_TOP}.v"
    simulation_rtl = list(map(str, rtl))
    mapping = None
    dump_scope = f"{tb_top}.{inst}"
    if logical_module != dut_module:
        ports = module_ports(Path(rtl[0]), dut_module)
        wrapper = out_dir / "vibeic_logical_to_adopted.v"
        _logical_wrapper(wrapper, logical_module, dut_module, ports)
        simulation_rtl.append(str(wrapper))
        dump_scope += ".vibeic_adopted"
        mapping = {"logical_module": logical_module, "adopted_module": dut_module,
                   "wrapper": str(wrapper), "ports": ports}
    end_observer = ('  final $display("VIBEIC_ACTIVITY_END_S=%.17g", $realtime);\n'
                    if observe_checks else "")
    dumper.write_text(('`timescale 1s/1s\n' if observe_checks else "") + f"module {DUMP_TOP};\n  initial begin\n"
                      f"    $dumpfile(\"{vcd.name}\");\n"
                      f"    $dumpvars(0, {dump_scope});\n  end\n{end_observer}endmodule\n")
    vvp = out_dir / f"{tb.stem}.vvp"
    dirs: List[str] = []
    for d in [bench_directory, tb.parent] + [Path(f).parent for f in rtl]:
        if str(d) not in dirs:
            dirs.append(str(d))
    from flow_config import parameter_args
    rc, out, err = exec_fn(["iverilog", "-g2012", "-o", str(vvp),
                            "-s", tb_top, "-s", DUMP_TOP,
                            *parameter_args(testbench_parameters or {}, "iverilog", tb_top),
                            *[f"-I{d}" for d in dirs],
                            str(tb), *simulation_rtl, str(dumper)],
                           str(out_dir))
    if rc != 0:
        return {"status": "FAIL", "reason": f"iverilog rc={rc}: {err[-400:]}"}
    rc, out, err = exec_fn(["vvp", "-n", str(vvp)], str(out_dir))
    scope = dump_scope.replace(".", "/")
    if not vcd.is_file() or vcd.stat().st_size == 0:
        return {"status": "FAIL", "reason": f"vvp rc={rc} wrote no VCD at {vcd}"}
    verified = scope in vcd_scopes(vcd)
    manifest = {"status": "PASS" if verified else "FAIL",
                "vcd": str(vcd), "scope": scope, "dut_module": dut_module,
                "tb": str(tb), "vvp_rc": rc, "scope_verified": verified,
                "vcd_sha256": sha256_file(vcd)}
    if observe_checks:
        ended = re.findall(r"^VIBEIC_ACTIVITY_END_S=(\S+)$", out, re.M)
        manifest.update(simulation_end_s=ended[0] if len(ended) == 1 else None,
                        simulation_end_source="iverilog_final_realtime")
        if "Dump file limit" in out + err:
            manifest["dump_limit_exceeded"] = True
        manifest.update(comparison_record(comparison_report), check_sites=check_sites)
        manifest["observed_check_conditions"] = manifest["completed_checks"]
    if mapping:
        manifest["logical_to_adopted_mapping"] = mapping
    if driver_adjustment:
        manifest["driver_adjustment"] = driver_adjustment
    if not verified:
        manifest["reason"] = f"the VCD header declares no scope {scope}"
    write_json(out_dir / MANIFEST, manifest)
    return manifest


def main(argv: Optional[list] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--rtl", nargs="+", required=True)
    ap.add_argument("--tb", nargs="+", required=True)
    ap.add_argument("--top", required=True, help="design top module")
    ap.add_argument("--out-dir", required=True, type=Path)
    args = ap.parse_args(argv)
    result = dump(args.rtl, args.tb, args.top, args.out_dir)
    print(f"[sim_activity_dump] {result['status']}: "
          + str(result.get("reason") or result.get("scope")))
    return {"PASS": 0, "NOT_APPLICABLE": 2}.get(result["status"], 1)


if __name__ == "__main__":
    sys.exit(main())
