import json
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace

import pytest

import flow_engine
import flow_engine_frontend as frontend
import flow_explore
from flow_config import create_native_flow


@pytest.mark.parametrize("kind", ["Classic", "Chip"])
def test_native_owner_compiles_downstream_knobs_before_running_tools(monkeypatch, kind):
    stock_var = SimpleNamespace(name="CLOCK_PERIOD")
    custom_var = SimpleNamespace(name="VIBEIC_PRR_RECOVER_POWER_PCT")

    class Meta(SimpleNamespace):
        def copy(self):
            return Meta(**vars(self))

    class Config(dict):
        def __init__(self, values, *, meta=None):
            super().__init__(values)
            self.meta = meta if meta is not None else Meta(flow=None)

    class StockFlow:
        config_vars = [stock_var]

        @classmethod
        def get_all_config_variables(cls):
            return list({var.name: var for var in cls.config_vars}.values())

        def __init__(self, config, **kwargs):
            names = {var.name for var in self.get_all_config_variables()}
            unknown = set(config) - names
            if unknown:
                raise ValueError(f"Unknown native configuration: {sorted(unknown)}")
            self.config = Config(config)

    configs = ModuleType("librelane.config")
    configs.Config = Config
    flows = ModuleType("librelane.flows")
    flows.Flow = SimpleNamespace(factory=SimpleNamespace(get=lambda name: StockFlow))
    sizing = ModuleType("librelane_plugins.librelane_plugin_vibeic.postroute_sizing")
    sizing.PostRouteSizing = SimpleNamespace(config_vars=[stock_var, custom_var])
    monkeypatch.setitem(sys.modules, configs.__name__, configs)
    monkeypatch.setitem(sys.modules, "librelane.flows", flows)
    monkeypatch.setitem(sys.modules, sizing.__name__, sizing)
    config = {"CLOCK_PERIOD": 10, "VIBEIC_PRR_RECOVER_POWER_PCT": 50}
    owner = create_native_flow(kind, config)
    assert owner.config == config
    assert [var.name for var in owner.get_all_config_variables()] == list(config)
    assert StockFlow.config_vars == [stock_var]
    with pytest.raises(ValueError, match="UNSUPPORTED_SETTING"):
        create_native_flow(kind, {**config, "UNSUPPORTED_SETTING": 1})


@pytest.mark.parametrize("arguments,expected", [([], 2), (["--ppa-level", "1"], 1), (["--ppa"], 3)])
def test_public_physical_run_selects_the_requested_exploration(tmp_path, monkeypatch, arguments, expected):
    docs = tmp_path / "input/docs"
    docs.mkdir(parents=True)
    (docs / "requirements.md").write_text("Build a synchronous counter hard macro IP.\n")
    calls = []
    monkeypatch.setattr(flow_engine, "run", lambda *a, **k: calls.append("single") or {"fail": 0, "not_measured": 0})

    def explore(project, **options):
        calls.append(options)
        return 0

    monkeypatch.setattr(flow_explore, "explore_public", explore)
    assert frontend.phase_main([str(tmp_path), "--route", "ip", *arguments]) == 0
    assert calls != ["single"]
    assert len(calls) == 1 and calls[0]["level"] == expected
    assert "--ppa-level" not in calls[0]["flow_args"]


def test_public_zero_level_runs_the_native_flow_once(tmp_path, monkeypatch):
    docs = tmp_path / "input/docs"
    docs.mkdir(parents=True)
    (docs / "requirements.md").write_text("Build a counter IP.\n")
    calls = []
    monkeypatch.setattr(flow_engine, "run", lambda *a, **k: calls.append(k) or {"fail": 0, "not_measured": 0})
    assert frontend.phase_main([str(tmp_path), "--route", "ip", "--ppa-level", "0"]) == 0
    assert len(calls) == 1
    assert json.loads((tmp_path / "reports/flow_engine.json").read_text())["ppa_level"] == 0


def test_adopted_public_trial_is_published_with_loadable_local_views(tmp_path, monkeypatch):
    project = tmp_path / "project"
    docs = project / "input/docs"
    docs.mkdir(parents=True)
    (docs / "requirements.md").write_text("Original requirements.\n")

    def explore(source, output, **options):
        trial = output / "reference"
        steps = trial / "steps/mapping"
        steps.mkdir(parents=True)
        view = steps / "unit.odb"
        view.write_text("native view")
        (steps / "state_out.json").write_text(json.dumps({"odb": str(view)}))
        reports = trial / "reports"
        reports.mkdir()
        (reports / "flow_engine.json").write_text(json.dumps({"wall_seconds": 1,
            "steps": [{"name": "mapping", "status": "PASS", "reports": [str(view)]}]}))
        (output / "results.json").write_text("{}")
        return {"selected": "reference", "selected_project": str(trial), "wall_seconds": 2,
                "variants": [{"project": str(trial), "cpu_hours": .01}]}

    monkeypatch.setattr(flow_explore, "explore", explore)
    assert flow_explore.explore_public(project, level=2, level_source="default") == 0
    state = json.loads((project / "steps/mapping/state_out.json").read_text())
    assert Path(state["odb"]).read_text() == "native view"
    assert state["odb"] == str(project / "steps/mapping/unit.odb")
    summary = json.loads((project / "reports/flow_engine.json").read_text())
    assert summary["ppa_level"] == 2 and summary["wall_seconds"] == 1
    assert summary["public_wall_seconds"] >= 0
    assert Path(summary["ppa"]["results"]).is_file()
    assert (docs / "requirements.md").read_text() == "Original requirements.\n"


CHILD_INPUT_PROBE = """from pathlib import Path
import hashlib
import json
import subprocess
import sys
from flow_macro_views import _child

project = Path(sys.argv[1])
config = project / sys.argv[2]
raw = json.loads(config.read_text())
name = raw['DESIGN_NAME']
class PreparedOnly:
    def run(self, argv, **kwargs):
        return subprocess.CompletedProcess(argv, 13)
child, report, code = _child(project, name, config, raw, 'sky130A', PreparedOnly(),
                             library='sky130_fd_sc_hd')
resolved = json.loads((child / 'work/flow/native_overrides.json').read_text())
hook = child / 'phase2/stage1/sim_professional' / name / 'expert_reference_tb.py'
result = {'scope': 'Input preparation only; child flow deliberately not executed',
          'native_cts_sink_clustering_size': resolved.get('CTS_SINK_CLUSTERING_SIZE'),
          'clock_period': resolved.get('CLOCK_PERIOD'),
          'max_fanout': resolved.get('MAX_FANOUT_CONSTRAINT'),
          'child_hook_sha256': hashlib.sha256(hook.read_bytes()).hexdigest() if hook.exists() else None,
          'child_cli_exit': code, 'child_rows': report.get('steps', [])}
(project / 'prepared-child-inputs.json').write_text(json.dumps(result, indent=2))
"""


def test_public_variant_passes_authored_inputs_to_native_child_preparation(tmp_path, monkeypatch):
    import hashlib

    source, output = tmp_path / "project", tmp_path / "trials"
    config = source / "input/child.json"
    config.parent.mkdir(parents=True)
    config.write_text(json.dumps({"DESIGN_NAME": "compute_tile", "VERILOG_FILES": ["dir::tile.v"],
        "CLOCK_PORT": "clk", "CLOCK_PERIOD": 25, "MAX_FANOUT_CONSTRAINT": 16}))
    (config.parent / "tile.v").write_text(
        "module compute_tile(input clk, input a, output z); assign z=a; endmodule\n")
    canonical = source / "work/flow/children/compute_tile"
    authored = canonical / "work/flow/native_overrides.json"
    authored.parent.mkdir(parents=True)
    authored.write_text(json.dumps({"CTS_SINK_CLUSTERING_SIZE": 6}))
    hook = canonical / "phase2/stage1/sim_professional/compute_tile/expert_reference_tb.py"
    hook.parent.mkdir(parents=True)
    hook.write_text("def expected(value): return value + 1\n")
    stale = canonical / "run_old/steps/native/state_out.json"
    stale.parent.mkdir(parents=True)
    stale.write_text("stale State")
    entry = tmp_path / "prepare_child.py"
    entry.write_text(CHILD_INPUT_PROBE)
    monkeypatch.setattr(flow_explore, "ENTRY", entry)
    output.mkdir()
    row = flow_explore.run_variant(source, output, ("reference", {}), 1, ["input/child.json"])
    assert row["exit_code"] == 0, (output / "reference.log").read_text()
    prepared = json.loads((output / "reference/prepared-child-inputs.json").read_text())
    assert prepared["native_cts_sink_clustering_size"] == 6
    assert prepared["clock_period"] == 25 and prepared["max_fanout"] == 16
    assert prepared["child_hook_sha256"] == hashlib.sha256(hook.read_bytes()).hexdigest()
    assert prepared["child_cli_exit"] == 13 and prepared["child_rows"] == []
    assert not row["all_pass"] and row["rows"] == []
    assert not (output / "reference" / stale.relative_to(source)).exists()


@pytest.mark.parametrize('chip,declared,native_exit,kind,expected', [
    (True, False, 0, 'librelane', 'NOT_MEASURED'),
    (True, False, 0, 'native_report', 'NOT_MEASURED'),
    (True, True, 0, 'librelane', 'PASS'),
    (False, False, 0, 'librelane', 'PASS'),
    (True, False, 1, 'librelane', 'FAIL'),
])
def test_pad_input_timing_requires_documented_external_edge(tmp_path, chip, declared,
                                                           native_exit, kind, expected):
    import flow_engine as engine
    project = tmp_path / 'project'
    folder = project / 'steps/post_route_timing_repair'
    folder.mkdir(parents=True)
    if declared:
        docs = project / 'input/docs'
        docs.mkdir(parents=True)
        (docs / 'L9_constraints.md').write_text('| set_input_transition | 0.23 |\n')
    native = engine.ToolResult(ran=True, exit_code=native_exit,
        metrics={'timing__setup_r2r__ws': 2.0},
        native_steps=[{'name': 'OpenROAD.STAPostPNR', 'ran': True,
                       'exit_code': native_exit, 'status': 'PASS' if not native_exit else 'FAIL'}])
    row = {'name': 'post_route_timing_repair', 'title': 'Post-route timing repair', 'checks': []}
    result = engine.finish_step(project, row, {'kind': kind, 'from': 'post_route_timing_repair'}, native, {}, {'ic': chip},
                                elapsed=0, previous={'status': 'PASS'})
    assert result['status'] == expected
    assert result['native_metrics']['timing__setup_r2r__ws'] == 2.0
    pad = [x for x in result['observations'] if x.get('metric') == 'pad_input_timing']
    if chip and not declared:
        assert pad[0]['status'] == 'NOT_MEASURED'
        assert 'no external edge declared' in pad[0]['reason']
    else:
        assert pad == []
