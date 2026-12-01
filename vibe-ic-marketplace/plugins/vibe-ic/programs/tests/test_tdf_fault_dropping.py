"""Single-target LOC generation with logic fault dropping (opt-in)."""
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
    faults, queried, simulator, (results, _, complete, rc, _, models) = _run(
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
    dropping_dir = tdf._native_model_directory(tmp_path, tmp_path)
    dropping = tdf._fault_dropping_batches(tmp_path, "flat.v", "miter.v", top, faults, names, simulator,
                                           ports, dropping_dir, {"en": 1}, None, 30, None, tmp_path)
    assert single[2] and dropping[2] and single[3] == dropping[3] == 0
    assert dropping[0] == single[0]
    assert 1 <= len(dropping[5]) <= len(single[5])
