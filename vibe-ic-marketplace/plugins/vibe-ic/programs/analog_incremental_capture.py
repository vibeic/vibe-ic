#!/usr/bin/env python3
"""Native held-input incremental conversions and coherent SNDR/ENOB.

Each point runs the delivered DUT, observes its reset waveform, samples the
registered output once per clock and uses the existing matched decimator.
Complete independent reset conversions can form a coherent held-sine series.
No waveform-presence or arithmetic-loop result is an ENOB measurement.

Holding an input for the conversion interval follows the incremental ADC
measurement model in https://doi.org/10.1049/el.2013.1096 . The stimulus,
capture length and threading are explicit engineering settings, not specs.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import gzip
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from _atomic_artefact import write_json
from analog_early_model import MODEL_REFERENCE_ROLE
import analog_bound_measurements as bound
import analog_incremental_decimator as decimator
import analog_incremental_resolution as resolution
import analog_resolution_stimulus as stimulus
import analog_adc_enob_corner_check as enob_check
import analog_real_corner_sweep as sweep

DECODER_REVISION = "observed_transfer_reset_active_updates_v4"


def compress_capture(path: Path) -> dict:
    """Replace only a completed owned raw capture after a lossless-copy check."""
    if path.is_symlink():
        raise ValueError("refusing to compress a capture symlink")
    target = path.with_name(path.name + ".gz")
    temporary = target.with_name(target.name + f".{os.getpid()}.tmp")
    if target.exists() or temporary.exists():
        raise ValueError("compressed capture destination already exists")
    try:
        with temporary.open("xb") as output, path.open("rb") as source:
            with gzip.GzipFile(filename="", mode="wb", fileobj=output, mtime=0, compresslevel=6) as compressed:
                shutil.copyfileobj(source, compressed, 1024 * 1024)
        os.link(temporary, target)  # Publish atomically without replacing another receipt's output.
        temporary.unlink()
        path.unlink()
    finally:
        if temporary.exists():
            temporary.unlink()
    return {'path': str(target), 'encoding': 'gzip'}


def _source_name(deck, path):
    """Compare a series-local include with its original full path, never just its basename."""
    root = Path(deck).parent.parent / "spice-sources"
    path = Path(path)
    return Path("/") / path.relative_to(root) if path.is_relative_to(root) else path


def _series_sources(project, template, root, *, create=False):
    """Stage ngspice's input files once before phase zero, or compare them on reuse."""
    from analog_mc_yield_run import _source_path

    cwd = template.parent
    includes = bound.consumed_input_views(project, template, cwd=cwd)
    selected = {Path(v["path"]) for v in includes.values()}
    pending = selected | {template.resolve()}
    seen = set()

    def relocate(directory, name, library):
        source = _source_path(project, directory, name, cwd=cwd)
        # inp_read opens every .include before find_section_definition.
        # Only nested .lib references in the selected section are expanded.
        if library and source not in selected:
            return None
        if source not in seen:
            pending.add(source)
        return root / source.relative_to("/")

    if create:
        root.mkdir()
    while pending:
        source = pending.pop()
        seen.add(source)
        target = root / source.relative_to("/")
        raw = os.fsdecode(source.read_bytes()).removeprefix("\ufeff")
        data = os.fsencode(bound.contextual_template(raw, source.parent, relocate=relocate))
        if create:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        elif target.read_bytes() != data:
            raise ValueError("native series SPICE input differs: " + str(source))


def declared_dut_consumed(views: dict) -> bool:
    """The declared netlist must be in the actual deck's include closure."""
    declared = views.get("netlist") or {}
    deck = (views.get("deck") or {}).get("path", "")
    return bool(declared.get("path") and any(
        _source_name(deck, Path(view.get("path", "")).resolve()) == Path(declared["path"]).resolve()
        for role, view in views.items() if role.startswith("include:")))


def _transfer_timing(topology: dict, reset_node: str, node_map: dict | None = None,
                     *, loop_model: dict | None = None) -> dict:
    """Locate the actual SC transfer switches, without assuming a clock phase."""
    from analog_a2_topology_emit import sc_branch_polarities

    devices = topology.get("devices") or []
    probe = topology.get("loop_probe") or {}
    names = probe.get("coefficient_devices") or {}
    order = (topology.get("stage_expansion") or {}).get("stages")
    model = loop_model if loop_model is not None else stimulus.incremental_loop_adapter(topology)
    if model is not None:
        declared_order = len(model["input_vector"])
        if order is not None and order != declared_order:
            raise ValueError("native stage count differs from declared state equations")
        order = declared_order
    if not isinstance(order, int) or isinstance(order, bool) or order < 1:
        raise ValueError("native transfer attribution requires the typed SC stage count")
    if model is None and not all(isinstance(names.get(role), str) for role in ("sampling", "feedback", "integrating")):
        raise ValueError("native transfer attribution requires typed coefficient_devices")
    prefix = reset_node.rsplit(".", 1)[0] if "." in reset_node else ""
    if not prefix:
        raise ValueError("native transfer attribution requires the DUT instance path")
    if topology.get("incremental_startup"):
        from analog_incremental_startup import _charge_paths

        branches = {}
        for capacitor, summing, transfer, _reference, _kind in _charge_paths(
                devices, topology.get("stage_expansion") or {}):
            top = next(net for net in capacitor["nets"]
                       if net != summing and net in transfer[0]["nets"][::2])
            branches[capacitor["name"]] = {"top_plate": top, "summing_node": summing}
    else:
        branches = sc_branch_polarities(devices)
    declared_paths, path_bases = {}, {}
    if model is not None:
        arrays = ((topology.get("_provenance") or {}).get("layout_maxima") or {}).get("capacitor_arrays") or []
        for stage, output in enumerate(model["state_nets"], 1):
            selected = []
            for path in model["state_paths"]:
                if path["destination"] != output or not path["gain"]:
                    continue
                base = path["capacitor"]
                if base in branches:
                    members = [base]
                else:
                    held = [row for row in arrays if row.get("device") == base]
                    if len(held) != 1 or not isinstance(held[0].get("units"), int) or held[0]["units"] < 1:
                        raise ValueError("declared state path capacitor is absent: " + base)
                    members = [f"{base}_u{i}" for i in range(held[0]["units"])]
                if any(name not in branches for name in members):
                    raise ValueError("declared state path capacitor array is incomplete: " + base)
                selected.extend((path["kind"], name) for name in members)
                path_bases.update((name, base) for name in members)
            if not selected:
                raise ValueError("declared state has no native transfer path: " + output)
            declared_paths[stage] = selected
    if node_map is not None and not isinstance(node_map, dict):
        raise ValueError("transfer_gate_nodes must map actual typed switch names to native nodes")
    startup = topology.get("incremental_startup") if model is not None else None
    if startup:
        delay = model["feedback_delay_clocks"]
        if (type(startup.get("mode")) is not int or startup["mode"] != delay
                or startup.get("initial_feedback") != ("zero_pipeline" if delay else "fresh_current_decision")
                or type(startup.get("active_transfers")) is not int or startup["active_transfers"] < 1):
            raise ValueError("native transfer startup differs from the declared loop")
    groups, columns, reset_gates, switches_used = [], [], [], set()
    for stage in range(1, order + 1):
        if model is not None:
            integrating = model["state_nets"][stage - 1]
            sums = {branches[name]["summing_node"] for role, name in declared_paths[stage]}
            if len(sums) != 1:
                raise ValueError("declared state transfer paths reach different summing nodes")
            terminals = {integrating, next(iter(sums))}
            stored = [device for device in devices if device.get("role") in ("cap", "capacitor")
                      and set(device.get("nets") or []) == terminals]
            stage_paths = declared_paths[stage]
        else:
            integrating = names["integrating"].format(i=stage)
            stored = [device for device in devices
                      if device.get("name") == integrating or re.fullmatch(
                          re.escape(integrating) + r"_u\d+", str(device.get("name", "")))]
            stage_paths = [(role, names[role].format(i=stage)) for role in ("sampling", "feedback")]
        if (not stored or any(device.get("role") not in ("cap", "capacitor")
                              or len(device.get("nets") or []) != 2 for device in stored)
                or len({device["name"] for device in stored}) != len(stored)
                or (len(stored) > 1 and any(device["name"] == integrating for device in stored))
                or len({frozenset(device["nets"]) for device in stored}) != 1):
            raise ValueError("typed integrating capacitor is absent or ambiguous: " + integrating)
        storage_nodes = set(stored[0]["nets"])
        if len(storage_nodes) != 2:
            raise ValueError("typed integrating capacitor is shorted: " + integrating)
        reset_pair = [device for device in devices if device.get("role") == "pmos"
                      and len(device.get("nets") or []) == 4
                      and {device["nets"][0], device["nets"][2]} == storage_nodes]
        if len(reset_pair) != 1:
            raise ValueError("typed integrating reset switch is absent or ambiguous: " + integrating)
        reset_gates.append(reset_pair[0]["nets"][1])
        for role, name in stage_paths:
            branch = branches.get(name)
            if not branch:
                raise ValueError("native transfer branch is absent or ambiguous: " + name)
            if branch["summing_node"] not in storage_nodes:
                raise ValueError("native transfer branch does not reach its declared integrator: " + name)
            endpoints = {branch["top_plate"], branch["summing_node"]}
            switches = [device for device in devices if len(device.get("nets") or []) == 4
                        and {device["nets"][0], device["nets"][2]} == endpoints]
            gates, source_gates = {}, {}
            for polarity in ("nmos", "pmos"):
                found = [device for device in switches if device.get("role") == polarity]
                if len(found) != 1:
                    raise ValueError("native transfer requires one actual nMOS/pMOS switch pair: " + name)
                switch = found[0]
                source_gates[polarity] = switch["nets"][1]
                switches_used.add(switch["name"])
                node = node_map.get(switch["name"]) if node_map is not None else prefix + "." + switch["nets"][1]
                if not isinstance(node, str) or not re.fullmatch(r"[A-Za-z0-9_.:#/$-]+", node):
                    raise ValueError("actual native transfer gate node is absent: " + switch["name"])
                gates[polarity] = f"v({node})"
                gates[polarity + "_switch"] = switch["name"]
                if gates[polarity] not in columns:
                    columns.append(gates[polarity])
            if gates["nmos"] == gates["pmos"]:
                raise ValueError("native transfer switch gates are not complementary: " + name)
            group = {"capacitor": name, "stage": stage, "branch": role,
                     "n_switch": gates["nmos_switch"], "p_switch": gates["pmos_switch"],
                     "n_gate": gates["nmos"], "p_gate": gates["pmos"]}
            if startup:
                paths = [path for path in startup.get("paths", [])
                         if path.get("capacitor") == path_bases.get(name, name)]
                kinds = {"dac"} if role == "dac" else {"dac_shared"} if role == "dac_shared" else {"input_or_state", "dac_shared"} if role == "input" else {"input_or_state"}
                if (len(paths) != 1 or paths[0].get("kind") not in kinds
                        or set(paths[0].get("transfer_devices", [])) != {group["n_switch"], group["p_switch"]}
                        or paths[0].get("transfer_net") != source_gates["nmos"]
                        or paths[0].get("transfer_bar_net") != source_gates["pmos"]):
                    raise ValueError("native transfer startup path differs from the actual switches: " + name)
                group["first_update_offset_clocks"] = delay if role == "dac" else 0
            groups.append(group)
    if len(set(reset_gates)) != 1:
        raise ValueError("typed integrators do not share the observed reset")
    if node_map is None and reset_node.rsplit(".", 1)[-1] != reset_gates[0]:
        raise ValueError("remapped reset requires actual transfer_gate_nodes observations")
    if node_map is not None and set(node_map) != switches_used:
        raise ValueError("transfer_gate_nodes differs from the actual typed transfer switch inventory")
    timing = {"kind": "source_derived_sc_transfer_gates_v1", "columns": columns, "groups": groups}
    if startup:
        timing["initial_feedback"] = startup["initial_feedback"]
    return timing


def _extra_node_voltages(netlist: Path | None, source: str, settings: dict,
                         reset: str, prefix_columns: list[str]) -> dict | None:
    """Bind optional local DUT nodes to the delivered instance and source."""
    if "extra_node_voltages" not in settings:
        return None
    from _pad_ring import parse_spice_subckts
    from analog_netlist_connectivity_check import _device_nets

    requested = settings["extra_node_voltages"]
    if not isinstance(requested, dict) or "nodes" not in requested:
        raise ValueError("extra voltage observables require declared nodes")
    if netlist is None or not netlist.is_file() or netlist.is_symlink():
        raise ValueError("extra voltage observables require the delivered netlist")
    netlist_bytes = netlist.read_bytes()
    nodes = requested["nodes"]
    if (not isinstance(nodes, list) or not nodes
            or any(not isinstance(node, str) or not re.fullmatch(r"[A-Za-z0-9_:$-]+", node) for node in nodes)
            or len({node.casefold() for node in nodes}) != len(nodes)):
        raise ValueError("extra voltage observable nodes must be explicit and unique")
    circuits = parse_spice_subckts(netlist_bytes.decode(), preserve_parameters=True, reject_duplicates=True)
    if len(circuits) != 1:
        raise ValueError("extra voltage observables require one flat delivered subcircuit")
    circuit, (ports, body) = next(iter(circuits.items()))
    inventory, device_names = {node.casefold() for node in ports}, set()
    for tokens in body:
        if tokens[0].startswith('.'):
            continue
        name = tokens[0].casefold()
        if name in device_names:
            raise ValueError("extra voltage observable source has duplicate device names")
        device_names.add(name)
        terminals = _device_nets(' '.join(tokens))
        if terminals is None:
            count = 4 if name.startswith('m') else 2 if name[:1] in ('r', 'c', 'l', 'v', 'i') else 0
            if not count or len(tokens) < count + 2:
                raise ValueError("extra voltage observable source device terminals are unavailable")
            terminals = tokens[1:1 + count]
        inventory.update(node.casefold() for node in terminals)
    includes = re.findall(r'''(?im)^\s*\.include\s+(?:"([^"]+)"|'([^']+)'|(\S+))\s*$''', source)
    if sum(Path(next(part for part in match if part)).resolve() == netlist.resolve() for match in includes) != 1:
        raise ValueError("extra voltage observable source is not the unique delivered include")
    instance = reset.rsplit('.', 1)[0]
    matches = [line.split() for line in source.splitlines()
               if line.split() and line.split()[0].casefold() == instance.casefold()]
    if (len(matches) != 1 or len(matches[0]) != len(ports) + 2
            or matches[0][-1].casefold() != circuit.casefold()
            or circuit.casefold() in {name.casefold() for name in parse_spice_subckts(source)}):
        raise ValueError("extra voltage observable DUT instance or subcircuit is ambiguous")
    port_map = {port.casefold(): node for port, node in zip(ports, matches[0][1:-1])}
    columns = []
    for node in nodes:
        if node.casefold() not in inventory:
            raise ValueError("extra voltage observable node is absent from delivered devices: " + node)
        actual = port_map.get(node.casefold(), instance + '.' + node)
        if not re.fullmatch(r"[A-Za-z0-9_.:$-]+", actual):
            raise ValueError("extra voltage observable instance node is unsafe")
        column = f"v({actual})"
        if column.casefold() in {name.casefold() for name in prefix_columns + columns}:
            raise ValueError("extra voltage observable column duplicates an existing probe")
        columns.append(column)
    return {"netlist": {'path': str(netlist.resolve())},
            "nodes": list(nodes), "columns": columns, "prefix_columns": list(prefix_columns)}


def sampled_capture(path: Path, first_clock_s: float, period_s: float,
                    high_v: float, sample_fraction: float = 0.9,
                    timing: dict | None = None, observables: dict | None = None,
                    encoding: dict | None = None) -> dict:
    """Stream time/output/reset/input columns; retain only clock samples."""
    if period_s <= 0 or high_v <= 0 or not 0 < sample_fraction < 1:
        raise ValueError("invalid capture clock or sampling phase")
    samples, releases, assertions = [], [], []
    columns = (timing or {}).get("columns") or []
    extra_columns = (observables or {}).get("columns") or []
    groups = (timing or {}).get("groups") or []
    outputs = len(encoding["output_nodes"]) if encoding else 1
    reset_index, input_index, phase_index = outputs + 1, outputs + 2, outputs + 3
    pulses = [[] for _ in groups]
    opened = [None for _ in groups]
    indices = [(phase_index + columns.index(group["n_gate"]), phase_index + columns.index(group["p_gate"])) for group in groups]
    previous = None
    phase_header = False
    next_sample = first_clock_s + sample_fraction * period_s
    rows = 0
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt") as stream:
        for line in stream:
            fields = line.split()
            try:
                row = tuple(float(value) for value in fields)
            except ValueError:
                if columns and fields and fields[0].casefold() == "time":
                    if observables and [field.casefold() for field in fields] != [
                            name.casefold() for name in ["time", *observables["prefix_columns"], *extra_columns]]:
                        raise ValueError("native observable header differs from the declared columns")
                    if [field.casefold() for field in fields[phase_index:]] != [name.casefold() for name in columns + extra_columns]:
                        raise ValueError("native transfer phase header differs from the source-derived probes")
                    if encoding and [field.casefold() for field in fields[1:outputs+1]] != [
                            f"v({node})".casefold() for node in encoding["output_nodes"]]:
                        raise ValueError("native decision output header differs from the loop declaration")
                    phase_header = True
                elif fields:
                    try:
                        float(fields[0])
                    except ValueError:
                        continue
                    raise ValueError("non-numeric native capture columns")
                continue
            if columns and not phase_header:
                raise ValueError("native transfer phase header is absent")
            if len(row) != phase_index + len(columns) + len(extra_columns):
                if columns and len(row) >= 4:
                    raise ValueError("native capture columns differ from the declared columns")
                continue
            if not all(math.isfinite(value) for value in row):
                raise ValueError("non-finite native capture value")
            rows += 1
            if previous is None and row[0] > next_sample:
                raise ValueError("native capture begins after its first sampling instant")
            if previous is not None:
                if row[0] <= previous[0]:
                    raise ValueError("native capture times are not strictly increasing")
                if previous[reset_index] <= high_v / 2 < row[reset_index]:
                    fraction = (high_v / 2 - previous[reset_index]) / (row[reset_index] - previous[reset_index])
                    releases.append(previous[0] + fraction * (row[0] - previous[0]))
                if previous[reset_index] > high_v / 2 >= row[reset_index]:
                    fraction = (high_v / 2 - previous[reset_index]) / (row[reset_index] - previous[reset_index])
                    assertions.append(previous[0] + fraction * (row[0] - previous[0]))
                threshold = high_v / 2
                for group, (ni, pi) in enumerate(indices):
                    was_on = previous[ni] > threshold and previous[pi] < threshold
                    is_on = row[ni] > threshold and row[pi] < threshold
                    if was_on == is_on:
                        continue
                    crossings = []
                    for index, rising in ((ni, is_on), (pi, not is_on)):
                        a, b = previous[index], row[index]
                        crossed = a <= threshold < b if rising else a >= threshold > b
                        if crossed:
                            crossings.append(previous[0] + (threshold - a) * (row[0] - previous[0]) / (b - a))
                    when = (max(crossings) if is_on else min(crossings)) if crossings else row[0]
                    if is_on:
                        opened[group] = when
                    else:
                        pulses[group].append({"start_s": opened[group], "end_s": when})
                        opened[group] = None
                while next_sample <= row[0]:
                    value = row if next_sample == row[0] else previous
                    if encoding:
                        decision, margin = decimator.decision_value(value[1:outputs+1],
                            [high_v * x for x in encoding["threshold_fractions"]], encoding["codes"])
                    else:
                        decision, margin = (1.0 if value[1] > high_v / 2 else -1.0), abs(value[1] - high_v / 2)
                    samples.append({"time_s": next_sample, "decision": decision,
                                    "decision_margin_v": margin,
                                    "output_v": value[1], "reset_v": value[reset_index], "input_v": value[input_index]})
                    next_sample += period_s
            previous = row
    for group, start in enumerate(opened):
        if start is not None:
            pulses[group].append({"start_s": start, "end_s": None})
    return {"samples": samples, "reset_releases_s": releases, "reset_assertions_s": assertions, "rows_read": rows,
            "end_s": previous[0] if previous else None, "sample_fraction": sample_fraction,
            "transfer_pulses": pulses}


def decode_capture(path: Path, clock: tuple, declaration: dict,
                   settings: dict) -> dict:
    """Decode only complete conversions bounded by observed reset releases."""
    first, period, high = clock
    timing = declaration.get("native_timing")
    if not isinstance(timing, dict) or timing.get("kind") != "source_derived_sc_transfer_gates_v1" or not timing.get("groups"):
        return {"conversions": [], "discarded_intervals": [{"reason": "native_transfer_phase_attribution_absent"}],
                "alignment": DECODER_REVISION}
    observables = declaration.get("extra_node_voltages")
    requested = settings.get("extra_node_voltages")
    if observables is not None or "extra_node_voltages" in settings:
        if (not isinstance(observables, dict) or not isinstance(requested, dict) or requested['nodes'] != observables.get('nodes')):
            raise ValueError("native observable declaration differs from executed settings")
    model = declaration.get("loop_model")
    if model is not None:
        decimator.validate_loop_model(model)
    offsets = [group.get("first_update_offset_clocks", 0) for group in timing["groups"]]
    startup = "initial_feedback" in timing or any("first_update_offset_clocks" in group for group in timing["groups"])
    if startup:
        delay = (model or {}).get("feedback_delay_clocks")
        if (type(delay) is not int or delay not in (0, 1)
                or type(declaration.get("feedback_delay_clocks")) is not int
                or declaration["feedback_delay_clocks"] != delay
                or timing.get("initial_feedback") != ("zero_pipeline" if delay else "fresh_current_decision")
                or type(declaration.get("active_transfers")) is not int or declaration["active_transfers"] < 1
                or any("first_update_offset_clocks" not in group or type(offset) is not int
                       or offset != (delay if group.get("branch") == "dac" else 0)
                       for group, offset in zip(timing["groups"], offsets))):
            return {"conversions": [], "discarded_intervals": [{"reason": "native_transfer_startup_declaration_invalid"}],
                    "alignment": DECODER_REVISION}
    capture = sampled_capture(path, first, period, high, settings.get("sample_fraction", 0.9), timing,
                              observables, (model or {}).get("decision_encoding"))
    window = int(declaration["window_clocks"])
    samples = capture.pop("samples")
    transfer_pulses = capture.pop("transfer_pulses")
    releases = capture["reset_releases_s"]
    decoded, discarded = [], []
    for left, right in zip(releases, releases[1:]):
        # Registered decisions are owned by their observation instant, not by
        # a guessed rising-edge integration phase. A switched-capacitor stage
        # may transfer on clock LOW immediately after reset release.
        sample_origin = first + capture["sample_fraction"] * period
        start = max(0, math.ceil((left - sample_origin) / period - 1e-9))
        period_stop = max(0, math.ceil((right - sample_origin) / period - 1e-9))
        assertions = [value for value in capture["reset_assertions_s"] if left < value < right]
        if start < 0 or period_stop - start != window or period_stop > len(samples) or len(assertions) != 1:
            discarded.append({"release_s": left, "next_release_s": right,
                              "clock_slots": period_stop - start, "assertions": len(assertions)})
            continue
        assertion = assertions[0]
        active_indices = [index for index in range(start, period_stop) if samples[index]["reset_v"] > high / 2]
        buckets = []
        intervals = []
        invalid = None
        for pulses in transfer_pulses:
            selected = []
            for pulse in pulses:
                begin, end = pulse["start_s"], pulse["end_s"]
                if (end is not None and end <= left) or (begin is not None and begin >= assertion):
                    continue
                if begin is None or end is None or begin < left or end > assertion:
                    invalid = "transfer_pulse_overlaps_reset"
                    break
                index = math.floor((begin - first) / period + 1e-9)
                if not start <= index < period_stop:
                    invalid = "transfer_pulse_outside_clock_bucket"
                    break
                selected.append((index, begin, end))
            indices = [entry[0] for entry in selected]
            if indices and indices != list(range(indices[0], indices[-1] + 1)):
                invalid = invalid or "transfer_updates_not_contiguous"
            buckets.append(indices)
            intervals.append(selected)
        if not invalid and any(indices != active_indices[offset:] for indices, offset in zip(buckets, offsets)):
            invalid = "transfer_branches_disagree"
        if not invalid and startup and len(active_indices) != declaration["active_transfers"]:
            invalid = "transfer_updates_do_not_cover_declared_active_clocks"
        transfer_starts = []
        if not invalid:
            by_bucket = [{entry[0]: entry for entry in entries} for entries in intervals]
            for index in active_indices:
                concurrent = [entries[index] for entries in by_bucket if index in entries]
                if not concurrent:
                    invalid = "transfer_decision_phase_inconsistent"
                    break
                begin = max(entry[1] for entry in concurrent)
                end = min(entry[2] for entry in concurrent)
                sample = samples[index]
                if begin >= end or sample["time_s"] < begin or sample["reset_v"] <= high / 2:
                    invalid = "transfer_decision_phase_inconsistent"
                    break
                transfer_starts.append(begin)
        if invalid:
            discarded.append({"release_s": left, "reason": invalid})
            continue
        chosen = [samples[index] for index in active_indices]
        sample_count = len(chosen)
        if sample_count < 1:
            discarded.append({"release_s": left, "reason": "no_complete_conversion_clock"})
            continue
        held = [sample["input_v"] for sample in chosen]
        if max(held) - min(held) > max(1.0, max(abs(value) for value in held)) * 1e-12:
            discarded.append({"release_s": left, "reason": "input_not_held_during_conversion"})
            continue
        if "held_input_v" in settings and not math.isclose(sum(held) / sample_count,
                settings["held_input_v"], rel_tol=1e-12, abs_tol=1e-12):
            discarded.append({"release_s": left, "reason": "native_input_differs_from_executed_stimulus"})
            continue
        output, details = decimator.decimate([sample["decision"] for sample in chosen], sample_count,
            order=int(declaration["order"]), coeff=float(declaration["coeff"]),
            feedback_delay=int(declaration["feedback_delay_clocks"]),
            topology=declaration.get("loop_topology", "cifb"), loop_model=model)
        if not output:
            discarded.append({"release_s": left, "reason": details})
            continue
        decoded.append({"release_s": left, "next_release_s": right,
                        "clock_slots": sample_count, "reset_period_clocks": window,
                        "active_update_clocks": sample_count,
                        "excluded_reset_active_slots": period_stop - start - sample_count,
                        "transfer_groups": len(timing["groups"]),
                        "first_transfer_s": transfer_starts[0],
                        "last_transfer_s": transfer_starts[-1],
                        "first_sample_s": chosen[0]["time_s"], "last_sample_s": chosen[-1]["time_s"],
                        "ignored_zero_weight_decisions": 0,
                        "decoded": output[0], "input_v": sum(held) / sample_count,
                        "decisions": [sample["decision"] for sample in chosen],
                        "minimum_decision_margin_v": min(sample["decision_margin_v"] for sample in chosen),
                        "decimator": details})
    return {**capture, "conversions": decoded, "discarded_intervals": discarded,
            "alignment": DECODER_REVISION}


def fit_coherent_sndr(values: list[float], tone_bin: int, target_bits: float | None) -> dict:
    """Numerical instrument only; native provenance is checked by its caller.

    `target_bits` is the source ENOB minimum. None means the source documents
    ENOB as an observation: the value is reported and no limit is applied.
    """
    length = len(values)
    if length < 2 or tone_bin < enob_check._MIN_SIGNAL_CYCLES or math.gcd(length, tone_bin) != 1 or 3 * tone_bin >= length / 2:
        raise ValueError("coherent record must resolve the tone and three harmonics")
    if not all(math.isfinite(value) for value in values):
        return {"status": "NOT_MEASURED", "detail": "non-finite conversion result"}
    mean = sum(values) / length
    angles = [2 * math.pi * tone_bin * index / length for index in range(length)]
    sine = 2 * sum((value - mean) * math.sin(angle) for value, angle in zip(values, angles)) / length
    cosine = 2 * sum((value - mean) * math.cos(angle) for value, angle in zip(values, angles)) / length
    signal = (sine * sine + cosine * cosine) / 2
    residual = sum((value - mean - sine * math.sin(angle) - cosine * math.cos(angle)) ** 2
                   for value, angle in zip(values, angles)) / length
    if max(values) == min(values) or signal <= 0:
        return {"status": "FAIL", "detail": "native decoded output carries no input-tone signal"}
    if residual <= signal * 1e-30:
        return {"status": "NOT_MEASURED", "detail": "no finite residual above stored numerical precision"}
    sndr = 10 * math.log10(signal / residual)
    bits = (sndr - 1.76) / 6.02
    observed = target_bits is None
    return {"status": "PASS" if observed or bits >= target_bits else "FAIL",
            "measurements": {"sndr_db": sndr, "enob": bits},
            "target_bits": target_bits,
            **({"enob_limit": None, "enob_role": "observation: the source declares no ENOB minimum"}
               if observed else {}),
            "samples": length, "tone_bin": tone_bin,
            "method": "matched_incremental_decimation_coherent_fundamental_fit_all_residual",
            "scope": "deterministic native transient SNDR at the recorded input amplitude; transient device noise not added"}


def _native_argv(settings, tool, deck):
    policy = settings.get("openmp_wait_policy", "PASSIVE")
    return ["env", "-u", "GOMP_SPINCOUNT",
            f"OMP_NUM_THREADS={int(settings.get('threads', 4))}", f"OMP_WAIT_POLICY={policy}",
            *(["GOMP_SPINCOUNT=0"] if policy == "PASSIVE" else []), tool, "-b", str(deck)]


def _startup_paths(tool, cwd, environment):
    """The system and user startup search used by the existing local launcher."""
    prefix = Path(tool).parent.parent
    scripts = Path(environment.get("SPICE_SCRIPTS") or prefix / "share/ngspice/scripts")
    user = Path(environment.get("SPICE_USERINIT_DIR") or environment.get("HOME") or cwd)
    return sorted({str((scripts / "spinit").resolve()), str((user / ".spiceinit").resolve()),
                   str((Path(cwd) / ".spiceinit").resolve())})


def validate_point(record: dict) -> tuple:
    """Read native captures and logs, then redo the decode."""
    views = record.get("native_inputs") or {}
    if not declared_dut_consumed(views):
        return False, "declared native DUT is absent from the executed include closure"
    declaration = record.get("incremental_decode")
    if not isinstance(declaration, dict) or not declaration.get("native_timing"):
        return False, "legacy native capture lacks source-derived transfer phase probes"
    capture = record.get("capture") or {}
    path = Path(capture.get("path") or "__missing_conversion_capture__")
    if not path.is_file():
        return False, "native conversion capture is absent or stale"
    try:
        if path.suffix == ".gz" and capture.get("encoding") != "gzip":
            return False, "compressed native capture lacks its lossless encoding receipt"
        if capture.get("encoding", "raw") not in ("raw", "gzip"):
            return False, "unknown native capture encoding"
    except (OSError, EOFError, ValueError):
        return False, "compressed native capture cannot be read losslessly"
    executions = record.get("executions") or []
    if len(executions) != 1:
        return False, "native conversion requires one execution"
    execution = executions[0]
    log = Path(execution.get("log") or "__missing_conversion_log__")
    if execution.get("returncode") != 0 or not log.is_file() or log.is_symlink():
        return False, "native conversion did not complete with its recorded log"
    transcript = log.read_text(errors="replace")
    if native_failed(transcript):
        return False, "native conversion log reports a numerical/analysis failure"
    native_rows = list(re.finditer(r"(?m)^[ \t]*No\. of Data Rows[ \t]*:[ \t]*(.*)$", transcript))
    if len(native_rows) != 1 or not re.fullmatch(r"[1-9][0-9]*", native_rows[0][1].strip()):
        return False, "native conversion log lacks one positive transient row count"
    rows = native_rows[0]
    titles = list(re.finditer(r"(?m)^Circuit:[ \t]*(\S.*)$", transcript))
    footers = list(re.finditer(r"(?m)^Note: Simulation executed from \.control section[ \t]*$", transcript))
    if len(titles) != 1 or len(footers) != 1 or not titles[0].end() < rows.start() < footers[0].start():
        return False, "native conversion log lacks the complete batch transcript"
    try:
        deck_path = Path(views["deck"]["path"])
        if deck_path.is_symlink():
            return False, "native conversion deck is outside its declared phase directory"
        with deck_path.open(errors="replace") as deck:
            if titles[0][1].strip().casefold() != deck.readline().strip().casefold():
                return False, "native conversion log circuit differs from the prepared deck"
        decoded = decode_capture(path, tuple(record["clock"]), declaration, record["settings"])
    except (OSError, EOFError, ValueError, KeyError, TypeError) as exc:
        return False, "native capture cannot be decoded: " + str(exc)
    if rows[1].strip() != str(decoded["rows_read"]):
        return False, "native transient row count differs from the capture"
    if not decoded.get("conversions"):
        return False, "no complete observed native reset conversion"
    return True, "current native reset-aligned conversion"


def decoded_point(record: dict) -> dict:
    return decode_capture(Path(record["capture"]["path"]), tuple(record["clock"]),
                          record["incremental_decode"], record["settings"])


def write_decoder_replay(record: dict, point_path: Path) -> dict:
    """Decode the completed native capture and save the current analysis."""
    point_path = Path(point_path).resolve()
    original = json.loads(point_path.read_text())
    valid, why = validate_point(original)
    if not valid:
        raise ValueError(why)
    decoded = decoded_point(original)
    report = {"status": "PASS", "original_point": {'path': str(point_path)},
              "decoder": {'program': 'analog_incremental_capture.py', 'revision': DECODER_REVISION},
              "capture": original["capture"], "native_inputs": original["native_inputs"],
              "executions": original["executions"], "decoded": decoded}
    destination = point_path.parent / "decoder-replay.json"
    write_json(destination, report)
    return {"decoded": decoded, "receipt": {'path': str(destination)}}


# ---------------------------------------------------------------- known-stimulus calibration (A06 row 9)
# The bench (capture -> sampling -> reset/transfer attribution -> decimation)
# is calibrated by feeding it a stimulus whose answer is known exactly: the
# point's own native capture keeps every column the circuit drove (time base,
# reset, held input, transfer-gate phases), and only the sampled decision
# output is replaced by an ideal source carrying Schreier's simulateDSM
# bitstream for the declared loop and the held input. That source is timed by
# the circuit's own transfer phases: bit k is driven from the start of the
# circuit's k-th transfer pulse after a reset release to the start of the
# next one. The unchanged `decode_capture` then runs on that capture; every
# recovered decision must equal the reference bit and every decoded code the
# reference code. The reference code is the loop's own identity
# u - x_last[N] / W (terminal residual of simulateDSM's state over the input
# weight W); the only allowance is the floating-point rounding bound of the
# two N-term computations (Higham, gamma_N), not a tolerance of ours.
#
# Feedback-delay reading (one reading for the reference and the plugin's
# ideal quantization reference, `held_input_decodes`): D=0 decides on the
# sampled state (y[n] = c.x[n] + c0 u[n]); D=1 decides in the transfer phase
# on the updated state (y[n] = c.x[n+1]) and that decision is fed back at the
# next update -- the loop producer's own definition (analog_ciff: "D=0 decides
# during sampling; D=1 holds the summer for the transfer-phase decision").
# The decoder itself only needs d[n] = decision[n-D] and is reading-free.

def _reference_loop(model: dict, u: float, count: int):
    """simulateDSM decisions, terminal state x[count] and input weight W."""
    import numpy as np
    import deltasigma
    model = decimator.validate_loop_model(model)
    A = np.asarray(model["transition"], dtype=float)
    b = np.asarray(model["input_vector"], dtype=float)
    g = np.asarray(model["feedback_vector"], dtype=float)
    c = np.asarray(model["feedforward_weights"], dtype=float)
    c0, k0, delay = model["input_feedforward"], model["feedback_compensation"], model["feedback_delay_clocks"]
    order = len(b)
    levels = [float(x) for x in model["quantizer_levels"]]
    nlev = len(levels)
    if levels != [float(x) for x in range(-nlev + 1, nlev, 2)]:
        raise ValueError("declared quantizer levels are not the simulateDSM alphabet")
    thresholds = model.get("quantizer_thresholds")
    if thresholds is not None and [float(x) for x in thresholds] != [(x + z) / 2 for x, z in zip(levels, levels[1:])]:
        raise ValueError("declared quantizer thresholds are not the mid-points simulateDSM uses")
    if delay not in (0, 1) or k0 or (delay and c0):
        raise ValueError("the declared delay/compensation has no defined decision reading")
    # simulateDSM state s: D=0 -> s[n] = x[n]; D=1 -> s[n] = x[n+1], so its
    # quantizer reads the transfer-phase (updated) state and its feedback
    # enters the following update.
    abcd = np.zeros((order + 1, order + 2))
    abcd[:order, :order], abcd[:order, order], abcd[:order, order + 1] = A, b, g
    abcd[order, :order], abcd[order, order] = c, c0
    x0 = b * u if delay else np.zeros(order)
    v, states = deltasigma.simulateDSM(u * np.ones(count), abcd, nlev=nlev, x0=x0.copy())[:2]
    v, states = np.asarray(v).reshape(-1), np.asarray(states).reshape(order, -1)
    # states[:, i] is s after sample i: x[i+1] (D=0) or x[i+2] (D=1); x[count] is the terminal state.
    index = count - 2 if delay else count - 1
    final = x0 if index < 0 else states[:, index]
    # Input weight W and per-decision weights of the last state, from A, b, g.
    response, weight, decision_terms = np.eye(order)[order - 1], 0.0, 0.0
    for _ in range(count):
        weight += float(response @ b)
        decision_terms += abs(float(response @ g))
        response = response @ A
    return ([float(x) for x in v], float(final[order - 1]), weight, decision_terms,
            abcd.tolist(), x0.tolist(), getattr(deltasigma, "__version__", None))


def _capture_rows(path: Path):
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt") as stream:
        for line in stream:
            yield line


def reference_capture(native: Path, destination: Path, clock: tuple, declaration: dict, bits: list) -> dict:
    """The native capture with its decision output driven by `bits`.

    Releases and transfer-phase starts are located here from the circuit's own
    reset and first transfer-gate columns (threshold at half the clock high
    level), independently of the bench's sampling code. Every interval
    between releases gets the same reference bits (one held input per point).
    """
    high = clock[2]
    model = declaration["loop_model"]
    encoding = model.get("decision_encoding")
    nodes = (encoding or {}).get("output_nodes") or [None]
    codes = {float(level): code for code, level in (encoding or {}).get("codes", [])} or {1.0: [1], -1.0: [0]}
    group = declaration["native_timing"]["groups"][0]
    rows, header = [], None
    for line in _capture_rows(native):
        fields = line.split()
        try:
            rows.append([float(x) for x in fields])
        except ValueError:
            if fields and fields[0].casefold() == "time":
                header = fields
    if header is None:
        raise ValueError("native capture header is absent")
    names = [name.casefold() for name in header]
    outputs, reset = len(nodes), len(nodes) + 1
    n_gate, p_gate = names.index(group["n_gate"].casefold()), names.index(group["p_gate"].casefold())
    threshold = high / 2
    releases, starts, previous = [], [], None
    for row in rows:
        if previous is not None:
            if previous[reset] <= threshold < row[reset]:
                releases.append(row[0])
            was = previous[n_gate] > threshold and previous[p_gate] < threshold
            now = row[n_gate] > threshold and row[p_gate] < threshold
            if now and not was and row[reset] > threshold:
                starts.append(row[0])
        previous = row
    _first, period, _high = clock
    window = int(declaration["window_clocks"])
    # Complete conversions by the declaration alone: consecutive releases one
    # declared reset period apart (a startup partial interval is not one).
    periods = [(left, right) for left, right in zip(releases, releases[1:])
               if abs((right - left) - window * period) < period / 2]
    complete = len(periods)
    pulses_per_conversion = [sum(left < t < right for t in starts) for left, right in periods]
    schedule = []  # (start_s, end_s, level)
    for left, right in zip(releases, releases[1:] + [math.inf]):
        pulses = [t for t in starts if left < t < right]
        for k, level in enumerate(bits[:len(pulses)]):
            schedule.append((pulses[k], pulses[k + 1] if k + 1 < len(pulses) else right, level))
    low = codes[min(codes)]
    destination.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(destination, "wt") as stream:
        stream.write(" ".join(header) + "\n")
        index = 0
        for row in rows:
            while index < len(schedule) and schedule[index][1] <= row[0]:
                index += 1
            active = index < len(schedule) and schedule[index][0] <= row[0] < schedule[index][1]
            code = codes[schedule[index][2]] if active else low
            values = [high * bit for bit in code]
            stream.write(" ".join(f"{x:.17g}" for x in [row[0], *values, *row[outputs + 1:]]) + "\n")
    return {"path": str(destination), "releases": len(releases), "transfer_starts": len(starts),
            "driven_updates": len(schedule), "complete_conversions": complete,
            "transfer_pulses_per_conversion": pulses_per_conversion}


def circuit_vs_ideal(conversion: dict, bits: list, code: float) -> dict:
    """Observation only: the circuit's decisions and code beside the ideal loop's.

    Two unrelated +/-1 streams of the reference's density p differ in about
    N(1 - p^2 - (1-p)^2) places, so the count alone does not show alignment;
    the first differing index and the decoded codes are reported with it.
    """
    dut = [float(x) for x in conversion.get("decisions", [])]
    density = sum(x > 0 for x in bits) / len(bits) if bits else 0.0
    return {"differing_decisions": sum(a != b for a, b in zip(dut, bits)) + abs(len(dut) - len(bits)),
            "of": len(bits), "first_difference_index": next((i for i, (a, b) in enumerate(zip(dut, bits)) if a != b), None),
            "unrelated_streams_expectation": len(bits) * (1 - density ** 2 - (1 - density) ** 2),
            "native_decoded_code": conversion.get("decoded"), "ideal_loop_code": code,
            "meaning": ("transistor-level decisions that differ from the ideal loop; not a calibration error and not "
                        "graded. The count is near what two unrelated streams of this density give, so it is not "
                        "alignment evidence; compare the decoded codes instead")}


def decoder_injection_check(record: dict, point_path: Path) -> dict:
    """Unit-level check of the decoder only (not the row value): the unchanged
    decode on the native capture with an injected ideal bitstream."""
    out = {"status": "NOT_MEASURED", "scope": "decoder only; not the row value",
           "not_exercised": ["the saved output node (the injection replaces the captured column)",
                             "the circuit's decision-valid window (injected validity follows the bench's own transfer-gate rule)",
                             "analog thresholding/settling of the comparator output and the simulator's time step on that node"],
           "criterion": "equality: recovered decisions and decoded codes vs the injected simulateDSM reference (min 0, max 0)",
           "reference": "python-deltasigma simulateDSM on the declared loop, injected as the sampled output, timed by the circuit's transfer phases"}
    try:
        try:
            import deltasigma  # noqa: F401
        except ImportError as exc:
            out["detail"] = "independent reference unavailable: python-deltasigma (module deltasigma) is not installed: " + str(exc)
            return out
        declaration, settings = record["incremental_decode"], record["settings"]
        model = declaration["loop_model"]
        voltages = settings["nominal_condition"]["voltages"]
        high, low = float(voltages["reference_high_v"]["value"]), float(voltages["reference_low_v"]["value"])
        scale = float(model["normalization"]["full_scale_over_reference"])
        if not high > low or not scale > 0:
            raise ValueError("declared reference potentials/normalization are not usable")
        # Declared normalization: relative to the common mode (the reference
        # midpoint), divided by the DAC full scale.
        u = (float(settings["held_input_v"]) - (high + low) / 2) / ((high - low) / 2 * scale)
        count = declaration.get("active_transfers")
        target = Path(point_path).parent / "calibration-reference.dat.gz"
        if type(count) is not int or count < 1:
            # Undeclared: the circuit's own transfer pulses per complete conversion.
            counts = set(reference_capture(Path(record["capture"]["path"]), target, tuple(record["clock"]),
                                           declaration, [])["transfer_pulses_per_conversion"])
            if len(counts) != 1 or not min(counts):
                raise ValueError("no declared or uniquely observed active update count")
            count = counts.pop()
        try:
            bits, last, weight, terms, abcd, x0, version = _reference_loop(model, u, count)
        except Exception as exc:  # noqa: BLE001 - any failure of the reference module is NOT_MEASURED
            raise ValueError(f"reference loop failed: {type(exc).__name__}: {exc}") from exc
        if not weight or not math.isfinite(weight):
            raise ValueError("declared loop gives zero input weight at the terminal state")
        code = u - last / weight
        # gamma_N rounding bound of the decoder sum and of the reference state (Higham, ch. 3).
        n = count + len(model["input_vector"])
        rounding = n * 2.0 ** -52 / (1 - n * 2.0 ** -52) * (terms + abs(weight * u) + abs(last)) / abs(weight)
        injected = reference_capture(Path(record["capture"]["path"]),
                                     target,
                                     tuple(record["clock"]), declaration, bits)
        expected = injected["complete_conversions"]
        if not expected:
            raise ValueError("the native capture holds no complete declared reset period")
        recovered = decode_capture(Path(injected["path"]), tuple(record["clock"]), declaration, settings)
        rows, mismatches = [], 0
        for conversion in recovered["conversions"]:
            got = [float(x) for x in conversion.get("decisions", [])]
            bit_errors = sum(a != b for a, b in zip(got, bits)) + abs(len(got) - len(bits))
            code_error = abs(float(conversion["decoded"]) - code)
            rows.append({"release_s": conversion["release_s"], "bit_mismatches": bit_errors,
                         "decoded": conversion["decoded"], "reference_code": code, "code_error": code_error,
                         "code_agrees": code_error <= rounding,
                         "first_difference_index": next((i for i, (a, b) in enumerate(zip(got, bits)) if a != b), None)})
            mismatches += bit_errors + (code_error > rounding)
        missing = max(0, expected - len(recovered["conversions"]))
        mismatches += missing
        observation = None
        native = decode_capture(Path(record["capture"]["path"]), tuple(record["clock"]), declaration, settings)
        if native["conversions"]:
            observation = circuit_vs_ideal(native["conversions"][0], bits, code)
        out.update(status="PASS" if mismatches == 0 else "FAIL", value=mismatches,
                   detail=(f"{mismatches} mismatches over {len(recovered['conversions'])} recovered conversion(s) "
                           f"({missing} expected conversion(s) not recovered) on the injected reference"),
                   conversions=rows, expected_conversions=expected, injected=injected,
                   normalized_input=u, held_input_v=settings["held_input_v"], reference_code=code,
                   rounding_bound=rounding, abcd=abcd, initial_state=x0,
                   decision_reading=("transfer-phase decision on the updated state, fed back at the next update"
                                     if model["feedback_delay_clocks"] else "decision on the sampled state"),
                   expected="".join("1" if x > 0 else "0" for x in bits),
                   circuit_vs_ideal_loop=observation, deltasigma_version=version)
        return out
    except (KeyError, TypeError, ValueError, IndexError, OSError, ArithmeticError) as exc:
        out["detail"] = "calibration not measured: " + str(exc)
        return out


# ---------------------------------------------------------------- in-deck behavioural reference (A06 row 9)
# The row-9 calibration of the delta-sigma bench runs the UNCHANGED bench
# (deck preparation, ngspice transient, .save/wrdata capture, decode) on an
# ideal behavioural model of the declared loop that replaces the modulator in
# the same deck: same subcircuit name and ports, and the same internal node
# names the bench reads (reset, transfer-gate phases, quantizer input). The
# model is built from ideal elements only: sampled integrators (master/slave
# track-and-hold pairs), an ideal clocked comparator with the ruled
# convention Q(0) = +1, and a window counter, all clocked by the deck's own
# clock source. Recovered decisions and codes must equal simulateDSM for the
# same loop and input, decision for decision (leader rule 2026-11-23):
#  - every decision is compared; the first mismatch fails the input when the
#    reference quantizer input there is locally resolvable by the run's own
#    tolerance (|y| > reltol*|y| + vntol), otherwise the input is NOT_MEASURED
#    from that decision on;
#  - observations: smallest non-structural |y_ref| and the largest
#    |y_ngspice - y_ref| at the quantizer-input node.
_TRACK_G, _TRACK_C, _LEAK_R = 1.0, 1e-9, 1e15  # ideal track/hold: 1 ns tracking, no droop that matters


def _spice_num(value: float) -> str:
    return f"{value:.17g}"


def behavioural_model(subckt: str, ports: list, roles: dict, declaration: dict, settings: dict,
                      clock: tuple, release_edge: int, quantizer_net: str, model: dict | None = None) -> str:
    """Subcircuit text of the ideal loop with the bench-visible node names."""
    model = decimator.validate_loop_model(model or declaration["loop_model"])
    A, b, g = model["transition"], model["input_vector"], model["feedback_vector"]
    c, c0 = model["feedforward_weights"], model["input_feedforward"]
    if model["feedback_delay_clocks"] != 1 or model["feedback_compensation"] or c0:
        raise ValueError("the behavioural reference implements the D=1 transfer-phase loop without k0/c0 only")
    encoding = model.get("decision_encoding") or {}
    outputs = encoding.get("output_nodes") or [roles["output"]]
    if [float(x) for x in model["quantizer_levels"]] != [-1.0, 1.0] or len(outputs) != 1:
        raise ValueError("the behavioural reference implements a 1-bit quantizer on one output node")
    timing = declaration["native_timing"]
    prefix = settings["reset_node"].rsplit(".", 1)[0] + "."

    def local(column):
        name = column[2:-1] if column.lower().startswith("v(") else column
        if not name.startswith(prefix):
            raise ValueError("bench timing node is not inside the modulator instance: " + column)
        return name[len(prefix):]
    transfer = {local(group[key]) for group in timing["groups"] if group.get("branch") != "dac" for key in ("n_gate",)}
    transfer_b = {local(group[key]) for group in timing["groups"] if group.get("branch") != "dac" for key in ("p_gate",)}
    feedback = {local(group[key]) for group in timing["groups"] if group.get("branch") == "dac" for key in ("n_gate",)}
    feedback_b = {local(group[key]) for group in timing["groups"] if group.get("branch") == "dac" for key in ("p_gate",)}
    reset = settings["reset_node"][len(prefix):]
    window, order = int(declaration["window_clocks"]), len(b)
    voltages = settings["nominal_condition"]["voltages"]
    scale = float(model["normalization"]["full_scale_over_reference"])
    vdd, vin, vp, vn, clk = (f"V({roles[key]})" for key in ("supply", "input", "reference_high", "reference_low", "clock"))
    ck = f"(({clk}) > 0.5*({vdd}))"
    count = "floor(V(ref_cm)+0.5)"
    k = f"({count}-{release_edge - 1})"
    low = f"(({k}) >= 0 && abs(({k})/{window} - floor(({k})/{window} + 0.5)) < {0.5 / window!r})"
    rstb = f"(1 - {low})"
    tr = f"((1 - {ck}) * {rstb})"
    valid = "(V(ref_fs) > 0.5)"
    u = f"(({vin}) - (({vp}) + ({vn}))/2) / ((({vp}) - ({vn}))/2*{_spice_num(scale)})"
    d = f"({valid} * ((V(ref_hd) > 0.5) ? 1 : -1))"
    s = [f"({valid} * V(ref_hs{i}))" for i in range(order)]
    t = [" + ".join([*(f"{_spice_num(A[i][j])}*{s[j]}" for j in range(order)),
                     f"{_spice_num(b[i])}*{u}", f"{_spice_num(g[i])}*{d}"]) for i in range(order)]
    y = " + ".join(f"{_spice_num(c[i])}*({t[i]})" for i in range(order))

    def hold(name, gate, target):
        return [f"bref_{name} 0 ref_{name} I={{{_spice_num(_TRACK_G)}*({gate})*(({target}) - V(ref_{name}))}}",
                f"cref_{name} ref_{name} 0 {_spice_num(_TRACK_C)}", f"rref_{name} ref_{name} 0 {_spice_num(_LEAK_R)}"]
    lines = [f"* ideal behavioural reference of the declared loop (Vibe-IC known-stimulus calibration)",
             f".subckt {subckt} {' '.join(ports)}"]
    lines += hold("cm", ck, "V(ref_cs) + 1") + hold("cs", f"(1 - {ck})", "V(ref_cm)")
    lines += hold("fm", f"(({tr}) + (1 - {rstb}) > 0.5)", rstb) + hold("fs", ck, "V(ref_fm)")
    for i in range(order):
        lines += hold(f"hm{i}", tr, t[i]) + hold(f"hs{i}", ck, f"V(ref_hm{i})")
    lines += hold("o", tr, f"(({y}) >= 0) ? 1 : 0") + hold("hd", ck, "V(ref_o)")
    lines.append(f"bref_rst {reset} 0 V={{({vdd})*{rstb}}}")
    for node in sorted(transfer):
        lines.append(f"bref_{node} {node} 0 V={{({vdd})*{tr}}}")
    for node in sorted(transfer_b):
        lines.append(f"bref_{node} {node} 0 V={{({vdd})*(1 - {tr})}}")
    for node in sorted(feedback):
        lines.append(f"bref_{node} {node} 0 V={{({vdd})*{tr}*{valid}}}")
    for node in sorted(feedback_b):
        lines.append(f"bref_{node} {node} 0 V={{({vdd})*(1 - {tr}*{valid})}}")
    lines.append(f"bref_{quantizer_net} {quantizer_net} 0 V={{{y}}}")
    lines.append(f"bref_out {outputs[0]} 0 V={{({vdd})*(V(ref_o) > 0.5)}}")
    lines.append(f"bref_dac ref_dac 0 V={{({vdd})*(V(ref_hd) > 0.5)}}")
    return "\n".join(lines + [f".ends {subckt}", ""])


def _reference_y(model: dict, u: float, count: int) -> list:
    """simulateDSM's quantizer input y[n] for the same declared loop (D=1 reading)."""
    import numpy as np
    import deltasigma
    A = np.asarray(model["transition"], dtype=float)
    b = np.asarray(model["input_vector"], dtype=float)
    g = np.asarray(model["feedback_vector"], dtype=float)
    order = len(b)
    abcd = np.zeros((order + 1, order + 2))
    abcd[:order, :order], abcd[:order, order], abcd[:order, order + 1] = A, b, g
    abcd[order, :order] = model["feedforward_weights"]
    y = deltasigma.simulateDSM(u * np.ones(count), abcd, nlev=2, x0=(b * u).copy())[3]
    return [float(x) for x in np.asarray(y).reshape(-1)]


def reference_bench(project: Path, name: str, settings: dict, destination: Path, *, model: dict | None = None,
                    release: int) -> dict:
    """Prepare the unchanged bench deck around the behavioural model (no run)."""
    bdir = project / "phase3/analog" / name
    template = Path(settings.get("testbench") or bdir / ("tb_" + name + ".sp"))
    netlist = bdir / (name + ".sp")
    spec, topology = json.loads((bdir / "spec.json").read_text()), json.loads((bdir / "topology.json").read_text())
    source = bound.contextual_template(template.read_text(), template.parent)
    includes = [m for m in re.finditer(r'(?im)^\s*\.inc(?:lude)?\s+"?([^"\s]+)"?\s*$', source)
                if Path(m.group(1)).resolve() == netlist.resolve()]
    if len(includes) != 1:
        raise ValueError("the bench does not include the delivered modulator exactly once")
    headers = [line.split() for line in netlist.read_text().splitlines() if line.lower().startswith(".subckt ")]
    instances = [line.split() for line in source.splitlines() if re.match(r"(?i)^\s*x", line)]
    rows = [(h, i) for h in headers for i in instances if i[-1].casefold() == h[1].casefold()]
    if len(rows) != 1:
        raise ValueError("the bench does not instantiate exactly one delivered subcircuit")
    header, instance = rows[0]
    ports, nets = [p for p in header[2:] if "=" not in p], instance[1:-1]
    if len(ports) != len(nets):
        raise ValueError("the modulator instance does not match its subcircuit ports")
    plan = stimulus.plan(source, spec, topology)
    pulses = [m.group(1) for m in re.finditer(r"(?im)^\s*v\S*\s+(\S+)\s+\S+\s+pulse\s*\(", source)]
    voltages = settings["nominal_condition"]["voltages"]
    by_net = {net.casefold(): port for port, net in zip(ports, nets)}
    try:
        roles = {"supply": by_net[voltages["supply_v"]["node"].casefold()],
                 "reference_high": by_net[voltages["reference_high_v"]["node"].casefold()],
                 "reference_low": by_net[voltages["reference_low_v"]["node"].casefold()],
                 "input": by_net[str(plan["signal_input_port"]).casefold()],
                 "clock": by_net[pulses[0].casefold()] if len(pulses) == 1 else None,
                 "output": by_net[str(plan.get("output_node")).casefold()]}
    except (KeyError, IndexError) as exc:
        raise ValueError("a modulator port role cannot be bound from the bench: " + str(exc)) from exc
    if roles["clock"] is None:
        raise ValueError("the bench has no single clock source")
    declaration = stimulus.incremental_decode(spec, topology, decision_encoding=settings.get("decision_encoding"))
    if not declaration.get("declared"):
        raise ValueError("incremental decode declaration unavailable: " + str(declaration.get("reason")))
    declaration["native_timing"] = _transfer_timing(topology, settings["reset_node"], settings.get("transfer_gate_nodes"),
                                                  loop_model=declaration.get("loop_model"))
    clock = enob_check.sample_clock_card(source)
    first, period, _high = clock
    release_edge = release  # the circuit's own reset phase (first complete release edge, native capture)
    quantizer = (topology.get("loop_declaration") or {}).get("quantizer_input_net")
    if not isinstance(quantizer, str):
        raise ValueError("the loop declaration names no quantizer input net")
    reference = destination / "behavioural_reference.sp"
    destination.mkdir(parents=True, exist_ok=True)
    reference.write_text(behavioural_model(header[1], ports, roles, declaration, settings, clock,
                                           release_edge, quantizer, model))
    match = includes[0]
    reference_template = destination / "behavioural_bench.sp"
    reference_template.write_text(source[:match.start()] + f'.include "{reference}"' + source[match.end():])
    text, clock, decoded_declaration = prepare_deck(reference_template, spec, topology, settings, destination)
    prefix = settings["reset_node"].rsplit(".", 1)[0]
    probe = destination / "quantizer.dat"
    text = re.sub(r"(?m)^(\.save [^\n]*)$", lambda m: m.group(1) + f" v({prefix}.{quantizer})", text, count=1)
    text = text.replace("\nrusage\n", f"\nwrdata {probe} v({prefix}.{quantizer})\noption\nrusage\n", 1)
    deck = destination / "conversion.sp"
    deck.write_text(text)
    return {"deck": deck, "clock": clock, "declaration": decoded_declaration, "capture": destination / "conversion.dat",
            "quantizer_capture": probe, "reference_netlist": reference, "roles": roles, "release_edge": release_edge}


def _quantizer_samples(path: Path, times: list) -> list:
    rows = []
    for line in _capture_rows(path):
        try:
            rows.append([float(x) for x in line.split()])
        except ValueError:
            continue
    out, index = [], 0
    for t in times:
        while index + 1 < len(rows) and rows[index + 1][0] <= t:
            index += 1
        out.append(rows[index][1])
    return out


def grade_reference(decoded: dict, quantizer: Path | None, model: dict, u: float, count: int, tolerances: dict) -> dict:
    """Decision-for-decision comparison with simulateDSM under the leader rule."""
    bits, last, weight, terms, *_ = _reference_loop(model, u, count)
    y_ref = _reference_y(model, u, count)
    if not weight:
        raise ValueError("declared loop gives zero input weight at the terminal state")
    code = u - last / weight
    n_terms = count + len(model["input_vector"])
    rounding = n_terms * 2.0 ** -52 / (1 - n_terms * 2.0 ** -52) * (terms + abs(weight * u) + abs(last)) / abs(weight)
    conversions = decoded.get("conversions") or []
    if not conversions:
        return {"status": "FAIL", "value": 1, "detail": "the bench recovered no conversion from the reference run",
                "discarded": decoded.get("discarded_intervals")}
    conversion = conversions[0]
    got = [float(x) for x in conversion.get("decisions", [])]
    first = next((i for i, (a, b) in enumerate(zip(got, bits)) if a != b), None)
    if first is None and len(got) != len(bits):
        first = min(len(got), len(bits))
    structural = [i for i, y in enumerate(y_ref) if y == 0.0]
    row = {"decisions": len(got), "expected": len(bits), "first_mismatch": first,
           "decoded": conversion.get("decoded"), "reference_code": code, "rounding_bound": rounding,
           "structural_zero_decisions": structural,
           "smallest_nonstructural_abs_y": min((abs(y) for y in y_ref if y != 0.0), default=None)}
    y_sim = None
    if quantizer is not None and Path(quantizer).is_file():
        times = [conversion["first_sample_s"] + i * (conversion["last_sample_s"] - conversion["first_sample_s"])
                 / max(1, len(got) - 1) for i in range(len(got))]
        y_sim = _quantizer_samples(Path(quantizer), times)
        row["largest_abs_y_difference"] = max((abs(a - b) for a, b in zip(y_sim, y_ref)), default=None)
    if first is not None:
        y = y_ref[first] if first < len(y_ref) else 0.0
        bound = tolerances["reltol"] * abs(y) + tolerances["vntol"]
        row.update(y_at_first_mismatch=y, local_bound=bound)
        if abs(y) > bound:
            return {**row, "status": "FAIL", "value": 1,
                    "detail": f"decision {first} differs at a locally resolvable quantizer input ({y:.3g} > {bound:.3g})"}
        # Not resolvable from the reference alone: the in-deck comparator's own
        # input at that decision says whether numerics flipped the model. If
        # the model decided as the reference (same sign, Q(0)=+1), the bench
        # misread the model's decision: a bench error, not a numerical one.
        if y_sim is not None and first < len(y_sim) and first < len(bits):
            model_decision = 1.0 if y_sim[first] >= 0 else -1.0
            row["simulated_y_at_first_mismatch"] = y_sim[first]
            if model_decision == bits[first]:
                return {**row, "status": "FAIL", "value": 1,
                        "detail": (f"decision {first}: the in-deck comparator decided as the reference "
                                   f"(y={y_sim[first]:.3g}) but the bench recovered the other level")}
        return {**row, "status": "NOT_MEASURED",
                "detail": f"decision {first} differs where the quantizer input {y:.3g} is within the run's tolerance {bound:.3g}"}
    code_error = abs(float(conversion["decoded"]) - code)
    row["code_error"] = code_error
    if code_error > rounding:
        return {**row, "status": "FAIL", "value": 1, "detail": "decoded code differs from the reference code"}
    return {**row, "status": "PASS", "value": 0, "detail": f"{len(bits)} decisions and the code equal the reference"}


def release_edge(capture_path: Path, clock: tuple, declaration: dict, reset_column: int) -> int:
    """Clock-edge index of the circuit's first complete-conversion reset release."""
    first, period, high = clock
    window = int(declaration["window_clocks"])
    releases, previous = [], None
    for line in _capture_rows(capture_path):
        try:
            row = [float(x) for x in line.split()]
        except ValueError:
            continue
        if previous is not None and previous[reset_column] <= high / 2 < row[reset_column]:
            releases.append(row[0])
        previous = row
    complete = [left for left, right in zip(releases, releases[1:])
                if abs((right - left) - window * period) < period / 2]
    if not complete:
        raise ValueError("the native capture holds no complete declared reset period")
    return int(round((complete[0] - first) / period)) + 1


def simulated_calibration(project: Path, name: str, common: dict, control: dict, point_path: Path, run,
                          *, model: dict | None = None, mutate=None) -> dict:
    """Row 9 delta-sigma value: the unchanged bench on the in-deck behavioural reference.

    Every input of the declared held-input series is converted. `model` and
    `mutate(deck_text) -> text` exist for negative controls only.
    """
    out = {"status": "NOT_MEASURED", "metric": "known_stimulus_calibration", "unit": "count",
           "method": ("in-deck behavioural reference of the declared loop through the unchanged bench (ngspice + capture + "
                      "decode) vs simulateDSM. The model generates the reset and transfer-gate signals the bench reads, "
                      "phased to the circuit's own first complete reset release; the calibration therefore does not test "
                      "whether the real circuit's decision is valid where its transfer gates say."),
           "criterion": ("every decision bit-exact and the code equal for every declared input; first mismatch FAILs when the "
                         "reference quantizer input is locally resolvable (|y| > reltol*|y| + vntol, the run's own values), "
                         "else that input is NOT_MEASURED"),
           "inputs": []}
    try:
        try:
            import deltasigma  # noqa: F401
        except ImportError as exc:
            out["detail"] = "independent reference unavailable: python-deltasigma (module deltasigma) is not installed: " + str(exc)
            return out
        declaration = control["incremental_decode"]
        declared = model or declaration["loop_model"]
        voltages = common["nominal_condition"]["voltages"]
        high, low = float(voltages["reference_high_v"]["value"]), float(voltages["reference_low_v"]["value"])
        scale = float(declaration["loop_model"]["normalization"]["full_scale_over_reference"])
        encoding = declaration["loop_model"].get("decision_encoding") or {}
        outputs = len(encoding.get("output_nodes") or [None])
        edge = release_edge(Path(control["capture"]["path"]), tuple(control["clock"]), declaration, outputs + 1)
        count = declaration.get("active_transfers")
        if type(count) is not int or count < 1:
            raise ValueError("the declaration states no active update count")
        base = Path(point_path).parent / "calibration"
        for index in range(int(common["series_length"])):
            settings = phase_settings(common, index)
            u = (float(settings["held_input_v"]) - (high + low) / 2) / ((high - low) / 2 * scale)
            row = {"index": index, "held_input_v": settings["held_input_v"], "normalized_input": u}
            try:
                bench = reference_bench(project, name, settings, base / f"input-{index:03d}", model=model,
                                        release=edge)
                if mutate is not None:
                    bench["deck"].write_text(mutate(bench["deck"].read_text(), bench))
                execution = run("@ngspice", ["-b", str(bench["deck"])], cwd=bench["deck"].parent)
                log = (execution.get("stdout") or "") + (
                    Path(execution["log"]).read_text(errors="replace") if execution.get("log") and Path(execution["log"]).is_file() else "")
                tolerances = bound.solver_tolerances(log)
                if set(tolerances) != {"reltol", "vntol", "abstol"}:
                    raise ValueError("the reference run reported no readable solver tolerance")
                # The `option` listing the reference deck prints is a settings
                # report; its "Truncation error correction" heading is not a failure.
                scanned = bound._OPTION_REPORT.sub("", log)
                if execution.get("returncode") != 0 or native_failed(scanned) or not bench["capture"].is_file():
                    row.update(status="FAIL", value=1, detail="the bench did not complete on the reference")
                else:
                    try:
                        decoded = decode_capture(bench["capture"], bench["clock"], bench["declaration"], settings)
                    except (ValueError, KeyError, IndexError, TypeError) as exc:
                        decoded = {"conversions": [], "discarded_intervals": [{"reason": str(exc)}]}
                    row.update(grade_reference(decoded, bench["quantizer_capture"], declaration["loop_model"],
                                               u, count, tolerances))
                    row["solver_tolerances"] = tolerances
            except (KeyError, TypeError, ValueError, IndexError, OSError, ArithmeticError) as exc:
                row.update(status="NOT_MEASURED", detail="calibration input not measured: " + str(exc))
            except Exception as exc:  # noqa: BLE001 - a calibration never stops the step
                row.update(status="NOT_MEASURED", detail=f"calibration input not measured: {type(exc).__name__}: {exc}")
            out["inputs"].append(row)
        if not out["inputs"]:
            out["detail"] = "no declared input: the held-input series is empty"
            return out
        states = [row["status"] for row in out["inputs"]]
        fails = sum(state == "FAIL" for state in states)
        if "NOT_MEASURED" in states and not fails:
            out["detail"] = f"{states.count('NOT_MEASURED')} of {len(states)} declared inputs not measured"
            return out
        out.update(status="FAIL" if fails else "PASS", value=fails,
                   detail=f"{fails} of {len(states)} declared inputs mismatch the reference"
                          + (f"; {states.count('NOT_MEASURED')} not measured" if "NOT_MEASURED" in states else ""),
                   smallest_nonstructural_abs_y=min((row["smallest_nonstructural_abs_y"] for row in out["inputs"]
                                                     if row.get("smallest_nonstructural_abs_y") is not None), default=None),
                   largest_abs_y_difference=max((row["largest_abs_y_difference"] for row in out["inputs"]
                                                 if row.get("largest_abs_y_difference") is not None), default=None))
        return out
    except (KeyError, TypeError, ValueError, IndexError, OSError, ArithmeticError) as exc:
        out["detail"] = "calibration not measured: " + str(exc)
        return out


def _circuit_observation(control: dict, common: dict) -> dict | None:
    """The native circuit's first conversion beside the ideal loop (observation)."""
    try:
        declaration, model = control["incremental_decode"], control["incremental_decode"]["loop_model"]
        native = decode_capture(Path(control["capture"]["path"]), tuple(control["clock"]), declaration, control["settings"])
        if not native["conversions"]:
            return None
        voltages = common["nominal_condition"]["voltages"]
        high, low = float(voltages["reference_high_v"]["value"]), float(voltages["reference_low_v"]["value"])
        u = (float(control["settings"]["held_input_v"]) - (high + low) / 2) / (
            (high - low) / 2 * float(model["normalization"]["full_scale_over_reference"]))
        bits, last, weight, *_ = _reference_loop(model, u, int(declaration["active_transfers"]))
        return circuit_vs_ideal(native["conversions"][0], bits, u - last / weight)
    except Exception as exc:  # noqa: BLE001 - observation only
        return {"detail": f"observation unavailable: {type(exc).__name__}: {exc}"}


def source_enob_min(spec: dict) -> float | None:
    """The source ENOB minimum, or None when the one ENOB row declares none.

    A row without a minimum is an observation: it is measured and reported,
    never compared with a number the documents do not state.
    """
    rows = [row for row in spec.get("specs", [])
            if sweep.normalize_spec_label(str(row.get("name", ""))) == "enob"]
    bounded = [row for row in rows if "min" in row]
    if not bounded and len(rows) == 1:
        return None
    if len(bounded) != 1 or isinstance(bounded[0]["min"], bool) or not isinstance(bounded[0]["min"], (int, float)) or not math.isfinite(bounded[0]["min"]):
        raise ValueError("one explicit source ENOB row is required")
    return float(bounded[0]["min"])


def ideal_quantization_bound(points: list, conversions: dict, length: int, tone_bin: int) -> dict:
    """The declared loop's own quantization-only result on the same held grid.

    Computed by `analog_incremental_resolution.held_input_decodes` from the
    point's declared state equations and its actual active-update count, then
    scored with the same coherent fit. It is reported beside the measurement;
    it is not a limit.
    """
    try:
        declarations = {json.dumps(point["incremental_decode"]["loop_model"], sort_keys=True)
                        for point in points}
        windows = {conversion["active_update_clocks"] for conversion in conversions.values()}
        if len(declarations) != 1 or len(windows) != 1:
            raise ValueError("points do not share one declared loop and window")
        model = points[0]["incremental_decode"]["loop_model"]
        voltages = points[0]["settings"]["nominal_condition"]["voltages"]
        high, low = voltages["reference_high_v"]["value"], voltages["reference_low_v"]["value"]
        if not high > low:
            raise ValueError("reference potentials are not ordered")
        # Declared normalization: relative to the common mode, divided by the
        # DAC full scale. The common mode is taken at the reference midpoint.
        inputs = [(conversions[index]["input_v"] - (high + low) / 2) / ((high - low) / 2)
                  for index in range(length)]
        window = windows.pop()
        fit = fit_coherent_sndr(resolution.held_input_decodes(model, window, inputs), tone_bin, None)
        order = len(model["input_vector"])
        return {"sndr_db": fit["measurements"]["sndr_db"], "enob": fit["measurements"]["enob"],
                "active_updates": window, "order": order,
                "textbook_ceiling_bits": math.log2(math.comb(window, order)),
                "method": "declared_loop_held_input_recurrence_matched_decode_coherent_fit",
                "role": MODEL_REFERENCE_ROLE}
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        return {"status": "NOT_MEASURED", "detail": "ideal quantization bound unavailable: " + str(exc)}


def native_failed(log: str) -> bool:
    return any(sweep._scan_analysis_failures(log)) or bool(re.search(
        r"(?im)\bfatal(?: error)?\b|\bsimulation(?:\(s\)|s)?\s+aborted\b|\btimestep too small\b", log))


def native_execution_failure(record: dict) -> bool:
    for execution in record.get("executions") or []:
        code = execution.get("returncode")
        log = Path(execution.get("log") or "__missing_native_log__")
        if log.is_file() and native_failed(log.read_text(errors='replace')):
            return True
        if isinstance(code, int) and code > 0 and code not in (124, 130, 137, 143):
            return True
    return False


def _conversion_bias(sources, node, start_s, end_s):
    """Read a single ground-referenced DC drive or PWL plateau over the window."""
    drives = [source for source in sources if source["pos"].casefold() == node.casefold()]
    if len(drives) != 1 or drives[0]["neg"] != "0":
        raise ValueError(f"{node} needs one ground-referenced voltage drive")
    drive = drives[0]
    if drive["dc_v"] is not None:
        return drive["dc_v"]
    pwl = re.fullmatch(r"(?i)pwl\s*\(([^()]*)\)\s*", drive["body"].strip())
    tokens = re.split(r"[\s,]+", pwl[1].strip()) if pwl else []
    values = [stimulus.si(token) for token in tokens]
    if len(values) < 4 or len(values) % 2 or any(v is None or not math.isfinite(v) for v in values):
        raise ValueError(f"{node} has no explicit DC or PWL drive")
    times, levels = values[::2], values[1::2]
    if any(a >= b for a, b in zip(times, times[1:])):
        raise ValueError(f"{node} PWL times are ambiguous")
    # Include both endpoints of any segment that overlaps the decoded window.
    window_levels = {levels[i] for i in range(len(times))
                     if (i == 0 or times[i - 1] < end_s)
                     and (i == len(times) - 1 or times[i + 1] > start_s)}
    if len(window_levels) != 1:
        raise ValueError(f"{node} is not constant throughout the decoded window")
    return window_levels.pop()


def _nominal_condition(point, conversion, declared):
    """Compare the delivered drives, selected model sections and native run."""
    from analog_mc_yield_run import _statistical_closure

    deck = Path(point["native_inputs"]["deck"]["path"])
    text = deck.read_text()
    project = Path(point["project"]).resolve()
    _, files = _statistical_closure(project, deck.resolve(), None)
    sections = sorted((str(_source_name(deck, row["path"])), row["section"].casefold())
                      for row in files if row["section"] is not None)
    expected_sections = sorted((str((project / path).resolve()), section.casefold())
                               for path, section in declared["model_sections"].items())
    if len(dict(expected_sections)) != len(expected_sections):
        raise ValueError("nominal model declaration repeats a resolved library path")
    if not expected_sections or sections != expected_sections:
        raise ValueError(f"model sections {sections!r} differ from {expected_sections!r}")
    clock = enob_check.sample_clock_card(text)
    if clock is None or not all(math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-15)
                                for a, b in zip(clock, point["clock"], strict=True)):
        raise ValueError("executed clock and decoder clock disagree")
    temperatures = set()
    if not point["executions"]:
        raise ValueError("native execution is absent")
    for execution in point["executions"]:
        log = Path(execution["log"]).read_text()
        values = re.findall(r"(?im)^\s*Doing analysis at TEMP\s*=\s*([-+0-9.eE]+)", log)
        if not values:
            raise ValueError("native analysis temperature is missing")
        temperatures.update(map(float, values))
    if len(temperatures) != 1:
        raise ValueError("native analysis temperatures disagree")
    window = conversion["reset_period_clocks"]
    if window != point["incremental_decode"]["window_clocks"]:
        raise ValueError("native reset interval and decoder window disagree")
    observed = {"temperature_c": temperatures.pop(), "clock_hz": 1 / clock[1], "window_clocks": window}
    expected = {key: declared[key] for key in observed}
    sources = stimulus.deck_facts(text)["sources"]
    for key in ("supply_v", "reference_high_v", "reference_low_v"):
        binding = declared["voltages"][key]
        observed[key] = _conversion_bias(sources, binding["node"], conversion["release_s"],
                                         conversion["next_release_s"])
        expected[key] = binding["value"]
    for key, target in expected.items():
        if (type(target) not in (int, float) or not math.isfinite(target)
                or not math.isclose(observed[key], target, rel_tol=1e-9, abs_tol=1e-12)):
            raise ValueError(f"{key} recorded {observed[key]!r}, declared {target!r}")
    span = observed["reference_high_v"] - observed["reference_low_v"]
    if span <= 0:
        raise ValueError("reference span must be positive")
    settings = point["settings"]
    amplitude = settings["amplitude_v"]
    rate = observed["clock_hz"] / window
    return {**observed, "model_sections": dict(sections), "reference_span_v": span,
            "dc_offset_v": settings["dc_offset_v"], "amplitude_peak_v": amplitude,
            "amplitude_dbfs": 20 * math.log10(amplitude / (span / 2)),
            "series_length": settings["series_length"], "tone_bin": settings["tone_bin"],
            "conversion_rate_hz": rate,
            "equivalent_tone_hz": rate * settings["tone_bin"] / settings["series_length"]}


def coherent_sndr(points: list[dict], length: int, tone_bin: int, target_bits: float | None) -> dict:
    """Fit only a complete set of independently validated native conversions."""
    indexed, replays, held = {}, [], {}
    operating_condition = None
    identities = set()
    for point in points:
        index = point.get("settings", {}).get("phase_index")
        if not isinstance(index, int) or index in indexed:
            return {"status": "NOT_MEASURED", "detail": "missing or duplicate native phase index"}
        if native_execution_failure(point):
            return {"status": "FAIL", "detail": "native conversion execution failed", "phase_index": index}
        for execution in point.get("executions") or []:
            code = execution.get("returncode")
            interrupted = isinstance(code, int) and (code < 0 or code in (124, 130, 137, 143))
            log = Path(execution.get("log") or "__missing_native_log__")
            if interrupted:
                return {"status": "NOT_MEASURED", "detail": "native conversion interrupted", "phase_index": index}
            if (isinstance(code, int) and code != 0) or (log.is_file() and native_failed(log.read_text(errors="replace"))):
                return {"status": "FAIL", "detail": "native conversion execution failed", "phase_index": index}
        current, why = validate_point(point)
        if not current:
            return {"status": "NOT_MEASURED", "detail": why, "phase_index": index}
        replay = (write_decoder_replay(point, Path(point["_receipt_path"])) if point.get("_receipt_path")
                  else {"decoded": decoded_point(point)})
        if replay.get("receipt"):
            replays.append(replay["receipt"])
        conversions = replay["decoded"].get("conversions") or []
        if not conversions:
            return {"status": "NOT_MEASURED", "detail": "native conversion incomplete", "phase_index": index}
        settings = point["settings"]
        try:
            offset, amplitude = settings["dc_offset_v"], settings["amplitude_v"]
            if settings["series_length"] != length or settings["tone_bin"] != tone_bin or not amplitude > 0:
                raise ValueError("coherent input settings disagree")
            expected_input = offset + amplitude * math.sin(2 * math.pi * tone_bin * index / length)
            if not math.isclose(conversions[0]["input_v"], expected_input, rel_tol=1e-12, abs_tol=1e-12):
                raise ValueError("native input does not match its coherent phase")
            spec = json.loads(Path(point["native_inputs"]["spec"]["path"]).read_text())
            if source_enob_min(spec) != target_bits:
                raise ValueError("target differs from the source ENOB minimum")
        except (KeyError, TypeError, ValueError, OSError) as exc:
            return {"status": "NOT_MEASURED", "detail": str(exc), "phase_index": index}
        if "nominal_condition" in settings:
            try:
                condition = _nominal_condition(point, conversions[0], settings["nominal_condition"])
                if operating_condition is not None and condition != operating_condition:
                    raise ValueError("recorded conditions differ across phases")
                operating_condition = condition
            except (AttributeError, KeyError, OSError, TypeError, ValueError) as exc:
                return {"status": "NOT_MEASURED", "nominal_condition_mismatch": True,
                        "detail": "nominal ENOB condition: " + str(exc), "phase_index": index}
        signature = tuple(sorted((role, view["path"]) for role, view in point["native_inputs"].items()
            if role.startswith("include:") or role in ("netlist", "spec", "topology", "testbench")))
        common_settings = json.dumps({key: value for key, value in settings.items()
            if key not in ("phase_index", "held_input_v")}, sort_keys=True, separators=(",", ":"))
        identities.add((signature, offset, amplitude, common_settings))
        indexed[index] = conversions[0]["decoded"]
        held[index] = conversions[0]
    if len(identities) > 1:
        return {"status": "NOT_MEASURED", "detail": "coherent points do not share one DUT/model/stimulus and common measurement settings context"}
    if set(indexed) != set(range(length)):
        return {"status": "NOT_MEASURED", "detail": "coherent series lacks native conversions",
                "present": len(indexed), "required": length}
    values = [indexed[index] for index in range(length)]
    result = fit_coherent_sndr(values, tone_bin, target_bits)
    if "measurements" in result:
        result["ideal_quantization_bound"] = ideal_quantization_bound(points, held, length, tone_bin)
    if operating_condition is not None:
        result["operating_condition"] = operating_condition
        result["scope"] = ("Nominal held-input ENOB at the recorded amplitude. "
                           "Transient device noise not added.")
    result["decoder"] = {'revision': DECODER_REVISION}
    result["decoder_replays"] = replays
    return result


def replay_score(path: Path, *, check_nominal_point=None) -> dict:
    """Consumer API: reconstruct a score from current native point evidence.

    Cached status/measurements are deliberately not authority. The point
    files, captures, logs and consumed inputs own the recomputed result.
    A nominal consumer checks point ownership before replay.
    """
    try:
        cached = json.loads(Path(path).read_text())
        entries = cached.get("points") if isinstance(cached, dict) else None
        if not isinstance(entries, list) or not entries:
            raise ValueError("score lacks its native point files")
        series_directory = Path(path).resolve().parent
        points, seen = [], set()
        for entry in entries:
            point_path = Path(entry["path"]).resolve()
            if check_nominal_point is not None and point_path.parent.parent != series_directory:
                raise ValueError("score references a point outside the current native series")
            if point_path in seen or not point_path.is_file():
                raise ValueError("native point file is missing, duplicated or changed")
            seen.add(point_path)
            point = json.loads(point_path.read_text())
            if check_nominal_point is not None:
                check_nominal_point(point, point["settings"]["phase_index"], point_path)
            point["_receipt_path"] = str(point_path)
            points.append(point)
        settings = points[0]["settings"]
        spec = json.loads(Path(points[0]["native_inputs"]["spec"]["path"]).read_text())
        result = coherent_sndr(points, settings["series_length"], settings["tone_bin"], source_enob_min(spec))
        result["points"] = entries
        result["outputs"] = [str(Path(path).resolve())] + [str(item) for item in sorted(seen)]
        result["outputs"] += [item["path"] for item in result.get("decoder_replays") or []]
        return result
    except (KeyError, OSError, TypeError, ValueError) as exc:
        return {"status": "NOT_MEASURED", "detail": "native incremental score unavailable: " + str(exc)}


def _capture_at_point(record, directory):
    capture = record.get("capture")
    path = capture.get("path") if isinstance(capture, dict) else None
    return isinstance(path, str) and Path(path).resolve() in (
        directory / "conversion.dat", directory / "conversion.dat.gz")


def prepare_deck(template: Path, spec: dict, topology: dict, settings: dict, destination: Path,
                 *, netlist: Path | None = None) -> tuple:
    source = bound.contextual_template(template.read_text(), template.parent)
    plan = stimulus.plan(source, spec, topology, decision_encoding=settings.get("decision_encoding"))
    declaration = stimulus.incremental_decode(spec, topology, decision_encoding=settings.get("decision_encoding"))
    if not plan.get("applied") or not declaration.get("declared"):
        raise ValueError("incremental stimulus/decode inputs unavailable: " + str(plan.get("reason")))
    clock = enob_check.sample_clock_card(source)
    if clock is None:
        raise ValueError("one delivered native clock is required")
    reset = settings.get("reset_node")
    if not isinstance(reset, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.:#/$-]*", reset):
        raise ValueError("actual active-low reset node must be specified")
    declaration["native_timing"] = _transfer_timing(topology, reset, settings.get("transfer_gate_nodes"),
                                                  loop_model=declaration.get("loop_model"))
    value = settings.get("held_input_v")
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value):
        raise ValueError("explicit finite held input required")
    lines = source.splitlines()
    driver = lines[plan["source_line"]].split()
    lines[plan["source_line"]] = " ".join(driver[:3]) + f" {value:.17g}"
    body = "\n".join(lines)
    body = re.sub(r"(?ims)^\s*\.control\b.*?^\s*\.endc\b[^\n]*", "", body)
    body = re.sub(r"(?im)^\s*\.(?:save|tran|meas|measure)\b[^\n]*", "", body)
    body = re.sub(r"(?im)^\s*\.end\s*$", "", body)
    numerical = settings.get("numerical_options", {})
    if not isinstance(numerical, dict) or set(numerical) - {"reltol", "vntol", "abstol", "method"}:
        raise ValueError("numerical_options accepts reltol, vntol, abstol and method only")
    options = []
    for key, value in numerical.items():
        if key == "method":
            if value not in ("trap", "gear"):
                raise ValueError("integration method must be trap or gear")
            options.append("method=" + value)
            if value == "gear":
                options.append("maxord=2")
        elif isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
            raise ValueError("numerical tolerances must be finite positive numbers")
        else:
            options.append(f"{key}={value:.17g}")
    if options:
        body += "\n.options " + " ".join(options) + "\n"
    first, period, _high = clock
    clocks = int(settings.get("capture_clocks", declaration["window_clocks"] + 6))
    step = settings.get("timestep_s", period / 200)
    threads = settings.get("threads", 4)
    if (clocks < 1 or isinstance(step, bool) or not isinstance(step, (int, float)) or step <= 0
            or isinstance(threads, bool) or not isinstance(threads, int) or not 1 <= threads <= 32):
        raise ValueError("invalid native capture settings")
    dump = destination / "conversion.dat"
    probes = " ".join(f"v({node})" for node in plan.get("output_nodes", [plan["output_node"]]))
    probes += f" v({reset}) v({plan['signal_input_port']})"
    probes += " " + " ".join(declaration["native_timing"]["columns"])
    observables = _extra_node_voltages(netlist, source, settings, reset, probes.split())
    if observables is not None:
        declaration["extra_node_voltages"] = observables
        probes += " " + " ".join(observables["columns"])
    text = body.rstrip() + "\n" + declaration["stamp"] + f"\n.save {probes}\n.control\nset num_threads={threads}\nset numdgt=15\n"
    text += f"tran {step:.17g} {first + clocks * period:.17g}\nset wr_singlescale\nset wr_vecnames\nwrdata {dump} {probes}\nrusage\n.endc\n.end\n"
    return text, clock, declaration


def run_point(project: Path, netlist: Path, template: Path, spec_path: Path,
              topology_path: Path, settings: dict, destination: Path, run, *, input_views=None) -> dict:
    destination.mkdir(parents=True, exist_ok=True)
    spec, topology = json.loads(spec_path.read_text()), json.loads(topology_path.read_text())
    bench, dut = template, netlist
    # The series launches phase zero alone, then the other phases in parallel.
    # Standalone decks do not share their parent with a series.
    if "phase_index" in settings and destination.name == f"point-{settings['phase_index']:03d}":
        root = destination.resolve().parent / "spice-sources"
        if settings["phase_index"] == 0:
            _series_sources(project, template, root, create=True)
        bench = root / template.resolve().relative_to("/")
        dut = root / netlist.resolve().relative_to("/")
    text, clock, declaration = prepare_deck(bench, spec, topology, settings, destination, netlist=dut)
    deck = destination / "conversion.sp"
    deck.write_text(text)
    # Keep the declared paths for callers. The include views below identify
    # the files ngspice reads, including the retained copy of the DUT.
    views = {role: {'path': str(path.resolve())} for role, path in
             (("deck", deck), ("netlist", netlist), ("testbench", template), ("spec", spec_path), ("topology", topology_path))}
    if (declaration.get("extra_node_voltages") is not None
            and declaration["extra_node_voltages"]["netlist"] != {"path": str(dut.resolve())}):
        raise ValueError("extra voltage observable source changed during deck preparation")
    views.update(bound.consumed_input_views(project, deck))
    views.update(input_views or {})
    if not declared_dut_consumed(views):
        return {"status": "NOT_MEASURED", "detail": "declared native DUT is absent from the executed include closure",
                "project": str(project.resolve()), "settings": settings, "native_inputs": views,
                "executions": [], "clock": list(clock), "incremental_decode": declaration, "decoded": {}}
    write_json(destination / "native_inputs.json", views)
    execution = run(deck, destination)
    # The native callback returns exactly the readset it wrote before Popen;
    # neither this result nor a later consumer re-hashes old inputs into it.
    retained = execution.pop("native_inputs", None)
    if retained is not None:
        if any(retained.get(role) != view for role, view in views.items()):
            raise ValueError("native producer changed the prepared input identity")
        views = retained
    if isinstance(execution.get("native_init"), dict):
        views["native_init"] = execution["native_init"]
    native_log = Path(execution["log"]).read_text(errors="replace")
    interrupted = execution.get("returncode") in (124, 130, 137, 143) or execution.get("returncode", 0) < 0
    failed = execution.get("returncode") != 0 or native_failed(native_log)
    record = {"status": "FAIL" if native_failed(native_log) else "NOT_MEASURED" if interrupted else "FAIL" if failed else "NOT_MEASURED", "project": str(project.resolve()),
              "settings": settings, "native_inputs": views, "executions": [execution],
              "clock": list(clock), "incremental_decode": declaration, "decoded": {}}
    dump = destination / "conversion.dat"
    if not failed and dump.is_file():
        try:
            record["decoded"] = decode_capture(dump, clock, declaration, settings)
            record["status"] = "PASS" if record["decoded"]["conversions"] else "NOT_MEASURED"
        except ValueError as exc:
            record["detail"] = "native capture cannot be decoded: " + str(exc)
        record["capture"] = {'path': str(dump)}
    if "capture" in record and settings.get("compress_capture", True):
        try:
            record["capture"] = compress_capture(dump)
        except (OSError, ValueError) as exc:
            # The completed original remains valid evidence if compression
            # fails; never delete it or invent a native circuit failure.
            record["compression_error"] = str(exc)
    return record


def phase_settings(common: dict, index: int) -> dict:
    """The explicit coherent held-sine stimulus, without simulator outputs."""
    length, tone = common.get("series_length"), common.get("tone_bin")
    offset, amplitude = common.get("dc_offset_v"), common.get("amplitude_v")
    if (isinstance(length, bool) or not isinstance(length, int) or length < 2
            or isinstance(tone, bool) or not isinstance(tone, int)
            or tone < enob_check._MIN_SIGNAL_CYCLES or math.gcd(length, tone) != 1 or 3 * tone >= length / 2):
        raise ValueError("explicit coherent series length/tone must resolve three harmonics")
    if any(isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
           for value in (offset, amplitude)) or amplitude <= 0 or not 0 <= index < length:
        raise ValueError("finite offset, positive amplitude and valid phase index required")
    return {**common, "phase_index": index,
            "held_input_v": offset + amplitude * math.sin(2 * math.pi * tone * index / length)}


def _process_matches(pid, argv, start_ticks=None):
    try:
        path = Path("/proc") / str(int(pid))
        actual = [os.fsdecode(item) for item in (path / "cmdline").read_bytes().split(b"\0") if item]
        text = (path / "stat").read_text()
        start = text[text.rfind(")") + 2:].split()[19]
        return actual == argv and (start_ticks is None or str(start_ticks) == start)
    except (OSError, ValueError, TypeError, IndexError):
        return False


def active_point(directory: Path) -> bool:
    """Only this exact producer case; unrelated/native density jobs do not block."""
    try:
        receipt = json.loads((directory / "running.json").read_text())
        return (_process_matches(receipt["pid"], receipt["argv"], receipt.get("start_ticks"))
                or ("producer_pid" in receipt and _process_matches(receipt["producer_pid"],
                    receipt["producer_argv"], receipt.get("producer_start_ticks"))))
    except (OSError, ValueError, KeyError, TypeError):
        return False


def _series_failure(directory, length, matches):
    # A failed conversion can stop the producer before it writes the score.
    for index in range(length):
        point_path = directory / f"point-{index:03d}" / "result.json"
        if not point_path.is_file() or point_path.resolve() != point_path:
            continue
        try:
            record = json.loads(point_path.read_text())
            if isinstance(record, dict) and matches(record, index) and native_execution_failure(record):
                return {"status": "FAIL", "detail": "native conversion execution failed",
                        "phase_index": index, "outputs": [str(point_path)]}
        except (OSError, ValueError):
            continue
    return None


def series_main(argv, launch=None):
    parser = argparse.ArgumentParser(description="Run reset-validated held-input native conversions with a bounded CPU budget")
    parser.add_argument("project", type=Path)
    parser.add_argument("--block", required=True)
    parser.add_argument("--settings", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--score", type=Path)
    parser.add_argument("--container", required=True)
    parser.add_argument("--image", required=True)
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--cpus", type=int, default=1)
    parser.add_argument("--limit-points", type=int)
    args = parser.parse_args(argv)
    project, output = args.project.resolve(), args.out.resolve()
    common = json.loads(args.settings.read_text())
    phase_settings(common, 0)  # Validate the method before creating any jobs.
    threads = common.get("threads", 1)
    if isinstance(threads, bool) or not isinstance(threads, int) or threads < 1 or args.workers < 1 or args.cpus < threads:
        raise ValueError("native threads/workers must fit the explicit CPU budget")
    common.setdefault("threads", threads)
    common.setdefault("openmp_wait_policy", "PASSIVE")
    workers = min(args.workers, args.cpus // threads)
    length = common["series_length"]
    limit = args.limit_points if args.limit_points is not None else length
    if not 1 <= limit <= length:
        raise ValueError("limit-points must be within the declared series")
    bdir = project / "phase3/analog" / args.block
    template = Path(common.get("testbench", bdir / ("tb_" + args.block + ".sp")))
    if not template.is_absolute():
        template = project / template
    output.mkdir(parents=True, exist_ok=True)
    import threading
    finished, lock = [0], threading.Lock()

    def one(index):
        result = _one(index)
        # Progress only: one line per finished point, so a long series is visibly alive.
        with lock:
            finished[0] += 1
            print(json.dumps({"series_point": index, "status": result["status"],
                              "finished": finished[0], "of": limit}), flush=True)
        return result

    def _one(index):
        directory = output / f"point-{index:03d}"
        point_path = directory / "result.json"
        settings = phase_settings(common, index)
        if point_path.is_file():
            record = json.loads(point_path.read_text())
            matched = record.get("settings") == settings
            if matched and native_execution_failure(record):
                return {"status": "FAIL", "detail": "current retained native conversion failed", "result": str(point_path)}
            current, why = validate_point(record)
            if current and matched and index == 0:
                try:
                    _series_sources(project, template, output / "spice-sources")
                except (OSError, ValueError) as exc:
                    failure = _series_failure(output, limit,
                        lambda point, i: point.get("settings") == phase_settings(common, i))
                    if failure:
                        return failure
                    current, why = False, str(exc)
            if not current or not matched:
                if not matched:
                    why = "requested DUT/spec/topology/testbench/settings/image differs"
                return {"status": "NOT_MEASURED", "detail": "existing native point cannot be reused: " + why,
                        "phase_index": index, "result": str(point_path)}
            return {"status": "PASS", "result": str(point_path), "reused": True}
        if active_point(directory):
            return {"status": "NOT_MEASURED", "detail": "exact native conversion already running", "phase_index": index}
        if directory.exists() and any(directory.iterdir()):
            return {"status": "NOT_MEASURED", "detail": "unfinished prior point retained; use a fresh output directory",
                    "phase_index": index}
        directory.mkdir(parents=True, exist_ok=True)
        setting_path = directory / "settings.json"
        write_json(setting_path, settings)
        (launch or main)([str(project), "--block", args.block, "--settings", str(setting_path),
            "--out", str(directory), "--container", args.container, "--image", args.image])
        if not point_path.is_file():
            return {"status": "NOT_MEASURED", "detail": "native producer did not write its terminal point", "phase_index": index}
        record = json.loads(point_path.read_text())
        current, why = validate_point(record)
        if native_execution_failure(record):
            return {"status": "FAIL", "detail": "native control/conversion failed", "result": str(point_path)}
        if not current:
            return {"status": "NOT_MEASURED", "detail": why, "result": str(point_path)}
        return {"status": "PASS", "result": str(point_path)}
    # The actual first complete reset conversion establishes that the method
    # can decode this delivered DUT. No later phase launches before it passes.
    control = one(0)
    if control["status"] != "PASS":
        print(json.dumps(control))
        return 1 if control["status"] == "FAIL" else 2
    results = [control]
    with ThreadPoolExecutor(max_workers=workers) as executor:
        for start in range(1, limit, workers):
            batch = list(executor.map(one, range(start, min(start + workers, limit))))
            results += batch
            if any(result["status"] != "PASS" for result in batch):
                outcome = {"status": "FAIL" if any(result["status"] == "FAIL" for result in batch) else "NOT_MEASURED",
                           "detail": "native series stopped on an incomplete/failed conversion", "points": results}
                print(json.dumps(outcome))
                return 1 if outcome["status"] == "FAIL" else 2
    paths = [result["result"] for result in results]
    return score_main([item for path in paths for item in ("--point", path)] +
        ["--length", str(length), "--tone-bin", str(common["tone_bin"]), "--out",
         str(args.score.resolve() if args.score else output / "score.json")])


def consume_study(project: Path, name: str, entry: dict, options: dict, run, step: str) -> dict:
    """A06/A07 adapter for real native incremental measurements.

    Method readiness requires an observed complete control conversion. ENOB
    requires replay of every native point; cached score metrics are not read.
    """
    project = Path(project).resolve()
    row = {"status": "NOT_MEASURED", "detail": "native incremental study is incomplete", "measurements": {},
           "definitions": [], "analyses": [], "outputs": [], "executions": [], "native_inputs": {}}
    def path(value):
        result = Path(value)
        return result if result.is_absolute() else project / result
    try:
        if entry.get("kind") != "incremental_capture":
            raise ValueError("this consumer requires kind incremental_capture")
        settings_path, score_path = path(entry["settings"]), path(entry["result"])
        original = json.loads(settings_path.read_text())
        common = dict(original)
        common.setdefault("threads", 1)
        common.setdefault("openmp_wait_policy", "PASSIVE")
        bdir = project / "phase3/analog" / name
        template = path(entry.get("testbench") or entry.get("template") or
                        common.get("testbench") or bdir / ("tb_" + name + ".sp"))
        default_template = bdir / ("tb_" + name + ".sp")
        if template.resolve() != default_template.resolve() or "testbench" in common:
            common["testbench"] = str(template.resolve())
        expected = {role: {'path': str(source.resolve())} for role, source in
            (("netlist", bdir / (name + ".sp")), ("spec", bdir / "spec.json"),
             ("topology", bdir / "topology.json"), ("testbench", template))}
        spec = json.loads((bdir / "spec.json").read_text())
        topology = json.loads((bdir / "topology.json").read_text())
        phase = phase_settings(common, 0)
        prepare_deck(template, spec, topology, phase, score_path.parent / "point-000")
        closure = bound.consumed_input_views(project, template, cwd=template.parent)
        if not declared_dut_consumed({"netlist": expected["netlist"], **closure}):
            raise ValueError("configured method template does not consume the current declared DUT")
        source_enob_min(spec)
        row.update(definitions=["enob"], analyses=[".tran"])
        # The step table runs inside the tool image and names it only in the environment.
        container, image = options.get("container"), options.get("image") or os.environ.get("VIBEIC_EDA_IMAGE", "")
        cpus = min(int(options.get("cpus", 1)), int(entry.get("cpus", options.get("cpus", 1))))
        workers = min(int(options.get("workers", 1)), int(entry.get("workers", options.get("workers", 1))))
        if not image or cpus < common["threads"] or workers < 1:
            raise ValueError("actual container/image and a sufficient bounded CPU budget are required")
        if common != original:
            digest = hashlib.sha256(json.dumps(common, sort_keys=True).encode()).hexdigest()[:16]
            effective = score_path.parent / ("method-settings-" + digest + ".json")
            if effective.exists() and json.loads(effective.read_text()) != common:
                raise ValueError("immutable effective method settings changed")
            if not effective.exists():
                write_json(effective, common)
            settings_path = effective
        control_path = score_path.parent / "point-000/result.json"
        def bindings_current(record, index):
            views = record.get("native_inputs") or {}
            directory = score_path.parent.resolve() / f"point-{index:03d}"
            deck = views.get("deck") if isinstance(views, dict) else None
            executions = record.get("executions") or []
            matched = (record.get("project") == str(project)
                       and isinstance(views, dict)
                       and all(isinstance(views.get(role), dict) and views[role].get("path") == view["path"]
                               for role, view in expected.items())
                       and isinstance(deck, dict) and deck.get("path") == str(directory / "conversion.sp")
                       and isinstance(executions, list)
                       and all(isinstance(execution, dict) and execution.get("log") == str(directory / "ngspice.log")
                               for execution in executions)
                       and record.get("settings") == phase_settings(common, index))
            if not matched:
                return False, "native point project, inputs or settings differ from the current method"
            return True, ""
        def current_point(record, index):
            matched, reason = bindings_current(record, index)
            if not matched:
                return False, reason
            if not _capture_at_point(record, control_path.parent.resolve()):
                return False, "native capture is outside its declared phase directory"
            return validate_point(record)
        def native_failure(record):
            return native_execution_failure(record)
        def series_failure():
            return _series_failure(score_path.parent.resolve(), common["series_length"],
                                   lambda record, index: bindings_current(record, index)[0])
        def read_control():
            if not control_path.is_file():
                return None, "first native reset conversion has not completed"
            if control_path.resolve() != score_path.parent.resolve() / "point-000" / "result.json":
                return None, "first native reset conversion record is outside its declared phase directory"
            try:
                record = json.loads(control_path.read_text())
                if not isinstance(record, dict):
                    return None, "first native reset conversion record is malformed"
                current, why = current_point(record, 0)
            except (AttributeError, OSError, TypeError, ValueError) as exc:
                return None, "first native reset conversion unavailable: " + str(exc)
            if not current:
                return record, why
            return record, ""
        def invoke(limit):
            argv = ["series", str(project), "--block", name, "--settings", str(settings_path),
                    "--out", str(score_path.parent), "--score", str(score_path), "--container", str(container),
                    "--image", str(image), "--workers", str(workers), "--cpus", str(cpus)]
            if limit is not None:
                argv += ["--limit-points", str(limit)]
            receipt = run("analog_incremental_capture.py", argv)
            row["executions"].append(receipt)
            if receipt.get("log"):
                row["outputs"].append(str(receipt["log"]))
        control, why = read_control()
        if why and str(step).upper() == "A07" and (failure := series_failure()):
            return {**row, **failure}
        if why:
            invoke(1)
            control, why = read_control()
        if control:
            row["native_inputs"] = control.get("native_inputs") or {}
            row["outputs"].append(str(control_path))
            capture = control.get("capture")
            if isinstance(capture, dict) and capture.get("path"):
                row["outputs"].append(capture["path"])
            row["executions"] += control.get("executions") or []
        if why:
            if str(step).upper() == "A07" and (failure := series_failure()):
                return {**row, **failure}
            matched = bindings_current(control, 0)[0] if control else False
            row["status"] = "FAIL" if matched and native_failure(control) else "NOT_MEASURED"
            row["detail"] = why
            return row
        if str(step).upper() == "A06":
            replay = write_decoder_replay(control, control_path)
            row["outputs"].append(replay["receipt"]["path"])
            try:
                row["calibration"] = simulated_calibration(project, name, common, control, control_path, run)
                row["calibration"]["circuit_vs_ideal_loop"] = _circuit_observation(control, common)
            except Exception as exc:  # noqa: BLE001 - a calibration never stops the step's other rows
                row["calibration"] = {"status": "NOT_MEASURED",
                                      "detail": f"calibration not measured: {type(exc).__name__}: {exc}"}
            row.update(status="PASS", detail="native TRAN method prepared and first full reset conversion validated; ENOB is not yet measured")
            return row
        if "nominal_condition" in common:
            try:
                conversion = decoded_point(control)["conversions"][0]
                _nominal_condition(control, conversion, common["nominal_condition"])
            except (AttributeError, IndexError, KeyError, OSError, TypeError, ValueError) as exc:
                if failure := series_failure():
                    return {**row, **failure, "outputs": row["outputs"] + failure["outputs"]}
                row["detail"] = "nominal ENOB condition: " + str(exc)
                return row

        def actual_score():
            series_directory = score_path.parent.resolve()

            def check_point(record, index, point_path):
                if (type(index) is not int or not 0 <= index < common["series_length"]
                        or point_path != series_directory / f"point-{index:03d}" / "result.json"):
                    raise ValueError("native point is outside its declared phase directory")
                matched, reason = bindings_current(record, index)
                if not matched:
                    raise ValueError(reason)
                if not _capture_at_point(record, point_path.parent):
                    raise ValueError("native capture is outside its declared phase directory")

            scored = (replay_score(score_path, check_nominal_point=check_point) if score_path.is_file()
                      else {"status": "NOT_MEASURED", "detail": "full native held-input series has not completed"})
            if scored["status"] != "NOT_MEASURED":
                return scored
            return series_failure() or scored
        scored = actual_score()
        if scored["status"] == "NOT_MEASURED" and not scored.get("nominal_condition_mismatch"):
            invoke(None)
            scored = actual_score()
        if scored["status"] == "PASS":
            _series_sources(project, template, score_path.parent.resolve() / "spice-sources")
        row.update(status=scored["status"], detail=scored.get("detail") or scored.get("scope") or "native coherent SNDR/ENOB replayed",
                   measurements=scored.get("measurements") or {})
        if "operating_condition" in scored:
            condition = scored["operating_condition"]
            row["operating_condition"] = condition
            row["detail"] += " Operating condition: " + json.dumps(condition, sort_keys=True)
        if scored.get("enob_role"):
            row.update(enob_limit=None, enob_role=scored["enob_role"])
            row["detail"] += " ENOB is an observation: the source declares no ENOB minimum."
        reference = scored.get("ideal_quantization_bound")
        if reference:
            row["ideal_quantization_bound"] = reference
            if "enob" in reference:
                row["detail"] += (f" Ideal quantization reference of the declared loop at "
                                  f"{reference['active_updates']} active updates: {reference['enob']:.3f} bit.")
        row["outputs"] += scored.get("outputs") or []
        return row
    except (KeyError, OSError, ValueError, TypeError) as exc:
        row["detail"] = "native incremental method unavailable: " + str(exc)
        return row


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "score":
        return score_main(argv[1:])
    if argv and argv[0] == "series":
        return series_main(argv[1:])
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("--block", required=True)
    parser.add_argument("--settings", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--container", required=True)
    parser.add_argument("--image", required=True)
    args = parser.parse_args(argv)
    project, destination = args.project.resolve(), args.out.resolve()
    bdir = project / "phase3/analog" / args.block
    settings_bytes = args.settings.read_bytes()
    settings = json.loads(settings_bytes)
    wait_policy = settings.get("openmp_wait_policy", "PASSIVE")
    if wait_policy not in ("PASSIVE", "ACTIVE"):
        parser.error("openmp_wait_policy must be PASSIVE or ACTIVE")
    os.environ["VIBEIC_EDA_IMAGE"] = args.image
    def native(deck, target):
        import _container_exec
        from analog_native_sim import _selected_ngspice_identity
        tool = _selected_ngspice_identity({"container": args.container})
        if not tool:
            raise ValueError("selected native ngspice identity is unavailable")
        native_command = _native_argv(settings, tool["path"], deck)
        environment, startup, native_init = dict(os.environ), {}, None
        runtime = None
        if args.container:
            command = _container_exec.docker_exec_argv(args.container, "bash", "-lc", 'exec "$@"',
                "incremental-native", *native_command,
                opts=("--user", f"{os.getuid()}:{os.getgid()}", "-w", str(template.parent)))
        else:
            from analog_native_flow import _local_ngspice_startup
            startup, native_init = _local_ngspice_startup(project, template.parent, args.image)
            environment.update(startup)
            command = native_command
        views = json.loads((target / "native_inputs.json").read_text())
        startup_paths = _startup_paths(tool["path"], template.parent, environment) if not args.container else []
        startup_stream = startup_paths
        for name in startup_stream:
            views["startup:" + name] = {'path': name}
        if native_init:
            views["native_init"] = native_init
        if not args.container:
            views["native_binary"] = {'path': tool['path']}
        receipt = target / "execution_inputs.json"
        write_json(receipt, {"native_inputs": views, "argv": command,
            "cwd": str(template.parent), "tool": tool, "image": args.image, "container": args.container,
            "runtime": runtime, "native_environment": startup, "startup": startup_stream,
            "startup_environment": {key: environment[key] for key in ("HOME", "SPICE_SCRIPTS", "SPICE_USERINIT_DIR") if key in environment},
            "prepared_at": datetime.now(timezone.utc).isoformat()})
        views["execution_receipt"] = {'path': str(receipt)}
        path = target / "ngspice.log"
        start = time.monotonic()
        with path.open("w") as stream:
            process = subprocess.Popen(command, stdout=stream, stderr=subprocess.STDOUT,
                                       cwd=template.parent if not args.container else None, env=environment)
            stat_text = Path(f"/proc/{process.pid}/stat").read_text()
            producer_stat = Path(f"/proc/{os.getpid()}/stat").read_text()
            producer_argv = [os.fsdecode(item) for item in Path(f"/proc/{os.getpid()}/cmdline").read_bytes().split(b"\0") if item]
            write_json(target / "running.json", {"pid": process.pid, "argv": command,
                "start_ticks": stat_text[stat_text.rfind(")") + 2:].split()[19],
                "producer_pid": os.getpid(), "producer_argv": producer_argv,
                "producer_start_ticks": producer_stat[producer_stat.rfind(")") + 2:].split()[19],
                "started_at": datetime.now(timezone.utc).isoformat(), "log": str(path)})
            print(json.dumps({"status": "RUNNING", "pid": process.pid, "log": str(path)}), flush=True)
            code = process.wait()
        return {'returncode': code, 'argv': command, 'log': str(path), 'duration_s': time.monotonic() - start, 'native_init': native_init, 'native_environment': startup, 'native_inputs': views}
    template = Path(settings.get("testbench", bdir / ("tb_" + args.block + ".sp")))
    if not template.is_absolute():
        template = project / template
    record = run_point(project, bdir / (args.block + ".sp"), template, bdir / "spec.json", bdir / "topology.json",
                       settings, destination, native, input_views={"settings": {'path': str(args.settings.resolve())}})
    record.update(container=args.container, image=args.image)
    write_json(destination / "result.json", record)
    print(json.dumps({"status": record["status"], "conversions": len(record.get("decoded", {}).get("conversions", [])),
                      "result": str(destination / "result.json")}))
    return {"PASS": 0, "FAIL": 1, "NOT_MEASURED": 2}[record["status"]]


def score_main(argv):
    parser = argparse.ArgumentParser(description="Score complete source-bound native incremental conversions")
    parser.add_argument("--point", type=Path, action="append", required=True)
    parser.add_argument("--length", type=int, required=True)
    parser.add_argument("--tone-bin", type=int, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        points = [{**json.loads(path.read_text()), "_receipt_path": str(path.resolve())} for path in args.point]
        spec_path = Path(points[0]["native_inputs"]["spec"]["path"])
        target = source_enob_min(json.loads(spec_path.read_text()))
        result = coherent_sndr(points, args.length, args.tone_bin, target)
    except (KeyError, OSError, TypeError, ValueError) as exc:
        result = {"status": "NOT_MEASURED", "detail": "native series unavailable: " + str(exc)}
    result["points"] = [{'path': str(path.resolve())} for path in args.point if path.is_file()]
    write_json(args.out, result)
    print(json.dumps(result))
    return {"PASS": 0, "FAIL": 1, "NOT_MEASURED": 2}[result["status"]]


if __name__ == "__main__":
    sys.exit(main())
