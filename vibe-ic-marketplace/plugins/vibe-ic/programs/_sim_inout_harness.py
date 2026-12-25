"""Simulation-only external tri-net wrapper for an explicitly opted-in model.

Native elaboration, never textual guessing, supplies the original top's
concrete ports. The original RTL and resolved parameters are retained. This
wrapper isn't RTL delivered to synthesis, and it is never a coverage source
in the silicon denominator. Unsupported interface shapes fail closed.
"""
from __future__ import annotations

import ast
import json
import re
import shutil
import xml.etree.ElementTree as ET
from pathlib import Path

MARKER = "VIBEIC_INOUT_HARNESS"
TOP = "vibeic_sim_inout_harness"
SOURCE = "sim_external_inout.sv"
SUPPORT = "_inout_observation.py"
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*\Z")
# The first implementation admits concrete integral HDL parameters only;
# ambiguous expressions/types are not silently rebound to default values.
_PARAM = re.compile(r"(?:[+-]?[0-9][0-9_]*|[0-9][0-9_]*'[sS]?[bBoOdDhH][0-9a-fA-F_]+|'[01])\Z")


def opted_in(text: str) -> bool:
    if MARKER not in text:
        return False
    try:
        tree = ast.parse(text)
    except SyntaxError as exc:
        raise ValueError(f"Invalid {MARKER} reference source: {exc}") from exc
    found = []
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
                isinstance(target, ast.Name) and target.id == MARKER for target in node.targets):
            found.append(node)
    if not found:
        return False
    if (len(found) != 1 or len(found[0].targets) != 1
            or not isinstance(found[0].value, ast.Constant) or found[0].value.value is not True):
        raise ValueError(f"{MARKER} must be a single literal True assignment")
    return True


def requested(tb: Path) -> bool:
    return opted_in(tb.read_text())


def _name(value):
    if not isinstance(value, str) or not _IDENT.fullmatch(value):
        raise ValueError(f"Unsupported inout harness identifier: {value!r}")
    return value


def verilator_identifier(name: str) -> str:
    """Native identifier encoding for admitted ASCII simple HDL names.

    Verilator AstNode::encodeName (pinned 5.055 5d8148f3f165, V3Ast.cpp)
    escapes the second of two consecutive underscores as __05F. Other
    non-alphanumerics use __0hh. Long-name hashing is not guessed.
    """
    _name(name)
    result = []
    i = 0
    while i < len(name):
        char = name[i]
        if (char.isalpha() if i == 0 else char.isalnum()):
            result.append(char)
        elif char == "_":
            result.append(char)
            if i + 1 < len(name) and name[i + 1] == "_":
                result.append("__05F")
                i += 1
        else:
            result.append(f"__0{ord(char):02x}")
        i += 1
    return "".join(result)


def native_aliases(names) -> dict[str, str]:
    """Bind only exact expected raw/encoded identifiers; ambiguity refuses."""
    aliases = {}
    for name in names:
        for alias in {_name(name), verilator_identifier(name)}:
            if alias in aliases and aliases[alias] != name:
                raise ValueError(f"Ambiguous native identifier alias: {alias}")
            aliases[alias] = name
    return aliases


def render(report: dict, top: str, parameters: dict) -> str:
    """Emit a pass-through wrapper and *external* conditional-Z drivers."""
    _name(top)
    if top == TOP or TOP in report.get("modules", {}):
        raise ValueError("Simulation harness top collides with an original module")
    ports = report["modules"][top]["ports"]
    if not isinstance(ports, dict) or not ports:
        raise ValueError("Native elaboration supplied no top ports")
    names = set(ports)
    if top in names:
        raise ValueError("Original top/port name conflicts with DUT instance name")
    declarations, statements, connections = [], [], []
    inout_bits = set()
    for name, row in ports.items():
        _name(name)
        direction = row["direction"]
        bits = row["bits"]
        if direction not in ("input", "output", "inout") or not isinstance(bits, list) or not bits:
            raise ValueError(f"Unsupported native port {name}")
        width, offset = len(bits), row.get("offset", 0)
        upto, signed = row.get("upto", 0), row.get("signed", 0)
        if (not isinstance(offset, int) or upto not in (0, 1) or signed not in (0, 1)):
            raise ValueError(f"Unsupported native range for {name}")
        hi, lo = offset + width - 1, offset
        # A one-bit vector with nonzero origin remains a vector.
        packed = "" if width == 1 and offset == 0 else (
            f"[{lo}:{hi}] " if upto else f"[{hi}:{lo}] ")
        sign = "signed " if signed else ""
        # The simulator independently elaborates the original RTL too. A
        # frontend disagreement must not be hidden by connection padding.
        statements.append(f'initial if ($bits({top}.{name}) != {width}) '
                          f'$fatal(1, "Simulation harness native width disagreement: {name}");')
        if direction != "inout":
            declarations.append(f"{direction} wire {sign}{packed}{name}")
            connections.append(f".{name}({name})")
            continue
        if (any(type(bit) is not int for bit in bits) or len(set(bits)) != width
                or inout_bits.intersection(bits)):
            raise ValueError(f"Aliased/constant native inout bits: {name}")
        inout_bits.update(bits)
        bus, en, data, z, driving_zero, driving_one = (name + suffix for suffix in (
            "__bus", "__drive_en", "__drive_data", "__is_z",
            "__driving_zero", "__driving_one"))
        generated = {bus, en, data, z, driving_zero, driving_one}
        if generated.intersection(names) or top in generated:
            raise ValueError(f"Simulation harness port collision: {name}")
        names.update(generated)
        declarations.extend((f"input wire {packed}{en}", f"input wire {packed}{data}",
                             f"output wire {sign}{packed}{name}", f"output wire {packed}{z}",
                             f"output wire {packed}{driving_zero}", f"output wire {packed}{driving_one}"))
        statements.append(f"tri {sign}{packed}{bus};")
        connections.append(f".{name}({bus})")
        for index in range(lo, hi + 1):
            sel = f"[{index}]" if packed else ""
            statements.extend((
                f"assign {bus}{sel} = {en}{sel} ? {data}{sel} : 1'bz;",
                f"assign {name}{sel} = {bus}{sel};",
                f"assign {z}{sel} = ({bus}{sel} === 1'bz);",
                # Native observations of the external driver's actual active
                # zero/one contribution. Released data motion contributes none.
                f"assign {driving_zero}{sel} = {en}{sel} & ~{data}{sel};",
                f"assign {driving_one}{sel} = {en}{sel} & {data}{sel};",
            ))
    if not inout_bits:
        raise ValueError("Simulation harness requested but native top has no inout ports")
    # The coverage reader accepts native raw and encoded spellings. An
    # alias shared by different HDL identifiers cannot be attributed safely.
    native_aliases(names)
    native_aliases((top, TOP))
    bindings = []
    for name, value in parameters.items():
        _name(name)
        if not isinstance(value, str) or not _PARAM.fullmatch(value):
            raise ValueError(f"Unsupported native parameter literal for simulation harness: {name}")
        bindings.append(f".{name}({value})")
    parameter_text = " #(" + ", ".join(bindings) + ")" if bindings else ""
    # The original module name also names the child scope, preserving existing
    # DUT-scoped activity/VCD consumers without admitting wrapper signals.
    return (f"module {TOP}(\n  " + ",\n  ".join(declarations) + "\n);\n  "
            + "\n  ".join(statements)
            + f"\n  {top}{parameter_text} {top}(\n    "
            + ",\n    ".join(connections) + "\n  );\nendmodule\n")


def prepare(directory: Path, files, top: str, parameters: dict, run) -> Path:
    """Run the existing native interface producer and emit a fresh wrapper.

    run(argv, cwd) -> native exit code; consumers own their normal logs.
    """
    from _cdc_netlist import yosys_script
    directory = directory.resolve()
    _name(top)
    for name, value in parameters.items():
        _name(name)
        if not isinstance(value, str) or not _PARAM.fullmatch(value):
            raise ValueError(f"Unsupported native parameter literal for simulation harness: {name}")
    source_files = [Path(p).resolve() for p in files]
    if any(path.name == SOURCE for path in source_files):
        raise ValueError("Simulation harness source name collides with selected RTL")
    report = directory / "inout_native_interface.json"
    report.unlink(missing_ok=True)
    # Use the existing real native front end (including parameter resolution).
    # No fallback to textual declarations or stale reports.
    argv = ["yosys", "-Q", "-T", "-p",
            yosys_script(source_files, top, report, parameters=parameters)]
    if run(argv, directory) != 0 or not report.is_file():
        raise ValueError("Native interface elaboration failed for simulation-only inout harness")
    try:
        text = render(json.loads(report.read_text()), top, parameters)
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"Unsupported native simulation-only inout interface: {exc}") from exc
    path = directory / SOURCE
    path.write_text(text)
    shutil.copyfile(Path(__file__).with_name(SUPPORT), directory / SUPPORT)
    return path


def same_passing_suite(first: Path, second: Path, module: str) -> bool:
    from _sim_results_bridge import parse_junit
    def names(path):
        summary = parse_junit(path, testcase_classname=module)
        if (not summary or summary["tests"] <= 0 or
                any(summary[k] for k in ("failures", "errors", "skipped"))):
            return None
        return {case.get("name") for case in ET.parse(path).iter("testcase")}
    try:
        a, b = names(first), names(second)
        return bool(a and b and a == b)
    except (OSError, ET.ParseError):
        return False

# These are files produced by the existing standalone professional execution,
# not a separate receipt or verdict. Keep the two native runs distinguishable.
_FUNCTIONAL_FILES = (
    SOURCE, SUPPORT, "inout_native_interface.json", "inout_native_interface.log",
    "functional_cocotb.mk", "functional_cocotb.log", "functional_results.xml",
    "functional_build/sim.vvp", "functional_rtl_dependencies.txt",
)
_EXECUTION_FILES = _FUNCTIONAL_FILES + (
    "coverage_cocotb.mk", "coverage_cocotb.log", "coverage_results.xml",
    "coverage_build/Vtop", "coverage_build/Vtop__verFiles.dat", "coverage.dat",
)


def file_hash(path: Path) -> str:
    import hashlib
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def source_hashes(paths) -> dict[str, str]:
    canonical = [Path(p).resolve(strict=True) for p in paths]
    if len(set(canonical)) != len(canonical):
        raise ValueError("Duplicate canonical RTL source paths")
    return {str(p): file_hash(p) for p in canonical}


def _dependency_paths(directory: Path, entries) -> set[Path]:
    return {(directory / name).resolve(strict=True) for name in entries}


def icarus_dependencies(directory: Path) -> set[Path]:
    # Icarus -Mall=... lists explicit HDL sources plus actual include/library
    # dependencies. Do not infer header closure by scanning Verilog text.
    entries = (directory / "functional_rtl_dependencies.txt").read_text().splitlines()
    if not entries or any(not line.strip() for line in entries):
        raise ValueError("Icarus native dependency manifest empty/malformed")
    return _dependency_paths(directory, entries)


def verilator_dependencies(directory: Path) -> set[Path]:
    import shlex
    # Verilator's own Vtop__verFiles.dat uses S records for native source
    # dependencies. Exclude only its own executable and known shipped std
    # definitions relative to that executable, not arbitrary external HDL.
    entries = []
    for line in (directory / "coverage_build/Vtop__verFiles.dat").read_text().splitlines():
        if line.startswith("S "):
            tokens = shlex.split(line)
            if len(tokens) < 2:
                raise ValueError("Malformed Verilator native source dependency")
            entries.append(tokens[-1])
    dependencies = _dependency_paths(directory, entries)
    executables = {path for path in dependencies if path.name == "verilator_bin"
                   and path.parent.name == "bin"}
    if len(executables) != 1:
        raise ValueError("Verilator native dependency executable is ambiguous")
    executable = next(iter(executables))
    system = executable.parent.parent / "share/verilator/include"
    return dependencies - {executable, system / "verilated_std.sv", system / "verilated_std_waiver.vlt"}


def dependency_hashes(directory: Path, declared: dict[str, str], project: Path,
                      dependencies: set[Path]) -> dict[str, str]:
    # The simulation-only wrapper is also native source. Extra resolved
    # headers must remain in the project or an explicitly selected RTL parent.
    required = {Path(p) for p in declared} | {(directory / SOURCE).resolve(strict=True)}
    if not required <= dependencies:
        raise ValueError("Native dependency closure omits selected RTL/wrapper")
    allowed = [project.resolve(), directory.resolve(), *(p.parent for p in required)]
    if any(not any(path.is_relative_to(root) for root in allowed) for path in dependencies):
        raise ValueError("Native dependency outside the selected source closure")
    return source_hashes(sorted(dependencies))


def execution_artifacts(directory: Path, *, functional_only=False) -> dict[str, str]:
    directory = directory.resolve()
    result = {}
    for relative in (_FUNCTIONAL_FILES if functional_only else _EXECUTION_FILES):
        path = directory / relative
        if path.resolve(strict=True) != path or not path.is_file() or not path.stat().st_size:
            raise ValueError(f"Missing or substituted inout execution artifact: {relative}")
        result[relative] = file_hash(path)
    return result


def functional_snapshot(artifacts: dict) -> dict:
    return {name: artifacts[name] for name in _FUNCTIONAL_FILES}


def bind_execution(directory: Path, tb: Path, top: str, project: Path, declared: dict,
                   functional_dependencies: dict, functional_artifacts: dict,
                   functional_exit: int, coverage_exit: int) -> dict:
    from _sim_results_bridge import parse_junit
    if type(functional_exit) is not int or functional_exit != 0 or type(coverage_exit) is not int or coverage_exit != 0:
        raise ValueError("Independent native inout simulator exit was not zero")
    if source_hashes(declared) != declared:
        raise ValueError("Original selected RTL changed during paired execution")
    i_deps = dependency_hashes(directory, declared, project, icarus_dependencies(directory))
    v_deps = dependency_hashes(directory, declared, project, verilator_dependencies(directory))
    if i_deps != functional_dependencies or i_deps != v_deps:
        raise ValueError("Native paired RTL dependency closure differs or changed")
    artifacts = execution_artifacts(directory)
    if functional_artifacts != functional_snapshot(artifacts):
        raise ValueError("Independent four-state execution artifacts changed")
    functional_junit = directory / "functional_results.xml"
    coverage_junit = directory / "coverage_results.xml"
    if (not same_passing_suite(functional_junit, coverage_junit, tb.stem)
            or artifacts["functional_results.xml"] == artifacts["coverage_results.xml"]):
        raise ValueError("Independent four-state functional JUnit missing, swapped or differs")
    for relative, native in (("functional_cocotb.log", "Icarus Verilog"),
                             ("coverage_cocotb.log", "Verilator")):
        log = (directory / relative).read_text(errors="replace")
        if f"Running on {native} version " not in log:
            raise ValueError(f"Native simulator identity missing: {relative}")
    if not (directory / "functional_cocotb.mk").read_text().startswith("SIM = icarus\n"):
        raise ValueError("Independent four-state Makefile has changed")
    if not (directory / "coverage_cocotb.mk").read_text().startswith("SIM = verilator\n"):
        raise ValueError("Coverage Makefile has changed")
    from flow_config import design_parameters
    interface = json.loads((directory / "inout_native_interface.json").read_text())
    expected_wrapper = render(interface, top, design_parameters(project, top=top))
    if (directory / SOURCE).read_text() != expected_wrapper:
        raise ValueError("Wrapper does not bind the measured native interface")
    if file_hash(directory / SUPPORT) != file_hash(Path(__file__).with_name(SUPPORT)):
        raise ValueError("Simulation observation helper differs from current producer")
    return {
        "functional_exit_code": functional_exit,
        "functional_test_denominator": parse_junit(functional_junit, testcase_classname=tb.stem),
        "coverage_exit_code": coverage_exit,
        "declared_rtl_sha256": declared,
        "rtl_dependencies_sha256": i_deps,
        "artifacts_sha256": artifacts,
    }
