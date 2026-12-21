"""Interface checks only; native format/replay qualification runs separately."""
import json
from pathlib import Path
import subprocess

import pytest

pytest.importorskip("librelane")

import atpg_pattern_replay as producer
import flow_atpg
import flow_dft_steps
from flow_native_adapters import Commands
from librelane_plugins.librelane_plugin_vibeic import TestPatternReplay


def _subject(tmp_path, monkeypatch, required=("stuck_at", "transition")):
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L20_DFT_SCAN_TOPOLOGY.json").write_text(json.dumps({"fields": {
        "fault_models": list(required)}}))
    reports = tmp_path / "reports/phase2/dft"
    reports.mkdir(parents=True)
    (reports / "coverage.json").write_text(json.dumps({
        "coverage_measured": True, "atpg_exit": 0}))
    vectors = tmp_path / "phase2/stage2/dft/tv.json"
    vectors.parent.mkdir(parents=True)
    vectors.write_text('{"inputs":[],"outputs":[],"coverageList":[]}\n')
    sdc = tmp_path / "implementation.sdc"
    sdc.write_text("create_clock -name capture -period 40 [get_ports pulse]\n"
                   "set_output_delay -clock capture -max 10 [get_ports serial_out]\n")
    monkeypatch.setattr(flow_dft_steps, "scan_intent", lambda project: (
        {"clock": "pulse", "scan_in": "serial_in", "scan_out": "serial_out",
         "scan_enable": "shift"}, {"signal": "clear", "shift_value": 1}))
    monkeypatch.setattr(flow_dft_steps, "functional_level", lambda project, chain: 0)

    def prepare(project, directory, **kwargs):
        path = directory / "native_pattern_replay.json"
        path.write_text(json.dumps({"models": [], "cases": [{
            "id": directory.name, "module": "native_tb", "dut_instance": "dut",
            "pattern": str(directory / "native.mem"),
            "testbench": str(directory / "native_tb.v"), "vector_count": 2}]}))
        return path

    monkeypatch.setattr(producer, "_context", lambda *args: None)
    monkeypatch.setattr(producer, "prepare_stuck_at_replay", prepare)
    monkeypatch.setattr(producer, "prepare_two_pattern_replay", prepare)

    def transition(project, directory, **kwargs):
        (directory / "transition_fault_atpg_run.json").write_text(json.dumps({"verdict": "PASS"}))
        return {"native_steps": []}

    monkeypatch.setattr(flow_atpg, "transition", transition)
    # The serial scan-protocol path depends on the OpenSTIL tools on PATH; this
    # fixture is about the parallel export, so it pins tools without that mode.
    import serial_scan_stil
    monkeypatch.setattr(serial_scan_stil, "scan_tools_capable",
                        lambda: (False, "the image's openstil-write has no scan-protocol mode"))
    return vectors, {"nl": str(tmp_path / "implementation.v"), "sdc": str(sdc)}, {
        "CLOCK_PERIOD": 123}


@pytest.mark.parametrize("outcome", ["success", "failed", "missing_tool", "missing_file"])
def test_native_stil_export_uses_existing_vectors_and_sdc_without_changing_replay(
        tmp_path, monkeypatch, outcome):
    vectors, state, config = _subject(tmp_path, monkeypatch)
    original_vectors = vectors.read_bytes()
    calls = []

    def run(self, argv, **kwargs):
        argv = list(map(str, argv))
        calls.append(argv)
        if outcome == "missing_tool":
            return None
        target = Path(argv[argv.index("--output-stil") + 1])
        if outcome != "missing_file":
            target.write_text("STIL 1.0;\n")
        (self.directory / "command_1.log").write_text("native command interface fixture\n")
        return subprocess.CompletedProcess(argv, 2 if outcome == "failed" else 0)

    monkeypatch.setattr(Commands, "run", run)

    def replay(self, state):
        directory = Path(self.step_dir)
        (directory / "pattern_replay_results.json").write_text(json.dumps({
            "verdict": "PASS", "good_machine_errors": 0, "runs": []}))
        return {}, {"final_pattern_good_machine_errors": 0,
                    "vibeic__pattern_replay__vector__count": 4}

    monkeypatch.setattr(TestPatternReplay, "run", replay)
    result = flow_atpg.final_patterns(tmp_path, tmp_path / "row", state=state, config=config)
    assert len(calls) == 1
    argv = calls[0]
    assert argv[:3] == ["fault", "export", str(vectors)]
    assert float(argv[argv.index("--period-ns") + 1]) == 40
    assert float(argv[argv.index("--sample-offset-ns") + 1]) == 30
    target = Path(argv[argv.index("--output-stil") + 1])
    assert target.name == "stuck_at.stil"
    assert target.parent.name == "stuck_at"
    assert vectors.read_bytes() == original_vectors
    assert result["exit_code"] == 0
    assert result["metrics"]["final_pattern_good_machine_errors"] == 0
    assert "export_roundtrip_errors" not in result["metrics"]
    assert result["native_steps"] == [{"name": TestPatternReplay.id, "ran": True,
                                       "exit_code": 0, "status": "PASS"}]
    assert "export roundtrip errors have no native measurement" in result["detail"]
    stil_reports = [path for path in result["reports"] if path.endswith(".stil")]
    assert stil_reports == ([str(target)] if outcome == "success" else [])
    assert target.is_file() == (outcome == "success")
    if outcome != "success":
        assert "STIL export not produced" in result["detail"]


@pytest.mark.parametrize("timing_problem", ["missing_sdc", "unresolved_delay", "missing_period"])
def test_stil_export_does_not_guess_missing_timing_or_hide_prepared_patterns(
        tmp_path, monkeypatch, timing_problem):
    _, state, config = _subject(tmp_path, monkeypatch)
    if timing_problem == "missing_sdc":
        state.pop("sdc")
    elif timing_problem == "unresolved_delay":
        Path(state["sdc"]).write_text(
            "create_clock -name capture -period 40 [get_ports pulse]\n"
            "set_output_delay $unresolved [get_ports serial_out]\n")
    else:
        config.pop("CLOCK_PERIOD")
    monkeypatch.setattr(Commands, "run", lambda *args, **kwargs: pytest.fail(
        "missing timing must not be replaced by a native CLI default"))
    directory = tmp_path / "prepared"
    directory.mkdir()
    path, missing, detail = flow_atpg._native_pattern_manifest(
        tmp_path, directory, state=state, config=config)
    assert missing == []
    assert [case["id"] for case in json.loads(path.read_text())["cases"]] == ["stuck_at", "transition"]
    assert "STIL export not produced" in detail


def test_non_fault_models_do_not_acquire_an_export_or_roundtrip_claim(tmp_path, monkeypatch):
    _, state, config = _subject(tmp_path, monkeypatch, required=("transition",))
    monkeypatch.setattr(Commands, "run", lambda *args, **kwargs: pytest.fail(
        "native TVInfo export belongs only to the Fault stuck-at producer"))
    directory = tmp_path / "prepared"
    directory.mkdir()
    path, missing, detail = flow_atpg._native_pattern_manifest(
        tmp_path, directory, state=state, config=config)
    assert missing == []
    assert [case["id"] for case in json.loads(path.read_text())["cases"]] == ["transition"]
    # No Fault TVInfo export or stuck-at roundtrip claim; the transition patterns' own
    # serial STIL is attempted and, without an implementation here, reported as not produced.
    assert "stuck-at" not in detail and "stuck_at" not in detail
    assert "Serial scan-protocol transition STIL not produced" in detail


def test_only_the_transition_program_shifts_its_chain_test_at_speed(tmp_path, monkeypatch):
    _, state, config = _subject(tmp_path, monkeypatch, required=("stuck_at", "transition"))
    asked = {}
    monkeypatch.setattr(flow_atpg, "_serial_stil", lambda *args, model="stuck_at", chain_at_speed=False, **kwargs: (
        asked.update({model: chain_at_speed}) or ("", [])))
    directory = tmp_path / "prepared"
    directory.mkdir()
    flow_atpg._native_pattern_manifest(tmp_path, directory, state=state, config=config)
    assert asked == {"stuck_at": False, "transition": True}


def test_small_delay_preparation_does_not_claim_a_replay_that_did_not_happen(tmp_path, monkeypatch):
    _, state, config = _subject(tmp_path, monkeypatch, required=("transition", "small_delay"))
    # Step 73's native grade passed on the same (empty) LOC set this stub transition report ships.
    (tmp_path / flow_atpg.SDD_GRADED_SELECTION).write_text(
        json.dumps({"status": "PASS", "loc_compaction": None, "models": []}))
    # No path-delay report exists, so nothing of the path-delay population was prepared.
    directory = tmp_path / "prepared"
    directory.mkdir()
    path, missing, detail = flow_atpg._native_pattern_manifest(
        tmp_path, directory, state=state, config=config)
    assert [step["name"] for step in missing] == ["path_delay native patterns"]
    assert missing[0]["status"] == "NOT_MEASURED"
    assert [case["id"] for case in json.loads(path.read_text())["cases"]] == ["transition"]
    # Preparing patterns is not replaying them; only the replay itself may report a replay.
    assert "replayed once" not in detail and "Small-delay" not in detail
