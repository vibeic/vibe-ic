"""Single-target LOC generation with logic fault dropping (opt-in)."""
import json
import random
import re
import shutil
from pathlib import Path

import pytest

import transition_fault_atpg_run as tdf


class _Cover:
    """Each generated pattern detects its target plus the faults listed for it."""

    def __init__(self, cover):
        self.cover, self.calls = cover, []

    def hits(self, path, candidates):
        candidates = list(candidates)
        self.calls.append((Path(path).name, candidates))
        target = candidates[0]
        return [index for index in candidates if index in self.cover[target]]


def _run(tmp_path, monkeypatch, verdicts, cover):
    faults = tdf.enumerate_tdf_faults(["a", "b", "c"])  # six targets in this order
    queried = []

    def native(project, command, timeout, pdk_dir=None):
        script = (project / command.split("/work/", 1)[1].strip("'")).read_text()
        net, kind = re.search(r"^log VIBEICTDF (\S+) (\S+)$", script, re.M).groups()
        index = next(i for i, (n, k, _, _) in enumerate(faults) if n == net and k == kind)
        queried.append(index)
        terminal = "model found: FAIL!" if verdicts[index] == "DET" else "no model found: SUCCESS!"
        return 0, (f"{tdf._SETUP_MARKER}\nVIBEICTDF {net} {kind}\nSAT proof finished - {terminal}\n"
                   f"{tdf._END_MARKER}\n"), ""

    monkeypatch.setattr(tdf, "_run_in_docker", native)
    (tmp_path / "models").mkdir()
    simulator = _Cover(cover)
    ports = {"primary_inputs": [], "scan_state": [], "primary_output_signals": []}
    result = tdf._fault_dropping_batches(tmp_path, "flat.v", "miter.v", "core", faults, [], simulator, ports,
                                         "models", {}, None, 30, None, tmp_path)
    return faults, queried, simulator, result


def test_each_pattern_drops_what_its_logic_simulation_detects(tmp_path, monkeypatch):
    verdicts = ["DET", "RED", "DET", "DET", "DET", "DET"]
    cover = {0: {0, 2, 5}, 3: {3, 4}}
    faults, queried, simulator, (results, _, complete, rc, _, models, evidence) = _run(
        tmp_path, monkeypatch, verdicts, cover)

    assert complete and rc == 0
    assert queried == [0, 1, 3]  # 2, 4 and 5 were dropped by simulation
    assert [verdict for _, _, verdict in results] == verdicts
    assert [model["path"] for model in models] == ["models/000000.json", "models/000001.json"]
    assert [(model["net"], model["kind"]) for model in models] == [faults[0][:2], faults[3][:2]]
    # The target leads the candidates; redundant and dropped faults are never offered again.
    assert simulator.calls == [("000000.json", [0, 1, 2, 3, 4, 5]), ("000001.json", [3, 4])]
    log = (tmp_path / "sat_run.log").read_text()
    assert log.count(tdf._END_MARKER) == 3
    # Every detection names its pattern and whether it is its own SAT proof or a simulation drop.
    assert [(item["net"], item["kind"], item["pattern"], item["by"]) for item in evidence] == [
        (*faults[0][:2], 0, "sat"), (*faults[2][:2], 0, "simulation"), (*faults[5][:2], 0, "simulation"),
        (*faults[3][:2], 1, "sat"), (*faults[4][:2], 1, "simulation")]


def test_a_pattern_that_misses_its_own_target_is_refused(tmp_path, monkeypatch):
    with pytest.raises(ValueError, match="does not detect the target"):
        _run(tmp_path, monkeypatch, ["DET"] * 6, {0: {1}})


@pytest.mark.skipif(not shutil.which("yosys"), reason="native Yosys is required")
def test_fault_dropping_detects_the_single_target_set_natively(tmp_path):
    pytest.importorskip("librelane")
    from tdf_logic_sim import LocFaultSimulation

    if not tdf._CE.no_container_route():
        pytest.skip("run with the native Yosys image")
    core = r"""module core(clk, en, aux, q, \q.d , p, r);
    input clk;
    input en;
    input aux;
    input q;
    output \q.d ;
    output p;
    output r;
    wire a;
    wire b;
    assign \q.d  = ~q;
    assign a = q & en;
    assign b = q & aux;
    assign p = a ^ aux;
    assign r = b ^ en;
    endmodule
    """
    (tmp_path / "flat.v").write_text(core)
    top, inputs, outputs, pairs = tdf.parse_cut_ports(core)
    (tmp_path / "miter.v").write_text(tdf.build_loc_miter(top, inputs, outputs, pairs))
    ports = tdf._loc_model_ports(inputs, outputs, pairs)
    faults = tdf.enumerate_tdf_faults(["a", "b"])
    names = [name for name, _ in inputs]
    single_dir = tdf._native_model_directory(tmp_path, tmp_path)
    single = tdf._single_target_batches(tmp_path, "flat.v", "miter.v", top, faults, names, ports,
                                        single_dir, {"en": 1}, None, 30, None, tmp_path)
    simulator = LocFaultSimulation(tdf._native_fault_module(tmp_path, "flat.v", top, 30, scalarize=True),
                                   ports, faults)
    targets = [i for i, (_, _, status) in enumerate(single[0]) if status == "DET"]
    selected = tdf.ordered_cover(tmp_path, single[5], simulator, targets, len(faults))
    assert {i for model in selected for i in simulator.hits(
        tmp_path / model["path"], range(len(faults)))} == set(targets)
    dropping_dir = tdf._native_model_directory(tmp_path, tmp_path)
    dropping = tdf._fault_dropping_batches(tmp_path, "flat.v", "miter.v", top, faults, names, simulator,
                                           ports, dropping_dir, {"en": 1}, None, 30, None, tmp_path)
    assert single[2] and dropping[2] and single[3] == dropping[3] == 0
    assert dropping[0] == single[0]
    assert 1 <= len(dropping[5]) <= len(single[5])


# ---- Failure paths of the generation loop: none may end in a detection. ----

_DET = "SAT proof finished - model found: FAIL!"
_RED = "SAT proof finished - no model found: SUCCESS!"
_ABORT = "Interrupted SAT solver: TIMEOUT!"
_FATAL = "ERROR: No SAT model available for cell x"


def _loop(tmp_path, monkeypatch, answers, cover, rc=None, truncated=()):
    faults = tdf.enumerate_tdf_faults(["a", "b", "c"])
    queried = []

    def native(project, command, timeout, pdk_dir=None):
        script = (project / command.split("/work/", 1)[1].strip("'")).read_text()
        net, kind = re.search(r"^log VIBEICTDF (\S+) (\S+)$", script, re.M).groups()
        index = next(i for i, (n, k, _, _) in enumerate(faults) if n == net and k == kind)
        queried.append(index)
        end = "" if index in truncated else f"{tdf._END_MARKER}\n"
        return (rc or {}).get(index, 0), f"{tdf._SETUP_MARKER}\nVIBEICTDF {net} {kind}\n{answers[index]}\n{end}", ""

    monkeypatch.setattr(tdf, "_run_in_docker", native)
    (tmp_path / "models").mkdir()
    ports = {"primary_inputs": [], "scan_state": [], "primary_output_signals": []}
    result = tdf._fault_dropping_batches(tmp_path, "flat.v", "miter.v", "core", faults, [], _Cover(cover), ports,
                                         "models", {}, None, 30, None, tmp_path)
    return queried, result


@pytest.mark.parametrize("case", ["exit", "truncated", "fatal"])
def test_a_broken_solver_run_stops_the_loop_without_a_detection(tmp_path, monkeypatch, case):
    answers = [_DET, _DET, _FATAL if case == "fatal" else _DET, _DET, _DET, _DET]
    queried, (results, _, complete, rc, diagnostics, models, evidence) = _loop(
        tmp_path, monkeypatch, answers, {0: {0, 1}},
        rc={2: 1} if case == "exit" else None, truncated={2} if case == "truncated" else ())
    assert queried == [0, 2]  # nothing after the broken query
    verdicts = [verdict for _, _, verdict in results]
    assert verdicts[2] == "UNREACHED" and "DET" not in verdicts[2:]
    assert len(models) == 1 and all(item["pattern"] == 0 for item in evidence)
    if case == "exit":
        assert rc == 1
    elif case == "truncated":
        assert complete is False
    else:
        assert tdf._fatal_tool_message("\n".join(diagnostics))


def test_an_aborted_or_redundant_fault_is_never_upgraded_by_simulation(tmp_path, monkeypatch):
    # The pattern of fault 2 also "detects" 0 and 1 in simulation; they already left the pending list.
    answers = [_ABORT, _RED, _DET, _DET, _DET, _DET]
    queried, (results, _, complete, rc, _, models, evidence) = _loop(
        tmp_path, monkeypatch, answers, {2: {0, 1, 2, 3, 4, 5}})
    assert complete and rc == 0 and queried == [0, 1, 2]
    assert [verdict for _, _, verdict in results] == ["ABORT", "RED", "DET", "DET", "DET", "DET"]
    assert {(item["net"], item["kind"]) for item in evidence} == {
        (net, kind) for net, kind, verdict in results if verdict == "DET"}


# ---- The whole producer, both modes, with the native tools stubbed (no EDA needed). ----

_FLAT = ("module core(d,f0,q,\\f0.d );\ninput d;\ninput f0;\noutput q;\noutput \\f0.d ;\n"
         "wire n0;\nwire n1;\nwire n2;\nassign n0=d&f0;\nassign n1=d|f0;\nassign n2=d^f0;\n"
         "assign q=f0;\nassign \\f0.d =d;\nendmodule\n")
_MODULE = {
    "ports": {"d": {"bits": [2]}, "f0": {"bits": [3]}, "q": {"bits": [3]}, "f0.d": {"bits": [2]}},
    "cells": {f"gate{index}": {"port_directions": {"A": "input", "B": "input", "Y": "output"},
                               "connections": {"A": [2], "B": [3], "Y": [index + 4]}} for index in range(3)},
    "netnames": {f"n{index}": {"bits": [index + 4]} for index in range(3)},
}


def _producer(tmp_path, monkeypatch, dropping, answers=None, cover=None, rc=None, truncated=(), write_models=False):
    pytest.importorskip("librelane")
    import tdf_logic_sim

    (tmp_path / "mapped.v").write_text("module core;endmodule\n")
    monkeypatch.setattr(tdf, "_ensure_cut", lambda *a, **k: (True, "native cut"))
    monkeypatch.setattr(tdf, "_selected_sequential_cells", lambda *a, **k: (None, "test library"))
    monkeypatch.setattr(tdf, "_detect_sat_solver", lambda *a, **k: "")
    monkeypatch.setattr(adapters_module(), "container_cpus", lambda **kwargs: 1)

    def flatten(project, cut, liberty, top, output, *args, **kwargs):
        path = project / output
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_FLAT)
        return True, "native flatten"

    names = [(f"n{index}", kind) for index in range(3) for kind in ("STR", "STF")]
    answers = answers or [_DET] * 6

    def native(project, command, **kwargs):
        if "\n" not in command and "write_json" in (project / command.split("/work/", 1)[1]).read_text():
            text = (project / command.split("/work/", 1)[1]).read_text()
            destination = re.search(r"(?m)^write_json (.+)$", text).group(1)
            destination = tdf._CE.localise_mounted_paths(destination, [("/work", str(project))])
            Path(destination).write_text(json.dumps({"modules": {"core": _MODULE}}))
            return 0, "native bit inventory", ""
        outputs = re.findall(r"(?m)^yosys /work/(\S+) > /work/(\S+) 2>&1 &$", command)
        scripts = [script for script, _ in outputs] or [command.split("/work/", 1)[1].strip("'")]
        text_out, code = [], 0
        for script in scripts:
            if write_models:  # what the SAT model export would leave: one file per -dump_json
                for model in re.findall(r"-dump_json (\S+)", (project / script).read_text()):
                    # In the image (no container route) the script already names the project path.
                    Path(tdf._CE.localise_mounted_paths(model, [("/work", str(project))])).write_text(model)
            log = [tdf._SETUP_MARKER]
            last = None
            for net, kind in re.findall(r"log VIBEICTDF (\S+) (STR|STF)", (project / script).read_text()):
                index = names.index((net, kind))
                log.extend([f"VIBEICTDF {net} {kind}", answers[index]])
                last = index
            if last not in truncated:
                log.append(tdf._END_MARKER)
            code = max(code, (rc or {}).get(last, 0))
            text_out.append("\n".join([*log, ""]))
        if outputs:
            for (_, output), text in zip(outputs, text_out):
                (project / output).write_text(text)
            return code, "", ""
        return code, text_out[0], ""

    class Simulation:
        def __init__(self, core, ports, faults):
            self.faults = faults

        def hits(self, path, candidates):
            candidates = list(candidates)
            return [index for index in candidates if index in (cover or {}).get(candidates[0], {candidates[0]})]

    monkeypatch.setattr(tdf, "_gate_levelise", flatten)
    monkeypatch.setattr(tdf, "_run_in_docker", native)
    monkeypatch.setattr(tdf_logic_sim, "LocFaultSimulation", Simulation)
    return tdf.run_tdf_atpg(tmp_path, "mapped.v", "cut.v", "native.lib", "core", "clk", None, None, 0, None,
                            **({"fault_dropping": True} if dropping else {}))


def adapters_module():
    import flow_native_adapters

    return flow_native_adapters


def test_report_fields_in_both_modes(tmp_path, monkeypatch):
    (tmp_path / "single").mkdir()
    code, single = _producer(tmp_path / "single", monkeypatch, False)
    assert code == 0 and single["verdict"] == "PASS"
    assert single["launch_capture_pattern_count"] == single["detected"] == 6
    assert "pattern_generation" not in single and "fault_detection_evidence" not in single
    (tmp_path / "drop").mkdir()
    code, drop = _producer(tmp_path / "drop", monkeypatch, True, cover={0: {0, 1, 2}, 3: {3, 4, 5}})
    assert code == 0 and drop["verdict"] == "PASS"
    assert drop["pattern_generation"] == "single_target_with_logic_fault_dropping"
    assert drop["launch_capture_pattern_count"] == len(drop["native_two_pattern_models"]["models"]
                                                       + drop["native_two_pattern_models"]["missing_models"]) == 2
    assert [item["verdict"] for item in drop["fault_list"]] == [item["verdict"] for item in single["fault_list"]]
    assert drop["detected"] == single["detected"] and drop["tdf_test_coverage_pct"] == single["tdf_test_coverage_pct"]
    assert [(item["pattern"], item["by"]) for item in drop["fault_detection_evidence"]] == [
        (0, "sat"), (0, "simulation"), (0, "simulation"), (1, "sat"), (1, "simulation"), (1, "simulation")]


@pytest.mark.parametrize("local_route", [False, True])
@pytest.mark.parametrize("dropping", [False, True])
def test_the_report_names_each_exported_model_by_its_digest(tmp_path, monkeypatch, dropping, local_route):
    import hashlib

    # Both script forms: /work paths for a container, project paths in the image itself.
    monkeypatch.setattr(tdf._CE, "no_container_route", lambda: local_route)
    code, report = _producer(tmp_path, monkeypatch, dropping, write_models=True,
                             cover={0: {0, 1, 2}, 3: {3, 4, 5}} if dropping else None)
    models = report["native_two_pattern_models"]["models"]
    assert code == 0 and models and not report["native_two_pattern_models"]["missing_models"]
    assert [model["sha256"] for model in models] == [
        hashlib.sha256((tmp_path / model["path"]).read_bytes()).hexdigest() for model in models]


@pytest.mark.parametrize("case,status,exit_code", [
    ("exit", "ERROR", 1), ("truncated", "NOT_MEASURED", 2), ("fatal", "ERROR", 1), ("missed", "ERROR", 1)])
def test_producer_failure_paths_end_without_coverage(tmp_path, monkeypatch, case, status, exit_code):
    answers = [_DET, _FATAL if case == "fatal" else _DET, _DET, _DET, _DET, _DET]
    cover = {0: {0}, 1: {1}} if case != "missed" else {0: {1}}
    code, report = _producer(tmp_path, monkeypatch, True, answers=answers, cover=cover,
                             rc={1: 1} if case == "exit" else None, truncated={1} if case == "truncated" else ())
    assert (report["verdict"], code) == (status, exit_code), report
    assert "tdf_test_coverage_pct" not in report and "detected" not in report
    if case == "missed":
        assert "does not detect the target" in report["reasons"][0]


# ---- Step 73's flag reaches the generator, and only when set. ----

@pytest.mark.parametrize("flag", [True, None])
def test_step73_adapter_passes_the_flag_only_when_set(tmp_path, monkeypatch, flag):
    import flow_atpg

    adapters = adapters_module()
    seen = []
    monkeypatch.setattr(flow_atpg, "small_delay", lambda *args, **kwargs: seen.append(kwargs) or {})
    tool = {"adapter": "small_delay_atpg", **({"fault_dropping": flag} if flag else {})}
    adapters.execute(tmp_path, tmp_path / "step", tool, {}, state={}, config={"DESIGN_NAME": "core"})
    assert ("fault_dropping" in seen[0]) is bool(flag)
    if flag:
        assert seen[0]["fault_dropping"] is True


@pytest.mark.parametrize("flag", [True, False])
def test_small_delay_hands_the_flag_to_generation_only(tmp_path, monkeypatch, flag):
    import flow_atpg
    import flow_engine
    import sdd_atpg_run

    (tmp_path / "reports/phase2/dft").mkdir(parents=True)
    (tmp_path / "reports/phase2/dft/path_delay_coverage.json").write_text("{}")
    monkeypatch.setattr(flow_engine, "document_value", lambda *args, **kwargs: None)
    monkeypatch.setattr(sdd_atpg_run, "run_sdd_atpg", lambda *args: (0, {"margin_ns": 4}))
    seen = []
    monkeypatch.setattr(flow_atpg, "_native_small_delay",
                        lambda *args, **kwargs: seen.append(kwargs) or ({}, [], "stub"))
    flow_atpg.small_delay(tmp_path, tmp_path, config={"CLOCK_PORT": "clk", "DESIGN_NAME": "core"},
                          **({"fault_dropping": True} if flag else {}))
    assert ("fault_dropping" in seen[0]) is flag


@pytest.mark.parametrize("flag", [True, False])
def test_generation_command_carries_the_flag_only_when_set(tmp_path, monkeypatch, flag):
    pytest.importorskip("librelane")
    import flow_atpg

    adapters = adapters_module()
    argvs = []
    monkeypatch.setattr(flow_atpg, "_atpg_libraries", lambda *args: ("cells.lib",))
    monkeypatch.setattr(flow_atpg, "_capture_controls", lambda *args: {})
    monkeypatch.setattr(adapters.Commands, "run", lambda self, argv, **kwargs: argvs.append(list(map(str, argv))))
    seen = []
    monkeypatch.setattr("atpg_pattern_replay._context", lambda *args: None)
    real = flow_atpg.transition
    monkeypatch.setattr(flow_atpg, "transition", lambda *args, **kwargs: seen.append(kwargs) or real(*args, **kwargs))
    (tmp_path / "steps").mkdir()
    sdf = tmp_path / "nom.sdf"
    sdf.write_text("(DELAYFILE)")
    (tmp_path / "n.v").write_text("module core; endmodule")
    flow_atpg._native_small_delay(tmp_path, tmp_path / "steps", state={"nl": str(tmp_path / "n.v"), "sdf": {"nom_tt": str(sdf)}},
                                  config={"CLOCK_PORT": "clk", "DESIGN_NAME": "core", "DEFAULT_CORNER": "nom_tt"},
                                  margin_ns=4.0, **({"fault_dropping": True} if flag else {}))
    assert ("fault_dropping" in seen[0]) is flag
    assert ("--fault-dropping" in argvs[0]) is flag
    assert ("--compact-loc" in argvs[0]) is not flag


# ---- The logic simulator against an independent two-frame reference on random circuits. ----

_ARITY = {"$_BUF_": 1, "$_NOT_": 1, "$_AND_": 2, "$_NAND_": 2, "$_OR_": 2, "$_NOR_": 2, "$_XOR_": 2,
          "$_XNOR_": 2, "$_ANDNOT_": 2, "$_ORNOT_": 2, "$_MUX_": 3, "$_NMUX_": 3}


def _reference(kind, a, b=None, s=None):
    return {"$_BUF_": a, "$_NOT_": 1 - a, "$_AND_": a & (b or 0), "$_NAND_": 1 - (a & (b or 0)),
            "$_OR_": a | (b or 0), "$_NOR_": 1 - (a | (b or 0)), "$_XOR_": a ^ (b or 0),
            "$_XNOR_": 1 - (a ^ (b or 0)), "$_ANDNOT_": a & (1 - (b or 0)), "$_ORNOT_": a | (1 - (b or 0)),
            "$_MUX_": (b if s else a), "$_NMUX_": 1 - (b if s else a)}[kind]


def _random_core(rng, directory):
    from tdf_logic_sim import LocFaultSimulation

    counter = [1]

    def bit():
        counter[0] += 1
        return counter[0]

    ports, primary = {}, []
    for index in range(rng.randint(0, 3)):
        ports[f"pi{index}"] = {"direction": "input", "bits": [bit() for _ in range(rng.choice([1, 1, 3]))]}
        primary.append({"name": f"pi{index}", "range": ""})
    flops = rng.randint(1, 5)
    q = []
    for index in range(flops):
        q.append(bit())
        ports[f"f{index}.q"] = {"direction": "input", "bits": [q[-1]]}
    available = [b for port in ports.values() for b in port["bits"]]
    cells, netnames, gates = {"scope": {"type": "$scopeinfo", "connections": {}}}, {}, []
    for index in range(rng.randint(3, 30)):
        kind, y = rng.choice(list(_ARITY)), bit()
        inputs = [rng.choice(available + (["0", "1"] if rng.random() < .1 else [])) for _ in range(_ARITY[kind])]
        cells[f"g{index}"] = {"type": kind, "connections": {**{pin: [b] for pin, b in zip("ABS", inputs)}, "Y": [y]}}
        gates.append((y, kind, inputs))
        available.append(y)
        netnames[f"n{index}"] = {"bits": [y]}
    scan = []
    for index in range(flops):
        ports[f"f{index}.d"] = {"direction": "output", "bits": [rng.choice(available + ["0"])]}
        scan.append({"initial": f"sf{index}_q", "input": f"f{index}.q", "output": f"f{index}.d"})
    outputs = []
    for index in range(rng.randint(0, 2)):
        ports[f"po{index}"] = {"direction": "output",
                               "bits": [rng.choice(available) for _ in range(rng.choice([1, 2]))]}
        outputs.append({"name": f"po{index}", "range": ""})
    faults = [(f"n{index}", kind, None, None) for index in range(len(gates)) for kind in ("STR", "STF")]
    rng.shuffle(faults)
    simulator = LocFaultSimulation({"ports": ports, "cells": cells, "netnames": netnames},
                                   {"primary_inputs": primary, "scan_state": scan, "primary_outputs": outputs}, faults)
    values = {item["name"]: rng.getrandbits(len(ports[item["name"]]["bits"])) for item in primary}
    initial = [rng.getrandbits(1) for _ in range(flops)]
    signals = [{"name": name, "wave": "=4", "data": [format(value, f"0{len(ports[name]['bits'])}b")]}
               for name, value in values.items()]
    signals += [{"name": f"sf{index}_q", "wave": f"{initial[index]}4"} for index in range(flops)]
    model = directory / "model.json"
    model.write_text(json.dumps({"signal": signals}))

    def frame(state, force=None):
        v = {"0": 0, "1": 1}
        for name, value in values.items():
            for position, b in enumerate(ports[name]["bits"]):
                v[b] = value >> position & 1
        v.update(zip(q, state))
        for y, kind, inputs in gates:
            v[y] = force[1] if force and y == force[0] else _reference(kind, *(v[x] for x in inputs))
        return v

    launch = frame(initial)
    loaded = [launch[ports[f"f{index}.d"]["bits"][0]] for index in range(flops)]
    good = frame(loaded)
    observed = [ports[f"f{index}.d"]["bits"][0] for index in range(flops)]
    observed += [b for item in outputs for b in ports[item["name"]]["bits"]]
    candidates = [index for index in range(len(faults)) if rng.random() < .8]
    rng.shuffle(candidates)
    expected = []
    for index in candidates:
        net, kind, _, _ = faults[index]
        site, stuck = netnames[net]["bits"][0], 0 if kind == "STR" else 1
        if launch[site] == stuck:
            faulty = frame(loaded, (site, stuck))
            if any(faulty[b] != good[b] for b in observed):
                expected.append(index)
    return simulator.hits(model, candidates), expected


def test_logic_simulator_matches_an_independent_reference_on_random_circuits(tmp_path):
    pytest.importorskip("librelane")
    rng = random.Random(20261202)
    detections = 0
    for _ in range(300):
        got, expected = _random_core(rng, tmp_path)
        assert got == expected
        detections += len(expected)
    assert detections > 100  # the sample exercises real detections, not only empty sets


def test_ordered_cover_preserves_target_identity_and_tester_order(tmp_path):
    models = [{"path": str(i)} for i in range(4)]

    class Simulation:
        def hits(self, path, candidates):
            return hits[int(path.name)]

    hits = [[0, 2], [2], [2, 3, 4], [4]]
    select = lambda: tdf.ordered_cover(tmp_path, models, Simulation(), [0, 2, 3, 4], 5)
    assert select() == [models[0], models[2]]
    hits[1] = [1]  # Same count, different direction.
    with pytest.raises(ValueError, match="SAT targets"):
        select()
    hits[1] = [1, 2]  # A target outside the native detected set.
    with pytest.raises(ValueError, match="SAT targets"):
        select()


def test_loc_compaction_keeps_the_original_models_on_any_failure(tmp_path):
    pytest.importorskip("librelane")
    from librelane.steps import StepException

    models = [{"path": "0"}, {"path": "1"}]
    results = [("a", "str", "DET"), ("a", "stf", "DET"), ("b", "str", "RED")]

    class Simulation:
        def hits(self, path, candidates):
            return hits[int(path.name)]

    hits = [[0], [0, 1]]
    assert tdf.loc_compaction(tmp_path, models, Simulation, results, 3) == (
        [models[1]], {"original": 2, "selected": 1})
    hits[1] = [1, 2]  # Detects a fault outside the SAT-detected set.
    selected, record = tdf.loc_compaction(tmp_path, models, Simulation, results, 3)
    assert selected is models and record.startswith("Original models retained: LOC simulation disagrees")
    for error in (OSError("no core"), StepException("yosys failed")):
        def broken():
            raise error
        selected, record = tdf.loc_compaction(tmp_path, models, broken, results, 3)
        assert selected is models and record == f"Original models retained: {error}"


@pytest.mark.parametrize("witnesses", [False, True])
def test_explicit_loc_witnesses_keep_the_original_models(tmp_path, monkeypatch, witnesses):
    pytest.importorskip("librelane")
    import flow_atpg

    adapters = adapters_module()
    argvs = []
    monkeypatch.setattr(flow_atpg, "_atpg_libraries", lambda *args: ("cells.lib",))
    monkeypatch.setattr(flow_atpg, "_capture_controls", lambda *args: {})
    monkeypatch.setattr(adapters.Commands, "run", lambda self, argv, **kwargs: argvs.append(list(map(str, argv))))
    (tmp_path / "input").mkdir()
    (tmp_path / "input/sdd_observations.json").write_text(
        json.dumps({"loc_witnesses": "results/witnesses.json"} if witnesses else {}))
    (tmp_path / "n.v").write_text("module core; endmodule")
    flow_atpg.transition(tmp_path, tmp_path, state={"nl": str(tmp_path / "n.v")},
                         config={"CLOCK_PORT": "clk", "DESIGN_NAME": "core"}, compact_loc=True)
    assert ("--compact-loc" in argvs[0]) is not witnesses


@pytest.mark.parametrize("models", [["transition"], ["transition", "small_delay"]])
def test_step98_compacts_only_for_a_small_delay_requirement(tmp_path, monkeypatch, models):
    pytest.importorskip("librelane")
    import flow_atpg

    seen = []
    monkeypatch.setattr("atpg_pattern_replay._context", lambda *args: None)
    monkeypatch.setattr(flow_atpg, "transition", lambda *args, **kwargs: seen.append(kwargs) or {})
    monkeypatch.setattr(flow_atpg, "path_delay", lambda *args, **kwargs: {}, raising=False)
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L20_DFT_SCAN_TOPOLOGY.json").write_text(json.dumps({"fields": {"fault_models": models}}))
    flow_atpg._native_pattern_manifest(tmp_path, tmp_path / "final", state={}, config={})
    assert seen[0]["compact_loc"] is ("small_delay" in models)


def _selection_report(digests, compaction, folder="phase2/stage2/dft/tdf/models-x"):
    """A transition report naming models by digest; no model file exists."""
    return {"verdict": "PASS", "loc_compaction": compaction, "native_two_pattern_models": {
        "models": [{"path": f"{folder}/{index:06d}.json", "sha256": digest} for index, digest in enumerate(digests)]}}


def _graded_record(tmp_path, status, report):
    import flow_atpg

    record = tmp_path / flow_atpg.SDD_GRADED_SELECTION
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(json.dumps({"status": status, **flow_atpg._loc_selection(report)}))


def test_step98_claims_small_delay_only_for_the_set_step73_graded_with_a_pass(tmp_path):
    import flow_atpg

    cover = {"original": 3, "selected": 2}
    claim = lambda report: flow_atpg._small_delay_claim(tmp_path, flow_atpg._loc_selection(report))
    step, = claim(_selection_report(["a", "b"], cover))
    assert step["status"] == "NOT_MEASURED" and "No readable record" in step["detail"]
    _graded_record(tmp_path, "PASS", _selection_report(["a", "b"], cover, "step73"))
    # Step 98 regenerates its own model files; the same digests in another folder are the same set.
    assert claim(_selection_report(["a", "b"], cover, "step98")) == []
    for shipped in (_selection_report(["a", "c"], cover), _selection_report(["a", "b", "c"], "Original models retained: x"),
                    _selection_report(["a", None], cover)):
        step, = claim(shipped)
        assert step["status"] == "NOT_MEASURED" and "differ from the set Step 73 graded" in step["detail"]
    # Both fell back to the original models: the reason text (it can name a run's path) is not compared.
    _graded_record(tmp_path, "PASS", _selection_report(["a"], "Original models retained: /run/1/core.v"))
    assert claim(_selection_report(["a"], "Original models retained: /run/2/core.v")) == []
    # Step 73's native grade decides; a set Step 73 only prepared or failed carries no claim.
    for status, verdict in (("NOT_MEASURED", "NOT_MEASURED"), ("FAIL", "FAIL")):
        _graded_record(tmp_path, status, _selection_report(["a"], None))
        step, = claim(_selection_report(["a"], None))
        assert (step["name"], step["status"], step["ran"]) == ("small_delay native grading", verdict, verdict == "FAIL")
    # Without a set of its own (its transition generation failed) Step 98 still needs Step 73's PASS.
    assert flow_atpg._small_delay_claim(tmp_path, None)[0]["status"] == "FAIL"


def test_a_step73_return_before_its_grade_leaves_no_earlier_record(tmp_path, monkeypatch):
    import flow_atpg
    import flow_engine
    import sdd_atpg_run

    config = {"CLOCK_PORT": "clk", "DESIGN_NAME": "core", "DEFAULT_CORNER": "nom_tt"}
    record = tmp_path / flow_atpg.SDD_GRADED_SELECTION
    # No path-delay report: small_delay returns first.
    _graded_record(tmp_path, "PASS", _selection_report(["a"], None))
    flow_atpg.small_delay(tmp_path, tmp_path, config=config)
    assert not record.exists()
    # The default corner's SDF is missing: the native grade returns before it starts.
    (tmp_path / "reports/phase2/dft/path_delay_coverage.json").write_text("{}")
    monkeypatch.setattr(flow_engine, "document_value", lambda *args, **kwargs: None)
    monkeypatch.setattr(sdd_atpg_run, "run_sdd_atpg", lambda *args: (0, {"margin_ns": 4}))
    _graded_record(tmp_path, "PASS", _selection_report(["a"], None))
    (tmp_path / "n.v").write_text("module core; endmodule")
    result = flow_atpg.small_delay(tmp_path, tmp_path, config=config, state={"nl": str(tmp_path / "n.v"), "sdf": {}})
    assert result["native_steps"][-1]["status"] == "NOT_MEASURED" and not record.exists()
    step, = flow_atpg._small_delay_claim(tmp_path, flow_atpg._loc_selection(_selection_report(["a"], None)))
    assert step["status"] == "NOT_MEASURED"


@pytest.mark.parametrize("merged", [True, False])
def test_step73_records_a_sharded_grade_without_the_phase_a_model_files(tmp_path, monkeypatch, merged):
    """Re-entry on a prepared shard directory: the report travels, the model files it names do not."""
    pytest.importorskip("librelane")
    import atpg_pattern_replay
    import flow_atpg
    import sdd_shards
    import sdf_gate_sim

    root = tmp_path / "prepared"
    report = _selection_report(["a" * 64, "b" * 64], {"original": 3, "selected": 2})
    for name in sdd_shards.PREPARED:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text("{}")
    (root / sdd_shards.PREPARED[0]).write_text(json.dumps(report))
    (root / sdd_shards.PREPARED[3]).write_text(json.dumps({"form": "serial_scan_protocol"}))
    (root / sdd_shards.GRADE).mkdir(parents=True)
    (root / sdd_shards.GRADE / "fault_shards.json").write_text("{}")
    monkeypatch.setenv("VIBEIC_SDD_SHARDS", str(root))
    monkeypatch.setenv("VIBEIC_SDD_SHARD_SPANS", "2")
    monkeypatch.setattr(sdd_shards.SddShards, "check", lambda self, *inputs: None)
    monkeypatch.setattr(flow_atpg, "_atpg_libraries", lambda *args: ())
    monkeypatch.setattr(atpg_pattern_replay, "_context", lambda *args: None)
    monkeypatch.setattr(sdf_gate_sim, "gf180_timing_families", lambda cells: set())
    monkeypatch.setattr(flow_atpg, "read_expanded", lambda path: {"scan_chains": []})
    monkeypatch.setattr(flow_atpg, "_parallel_scan_controls", lambda *args: None)
    monkeypatch.setattr(flow_atpg, "_screen_misses_floor", lambda *args: False)
    monkeypatch.setattr(flow_atpg, "transition", lambda *args, **kwargs: pytest.fail("generated again"))
    step = {"name": "grade", "ran": True, "exit_code": 0, "status": "PASS" if merged else "NOT_MEASURED"}
    monkeypatch.setattr(flow_atpg, "_sharded_small_delay", lambda *args, **kwargs: (
        {"production_test_transition_coverage_lower": 99.5} if merged else {}, [step], "route "))
    (tmp_path / "steps").mkdir()
    sdf = tmp_path / "nom.sdf"
    sdf.write_text("(DELAYFILE)")
    (tmp_path / "n.v").write_text("module core; endmodule")
    metrics, steps, _ = flow_atpg._native_small_delay(
        tmp_path, tmp_path / "steps", state={"nl": str(tmp_path / "n.v"), "sdf": {"nom_tt": str(sdf)}},
        config={"CLOCK_PORT": "clk", "DESIGN_NAME": "core", "DEFAULT_CORNER": "nom_tt"}, margin_ns=4.0)
    assert not any(tmp_path.rglob("000000.json"))
    assert [item["status"] for item in steps] == [step["status"]]
    record = json.loads((tmp_path / flow_atpg.SDD_GRADED_SELECTION).read_text())
    assert record == {"status": "PASS" if merged else "NOT_MEASURED",
                      "loc_compaction": {"original": 3, "selected": 2}, "models": ["a" * 64, "b" * 64]}
    claim = flow_atpg._small_delay_claim(tmp_path, flow_atpg._loc_selection(report))
    assert claim == [] if merged else [item["status"] for item in claim] == ["NOT_MEASURED"]


def test_loc_note_discloses_generated_kept_and_fallback():
    import flow_atpg

    assert "6705 generated, 433 kept" in flow_atpg._loc_note(
        {"loc_compaction": {"original": 6705, "selected": 433}, "launch_capture_pattern_count": 433})
    assert "all 9 generated kept (Original models retained: why)" in flow_atpg._loc_note(
        {"loc_compaction": "Original models retained: why", "launch_capture_pattern_count": 9})
    assert "no compaction attempted" in flow_atpg._loc_note({"launch_capture_pattern_count": 9})
