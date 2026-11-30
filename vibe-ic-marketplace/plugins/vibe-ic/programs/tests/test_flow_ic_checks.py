import json
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("librelane")

from librelane.state import DesignFormat
import flow_ic_checks as checks


def timing_state(tmp_path):
    return {DesignFormat.SDF: {"slow": str(tmp_path / "sta/sdf/design.sdf")},
            DesignFormat.SPEF: {"slow": ["design.spef"]},
            DesignFormat.NETLIST: "design.v", DesignFormat.SDC: "constraints.sdc"}


@pytest.mark.parametrize("result, expected", [
    ({"verdict": "PASS", "paths": [{"verdict": "PASS"}]}, 0),
    ({"verdict": "FAIL", "paths": [{"verdict": "MISMATCH"}, {"verdict": "NOT_MEASURED"}]}, 1),
    ({"verdict": "NOT_MEASURED", "paths": []}, None),
])
def test_spice_native_failures_and_missing_measurements_remain_distinct(tmp_path, monkeypatch, result, expected):
    import path_spice_tool
    calls = []
    monkeypatch.setattr(path_spice_tool, "run_case_correlation",
                        lambda *args, **kwargs: calls.append((args, kwargs)) or result)
    step = SimpleNamespace(step_dir=str(tmp_path), config={"DESIGN_DIR": str(tmp_path),
                           "PDK_ROOT": str(tmp_path), "PDK": "technology"})
    metrics = checks.SpiceCorrelation.run(step, timing_state(tmp_path))[1]
    assert metrics.get("spice_correlation_errors") == expected
    assert metrics["spice_correlation_paths_sampled"] == len(result["paths"])
    assert calls[0][1] == {"sta_step_dir": tmp_path / "sta"}
    assert json.loads((tmp_path / "spice_correlation.json").read_text()) == result


def test_spice_missing_native_context_is_not_a_pass(tmp_path, monkeypatch):
    import path_spice_tool
    from librelane_contract import Refusal
    def unavailable(*args, **kwargs):
        raise Refusal("MISSING_SPEF", "No extracted corner")
    monkeypatch.setattr(path_spice_tool, "run_case_correlation", unavailable)
    step = SimpleNamespace(step_dir=str(tmp_path), config={"DESIGN_DIR": str(tmp_path),
                           "PDK_ROOT": str(tmp_path), "PDK": "technology"})
    with pytest.raises(checks.StepException, match="NOT_MEASURED: MISSING_SPEF"):
        checks.SpiceCorrelation.run(step, timing_state(tmp_path))


@pytest.mark.parametrize("result", [{"sta_rc": 1},
    {"paths": [{"sim_rc": 1}]}, {"paths": [{"simulator_execution": {"rc": 1}}]}])
def test_spice_native_process_failure_is_not_missing_data(tmp_path, monkeypatch, result):
    import path_spice_tool
    monkeypatch.setattr(path_spice_tool, "run_case_correlation", lambda *args, **kwargs: result)
    step = SimpleNamespace(step_dir=str(tmp_path), config={"DESIGN_DIR": str(tmp_path),
                           "PDK_ROOT": str(tmp_path), "PDK": "technology"})
    with pytest.raises(checks.StepError, match="correlation tool failed"):
        checks.SpiceCorrelation.run(step, timing_state(tmp_path))


def test_spice_case_keeps_native_sta_exit_status(tmp_path, monkeypatch):
    import path_spice_tool as tool
    monkeypatch.setattr(tool, "native_sta_folder", lambda *args: tmp_path)
    monkeypatch.setattr(tool, "setup_slack_by_corner", lambda *args: {"slow": 0.1})
    monkeypatch.setattr(tool, "prepare_arm", lambda *args, **kwargs: {"sta_rc": 2})
    monkeypatch.setattr(tool, "simulate_arm", lambda *args, **kwargs: {"paths": []})
    result = tool.run_case_correlation(tmp_path, "", tmp_path, "technology", sta_step_dir=tmp_path)
    assert result["sta_rc"] == 2


def test_spice_case_simulates_every_analysed_corner_and_names_its_sample(tmp_path, monkeypatch):
    import path_spice_tool as tool
    prepared = []
    monkeypatch.setattr(tool, "native_sta_folder", lambda *args: tmp_path)
    monkeypatch.setattr(tool, "setup_slack_by_corner", lambda *args: {"slow": -0.2, "fast": 1.0, "typical": 0.4})
    monkeypatch.setattr(tool, "prepare_arm", lambda project, image, state, corner, **kwargs:
                        prepared.append((corner, kwargs["paths"], kwargs["out_dir"].name)) or {"sta_rc": 0})
    monkeypatch.setattr(tool, "simulate_arm", lambda *args, **kwargs:
                        {"paths": [{"status": "MEASURED", "verdict": "CORRELATED"}] * 3})
    result = tool.run_case_correlation(tmp_path, "", tmp_path, "technology", sta_step_dir=tmp_path)
    assert prepared == [("fast", 3, "fast"), ("slow", 3, "slow"), ("typical", 3, "typical")]
    assert result["corners"] == ["fast", "slow", "typical"] and result["verdict"] == "PASS"
    assert [row["corner"] for row in result["paths"]] == ["fast"] * 3 + ["slow"] * 3 + ["typical"] * 3
    assert result["scope"].startswith("sample: the 3 worst register-to-register setup paths at each of 3")




@pytest.mark.parametrize("total, complete, expected", [(0, True, 0), (3, True, 3),
                                                        (0, False, None), (3, False, 3)])
def test_cvc_uses_native_report_not_process_success(tmp_path, monkeypatch, total, complete, expected):
    from flow_native_adapters import Commands
    from programs.tests.test_cvc_declared_max_supply import write_native_outputs
    recipe = tmp_path / "technology/libs.tech/librelane/cvc"
    recipe.mkdir(parents=True)
    for name in ("models", "cdl.awk", "power.awk"):
        (recipe / name).write_text("native recipe")
    (recipe / "cvcrc").write_text("CVC_MODEL_FILE = $CVC_SCRIPTS_DIR/models\n"
                                  "CVC_NETLIST = $signoff_tmpfiles/$DESIGN_NAME.cdl\n"
                                  "CVC_POWER_FILE = $signoff_tmpfiles/$CVC_TOP.power\n"
                                  "CVC_REPORT_FILE = $signoff_reports/$CVC_TOP.rpt\n"
                                  "CVC_TOP = $DESIGN_NAME\nCVC_SOI = 'false'\n")
    cdl = tmp_path / "technology/libs.ref/cells/cdl/cells.cdl"
    cdl.parent.mkdir(parents=True)
    cdl.write_text("native cells")
    source = tmp_path / "actual.spice"
    source.write_text(".subckt design supply ground\n.ends\n")
    report = f"CVC: 2(2) instances, 4(4) nets, 2(2) devices.\nCVC: Total: {total}\n"
    if complete:
        report += "CVC: End: now\n"
    calls = []
    def run(self, argv):
        calls.append(list(map(str, argv)))
        if argv[0] == "cvc_rv":
            output = tmp_path / "report.rpt"
            if complete:
                stdout = write_native_outputs(argv[1].read_text(), output, report)
            else:
                output.write_text(report)
                stdout = report
            return SimpleNamespace(returncode=0, stdout=stdout)
        stdout = ("supply power 1.8\nground power 0\n" if argv[0] == "awk" and argv[-1] == "actual.v"
                  else "native converted input")
        return SimpleNamespace(returncode=0, stdout=stdout)
    monkeypatch.setattr(Commands, "run", run)
    step = SimpleNamespace(step_dir=str(tmp_path), config={"PDK_ROOT": str(tmp_path),
        "PDK": "technology", "STD_CELL_LIBRARY": "cells", "VDD_NETS": ["supply"],
        "GND_NETS": ["ground"], "DESIGN_NAME": "design"})
    metrics = checks.ElectricalRules.run(step, {DesignFormat.SPICE: str(source),
                                               DesignFormat.NETLIST: "actual.v"})[1]
    assert metrics.get("cvc_electrical_errors") == expected
    assert calls[0][-1] == str(source)
    assert calls[1][-1] == "actual.v"
    assert calls[2][0] == "cvc_rv"
    assert "$signoff_" not in (tmp_path / "cvcrc").read_text()



def test_cvc_preserves_stdout_findings_and_runs_the_maximum_with_duplicate_ground(tmp_path, monkeypatch):
    from flow_native_adapters import Commands
    import signoff_inputs

    recipe = tmp_path / "technology/libs.tech/librelane/cvc"
    recipe.mkdir(parents=True)
    for name in ("models", "cdl.awk", "power.awk"):
        (recipe / name).write_text("native recipe")
    (recipe / "cvcrc").write_text("$CVC_SCRIPTS_DIR/models\n$signoff_tmpfiles/$DESIGN_NAME.cdl\n"
                                  "$signoff_tmpfiles/$CVC_TOP.power\n$signoff_reports/$CVC_TOP.rpt")
    cdl = tmp_path / "technology/libs.ref/cells/cdl/cells.cdl"
    cdl.parent.mkdir(parents=True)
    cdl.write_text("native cells")
    source = tmp_path / "actual.spice"
    source.write_text(".subckt design supply ground\n.ends\n")
    monkeypatch.setattr(signoff_inputs, "declared_supply_maxima",
                        lambda project, rails: ({"supply": 1.95}, {}))
    invocations = []

    def run(self, argv):
        if argv[0] != "cvc_rv":
            return SimpleNamespace(returncode=0, stdout="supply power 1.8\nground power 0\n")
        invocations.append(argv[1].name)
        if argv[1].name != "cvcrc":
            return SimpleNamespace(returncode=0, stdout="CVC: Overvoltage-VGS: 530971\n")
        (tmp_path / "report.rpt").write_text(
            "CVC: 2(2) instances, 4(4) nets, 2(2) devices.\nCVC: Total: 0\nCVC: End: now\n")
        return SimpleNamespace(returncode=0, stdout="CVC: Total: 13\n")

    monkeypatch.setattr(Commands, "run", run)
    step = SimpleNamespace(step_dir=str(tmp_path), config={"PDK_ROOT": str(tmp_path),
        "PDK": "technology", "STD_CELL_LIBRARY": "cells", "VDD_NETS": ["supply"],
        "GND_NETS": ["ground", "ground"], "DESIGN_NAME": "design"})
    metrics = checks.ElectricalRules.run(step, {DesignFormat.SPICE: str(source),
                                               DesignFormat.NETLIST: "actual.v"})[1]
    assert invocations == ["cvcrc", "cvcrc.declared_max"]
    assert (tmp_path / "top.power").read_text().count("ground power 0") == 2
    assert metrics["cvc_electrical_errors"] == 13
    assert metrics["cvc_overvoltage_errors_at_declared_max_supply"] == 530971


def test_ic_profile_keeps_published_engineering_tools_and_original_limits(tmp_path):
    from flow_engine import choose_tool, design_features, predicate
    from flow_engine import TABLE, read_json
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L1.json").write_text(json.dumps({"post_layout_spice_required": True}))
    table = read_json(TABLE)
    ic = design_features(tmp_path, {"delivery_target": "shippable_gds"}, table)
    ip = design_features(tmp_path, {"delivery_target": "ip_hardmacro"}, table)
    for feature in ("requires_si", "requires_spice", "requires_perc"):
        assert ic[feature] is True
        assert ip[feature] is (feature in {"requires_si", "requires_spice"})
    expected = {
        "post_layout_spice_correlation": ({"spice_setup_violations": ("==", 0)}, "VibeIC.SpiceCorrelation"),
        "candidate_reliability_and_esd": ({"cvc_electrical_errors": ("==", 0)}, "VibeIC.ElectricalRules"),
        "final_perc_esd_and_latch_up": ({"cvc_electrical_errors": ("==", 0)}, "VibeIC.ElectricalRules"),
    }
    for name, (limits, tool) in expected.items():
        row = next(row for row in table["steps"] if row["name"] == name)
        assert predicate(row["when"], ic)
        assert tool in choose_tool(row["tool"], ic)["steps"]
        active = {check["metric"]: (check["operator"], check["limit"]) for check in row["checks"]
                  if predicate(check.get("when", "always"), ic)}
        assert limits.items() <= active.items()
        if name == "final_perc_esd_and_latch_up":
            assert active["final_perc_latchup_errors"] == ("==", 0)


@pytest.mark.parametrize('delay,missing,verdict,violations', [
    (5.0, True, 'NOT_MEASURED', None),
    (30.0, True, 'FAIL', 1),
    (5.0, False, 'PASS', 0),
])
def test_step76_keeps_empty_native_corner_unmeasured(
        tmp_path, monkeypatch, delay, missing, verdict, violations):
    import path_spice_tool as tool
    monkeypatch.setattr(tool, 'native_sta_folder', lambda *a: tmp_path)
    monkeypatch.setattr(tool, 'setup_slack_by_corner', lambda *a: {'fast': 1., 'slow': .5})
    monkeypatch.setattr(tool, 'declared_setup_period', lambda *a: 25.9)
    monkeypatch.setattr(tool, 'prepare_arm', lambda *a, **kw: {'sta_rc': 0, 'corner': a[3]})

    def simulate(arm, **kwargs):
        if missing and arm['corner'] == 'slow':
            return {'paths': []}
        return {'paths': [{'path': 1, 'status': 'MEASURED', 'spice_ns': delay, 'sim_rc': 0}]}

    monkeypatch.setattr(tool, 'simulate_arm', simulate)
    step = SimpleNamespace(step_dir=str(tmp_path), config={'DESIGN_DIR': str(tmp_path),
                           'PDK_ROOT': str(tmp_path), 'PDK': 'technology'})
    _, metrics = checks.SpiceCorrelation.run(step, timing_state(tmp_path))
    report = json.loads((tmp_path / 'spice_correlation.json').read_text())
    assert report['verdict'] == verdict
    if missing and verdict != 'FAIL':
        assert report['corners_without_paths'] == ['slow']
    assert metrics.get('spice_setup_violations') == violations
    assert metrics['spice_correlation_paths_sampled'] == (1 if missing else 2)


STEP76_PATH = """Startpoint: r1 (rising edge-triggered flip-flop clocked by c)
Endpoint: r2 (rising edge-triggered flip-flop clocked by c)
Path Group: c
Path Type: max

     Cap     Slew    Delay     Time   Description
          0.000000 0.000000 0.000000 ^ r1/CLK (dff)
0.001000  0.100000 0.300000 0.300000 ^ r1/Q (dff)
          0.100000 0.000000 0.300000 ^ u1/A (inv)
0.001000  0.100000 0.200000 0.500000 v u1/Y (inv)
          0.100000 0.000000 0.500000 v r2/D (dff)
                            0.500000   data arrival time

"""


@pytest.mark.parametrize('case,blocks,decks,verdict,violations', [
    ('complete', 3, 3, 'PASS', 0),
    ('one_path', 1, 1, 'PASS', 0),
    ('orphan_deck', 2, 3, 'NOT_MEASURED', None),
    ('native_alias', 3, 3, 'PASS', 0),
    ('lost_corner', 3, 3, None, None),
])
def test_step76_samples_every_native_path_and_scene(
        tmp_path, monkeypatch, case, blocks, decks, verdict, violations):
    import subprocess
    import sys
    import path_spice_tool as tool
    from test_step76_native_sta_folder import native_project
    project, folder, lib = native_project(tmp_path)
    config = json.loads((folder / 'config.json').read_text())
    corners = ['nom_typ', 'slow_scene'] + (['slow_alias'] if case == 'native_alias' else [])
    config.update(STA_CORNERS=corners, DESIGN_NAME='neutral', VDD_PIN='VDD', GND_PIN='VSS',
                  LIB={'nom_*': ['/pdk/neutral/neutral.lib'], 'slow_*': ['/pdk/neutral/slow.lib']})
    (folder / 'config.json').write_text(json.dumps(config))
    if case == 'lost_corner':
        (folder / 'slow_scene/sta.log').unlink()
        state = json.loads((folder / 'state_out.json').read_text())
        del state['metrics']['timing__setup__ws__corner:slow_scene']
        (folder / 'state_out.json').write_text(json.dumps(state))
    library = SimpleNamespace(args=['typ'], children=[SimpleNamespace(id='operating_conditions', args=['typ'])])
    monkeypatch.setitem(sys.modules, 'libparse', SimpleNamespace(LibertyParser=lambda _: SimpleNamespace(ast=library)))

    def sta(image, project, mounts, argv, cwd):
        count = (blocks, decks) if cwd.name == 'slow_scene' else (3, 3)
        (cwd / 'path_1.rpt').write_text(STEP76_PATH * count[0])
        for n in range(1, count[1] + 1):
            (cwd / f'path_1.sp_{n}.sp').write_text('* native deck\n')
        return subprocess.CompletedProcess(argv, 0, '', '')

    def simulate(*args, **kwargs):
        process = subprocess.CompletedProcess([], 0, '', '')
        process._vibeic_transient_complete = True
        return process

    for name, value in [('_docker', sta), ('_simulate', simulate),
                        ('cell_view', lambda *a, **k: {'sources': []}),
                        ('fold_subckts', lambda *a, **k: {'path': str(lib)}),
                        ('supply_voltages', lambda *a: {}),
                        ('model_file', lambda *a, **k: {'path': str(lib)}),
                        ('_copy_ngspice_startup', lambda *a: None),
                        ('transient_step_s', lambda *a: (1e-11, 1e-11)),
                        ('path_stages', lambda *a: []),
                        ('measure', lambda *a: {'status': 'MEASURED', 'spice_ns': 3.0})]:
        monkeypatch.setattr(tool, name, value)
    monkeypatch.setattr(tool._scc, 'is_sequential_cell', lambda *a: False)
    monkeypatch.setattr(tool._scc, 'correlation_conditions', lambda *a: {})
    step = SimpleNamespace(step_dir=str(tmp_path), config={'DESIGN_DIR': str(project),
                           'PDK_ROOT': str(project / 'fixture_pdk'), 'PDK': 'neutral'})
    state = {DesignFormat.SDF: str(folder / 'nom_typ/design.sdf')}
    if case == 'lost_corner':
        with pytest.raises(checks.StepException, match='NOT_MEASURED: LL_CORNER_NOT_ANALYSED: slow_scene'):
            checks.SpiceCorrelation.run(step, state)
        return
    _, metrics = checks.SpiceCorrelation.run(step, state)
    report = json.loads((tmp_path / 'spice_correlation.json').read_text())
    assert report['verdict'] == verdict
    assert report['corners'] == ['nom_typ', 'slow_scene']
    assert metrics.get('spice_setup_violations') == violations
    slow = [row['status'] for row in report['paths'] if row['corner'] == 'slow_scene']
    assert slow == ['MEASURED'] * blocks + ['NOT_MEASURED'] * (decks - blocks)
