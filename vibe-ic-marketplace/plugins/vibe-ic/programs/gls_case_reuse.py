"""Final SDF replay takes an earlier step's case result when the case it would simulate is identical.

Owner plan 2026-12-01 (Step 75/96 action plan, WP3): Step 96 repeats, on the
final layout, the SDF cases Step 75 ran on the candidate layout. Each HDL case
is prepared and compiled as usual; just before the simulator would run, the
case's digests are taken from what the simulator compiles and runs: the
generated bench, every file the compiler opened (its -M list), the compile
flags, the run-time arguments with the SDF and list files they name, every
file the bench reads at run time, the simulator and helper tool builds, and the
flow programs. Step 75 records the same digests. When all are present and equal
to a published Step 75 PASS case of the same corner and bench, Step 96 takes
that case's native result and does not run the simulator; the row says so and
counts as not run here. Anything that differs, is missing, cannot be read or
cannot be enumerated is simulated. A Python (cocotb) bench can open any file at
run time, so it is always simulated.

The one content-hash comparison is ``same_case_inputs``.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
from pathlib import Path

CASE_INPUTS = ("bench", "compiled_files", "compile_flags", "runtime", "runtime_files", "tools", "flow_programs")
COCOTB_REASON = ("A Python (cocotb) bench can open any file at run time; the files it reads cannot be "
                 "enumerated, so this case is always simulated.")

_SDF_DATE = re.compile(rb'\(DATE\s+"[^"]*"\)')
_PLUGIN = Path(__file__).resolve().parent.parent
# Run-time file access the case would make that no list names.
_UNLISTED_IO = re.compile(r"\$(?:fopen|fread|fgets|fgetc|fscanf|ungetc|system|sdf_annotate|readmem[hb])\b")
_READMEM = re.compile(r'\$readmem[hb]\s*\(\s*"([^"\n]+)"')
_SDF_ANNOTATE = re.compile(r'\$sdf_annotate\s*\(\s*"([^"\n]+)"')
# The flow's own annotation reads the SDF named by +FLOW_SDF=, which the run-time digest covers.
_FLOW_SDF = re.compile(r'\$sdf_annotate\s*\(\s*flow_sdf_file\s*,')


def _digest(chunks):
    value = hashlib.sha256()
    for chunk in chunks:
        chunk = chunk if isinstance(chunk, bytes) else str(chunk).encode()
        value.update(len(chunk).to_bytes(8, "big"))
        value.update(chunk)
    return value.hexdigest()


def _read(path):
    """Digest and bytes of a file, read now: every comparison is by content."""
    data = Path(path).read_bytes()
    return _digest([data]), data


def sdf_digest(path):
    """The SDF the simulator reads, without the writer's header timestamp.

    OpenSTA writes ``(DATE "...")`` in the SDF header each time it writes the
    file; Icarus does not read it. Every other byte is compared.
    """
    header, cell, body = _read(path)[1].partition(b"(CELL")
    return _digest([_SDF_DATE.sub(b"", header, count=1), cell, body])


def _builds(executables):
    paths = set()
    for name in executables:
        found = shutil.which(name)
        if not found:
            raise OSError(f"{name} is not on PATH")
        binary = Path(found).resolve()
        paths.add(binary)
        library = binary.parent.parent / "lib"
        paths.update(path for pattern in ("ivl/*", "libvvp*") for path in library.glob(pattern) if path.is_file())
    return _digest([chunk for path in sorted(paths, key=str) for chunk in (str(path), _read(path)[0])])


def flow_programs_digest(root=_PLUGIN):
    """The flow programs and tables that write each case's deck and read its result."""
    root = Path(root)
    files = [*(path for path in (root / "programs").rglob("*.py")
               if "tests" not in path.relative_to(root).parts), *(root / "flow").glob("*.json")]
    return _digest([chunk for path in sorted(files) for chunk in (str(path.relative_to(root)), _read(path)[0])])


def case_inputs(*, directory, cwd, bench_text, injected, deps, sources, flags, invocation, sdf, lists, tools):
    """Digests of what the simulator compiles and runs for one case, or (None, why not).

    ``directory`` is the step's own case folder: its path is written as a token so
    the same case in another step's folder compares equal. ``bench_text`` is the
    generated bench as compiled, without the waveform-dump probe (observation
    only). ``deps`` is the compiler's -M list; ``injected`` is the bench file in it.
    ``sdf`` and ``lists`` are files named on the run-time command line.
    """
    # Corners that share one compiled program share the folder of whichever case compiled it
    # first; that folder (and this case's own) is a token, so the race never changes a digest.
    folders = sorted({(str(path), token) for folder, token in ((Path(injected).parent, "<case-work>"),
                                                               (Path(cwd), "<case-work>"),
                                                               (Path(directory), "<step-folder>"))
                      for path in (folder, folder.resolve())}, key=lambda item: -len(item[0]))

    def local(text):
        for name, token in folders:
            text = text.replace(name, token)
        return text

    try:
        listed = [line.strip() for line in Path(deps).read_text().splitlines() if line.strip()]
        if not listed:
            return None, "The compiler wrote no source list."
        listed += [str(source) for source in sources]
        compiled, opened = [], []
        for name in dict.fromkeys(listed):
            path = Path(name) if Path(name).is_absolute() else Path(cwd) / name
            if path.resolve() == Path(injected).resolve():
                continue
            digest, data = _read(path)
            compiled += [local(str(path)), digest]
            opened.append(data.decode(errors="replace"))
        texts = [bench_text, *opened]
        runtime_files = []
        for text in texts:
            stripped = re.sub(r"//[^\n]*|/\*.*?\*/", "", text, flags=re.S)
            literal = [*_READMEM.findall(stripped), *_SDF_ANNOTATE.findall(stripped)]
            if len(_UNLISTED_IO.findall(stripped)) != len(literal) + len(_FLOW_SDF.findall(stripped)):
                return None, ("The case reads files at run time through a system task whose file is not a "
                              "literal name ($fopen, $fread, $fscanf, $system or a computed $readmem path).")
            for name in literal:
                path = Path(name) if Path(name).is_absolute() else Path(cwd) / name
                runtime_files += [local(str(path)), sdf_digest(path) if name in _SDF_ANNOTATE.findall(stripped)
                                  else _read(path)[0]]
        files = {str(Path(sdf)): sdf_digest(sdf), **{str(Path(path)): _read(path)[0] for path in lists}}
        runtime = [next((digest for name, digest in files.items() if name in str(argument)), local(str(argument)))
                   for argument in invocation[2:]]  # [0] simulator, [1] the compiled program
        return {"bench": _digest([local(bench_text)]),
                "compiled_files": _digest(compiled),
                "compile_flags": _digest([local(str(flag)) for flag in flags]),
                "runtime": _digest(runtime),
                "runtime_files": _digest(runtime_files),
                "tools": _builds(tools),
                "flow_programs": flow_programs_digest()}, ""
    except (OSError, ValueError, UnicodeError) as exc:
        return None, f"The case's compiled or run-time inputs cannot be read: {exc}"


def same_case_inputs(previous, current):
    """THE content-hash comparison of owner plan WP3.

    Returns the names of the case inputs that are absent or differ; empty means
    every input is present and equal.
    """
    if not isinstance(previous, dict) or not isinstance(current, dict):
        return list(CASE_INPUTS)
    return [name for name in CASE_INPUTS
            if not isinstance(current.get(name), str) or previous.get(name) != current[name]]


def published_cases(project, step):
    """The named step's published Icarus case rows by (corner, testbench), or the reason none."""
    path = Path(project) / "steps" / step / "result.json"
    try:
        rows = json.loads(path.read_text())["native_steps"]
        cases = {(row["corner"], row["testbench"]): row for row in rows
                 if isinstance(row, dict) and row.get("name") == "Icarus.GLS"}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return path, None, f"{path} has no readable published case rows: {exc}"
    return path, cases, ""


def reused_case(published, corner, bench, current, *, step):
    """Step ``step``'s row for this corner and bench, when it can stand for this case.

    Returns (row, "") or (None, reason). The returned row keeps the earlier
    native verdict, is marked not run here (``ran`` false, ``native_no_change``)
    and carries the source row's run facts in ``reused_from``.
    """
    path, cases, reason = published
    if cases is None:
        return None, reason
    row = cases.get((corner, str(bench)))
    if row is None:
        return None, f"{step} published no case for {corner} {Path(bench).name}."
    if row.get("status") != "PASS" or row.get("ran") is not True or row.get("exit_code") != 0:
        return None, f"{step} case is {row.get('status')}; only a PASS case is taken."
    differing = same_case_inputs(row.get("case_inputs"), current)
    if differing:
        return None, f"Case inputs differ from {step} or are unreadable: {', '.join(differing)}."
    reused = {key: value for key, value in row.items()
              if key not in ("name", "case_reuse", "activity", "commands", "compile_exit_code")}
    seconds = sum(command.get("seconds", 0) for command in row.get("commands") or []
                  if isinstance(command, dict))
    reused.update(ran=False, exit_code=None, native_no_change=True, case_inputs=current, reused_from={
        "step": step, "result": str(path), "corner": corner, "testbench": str(bench),
        "ran": row["ran"], "exit_code": row["exit_code"], "compile_exit_code": row.get("compile_exit_code"),
        "simulated_seconds": round(seconds, 3), "case_inputs": dict(current)})
    reused["detail"] = (f"Compiled here, not simulated here: native result of {step} for this case, taken because every "
                        f"case input is identical ({', '.join(CASE_INPUTS)}; sha256 in reused_from). "
                        + str(row.get("detail", "")))
    return reused, ""
