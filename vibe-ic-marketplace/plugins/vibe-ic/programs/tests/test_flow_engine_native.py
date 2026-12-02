from __future__ import annotations

import argparse
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


def native_run(project: Path, programs: Path, strategy=None) -> dict:
    sys.path.insert(0, str(programs))
    import flow_engine as engine
    import task_nature_route as router

    prompt = "Build a 16-bit synchronous counter hard macro IP on sky130A for integration."
    docs = project / "phase1/generated_docs"
    rtl = project / "phase2/stage1/rtl"
    docs.mkdir(parents=True, exist_ok=True)
    rtl.mkdir(parents=True, exist_ok=True)
    (project / "input/docs").mkdir(parents=True, exist_ok=True)
    (project / "input/docs/requirements.md").write_text(prompt + "\n")
    (rtl / "unit.v").write_text(
        "module unit(input wire clk, input wire reset_n, output reg [15:0] q);\n"
        "always @(posedge clk) begin\n"
        "  if (!reset_n) q <= 16'b0; else q <= q + 16'b1;\n"
        "end\nendmodule\n")
    for name, value in {
        "L9_INTEGRATION_SPEC.json": {"top_module": "unit"},
        "L8_TIMING_WAVEFORM.json": {"clock_domains": [{
            "domain_kind": "primary", "source_pin": "clk", "period_ns": 20}]},
        "L19_CONSTRAINTS_PDK.json": {"fields": {"pdk_target": "sky130A",
            "constraint_declarations": ([{"kind": "flow_setting", "token": "SYNTH_STRATEGY",
                "value": strategy}] if strategy else [])}},
    }.items():
        (docs / name).write_text(json.dumps(value) + "\n")
    route = router.route_decision_receipt(
        prompt, nature="spec_generation", delivery_target="ip_hardmacro")
    report = engine.run(project, route=route,
                        from_name="structural_rtl_preflight", to_name="io_pad_ring_and_power_distribution")
    steps = {row["name"]: row for row in report["steps"]}
    for name in ("rtl_validation_and_lint", "synthesis"):
        native_checks = [check for check in steps[name]["metrics"]
                         if "/librelane/" in (check.get("source") or {}).get("file", "")]
        assert native_checks and all(check["status"] == "PASS" for check in native_checks), steps[name]
        assert all(row["exit_code"] in (None, 0) for row in steps[name]["native_steps"]), steps[name]
    exploration = project / "steps/synthesis/synthesis_exploration"
    config = json.loads((project / "steps/synthesis/yosys_synthesis/config.json").read_text())
    assert config["SYNTH_STRATEGY"] == (strategy or "AREA 0")
    assert not exploration.exists()
    floorplan = steps["die_floorplan_and_macros"]
    actual = [row for row in floorplan["native_steps"] if row["name"] == "OpenROAD.Floorplan"]
    assert len(actual) == 1 and actual[0]["ran"] and actual[0]["exit_code"] == 0, floorplan
    state = json.loads((project / "steps/die_floorplan_and_macros/state_out.json").read_text())
    assert Path(state["odb"]).is_file()
    sizing = json.loads((project / "work/flow/chip/pdn_sizing.json").read_text())
    config = json.loads((project / "steps/io_pad_ring_and_power_distribution/openroad_generatepdn/config.json").read_text())
    from decimal import Decimal
    assert all(Decimal(str(config[key])) == Decimal(str(value)) for key, value in sizing["settings"].items())
    assert report["route"] == route
    assert report["fail"] == 0, report
    return report


@pytest.mark.parametrize("strategy", [None, "DELAY 4"])
def test_native_lint_synthesis_floorplan(tmp_path, strategy):
    if importlib.util.find_spec("librelane") is None:
        pytest.skip("LibreLane runtime is required for the real-tool test")
    native_run(tmp_path, Path(os.environ.get(
        "FLOW_ENGINE_PROGRAMS", str(Path(__file__).resolve().parents[1]))), strategy)


@pytest.mark.parametrize("lint_errors", [None, 0, 2])
def test_missing_metadata_preserves_a_valid_native_database(tmp_path, lint_errors):
    if importlib.util.find_spec("librelane") is None:
        pytest.skip("LibreLane runtime is required")
    import flow_engine as engine
    from librelane.state import State, DesignFormat
    from librelane.common import Path as NativePath

    rtl = tmp_path / "phase2/stage1/rtl"
    rtl.mkdir(parents=True)
    (rtl / "unit.v").write_text("module unit(input clk, output q); assign q=clk; endmodule\n")
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L9_INTEGRATION_SPEC.json").write_text(json.dumps({"top_module": "unit"}))
    (docs / "L8_TIMING_WAVEFORM.json").write_text(json.dumps({"clock_domains": [
        {"domain_kind": "primary", "source_pin": "clk", "period_ns": 20}]}))
    (docs / "L19_CONSTRAINTS_PDK.json").write_text(json.dumps({"fields": {"pdk_target": "sky130A"}}))
    chain = engine.NativeChain(tmp_path, {"delivery_target": "ip_hardmacro"})
    chain.initialize()
    odb = tmp_path / "valid-input.odb"
    odb.touch()
    metrics = {"upstream": 1}
    if lint_errors is not None:
        metrics["design__lint_error__count"] = lint_errors
    chain.state = State({DesignFormat.ODB: NativePath(str(odb))}, metrics=metrics)
    output = tmp_path / "step"
    output.mkdir()
    result = chain.execute(output, {"steps": ["Odb.SetPowerConnections"] +
        (["Checker.LintErrors"] if lint_errors is not None else [])})
    assert "missing required input 'json_h'" in result.native_steps[0]["detail"]
    assert result.native_steps[0]["status"] == "NOT_MEASURED"
    assert result.native_steps[0]["exit_code"] is None
    assert (output / "odb_setpowerconnections/state_in.json").is_file()
    assert not result.ran
    if lint_errors is not None:
        assert not result.native_steps[1]["ran"]
        assert result.native_steps[1]["status"] == "NOT_MEASURED"
        assert "design__lint_error__count" not in result.metrics
    observed = engine.measure([{"metric": "design__lint_error__count", "operator": "<=", "limit": 0}],
                              result.metrics, chain.config, {"always": True})
    assert engine.evaluate(result, observed) == "NOT_MEASURED"
    assert chain.state.get_by_df(DesignFormat.ODB) == str(odb)
    assert chain.state.metrics["upstream"] == 1
    if lint_errors is not None:
        chain.owner.config = chain.owner.config.copy(RUN_DRT=False)
        chain.config = chain.owner.config.to_raw_dict()
        disabled = chain.execute(tmp_path / "disabled", {"steps": [
            "OpenROAD.DetailedRouting", "Checker.LintErrors"]})
        assert disabled.native_steps[0]["native_config_disabled"]
        assert disabled.native_steps[1]["ran"]
        assert disabled.metrics["design__lint_error__count"] == lint_errors
        assert engine.evaluate(disabled, []) == ("FAIL" if lint_errors else "PASS")


@pytest.fixture
def native_candidate_chain(tmp_path):
    pytest.importorskip("librelane")
    import flow_engine as engine
    from librelane.common import Path as NativePath
    from librelane.state import DesignFormat, State

    rtl = tmp_path / "phase2/stage1/rtl"
    rtl.mkdir(parents=True)
    (rtl / "unit.v").write_text("module unit(input clk, output q); assign q=clk; endmodule\n")
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L9_INTEGRATION_SPEC.json").write_text(json.dumps({"top_module": "unit"}))
    (docs / "L8_TIMING_WAVEFORM.json").write_text(json.dumps({"clock_domains": [
        {"domain_kind": "primary", "source_pin": "clk", "period_ns": 20}]}))
    (docs / "L19_CONSTRAINTS_PDK.json").write_text(json.dumps({"fields": {"pdk_target": "sky130A"}}))
    chain = engine.NativeChain(tmp_path, {"delivery_target": "ip_hardmacro"})
    chain.initialize()
    views = {}
    for view, name in ((DesignFormat.GDS, "prefill.gds"), (DesignFormat.ODB, "routed.odb"),
                       (DesignFormat.DEF, "routed.def"), (DesignFormat.SPICE, "previous.spice")):
        path = tmp_path / name
        path.write_bytes(b"original candidate")
        views[view] = NativePath(str(path))
    chain.state = State(views, metrics={"upstream": 1})
    return chain


@pytest.mark.parametrize("failure,status", [
    ("step_error", "FAIL"), ("step_exception", "NOT_MEASURED"),
    ("missing_file", "NOT_MEASURED"), ("subprocess", "FAIL")])
@pytest.mark.parametrize("restore_input", [False, True])
def test_failed_inout_transform_cannot_reuse_candidate(
        tmp_path, monkeypatch, native_candidate_chain, failure, status, restore_input):
    import flow_engine as engine
    from librelane.state import DesignFormat
    from librelane.steps import Step, StepError, StepException

    class Transform(Step):
        id = "Test.CandidateTransform"
        inputs = [DesignFormat.GDS]
        outputs = [DesignFormat.GDS, DesignFormat.SPICE]
        config_vars = []

        def run(self, state_in, **kwargs):
            if failure == "step_error":
                raise StepError("native transform failed")
            if failure == "step_exception":
                raise StepException("NOT_MEASURED: incomplete native report")
            if failure == "missing_file":
                raise FileNotFoundError("native output is absent")
            raise subprocess.CalledProcessError(7, ["native-transform"])

    consumed = []

    class Consumer(Step):
        id = "Test.CandidateConsumer"
        inputs = [DesignFormat.GDS]
        outputs = []
        config_vars = []

        def run(self, state_in, **kwargs):
            consumed.append(Path(str(state_in[DesignFormat.GDS])).read_bytes())
            return {}, {}

    monkeypatch.setattr(Step.factory, "get", {Transform.id: Transform, Consumer.id: Consumer}.get)
    chain = native_candidate_chain
    before = chain.state
    directory = tmp_path / "failed"
    result = chain.execute(directory, {"steps": [Transform.id],
                                       "restore_input_on_failure": restore_input})
    assert result.native_steps[0]["status"] == status
    expected = before[DesignFormat.GDS] if restore_input else None
    assert chain.state[DesignFormat.GDS] == expected
    assert chain.state[DesignFormat.SPICE] == (before[DesignFormat.SPICE] if restore_input else None)
    assert chain.state[DesignFormat.ODB] == before[DesignFormat.ODB]
    assert chain.state[DesignFormat.DEF] == before[DesignFormat.DEF]
    assert chain.state.metrics["upstream"] == 1
    assert json.loads((directory / "state_out.json").read_text())["gds"] == expected

    chain.state = before
    chain.restore(directory)
    assert chain.state.get_by_df(DesignFormat.GDS) == expected
    downstream = chain.execute(tmp_path / "downstream", {"steps": [Consumer.id]})
    assert consumed == ([b"original candidate"] if restore_input else [])
    assert downstream.native_steps[0]["status"] == ("PASS" if restore_input else "NOT_MEASURED")
    assert json.loads((tmp_path / "downstream/test_candidateconsumer/state_in.json").read_text()).get("gds") == expected


@pytest.mark.parametrize("primary", ["klayout", "magic"])
def test_magic_streamout_failure_only_clears_views_it_can_produce(
        tmp_path, monkeypatch, native_candidate_chain, primary):
    from librelane.state import DesignFormat
    from librelane.steps import Step, StepError
    from librelane.steps.magic import StreamOut

    class FailedStreamOut(StreamOut):
        def run(self, state_in, **kwargs):
            raise StepError("Magic cannot read the macro PR boundary")

    monkeypatch.setattr(Step.factory, "get", {StreamOut.id: FailedStreamOut}.get)
    chain = native_candidate_chain
    chain.owner.config = chain.owner.config.copy(PRIMARY_GDSII_STREAMOUT_TOOL=primary)
    chain.config = chain.owner.config.to_raw_dict()
    original = chain.state[DesignFormat.GDS]

    result = chain.execute(tmp_path / "streamout", {"steps": [StreamOut.id]})

    assert result.native_steps[0]["status"] == "FAIL"
    assert chain.state[DesignFormat.MAG_GDS] is None
    assert chain.state[DesignFormat.GDS] == (original if primary == "klayout" else None)


def test_checker_failure_preserves_actual_candidate(tmp_path, native_candidate_chain):
    import flow_engine as engine
    from librelane.state import DesignFormat, State

    chain = native_candidate_chain
    chain.state = State(chain.state, metrics={"design__lint_error__count": 2})
    before = chain.state
    result = chain.execute(tmp_path / "checker", {"steps": ["Checker.LintErrors"]})

    assert engine.evaluate(result, []) == "FAIL"
    assert result.native_steps[0]["status"] == "FAIL"
    assert dict(chain.state) == dict(before)
    assert Path(str(chain.state[DesignFormat.GDS])).read_bytes() == b"original candidate"
    assert json.loads((tmp_path / "checker/state_out.json").read_text())["gds"] == before[DesignFormat.GDS]


@pytest.mark.parametrize("count,status", [(0, "PASS"), (98, "FAIL")])
def test_measured_density_topup_commits_candidate_despite_remaining_violations(
        tmp_path, monkeypatch, native_candidate_chain, count, status):
    import flow_density_topup as density
    import flow_engine as engine
    from librelane.common import Path as NativePath
    from librelane.state import DesignFormat, State
    from librelane.steps import Step

    filled = tmp_path / "filled.gds"
    filled.write_bytes(b"actual filled candidate")
    monkeypatch.setattr(density.DensityTopUp, "run_magic", lambda self, state, **kwargs: (
        {DesignFormat.GDS: NativePath(str(filled))}, {density.MAGIC_METRIC: count}))
    consumed = []

    class Consumer(Step):
        id = "Test.FilledCandidateConsumer"
        inputs = [DesignFormat.GDS]
        outputs = []
        config_vars = []

        def run(self, state_in, **kwargs):
            consumed.append(Path(str(state_in[DesignFormat.GDS])).read_bytes())
            return {}, {}

    native_get = Step.factory.get
    monkeypatch.setattr(Step.factory, "get", lambda name: Consumer if name == Consumer.id else native_get(name))
    chain = native_candidate_chain
    chain.owner.config = chain.owner.config.copy(KLAYOUT_DENSITY_RUNSET=None)
    chain.config = chain.owner.config.to_raw_dict()
    chain.state = State(chain.state, metrics={density.MAGIC_METRIC: 695})
    before = chain.state
    result = chain.execute(tmp_path / "density", {"steps": [density.DensityTopUp.id]})
    row = next(row for row in engine.read_json(engine.TABLE)["steps"]
               if row["name"] == "metal_density_fill")
    observed = engine.measure(row["checks"], result.metrics, chain.config, {"ic": True})

    assert engine.evaluate(result, observed) == status
    assert observed[0]["value"] == count and observed[0]["limit"] == 0
    assert chain.state[DesignFormat.GDS] == str(filled)
    assert chain.state[DesignFormat.ODB] == before[DesignFormat.ODB]
    assert chain.state[DesignFormat.DEF] == before[DesignFormat.DEF]
    assert json.loads((tmp_path / "density/state_out.json").read_text())["gds"] == str(filled)
    chain.restore(tmp_path / "density")
    downstream = chain.execute(tmp_path / "consumer", {"steps": [Consumer.id]})
    assert downstream.native_steps[0]["status"] == "PASS"
    assert consumed == [b"actual filled candidate"]
    assert json.loads((tmp_path / "consumer/test_filledcandidateconsumer/state_in.json").read_text())["gds"] == str(filled)


def test_failed_chip_preparation_charges_native_time_once(tmp_path):
    if importlib.util.find_spec("librelane") is None:
        pytest.skip("LibreLane runtime is required")
    import flow_engine as engine
    rtl = tmp_path / "phase2/stage1/rtl"
    rtl.mkdir(parents=True)
    (rtl / "unit.v").write_text("module unit(input clk, output q); this is invalid RTL; endmodule\n")
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L9_INTEGRATION_SPEC.json").write_text(json.dumps({"top_module": "unit"}))
    (docs / "L8_TIMING_WAVEFORM.json").write_text(json.dumps({"clock_domains": [
        {"domain_kind": "primary", "source_pin": "clk", "period_ns": 20}]}))
    (docs / "L19_CONSTRAINTS_PDK.json").write_text(json.dumps({"fields": {"pdk_target": "sky130A"}}))
    chain = engine.NativeChain(tmp_path, {"delivery_target": "shippable_gds"})
    first = chain.execute(tmp_path / "first", {"steps": ["Yosys.JsonHeader"]})
    assert first.tool_seconds > 0
    assert first.tool_seconds == sum(row.get("tool_seconds", 0) for row in first.native_steps)
    assert first.native_steps[0]["name"] == "Yosys.JsonHeader"
    assert first.native_steps[0]["status"] == "FAIL"
    assert engine.evaluate(first, []) == "FAIL"
    second = chain.execute(tmp_path / "second", {"steps": ["Yosys.JsonHeader"]})
    assert second.tool_seconds == 0
    assert len(chain.preparation_runs) == 1


def test_restoring_native_state_replaces_cached_metrics(tmp_path):
    if importlib.util.find_spec("librelane") is None:
        pytest.skip("LibreLane runtime is required")
    import flow_engine as engine
    import librelane.flows
    from librelane.state import State, DesignFormat
    from librelane.common import Path as NativePath

    database = tmp_path / "current.odb"
    database.touch()
    native = State({DesignFormat.ODB: NativePath(str(database))},
                   metrics={"native_tool_count": 0, "upstream_area": 5})
    (tmp_path / "state_out.json").write_text(native.dumps())
    chain = engine.NativeChain(tmp_path, {"delivery_target": "rtl"})
    chain.state = State(metrics={"cached_tool_count": 1, "upstream_area": 9})

    chain.restore(tmp_path)

    assert "cached_tool_count" not in chain.state.metrics
    assert dict(chain.state.metrics) == {"native_tool_count": 0, "upstream_area": 5}
    assert chain.state.get_by_df(DesignFormat.ODB) == str(database)


def test_resumed_pdn_uses_sized_native_configuration(tmp_path, monkeypatch):
    pytest.importorskip("librelane")
    import flow_engine as engine
    import flow_pdn_current

    report = native_run(tmp_path, Path(__file__).resolve().parents[1])
    floorplan = tmp_path / "steps/die_floorplan_and_macros/result.json"
    earlier = floorplan.read_bytes()
    monkeypatch.setattr(flow_pdn_current, "current_settings", lambda *args, **kwargs: {
        "PDN_VWIDTH": 2.0, "PDN_HWIDTH": 2.0})

    resumed = engine.run(tmp_path, route=report["route"],
        from_name="io_pad_ring_and_power_distribution", to_name="io_pad_ring_and_power_distribution")

    config = json.loads((tmp_path / "steps/io_pad_ring_and_power_distribution/openroad_generatepdn/config.json").read_text())
    assert config["PDN_VWIDTH"] == config["PDN_HWIDTH"] == 2
    assert resumed["steps"][0]["status"] == "PASS"
    assert floorplan.read_bytes() == earlier


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--project", type=Path, required=True)
    parser.add_argument("--programs", type=Path, default=Path(__file__).resolve().parents[1])
    arguments = parser.parse_args()
    result = native_run(arguments.project.resolve(), arguments.programs.resolve())
    print(json.dumps({key: value for key, value in result.items() if key != "steps"}, indent=2))


def test_synthesis_replaces_preflight_header_when_top_changes(tmp_path):
    pytest.importorskip("librelane")
    import flow_engine as engine
    from flow_config import create_native_flow, native_defaults
    from librelane.common import Toolbox
    from librelane.state import State, DesignFormat
    from librelane.steps import Step

    core = tmp_path / "core.v"
    core.write_text("module core(input clk, output reg q); "
                    "always @(posedge clk) q <= ~q; endmodule\n")
    wrapper = tmp_path / "wrapper.v"
    wrapper.write_text("module chip(input clk, output q); core u_core(clk, q); endmodule\n")
    config = {"DESIGN_NAME": "core", "PDK": "sky130A", "VERILOG_FILES": [str(core)],
              "CLOCK_PORT": "clk", "CLOCK_PERIOD": 20}
    owner = create_native_flow("Classic", config, design_dir=str(tmp_path),
                               pdk_root=os.environ["PDK_ROOT"])
    toolbox = Toolbox(str(tmp_path / "tool_tmp"))
    initial = Step.factory.get("Yosys.JsonHeader")(owner.config, State()).start(
        toolbox=toolbox, step_dir=str(tmp_path / "preflight"))
    old_header = initial[DesignFormat.JSON_HEADER]
    assert "core" in json.loads(Path(old_header).read_text())["modules"]

    config.update(DESIGN_NAME="chip", VERILOG_FILES=[str(core), str(wrapper)])
    chain = engine.NativeChain(tmp_path, {"delivery_target": "ip_hardmacro"})
    chain.owner = create_native_flow("Classic", config, design_dir=str(tmp_path),
                                     pdk_root=os.environ["PDK_ROOT"])
    chain.owner.config = native_defaults(chain.owner.config)
    chain.config = chain.owner.config.to_raw_dict()
    chain.toolbox, chain.state = toolbox, initial
    table = json.loads((Path(engine.__file__).resolve().parents[1] / "flow/steps.json").read_text())
    tool = next(row["tool"] for row in table["steps"] if row["name"] == "synthesis")
    result = chain.execute(tmp_path / "synthesis", tool)
    assert all(row["ran"] and row["exit_code"] == 0 for row in result.native_steps), result
    header = chain.state[DesignFormat.JSON_HEADER]
    assert "chip" in json.loads(Path(header).read_text())["modules"]
    assert header != old_header
