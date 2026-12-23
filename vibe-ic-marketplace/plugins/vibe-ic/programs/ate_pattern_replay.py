"""Replay the ATE patterns this flow ships on the final netlist with SDF (Icarus).

The production test set of the functional seeds is the set of `.vec.gz` files
`ate_pattern_gen` writes from the Step-5 functional record (the same conversion,
with the same signoff SDC, that design release ships). This replays each of
those files as a tester would apply it: drive columns at their row times, each
expect column compared at its header strobe after every rising edge of the
tester clock (or, without a strobe, at each row's settled state), on the final
netlist with every native SDF corner annotated. A mismatch is a good-machine
error of the shipped production test set.

Nothing here decides a verdict; the caller adds the counts to its row.
"""
from __future__ import annotations

import bisect
import gzip
import json
import re
from pathlib import Path

_NEXT = {"s": "ms", "ms": "us", "us": "ns", "ns": "ps", "ps": "fs"}
_RESULT = re.compile(r"REPLAY_RESULT checks=(\d+) mismatches=(\d+)")
_MISMATCH = re.compile(r"REPLAY_MISMATCH t=\s*\d+ bit=(\d+) want=([01]) got=([01xz])")
MODULE = "vibeic_ate_replay"


def _bits(name, width):
    return [name] if width == 1 else [f"{name}[{i}]" for i in range(width - 1, -1, -1)]


def replay_events(header: dict, vectors: Path) -> list:
    """(half-unit time, order, kind, payload...) events of one pattern (pure).

    Kind A applies drive and bidir values at a row's time; kind C compares the
    expect bits at a strobe, one half unit before it (the value the rows hold
    then), with 'x' where nothing is compared."""
    cols = header["columns"]
    drive, expect = cols.get("drive") or [], cols.get("expect") or []
    rows = []
    with gzip.open(vectors, "rt") as stream:
        for line in stream:
            fields = line.split()
            fields += ["-"] * (4 - len(fields))
            rows.append((int(fields[0]), *(x.replace("_", "").replace("-", "") for x in fields[1:4])))
    events = [(2 * t, 0, "A", dv or "0", (bv or "").replace("x", "z") or "0") for t, dv, _ev, bv in rows]
    width = sum(c["width"] for c in expect)
    strobe = header.get("output_strobe")
    if strobe:
        keys = [r[0] for r in rows]
        dbits = [b for c in drive for b in _bits(c["name"], c["width"])]
        k = dbits.index(strobe["clock"])
        rises = [rows[i][0] for i in range(1, len(rows)) if rows[i - 1][1][k] == "0" and rows[i][1][k] == "1"]
        offsets = []
        for c in expect:
            port = strobe["ports"].get(c["name"])
            for i in range(c["width"]):
                index = str(c["width"] - 1 - i)
                offsets.append(None if port is None else ((port.get("bits") or {}).get(index, port))["trace_units"])
        at = {}
        for rise in rises:
            for i, offset in enumerate(offsets):
                at.setdefault(rise + (offset if offset is not None else -1), []).append(i)
        for when, indices in at.items():
            j = bisect.bisect_left(keys, when) - 1
            if j < 0:
                continue
            want = ["x"] * width
            for i in indices:
                want[i] = rows[j][2][i]
            events.append((2 * when - 1, 1, "C", "".join(want)))
    else:
        for n, (t, _dv, ev, _bv) in enumerate(rows):
            following = rows[n + 1][0] if n + 1 < len(rows) else t + 1
            events.append((2 * following - 1, 1, "C", ev))
    events.sort(key=lambda e: (e[0], e[1]))
    return events


def replay_bench(header: dict, events_path: Path, dut_module: str, dut_ports=None) -> str:
    """The Icarus replay bench of one pattern; the DUT instance is `dut` (pure).

    With `dut_ports`, a bidirectional column the DUT does not have (a supply pin of
    the RTL chip top that the final netlist carries no port for) is left
    unconnected; a missing drive or expect column raises ValueError."""
    cols = header["columns"]
    drive, expect, bidir = (cols.get(k) or [] for k in ("drive", "expect", "bidir"))
    nd, ne, nb = (sum(c["width"] for c in cs) for cs in (drive, expect, bidir))
    unit = header["timescale"].replace(" ", "")
    match = re.fullmatch(r"(\d+)([a-z]+)", unit)
    if not match or match[2] not in _NEXT:
        raise ValueError(f"the pattern timescale {header['timescale']!r} is not a time unit")
    connections, offset = [], {"D": nd, "B": nb, "E": ne}
    for tag, cs in (("D", drive), ("B", bidir), ("E", expect)):
        for c in cs:
            hi = offset[tag] - 1
            lo = offset[tag] - c["width"]
            offset[tag] = lo
            if dut_ports is not None and c["name"] not in dut_ports:
                if tag != "B":
                    raise ValueError(f"the final netlist top has no port {c['name']!r} for a pattern column")
                continue
            connections.append(f'.{c["name"]}({"bw" if tag == "B" else tag}[{hi}:{lo}])')
    return f'''`timescale {unit}/1{_NEXT[match[2]]}
module {MODULE};
  reg [{max(nd, 1) - 1}:0] D; reg [{max(nb, 1) - 1}:0] BD; wire [{max(nb, 1) - 1}:0] bw; wire [{max(ne, 1) - 1}:0] E;
  reg [{max(nd, 1) - 1}:0] dv; reg [{max(nb, 1) - 1}:0] bv; reg [{max(ne, 1) - 1}:0] ev;
  assign bw = BD;
  {dut_module} dut({", ".join(connections)});
  integer fd, rc, i, checks, mism, shown; reg [63:0] t; reg [7:0] k; real w;
  initial begin
    checks = 0; mism = 0; shown = 0; BD = {{{max(nb, 1)}{{1'bz}}}};
    fd = $fopen("{events_path}", "r");
    if (fd == 0) $fatal(1, "REPLAY_EVENTS_UNREADABLE");
    while (!$feof(fd)) begin
      rc = $fscanf(fd, "%c %d ", k, t);
      if (rc == 2) begin
        w = t / 2.0 - $realtime; if (w > 0) #(w);
        if (k == "A") begin rc = $fscanf(fd, "%b %b\\n", dv, bv); D = dv; {"BD = bv;" if nb else ""} end
        else begin rc = $fscanf(fd, "%b\\n", ev);
          for (i = 0; i < {ne}; i = i + 1) if (ev[i] === 1'b0 || ev[i] === 1'b1) begin
            checks = checks + 1;
            if (E[i] !== ev[i]) begin mism = mism + 1;
              if (shown < 5) begin shown = shown + 1;
                $display("REPLAY_MISMATCH t=%0t bit=%0d want=%b got=%b", $realtime, i, ev[i], E[i]); end end
          end end
      end
    end
    $display("REPLAY_RESULT checks=%0d mismatches=%0d", checks, mism); $finish;
  end
endmodule
'''


def tie_non_column_inputs(bench: str, top: str, netlist_text: str, values) -> tuple:
    """Tie each netlist top input that is no pattern column to its declared
    functional value (L20 test_mode, as the gate-level replay does) (pure).

    Returns (bench, inputs left without a declared value); a caller must not
    replay with any of those floating."""
    import sdf_gate_sim as native
    from _specrtl_common import parse_rtl_ports

    if isinstance(values, dict) and values:
        bench = native.connect_missing_functional_inputs(bench, top, "dut", netlist_text, values)
    instance = next((m for m in native._INSTANCE_STMT_RE.finditer(bench) if m[1] == top and m[2] == "dut"), None)
    if instance is None:
        raise ValueError(f"the replay bench has no `{top} dut(` instance")
    connected = {name.lstrip("\\") for name in re.findall(r"\.\s*(\\\S+|[A-Za-z_][\w$]*)\s*\(", instance[3])}
    floating = [port.name for port in parse_rtl_ports(netlist_text, top)[1] or []
                if port.direction == "input" and port.name.lstrip("\\") not in connected]
    return bench, floating


def _shipped_patterns(project: Path, directory: Path, state: dict, config: dict, route):
    """Produce (if absent) the Step-5 record and convert its seeds exactly as the
    release does. Returns (ate result, native steps, why-not or None)."""
    import foundry_handoff_pack_gen as release
    import ate_pattern_gen as ate

    seeds = release._l10_test_pattern_ids(project)
    if not seeds:
        return None, [], None
    steps = []
    produced = release._functional_record(project, route or {}, config)
    if produced is not None:
        steps.append(produced)
    timing = release._signoff_timing(state, config)
    if not timing:
        return None, steps, "the native State has no signoff SDC to convert the shipped patterns with"
    return ate.emit(project, directory / ate.PATTERN_SUBDIR, seeds, **timing), steps, None


def convert(project, directory, *, state, config, route=None) -> tuple:
    """Convert every declared functional pattern to tester vectors, before anything long runs.

    Returns (converted, reason): `converted` goes to `run`; `reason` names each declared pattern
    that has no vectors, or is None. With one missing, `run` can only end NOT_MEASURED or FAIL."""
    converted = ate, _, reason = _shipped_patterns(
        Path(project), Path(directory) / "shipped_patterns", state, config, route)
    if ate is not None and (ate["not_converted"] or not ate["patterns"]):
        reason = (f"{len(ate['not_converted'])} seed(s) not converted, so not shipped: "
                  + "; ".join(f"{r['case']}: {r['reason']}" for r in ate["not_converted"]))
    return converted, reason


def run(project, directory, *, state, config, route=None, converted=None) -> dict:
    """Replay every shipped pattern at every native SDF corner (`converted`: from `convert`).

    Returns {"status": NONE|MEASURED|NOT_MEASURED, "metrics", "native_steps",
    "detail", "reports"}. NONE: the design declares no L10 seed. NOT_MEASURED: a
    functional seed was not converted, or a pattern could not be replayed at a
    corner (no compile, no applied SDF delay, no result line) or compared no output bit there."""
    import sdf_gate_sim as native
    from flow_native_adapters import Commands, container_cpus
    from flow_native_verification import (
        _skipped_timing_check_note, hierarchy_netlist, skipped_conditioned_timing_checks,
    )
    from concurrent.futures import ThreadPoolExecutor

    project, directory = Path(project), Path(directory) / "shipped_patterns"
    directory.mkdir(parents=True, exist_ok=True)
    out = {"status": "NONE", "metrics": {}, "native_steps": [], "detail": "", "reports": []}
    ate, steps, why = converted or _shipped_patterns(project, directory, state, config, route)
    out["native_steps"] = steps
    if ate is None and why is None:
        out["detail"] = "No L10 seed is declared, so no functional ATE pattern ships."
        return out
    if ate is None:
        out.update(status="NOT_MEASURED", detail=f"Shipped ATE patterns not replayed: {why}.")
        return out
    out["metrics"]["shipped_patterns_not_converted"] = len(ate["not_converted"])
    undriven = [r for r in ate["not_converted"] if r.get("undriven_input")]
    if undriven:
        out.update(status="NOT_MEASURED", detail="Shipped ATE patterns not replayed: a functional pattern would "
                   "ship 'z' on a chip input (" + "; ".join(f"{r['case']}: {r['reason']}" for r in undriven) + ").")
        return out
    if not ate["patterns"]:
        out.update(status="NOT_MEASURED", detail="Shipped ATE patterns not replayed: none was converted ("
                   + "; ".join(f"{r['case']}: {r['reason']}" for r in ate["not_converted"]) + ").")
        return out
    top, netlist = config.get("DESIGN_NAME"), state.get("nl")
    sdfs = state.get("sdf") if isinstance(state.get("sdf"), dict) else {"default": state.get("sdf")}
    declared = [Path(p) for key in ("CELL_VERILOG_MODELS", "PAD_VERILOG_MODELS") for p in config.get(key) or []]
    if not top or not netlist or not Path(netlist).is_file() or not all(sdfs.values()):
        out.update(status="NOT_MEASURED", detail="Shipped ATE patterns not replayed: no final netlist or SDF.")
        return out
    simulated, _ = hierarchy_netlist(directory, netlist, Path(netlist).read_text(), config)
    text = simulated.read_text()
    used = native.netlist_used_cells(text)
    closure = native.verilog_model_closure(declared, used)
    sources = {path: Path(path).read_text() for path in closure["files"]}
    stubs = native.missing_empty_cell_stubs(text, used, "\n".join(sources.values()))
    unresolved = sorted(set(closure["unresolved"]) - set(stubs))
    if unresolved or closure["clashes"]:
        out.update(status="NOT_MEASURED", detail=f"Shipped ATE patterns not replayed: cell models incomplete "
                   f"(unresolved={unresolved[:8]}, clashes={closure['clashes'][:4]}).")
        return out
    from _specrtl_common import parse_rtl_ports
    ports = {port.name for port in parse_rtl_ports(text, top)[1] or []}
    # The levels the pattern conversion used for inputs a functional bench leaves undriven: L20
    # test_mode.functional_values, then the recorded scan_data_input_low convention for each scan_in.
    from ate_pattern_gen import undriven_input_levels
    functional_values = {name: row["level"] for name, row in undriven_input_levels(project).items()}
    stub_file = directory / "physical_cells.v"
    stub_file.write_text("\n".join(f"module {name} (); endmodule" for name in stubs) + "\n")
    bound, split_corners = {}, {}
    rows, prepared, masked = [], [], {}
    for corner, path in sdfs.items():
        try:
            bound[corner], split_inventory = native.prepare_sdf_annotation(
                path, directory / "sdf" / corner / Path(path).name, sources,
                top=top, cells=used, corner=corner, project=project, netlist=netlist)
            if split_inventory:
                split_corners[corner] = split_inventory
        except (OSError, ValueError) as exc:
            rows.extend({"case": pattern["case"], "corner": corner, "status": "NOT_MEASURED", "detail": str(exc)}
                        for pattern in ate["patterns"])
    models = [str(simulated), *closure["files"], str(stub_file)]
    for pattern in ate["patterns"]:
        case = pattern["case"]
        header_path = project / pattern["path"]
        try:
            header = json.loads(header_path.read_text())
            vectors = project / header["vectors_file"]["path"]
            if header["case"] != case or vectors.resolve() != header_path.with_suffix(".vec.gz").resolve():
                raise ValueError("header does not name the vectors emitted for this pattern")
            generated = replay_events(header, vectors)
            if not 0 < sum(event[2] == "A" for event in generated) == pattern["vector_count"]:
                raise ValueError("vector count does not match the emitted pattern")
            masked[case] = sum(count["masked"] for count in (header.get("moved_input_response") or {}).values())
        except (EOFError, IndexError, KeyError, OSError, TypeError, ValueError) as exc:
            rows.append({"case": case, "status": "NOT_MEASURED",
                         "detail": f"Cannot read emitted ATE pattern: {exc}"})
            continue
        work = directory / case
        work.mkdir(parents=True, exist_ok=True)
        if header.get("dut_module") != top:
            rows.append({"case": case, "status": "NOT_MEASURED",
                         "detail": f"pattern DUT {header.get('dut_module')!r} is not the final netlist top {top!r}"})
            continue
        events = work / "events.txt"
        expected_checks = 0
        with events.open("w") as stream:
            for event in generated:
                stream.write(f"{event[2]} {event[0]} " + " ".join(event[3:]) + "\n")
                if event[2] == "C":
                    expected_checks += event[3].count("0") + event[3].count("1")
        bench = work / "replay_tb.v"
        try:
            text_bench = replay_bench(header, events, top, ports)
            text_bench, floating = tie_non_column_inputs(text_bench, top, text, functional_values)
            # An output that is no pattern column (scan_out) still needs its net: without it the SDF
            # INTERCONNECT that ends at the port has nothing to annotate and the deck cannot be qualified.
            text_bench, _ = native.connect_unobserved_outputs(text_bench, top, "dut", text)
        except ValueError as exc:
            rows.append({"case": case, "status": "NOT_MEASURED", "detail": str(exc)})
            continue
        if floating:
            rows.append({"case": case, "status": "NOT_MEASURED",
                         "detail": f"final netlist input(s) {floating} are no pattern column and have no "
                                   "declared L20 test_mode functional value, so they would float"})
            continue
        bench.write_text(native.inject_sdf_annotation(text_bench, MODULE, "dut", "", runtime=True,
                                                   probe=bool(split_corners)))
        commands = Commands(work)
        built = commands.run(["iverilog", *native._IVERILOG_FLAGS.split(), "-s", MODULE, "-o",
                              work / "replay.vvp", bench, *models], cwd=work)
        if built is None or built.returncode:
            rows.append({"case": case, "status": "NOT_MEASURED", "detail": "the replay bench did not compile",
                         "log": str(work / "command_1.log")})
            continue
        expect_width = sum(column["width"] for column in header["columns"].get("expect") or [])
        skipped = skipped_conditioned_timing_checks(f"{built.stdout}\n{built.stderr}")
        prepared.append((case, pattern, work, expected_checks, expect_width, skipped))

    def simulate(item):
        (case, pattern, work, expected_checks, expect_width, skipped), (index, (corner, sdf)) = item
        mtm = {"min": "MINIMUM", "nom": "TYPICAL", "max": "MAXIMUM"}.get(str(corner).split("_")[0], "TYPICAL")
        split_checks = split_corners.get(corner)
        place = work / f"corner_{index + 1}"
        place.mkdir(exist_ok=True)
        commands = Commands(place)
        binary = work / "replay.vvp"
        binding = None
        if split_checks:
            issue, binding = native.sdf_split_binding(
                lambda argv: commands.run(argv, cwd=place), sdf, mtm, split_checks, vvp="vvp",
                binary=binary, scope_root=f"{MODULE}.dut")
            if issue:
                return {"case": case, "corner": corner, "status": "NOT_MEASURED", "detail": issue}
        done = commands.run(["vvp", binary, "-sdf-info", f"+FLOW_SDF={sdf}",
                                    f"+FLOW_SDF_MTM={mtm}"], cwd=place)
        transcript = (done.stdout + done.stderr) if done is not None else ""
        lines = transcript.splitlines()
        result_lines = [line for line in lines if line.startswith("REPLAY_RESULT")]
        found = _RESULT.fullmatch(result_lines[0]) if len(result_lines) == 1 else None
        first_mismatches = []
        malformed_mismatch = False
        for line in lines:
            if not line.startswith("REPLAY_MISMATCH"):
                continue
            mismatch = _MISMATCH.fullmatch(line)
            if mismatch and int(mismatch[1]) < expect_width and mismatch[2] != mismatch[3]:
                first_mismatches.append(line)
            else:
                malformed_mismatch = True
        applied = len(native._SDF_APPLIED_RE.findall(transcript))
        errors = len(native._SDF_ERROR_RE.findall(transcript))
        row = {"case": case, "corner": corner, "pattern": pattern["path"],
               "exit_code": done.returncode if done is not None else None,
               "sdf_delays_applied": applied, "sdf_errors": errors}
        checks, mismatches = map(int, found.groups()) if found else (0, 0)
        valid_count = 0 <= mismatches <= checks <= expected_checks
        violations = sum(line.startswith("Timing violation:") for line in lines)
        native.record_split_timing_violations(row, transcript, mtm, split_checks)
        annotation_issue = ""
        if skipped:
            row["skipped_conditioned_timing_checks"] = skipped
        if split_checks:
            annotation_issue = native.sdf_split_annotation_issue(
                sdf, mtm, transcript, split_checks, binding, skipped=skipped["warnings"] if skipped else 0, row=row)
        elif skipped:
            annotation_issue = _skipped_timing_check_note([row]).strip()
        observed = max(mismatches if valid_count else 0, int(bool(first_mismatches)))
        if violations or (applied and not errors and expected_checks and observed):
            row.update(status="FAIL", checks=max(checks if valid_count else 0, observed),
                       expected_checks=expected_checks, mismatches=observed,
                       timing_violations=violations, first_mismatches=first_mismatches[:5])
            if checks != expected_checks or not found or done.returncode or not valid_count:
                row["detail"] = f"Observed at least {observed} mismatches with an incomplete replay result."
            if annotation_issue:
                row["detail"] = f"{row.get('detail', '')} {annotation_issue}".strip()
        elif annotation_issue:
            row.update(status="NOT_MEASURED", detail=annotation_issue)
        elif done is None or done.returncode or not found or not native.sdf_nonzero_delays(transcript) or errors:
            row.update(status="NOT_MEASURED", detail="no result line, no applied SDF delay, an SDF error "
                       "or a nonzero exit")
        elif malformed_mismatch:
            row.update(status="NOT_MEASURED", detail="malformed native mismatch record")
        elif checks == mismatches == expected_checks == 0:
            row.update(status="NOT_MEASURED", detail="the pattern compares no output bit", checks=0, mismatches=0)
        elif valid_count and checks == expected_checks:
            row.update(status="PASS", checks=checks, mismatches=0, expected_checks=expected_checks)
        else:
            row.update(status="NOT_MEASURED", checks=checks, expected_checks=expected_checks,
                       detail="invalid or incomplete native compare count")
        return row

    jobs = [(p, c) for p in prepared for c in enumerate(bound.items())]
    # One single-threaded vvp per job on the whole CPU grant, the longest pattern first; rows keep their order.
    longest_first = sorted(range(len(jobs)), key=lambda i: (jobs[i][0][2] / "events.txt").stat().st_size, reverse=True)
    with ThreadPoolExecutor(max_workers=max(1, container_cpus(thread_budget=False))) as pool:
        started = {i: pool.submit(simulate, jobs[i]) for i in longest_first}
        rows.extend(started[i].result() for i in range(len(jobs)))
    measured = [r for r in rows if r["status"] in ("PASS", "FAIL")]
    report = directory / "shipped_pattern_replay.json"
    report.write_text(json.dumps({"patterns": ate["patterns"], "not_converted": ate["not_converted"],
                                  "excluded": ate["excluded"], "corners": list(bound), "rows": rows},
                                 indent=1, default=str) + "\n")
    out["reports"] = [str(report)]
    out["native_steps"] += [{"name": "Icarus.ShippedPatternReplay", "ran": r["status"] in ("PASS", "FAIL"),
                             "exit_code": r.get("exit_code"), "status": r["status"],
                             "detail": f"{r['case']} @ {r.get('corner')}: " + (r.get("detail") or
                                       f"{r.get('checks')} checks, {r.get('mismatches')} mismatches")}
                            for r in rows]
    out["metrics"].update(shipped_patterns_replayed=len(prepared),
                          shipped_pattern_replay_checks=sum(r["checks"] for r in measured),
                          shipped_pattern_replay_mismatches=sum(r["mismatches"] for r in measured),
                          shipped_pattern_replay_timing_violations=sum(r.get("timing_violations", 0) for r in measured))
    if len(masked) == len(ate["patterns"]):
        # Compares the patterns leave out because a moved input makes the answer unknown (once per pattern).
        out["metrics"]["shipped_pattern_masked_compares"] = sum(masked.values())
    unmeasured = [r for r in rows if r["status"] == "NOT_MEASURED"]
    out["status"] = "NOT_MEASURED" if ate["not_converted"] or unmeasured or not measured else "MEASURED"
    out["detail"] = (f"Shipped ATE patterns ({', '.join(p['case'] for p in ate['patterns'])}) replayed on the "
                     f"final netlist at {len(bound)} SDF corner(s): {out['metrics']['shipped_pattern_replay_checks']} "
                     f"strobed compares, {out['metrics']['shipped_pattern_replay_mismatches']} mismatches"
                     + (f"; {sum(masked.values())} compare(s) masked in the patterns after a moved input ("
                        + ", ".join(f"{case} {count}" for case, count in masked.items() if count) + ")"
                        if any(masked.values()) else "")
                     + (f"; {len(unmeasured)} pattern/corner replay(s) not measured" if unmeasured else "")
                     + (f"; {len(ate['not_converted'])} seed(s) not converted, so not shipped: "
                        + "; ".join(f"{r['case']}: {r['reason']}" for r in ate["not_converted"])
                        if ate["not_converted"] else "") + ".")
    return out
