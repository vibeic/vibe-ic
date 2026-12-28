from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from functools import partial
from itertools import groupby
import json
import os
from pathlib import Path
import re
import select
import selectors
import shlex
import shutil
import subprocess
import sys
import vibeic_temp as tempfile
import time

from formal_sampling_lemmas import expand_sby
from formal_accounting import sby_options


def _word(path):
    return '"' + str(path).replace("\\", "\\\\").replace('"', '\\"') + '"'


#: Verilator flags for the one AST the check count reads: JSON dumps enabled at level 1 and
#: level 3 for the V3Coverage stage only, giving `*_coverage.tree.json` + `*.tree.meta.json`.
CHECK_TREE_FLAGS = ("--dumpi-tree-json", "1", "--dumpi-V3Coverage", "3")


def container_cpus(thread_budget: bool = True) -> int:
    """Thread budget within the inherited CPU set and container quota.

    thread_budget=False is the whole grant (affinity and quota) for independent
    single-threaded processes run side by side, such as one ngspice per deck;
    the LibreLane tool-thread budget `_OPENLANE_MAX_CORES` then does not apply.
    """
    cpus = len(os.sched_getaffinity(0))
    if thread_budget and (budget := os.environ.get("_OPENLANE_MAX_CORES")):
        cpus = min(cpus, int(budget))
    try:
        quota, period = Path("/sys/fs/cgroup/cpu.max").read_text().split()
        if quota != "max":
            cpus = min(cpus, max(1, -(-int(quota) // int(period))))
    except (OSError, ValueError):
        pass
    return cpus


def _without_yosys_define(arguments):
    """Read arguments without `-DYOSYS`/`-D YOSYS[=value]`.

    `read_verilog` defines YOSYS itself, and vendor headers use it to pick
    macro bodies for that parser: OpenTitan's prim_assert turns concurrent
    properties into immediate asserts, which slang rejects once the property
    is temporal. A read_slang retry can read the standard bodies instead.
    """
    return re.sub(r"(?<!\S)-D[ \t]*YOSYS(?:=\S*)?(?:[ \t]+|$)", "", arguments).rstrip()


class MeasuredProcess(subprocess.Popen):
    """A process that also reports its peak memory: `peak_rss_bytes` once it has exited. The kernel counts the
    parent's memory at the fork in it, so it is never below the process's own peak."""

    peak_rss_bytes = None

    def wait(self, timeout=None):
        if self.returncode is None:
            try:
                if timeout is not None:
                    exited = os.pidfd_open(self.pid)
                    try:
                        waiting = select.poll()
                        waiting.register(exited, select.POLLIN)
                        if not waiting.poll(max(0, timeout) * 1000):
                            raise subprocess.TimeoutExpired(self.args, timeout)
                    finally:
                        os.close(exited)
                _, status, usage = os.wait4(self.pid, 0)
            except OSError:  # no pidfd here: wait without the measurement
                return super().wait(timeout)
            self.peak_rss_bytes = usage.ru_maxrss * 1024
            self.returncode = os.waitstatus_to_exitcode(status)
        return self.returncode

    def poll(self):
        try:
            return self.wait(0)
        except subprocess.TimeoutExpired:
            return None


class Commands:
    process = None  # the class that starts a tool; subprocess.Popen when None

    def __init__(self, directory, *, sby_jobs=None):
        self.sby_jobs = sby_jobs
        self.directory = directory
        self.records = []
        self.seconds = 0.0

    def run(self, argv, cwd=None, *, input_text=None, container=None):
        """Run a native tool to completion, however long it legitimately takes.

        No clock (owner 2026-11-20, vibe-ic#2051): both streams are copied live
        into the command log (as before) while `_watchdog.supervise` watches
        forward progress only -- output bytes, CPU and I/O of the tool's process
        tree, and with ``container`` the work inside that container, which a
        `docker exec` client cannot see. A tool that shows none of them for the
        stall grace is stopped and `_progress_run.Stalled` propagates, so the
        row is NOT_MEASURED naming the stall, never PASS or FAIL.
        """
        import threading
        import _progress_run as _pr
        import _watchdog as _wd
        started = time.perf_counter()
        argv = list(map(str, argv))
        if Path(argv[0]).name == "sby":
            if "--yosys" not in argv:
                argv[1:1] = ["--yosys", shutil.which("yosys") or "yosys"]
            if not any(arg in ("-j", "--jobs") or arg.startswith("-j") for arg in argv[1:]):
                argv[1:1] = ["-j", str(self.sby_jobs or container_cpus())]
        log = self.directory / f"command_{len(self.records) + 1}.log"
        input_stream = tempfile.TemporaryFile() if input_text is not None else None
        signals = {"output": True, "cpu": True, "io": True}
        inside = None
        if container:
            from _container_exec import container_tree_probe
            inside = container_tree_probe(container)(signals)
        looks = _pr.DEFAULT_STALL_LOOKS
        poll_s = max(min(_pr._poll_interval(),
                         (_pr.outer_stall_window_s() or 0) * _pr._INNER_SHARE / looks
                         or _pr._poll_interval()),
                     _pr.spawn_floor_s() * 2.0)
        written = [0]
        try:
            if input_stream is not None:
                input_stream.write(input_text.encode())
                input_stream.seek(0)
            with log.open("wb") as output:
                with (self.process or subprocess.Popen)(argv, cwd=cwd or self.directory, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, stdin=input_stream,
                                  text=True, start_new_session=True) as process:
                    captured = {process.stdout: bytearray(), process.stderr: bytearray()}

                    def copy():
                        with selectors.DefaultSelector() as selector:
                            for pipe in captured:
                                selector.register(pipe, selectors.EVENT_READ)
                            while selector.get_map():
                                for key, _ in selector.select():
                                    chunk = os.read(key.fd, 65536)
                                    if not chunk:
                                        selector.unregister(key.fileobj)
                                        continue
                                    captured[key.fileobj].extend(chunk)
                                    written[0] += len(chunk)
                                    output.write(chunk)
                                    output.flush()

                    reader = threading.Thread(target=copy, daemon=True)
                    reader.start()

                    def cpu():
                        values = [_wd.host_tree_progress(process.pid),
                                  inside(process) if inside else None]
                        values = [v for v in values if v is not None]
                        return sum(values) if values else None

                    meter = _wd.ProgressMeter(size_fn=lambda: written[0], cpu_fn=cpu)
                    t0 = time.monotonic()
                    outcome, code = _wd.supervise(
                        process, meter.sample, _wd._default_kill, poll_s=poll_s,
                        stall_grace_s=looks * poll_s, hard_ceiling_s=_pr.HARD_CEILING_S)
                    reader.join()
                    streams = [data.decode(pipe.encoding)
                               .replace("\r\n", "\n").replace("\r", "\n")
                               for pipe, data in captured.items()]
                    if outcome != "natural":
                        seconds = time.perf_counter() - started
                        self.seconds += seconds
                        failure = _pr.Stalled(argv, looks, poll_s, time.monotonic() - t0,
                                              signals, *streams)
                        self.records.append({"command": argv, "exit_code": None,
                                             "status": "NOT_MEASURED", "stalled": str(failure),
                                             "log": str(log), "seconds": seconds})
                        raise failure
                    completed = subprocess.CompletedProcess(argv, process.wait(), *streams)
                    completed.peak_rss_bytes = getattr(process, "peak_rss_bytes", None)
        except FileNotFoundError:
            log.unlink(missing_ok=True)
            return None
        finally:
            if input_stream is not None:
                input_stream.close()
        seconds = time.perf_counter() - started
        self.seconds += seconds
        self.records.append({"command": argv, "exit_code": completed.returncode,
                             "log": str(log), "seconds": seconds})
        return completed

    def result(self, metrics=None, reports=(), detail=""):
        failed = next((r["exit_code"] for r in self.records if r["exit_code"]), 0)
        return {"ran": bool(self.records), "exit_code": failed if self.records else None,
                "metrics": metrics or {}, "reports": [r["log"] for r in self.records] + list(map(str, reports)),
                "tool_seconds": self.seconds, "detail": detail}


def inputs(project, tool):
    from flow_config import RTLInputs, resolve_rtl_inputs, design_parameters
    files = [Path(p) if Path(p).is_absolute() else project / p for p in tool.get("rtl", [])]
    top = tool.get("top")
    if files and top:
        return RTLInputs(files, top, design_parameters(project, top=top))
    produced, selected, parameters = resolve_rtl_inputs(project, top=top)
    return RTLInputs(files or produced, selected, parameters)


# Keep chip-level validation when the project itself declares the routed top.
_PROJECT_CHIP_L9 = object()


def declared_async_input_ports(project, netlist, *, chip_l9=None) -> dict:
    """Use the current chip declaration or read Phase 1 for the logical top."""
    from _specrtl_common import _norm_dir
    from l_doc_consumer_contract import L9_INTERFACE, generated_docs_dir, read_l9_interface

    published = chip_l9 is not None and chip_l9 is not _PROJECT_CHIP_L9
    path = ((project / "work/flow/chip") if published
            else generated_docs_dir(Path(project))) / L9_INTERFACE
    design_input = any((project / root).is_dir() for root in ("input", "phase1/input_doc", "input_doc"))
    problem = None
    rows = {}
    incomplete_timing = set()
    supplies = set()

    try:
        if chip_l9 is not None or path.exists() or design_input:
            fields = chip_l9 if published else read_l9_interface(path)
            row_list = fields.get("top_ports", fields.get("ports"))
            hint = fields.get("top_module")
            if chip_l9 is None and not design_input and fields.keys() == {"top_module"} and isinstance(hint, str) and hint:
                # A standalone implemented run can have a logical-top hint
                # without a Phase 1 timing-class document.
                return {"file": str(path), "ports": {}, "undeclared": [], "problem": None}
            if hint != netlist.top:
                if hint is not None:
                    raise ValueError(f"top module {hint!r} is not {netlist.top!r}")
                if chip_l9 is not None:
                    problem = "missing chip top module"
            if not isinstance(row_list, list) or not row_list:
                raise ValueError("missing or empty top port list")
            for port in row_list:
                name = port.get("name") if isinstance(port, dict) else None
                if not isinstance(name, str) or not name or name in rows:
                    problem = problem or f"missing or duplicate port name {name!r}"
                    if (chip_l9 is None or not isinstance(name, str) or name not in rows
                            or port.get("timing_class") != "asynchronous"):
                        continue
                timing_class = port.get("timing_class")
                sources = port.get("timing_class_sources")
                if "timing_class" in port or "timing_class_sources" in port:
                    valid = isinstance(timing_class, str) and timing_class and isinstance(sources, list) and sources
                    if chip_l9 is None:
                        if not valid:
                            problem = problem or f"incomplete timing-class record for {name!r}"
                            continue
                    elif netlist.ports.get(name, (None, ()))[0] in {"input", "inout"}:
                        if not (valid and timing_class in {"asynchronous", "synchronous", "clock", "reset", "unused"}
                                and all(isinstance(source, dict)
                                        and isinstance(source.get("file"), str) and source["file"].strip()
                                        and type(source.get("line")) is int and source["line"] > 0
                                        and source not in sources[:index]
                                        for index, source in enumerate(sources))):
                            incomplete_timing.add(name)
                            # Still inspect an explicit async declaration for violations.
                            port = {**port, "timing_class_sources": []}
                rows[name] = port
            # The project RTL can expose optional supply pins absent from
            # the unpowered netlist. Never apply its face to a published chip.
            if not published and hint == netlist.top:
                from l9_rtl_pin_consistency_check import find_rtl_top, _rtl_power_pin_face

                rtl = find_rtl_top(project, fields)
                if rtl:
                    supplies = {name for name in _rtl_power_pin_face(rtl, hint)
                                if name in rows and rows[name].get("direction") == "inout"
                                and rows[name].get("width") == 1
                                and "timing_class" not in rows[name]
                                and "timing_class_sources" not in rows[name]}
            if chip_l9 is not None:
                shape = {name: (_norm_dir(str(row.get("direction") or "")), row.get("width"))
                         for name, row in rows.items() if name not in supplies or name in netlist.ports}
                if (shape != {name: (direction, len(bits)) for name, (direction, bits) in netlist.ports.items()}
                        or any(type(width) is not int for _, width in shape.values())):
                    problem = problem or "incomplete chip top port list"
    except (OSError, ValueError) as exc:
        problem = str(exc)

    native_inputs = {name: direction for name, (direction, _) in netlist.ports.items()
                     if direction in {"input", "inout"}}
    # An asynchronous output is outside input CDC when both interfaces agree.
    native_outputs = {name for name, (direction, _) in netlist.ports.items() if direction == "output"}
    ports = {name: row["timing_class_sources"] for name, row in rows.items()
             if row.get("timing_class") == "asynchronous"
             and not (name in native_outputs and _norm_dir(str(
                 row.get("direction") or row.get("mode") or row.get("dir") or ""
             )) == "output")
             and (chip_l9 is None or name in native_inputs)}
    if problem is None and rows and not rows.keys() & netlist.ports.keys():
        problem = "top port list has no ports in the native top"
    missing = ports.keys() - native_inputs.keys()
    if missing and problem is None:
        problem = (f"declared asynchronous ports absent as inputs from {netlist.top}: "
                   f"{', '.join(sorted(missing))}")
    ports = {name: sources for name, sources in ports.items() if name in native_inputs}
    explicit_async = set(ports)
    if chip_l9 is not None:
        ports = {name: sources for name, sources in ports.items() if sources}
    undeclared = [name for name, row in rows.items() if name not in supplies
                  and ("timing_class" not in row or name in incomplete_timing)
                  and _norm_dir(str(row.get("direction") or row.get("mode") or row.get("dir") or ""))
                  in {"input", "inout"}]
    return {"file": str(path) if path.is_file() else None, "ports": ports,
            "undeclared": undeclared, "problem": problem,
            **({"explicit_async": explicit_async,
                "classified": {name for name, row in rows.items()
                               if name in native_inputs and row.get("timing_class")}}
               if chip_l9 is not None else {})}


def _cdc_functional_scan_mode(project, native):
    from l20_dft_scan_topology_extract import _scan_topology

    # Read the same current design inputs as the L20 producer. A retained L20
    # report can predate a changed or withdrawn declaration in a bounded run.
    intent = _scan_topology(project) or {}
    chains = intent.get("scan_chains") or []
    if (intent.get("dft_intent_status") != "REQUIRED" or intent.get("scan_required") is not True
            or len(chains) != 1):
        return None
    port = chains[0].get("scan_enable")
    level = intent.get("test_mode", {}).get("functional_values", {}).get(port)
    if (type(level) is not int or level not in (0, 1)
            or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]*", port or "")):
        return None
    direction, bits = native.ports.get(port, (None, []))
    if (direction != "input" or len(bits) != 1 or type(bits[0]) is not int
            or bits[0] in native.drivers
            or any(name != port and bits[0] in other
                   for name, (_, other) in native.ports.items())):
        return None
    return port, level, native.top


def cdc(project, directory, tool, commands, *, state=None, config=None, chip_l9=None):
    import _cdc_netlist as native
    config = config or {}
    implemented = tool.get("adapter") == "implemented_cdc"
    native_top = (config or {}).get("DESIGN_NAME") if implemented else None
    files, top, parameters = ([], native_top, {}) if native_top else inputs(project, tool)
    if not top or (not implemented and not files):
        return commands.result(detail="Produced RTL and the declared top module are required.")
    raw = directory / "graph_raw.json"
    script = directory / "elaborate.ys"
    pad_types = set()
    chip_cells, chip_liberties = {}, set()
    if implemented:
        import fnmatch
        from lec_post_layout_check import _NETLIST_MODULE_RE
        from sdf_gate_sim import missing_empty_cell_stubs, netlist_used_cells
        from flow_chip_inputs import _paths
        from _pad_ring import lef_database
        netlist = state.get("nl") if state is not None else None
        if not netlist or not Path(netlist).is_file():
            return commands.result(detail="Implemented CDC needs the native State netlist and Liberty models.")
        from flow_native_verification import hierarchy_netlist
        netlist = hierarchy_netlist(directory, netlist, Path(netlist).read_text(), config)[0]
        text = Path(netlist).read_text()
        used = netlist_used_cells(text)
        liberty, pad_liberty, functional_liberty = [], set(), set()
        cell_rosters = {}
        for key in ("CELL_LIBS" if config.get("CELL_LIBS") else "LIB", "PAD_LIBS", "EXTRA_LIBS"):
            libraries = config.get(key) or []
            groups = ([paths for pattern, paths in libraries.items()
                       if fnmatch.fnmatchcase(config.get("DEFAULT_CORNER", ""), pattern)]
                      if isinstance(libraries, dict) else [libraries])
            for paths in groups:
                values = [Path(p) for p in (paths if isinstance(paths, (list, tuple)) else [paths])]
                from libparse import LibertyParser
                selected = []
                for path in values:
                    if not path.is_file():
                        selected.append(path)
                        continue
                    with path.open(encoding="utf8") as stream:
                        library = LibertyParser(stream).ast
                    cells = [cell for cell in ([library] if library.id == "cell" else library.children)
                             if cell.id == "cell"]
                    cell_rosters[path] = {str(cell.args[0]).strip('"') for cell in cells}
                    if chip_l9 is not None and key != "PAD_LIBS" and path not in chip_liberties:
                        chip_liberties.add(path)
                        for cell in cells:
                            chip_cells.setdefault(str(cell.args[0]).strip('"'), []).append(cell)
                    if key not in {"PAD_LIBS", "EXTRA_LIBS"} or used.intersection(cell_rosters[path]):
                        selected.append(path)
                values = selected
                liberty.extend(values)
                (pad_liberty if key == "PAD_LIBS" else functional_liberty).update(values)
        liberty = list(dict.fromkeys(liberty))
        pad_liberty.difference_update(functional_liberty)
        if not liberty:
            return commands.result(detail="Implemented CDC needs the native State netlist and Liberty models.")
        defined = set().union(*(cell_rosters.get(path, ()) for path in liberty))
        defined.update(match["name"] for match in _NETLIST_MODULE_RE.finditer(text))
        pad_stubs = {}
        for key in ("PAD_LEFS", "CELL_LEFS", "EXTRA_LEFS"):
            for path in _paths(config.get(key)):
                path = path if path.is_absolute() else project / path
                if not path.is_file():
                    continue
                lef = path.read_text()
                delimiters = re.search(r'BUSBITCHARS\s+"(.)(.)"\s*;', lef)
                left, right = delimiters.groups() if delimiters else ("[", "]")
                with lef_database([path]) as database:
                    for library in database.getLibs():
                        bit_pin = re.compile(r"(.+)" + re.escape(left) + r"([0-9]+)" + re.escape(right) + r"$")
                        for cell in library.getMasters():
                            master = cell.getName()
                            kind = str(cell.getType()).replace("_", " ")
                            pins = {pin.getName(): (str(pin.getIoType()), str(pin.getSigType()))
                                    for pin in cell.getMTerms()}
                            if master not in used - defined or (key != "PAD_LEFS"
                                    and not kind.startswith("PAD")):
                                continue
                            if any(direction not in {"INPUT", "OUTPUT", "INOUT"} for direction, _ in pins.values()):
                                continue
                            ports, buses = [], {}
                            for pin, (direction, _) in pins.items():
                                match = bit_pin.fullmatch(pin)
                                if match:
                                    buses.setdefault(match[1], []).append((int(match[2]), direction))
                                else:
                                    ports.append(f"{direction.lower()} \\{pin} ")
                            if any(len({direction for _, direction in bits}) != 1
                                   or {index for index, _ in bits} != set(range(min(index for index, _ in bits),
                                                                               max(index for index, _ in bits) + 1))
                                   for bits in buses.values()):
                                continue
                            for name, bits in buses.items():
                                lo, hi = min(index for index, _ in bits), max(index for index, _ in bits)
                                ports.append(f"{bits[0][1].lower()} [{hi}:{lo}] \\{name} ")
                            pad_stubs[master] = f"(* blackbox *) module \\{master} (" + ", ".join(ports) + "); endmodule"
                            defined.add(master)
        if chip_l9 is not None:
            pad_types = set(pad_stubs).union(*(cell_rosters.get(path, ()) for path in pad_liberty))
        stubs = missing_empty_cell_stubs(text, used - defined, "")
        models = []
        if stubs or pad_stubs:
            physical = directory / "physical_cells.v"
            physical.write_text("\n".join([*pad_stubs.values(),
                *(f"module {name} (); endmodule" for name in stubs)]) + "\n")
            models.append("read_verilog -lib " + _word(physical))
        script.write_text("\n".join([
            *["read_liberty" + (" -lib" if path in pad_liberty and chip_l9 is None else "")
              + " -ignore_miss_func -ignore_miss_dir " + _word(path) for path in liberty],
            *models,
            "read_verilog -sv " + _word(netlist), "hierarchy -check -top " + top,
            "proc", "abc -g simple", "flatten", "opt_clean", "write_json " + _word(raw), ""]))
    else:
        script.write_text(native.yosys_script(files, top, raw, parameters=parameters) + "\n")
    built = commands.run(["yosys", "-s", script])
    if built is None or built.returncode or not raw.is_file():
        return commands.result(reports=[script], detail="Native CDC elaboration did not produce its graph.")
    base, declared = _cdc_analyze(project, directory, commands, raw, top, implemented,
                                  config, state, chip_l9, pad_types, chip_cells,
                                  text if chip_l9 is not None else None)
    if not implemented or declared is None or not declared["ports"]:
        return base

    try:
        elaborated = native.load(raw, top)
        mode = _cdc_functional_scan_mode(project, elaborated)
        if mode is None:
            return base
        overlay_directory = directory / "functional_mode"
        overlay_directory.mkdir()
        overlay_commands = Commands(overlay_directory)
        overlay, measured = _cdc_analyze(
            project, overlay_directory, overlay_commands, raw, top, implemented,
            config, state, chip_l9, pad_types, chip_cells, text,
            mode=mode, base_ports={name: elaborated.ports[name] for name in declared["ports"]},
        )
        if measured is None:
            return base
    except Exception:
        return base

    port, level, _ = mode
    overlay["detail"] += f" Functional-mode analysis used with {port} = {level}."
    # Both analyses' pin-level graphs (untied, tied) are evidence for the GLS binder.
    overlay["reports"][:0] = [*(record["log"] for record in commands.records),
                              str(raw), str(overlay_directory / "graph_functional_pins.json")]
    overlay["tool_seconds"] += base["tool_seconds"]
    return overlay


def _cdc_analyze(project, directory, commands, raw, top, implemented, config,
                 state, chip_l9, pad_types, chip_cells, text, *, mode=None, base_ports=None):
    import _cdc_netlist as native
    from cdc_async_input_check import is_probable_async_port

    graph = directory / "graph.json"
    script = directory / "normalize.ys"
    pin_graph = raw
    if mode is None:
        script.write_text(native.normalization_script(raw, graph) + "\n")
    else:
        port, level, module = mode
        pin_graph = directory / "graph_functional_pins.json"
        passes = [f"read_json {raw}", f"connect -set \\{port} 1'b{level} {module}",
                  native.CONSTANT_NORMALIZATION_PASSES[0], f"json -o {pin_graph}",
                  *native.CONSTANT_NORMALIZATION_PASSES[1:], f"json -o {graph}"]
        script.write_text("; ".join(passes) + "\n")
    normalized = commands.run(["yosys", "-s", script])
    if normalized is None or normalized.returncode or not graph.is_file():
        return commands.result(reports=[raw, script], detail="Native CDC graph normalization did not complete."), None
    try:
        netlist = native.load(graph, top)
    except native.Refusal as exc:
        return commands.result(reports=[raw, graph, script], detail=str(exc)), None
    native._load_combinational_clock_gates(project, netlist, config)
    crossing, reset = {}, {}
    findings = native.judge(netlist, "reg_crossing", metadata=crossing, calibrate=False,
                            register_names=not implemented)
    declared = declared_async_input_ports(project, netlist, chip_l9=chip_l9)
    elaborated = None
    if chip_l9 is not None:
        try:
            elaborated = native.load(pin_graph, top)
        except (native.Refusal, AttributeError, KeyError, TypeError, ValueError) as exc:
            declared["problem"] = declared["problem"] or str(exc)
        else:
            registers = {(flop.name, len(flop.q)) for flop in netlist.flops}
            if registers != {(flop.name, len(flop.q)) for flop in elaborated.flops}:
                declared["problem"] = declared["problem"] or "CDC graph normalization changed registers"
        classified_bits = {bit for name in declared["classified"] for bit in netlist.ports[name][1]}
        opaque_bits = {bit for cell in netlist.cells.values() if cell["type"] in pad_types
                       for bits in cell["connections"].values() for bit in bits}
        if classified_bits & opaque_bits:
            declared["problem"] = declared["problem"] or "classified inputs reach unexpanded pad models"
    # Disclosed, not judged: data inputs (not clock/reset roots) with no class.
    roots = {netlist.root(f.clk) for f in netlist.flops} | \
        {netlist.root(f.arst) for f in netlist.flops if f.arst is not None}
    undeclared = [name for name in declared["undeclared"]
                  if not (name in netlist.ports and set(netlist.ports[name][1]) <= roots)]
    # A port the design declares asynchronous is checked whatever its name.
    async_findings = {} if mode is not None or chip_l9 is not None else None
    async_candidates = declared.get("explicit_async", declared["ports"])
    findings += native.judge(netlist, "async_input",
                             lambda name: name in async_candidates or is_probable_async_port(name),
                             calibrate=False, require_private_stage=implemented, metadata=async_findings,
                             unclassified=set(undeclared) if chip_l9 is not None else ())
    sampled = sorted(async_findings.get("sampled_unclassified", ())) if chip_l9 is not None else []
    if sampled and not declared["problem"]:
        declared["problem"] = f"missing or incomplete timing class for sampled inputs: {', '.join(sampled)}"
    findings += native.judge(netlist, "reset_dependency", metadata=reset, calibrate=False,
                             require_reset_roles=False)
    unresolved = [r for r in findings if r.get("rule") == "RESET_ROLE_UNRESOLVED"]
    # A multi-bit crossing through per-bit synchronisers is a proof obligation
    # of the formal step (at most one bit changes per source edge), not a
    # structural verdict here; it is listed, never cleared by a name.
    violations = [r for r in findings if r.get("rule") != "RESET_ROLE_UNRESOLVED"
                  and r.get("severity") not in ("PROOF", "OBSERVED")]
    complete = bool(crossing.get("traversal_complete") and reset.get("cycle_detection_complete")
                    and not unresolved)
    rejected = []
    pin_scope = None
    if elaborated is not None and not declared["problem"]:
        from gls_synchronizer_convention import chip_pin_scope
        from sdf_gate_sim import _instances

        mapped = _instances(text)
        source_flops = {flop.name: flop for flop in elaborated.flops}

        def pin_scope(flop, index):
            return chip_pin_scope(elaborated, mapped, chip_cells, source_flops[flop.name], index)
    async_inputs = {"declaration": declared["file"], "traversal_complete": complete,
                    "netlist": str(state.get("nl")) if implemented and state is not None else None,
                    "synchronisers": native.declared_async_input_synchronisers(
                        netlist, declared["ports"], rejected=rejected, pin_scope=pin_scope) if complete else [],
                    "rejected": rejected, "undeclared_timing_class": undeclared}
    if chip_l9 is not None:
        async_inputs["sampled_unclassified"] = sampled
    if declared["problem"]:
        if chip_l9 is not None:
            async_inputs["traversal_complete"] = False
            async_inputs["synchronisers"] = []
        async_inputs["declaration_problem"] = declared["problem"]
    if mode is not None:
        if not complete or declared["problem"] or declared["ports"].keys() != base_ports.keys():
            return None, None
        # Yosys can renumber bits between passes. The elaborated port lanes
        # give the population, and the tied graph's bits identify its evidence.
        required = set()
        for name, (direction, base_bits) in base_ports.items():
            tied_direction, bits = netlist.ports[name]
            if (direction != tied_direction or not bits or len(bits) != len(base_bits)
                    or len(set(bits)) != len(bits) or any(type(bit) is not int for bit in bits)):
                return None, None
            required.update((name, bit) for bit in bits)
        represented = async_findings.get("port_bits", set())
        represented.update((row["port"], netlist.ports[row["port"]][1][row["port_bit_index"]])
                           for row in async_inputs["synchronisers"])
        if not required <= represented:
            return None, None
    report = directory / "cdc.json"
    report.write_text(json.dumps({"findings": findings, "crossings": crossing, "resets": reset,
                                  "async_input_synchronisers": async_inputs}, indent=2) + "\n")
    metrics, reports, native_steps = {}, [graph, report], []
    detail = "Decoded structural CDC/RDC; protocol and MTBF require their own native proof."
    if crossing.get("traversal_complete") and reset.get("cycle_detection_complete") and not unresolved:
        metrics["unresolved_crossings"] = len(violations)
        if crossing.get("proof_obligations"):
            metrics["multibit_crossings_awaiting_proof"] = len(crossing["proof_obligations"])
        if implemented:
            unexplained = len(violations)
            if crossing.get("crossings") or crossing.get("synchronisers"):
                import cdc_signoff
                checked = cdc_signoff.run(project, directory, crossing, findings, config, commands)
                (directory / "cdc_crosscheck.json").write_text(
                    json.dumps(checked["report"], indent=2, default=str) + "\n")
                reports.append(directory / "cdc_crosscheck.json")
                if "metrics" in checked:
                    explained = sum(1 for r in violations if r.get("rule") == "CDC_REG_NO_SYNC"
                                    and r["evidence"].get("register") in checked["explained"])
                    # An unsynchronised crossing the SDC leaves untimed confirms the
                    # structural finding (counted once); a timed one is explained; a
                    # synchroniser the SDC times is a disagreement of its own.
                    unexplained += sum(1 for row in checked["report"]["disagreements"]
                                       if row["rule"] == "CDC_SDC_TIMES_SYNCHRONISED") - explained
                    metrics.update(checked["metrics"])
                native_steps.append({"name": "OpenSTA CDC cross-check and synchroniser MTBF",
                                     "ran": "metrics" in checked, "exit_code": 0 if "metrics" in checked else None,
                                     "status": "PASS" if checked["status"] == "MEASURED" else "NOT_MEASURED",
                                     "detail": checked.get("reason", "")})
                detail = ("Structural CDC/RDC cross-checked with OpenSTA on the routed netlist and SDC; "
                          "synchroniser MTBF from ngspice-characterised PDK flops. " + checked.get("reason", ""))
            else:
                detail = (f"{len(crossing.get('clock_domains') or [])} clock domain(s) and no register crossing "
                          "between domains: the OpenSTA cross-check and synchroniser MTBF do not apply.")
            metrics["new_unexplained_crossings"] = unexplained
    if declared["problem"]:
        # Incomplete intent cannot establish zero. Keep measured violations.
        metric = "new_unexplained_crossings" if implemented else "unresolved_crossings"
        if metrics.get(metric) == 0:
            del metrics[metric]
        detail += f" L9 asynchronous-input declarations incomplete: {declared['problem']}."
    if undeclared:
        detail += f" {len(undeclared)} input(s) with undeclared timing class: {', '.join(undeclared)}."
    result = commands.result(metrics, reports, detail)
    if native_steps:
        result["native_steps"] = native_steps
    measured = (complete and not declared["problem"]
                and all(record["exit_code"] == 0 for record in commands.records)
                and all(step["status"] == "PASS" for step in native_steps))
    return result, declared if measured else None


def testbenches(project, tool):
    if tool.get("testbenches"):
        paths = [Path(p) if Path(p).is_absolute() else project / p for p in tool["testbenches"]]
        # Explicit producer/consumer paths include generated directed benches in
        # the current run directory. Only automatic discovery is project-bounded.
        return paths
    return _discovered(project)[0]


def testbenches_left_out(project, tool):
    """Files automatic discovery found and left out (the full-stack producer's
    directories), for the row to name; none when the benches are explicit."""
    return [] if tool.get("testbenches") else _discovered(project)[1]


def _discovered(project):
    """(benches, left out) of automatic discovery."""
    from testbench_gen import is_unit_tb
    from full_stack_functional_tb import FUNCTIONAL_SUBDIR, functional_dir
    # The full-stack producer's case benches, per-case run directories (logs and
    # trace dumper, a second top) and earlier generations are written only by
    # design_release (foundry_handoff_pack_gen), after every row that discovers
    # benches; a whole never sees them here. Found on disk, they are a finished
    # run's, so a --from replay would judge a population the whole did not.
    produced = functional_dir(project).resolve()
    runs = (produced, produced.with_name(FUNCTIONAL_SUBDIR + "_history"))
    paths, skipped = [], []
    for name in ("sim", "sim_unit", "sim_full_stack", "sim_professional"):
        root = project / "phase2/stage1" / name
        for pattern in ("*.v", "*.sv", "tb*.py"):
            for p in sorted(root.rglob(pattern)):
                if not (p.resolve().is_relative_to(project.resolve())
                        and not any(part in {"build", "obj_dir", "sim_build", "cov_build"} for part in p.parts)
                        and (p.name.startswith("tb") or is_unit_tb(p))):
                    continue
                (skipped if any(p.resolve().is_relative_to(run) for run in runs) else paths).append(p)
    return list(dict.fromkeys(paths)), list(dict.fromkeys(skipped))


_INCLUDE_RE = re.compile(r'(?<![\w$])`include\s+"([^"]+)"')
_ORACLE_DIR_NAMES = frozenset({"golden", "tb", "dv", "verif"})


def staged_rtl_sources(project: Path) -> list[Path]:
    sources = []
    extensions = (".v", ".sv", ".vh", ".svh")
    base = project / "input/design_src"
    if base.is_dir():
        for extension in extensions:
            sources.extend(path for path in base.rglob(f"*{extension}")
                           if "rtl" in {parent.name for parent in path.parents})
    vendor = project / "input/vendor_rtl"
    if vendor.is_dir():
        for extension in extensions:
            sources.extend(path for path in vendor.rglob(f"*{extension}")
                           if not _ORACLE_DIR_NAMES & {parent.name for parent in path.parents})
    return sorted(set(sources))


def simulation_sources(project, files, top, benches):
    from catalog_glue_closure_resolver import (
        _gather, _macro_body_module_refs, _strip_comments, build_index, resolve_closure,
    )
    from testbench_gen import package_first_order
    from verilator_coverage_measure import _tb_top_module

    files = [path.resolve() for path in files]
    hdl_benches = [path.resolve() for path in benches if path.suffix in (".v", ".sv")]
    sources = _gather(project / "phase2/stage1/rtl")
    for path in [*staged_rtl_sources(project), *files, *hdl_benches]:
        sources[path] = _strip_comments(path.read_text(errors="replace"))
    include_order = {parent: index for index, parent in enumerate(dict.fromkeys(
        path.parent for path in [*benches, *files, *sources]))}
    included_names = {Path(name).name for text in sources.values()
                      for name in _INCLUDE_RE.findall(text)}
    relative_includes = {Path(name).name for text in sources.values()
                         for name in _INCLUDE_RE.findall(text) if Path(name).name != name}
    headers = {}
    for path in sources:
        if ((path.suffix in {".vh", ".svh"} or path.name in included_names)
                and path.name not in relative_includes):
            headers.setdefault(path.name, []).append(path)
    for providers in headers.values():
        selected = min(providers, key=lambda path: include_order[path.parent])
        for path in providers:
            if path != selected:
                del sources[path]
    index = build_index(sources)
    # Selected RTL wins, then staged sources, then supplied dependencies.
    for kind in ("mod_def", "pkg_def", "macro_def"):
        for name, providers in index[kind].items():
            selected = [path for path in providers if path in files]
            index[kind][name] = selected or providers[:1]
    index["macro_refs"] = {name: set().union(*(
        _macro_body_module_refs(sources[path]).get(name, set()) for path in providers))
        for name, providers in index["macro_def"].items()}
    reachable = set()
    for root in [top, *(_tb_top_module(path) for path in hdl_benches)]:
        closure, _ = resolve_closure(root, sources, index)
        reachable.update(closure)
    selected = list(dict.fromkeys([*files, *(path for path in sources
        if path in reachable and path not in hdl_benches)]))
    return (package_first_order([path for path in selected if path.suffix in (".v", ".sv")]),
            list(dict.fromkeys(path.parent for path in [*benches, *selected])))


def _unsupported_hdl_root_parameters(completed, parameters):
    text = (completed.stdout or "") + (completed.stderr or "")
    tool = Path(completed.args[0]).name
    names = set()
    if tool == "iverilog":
        top = str(completed.args[completed.args.index("-s") + 1])
        pattern = (r"\berror:\s*(?:parameter\s+[`'\"]?([A-Za-z_][\w$]*)[`'\"]?\s+not\s+found"
                   r"|Cannot\s+override\s+localparam\s+[`'\"]?([A-Za-z_][\w$]*)[`'\"]?)"
                   r"\s+in\s+[`'\"]?" + re.escape(top) + r"[`'\"]?\.?\s*$")
        for line in text.splitlines():
            if match := re.search(pattern, line):
                names.add(match.group(1) or match.group(2))
    elif tool == "verilator":
        for match in re.finditer(r"(?m)^%Error:\s*Parameters from the command line were not found in the design:\s*([^\n]+)$", text):
            names.update(re.findall(r"[A-Za-z_][\w$]*", match.group(1)))
    return names.intersection(parameters)


def run_hdl_command(commands, argv, parameters, frontend_failures, cwd=None):
    """Retry only root bindings the actual compiler reports it cannot accept."""
    from flow_config import parameterized_command

    retained = dict(parameters)
    while True:
        index = len(commands.records)
        completed = commands.run(parameterized_command(argv, retained), cwd=cwd)
        if completed is None or not completed.returncode or not retained:
            return completed, retained
        unsupported = _unsupported_hdl_root_parameters(completed, retained)
        if not unsupported:
            return completed, retained
        frontend_failures.add(index)
        retained = {name: value for name, value in retained.items() if name not in unsupported}


COCOTB_FULL_SUITE_ARGS = ("COCOTB_TEST_FILTER=", "COCOTB_TESTCASE=", "TESTCASE=")


def cocotb_run(directory, tb, files, top, commands, simulator, include_dirs, *,
               waves=False, parameters=None, comparison_report=None, full_suite=False):
    import verilator_coverage_measure as coverage
    directory.mkdir()
    import _sim_inout_harness as inout
    harness_requested = inout.requested(tb)
    if harness_requested:
        def native_interface(argv, cwd):
            completed = commands.run(argv, cwd=cwd)
            return completed.returncode if completed is not None else 127
        wrapper = inout.prepare(directory, files, top, parameters or {}, native_interface)
        files = [*files, wrapper]
        top, parameters = inout.TOP, {}
    makefile = directory / "simulation.mk"
    flags = "" if waves else " ".join(coverage.COVERAGE_INSTRUMENTATION_FLAGS)
    from flow_config import parameter_args
    bound = shlex.join(parameter_args(parameters or {},
        "verilator" if simulator == "verilator" else "iverilog", top)).replace("$", "$$")
    includes = " ".join(str(path.resolve()) for path in include_dirs)
    makefile.write_text(
        f"SIM = {simulator}\nTOPLEVEL_LANG = verilog\n"
        f"VERILOG_SOURCES = {' '.join(str(f.resolve()) for f in files)}\n"
        f"TOPLEVEL = {top}\nMODULE = {tb.stem}\nVERILOG_INCLUDE_DIRS = {includes}\n"
        f"COMPILE_ARGS += {bound}\n"
        + (f"COMPILE_ARGS += --timing {flags} -Wno-fatal -Wno-lint\n" if simulator == "verilator" else "")
        + ("COMPILE_ARGS += --assert\nVERILATOR_TRACE = 1\nSIM_ARGS += --trace-file "
           + shlex.quote(str(directory.resolve() / "activity.vcd")) + "\n"
           if waves and simulator == "verilator" else "")
        + "SIM_BUILD = build\nCOCOTB_RESULTS_FILE = results.xml\n"
        f"export PYTHONPATH := "
        + (f"{directory.resolve()}:" if harness_requested else "")
        + f"{tb.parent.resolve()}:$(PYTHONPATH)\n"
        "include $(shell cocotb-config --makefiles)/Makefile.sim\n")
    return commands.run(["make", "-f", makefile, f"-j{min(8, container_cpus())}" if harness_requested else "-j8",
                         *(COCOTB_FULL_SUITE_ARGS if full_suite or harness_requested else ()),
                         *([f"VIBEIC_COCOTB_COMPARISON_REPORT={comparison_report}"]
                           if comparison_report is not None else []),
                         *(["WAVES=1", "FST=-vcd"] if waves and simulator == "icarus" else [])], cwd=directory)


def _simulation_failures(text):
    from sdf_gate_sim import parse_l10_case_stdout, parse_sim_stdout

    parsed = parse_l10_case_stdout(text)
    if parsed["verdict"] is None:
        parsed = parse_sim_stdout(text)
    if parsed["verdict"] is not None and parsed["total"] > 0:
        return parsed["total"] - parsed["passed"]
    return None


def _obsolete_professional_bench(project, bench, top, files, *, retain_native=False):
    """Exclude only an exact regenerated unfilled smoke of a former top.

    A real test or an altered smoke is still a discovered bench. A former
    root can disappear entirely when RTL is replaced; its exact unfilled
    generator output is not a test of the newly elaborated root. Neither
    this smoke nor any authored reference beside it is changed or reused.
    """
    old_top = bench.parent.name
    if (not top or old_top == top
            or bench.parent.parent != project / "phase2/stage1/sim_professional"
            or bench.name != f"tb_{old_top}.py"):
        return False
    try:
        plan_path = bench.parent / "verification_plan.json"
        expert = bench.parent / "expert_reference_tb.py"
        if bench.is_symlink() or plan_path.is_symlink() or expert.is_symlink():
            return False
        prior_plan = plan_path.read_bytes()
        plan = json.loads(prior_plan)
        if (not isinstance(plan, dict) or plan.get("top") != old_top
                or plan.get("dut_kind") != "generic"
                or plan.get("reference_model_tier") != "hook_unfilled"):
            return False
        from professional_tb_gen import (generate, _native_top_ports,
                                         former_unfilled_native_interface)
        from _design_module_set import module_names_in_text
        modules = set().union(*(module_names_in_text(p.read_text(errors="replace"))
                                for p in files))
        if top in modules and old_top not in modules:
            # Only the identical generated SKIP template can be left out
            # after a root replacement. Verify the selected replacement
            # actually elaborates; a missing dependency is not a new root.
            # Keep the old expert input on disk even if one was authored.
            former_interface = former_unfilled_native_interface(project, old_top, bench, prior_plan)
            if former_interface is None:
                return False
            with tempfile.TemporaryDirectory(prefix="current-professional-") as scratch:
                prior = Path(scratch)
                # Includes/macros can declare a module not seen in the source
                # scan. Keep that former top if the native tool can still
                # elaborate it.
                former, _, _ = _native_top_ports(
                    project, rtl=files, top=old_top, interface_dir=prior / "former")
                if former == old_top:
                    return False
                selected, ports, _ = _native_top_ports(
                    project, rtl=files, top=top, interface_dir=prior / "selected")
                if selected != top or not ports:
                    return False
            if retain_native:
                # Current producer will overwrite the canonical Yosys report.
                # Retain the existing native report in its original owner's
                # bundle for the next invocation; never overwrite it.
                retained = bench.parent / "native_interface.json"
                if bench.parent.is_symlink() or retained.is_symlink():
                    return False
                if retained.exists():
                    if retained.read_bytes() != former_interface:
                        return False
                else:
                    with retained.open("xb") as output:
                        output.write(former_interface)
            return True
        if expert.exists():
            return False
        # Regenerate only into execution-owned scratch. The current producer
        # must exactly reproduce BOTH original files for the old top. A new
        # root, changed interface, changed source meaning or edited test must
        # not silently turn an observed bench into an omitted smoke.
        with tempfile.TemporaryDirectory(prefix="prior-professional-") as scratch:
            prior = Path(scratch)
            generated = generate(project, out_dir=prior, rtl=files, top=old_top,
                                 interface_dir=prior / "native_interface")
            if (generated.get("status") != "PASS"
                    or generated.get("dut_kind") != "generic"
                    or generated.get("reference_model_tier") != "hook_unfilled"
                    or bench.read_bytes() != (prior / bench.name).read_bytes()):
                return False
            regenerated_plan = (prior / plan_path.name).read_bytes()
            if "clock_reset" not in plan:
                # Legacy owner plans did not record this resolved contract.
                # Only the still-elaboratable former root can re-earn the
                # exact original producer bytes from the current source.
                former, ports, _ = _native_top_ports(
                    project, rtl=files, top=old_top,
                    interface_dir=prior / "legacy_native_interface")
                if former != old_top or not ports:
                    return False
                legacy = json.loads(regenerated_plan)
                legacy.pop("clock_reset")
                regenerated_plan = (json.dumps(legacy, indent=2) + "\n").encode()
            return prior_plan == regenerated_plan
    except (OSError, ValueError):
        return False


def simulation(project, directory, tool, commands):
    import verilator_coverage_measure as coverage
    from _sim_results_bridge import parse_junit
    files, top, parameters = inputs(project, tool)
    if files:
        from testbench_gen import emit_unit_tbs
        scenarios = {}
        emitted = emit_unit_tbs(project, top=top, report=scenarios, scaffold=False, case_stated=True)
        if emitted == -2 or scenarios.get("arithmetic_scenario_requests"):
            return commands.result(detail="Declared scenario producer needs author input: "
                                   + json.dumps(scenarios))
    benches = testbenches(project, tool)
    obsolete = ([] if tool.get("testbenches") else
                [bench for bench in benches if _obsolete_professional_bench(
                    project, bench, top, files, retain_native=True)])
    benches = [bench for bench in benches if bench not in obsolete]
    obsolete_detail = (" Prior generated professional bench(es) for another top were retained "
                       "on disk, not selected for current top " + str(top) + ": "
                       + ", ".join(map(str, obsolete))
                       + ". Expert reference input(s) alongside those benches remain untouched;"
                       + " a new root requires its own reference model.") if obsolete else ""
    if files and emitted > 0 and tool.get("testbenches"):
        from testbench_gen import is_unit_tb
        unit_dir = project / "phase2/stage1/sim/tb"
        benches = list(dict.fromkeys([*benches, *(path for pattern in ("*.v", "*.sv")
            for path in sorted(unit_dir.glob(pattern)) if is_unit_tb(path))]))
    if files and not benches:
        from arith_oracle_tb_gen import generate as arithmetic
        from professional_tb_gen import _detect_ic_class
        arithmetic(project, _detect_ic_class(project))
        benches = [bench for bench in testbenches(project, tool) if bench not in obsolete]
    producer_report = project / "reports/phase2/gates/professional_tb.json"
    professional = project / "phase2/stage1/sim_professional" / str(top)
    managed = (professional / "verification_plan.json").is_file() and any(
        bench.parent == professional for bench in benches)
    if files and (not benches or managed or obsolete or (not tool.get("testbenches")
            and (professional / "expert_reference_tb.py").is_file())):
        from professional_tb_gen import generate
        generated = generate(project, rtl=files, top=top)
        producer_report.parent.mkdir(parents=True, exist_ok=True)
        producer_report.write_text(json.dumps({**generated, "status": "INCOMPLETE",
            "reason": generated.get("reason") or "Native functional verification has not completed."}, indent=2) + "\n")
        handoff = generated.get("reference_model_handoff")
        if handoff:
            Path(handoff["artifact_path"]).parent.mkdir(parents=True, exist_ok=True)
            return commands.result(reports=[producer_report], detail=
                "The existing professional testbench producer requires its reference model: "
                + json.dumps(handoff) + obsolete_detail)
        benches = [bench for bench in testbenches(project, tool) if bench not in obsolete]
    if not files or not benches:
        return commands.result(reports=[producer_report] if producer_report.is_file() else [],
            detail="Produced RTL and a program-generated testbench are required." + obsolete_detail)
    silicon_files = files
    files, include_dirs = simulation_sources(project, files, top, benches)
    reports, dats, assertions, native_steps = [], [], [], []
    frontend_failures = set()
    coverage_run = None

    def invoke(argv, cwd):
        nonlocal coverage_run
        from flow_config import design_parameters
        flag = {"verilator": "--top-module", "iverilog": "-s"}.get(Path(argv[0]).name)
        binding = (design_parameters(project, top=str(argv[argv.index(flag) + 1]))
                   if flag in argv else parameters)
        if argv[0] == "verilator":
            if failures is None:
                # Only the coverage-stage tree (+ its .tree.meta.json) is read, by
                # _native_check_counts.measure(). JSON dumps on at level 1, level 3 for
                # V3Coverage alone: --dumpi-tree-json 3 wrote one tree per pass (82 files
                # vs 2 on a 20-line design; hundreds of tens-of-MB files per AES testbench,
                # all copied and re-parsed when the run directory is published).
                argv[1:1] = list(CHECK_TREE_FLAGS)
            argv = [argv[0], *["-I" + str(path) for path in include_dirs
                              if "-I" + str(path) not in argv], *argv[1:]]
        completed, _ = run_hdl_command(commands, argv, binding, frontend_failures, cwd=cwd)
        if argv[0] != "verilator":
            coverage_run = completed
        return ((completed.returncode, completed.stdout, completed.stderr) if completed is not None
                else (127, "", "Native executable is absent."))

    for index, tb in enumerate(benches):
        run = directory / f"testbench_{index + 1}"
        run.mkdir()
        failures = None
        data = None
        coverage_run = None
        simulator = "Icarus"
        measured_verilator = False
        functional_failures = None
        frontend_record = len(commands.records)
        if tb.suffix == ".py":
            if not top or not shutil.which("cocotb-config"):
                return commands.result(reports=reports,
                    detail="Cocotb and the declared top are required." + obsolete_detail)
            import _sim_inout_harness as inout
            try:
                harness_requested = inout.requested(tb)
                functional = cocotb_run(run / "functional", tb, files, top, commands, "icarus", include_dirs,
                                        parameters=parameters, full_suite=True)
            except (OSError, ValueError) as exc:
                return commands.result(reports=reports, detail=str(exc) + obsolete_detail)
            report = run / "functional/results.xml"
            summary = parse_junit(report, testcase_classname=tb.stem)
            elaborated = (run / "functional/build/sim.vvp").is_file()
            if summary and summary["tests"] > 0 and not summary["skipped"]:
                failures = summary["failures"] + summary["errors"]
            try:
                completed = cocotb_run(run / "coverage", tb, files, top, commands, "verilator", include_dirs,
                                       parameters=parameters, full_suite=True)
            except (OSError, ValueError) as exc:
                return commands.result(reports=reports, detail=str(exc) + obsolete_detail)
            coverage_suite = parse_junit(run / "coverage/results.xml", testcase_classname=tb.stem)
            if not harness_requested and not elaborated and coverage_suite and coverage_suite["tests"] > 0:
                simulator, functional = "Verilator", completed
                failures = (coverage_suite["failures"] + coverage_suite["errors"]
                            if not coverage_suite["skipped"] else None)
                frontend_failures.add(frontend_record)
            # For the explicit tri-net harness, two-state coverage is admissible
            # only after the same complete four-state functional run passes.
            # Do not fall back to Verilator as a four-state functional oracle.
            same_suite = (not harness_requested or (elaborated and functional is not None
                and not functional.returncode and completed is not None and not completed.returncode
                and inout.same_passing_suite(report, run / "coverage/results.xml", tb.stem)))
            if (same_suite and coverage_suite and coverage_suite["tests"] > 0
                    and not any(coverage_suite[key] for key in ("failures", "errors", "skipped"))):
                data = run / "coverage/coverage.dat"
            if report.is_file():
                reports.append(report)
            if (run / "coverage/results.xml").is_file():
                reports.append(run / "coverage/results.xml")
            if harness_requested:
                for backend in ("functional", "coverage"):
                    reports.extend(p for p in (run / backend / "inout_native_interface.json",
                                               run / backend / inout.SOURCE) if p.is_file())
        else:
            executable = run / "functional.vvp"
            from flow_config import design_parameters
            bench_top = coverage._tb_top_module(tb)
            binding = design_parameters(project, top=bench_top)
            compiled, _ = run_hdl_command(commands, ["iverilog", "-g2012", "-s", bench_top,
                "-o", executable, *["-I" + str(path) for path in include_dirs], *files, tb],
                binding, frontend_failures)
            elaborated = compiled is not None and compiled.returncode == 0
            functional = (commands.run(["vvp", executable], cwd=tb.parent)
                          if compiled is not None and compiled.returncode == 0 else compiled)
            if functional is not None and compiled is not None and compiled.returncode == 0:
                failures = _simulation_failures(functional.stdout + functional.stderr)
            functional_failures = failures
            try:
                data = coverage.verilate_tb_and_run(list(map(str, files)), str(tb),
                    str(run / "build"), str(run), exec_fn=invoke, build_jobs=min(8, container_cpus()))
                completed = True
            except SystemExit:
                completed = None
            if not elaborated and coverage_run is not None:
                simulator, functional = "Verilator", coverage_run
                frontend_failures.add(frontend_record)
                failures = _simulation_failures(functional.stdout + functional.stderr)
                functional_failures = failures
            if failures is None and coverage_run is not None and data is not None and Path(data).is_file():
                from _native_check_counts import measure
                failures = measure(run / "build", data, tb.resolve(), top, coverage_run.returncode)
                if failures == 0 and re.search(r"(?im)^\s*(?:\*\*\s*)?(?:FATAL|ERROR)\b",
                                             coverage_run.stdout + coverage_run.stderr):
                    failures = None
                measured_verilator = True
                reports.extend(sorted((run / "build").glob("*_coverage.tree.json")))
                reports.extend(sorted((run / "build").glob("*.tree.meta.json")))
                if simulator == "Verilator":
                    functional_failures = failures
        if tb.suffix == ".py":
            functional_failures = failures
        if failures is not None:
            assertions.append(failures)
        execution_only = measured_verilator and simulator == "Icarus"
        coverage_complete = False
        if data is not None and (dat := Path(data)).is_file():
            reports.append(dat)
            # A header alone contributes no points, even if another bench covers the design.
            with dat.open(errors="replace") as stream:
                coverage_complete = any(coverage.COVERAGE_LINE_RE.match(line) for line in stream)
            if coverage_complete:
                dats.append(dat)
        native_steps.extend([
            {"name": simulator + (".Execution" if execution_only else ".Functional"), "ran": functional is not None,
             "exit_code": functional.returncode if functional is not None else None,
             "status": ("FAIL" if functional.returncode or functional_failures
                        else "PASS" if execution_only or functional_failures == 0 else "NOT_MEASURED") if functional is not None else "NOT_MEASURED"},
            {"name": "Verilator.Coverage", "ran": completed is not None,
             "exit_code": (getattr(completed, "returncode", 0) if completed is not None else None),
             "status": "PASS" if coverage_complete and completed is not None and not getattr(completed, "returncode", 0)
                       else "NOT_MEASURED"}])
        if measured_verilator and simulator != "Verilator":
            native_steps.append({"name": "Verilator.Functional", "ran": True,
                "exit_code": coverage_run.returncode,
                "status": "FAIL" if coverage_run.returncode or failures else
                          "PASS" if failures == 0 else "NOT_MEASURED"})
    metrics = {}
    if commands.records and not any(r["exit_code"] for i, r in enumerate(commands.records)
                                   if i not in frontend_failures):
        metrics["simulation_exit_code"] = 0
    if len(assertions) == len(benches):
        metrics["assertion_failures"] = sum(assertions)
    if len(dats) == len(benches):
        merged = directory / "coverage.dat"
        completed = commands.run(["verilator_coverage", "--write", merged, *dats])
        if completed is not None and not completed.returncode and merged.is_file():
            parsed = (coverage.parse_coverage_dat(str(merged)) if len(dats) == 1
                      else coverage.union_coverage_dats(list(map(str, dats))))
            line_map, info = coverage.lcov_line_union([str(merged)], str(directory), exec_fn=invoke)
            if line_map is not None:
                parsed["line_union"] = line_map
                reports.append(Path(info))
            scoped = coverage.scope_totals(parsed, list(map(str, silicon_files)))
            if scoped:
                for category, counts in scoped["totals"].items():
                    if (category != "line" or scoped["line_metric"] == "executable_line_union"
                            or (line_map is not None and counts["total"] == 0)):
                        metrics[f"coverage_{category}_points"] = counts["total"]
                        if counts["total"] > 0:
                            metrics[f"coverage_{category}_pct"] = 100.0 * counts["covered"] / counts["total"]
            reports.append(merged)
    detail = (f"Verilator produced coverage data for {len(dats)} of {len(benches)} testbenches."
              if len(dats) != len(benches) else "")
    result = commands.result(metrics, reports, detail + obsolete_detail)
    result["exit_code"] = next((r["exit_code"] for i, r in enumerate(commands.records)
                                if i not in frontend_failures and r["exit_code"]),
                               0 if commands.records else None)
    result["native_steps"] = native_steps
    return result



def sby_budget_detail(word, config):
    """Why a SymbiYosys task status is not a verdict, or None when it is one.

    TIMEOUT means the run budget ran out; UNKNOWN means the engine did not close
    the proof (an induction step that failed); a cover task's FAIL only says a
    cover was not reached within the task's depth. None of these is a test result.
    """
    options = sby_options(config or "") if config else {"mode": "", "depth": None}
    timeout = re.search(r"(?m)^timeout[ \t]+(\d+)", config or "")
    if word == "TIMEOUT":
        return f"run budget exhausted ({timeout[1] + ' s' if timeout else 'time'}): not a verdict"
    if word == "UNKNOWN":
        return "SymbiYosys returned UNKNOWN (proof not closed within the run budget): not a verdict"
    if word == "FAIL" and options["mode"] == "cover":
        return (f"covers not reached within depth {options['depth'] or 20} (run budget): not a verdict")
    if not word:
        return "SymbiYosys wrote no status: not a verdict"
    return None

_SINGLE_EDGE_FLOPS = {"$dff", "$dffe", "$sdff", "$sdffe", "$sdffce"}


def _clock_model(commands, deck, cwd, task, work):
    """Which SymbiYosys clock model the design's own netlist calls for.

    Yosys builds the deck's own script up to `prep` and reports every cell.
    The single-clock model is SymbiYosys's standard model when every flip-flop
    is a synchronous one clocked by the same clock bit on the same edge, with no
    asynchronous set/reset, latch or memory; otherwise `multiclock on` is kept.
    """
    resolved = commands.run(["sby", "--dumpcfg", deck, *([task] if task else [])], cwd=cwd)
    if resolved is None or resolved.returncode:
        return None, "the task configuration could not be resolved"
    config = resolved.stdout
    script = re.search(r"(?ms)^\[script\]\s*\n(.*?)(?=^\[|\Z)", config)
    files = re.search(r"(?ms)^\[files\]\s*\n(.*?)(?=^\[|\Z)", config)
    if not script or not files:
        return None, "the task has no script or files"
    source = work / "src"
    shutil.rmtree(work, ignore_errors=True)
    source.mkdir(parents=True)
    for line in files[1].splitlines():
        words = line.split()
        if not words:
            continue
        origin = Path(words[-1]) if Path(words[-1]).is_absolute() else Path(cwd) / words[-1]
        target = source / (words[0] if len(words) > 1 else Path(words[0]).name)
        target.parent.mkdir(parents=True, exist_ok=True)
        if origin.is_file():
            shutil.copyfile(origin, target)
    lines = []
    for line in script[1].splitlines():
        if re.match(r"\s*prep\b", line):
            break
        lines.append(line)
    netlist = work / "clock_model.json"
    built = commands.run(["yosys", "-q", "-p", "; ".join([*lines, f"write_json {_word(netlist)}"])], cwd=source)
    if built is None or built.returncode or not netlist.is_file():
        return None, "Yosys could not build the deck's netlist"
    return clock_model_of_netlist(json.loads(netlist.read_text()).get("modules", {}))



def _number(value):
    """A Yosys parameter as a number: JSON carries it as an int or as a bit
    string whose width varies (`"1"` and `"000…0001"` are the same value)."""
    if isinstance(value, int):
        return value
    text = str(value).strip()
    return int(text, 2) if text and set(text) <= {"0", "1"} else text


def clock_model_of_netlist(modules):
    """Single-clock (True) or multiclock (False), and the deciding reason."""
    # SymbiYosys with `multiclock off` runs `async2sync` and then
    # `formalff -clk2ff`, which "replaces all clocked flip-flops with $ff
    # cells that use the implicit global clock" and "assumes, without
    # checking, that the design uses a single global clock"; one solver step
    # is one clock edge. `multiclock on` runs `clk2fflogic` instead and keeps
    # the clock a signal. The two models agree only when every condition
    # below holds; each refusal names the condition that decided.
    cells = [cell for module in modules.values() for cell in module.get("cells", {}).values()]
    driven = {bit for cell in cells for port, bits in cell.get("connections", {}).items()
              if cell.get("port_directions", {}).get(port) == "output" for bit in bits}
    clocks, other, checks = set(), set(), []
    for cell in cells:
        kind = cell["type"]
        if kind in _SINGLE_EDGE_FLOPS:
            clocks.add((tuple(cell["connections"]["CLK"]), _number(cell["parameters"].get("CLK_POLARITY"))))
        elif kind in {"$check", "$assert", "$assume", "$cover", "$live", "$fair"}:
            checks.append(cell)
        elif (re.search(r"ff|dlatch|\$sr$|\$mem|anyinit", kind, re.I) and not kind.startswith("$_")) or (
                kind.startswith("$_") and re.search(r"FF|LATCH|SR_", kind)):
            other.add(kind)
    if other:
        # (2) global-clock ($ff, $anyinit: e.g. step counters), asynchronous,
        # latch or memory state is modelled differently by async2sync/clk2ff.
        return False, "condition 2: cells " + ", ".join(sorted(other)) + " need the multiclock model"
    if len(clocks) > 1:
        return False, f"condition 1: {len(clocks)} distinct clock/edge pairs drive flip-flops"
    if not clocks:
        return True, "no flip-flop"
    (clock, polarity), = clocks
    if any(not isinstance(bit, int) or bit in driven for bit in clock):
        return False, "condition 6: the clock is constant or generated by logic, not a primary input"
    for cell in checks:
        flavor = cell.get("parameters", {}).get("FLAVOR", cell["type"][1:])
        if str(flavor).strip() in {"live", "fair"}:
            return False, f"condition 4: a {flavor} property needs the multiclock model"
        trigger = cell.get("connections", {}).get("TRG", [])
        enabled = _number(cell.get("parameters", {}).get("TRG_ENABLE", 1 if trigger else 0))
        if enabled and (tuple(trigger) != clock or _number(cell["parameters"].get("TRG_POLARITY")) != polarity):
            return False, "condition 4: a property is triggered by another event than the flip-flop clock edge"
    clock_bits = set(clock)
    for cell in cells:
        directions = cell.get("port_directions", {})
        for port, bits in cell.get("connections", {}).items():
            if port in {"CLK", "TRG"} or directions.get(port) == "output":
                continue
            if clock_bits.intersection(bit for bit in bits if isinstance(bit, int)):
                # (3)/(5) a cell, property or assumption that reads the clock as
                # a value; in the single-clock model the clock is not a signal.
                return False, f"condition 3: the clock is read as data by a {cell['type']} cell"
    return True, ("every flip-flop and property is on one primary-input clock edge; no asynchronous, "
                  "latch, memory or global-clock state; the clock is not read as data")


@dataclass
class _FormalTaskEvidence:
    subject: dict
    statuses: list = field(default_factory=list)
    covers: list = field(default_factory=list)
    reports: list = field(default_factory=list)
    required: list = field(default_factory=list)
    observed: list = field(default_factory=list)
    native_steps: list = field(default_factory=list)
    scope: list = field(default_factory=list)
    proof_scopes: list = field(default_factory=list)
    frontend_failures: set = field(default_factory=set)
    unmodeled_inputs: set = field(default_factory=set)
    binding_gaps: dict = field(default_factory=dict)
    accounted: list = field(default_factory=list)


def _single_slot_sby(config):
    """Keep multi-process and time-limited tasks on their original SBY budget."""
    options = sby_options(config)
    if len(options["engines"]) != 1:
        return False
    if re.search(r"(?m)^\s*(?:timeout|autotune)\b|^\[autotune\]", config):
        return False
    engine = options["engines"][0].split()
    return (options["mode"] == "prove" and engine == ["abc", "pdr"]
            or options["mode"] in {"bmc", "cover"} and engine[0] == "smtbmc")


def formal(project, directory, tool, commands):
    from formal_property_run import (
        _ensure_expert_observers_bound, _model_texts, frontend_aborted_the_read,
    )
    from formal_harness_gen import _resolve_top

    authored = {}
    from flow_config import design_parameters, native_parameters
    from formal_property_run import bind_sby_parameters, rebind_sby_project_paths, sby_parameter_binding
    declared_top = _resolve_top([], tool.get("top"), project)
    runtime_file = project / "work/flow/native_overrides.json"
    runtime_parameters = native_parameters(json.loads(runtime_file.read_text()) if runtime_file.is_file() else {})
    configured = tool.get("properties", [])
    paths = [Path(p) if Path(p).is_absolute() else project / p for p in configured]
    kept = []
    if not paths:
        paths = sorted((project / "phase2/stage1/formal").glob("*.sby"))
        # The expert fragment answers this step's authoring request. Only a
        # harness and deck generated while it exists include it and run its own
        # tasks, so a rerun regenerates them when no deck runs it yet (stages
        # it AND includes it).
        from formal_property_run import deck_runs_expert_fragment
        fragment = project / "phase2/stage1/formal/formal_expert_properties.svh"
        if fragment.is_file() and not any(deck_runs_expert_fragment(path, fragment.parent) for path in paths):
            kept, paths = paths, []
    if not paths:
        from _rtl_include_hub import macro_headers_first
        from formal_harness_gen import generate
        from formal_property_run import (
            _stage_include_headers, emit_invariant_sby, parse_harness_pragmas,
        )
        files, top, parameters = inputs(project, tool)
        files = macro_headers_first(files)
        authored = generate(project=project, top=top, rtl=files)
        report = directory / "formal_authoring.json"
        report.write_text(json.dumps(authored, indent=2) + "\n")
        harness = Path(authored["harness_path"]) if authored.get("harness_path") else None
        if harness and harness.is_file():
            # The included expert fragment may declare the tasks and execution
            # budgets its own properties need (`// @task ...`).
            fragment = harness.parent / "formal_expert_properties.svh"
            pragmas = parse_harness_pragmas(harness.read_text())
            expert = parse_harness_pragmas(fragment.read_text() if fragment.is_file() else "")
            tasks = pragmas["tasks"]
            if expert["tasks"]:
                # The fragment's tasks are added beside the harness's own (or the
                # default prove/bmc), so a fragment task that does not close
                # cannot take away what the existing tasks prove.
                own = tasks or [{"name": "prove", "mode": "prove", "depth": None, "defines": ""},
                                {"name": "bmc", "mode": "bmc", "depth": None, "defines": ""}]
                names = {task["name"] for task in expert["tasks"]}
                tasks = [task for task in own if task["name"] not in names] + expert["tasks"]
            path = harness.with_suffix(".sby")
            headers = _stage_include_headers([*files, harness], harness.parent,
                                             already=[file.name for file in files])
            path.write_text(emit_invariant_sby(list(map(str, files)), str(harness),
                authored["harness_module"], pragmas["connects"] + expert["connects"],
                pragmas["chparams"] + expert["chparams"], tasks=tasks or None,
                include_files=[str(harness.parent / name) for name in headers]))
            paths = [path]
        # Clock-domain crossings: protocol properties in their own multiclock
        # deck beside the harness (none for one clock domain).
        import cdc_signoff
        formal_dir = project / "phase2/stage1/formal"
        formal_dir.mkdir(parents=True, exist_ok=True)
        protocol = cdc_signoff.protocol_deck(project, formal_dir, files, top, parameters, directory,
                                                route_target=tool.get("route_target"))
        if protocol is not None:
            paths.append(protocol)
        paths += [path for path in kept if path not in paths]
    if not paths or any(not path.is_file() for path in paths):
        return commands.result(detail="The owner program has not emitted a native formal .sby input.")
    deck_names = Counter(path.name for path in paths)
    statuses, covers, reports, required, observed, native_steps, scope, proof_scopes = [], [], [], [], [], [], [], []
    frontend_failures = set()
    binding_gaps = {}
    accounted = []
    clock_models = []

    def cover_model(output, key, options, commands, task_parameters, evidence, *, inspect_only=False):
        model, cells = output / "model/design.il", output / "model/cover_inputs.json"
        if not model.is_file():
            evidence.native_steps.append({"name": key + ".Cover.Input", "ran": False,
                "exit_code": None, "status": "NOT_MEASURED", "detail": "The native formal model is absent."})
            return None
        parameter_view = output / "model/parameter_values.il"
        parameter_command = (f"write_rtlil -readable {_word(parameter_view)}; "
                             if task_parameters else "")
        compiled = commands.run(["yosys", "-Q", "-T", "-p",
            f"read_rtlil {_word(model)}; {parameter_command}write_json {_word(cells)}"])
        evidence.reports.append(cells)
        if compiled is None or compiled.returncode or not cells.is_file():
            evidence.native_steps.append({"name": key + ".Cover.Input", "ran": compiled is not None,
                "exit_code": compiled.returncode if compiled is not None else None, "status": "NOT_MEASURED"})
            return None
        if task_parameters:
            binding = sby_parameter_binding(output, task_parameters)
            evidence.reports.extend([parameter_view, *map(Path, binding["references"])])
            if not binding["matched"]:
                evidence.binding_gaps[key] = binding
                return None
        conditional, assertions, explicit, subjects = [], 0, 0, set()
        modules = json.loads(cells.read_text())["modules"]
        missing = []
        for module, body in modules.items():
            for kind in ("anyseq", "anyconst"):
                free = {bit for cell in body.get("cells", {}).values() if cell["type"] == "$" + kind
                        for bit in cell["connections"].get("Y", []) if isinstance(bit, int)}
                if kind == "anyseq":
                    free.update(bit for port in body.get("ports", {}).values() if port["direction"] == "input"
                                for bit in port["bits"])
                for name, wire in body.get("netnames", {}).items():
                    if str(wire.get("attributes", {}).get(kind, 0)).strip("0"):
                        lost = sum(bit not in free for bit in wire["bits"])
                        if lost:
                            missing.append(f"{module}.{name}: {lost}/{len(wire['bits'])} {kind} bits lack native free-input drivers")
        if missing:
            detail = "Native formal model lost declared free inputs: " + "; ".join(missing)
            evidence.unmodeled_inputs.add(key)
            evidence.scope.append(detail)
            evidence.native_steps.append({"name": key + ".Cover.Input", "ran": True,
                "exit_code": compiled.returncode, "status": "NOT_MEASURED", "detail": detail})
            return None
        for module, body in modules.items():
            for name, cell in body.get("cells", {}).items():
                if cell["type"] == "$scopeinfo" and "." not in name:
                    subject = cell.get("attributes", {}).get("module")
                    if subject:
                        subjects.add(subject)
                kind = (cell.get("parameters", {}).get("FLAVOR") if cell["type"] == "$check"
                        else cell["type"].removeprefix("$"))
                if kind == "assert":
                    assertions += 1
                    if cell["connections"].get("EN") != ["1"]:
                        conditional.append(module + "/" + name)
                elif kind == "cover":
                    explicit += 1
        if inspect_only:
            return explicit
        evidence.proof_scopes.append({"task": key, "harness_modules": sorted(modules), "subjects": sorted(subjects),
            "proves_declared_top": (authored.get("proves_declared_top") is True if authored else
                                    bool(declared_top and declared_top in subjects))})
        evidence.scope.append(f"{key}: {assertions} native assertions, {len(conditional)} conditional enables, {explicit} existing covers.")
        if not conditional and not explicit:
            return assertions
        selected, deck = output / "cover_inputs.txt", output / "cover.sby"
        selected.write_text("\n".join(conditional) + "\n")
        # chformal copies $check attributes to the generated enable cover.
        parent_tags = "setattr -unset vibeic_enable_parent\n" + "".join(
            f"setattr -set vibeic_enable_parent {index} {target}\n"
            for index, target in enumerate(conditional, 1))
        native_options = re.sub(r"(?m)^mode[ \t]+\S+[ \t]*$", "mode cover", options)
        native_options = re.sub(r"(?m)^aigsmt[ \t]+[^\n]*\n?", "", native_options)
        deck.write_text("[options]\n" + native_options + "\n[engines]\nsmtbmc yices\n"
            "[script]\nread_rtlil design.il\n"
            + (parent_tags + "select -read cover_inputs.txt\nchformal -assert -coverenable\nselect *\n" if conditional else "")
            + "[files]\ndesign.il " + str(model) + "\ncover_inputs.txt " + str(selected) + "\n")
        destination = output / "cover"
        result = commands.run(["sby", "-f", "-d", destination, deck], cwd=output)
        status_file = destination / "status"
        words = status_file.read_text().split() if status_file.is_file() else []
        status = words[0] if words else ""
        evidence.covers.append(status)
        evidence.required.append(key + ":cover")
        cover_config = destination / "config.sby"
        budget = sby_budget_detail(status, cover_config.read_text() if cover_config.is_file() else deck.read_text())
        if status == "PASS":
            evidence.observed.append(key + ":cover")
        evidence.native_steps.append({"name": key + ".Cover", "ran": result is not None,
            "exit_code": result.returncode if result is not None else None,
            "status": status if status == "PASS" else "NOT_MEASURED",
            **({"detail": budget, "unqualified_native_status": status} if budget else {}),
            **evidence.subject, "mode": "cover",
            "model": str(cells), "status_file": str(status_file),
            "property_xml": str(destination / "cover.xml")})
        evidence.reports.extend([cells, selected, deck, *sorted(destination.rglob("status"))])
        return assertions

    def run_task(source, deck_name, deck_path, task, output, task_source, task_args, task_parameters, commands):
        key = f"{deck_name}:{task}"
        evidence = _FormalTaskEvidence(subject={"deck": deck_name, "deck_path": deck_path, "task": task})
        evidence.required.append(key)
        first_read = len(commands.records)
        completed = commands.run(["sby", "-f", "-d", output, task_source, *task_args], cwd=source.parent)
        if completed is None:
            return None
        config = output / "config.sby"
        if config.is_file() and frontend_aborted_the_read(
                completed.stdout + completed.stderr, can_stage_includes=True):
            body = config.read_text()
            original_body = body
            reads = list(re.finditer(r"(?m)^read_verilog[ \t]+-formal[ \t]+-sv[ \t]+([^\n]+)", body))
            converted = None
            read_error = ""
            if len(reads) == 1:
                arguments = shlex.split(reads[0][1])
                argv = ["sv2v", "--exclude=Assert", "--exclude=SeverityTask",
                        "-DFORMAL", "-DYOSYS", "-I.", *arguments]
                converted = commands.run(argv, cwd=output / "src")
                # Let sv2v select the active branch. Only a direct miss from a
                # compilation unit can locate a supplied tree. Never promote a
                # nested header's directory or flatten files into SBY's src/.
                if converted is not None and converted.returncode:
                    miss = re.search(r'Could not find file "([^"]+)", included from "([^"]+)"',
                                     converted.stderr or converted.stdout)
                    header = Path(miss[1]) if miss and miss[2] in arguments else None
                    if header and not header.is_absolute() and ".." not in header.parts:
                        # Only the requested file can supply its root, never a sibling.
                        depth = len(header.parts)
                        matches = set()
                        for path in staged_rtl_sources(project):
                            relative = path.relative_to(project / "input").parts[1:]
                            if relative[-depth:] == header.parts and path.is_file():
                                matches.add(path.parents[depth - 1])
                        if (source.parent / header).is_file():
                            matches.add(source.parent)
                        if len(matches) == 1:
                            converted = commands.run([*argv, f"-I{matches.pop()}"], cwd=output / "src")
                if converted is not None and converted.returncode:
                    read_error = next(iter((converted.stderr or converted.stdout).strip().splitlines()), "")
            if converted is not None and converted.returncode == 0:
                lowered = output / "sv_frontend.v"
                lowered.write_text(converted.stdout)
                body = body[:reads[0].start()] + "read_verilog -formal -sv " + _word(lowered) + body[reads[0].end():]
                body = body.replace("[files]\n", "[files]\n" + str(lowered) + "\n", 1)
                retry = output / "sv_frontend.sby"
                retry.write_text(body)
                destination = output / "sv_frontend"
                retry_index = len(commands.records)
                alternate = commands.run(["sby", "-f", "-d", destination, retry], cwd=source.parent)
                if alternate is not None:
                    evidence.frontend_failures.update(range(retry_index - first_read))
                    evidence.reports.extend([lowered, retry, output / "status"])
                    output, completed = destination, alternate
            missing_include = converted is not None and "Could not find file" in converted.stdout + converted.stderr
            if len(reads) == 1 and not missing_include and not (output / "model/design.il").is_file():
                top_match = re.search(r"(?m)^(?:prep|hierarchy)\b[^\n]*[ \t]-top[ \t]+(\S+)", original_body)
                # Delays are ignored as read_verilog ignores them (OpenTitan's
                # ASSERT_INIT_NET waits #1ps in an initial block).
                native_read = "read_slang --single-unit --no-synthesis-define --ignore-timing -DFORMAL "
                if top_match:
                    native_read += "--top " + top_match[1] + " "
                native_read += "-I " + _word(config.parent / "src") + " "
                free_inputs = ("\nsetundef -undriven -anyseq a:anyseq>0"
                               "\nsetundef -anyseq a:anyseq>0 %ci1 t:$buf %i"
                               "\nsetundef -undriven -anyconst a:anyconst>0"
                               "\nsetundef -anyconst a:anyconst>0 %ci1 t:$buf %i")
                # The deck's own defines first; if they select YOSYS macro
                # bodies that slang cannot elaborate, the standard bodies once.
                attempts = [("slang_frontend", reads[0][1])]
                if _without_yosys_define(reads[0][1]) != reads[0][1].rstrip():
                    attempts.append(("slang_frontend_standard", _without_yosys_define(reads[0][1])))
                for name, arguments in attempts:
                    retry = config.parent / f"{name}.sby"
                    retry.write_text(original_body[:reads[0].start()] + native_read + arguments
                                     + free_inputs + original_body[reads[0].end():])
                    destination = config.parent / name
                    retry_index = len(commands.records)
                    alternate = commands.run(["sby", "-f", "-d", destination, retry], cwd=source.parent)
                    if alternate is None:
                        break
                    evidence.frontend_failures.update(range(retry_index - first_read))
                    evidence.reports.extend([retry, output / "status"])
                    output, completed = destination, alternate
                    if (output / "model/design.il").is_file():
                        break
            if not (output / "model/design.il").is_file():
                errors = [line for line in (completed.stdout + completed.stderr).splitlines()
                          if "ERROR:" in line or "error:" in line or "Source line " in line]
                evidence.scope.append(" ".join(part for part in [read_error, *errors[:2]] if part))
        native = sorted(output.rglob("status"))
        config = output / "config.sby"
        word = (output / "status").read_text().strip().split() if (output / "status").is_file() else []
        status = word[0] if word else ""
        mode = ""
        body = ""
        if config.is_file():
            body = config.read_text()
            mode_match = re.search(r"^mode\s+(\S+)\s*$", body, re.M)
            mode = mode_match[1] if mode_match else ""
        budget = None if status in {"PASS", "FAIL"} else sby_budget_detail(
            status, config.read_text() if config.is_file() else "")
        row = {"name": f"SymbiYosys.{key if deck_names[source.name] > 1 else task}", "ran": True,
               "exit_code": completed.returncode,
               "status": status if status in {"PASS", "FAIL"} else "NOT_MEASURED",
               **({"detail": budget} if budget else {}),
               **evidence.subject, "mode": mode,
               "model": str(output / "model/cover_inputs.json"),
               "status_file": str(output / "status"),
               "property_xml": next((str(path) for path in sorted(output.glob("*.xml"))), None)}
        evidence.native_steps.append(row)
        if status == "PASS" and mode not in {"prove", "bmc", "cover", "live", "prep"}:
            status = row["status"] = "NOT_MEASURED"
            row["detail"] = "The native task configuration does not specify a valid SBY mode."
        if mode in {"prove", "bmc"}:
            options = re.search(r"(?ms)^\[options\]\s*\n(.*?)(?=^\[|\Z)", body)
            assertions = cover_model(output, key, options[1] if options else "mode cover\n",
                                     commands, task_parameters, evidence)
            if assertions is None and (status == "PASS" or key in evidence.unmodeled_inputs):
                status = "NOT_MEASURED"
                row["status"] = status
                row["detail"] = ("The native model lacks declared free inputs." if key in evidence.unmodeled_inputs
                                 else "The native formal model's cover targets could not be read.")
            if key in evidence.binding_gaps:
                row["unqualified_native_status"] = word[0] if word else ""
                row["parameter_binding"] = evidence.binding_gaps[key]
                status = row["status"] = "NOT_MEASURED"
                row["detail"] = "The native proof model does not retain the selected parameter values."
                evidence.scope.append(row["detail"])
            if status == "PASS" and assertions == 0:
                status = row["status"] = "NOT_MEASURED"
                row["detail"] = "The native proof model contains no assertions."
            if mode == "prove":
                evidence.statuses.append(status)
        elif mode == "cover":
            if status == "FAIL":
                row.update(status="NOT_MEASURED", unqualified_native_status="FAIL",
                           detail=sby_budget_detail("FAIL", body))
            targets = cover_model(output, key, "", commands, task_parameters, evidence, inspect_only=True)
            if status == "PASS" and targets == 0:
                status = row["status"] = "NOT_MEASURED"
                row["detail"] = "The native cover model contains no cover targets."
            if key in evidence.unmodeled_inputs:
                status = "NOT_MEASURED"
                row["status"] = status
                row["detail"] = "The native model lacks declared free inputs."
            if key in evidence.binding_gaps:
                row["unqualified_native_status"] = word[0] if word else ""
                row["parameter_binding"] = evidence.binding_gaps[key]
                status = row["status"] = "NOT_MEASURED"
                row["detail"] = "The native proof model does not retain the selected parameter values."
            evidence.covers.append(status)
        evidence.accounted.append({"task": key, "deck": deck_path, "task_name": task, "qualified_status": row["status"],
                          "output": output, "model": output / "model/cover_inputs.json",
                          "config": config.read_text() if config.is_file() else ""})
        if status in {"PASS", "FAIL"}:
            evidence.observed.append(key)
        evidence.reports.extend(native)
        return evidence

    prepared_tasks = []
    cpu_budget = container_cpus()

    def in_slot(prepared):
        output, run_task, _ = prepared
        task_log_dir = output.with_name(output.name + "_commands")
        task_log_dir.mkdir(exist_ok=True)
        task_commands = Commands(task_log_dir, sby_jobs=1)
        return run_task(task_commands), task_commands

    def collect(evidence, task_commands, offset):
        if task_commands is not commands:
            commands.records.extend(task_commands.records)
            commands.seconds += task_commands.seconds
        if evidence is None:
            return False
        frontend_failures.update(offset + idx for idx in evidence.frontend_failures)
        statuses.extend(evidence.statuses)
        covers.extend(evidence.covers)
        reports.extend(evidence.reports)
        required.extend(evidence.required)
        observed.extend(evidence.observed)
        native_steps.extend(evidence.native_steps)
        scope.extend(evidence.scope)
        proof_scopes.extend(evidence.proof_scopes)
        accounted.extend(evidence.accounted)
        binding_gaps.update(evidence.binding_gaps)
        return True

    def finish_tasks():
        # Keep each deck's authored engine scheduling for tasks that may use more
        # than one slot internally. Single-slot tasks use disjoint SBY workdirs.
        for parallel, group in groupby(prepared_tasks, key=lambda prepared: prepared[-1]):
            batch = list(group)
            if parallel and min(cpu_budget, len(batch)) > 1:
                with ThreadPoolExecutor(max_workers=min(cpu_budget, len(batch))) as pool:
                    for evidence, task_commands in pool.map(in_slot, batch):
                        if not collect(evidence, task_commands, len(commands.records)):
                            return False
            else:
                for _, run_task, _ in batch:
                    offset = len(commands.records)
                    if not collect(run_task(commands), commands, offset):
                        return False
        return True

    for index, source in enumerate(paths):
        deck_path = source.relative_to(project).as_posix() if source.is_relative_to(project) else str(source)
        deck_name = deck_path if deck_names[source.name] > 1 else source.name
        native_source = source
        rebound = rebind_sby_project_paths(source.read_text(), project)
        if rebound != source.read_text():
            native_source = directory / f"native_input_{index + 1}.sby"
            native_source.write_text(rebound)
            reports.append(native_source)
        model_text = _model_texts(native_source, source.parent, None)
        _ensure_expert_observers_bound(native_source, source.parent,
                                      harness_text=model_text)
        body = native_source.read_text()
        bind_parameters = runtime_parameters or (project / "phase1/generated_docs/L8_RTL_CONSTANTS.json").is_file()
        body = expand_sby(body)
        if "$global_clock" in model_text and not re.search(r"(?m)^(?:\w+:[ \t]*)?multiclock[ \t]+", body):
            body = body.replace("[options]\n", "[options]\nmulticlock on\n", 1)
        if body != native_source.read_text():
            native_source = directory / f"native_input_{index + 1}.sby"
            native_source.write_text(body)
            if native_source not in reports:
                reports.append(native_source)
        listing = commands.run(["sby", "--dumptasks", native_source], cwd=source.parent)
        if listing is None:
            finish_tasks()
            return commands.result(reports=reports, detail="SymbiYosys is unavailable.")
        if listing.returncode:
            finish_tasks()
            result = commands.result(reports=reports, detail="SymbiYosys could not read its task input.")
            result["native_steps"] = [*native_steps, {"name": "SymbiYosys.Input", "ran": True,
                "exit_code": listing.returncode, "status": "NOT_MEASURED"}]
            return result
        if "$global_clock" not in model_text and re.search(r"(?m)^(?:\w+:[ \t]*)?multiclock[ \t]+on", body):
            first_probe = len(commands.records)
            # Every task reads its own sources and defines; the deck qualifies
            # only when each task's netlist does.
            single, reason = True, ""
            for number, probe_task in enumerate(listing.stdout.split() or [""]):
                single, reason = _clock_model(commands, native_source, source.parent, probe_task,
                                              directory / f"clock_model_{index + 1}_{number + 1}")
                if not single:
                    reason = (f"task {probe_task}: " if probe_task else "") + reason
                    break
            frontend_failures.update(range(first_probe, len(commands.records)))
            clock_models.append({"deck": deck_name, "model": "single-clock" if single else "multiclock",
                                 "reason": reason})
            scope.append(f"{deck_name}: {'single-clock' if single else 'multiclock'} model ({reason}).")
            if single:
                body = re.sub(r"(?m)^(?:\w+:[ \t]*)?multiclock[ \t]+on[ \t]*\n", "", body)
                native_source = directory / f"native_input_{index + 1}.sby"
                native_source.write_text(body)
                if native_source not in reports:
                    reports.append(native_source)
        unresolved_task = None
        tasks = listing.stdout.split() or [""]
        for task_index, task in enumerate(tasks):
            task_source = native_source
            task_args = [task] if task else []
            task_parameters = {}

            def selected_parameters(top):
                parameters = design_parameters(project, top=top)
                if parameters:
                    task_parameters[top] = parameters
                return parameters

            resolved = None
            if bind_parameters or (cpu_budget > 1 and (len(tasks) > 1 or len(paths) > 1)):
                lookup = len(commands.records)
                resolved = commands.run(["sby", "--dumpcfg", native_source, *task_args], cwd=source.parent)
            if bind_parameters:
                if resolved is None or resolved.returncode:
                    unresolved_task = {"name": "SymbiYosys.Input", "ran": resolved is not None,
                        "exit_code": resolved.returncode if resolved is not None else None, "status": "NOT_MEASURED"}
                    break
                task_source = directory / f"native_input_{index + 1}_{task_index + 1}.sby"
                task_source.write_text(bind_sby_parameters(resolved.stdout,
                    selected_parameters, native=runtime_parameters, capture_parameters=True))
                reports.append(task_source)
                task_args = []
            elif resolved is not None and resolved.returncode:
                # This lookup only decides whether the task can share CPU slots.
                frontend_failures.add(lookup)
            output = directory / f"proof_{index + 1}_{task_index + 1}"
            parallel = resolved is not None and not resolved.returncode and _single_slot_sby(resolved.stdout)
            invocation = partial(run_task, source, deck_name, deck_path, task, output,
                                 task_source, task_args, task_parameters)
            prepared_tasks.append((output, invocation, parallel))

        if unresolved_task:
            finish_tasks()
            result = commands.result(reports=reports, detail="SymbiYosys could not resolve its task input.")
            result["native_steps"] = [*native_steps, unresolved_task]
            return result
    if not finish_tasks():
        return commands.result(reports=reports, detail="SymbiYosys is unavailable.")
    from formal_x_after_reset import KEY, prove as prove_x_after_reset
    # The security rows count only their own property decks; the generic RTL
    # reset proof is the formal verification row's measurement.
    known = (prove_x_after_reset(project, directory, commands, lambda: inputs(project, tool))
             if tool.get("x_after_reset", True) else {"row": None, "reports": [], "detail": ""})
    if known["detail"]:
        scope.append(known["detail"])
    reports.extend(known["reports"])
    if known["row"] is not None:
        native_steps.append(known["row"])
        required.append(KEY)
        statuses.append(known["row"]["status"])
        if known["row"]["status"] in {"PASS", "FAIL"}:
            observed.append(KEY)
    metrics = {}
    if statuses and all(word in {"PASS", "FAIL"} for word in statuses):
        metrics["unproved_required_properties"] = sum(word == "FAIL" for word in statuses)
    if covers and all(word in {"PASS", "FAIL"} for word in covers):
        # SymbiYosys's cover FAIL is bounded by the task depth: an observation,
        # never proof that a property is vacuous.
        metrics["cover_tasks_not_reached_within_depth"] = sum(word == "FAIL" for word in covers)
    if required and all(row["status"] in {"PASS", "FAIL"} for row in native_steps):
        metrics["proof_partition_coverage"] = {"required": required, "observed": observed}
    from formal_accounting import account, metrics as accounting_metrics, summary as accounting_summary
    import formal_nonvacuity
    accounting = account(project, accounted)
    # A must-prove requirement is credited only when a design mutant falsifies
    # its bound assertion (formal_nonvacuity); the control's own SBY records
    # are measurements of the mutants, not of the design.
    try:
        rtl_files = inputs(project, tool)[0]
    except Exception:  # noqa: BLE001 -- no RTL to mutate: nothing is credited
        rtl_files = []
    controls = formal_nonvacuity.run(commands, directory, accounting, accounted, rtl_files)
    if controls:
        frontend_failures.update(index for result in controls.values() for index in result["records"])
        reports.append(formal_nonvacuity.report(controls, directory / "formal_mutation_control.json"))
        scope.append("Mutation control: " + "; ".join(
            f"{key[2]} {'falsified by a design mutant' if result['falsified'] else 'not falsified (NOT_MEASURED)'}"
            f" ({result['mutations']} mutants, SBY {result.get('native_status') or 'not run'}"
            f"{'; ' + result['antecedent']['detail'] if result.get('antecedent') else ''})"
            for key, result in controls.items()) + ".")
    accounting = account(project, accounted, controls)
    accounting["clock_models"] = clock_models
    try:
        declared = json.loads((project / "phase2/stage1/formal/cdc_protocol_obligations.json").read_text())
    except (OSError, ValueError):
        declared = {}
    if declared.get("environment_contracts") or declared.get("environment_contract_refusal"):
        import environment_contracts
        accounting["environment_contracts"] = declared.get("environment_contracts") or []
        if declared.get("environment_contract_refusal"):
            accounting["environment_contract_refusal"] = declared["environment_contract_refusal"]
            scope.append("CDC protocol proof not formed: " + declared["environment_contract_refusal"] + ".")
        else:
            scope.append("Assumed declared environment contracts (input/verification[/<route>]/environment_contracts.json): "
                         + "; ".join(map(environment_contracts.describe, accounting["environment_contracts"])) + ".")
    accounting_report = directory / "formal_accounting.json"
    accounting_report.write_text(json.dumps(accounting, indent=2, default=str, ensure_ascii=False) + "\n")
    metrics.update(accounting_metrics(accounting))
    scope.append(accounting_summary(accounting))
    cover_detail = ("Native SBY cover tasks use existing covers and conditional assertion enables." if covers else
        "No native cover targets were present; no vacuity count is reported."
        if scope and not any(row["name"].endswith(".Cover.Input") for row in native_steps) else
        "Native cover target scope is unmeasured.")
    proves_top = bool(proof_scopes) and all(row["proves_declared_top"] for row in proof_scopes)
    scope_report = directory / "formal_scope.json"
    scope_report.write_text(json.dumps({"declared_top": declared_top, "proves_declared_top": proves_top,
        "tasks": proof_scopes, "authoring": {key: authored[key] for key in (
            "top", "declared_top", "descended_to_leaf", "proves_declared_top", "selection") if key in authored},
        "scope": "Properties of the actual harness subjects only; top-level function uses simulation, ISA suites and GLS."}, indent=2) + "\n")
    result = commands.result(metrics, [*reports, scope_report, accounting_report], " ".join([*scope, cover_detail,
        f"proves_declared_top={str(proves_top).lower()}; scope is the actual harness subjects in {scope_report}."]))
    result["exit_code"] = next((r["exit_code"] for i, r in enumerate(commands.records)
                                if i not in frontend_failures and r["exit_code"]),
                               0 if commands.records else None)
    if binding_gaps and not result["exit_code"]:
        result["exit_code"] = 2
    result["native_steps"] = native_steps
    return result


def macro_views(project, directory, tool, commands, route=None):
    """Use the existing pre-netlist macro integration component's own verdict."""
    from ip_integration_check import audit
    from flow_macro_views import produce, read_native_views
    try:
        produced = produce(project, directory, commands, route or {})
    except (OSError, ValueError, ImportError) as exc:
        return {**commands.result(detail=str(exc)), "ran": False, "exit_code": None}
    if produced is not None:
        return produced
    started = time.perf_counter()
    report = audit(project)
    path = directory / "macro_views.json"
    path.write_text(json.dumps(report, indent=2) + "\n")
    ran = report["rc"] != 2
    result = {"ran": ran, "exit_code": report["rc"] if ran else None,
            "metrics": {"macro_count": len(report.get("macros", {}))} if ran else {},
            "reports": [str(path)], "tool_seconds": time.perf_counter() - started,
            "detail": report.get("reason", "Existing macro view-set integration audit; native PV and STA remain separate.")}

    return read_native_views(project, directory, commands, result) if report["rc"] == 0 else result


def physical_state(project, directory, tool, commands, route, *, state=None, config=None):
    """Execute native physical steps on the supplied or previously emitted State."""
    from flow_native_analog_die import _earlier_state, _native, extraction_config

    try:
        if state is None:
            state, config = _earlier_state(project, tool['step'])
        if state is None:
            return commands.result(detail='No earlier native physical State was produced for this physical step.')
        if not config:
            return commands.result(detail='The native State has no accompanying PDK/tool configuration.')
        if 'OpenROAD.RCX' in tool.get('steps', []) and not config.get('RCX_RULESETS'):
            return commands.result(detail='No PDK RCX_RULESETS configured; native parasitic extraction has not run.')
        if 'OpenROAD.STAPostPNR' in tool.get('steps', []) and not config.get('STA_CORNERS'):
            return commands.result(detail='No native STA_CORNERS configured; post-route power analysis has not run.')
        if 'OpenROAD.STAPostPNR' in tool.get('steps', []) and 'odb' not in state:
            from librelane.state import State
            state = State(state, overrides={'odb': None}, metrics=state.metrics)
        if tool["step"] == "candidate_signal_integrity" and "VibeIC.GlitchNoise" in tool.get("steps", []):
            from librelane.common import Path as NativePath, Toolbox
            from librelane.state import DesignFormat, State
            from sdc_environment import complete_input_drivers

            toolbox = Toolbox(str(directory / "tool_tmp"))
            try:
                sdc = complete_input_drivers(state, config, toolbox, directory, commands)
            except (OSError, ValueError, KeyError) as exc:
                return {**commands.result(detail=str(exc)), "ran": False, "exit_code": None}
            if sdc != state.get(DesignFormat.SDC):
                state = State(state, overrides={DesignFormat.SDC: NativePath(sdc)}, metrics=state.metrics)
        if tool["step"] == "final_physical_verification":
            # A selective stream replay can leave an older, still published fill.
            from flow_native_analog_die import _read_json, state_path_for_rows, owned_state_view
            stream_state = state_path_for_rows(project, ["stream_out"])
            fill_state = state_path_for_rows(project, ["metal_density_fill"])
            stream = _read_json(stream_state).get("gds")
            filled = _read_json(fill_state).get("gds")
            # Check actual native Filler input *and output* State from the
            # generated GDS directory, not a path guessed from the current work.
            # A retained fill from a different stream, missing native GDS, or
            # merely inherited unfilled GDS cannot authorize this final row.
            if (not isinstance(stream, str) or not isinstance(filled, str)
                    or stream == filled or str(state.get("gds")) != filled
                    or not owned_state_view(project, "stream_out", stream_state, stream)
                    or not owned_state_view(project, "metal_density_fill", fill_state, filled)
                    or not owned_state_view(project, "metal_density_fill", fill_state,
                                             str(Path(filled).with_name("state_in.json")))
                    or not owned_state_view(project, "metal_density_fill", fill_state,
                                             str(Path(filled).with_name("state_out.json")))
                    or _read_json(Path(filled).with_name("state_in.json")).get("gds") != stream
                    or _read_json(Path(filled).with_name("state_out.json")).get("gds") != filled):
                return commands.result(detail="No finished layout from the current stream_out GDS.")
            # Filler/FillGuidelines publish step-scoped native configs: they
            # do not own the later Magic input-format or tied-port options.
            # Carry only an explicitly present bool from the same current
            # stream's native config. A missing value keeps the existing
            # default; an explicit false is never upgraded.
            stream_config_path = Path(stream_state).with_name("config.json")
            if not owned_state_view(project, "stream_out", stream_state, str(stream_config_path)):
                return commands.result(detail="No native configuration from the current stream_out.")
            stream_config = json.loads(stream_config_path.read_text())
            if not isinstance(stream_config, dict):
                return commands.result(detail="Invalid current stream_out native configuration.")
            preserved = {}
            for key in ("MAGIC_DRC_USE_GDS", "MAGIC_EXT_USE_GDS", "MAGIC_EXT_SHORT_RESISTOR"):
                if key not in stream_config:
                    continue
                value = stream_config[key]
                if type(value) is not bool or (key in config and
                        (type(config[key]) is not bool or config[key] != value)):
                    return commands.result(detail=f"Conflicting or invalid current stream_out native option {key}.")
                preserved[key] = value
            config = {**config, **preserved}
            config = extraction_config(project, tool, route, config)
        result = _native(project, directory, tool, route, state, config)
        preparation = commands.result()
        return {'ran': result['native_ran'], 'exit_code': result.get('exit_code'),
                'metrics': result.get('metrics', {}),
                'reports': [*preparation["reports"], *result.get('outputs', [])],
                'native_steps': result.get('native_steps', []),
                'tool_seconds': preparation["tool_seconds"] + result.get('tool_seconds', 0), 'detail': result['detail']}
    except (ImportError, OSError, ValueError, KeyError) as exc:
        return commands.result(detail=str(exc))


def technology(project, directory, tool, commands):
    from flow109_technology_qualification import execute
    return execute(project, directory)


def physical_declarations(project, directory, tool, commands, route):
    """Evaluate physical declarations; conflicting IC/IP claims fail the row."""
    import _tapeout_declaration as declaration
    from flow_engine import read_json

    answers = read_json(project / "input/step_0_5ic_answers.json")
    operator = answers.get("operator_template") or {}
    if not operator:
        for path in sorted((project / "phase1/generated_docs").glob("L*.json")):
            doc = read_json(path)
            operator = doc.get("operator_template") or doc.get("fields", {}).get("operator_template") or {}
            if operator:
                break
    try:
        if (declaration.bought_slot_hardmacro(project)
                or route["delivery_target"] == "ip_hardmacro" and any(
                    isinstance(operator.get(key), str) and operator[key].strip() for key in ("path", "slot"))):
            raise declaration.DeliveryRouteContradiction(declaration.BOUGHT_SLOT_HARDMACRO_MESSAGE)
        die_owed = declaration.die_outputs_owed(project)
        pads_owed = declaration.requests_pad_ring(project)
    except declaration.DeliveryRouteContradiction as exc:
        return {"ran": True, "exit_code": 1, "detail": str(exc)}
    if route["delivery_target"] == "ip_hardmacro":
        return {"ran": True, "exit_code": 0,
                "metrics": {"slot_owed": False, "pad_ring_owed": False, "die_outputs_owed": False},
                "detail": "Pure hard IP owes no shuttle slot, pad ring or die outputs."}
    import _submission_template as submission
    from die_finishing_gen import PROVIDER_TARGET_REL, _provider_slot_inputs

    recommendation = None
    if (project / PROVIDER_TARGET_REL).is_file():
        try:
            operator = _provider_slot_inputs(project, operator)
        except (OSError, ValueError) as exc:
            return {"ran": False, "exit_code": None, "detail": str(exc)}
    slots = sorted((project / declaration.SLOTS_REL).glob("*.yaml")) + sorted(
        (project / declaration.SLOTS_REL).glob("*.yml"))
    template = operator.get("path")
    if not template and not slots:
        return {"ran": True, "exit_code": 0,
                "metrics": {"operator_template_present": False, "slot_files": 0,
                            "die_outputs_owed": die_owed, "pad_ring_owed": pads_owed},
                "detail": "No operator template or slots supplied; generate die and pads from design documents and the PDK."}
    selected_slot = operator.get("slot")
    if (project / PROVIDER_TARGET_REL).is_file() and not selected_slot:
        from flow_chip_inputs import recommend_provider_slot

        path = Path(template)
        root = path if path.is_absolute() else project / path
        records, scan = submission.discover_slots(root)
        for unreadable in scan["unparsable"]:
            records.append({"slot": Path(unreadable["file"]).stem,
                            "source_file": unreadable["file"], "die_area": None,
                            "unreadable_reason": unreadable["reason"]})
        if scan["truncated"]:
            records.append({"slot": None, "source_file": str(root), "die_area": None,
                            "unreadable_reason": scan["truncated_reason"]})
        recommendation = recommend_provider_slot(project, records, directory / "native_fit",
                                                  pdk=route.get("pdk"))
        recommendation["catalog_scan"] = scan
        selected_slot = recommendation["selected_slot"]
    ingest = [sys.executable, str(Path(__file__).with_name("submission_template_ingest.py")), str(project)]
    if template:
        path = Path(template)
        ingest += ["--template", str(path if path.is_absolute() else project / path)]
    if selected_slot:
        ingest += ["--slot", str(selected_slot)]
    completed = commands.run(ingest)
    if completed is None or completed.returncode:
        return commands.result(detail="Operator template ingestion did not complete.")
    report = project / submission.REPORT_REL
    if template:
        try:
            document = read_json(report)
        except (OSError, ValueError):
            document = None
        ingest_result = document.get("ingest") if isinstance(document, dict) else None
        if not isinstance(ingest_result, dict) or ingest_result.get("status") != submission.STATUS_INGESTED:
            result = commands.result(reports=[report] if report.is_file() else [],
                                      detail="The declared operator template was not ingested.")
            return {**result, "ran": False, "exit_code": None}
    if recommendation is not None:
        document["recommendation"] = recommendation
        report.write_text(json.dumps(document, indent=2) + "\n")
        if recommendation["status"] != "RECOMMENDED":
            result = commands.result(reports=[report], detail=recommendation.get("reason", "No measured slot fit"))
            result["tool_seconds"] += recommendation.get("tool_seconds", 0)
            result["ran"] = recommendation["status"] == "FAIL"
            result["exit_code"] = recommendation.get("exit_code", 1) if result["ran"] else None
            return result
    source = project / "input/step_0_5ic_answers.json"
    if operator and operator != answers.get("operator_template"):
        source = directory / "declarations.json"
        source.write_text(json.dumps({**answers, "operator_template": operator}) + "\n")
    argv = [sys.executable, str(Path(__file__).with_name("tapeout_declaration_gen.py")), str(project)]
    if source.is_file():
        argv += ["--answers", str(source)]
    commands.run(argv)
    result = commands.result({"operator_template_present": bool(template), "slot_files": len(list(
        (project / declaration.SLOTS_REL).glob("*.yaml")))},
        [report, project / declaration.REPORT_REL],
        "Supplied operator template and declarations evaluated; unanswered declarations do not require manual answers.")
    if recommendation is not None:
        result["tool_seconds"] += recommendation.get("tool_seconds", 0)
    if template and selected_slot and result["exit_code"] == 0:
        # A slot file on disk can be left over from an earlier template scan.
        shipped = ingest_result.get("slots_shipped")
        if not isinstance(shipped, list) or str(selected_slot).strip() not in shipped:
            return {**result, "ran": False, "exit_code": None,
                    "detail": f"The current operator template did not supply slot {selected_slot!r}."}
    return result



def signoff_input_record(project, directory, route, result):
    """Phase-1 record of the signoff inputs: stated, convention, answered or question."""
    import signoff_inputs
    target = "ic" if route["delivery_target"] in {"gds", "shippable_gds", "foundry_handoff"} else (
        "ip" if route["delivery_target"] == "ip_hardmacro" else None)
    if target is None:
        return {}
    record = signoff_inputs.resolve(project, target)
    path = Path(directory) / "signoff_inputs.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, indent=2, ensure_ascii=False, default=str) + "\n")
    questions = "; ".join(item["input"] for item in record["questions"])
    return {"reports": [*(result.get("reports") or []), str(path)],
            "detail": (result.get("detail", "") + " Signoff inputs: " + json.dumps(record["counts"])
                       + (f"; IC expert asks: {questions}." if questions else ".")).strip()}


ADAPTERS = {"cdc": cdc, "simulation": simulation, "formal": formal, "technology": technology, "macro_views": macro_views}


def declared_electrical_checks(project):
    """Read explicit final electrical goals that the document emitter retained as prose."""
    project = Path(project)
    documents = sorted(p for p in (project / "input/docs").rglob("*")
                       if p.suffix.lower() in {".md", ".txt"})
    prompt = project / "input/phase1_prompt.md"
    if prompt.is_file():
        documents.append(prompt)
    checks = {}
    for path in documents:
        for line_number, text in enumerate(path.read_text().splitlines(), 1):
            threshold = re.search(r"(?:<=|≤|=|:|\|)\s*\*{0,2}(\d+)\s*(?:viols?|violations?|errors?)\b", text, re.I)
            if threshold:
                for pattern, metric in ((r"\b(?:max\s+)?(?:slew|transition)\b", "design__max_slew_violation__count__corner:*"),
                                        (r"\b(?:max\s+)?cap(?:acitance)?\b", "design__max_cap_violation__count__corner:*"),
                                        (r"\b(?:max\s+)?fanout\b", "design__max_fanout_violation__count__corner:*")):
                    if re.search(pattern, text, re.I):
                        check = {"metric": metric, "operator": "<=", "limit": int(threshold[1]),
                                 "unit": "count", "source": {"file": str(path.relative_to(project)), "line": line_number}}
                        checks[(metric, check["limit"])] = check
            slack = re.search(r"(?:>=|≥)\s*\*{0,2}(-?\d+(?:\.\d+)?)", text)
            if slack and (float(slack[1]) == 0 or re.search(r"\bns\b", text[slack.end():], re.I)):
                for kind in ("setup", "hold"):
                    if re.search(r"\b" + kind + r"\b", text, re.I):
                        metric = f"timing__{kind}__ws__corner:*"
                        check = {"metric": metric, "operator": ">=", "limit": float(slack[1]),
                                 "unit": "ns", "source": {"file": str(path.relative_to(project)), "line": line_number}}
                        checks[(metric, check["limit"])] = check
    return list(checks.values())


def _simulation_in_runtime(project, work, tool):
    import _eda_pin

    container = os.environ.get("EDA_CONTAINER") or _eda_pin.default_container_name()
    transport = work / "runtime"
    transport.mkdir()
    commands = Commands(transport)
    inspected = commands.run(["docker", "inspect", "--format", "{{json .Mounts}}", container])
    if inspected is None or inspected.returncode:
        return {**commands.result(detail="The declared simulation runtime could not be opened."),
                "ran": False, "exit_code": None}
    mounts = [(str(Path(mount["Source"]).resolve()), mount["Destination"])
              for mount in json.loads(inspected.stdout) if mount["Type"] == "bind"]

    def mapped(value, pairs):
        if isinstance(value, str):
            for source, destination in sorted(pairs, key=lambda pair: len(pair[0]), reverse=True):
                if value == source or value.startswith(source.rstrip("/") + "/"):
                    return destination.rstrip("/") + value[len(source):]
        elif isinstance(value, list):
            return [mapped(item, pairs) for item in value]
        elif isinstance(value, dict):
            return {key: mapped(item, pairs) for key, item in value.items()}
        return value

    result_path = work / "simulation_result.json"
    code = """import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from flow_native_adapters import Commands, simulation
project, work = map(Path, sys.argv[2:4])
commands = Commands(work)
try:
    result = simulation(project, work, json.loads(sys.argv[4]), commands)
except (OSError, ValueError, KeyError) as exc:
    result = commands.result(detail=str(exc))
Path(sys.argv[5]).write_text(json.dumps(result))
"""
    argv = ["python3", "-c", code, str(Path(__file__).resolve().parent),
            str(project), str(work), json.dumps(mapped(tool, mounts)), str(result_path)]
    options = ["-w", mapped(str(work), mounts)]
    for key, value in tempfile.configure().items():
        options.extend(["-e", key + "=" + mapped(value, mounts)])
    completed = commands.run(["docker", "exec", *options, container, "bash", "-lc",
                              "exec " + shlex.join(mapped(argv, mounts))], container=container)
    if completed is None or completed.returncode or not result_path.is_file():
        return {**commands.result(detail="The declared simulation runtime did not return a result."),
                "ran": False, "exit_code": None}
    result = mapped(json.loads(result_path.read_text()), [(target, source) for source, target in mounts])
    result["reports"] = commands.result()["reports"] + result.get("reports", [])
    return result


def execute(project, directory, tool, route, *, state=None, config=None, chip_l9=None):
    project, directory = Path(project).resolve(), Path(directory).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    parent = tempfile.current_run("adapter", directory.name) / directory.name
    work = Path(tempfile.mkdtemp(prefix="native_", dir=parent))
    commands = Commands(work)
    if tool.get("adapter") == "macro_views":
        return macro_views(project, work, tool, commands, route)
    if tool.get("adapter") == "path_delay_atpg":
        from flow_atpg import path_delay
        return path_delay(project, work, state=state, config=config)
    if tool.get("adapter") == "small_delay_atpg":
        from flow_atpg import small_delay
        return small_delay(project, work, config=config, state=state,
                           sta_screen=tool.get("sta_screen") is not False,
                           **({"fault_dropping": True} if tool.get("fault_dropping") is True else {}),
                           **({"serial_supplement": True} if tool.get("serial_supplement") is True else {}))
    if tool.get("adapter") == "final_patterns":
        from flow_atpg import final_patterns
        return final_patterns(project, work, state=state, config=config, route=route)
    if tool.get("adapter") in {"security_requirements", "implemented_security"}:
        from flow_security import requirements
        return requirements(project, work, tool, route)
    if tool.get("adapter") == "safety_injection":
        from flow_safety import injection
        return injection(project, work, tool)
    if tool.get("adapter") == "safety_case":
        from flow_safety import safety_case
        return safety_case(project, work, tool)
    if tool.get("adapter") == "system_scenarios":
        from flow_system_scenarios import execute as system_scenarios
        return system_scenarios(project, work, tool)
    if tool.get("adapter") == "power_intent":
        from flow_power import intent
        return intent(project, work, tool)
    if tool.get("adapter") == "power_simulation":
        from flow_power import simulation
        return simulation(project, work, tool)
    if tool.get("adapter") == "implemented_power_intent":
        from flow_power import implemented
        return implemented(project, work, state=state, config=config)
    if tool.get("adapter") == "transition_atpg":
        from flow_atpg import transition
        return transition(project, work, state=state, config=config, require_full_population=True)
    if tool.get("adapter") == "final_atpg":
        from flow_atpg import stuck_at
        return stuck_at(project, work, state=state, config=config)
    if tool.get("adapter") == "design_release":
        from foundry_handoff_pack_gen import execute as release
        return release(project, work, tool, route, state=state, config=config)
    if tool.get("adapter") == "package_readiness":
        from fnmatch import fnmatch
        from flow_chip_inputs import _paths
        import flow109_package_ready
        config = config or {}
        tech = [path for pattern, path in config.get("TECH_LEFS", {}).items()
                if fnmatch(config.get("DEFAULT_CORNER", ""), pattern)]
        lefs = [*_paths(config.get("CELL_LEFS")), *_paths(config.get("EXTRA_LEFS")),
                *_paths(config.get("MACRO_LEFS"))]
        for macro in (config.get("MACROS") or {}).values():
            lefs.extend(_paths(macro.get("lef") if isinstance(macro, dict) else macro.lef))
        started = time.perf_counter()
        result = flow109_package_ready.execute(project,
            spice_path=state.get("spice") if state is not None else None,
            def_path=state.get("def") if state is not None else None,
            odb_path=state.get("odb") if state is not None else None,
            tech_lef=tech[0] if len(tech) == 1 else None, io_lefs=config.get("PAD_LEFS"),
            cell_lefs=lefs, gds_path=state.get("gds") if state is not None else None,
            config=config, directory=work / "bonding")
        report = work / "pad_readiness.json"
        report.write_text(json.dumps(result, indent=2) + "\n")
        pads = next((row["detail"] for row in result["checks"]
                     if row["check"] == "pad_bterm_coincidence_check"), {})
        metrics = {"pad_" + key + "_count": len(pads[key])
                   for key in ("connected_nets", "not_connected_nets", "undecided_nets") if key in pads}
        for row in result["checks"]:
            detail = row["detail"] if isinstance(row["detail"], dict) else {}
            if row["check"] == "bond_pad_rules" and "rules" in detail:
                metrics["bond_pad_rule_violations"] = sum(
                    rule.get("violations", 0) for rule in detail["rules"] if rule["status"] in ("PASS", "FAIL"))
                metrics["bond_pad_count"] = detail["counts"]["bond_openings"]
                metrics["bond_pad_guidelines_below_default"] = len(detail.get("observed_below_default", []))
            if row["check"] == "bonding_diagram" and "errors" in detail:
                metrics["bonding_diagram_errors"] = len(detail["errors"])
        return {"ran": result["native_started"],
                "exit_code": 1 if result["component_status"] == "FAIL" else 0 if result["native_started"] else None,
                "metrics": metrics, "reports": [str(report)] + [str(path) for path in sorted((work / "bonding").glob("*"))],
                "tool_seconds": time.perf_counter() - started,
                "detail": "; ".join([*result.get("observations", []), result["reason"]]),
                "native_steps": [{"name": row["check"], "status": row["status"],
                    "ran": row["check"] != "missing_input",
                    "exit_code": 1 if row["status"] == "FAIL" else 0,
                    "detail": row["detail"]} for row in result["checks"]]}
    if tool.get("adapter") == "package_electrical":
        import flow109_package_electrical as package
        started = time.perf_counter()
        report = package.execute(project, {"state": state or {}, "config": config or {},
                                           "directory": work / "sso"})
        sso = report.get("sso") or {}
        steps = []
        if sso:
            steps.append({"name": "SSO worst supply-pad group (ngspice)", "status": sso["status"],
                          "ran": "deck" in sso, "exit_code": 1 if sso["status"] == "FAIL" else 0,
                          "detail": sso.get("reason")})
        if not sso or report.get("native"):
            started_cases = bool(report.get("native_started")) and bool(report.get("native"))
            steps.append({"name": "Declared lumped package RLC models (ngspice)",
                          "status": report["component_status"] if started_cases else "NOT_MEASURED",
                          "ran": started_cases, "exit_code": 1 if report["component_status"] == "FAIL" else 0,
                          "detail": report.get("detail") or report.get("reason")})
        ran = any(step["ran"] for step in steps) or sso.get("status") == "NOT_APPLICABLE"
        (work / "package_electrical.json").write_text(json.dumps(report, indent=2, default=str) + "\n")
        metrics = {key: sso[key] for key in ("bounce_v", "limit_v") if key in sso}
        return {"ran": ran, "exit_code": (1 if report["component_status"] == "FAIL" else 0) if ran else None,
                "metrics": {"sso_" + key: value for key, value in metrics.items()},
                "reports": [str(work / "package_electrical.json")] + [str(sso[k]) for k in ("deck", "log") if k in sso],
                "tool_seconds": time.perf_counter() - started,
                "detail": sso.get("reason") or report.get("detail") or report.get("reason", ""),
                "native_steps": steps}
    if tool.get("adapter") in {"analog", "mixed"}:
        import importlib
        native = importlib.import_module("flow_native_" + tool["adapter"])
        return native.execute(project, work, tool, commands, state=state, config=config or {}, route=route)
    if tool.get("adapter") == "ip_release_docs":
        from ip_release_docs_gen import execute as release_docs
        return release_docs(project, work, tool, route, state=state, config=config)
    if tool.get("adapter") == "dfm":
        from dfm_screen_check import execute as dfm
        return dfm(project, work, tool, route, state=state, config=config)
    if tool.get("adapter") == "physical_state":
        result = physical_state(project, work, tool, commands, route, state=state, config=config)
        if tool.get("step") == "candidate_signal_integrity":
            # Standalone adapter calls can discard the run directory after reading reports.
            for i, path in enumerate(result.get("reports", [])):
                if Path(path).name == "glitch_noise.json" and Path(path).is_file():
                    result["reports"][i] = str(shutil.copy2(path, directory))
        return result
    if tool.get("adapter") == "ir_drop":
        from flow_ir_corners import execute as ir_drop
        return ir_drop(project, work, tool, route, state=state, config=config)
    if tool.get("adapter") == "tapeout_precheck":
        import tapeout_precheck
        if state is None or not state.get("gds"):
            return commands.result(detail="Tapeout precheck needs the final GDS in native State.")
        started = time.perf_counter()
        result = tapeout_precheck.execute(project, gds=state.get("gds"),
                                          config=config or {}, directory=work, state=state)
        code = result.get("exit_code")
        metrics = result.get("measurement") or {}
        return {"ran": code is not None, "exit_code": code, "metrics": metrics,
                "reports": [str(path) for path in work.rglob("*") if path.is_file()],
                "tool_seconds": time.perf_counter() - started,
                "detail": result.get("reason", ""),
                "native_steps": result.get("native_steps") or [{"name": "KLayout tapeout precheck", "ran": code is not None,
                                  "exit_code": code, "status": result["verdict"],
                                  "checks": result.get("checks", [])}]}
    if tool.get("adapter") == "physical_declarations":
        result = physical_declarations(project, work, tool, commands, route)
        return {**result, **signoff_input_record(project, work, route, result)}
    if tool.get("adapter") == "functional_activity":
        from flow_activity import execute as activity
        return activity(project, work, tool, route, state=state, config=config)
    if tool.get("adapter") == "eqy":
        from flow_native_verification import eqy
        return eqy(project, work, tool, commands, state=state, config=config or {}, route=route)
    if tool.get("adapter") in {"xor", "gls"}:
        import flow_native_verification
        return getattr(flow_native_verification, tool["adapter"])(
            project, work, tool, commands, state=state, config=config or {})
    if tool.get("adapter") in {"implemented_cdc", "cdc"}:
        chip_route = (tool["adapter"] == "implemented_cdc"
                      and route.get("delivery_target") in {"gds", "shippable_gds", "foundry_handoff"})
        if not chip_route:
            chip_l9 = None
        elif chip_l9 is None:
            chip_l9 = _PROJECT_CHIP_L9
        return cdc(project, work, tool, commands, state=state, config=config or {}, chip_l9=chip_l9)
    adapter = ADAPTERS.get(tool.get("adapter"))
    if adapter is None:
        return commands.result(detail=f"No native adapter for {tool.get('adapter')!r}.")
    try:
        if tool.get("adapter") == "simulation":
            from _container_exec import no_container_route
            if not no_container_route():
                return _simulation_in_runtime(project, work, tool)
        if tool.get("adapter") == "formal":
            from flow_security import route_target
            tool = {**tool, "route_target": route_target(route)}
        return adapter(project, work, tool, commands)
    except (OSError, ValueError, KeyError) as exc:
        return commands.result(detail=str(exc))
