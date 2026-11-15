"""Adjusted test coverage requires native untestable fault classifications."""

import json

import pytest

import fault_atpg_run as fault
import fault_output_activation as activation


@pytest.mark.parametrize("target,expected_exit", [(None, 0), (95, 1)])
def test_native_undetected_faults_are_not_structural_exclusions(
        tmp_path, monkeypatch, target, expected_exit):
    synth = tmp_path / "phase2/stage2/synth"
    dft = tmp_path / "phase2/stage2/dft"
    synth.mkdir(parents=True)
    dft.mkdir()
    (synth / "netlist.v").write_text(
        "module core(input clk,input d,output q); "
        "MYDFF u0(.C(clk),.D(d),.Q(q)); endmodule\n")
    (dft / "cut_netlist.v").write_text(
        "module core(input d,input u0,output q); wire unused; "
        "BUF b(.A(d),.Y(q)); TIE t(.Y(unused)); endmodule\n")
    stale = dft / "test_coverage.json"
    stale.write_text(json.dumps({"computed": True, "test_coverage_pct": 100}))
    native = (
        "ratio: 0.5\nfaultPoints:\n- unused\n- d\n"
        "sa0Covered:\n- d\nsa1Covered:\n- d\n"
        "sa0Uncovered:\n- unused\nsa1Uncovered:\n- unused\n")
    liberty = (
        'cell (BUF) { pin (A) { direction : input; } '
        'pin (Y) { direction : output; } } '
        'cell (TIE) { pin (Y) { direction : output; } }')

    def run(project, command, **kwargs):
        if command[0] == "cat":
            return 0, liberty, ""
        if "fault atpg" in " ".join(command):
            (dft / "coverage.yml").write_text(native)
            (dft / "tv.json").write_text(json.dumps({"outputs": []}))
        return 0, "", ""

    monkeypatch.setattr(fault, "_run_docker", run)
    monkeypatch.setattr(fault, "_atpg_liberty_container_path",
                        lambda *args: "/work/cells.lib")
    monkeypatch.setattr(activation, "activation_targets", lambda *args: [])
    code, report = fault.run_fault(
        tmp_path, "phase2/stage2/synth/netlist.v", "clk", "custom", target, 4,
        cell_model_override="/work/cells.v", dff_cells_override="MYDFF",
        run_transition=False)

    assert code == expected_exit
    assert report["coverage_pct"] == 50
    assert report["coverage_measured"] is True
    assert report["stuck_at_ge_target"] == (None if target is None else False)
    assert report["test_coverage_measured"] is False
    assert report["test_coverage_pct"] is None
    assert report["test_coverage_untestable_excluded"] is None
    assert "native" in report["test_coverage_source"].lower()
    assert json.loads(stale.read_text())["computed"] is False
    assert (dft / "coverage.yml").read_text() == native
