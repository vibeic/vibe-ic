"""Native multi-target LOC tests for simultaneous hits and singleton fallback."""
import shutil
from pathlib import Path

import pytest

import transition_fault_atpg_run as tdf


@pytest.mark.skipif(not shutil.which("yosys"), reason="native Yosys is required")
@pytest.mark.parametrize("nets, controls, redundant", [
    (["a", "b"], {"en": 1}, set()),
    (["a"], {"en": 1}, set()),
    (["a", "b"], {"en": 1, "aux": 0}, {"b"}),
])
def test_multi_target_native(tmp_path, nets, controls, redundant):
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
    wire a_alias;
    wire b_alias;
    assign \q.d  = ~q;
    assign a = q & en;
    assign b = q & aux;
    assign a_alias = a;
    assign b_alias = b;
    assign p = a_alias ^ aux;
    assign r = b_alias ^ en;
    endmodule
    """
    (tmp_path / "flat.v").write_text(core)
    top, inputs, outputs, pairs = tdf.parse_cut_ports(core)
    (tmp_path / "miter.v").write_text(tdf.build_loc_miter(top, inputs, outputs, pairs))
    ports = tdf._loc_model_ports(inputs, outputs, pairs)
    faults = tdf.enumerate_tdf_faults(nets)
    native_core = tdf._native_fault_module(tmp_path, "flat.v", top, 30, scalarize=True)
    simulator = LocFaultSimulation(native_core, ports, faults)
    model_directory = tdf._native_model_directory(tmp_path, tmp_path)
    results, _, complete, rc, diagnostics, models = tdf._multi_target_batches(
        tmp_path, "flat.v", "miter.v", top, inputs, outputs, pairs, faults, simulator, ports,
        model_directory, controls, None, 30, None, tmp_path)

    assert rc == 0 and complete, "\n".join(diagnostics)
    assert results == [(net, kind, "RED" if net in redundant else "DET")
                       for net, kind, _, _ in faults]
    assert len(models) == 2
    assert len({item["path"] for item in models}) == 2
    log = (tmp_path / "sat_run.log").read_text()
    assert f"LOC query for 2 of {len(faults)} targets" in log
    if len(nets) == 1 or redundant:
        assert "no model found: SUCCESS!" in log
        assert log.count("LOC query for 2 of") == 1
    for model in models:
        assert simulator.hits(Path(tmp_path, model["path"]), range(len(faults)))
