import hashlib
import json
from copy import deepcopy
from pathlib import Path
import sys
import subprocess
import types
from decimal import Decimal

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import flow_engine as engine
from _signoff_declared import declare_signoff_inputs


@pytest.mark.parametrize("ran,native_status,code,expected", [
    (True, "PASS", 0, "PASS"),
    (True, "FAIL", 1, "FAIL"),
    (True, "FAIL", 0, "FAIL"),
    (True, "NOT_MEASURED", None, "NOT_MEASURED"),
    (False, "NOT_MEASURED", None, "NOT_MEASURED"),
])
def test_analog_rc_spice_extraction_uses_native_producer_verdict(
        tmp_path, ran, native_status, code, expected):
    row = next(item for item in engine.read_json(engine.TABLE)["steps"]
               if item["name"] == "analog_parasitic_extraction")
    tool = engine.ToolResult(ran, code, native_steps=[{
        "name": "A13.block", "ran": ran, "status": native_status,
        "exit_code": code}])
    measured = engine.measure(row["checks"], {}, {}, {"analog_physical": True}, tmp_path)
    assert engine.evaluate(tool, measured) == expected


@pytest.mark.parametrize("bad_count", [None, "", float("nan"), False, -1, 0.5])
def test_antenna_invalid_counts_do_not_clear_the_original_checks(bad_count):
    row = next(item for item in engine.read_json(engine.TABLE)["steps"] if item["name"] == "antenna_checks")
    checks = row["checks"]
    zero = {check["metric"]: 0 for check in checks}
    checked = {"antenna__ratio__compared__count": 13}
    features = {"physical": True, "analog_physical": True, "digital_physical": False}
    tool = engine.ToolResult(ran=True, exit_code=0)
    assert engine.evaluate(tool, engine.measure(checks, {**zero, **checked}, {}, features)) == "PASS"
    for metric in zero:
        counts = {**zero, metric: bad_count, **checked}
        if bad_count is None:
            del counts[metric]
        assert engine.evaluate(tool, engine.measure(checks, counts, {}, features)) == "NOT_MEASURED"
        for other in zero.keys() - {metric}:
            measured = engine.measure(checks, {**counts, other: 1}, {}, features)
            assert engine.evaluate(tool, measured) == "FAIL"


@pytest.mark.parametrize("checked", [None, 0, -3, 2.5, float("nan"), float("inf"), True, "13", Decimal("NaN")])
def test_antenna_zero_without_a_checked_population_is_not_measured(checked):
    row = next(item for item in engine.read_json(engine.TABLE)["steps"] if item["name"] == "antenna_checks")
    features = {"physical": True, "analog_physical": False, "digital_physical": True}
    tool = engine.ToolResult(ran=True, exit_code=0)
    zero = {"antenna__violating__nets": 0, "antenna__violating__pins": 0}
    population = {} if checked is None else {"antenna__ratio__compared__count": checked}
    measured = engine.measure(row["checks"], {**zero, **population}, {}, features)
    assert engine.evaluate(tool, measured) == "NOT_MEASURED"
    assert all("no checked population" in item["missing"] for item in measured)
    # A violation the same run reported is never hidden by a missing population.
    failed = engine.measure(row["checks"], {**zero, "antenna__violating__pins": 2, **population}, {}, features)
    assert engine.evaluate(tool, failed) == "FAIL"


@pytest.mark.parametrize("checked", [1, 13, 13.0, Decimal("13")])
def test_antenna_zero_on_a_checked_population_passes(checked):
    row = next(item for item in engine.read_json(engine.TABLE)["steps"] if item["name"] == "antenna_checks")
    features = {"physical": True, "analog_physical": False, "digital_physical": True}
    metrics = {"antenna__violating__nets": 0, "antenna__violating__pins": 0,
               "antenna__ratio__compared__count": checked}
    measured = engine.measure(row["checks"], metrics, {}, features)
    assert engine.evaluate(engine.ToolResult(ran=True, exit_code=0), measured) == "PASS"


@pytest.fixture
def physical_step_table():
    return engine.read_json(engine.TABLE)


def command_row(name, value=0, code=0, inputs=()):
    script = ("import json,pathlib,sys; "
              f"pathlib.Path(sys.argv[1]).write_text(json.dumps({{'errors': {value}}})); "
              f"sys.exit({code})")
    return {"name": name, "title": name, "when": "always", "legacy_id": {},
            "tool": {"kind": "command", "command": [sys.executable, "-c", script,
                                                       "{step}/metrics.json"], "inputs": list(inputs)},
            "checks": [{"metric": "errors", "operator": "<=", "limit": 0,
                        "source": {"file": "test tool limit", "line": 1}}]}


def execute(project, rows, **kwargs):
    route = {"entry_step": rows[0]["name"], "verify_through": rows[-1]["name"],
             "delivery_target": "rtl", "input_contract": "original"}
    return engine.run(project, table={"steps": rows}, route=route, **kwargs)


@pytest.mark.parametrize("code,value,inputs,status", [
    (3, 0, (), "FAIL"), (0, 2, (), "FAIL"),
    (0, 0, ("absent.v",), "NOT_MEASURED"), (0, 0, (), "PASS"),
])
def test_tool_result_against_original_limit(tmp_path, code, value, inputs, status):
    report = execute(tmp_path, [command_row("measure", value, code, inputs)])
    actual = json.loads((tmp_path / "steps/measure/result.json").read_text())
    assert actual["status"] == status
    assert report["steps"][0]["status"] == status
    assert actual["metrics"][0]["limit"] == 0


def test_failed_step_does_not_block_independent_tool(tmp_path):
    report = execute(tmp_path, [command_row("bad", 2), command_row("good")])
    assert [row["status"] for row in report["steps"]] == ["FAIL", "PASS"]


@pytest.mark.parametrize("author_status", ["FAIL", "NOT_MEASURED", "PASS"])
def test_unfinished_rtl_authoring_stops_before_native_preparation(tmp_path, monkeypatch, capsys, author_status):
    from flow_engine_frontend import OwnerSession

    detail = "Invoke `spec-to-rtl` to write phase2/stage1/rtl before continuing."
    native = {"name": "rtl_output", "ran": author_status != "NOT_MEASURED",
              "status": author_status, "exit_code": {"FAIL": 1, "PASS": 0}.get(author_status)}
    monkeypatch.setattr(OwnerSession, "result", lambda *args, **kwargs: {
        "ran": True, "exit_code": None, "detail": detail, "native_steps": [native]})
    preparation = []

    def prepare(self, directory, tool):
        preparation.extend(tool["steps"])
        return engine.ToolResult(True, 0)

    monkeypatch.setattr(engine.NativeChain, "execute", prepare)
    author = {"name": "rtl_authoring", "title": "RTL authoring", "when": "always",
              "legacy_id": {}, "checks": [],
              "tool": {"kind": "adapter", "function": "step_rtl_gen"}}
    downstream = {"name": "native_preflight", "title": "Native preflight", "when": "always",
                  "legacy_id": {}, "checks": [],
                  "tool": {"kind": "librelane", "steps": ["Yosys.JsonHeader"]}}
    route = {"entry_step": "rtl_authoring", "verify_through": "native_preflight",
             "delivery_target": "ip_hardmacro", "input_contract": "structured"}
    result = engine.run(tmp_path, table={"steps": [author, downstream]}, route=route)

    assert preparation == (["Yosys.JsonHeader"] if author_status == "PASS" else [])
    assert [row["status"] for row in result["steps"]] == (
        ["PASS", "PASS"] if author_status == "PASS" else [author_status])
    if author_status != "PASS":
        assert detail in capsys.readouterr().out


@pytest.mark.parametrize("known_fails,expected,upstream", [
    (None, ["FAIL"], []),
    ({"native_preflight": {"ticket": "#7", "reason_code": "PREEXISTING"}}, ["FAIL"], []),
    ({"rtl_authoring": {"ticket": "#7", "reason_code": "PREEXISTING"}},
     ["FAIL", "NOT_MEASURED", "FAIL", "NOT_MEASURED"], ["rtl_authoring"]),
])
def test_registered_author_failure_runs_later_diagnostics(tmp_path, monkeypatch, known_fails, expected, upstream):
    from flow_engine_frontend import OwnerSession

    monkeypatch.setattr(OwnerSession, "result", lambda *args, **kwargs: {
        "ran": True, "exit_code": 0, "metrics": {"errors": 2}})
    author = command_row("rtl_authoring")
    author["tool"] = {"kind": "adapter", "function": "step_rtl_gen"}
    release = command_row("design_release")
    release["tool"] = {"kind": "adapter", "adapter": "design_release", "destination": "release"}
    follow = command_row("native_preflight")
    bad = command_row("native_check", value=2)
    report = execute(tmp_path, [author, follow, bad, release], known_fails=known_fails)
    assert [row["status"] for row in report["steps"]] == expected
    assert not (tmp_path / "release").exists()
    assert report["pass"] == 0
    if upstream:
        assert report["evidence_class"] == "diagnostic"
        diagnostic = Path(report["diagnostic_project"])
        assert diagnostic.parent == tmp_path.parent / ".flow-diagnostics"
        assert (diagnostic / "reports/flow_engine.json").is_file()
        assert not (tmp_path / "reports/flow_engine.json").exists()
        assert not (tmp_path / "steps").exists()
        with pytest.raises(ValueError, match="outside the diagnostic run"):
            execute(diagnostic, [author, follow, bad, release])
        a, b, c, d = report["steps"]
        assert a["known_fail"] == {"step": "rtl_authoring", **known_fails["rtl_authoring"]}
        assert a["upstream_known_fails"] == []
        for row in (b, c, d):
            assert row["upstream_known_fails"] == [a["known_fail"]]
            assert row["evidence_class"] == "diagnostic"
            assert "gate_evidence" not in row
        assert b["native_result"]["status"] == "PASS"
        assert c["metrics"][0]["limit"] == 0


@pytest.mark.parametrize("flag,value,key,expected", [
    ("--project", "design", "project", Path("design")),
    ("--from", "first", "from_name", "first"),
    ("--to", "last", "to_name", "last"),
    ("--pdk", "auto", "pdk", "auto"),
    ("--keep-temp", None, "keep_temp", True),
    ("--help", None, "help", None),
    ("-h", None, "help", None),
])
def test_run_preserves_main_option_prefixes(monkeypatch, capsys, flag, value, key, expected):
    # On main, --p is ambiguous between --project and --pdk.
    shortest = 4 if flag in {"--project", "--pdk"} else 3 if flag.startswith("--") else 2

    def run(project, **options):
        observed.update(project=project, **options)
        return {"pass": 1}

    monkeypatch.setattr(engine, "run", run)
    for length in range(shortest, len(flag) + 1):
        observed = {}
        argv = ["flow_engine.py", "run"]
        if key != "project":
            argv += ["--project", "design"]
        argv.append(flag[:length])
        if value is not None:
            argv.append(value)
        monkeypatch.setattr(sys, "argv", argv)
        if key == "help":
            with pytest.raises(SystemExit) as exc:
                engine.main()
            assert exc.value.code == 0
            assert capsys.readouterr().out.startswith("usage:")
        else:
            assert engine.main() == 0
            assert observed[key] == expected


def test_diagnostic_project_stages_only_authored_professional_reference(tmp_path):
    from professional_tb_gen import reference_model_identity

    project = tmp_path / "formal"
    model = Path("phase2/stage1/sim_professional/top/expert_reference_tb.py")
    source = project / model
    source.parent.mkdir(parents=True)
    source.write_text('import cocotb\n'
                      '@cocotb.test()\n'
                      'async def check(dut):\n'
                      '    assert int(dut.data.value) == 0\n'
                      '    print("PROFESSIONAL_TB PASS")\n')
    prior_outputs = [
        model.with_name("tb_top.py"), model.with_name("Makefile"),
        model.with_name("verification_plan.json"), model.with_name("results.xml"),
        model.parent / "sim_build/sim.vvp", Path("steps/rtl_authoring/state_out.json"),
        Path("steps/rtl_authoring/result.json"), Path("reports/flow_engine.json"), Path("release/top.gds"),
    ]
    for relative in prior_outputs:
        output = project / relative
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text("prior run output")

    diagnostic = engine.diagnostic_project(project)

    assert (diagnostic / model).read_bytes() == source.read_bytes()
    identity = reference_model_identity(source.parent)
    assert identity is not None
    assert reference_model_identity((diagnostic / model).parent) == identity
    assert all(not (diagnostic / relative).exists() for relative in prior_outputs)
    assert all((project / relative).read_text() == "prior run output" for relative in prior_outputs)


def test_diagnostic_run_preserves_formal_result_and_cannot_be_resumed(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBEIC_TMP", str(tmp_path / "scratch"))
    project = tmp_path / "formal"
    rows = [command_row("measure"), command_row("finish")]
    formal = execute(project, rows)
    formal_path = project / "reports/flow_engine.json"
    original = formal_path.read_bytes()
    registry = {"measure": {"ticket": "#7", "reason_code": "PREEXISTING"}}

    diagnostic = execute(project, rows, known_fails=registry)
    work = Path(diagnostic["diagnostic_project"])
    assert work.parent == tmp_path / ".flow-diagnostics"
    assert formal_path.read_bytes() == original
    (work / "reports/flow_engine.json").unlink()

    with pytest.raises(ValueError, match="outside the diagnostic run"):
        execute(work, rows, from_name="finish")
    resumed = execute(project, rows, from_name="finish")
    assert formal["pass"] == 2
    assert resumed["pass"] == 1


@pytest.mark.parametrize("exit_code,metrics", [(-11, {}), (0, {}), (1, {"errors": 0})])
def test_registered_author_error_without_measured_failure_stops(tmp_path, monkeypatch, exit_code, metrics):
    from flow_engine_frontend import OwnerSession

    monkeypatch.setattr(OwnerSession, "result", lambda *args, **kwargs: {
        "ran": True, "exit_code": exit_code, "metrics": metrics})
    author = command_row("rtl_authoring")
    author["tool"] = {"kind": "adapter", "function": "step_rtl_gen"}
    registry = {"rtl_authoring": {"ticket": "#7", "reason_code": "PREEXISTING"}}

    result = execute(tmp_path, [author, command_row("later")], known_fails=registry)
    assert [row["name"] for row in result["steps"]] == ["rtl_authoring"]
    assert result["known_fail_attempts"] == {}


@pytest.mark.parametrize("damage", ["missing", "damaged", "stale", "zero", "short"])
def test_diagnostic_reader_never_counts_passing_rows(tmp_path, damage):
    from flow_engine_frontend import native_diagnostics
    from types import SimpleNamespace

    names = ["structural_rtl_preflight", "rtl_validation_and_lint"]
    rows = [{"name": name, "status": "PASS", "evidence_class": "diagnostic",
             "tool_ran": True, "metrics": []} for name in names]
    if damage == "missing":
        del rows[0]["evidence_class"]
    elif damage == "damaged":
        rows[0]["evidence_class"] = {"truncated": True}
    elif damage == "stale":
        stale = {**rows[0], "status": "PASS"}
        del stale["evidence_class"]
        engine.write_json(tmp_path / "steps" / names[0] / "result.json", stale)
        rows[0] = stale
    elif damage == "zero":
        rows.clear()
    else:
        rows.pop()
    table = engine.read_json(engine.TABLE)
    route = {"entry_step": names[0], "verify_through": names[-1],
             "delivery_target": "rtl", "input_contract": "original"}
    report = {"evidence_class": "diagnostic", "steps": rows, "pass": len(rows),
              "selected_names": names, "selected": len(names), "run": len(rows),
              "features": engine.design_features(tmp_path, route, table)}
    engine.write_json(tmp_path / "reports/flow_engine.json", report)
    diagnostics = native_diagnostics(SimpleNamespace(rc=0), ["--project", str(tmp_path)],
                                     tmp_path, parser=engine.RUN_PARSER)
    assert diagnostics.get("native_verdict", diagnostics["status"]) == "NOT_MEASURED"
    refreshed = engine.refresh_report(tmp_path)
    assert refreshed["pass"] == 0
    assert refreshed["evidence_summary"]["counts"]["not_measured"] == len(names)
    assert all(row["acceptance_status"] == "NOT_MEASURED" for row in refreshed["evidence_summary"]["rows"])
    assert all(row["readiness_status"] == "INCOMPLETE"
               for row in refreshed["milestone_readiness"]["milestones"].values())


def test_diagnostic_json_export_clears_stale_pass_counts(tmp_path, monkeypatch, capsys):
    from flow_engine_evidence import main

    report = tmp_path / "flow_engine.json"
    row_name = "rtl_authoring"
    engine.write_json(report, {"evidence_class": "diagnostic", "steps": None,
                               "selected_names": [row_name], "pass": 1, "pass_with_waivers": 1})
    monkeypatch.setattr(sys, "argv", ["flow_engine_evidence.py", str(report)])
    main()
    published = json.loads(capsys.readouterr().out)
    assert published["pass"] == published["pass_with_waivers"] == 0
    assert published["evidence_summary"]["rows"][0]["acceptance_status"] == "NOT_MEASURED"


@pytest.mark.parametrize("errors,status", [(0, "PASS"), (1, "FAIL")])
def test_manufacturability_runs_its_own_screen_before_aggregation(
        tmp_path, monkeypatch, errors, status, physical_step_table):

    routed = tmp_path / "captured.def"
    routed.write_text("""VERSION 5.8 ;
DESIGN unit ;
VIAS 1 ;
- cut + VIARULE vr + CUTSIZE 200 200 + ROWCOL 1 1 ;
END VIAS
NETS 1 ;
- signal ( inst A ) + ROUTED met1 ( 0 0 ) cut ( 1 0 ) ;
END NETS
""")
    initialize = engine.NativeChain.__init__
    def configured(chain, *args, **kwargs):
        initialize(chain, *args, **kwargs)
        chain.state = {"def": str(routed)}
    monkeypatch.setattr(engine.NativeChain, "__init__", configured)
    names = {"design_for_manufacturability", "final_electrical_analysis", "signoff_aggregation"}
    rows = [deepcopy(row) for row in physical_step_table["steps"] if row["name"] in names]
    measurement = command_row("final_electrical_analysis", errors)
    for row in rows:
        row["when"] = "always"
        if row["name"] == measurement["name"]:
            row["tool"], row["checks"] = measurement["tool"], measurement["checks"]
        elif row["name"] == "design_for_manufacturability":
            row["tool"]["routed_def"] = str(routed)
    report = execute(tmp_path, rows)
    actual = {row["name"]: row for row in report["steps"]}
    screen = actual["design_for_manufacturability"]
    assert screen["status"] == "PASS"
    assert screen["native_metrics"]["signal_via_uses"] == 1
    assert screen["native_metrics"]["single_cut_fraction"] == 1
    assert actual["final_electrical_analysis"]["status"] == status
    assert actual["signoff_aggregation"]["status"] == status
    assert actual["signoff_aggregation"]["native_metrics"]["non_passing_steps"] == errors


@pytest.mark.parametrize("bounded", [False, True])
def test_from_preserves_results_outside_explicit_window(tmp_path, bounded):
    rows = [command_row(name) for name in ("first", "middle", "last")]
    execute(tmp_path, rows)
    prior = (tmp_path / "steps/first/result.json").read_bytes()
    later = tmp_path / "steps/last/result.json"
    saved = later.read_bytes()
    state = later.with_name("state_out.json")
    state.write_text("original native state\n")
    rows[-1] = command_row("last", value=1)
    execute(tmp_path, rows, from_name="middle", to_name="middle" if bounded else None)
    assert (tmp_path / "steps/first/result.json").read_bytes() == prior
    if bounded:
        assert later.read_bytes() == saved
        assert state.read_text() == "original native state\n"
    else:
        assert json.loads(later.read_text())["status"] == "FAIL"
        assert not state.exists()
    assert json.loads((tmp_path / "steps/middle/result.json").read_text())["status"] == "PASS"


def test_bounded_replay_recomputes_later_aggregates_without_rerunning_tools(tmp_path):
    aggregate = {"name": "summary", "title": "summary", "when": "always", "legacy_id": {},
                 "tool": {"kind": "aggregate"}, "checks": [
                     {"metric": "non_passing_steps", "operator": "==", "limit": 0}]}
    rows = [command_row("first"), command_row("middle", value=1), command_row("physical"),
            aggregate, {**aggregate, "name": "final_summary", "title": "final_summary"}]
    execute(tmp_path, rows)
    physical = tmp_path / "steps/physical/result.json"
    saved = physical.read_bytes()
    rows[1] = command_row("middle")
    report = execute(tmp_path, rows, from_name="middle", to_name="middle")
    assert physical.read_bytes() == saved
    assert report["selected"] == report["run"] == report["pass"] == 1
    for name in ("summary", "final_summary"):
        result = json.loads((tmp_path / "steps" / name / "result.json").read_text())
        assert result["status"] == "PASS"
        assert result["native_metrics"]["non_passing_steps"] == 0


@pytest.mark.parametrize("legacy", [True, False])
def test_resume_gls_refreshes_legacy_scan_cdc_from_its_own_state(tmp_path, monkeypatch, legacy):
    import flow_native_adapters
    from gls_synchronizer_convention import CDC_ROW, qualified_first_stages

    producer, cdc, extraction, gls = [command_row(name) for name in
                                     ("routed", CDC_ROW, "extraction", "gls")]
    rows = [producer, cdc, extraction, gls]
    execute(tmp_path, rows)
    steps = tmp_path / "steps"
    for row in (producer, extraction):
        (steps / row["name"] / "state_out.json").write_text("{}")
    mode = tmp_path / "native" / "functional_mode"
    mode.mkdir(parents=True)
    cdc_report = mode / "cdc.json"
    engine.write_json(cdc_report, {"async_input_synchronisers": {
        "traversal_complete": True, "synchronisers": [{
            "stage1_cell": "first", "stage2_cells": ["second"], "declaration_sources": ["design"]}]}})
    graphs = [str(mode / "graph.json")]
    pin_graphs = [str(mode.parent / "graph_raw.json"), str(mode / "graph_functional_pins.json")]
    detail = "Functional-mode analysis used with scan_enable = 0."
    engine.write_json(steps / CDC_ROW / "result.json", {
        "status": "PASS", "detail": detail,
        "reports": [str(cdc_report), *graphs, *([] if legacy else pin_graphs)]})

    cdc["tool"] = {"kind": "adapter", "adapter": "implemented_cdc"}
    gls["tool"] = {"kind": "adapter", "adapter": "gls"}
    calls = []
    monkeypatch.setattr(engine.NativeChain, "initialize", lambda self: None)
    monkeypatch.setattr(engine.NativeChain, "restore", lambda self, path: setattr(self, "state", path.name))

    def adapter(project, directory, tool, route, *, state, config):
        calls.append((tool["adapter"], state))
        if tool["adapter"] == "gls":
            assert qualified_first_stages(project)["cdc_functional_mode"]["graphs"] == [*graphs, *pin_graphs]
        return {"ran": True, "exit_code": 0, "metrics": {"errors": 0},
                "reports": [str(cdc_report), *graphs, *pin_graphs], "detail": detail}

    monkeypatch.setattr(flow_native_adapters, "execute", adapter)
    assert execute(tmp_path, rows, from_name="gls", to_name="gls")["pass"] == 1
    assert calls == ([("implemented_cdc", "routed")] if legacy else []) + [("gls", "extraction")]
    assert (steps / "extraction/state_out.json").read_bytes() == b"{}"


def test_resume_gls_replays_cdc_whose_retained_report_is_gone(tmp_path, monkeypatch):
    import flow_native_adapters
    from gls_synchronizer_convention import CDC_ROW, qualified_first_stages

    producer, cdc, extraction, gls = [command_row(name) for name in
                                     ("routed", CDC_ROW, "extraction", "gls")]
    rows = [producer, cdc, extraction, gls]
    execute(tmp_path, rows)
    steps = tmp_path / "steps"
    for row in (producer, extraction):
        (steps / row["name"] / "state_out.json").write_text("{}")
    # The State was taken while its run was going: the result names a cdc.json
    # that only lived in that run's temporary folder.
    cdc_report = tmp_path / "native" / "cdc.json"
    engine.write_json(steps / CDC_ROW / "result.json", {"status": "PASS", "reports": [str(cdc_report)]})
    assert qualified_first_stages(tmp_path)["report_missing"] is True

    cdc["tool"] = {"kind": "adapter", "adapter": "implemented_cdc"}
    gls["tool"] = {"kind": "adapter", "adapter": "gls"}
    calls = []
    monkeypatch.setattr(engine.NativeChain, "initialize", lambda self: None)
    monkeypatch.setattr(engine.NativeChain, "restore", lambda self, path: setattr(self, "state", path.name))

    def adapter(project, directory, tool, route, *, state, config):
        calls.append((tool["adapter"], state))
        if tool["adapter"] == "implemented_cdc":
            engine.write_json(cdc_report, {"async_input_synchronisers": {
                "traversal_complete": True, "synchronisers": [{
                    "stage1_cell": "first", "stage2_cells": ["second"], "declaration_sources": ["design"]}]}})
        else:
            assert len(qualified_first_stages(project)["records"]) == 1
        return {"ran": True, "exit_code": 0, "metrics": {"errors": 0}, "reports": [str(cdc_report)]}

    monkeypatch.setattr(flow_native_adapters, "execute", adapter)
    assert execute(tmp_path, rows, from_name="gls", to_name="gls")["pass"] == 1
    assert calls == [("implemented_cdc", "routed"), ("gls", "extraction")]


def test_added_table_entry_runs_without_runner_change(tmp_path):
    report = execute(tmp_path, [command_row("existing"), command_row("new_step")])
    assert report["pass"] == 2
    assert (tmp_path / "steps/new_step/tool.log").is_file()


def test_progress_uses_full_table_order_after_filtering_and_insertion(tmp_path, capsys):
    rows = [command_row(name) for name in ("first", "inapplicable", "selected")]
    rows[1]["when"] = "False"
    execute(tmp_path, rows, from_name="selected", to_name="selected")
    assert capsys.readouterr().out == "第 3 步 selected: PASS\n"

    rows.insert(0, command_row("inserted"))
    execute(tmp_path, rows, from_name="selected", to_name="selected")
    assert capsys.readouterr().out == "第 4 步 selected: PASS\n"


def test_router_window_remains_bounded(tmp_path):
    import task_nature_route as router
    decision = router.route_decision_receipt(
        "Generate a combinational RTL inverter and lint it.",
        nature="spec_generation", delivery_target="rtl", requested_evidence="lint_validated")
    rows = [command_row(name) for name in ("requirements", "author", "lint", "floorplan")]
    for row, native in zip(rows, ("D1", "1", "2", "15")):
        row["legacy_id"] = {"registry": "", "native": [native]}
    report = engine.run(tmp_path, table={"steps": rows}, route=decision)
    assert [row["name"] for row in report["steps"]] == ["author", "lint"]
    assert report["route"] == decision
    with pytest.raises(ValueError, match="outside"):
        engine.run(tmp_path, table={"steps": rows}, route=decision, to_name="floorplan")


@pytest.mark.parametrize("input_contract", ["original", "structured"])
def test_debug_entry_runs_the_router_declared_prerequisite_closure(tmp_path, input_contract):
    rows = [command_row(name) for name in ("requirements", "author", "lint", "unselected", "simulation", "floorplan")]
    for row, native in zip(rows, ("D1", "1", "2", "3", "4", "15")):
        row["legacy_id"] = {"registry": "", "native": [native]}
    route = {"task_nature": "debug", "entry_step": "4", "verify_through": "4",
             "delivery_target": "rtl", "input_contract": input_contract,
             "verify_closed_steps": ["D1", "0.5ic", "1", "2", "4"]}
    report = engine.run(tmp_path, table={"steps": rows}, route=route)
    assert [row["name"] for row in report["steps"]] == ["requirements", "author", "lint", "simulation"]
    assert report["route"] == route


def test_missing_limit_never_becomes_pass(tmp_path):
    row = command_row("unlimited")
    row["checks"][0]["limit"] = None
    assert execute(tmp_path, [row])["steps"][0]["status"] == "NOT_MEASURED"


def test_successful_tool_without_remaining_checks_passes(tmp_path):
    row = command_row("native_exit")
    row["checks"] = []
    assert execute(tmp_path, [row])["steps"][0]["status"] == "PASS"


def test_ic_stream_out_does_not_require_a_macro_lef():
    pytest.importorskip("librelane")
    from librelane.flows.chip import Chip
    from librelane.flows.classic import Classic
    from librelane.steps import Step
    table = engine.read_json(engine.TABLE)
    features = {"ic": True, "analog_physical": False,
                "digital_physical": True, "assembly_only": False}
    available = {"gds", "def", "odb", "mag_gds", "klayout_gds"}
    removed = {step.id for step in Classic.Steps} - {step.id for step in Chip.Steps}
    for candidate in (table, engine.read_json(engine.TABLE)):
        row = next(item for item in candidate["steps"] if item["name"] == "stream_out")
        selected = engine.choose_tool(row["tool"], features)
        missing = {name: [item.id for item in Step.factory.get(name).inputs
                          if not item.optional and item.id not in available]
                   for name in selected["steps"]}
        assert {name: views for name, views in missing.items() if views} == {}

        classic = engine.choose_tool(row["tool"], {**features, "ic": False})
        assert [name for name in classic["steps"] if name in removed] == [
            "Magic.WriteLEF", "Odb.CheckDesignAntennaProperties"]


def test_aggregate_counts_earlier_selected_failures(tmp_path):
    row = command_row("summary")
    row["tool"] = {"kind": "aggregate"}
    row["checks"] = [{"metric": "non_passing_steps", "operator": "==", "limit": 0}]
    report = execute(tmp_path, [command_row("bad", value=1), row])
    assert report["steps"][-1]["status"] == "FAIL"
    assert report["steps"][-1]["native_metrics"]["non_passing_steps"] == 1


@pytest.mark.parametrize("code,inputs,status", [(0, (), "PASS"), (1, (), "FAIL"),
                                                   (0, ("absent.v",), "NOT_MEASURED")])
def test_report_only_row_reuses_its_producer_verdict(tmp_path, code, inputs, status):
    producer = command_row("producer", code=code, inputs=inputs)
    reader = command_row("reader")
    reader.update(tool={"kind": "native_report", "from": "producer"}, checks=[])
    result = execute(tmp_path, [producer, reader])
    assert [row["status"] for row in result["steps"]] == [status, status]


@pytest.mark.parametrize("code, unlink_output, status", [
    (0, True, "NOT_MEASURED"), (0, False, "PASS"), (1, True, "FAIL"),
])
def test_native_report_resume_requires_the_producer_output_for_pass(tmp_path, code, unlink_output, status):
    producer = command_row("analog_characterized_views", code=code)
    reader = command_row("macro_logical_and_timing_views")
    reader.update(tool={"kind": "native_report", "from": producer["name"]}, checks=[])
    rows = [producer, reader]
    execute(tmp_path, rows, from_name=producer["name"], to_name=producer["name"])
    if unlink_output:
        (tmp_path / "steps" / producer["name"] / "metrics.json").unlink()
    report = execute(tmp_path, rows, from_name=reader["name"])
    assert report["steps"][0]["status"] == status


@pytest.mark.parametrize("name", ["candidate_parasitic_extraction", "candidate_timing_closure"])
@pytest.mark.parametrize("prior,expected", [
    ("truncated", "NOT_MEASURED"), ("non-object", "NOT_MEASURED"),
    ("complete", "PASS"), ("violation", "FAIL"),
])
def test_retained_candidate_report_requires_readable_producer_result(tmp_path, name, prior, expected):
    producer = command_row("post_route_timing_repair", value=int(prior == "violation"))
    table = engine.read_json(engine.TABLE)
    consumer = next(row for row in table["steps"] if row["name"] == name)
    features = engine.design_features(tmp_path, {"delivery_target": "ip_hardmacro"}, table)
    consumer = {**consumer, "when": "always", "tool": engine.choose_tool(consumer["tool"], features)}
    rows = [producer, consumer]
    execute(tmp_path, rows, to_name=producer["name"])
    result = tmp_path / "steps" / producer["name"] / "result.json"
    if prior in {"truncated", "non-object"}:
        result.write_text('{"tool_ran":' if prior == "truncated" else "[]")

    report = execute(tmp_path, rows, from_name=name)

    assert report["steps"][0]["status"] == expected


@pytest.mark.parametrize("damage,producer_code,status", [
    ("empty-directory", 0, "NOT_MEASURED"), ("missing-lib", 0, "NOT_MEASURED"),
    ("empty-lib", 0, "NOT_MEASURED"), ("complete", 0, "PASS"), ("missing-lib", 1, "FAIL"),
])
def test_macro_view_resume_requires_the_files_inside_a_retained_package(tmp_path, damage, producer_code, status):
    from _path_layout import hardmacro_dir

    producer = command_row("analog_characterized_views", code=producer_code)
    reader = command_row("macro_logical_and_timing_views")
    reader.update(tool={"kind": "native_report", "from": producer["name"]}, checks=[])
    rows = [producer, reader]
    execute(tmp_path, rows, to_name=producer["name"])
    package = hardmacro_dir(tmp_path) / "amplifier"
    package.mkdir(parents=True)
    if damage != "empty-directory":
        for suffix in ("gds", "lef", "lib", "v"):
            (package / f"amplifier.{suffix}").write_text("Retained view\n")
    liberty = package / "amplifier.lib"
    if damage == "missing-lib":
        liberty.unlink()
    elif damage == "empty-lib":
        liberty.write_bytes(b"")
    saved = tmp_path / "steps" / producer["name"] / "result.json"
    record = json.loads(saved.read_text())
    record["reports"].append(str(package))
    saved.write_text(json.dumps(record))
    report = execute(tmp_path, rows, from_name=reader["name"])
    assert report["steps"][0]["status"] == status


@pytest.mark.parametrize("reported, prior, expected", [
    (["amp"], "PASS", "NOT_MEASURED"), (["amp", "buf"], "PASS", "PASS"),
    (["amp"], "FAIL", "FAIL"),
])
def test_macro_view_resume_needs_every_current_block(tmp_path, reported, prior, expected):
    blocks = [{"name": "amp"}, {"name": "buf"}]
    assert _resume_macro_views(tmp_path, reported, prior, blocks, "ip_hardmacro") == expected


@pytest.mark.parametrize("target", ["ip_hardmacro", "shippable_gds"])
@pytest.mark.parametrize("blocks, prior, expected", [
    ([], "PASS", "NOT_MEASURED"), (None, "PASS", "NOT_MEASURED"),
    ([{"name": "amp"}], "PASS", "PASS"), ([], "FAIL", "FAIL"),
])
def test_analog_macro_resume_needs_a_current_block(tmp_path, target, blocks, prior, expected):
    assert _resume_macro_views(tmp_path, ["amp"], prior, blocks, target) == expected


def _resume_macro_views(tmp_path, reported, prior, blocks, target):
    from _path_layout import hardmacro_dir

    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L1_DATASHEET.json").write_text(json.dumps(
        {"uses_macros": True, "has_analog": True, "has_digital": False}))
    if blocks is not None:
        (docs / "L5_ADI_SPEC.json").write_text(json.dumps({"analog_blocks": blocks}))
    # Files left on disk for an unreported block do not qualify its views.
    for name in ("amp", "buf"):
        package = hardmacro_dir(tmp_path) / name
        package.mkdir(parents=True)
        for suffix in ("gds", "lef", "lib", "v"):
            (package / f"{name}.{suffix}").write_text("Retained view\n")
    views = tmp_path / "steps/analog_characterized_views"
    views.mkdir(parents=True)
    (views / "result.json").write_text(json.dumps({"status": prior, "tool_ran": True,
        "reports": [str(hardmacro_dir(tmp_path) / name) for name in reported]}))
    reader = "macro_logical_and_timing_views"
    route = {"entry_step": reader, "verify_through": reader, "delivery_target": target}
    step = engine.run(tmp_path, route=route, from_name=reader, to_name=reader)["steps"][0]
    return step["status"]


@pytest.mark.parametrize("errors", [0, 1])
def test_later_producer_report_is_read_before_its_aggregate(tmp_path, errors):
    reader = command_row("reader")
    reader.update(tool={"kind": "native_report", "from": "producer"}, checks=[])
    aggregate = command_row("summary")
    aggregate.update(tool={"kind": "aggregate"}, checks=[
        {"metric": "non_passing_steps", "operator": "==", "limit": 0}])
    result = execute(tmp_path, [reader, aggregate, command_row("producer", value=errors)])
    rows = {row["name"]: row for row in result["steps"]}
    assert rows["reader"]["status"] == rows["producer"]["status"] == ("FAIL" if errors else "PASS")
    assert rows["summary"]["native_metrics"]["non_passing_steps"] == errors


@pytest.mark.parametrize("declared,status", [(False, "PASS"), (True, "FAIL")])
def test_intermediate_number_blocks_only_on_a_declared_bound(tmp_path, declared, status):
    row = command_row("intermediate", value=7)
    row["checks"] = []
    row["observations"] = [{"metric": "intermediate_bound", "native_metrics": ["errors"],
                             "operator": "<=", "limit": None,
                             "declared_limit_from": {"metric": "intermediate_bound"}}]
    if declared:
        docs = tmp_path / "phase1/generated_docs"
        docs.mkdir(parents=True)
        (docs / "L19.json").write_text(json.dumps({"fields": {"intermediate_bound": 5}}))
    result = execute(tmp_path, [row])["steps"][0]
    assert result["status"] == status
    assert result["observations"][0]["values"] == {"errors": 7}


def test_declared_observation_cannot_drop_a_missing_native_number(tmp_path):
    native = engine.ToolResult(True, 0, {"setup": 1})
    row = {"observations": [{"metric": "timing", "native_metrics": ["setup", "hold"],
                            "operator": "within_declared_bounds",
                            "limit": {"setup": {"min": 0}, "hold": {"min": 0}}}]}
    _, checks = engine.report_observations(row, tmp_path, native, {}, {"always": True}, tmp_path)
    measured = engine.measure(checks, native.metrics, {}, {"always": True}, tmp_path)
    assert [item["status"] for item in measured] == ["PASS", "NOT_MEASURED"]
    assert engine.evaluate(native, measured) == "NOT_MEASURED"


@pytest.mark.parametrize("category", ["line", "toggle", "branch"])
def test_zero_native_coverage_points_have_no_percentage_floor(category):
    metric = f"coverage_{category}_pct"
    numbers = {f"coverage_{category}_points": 0}
    native = engine.ToolResult(True, 0, numbers)
    checks = [{"metric": metric, "operator": ">=", "limit": 70}]
    measured = engine.measure(checks, numbers, {}, {"always": True})
    assert measured[0]["status"] == "NOT_APPLICABLE"
    assert measured[0]["points"] == 0 and measured[0]["value"] is None
    assert measured[0]["limit"] == 70 and measured[0]["reason"]
    assert engine.evaluate(native, measured) == "PASS"


@pytest.mark.parametrize("points", [None, False, 1])
def test_missing_or_nonempty_coverage_population_keeps_missing_percentage_unmeasured(points):
    numbers = {"coverage_branch_points": points} if points is not None else {}
    measured = engine.measure([{"metric": "coverage_branch_pct", "operator": ">=", "limit": 70}],
                              numbers, {}, {"always": True})
    assert measured[0]["status"] == "NOT_MEASURED"


def test_native_decimal_and_infinite_path_group_values(tmp_path):
    checks = [{"metric": "slack", "operator": ">=", "limit": Decimal("0")}]
    measured = engine.measure(checks, {"slack": Decimal("1.2")}, {}, {"always": True})
    assert measured[0]["status"] == "PASS"
    infinite = engine.measure(checks, {"slack": float("inf")}, {}, {"always": True})
    assert infinite[0]["status"] == "NOT_MEASURED"
    path = tmp_path / "result.json"
    engine.write_json(path, {"metrics": measured, "absent_path_group": float("inf")})
    assert json.loads(path.read_text())["absent_path_group"] == "Infinity"


def test_known_failure_survives_an_independent_missing_tool():
    outcome = engine.ToolResult(True, 0, native_steps=[{"ran": True}, {"ran": False}])
    assert engine.evaluate(outcome, [{"status": "FAIL"}]) == "FAIL"


def test_native_missing_report_is_not_a_chip_failure():
    outcome = engine.ToolResult(True, 1, native_steps=[
        {"ran": True, "exit_code": 1, "status": "NOT_MEASURED"}])
    assert engine.evaluate(outcome, [{"status": "NOT_MEASURED"}]) == "NOT_MEASURED"


def test_new_invocation_runs_existing_and_added_entries(tmp_path):
    row = command_row("existing")
    counter = tmp_path / "calls"
    row["tool"]["command"][2] = (
        "import pathlib; p=pathlib.Path('calls'); p.write_text(str(int(p.read_text())+1) if p.exists() else '1'); "
        + row["tool"]["command"][2])
    execute(tmp_path, [row])
    result = execute(tmp_path, [row, command_row("added")])
    assert counter.read_text() == "2"
    assert result["pass"] == 2


@pytest.mark.parametrize("input_contract", ["original", "structured"])
def test_bounded_lint_resume_reads_owner_numbers_without_librelane(tmp_path, monkeypatch, input_contract):
    import flow_engine_frontend
    calls = []

    def lint(self, directory, kind):
        calls.append(kind)
        return {"ran": True, "exit_code": 0, "metrics": {"errors": 0},
                "native_steps": [{"name": "verilator", "ran": True,
                                  "exit_code": 0, "status": "PASS"}]}

    def unavailable(self):
        raise ModuleNotFoundError("No module named 'librelane'")

    monkeypatch.setattr(flow_engine_frontend.OwnerSession, "result", lint)
    monkeypatch.setattr(engine.NativeChain, "initialize", unavailable)
    row = command_row("lint")
    row["tool"] = {"kind": "librelane", "steps": ["Verilator.Lint", "Checker.LintErrors"]}
    route = {"entry_step": "lint", "verify_through": "lint",
             "delivery_target": "rtl", "input_contract": input_contract}
    assert engine.run(tmp_path, table={"steps": [row]}, route=route)["pass"] == 1
    assert engine.run(tmp_path, table={"steps": [row]}, route=route)["pass"] == 1
    assert calls == ["rtl_validate", "rtl_validate"]


@pytest.mark.parametrize("explicit_from", [False, True])
def test_author_refresh_preserves_failure_and_uses_current_ai_output(tmp_path, monkeypatch, explicit_from):
    import flow_engine_frontend
    calls = []
    rtl = tmp_path / "phase2/stage1/rtl/unit.v"

    def author(self, directory, kind):
        calls.append(kind)
        produced = rtl.is_file()
        return {"ran": True, "exit_code": 0 if produced else 1,
                "native_steps": [{"name": "rtl_output", "ran": True,
                    "status": "PASS" if produced else "FAIL", "exit_code": 0 if produced else 1,
                    "source": {"author": {"kind": "AI", "model": "recorded-model"}}}]}

    monkeypatch.setattr(flow_engine_frontend.OwnerSession, "result", author)
    row = command_row("author")
    row.update(tool={"kind": "adapter", "function": "step_rtl_gen"}, checks=[])
    assert execute(tmp_path, [row])["fail"] == 1
    old = (tmp_path / "steps/author/result.json").read_bytes()
    (tmp_path / "steps/author/native-author.log").write_text("original author failure\n")
    rtl.parent.mkdir(parents=True)
    rtl.write_text("module unit(input a,output y); assign y=a; endmodule\n")
    report = execute(tmp_path, [row], **({"from_name": "author"} if explicit_from else {}))
    assert report["pass"] == 1
    assert calls == ["rtl_gen", "rtl_gen"]
    current = report["steps"][0]["native_steps"][0]
    assert current["source"]["author"]["kind"] == "AI"
    history = list((tmp_path / "steps/author/author_history").glob("*/result.json"))
    assert len(history) == 1 and history[0].read_bytes() == old
    assert (history[0].parent / "native-author.log").read_text() == "original author failure\n"


def test_adapter_accepts_explicit_rtl_and_top_without_document_defaults(tmp_path):
    from flow_native_adapters import inputs
    rtl = tmp_path / "provided.v"
    rtl.write_text("module provided; endmodule\n")
    assert inputs(tmp_path, {"rtl": ["provided.v"], "top": "provided"}) == ([rtl], "provided", {})


def test_document_owner_runs_before_feature_selection(tmp_path, monkeypatch):
    import flow_engine_frontend
    calls = []

    def extract(self, directory, kind):
        calls.append(kind)
        docs = tmp_path / "phase1/generated_docs"
        docs.mkdir(parents=True, exist_ok=True)
        (docs / "L1.json").write_text(json.dumps({"features": {"requires_ir": True}}))
        return {"ran": True, "exit_code": 0, "metrics": {"errors": 0}}

    monkeypatch.setattr(flow_engine_frontend.OwnerSession, "result", extract)
    first, second = command_row("documents"), command_row("after_extraction")
    first["tool"] = {"kind": "adapter", "program": "phase1_one_shot_runner.py", "function": "doc_extract"}
    second["when"] = "requires_ir"
    report = execute(tmp_path, [first, second])
    assert calls == ["phase1"]
    assert [row["name"] for row in report["steps"]] == ["documents", "after_extraction"]
    assert report["pass"] == 2


def test_unselected_profile_does_not_require_its_reports(tmp_path):
    row = command_row("conditional")
    row["tool"] = {"kind": "profiles", "profiles": [
        {"when": "always", "tool": row["tool"]},
        {"when": "otherwise", "tool": command_row("unused")["tool"]}]}
    row["checks"].append({"metric": "unused_report", "operator": "<=", "limit": 0, "when": "otherwise"})
    assert execute(tmp_path, [row])["steps"][0]["status"] == "PASS"


def test_list_valued_document_features_do_not_abort_the_chain(tmp_path):
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L1_DATASHEET.json").write_text(json.dumps({"features": ["register interface"], "fields": []}))
    assert execute(tmp_path, [command_row("measure")])["pass"] == 1


def test_from_does_not_restore_an_invalidated_later_state(tmp_path, monkeypatch):
    restored = []
    monkeypatch.setattr(engine.NativeChain, "initialize", lambda self: None)
    monkeypatch.setattr(engine.NativeChain, "restore", lambda self, path: restored.append(path.name))
    rows = [command_row(name) for name in ("first", "middle", "last")]
    rows[0] = command_row("first", value=1)
    rows[0]["tool"]["command"][2] = (
        "import pathlib,sys; pathlib.Path(sys.argv[1]).with_name('state_out.json').write_text('{}'); "
        + rows[0]["tool"]["command"][2])
    execute(tmp_path, rows)
    (tmp_path / "steps/middle/state_out.json").write_text("{}")
    execute(tmp_path, rows, from_name="first")
    assert not (tmp_path / "steps/middle/state_out.json").exists()
    execute(tmp_path, rows, from_name="last")
    assert restored == ["first"]
    assert engine.read_json(tmp_path / "steps/first/result.json")["status"] == "FAIL"


@pytest.mark.parametrize("publication", [None, "", "{", "NaN", '{"name":"foreign"}', '{"name":"middle"}'])
def test_from_refuses_unpublished_state_before_running_consumer(tmp_path, monkeypatch, publication):
    restored = []
    monkeypatch.setattr(engine.NativeChain, "initialize", lambda self: None)
    monkeypatch.setattr(engine.NativeChain, "restore", lambda self, path: restored.append(path.name))
    rows = [command_row(name) for name in ("first", "middle", "last")]
    execute(tmp_path, rows)
    steps = tmp_path / "steps"
    for name in ("first", "middle"):
        (steps / name / "state_out.json").write_text("{}")
    result = steps / "middle/result.json"
    if publication is None:
        result.unlink()
    else:
        result.write_text(publication)
    with pytest.raises(ValueError, match="middle.*has no published producer result"):
        execute(tmp_path, rows, from_name="last")
    assert restored == []


@pytest.mark.parametrize("name,ran,expected", [
    ("early_fpga_verification", False, "NOT_MEASURED"),
    ("final_fpga_verification", False, "NOT_MEASURED"),
    ("early_fpga_verification", True, "PASS"),
])
def test_chip_preparation_cannot_pass_an_unrun_row(tmp_path, name, ran, expected):
    row = next(item for item in engine.read_json(engine.TABLE)["steps"] if item["name"] == name)
    preparation = engine.ToolResult(True, 0, native_steps=[{
        "name": "Chip sizing", "ran": True, "exit_code": 0, "status": "PASS",
    }])
    native = engine.ToolResult(ran, 0 if ran else None)
    result = engine.finish_step(tmp_path, row, row["tool"], native, {}, {},
                                elapsed=0, preparation=preparation)
    assert result["status"] == expected
    assert result["native_steps"] == preparation.native_steps


def test_resume_accounts_preparation_before_a_non_native_interval(tmp_path, monkeypatch):
    import subprocess
    import time
    rows = [command_row(name) for name in ("previous", "resumed", "later")]
    execute(tmp_path, rows)
    (tmp_path / "steps/previous/state_out.json").write_text("{}")
    observed = []
    def initialize(chain):
        started = time.perf_counter()
        subprocess.run([sys.executable, "-c", "pass"], check=True)
        elapsed = time.perf_counter() - started
        observed.append(elapsed)
        chain.observe_preparation({"name": "test-sizing-tool", "ran": True,
            "exit_code": 0, "status": "PASS", "tool_seconds": elapsed,
            "reports": str(tmp_path / "sizing")})
    monkeypatch.setattr(engine.NativeChain, "initialize", initialize)
    monkeypatch.setattr(engine.NativeChain, "restore", lambda chain, directory: None)
    report = execute(tmp_path, rows, from_name="resumed")
    first, later = report["steps"]
    assert len(observed) == 1
    assert first["native_steps"][0]["name"] == "test-sizing-tool"
    assert first["tool_seconds"] >= observed[0] > 0
    assert first["wall_seconds"] >= first["tool_seconds"]
    assert first["program_seconds"] + first["tool_seconds"] == pytest.approx(first["wall_seconds"])
    assert not later["native_steps"]


@pytest.mark.parametrize("declared,status", [(False, "PASS"), (True, "FAIL")])
def test_coverage_observes_numbers_and_enforces_declared_targets(tmp_path, declared, status):
    table = engine.read_json(engine.TABLE)
    row = next(row for row in table["steps"] if row["name"] == "functional_simulation_and_coverage")
    numbers = {"assertion_failures": 0, "coverage_line_pct": 75,
               "coverage_toggle_pct": 65, "coverage_branch_pct": 80}
    if declared:
        docs = tmp_path / "phase1/generated_docs"
        docs.mkdir(parents=True)
        (docs / "L7.json").write_text(json.dumps({
            "coverage_targets": {"coverage_line_pct": {"min": 90}}}))
    features = engine.design_features(tmp_path, {"delivery_target": "rtl"}, table)
    native = engine.ToolResult(True, 0, numbers)
    observations, declared_checks = engine.report_observations(
        row, tmp_path, native, {}, features, tmp_path)
    measurements = engine.measure([*row["checks"], *declared_checks], numbers,
                                  {}, features, tmp_path)
    assert engine.evaluate(native, measurements) == status
    coverage = next(item for item in observations if item["metric"] == "coverage_targets")
    assert coverage["values"] == {key: value for key, value in numbers.items() if key.startswith("coverage_")}
    assert [(item["metric"], item["limit"]) for item in row["checks"]
            if item["metric"].startswith("coverage_")] == []


@pytest.mark.parametrize("filters", [None, [], [""]])
def test_empty_corner_filter_keeps_native_numbers_and_original_limit(filters):
    check = {"metric": "slew__corner:*", "operator": "<=", "limit": 0,
             "corner_config": "CORNERS"}
    metrics = {"slew__corner:nom_ss": 0, "slew__corner:max_ss": 1}
    observed = engine.measure([check], metrics, {"CORNERS": filters}, {"always": True})
    assert [(item["metric"], item["status"]) for item in observed] == [
        ("slew__corner:nom_ss", "PASS"), ("slew__corner:max_ss", "FAIL")]
    assert engine.evaluate(engine.ToolResult(True, 0), observed) == "FAIL"
    selected = engine.measure([check], metrics, {"CORNERS": ["nom_*"]}, {"always": True})
    assert [item["metric"] for item in selected] == ["slew__corner:nom_ss"]


def test_report_reuse_cannot_hide_failed_resume_preparation(tmp_path, monkeypatch):
    import subprocess
    import time
    previous, reused = command_row("previous"), command_row("reused")
    reused.update(tool={"kind": "native_report", "from": "previous"}, checks=[])
    execute(tmp_path, [previous, reused])
    (tmp_path / "steps/previous/state_out.json").write_text("{}")
    def initialize(chain):
        started = time.perf_counter()
        process = subprocess.run([sys.executable, "-c", "raise SystemExit(3)"])
        chain.observe_preparation({"name": "test-sizing-tool", "ran": True,
            "exit_code": process.returncode, "status": "FAIL",
            "tool_seconds": time.perf_counter() - started,
            "reports": str(tmp_path / "sizing")})
        raise ValueError("preparation failed")
    monkeypatch.setattr(engine.NativeChain, "initialize", initialize)
    result = execute(tmp_path, [previous, reused], from_name="reused")["steps"][0]
    assert result["status"] == "FAIL"
    assert result["tool_exit_code"] == 3
    assert result["tool_seconds"] > 0


@pytest.mark.parametrize("value,status", [(1, "PASS"), (0, "NOT_MEASURED"), (None, "NOT_MEASURED")])
def test_native_seal_skip_is_missing_measurement_and_verifier_failure_still_fails(value, status):
    row = next(row for row in engine.read_json(engine.TABLE)["steps"]
               if row["name"] == "seal_ring_and_die_identification")
    measured = engine.measure(row["checks"], {"design__seal_ring__verified": value}, {},
                              {"always": True, "ic": True, "owner_die": True})
    assert len(measured) == 1
    assert measured[0]["value"] == value
    assert measured[0]["limit"] == 1
    assert measured[0]["status"] == status
    assert engine.evaluate(engine.ToolResult(True, 0), measured) == status
    failed = engine.ToolResult(True, 1, native_steps=[{
        "name": "KLayout.SealRing", "ran": True, "status": "FAIL", "exit_code": 1}])
    assert engine.evaluate(failed, measured) == "FAIL"


@pytest.mark.parametrize("target,nature,entry,exit_step,count", [
    ("rtl", "debug", "4", "4", 3),
    ("ip_hardmacro", "spec_generation", "D1", "37.5ip", 44),
    ("shippable_gds", "spec_generation", "D1", "38", 51),
])
def test_real_structured_routes_keep_bounded_closure_and_full_physical_windows(
        tmp_path, target, nature, entry, exit_step, count, physical_step_table):
    import task_nature_route as router
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L8_TIMING_WAVEFORM.json").write_text(json.dumps({"clock_domains": [
        {"domain_kind": "primary", "source_pin": "clk", "period_ns": 20}]}))
    route = router.route_decision_receipt(
        "Debug a synchronous counter." if nature == "debug" else
        "Build a synchronous counter from the design documents.",
        nature=nature, delivery_target=target)
    assert route["input_contract"] == ("original" if target == "rtl" else "structured")
    assert (route["entry_step"], route["verify_through"]) == (entry, exit_step)
    table = physical_step_table
    features = engine.design_features(tmp_path, route, table)
    selected = engine.select_steps(table, route, features, None, None)
    assert len(selected) == count
    names = {row["name"] for row in selected}
    if target == "shippable_gds":
        assert features["production_coverage_unresolved"]
        without_question = {**features, "production_coverage_unresolved": False}
        prior = engine.select_steps(table, route, without_question, None, None)
        assert names - {row["name"] for row in prior} == {"final_test_pattern_replay"}
    if target == "rtl":
        assert names == {"rtl_authoring", "rtl_validation_and_lint",
                         "functional_simulation_and_coverage"}
    else:
        assert {"formal_verification", "functional_simulation_and_coverage",
                "implemented_netlist_cdc_and_rdc", "final_geometry_rc_and_pex",
                "final_electrical_analysis", "final_sdf_gate_level_replay"} <= names
        if target == "shippable_gds":
            assert {"candidate_signal_integrity", "candidate_reliability_and_esd",
                    "final_perc_esd_and_latch_up"} <= names
        assert not {"spare_cells_and_eco_preparation", "post_layout_spice_correlation"} & names
        assert selected[0]["name"] == "requirements_and_delivery_route"
        assert selected[-1]["name"] == ("ip_release_views_and_documentation"
                                          if target == "ip_hardmacro" else "design_release")
        for name, native_steps, values in (
            ("candidate_signal_integrity", ["Vyges.StaSi", "VibeIC.GlitchNoise"],
             {"vyges__timing__setup__ws": 0, "vyges__timing__hold__ws": 0,
              "glitch__margin_violation__count": 0}),
            ("candidate_electromigration", ["VibeIC.EMCorners"],
             {"em_violations": 0, "em_worst_utilization_pct": 100, "em_corners_above_pdk_basis": 0,
              "em_derated_worst_utilization_pct": 100, "signal_em_violations": 0,
              "signal_em_derated_worst_utilization_pct": 100}),
        ):
            row = next(row for row in selected if row["name"] == name)
            assert engine.choose_tool(row["tool"], features)["steps"] == native_steps
            measured = engine.measure(row["checks"], values, {}, features)
            assert {item["metric"] for item in measured} == set(values)
            assert engine.evaluate(engine.ToolResult(True, 0), measured) == "PASS"
            for metric in values:
                bad = {**values, metric: -0.01 if metric.startswith("vyges__timing__") else values[metric] + 1}
                assert engine.evaluate(engine.ToolResult(True, 0),
                                       engine.measure(row["checks"], bad, {}, features)) == "FAIL"


@pytest.mark.parametrize("declared,value,status", [
    (None, 1, "PASS"), ("MAX_FANOUT_CONSTRAINT", 1, "FAIL"),
    ("SYNTH_MAX_FANOUT", 1, "FAIL"), ("MAX_FANOUT_CONSTRAINT", 0, "PASS"),
    ("MAX_FANOUT_CONSTRAINT", None, "NOT_MEASURED"),
])
@pytest.mark.parametrize("fanout_metric", ["design__max_fanout_violation__count",
    "design__max_fanout_violation__count__corner:slow"])
def test_final_electrical_enforces_only_document_declared_fanout(
        tmp_path, physical_step_table, declared, value, status, fanout_metric):
    from test_timing_corner_coverage import _sta_log

    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    declare_signoff_inputs(tmp_path)
    (docs / "L19_CONSTRAINTS_PDK.json").write_text(json.dumps({"fields": {
        "constraint_declarations": ([{"kind": "flow_setting", "token": declared, "value": 4}]
                                   if declared else [])}}))
    table = physical_step_table
    row = next(row for row in table["steps"] if row["name"] == "final_electrical_analysis")
    features = engine.design_features(tmp_path, {"delivery_target": "ip_hardmacro"}, table)
    tool = engine.choose_tool(row["tool"], features)
    metrics = {name + "__corner:slow": 0 for name in (
        "timing__setup_vio__count", "timing__hold_vio__count",
        "design__max_slew_violation__count", "design__max_cap_violation__count")}
    if value is not None:
        metrics[fanout_metric] = value
    # Use the clean link and setup slack from the timing corner coverage fixture.
    sta = tmp_path / "steps/final_electrical_analysis/openroad_stapostpnr"
    (sta / "slow").mkdir(parents=True)
    netlist = str(Path(__file__).parent / "fixtures/cdc_netlist/clean_sync.v")
    engine.write_json(sta / "state_in.json", {"nl": netlist})
    (sta / "slow/sta.log").write_text(_sta_log(netlist, corner="slow"))
    metrics["timing__setup__ws__corner:slow"] = 1.0
    config = {"PDK": "fixture", "MAX_FANOUT_CONSTRAINT": 4, "DESIGN_NAME": "top", "STA_CORNERS": ["slow"]}

    result = engine.finish_step(tmp_path, row, tool, engine.ToolResult(True, 0, metrics),
        config, features, elapsed=0)

    assert result["status"] == status
    fanout = [check for check in result["metrics"] if "fanout" in check["metric"]]
    if declared is None:
        assert fanout == []
    else:
        assert len(fanout) == 1
        assert fanout[0]["operator"] == "==" and fanout[0]["limit"] == 0


@pytest.mark.parametrize("watts,status,statement", [
    (0.004, "PASS", "< 5 mW"), (0.005, "FAIL", "< 5 mW"),
    (0.0416, "FAIL", "< 5 mW"), (None, "NOT_MEASURED", "< 5 mW"),
    (0.0416, "PASS", "5 mW"),
    (0.0416, "PASS", "< 5 mW at gf180mcuD, 24 ns")])
def test_power_report_compares_declared_tt_limit_instead_of_inheriting_pass(tmp_path, monkeypatch, watts, status, statement):
    initialize = engine.NativeChain.__init__
    def configured(chain, *args, **kwargs):
        initialize(chain, *args, **kwargs)
        chain.config = {"STA_CORNERS": ["nom_tt_025C_1v80"]}
    monkeypatch.setattr(engine.NativeChain, "__init__", configured)
    docs = tmp_path / "input/docs"
    docs.mkdir(parents=True)
    (docs / "quality.md").write_text(f"| total power(TT) | {statement} | sign-off |\n")
    table = engine.read_json(engine.TABLE)
    row = next(row for row in table["steps"] if row["name"] == "candidate_power_analysis")
    features = engine.design_features(tmp_path, {"delivery_target": "ip_hardmacro"}, table)
    row = {**row, "when": "always", "tool": {
        **engine.choose_tool(row["tool"], features), "from": "producer"}}
    producer = command_row("producer")
    metrics = {"power__total__corner:nom_ff": 0.999}
    if watts is not None:
        metrics["power__total__corner:nom_tt"] = watts
    producer["checks"] = []
    producer["tool"]["command"][2] = (
        "import json,pathlib,sys; pathlib.Path(sys.argv[1]).write_text("
        + repr(json.dumps(metrics)) + ")")
    result = execute(tmp_path, [producer, row])["steps"][-1]
    assert result["status"] == status
    if statement != "< 5 mW":
        assert result["metrics"] == []
        observation = result["observations"][-1]
        assert observation["status"] == "NOT_APPLICABLE"
        assert observation["applicable"] is False
        return
    assert len(result["metrics"]) == 1
    check = result["metrics"][0]
    assert check["operator"] == "within_declared_bounds"
    assert check["limit"] == {"max": 0.005, "max_exclusive": True}
    assert check["unit"] == "W"
    assert check["source"]["line"] == 1
    assert "pad" in check["scope"].lower()


@pytest.mark.parametrize("milliwatts,watts", [("5", Decimal("0.005")),
                                           ("41.6", 0.0416), ("41.6", Decimal("0.0416"))])
def test_strict_power_ceiling_rejects_decimal_and_float_equality(tmp_path, milliwatts, watts):
    from flow_config import declared_power_checks
    docs = tmp_path / "input/docs"
    docs.mkdir(parents=True)
    (docs / "quality.md").write_text(
        f"Total power (including core power and pads) < {milliwatts} mW at TT.\n")
    checks = declared_power_checks(tmp_path, metrics={"power__total__corner:nom_tt": watts})
    assert len(checks) == 1 and checks[0].get("applicable") is not False
    measured = engine.measure(checks, {"power__total__corner:nom_tt": watts}, {}, {"always": True})
    assert measured[0]["status"] == "FAIL"
    assert engine.evaluate(engine.ToolResult(True, 0), measured) == "FAIL"


@pytest.mark.parametrize('adapter,name', [
    ('ip_release_docs', 'ip_release_views_and_documentation'),
    ('design_release', 'design_release')])
def test_view_snapshot_cannot_replace_the_ip_document_program(tmp_path, monkeypatch, adapter, name):
    import flow_native_adapters

    directory = tmp_path / 'steps' / name
    monkeypatch.setattr(engine.NativeChain, 'snapshot', lambda *args:
                        engine.ToolResult(True, 0, {'design__instance__count': 1}))
    snapshot = {'name': name, 'title': 'IP release views and documentation',
                'when': 'always', 'legacy_id': {}, 'checks': [],
                'tool': {'kind': 'snapshot', 'destination': 'exported', 'formats': {}}}
    assert execute(tmp_path, [snapshot])['steps'][0]['status'] == 'PASS'
    calls = []

    def produce(project, step, tool, route, **kwargs):
        calls.append(tool['adapter'])
        (step / 'IP_DATASHEET.md').write_text('Current native interface.')
        return {'ran': True, 'exit_code': 0, 'metrics': {'release_documents': 6},
                'reports': [str(step / 'IP_DATASHEET.md')]}

    monkeypatch.setattr(flow_native_adapters, 'execute', produce)
    row = {'name': name, 'title': 'IP release views and documentation',
           'when': 'always', 'legacy_id': {}, 'checks': [],
           'tool': {'kind': 'adapter', 'adapter': adapter}}
    report = execute(tmp_path, [row])
    assert calls == [adapter]
    assert (directory / 'IP_DATASHEET.md').is_file()
    assert report['steps'][0]['native_metrics']['release_documents'] == 6


@pytest.mark.parametrize('materialized_always', [False, True])
def test_unconditional_native_limits_need_no_materialized_feature(materialized_always):
    row = next(row for row in json.loads(engine.TABLE.read_text())['steps']
               if row['name'] == 'candidate_electromigration')
    features = {'ic': False, 'hard_ip': True}
    if materialized_always:
        features['always'] = True
    observed = engine.measure(row['checks'],
        {'em_violations': 1, 'em_worst_utilization_pct': 101, 'em_corners_above_pdk_basis': 0,
         'em_derated_worst_utilization_pct': 101, 'signal_em_violations': 1,
         'signal_em_derated_worst_utilization_pct': 101}, {}, features)
    assert [item['status'] for item in observed] == ['FAIL', 'FAIL', 'PASS', 'FAIL', 'FAIL', 'FAIL']
    assert [item['limit'] for item in observed] == [0, 100, 0, 100, 0, 100]


@pytest.mark.parametrize('features', [{'ic': True, 'hard_ip': False}, {'ic': False, 'hard_ip': True}])
def test_power_net_em_alone_leaves_the_row_not_measured(features):
    row = next(row for row in json.loads(engine.TABLE.read_text())['steps']
               if row['name'] == 'candidate_electromigration')
    supplies = {'em_violations': 0, 'em_worst_utilization_pct': 59.18, 'em_corners_above_pdk_basis': 0,
                'em_derated_worst_utilization_pct': 59.18}
    for signal, status in ((None, 'NOT_MEASURED'), (0, 'PASS'), (1, 'FAIL')):
        metrics = supplies if signal is None else {**supplies, 'signal_em_violations': signal,
            'signal_em_derated_worst_utilization_pct': 100 + signal}
        observed = engine.measure(row['checks'], metrics, {}, features)
        assert [item['status'] for item in observed] == ['PASS'] * 4 + [status] * 2
        assert engine.evaluate(engine.ToolResult(True, 0), observed) == status
    observed = engine.measure(row['checks'], supplies, {}, features)
    assert 'Signal-net electromigration is not measured' in observed[-2]['missing']


def test_em_corners_above_the_pdk_basis_leave_the_row_not_measured_with_the_reason():
    row = next(row for row in json.loads(engine.TABLE.read_text())['steps']
               if row['name'] == 'candidate_electromigration')
    observed = engine.measure(row['checks'], {'em_violations': 0, 'em_worst_utilization_pct': 25.35},
                              {}, {'ic': True, 'hard_ip': False})
    # No derating law for the hot corner: neither the basis check nor the derated result is measured.
    assert [item['status'] for item in observed] == ['PASS', 'PASS'] + ['NOT_MEASURED'] * 4
    assert 'temperature basis' in observed[2]['missing']
    assert engine.evaluate(engine.ToolResult(True, 0), observed) == 'NOT_MEASURED'


def test_unknown_feature_remains_an_explicit_input_error():
    with pytest.raises(KeyError, match='missing_feature'):
        engine.predicate('missing_feature', {})


@pytest.mark.parametrize("target,declared", [
    ("ip_hardmacro", "DIE"), ("shippable_gds", "HARDMACRO"), ("foundry_handoff", "HARDMACRO"),
])
def test_physical_window_cannot_reverse_the_owner_delivery(tmp_path, target, declared):
    name = "submission_and_implementation_interface"
    route = {"entry_step": name, "verify_through": name,
             "delivery_target": target, "input_contract": "structured"}
    path = tmp_path / "input/step_0_5ic_answers.json"
    engine.write_json(path, {"answers": {"deliverable": declared},
                             "answer_provenance": {"deliverable": {
                                 "answered_by": "owner", "citation": "Deliver a " + declared}}})
    with pytest.raises(ValueError, match="deliverable"):
        engine.run(tmp_path, route=route, from_name=name, to_name=name)
    assert not (tmp_path / "steps" / name / "result.json").exists()
    route["delivery_target"] = "ip_hardmacro" if declared == "HARDMACRO" else "shippable_gds"
    [row] = engine.run(tmp_path, route=route, from_name=name, to_name=name)["steps"]
    assert row["native_metrics"]["die_outputs_owed"] is (declared == "DIE")


@pytest.mark.parametrize("declared,route", [("DIE", "ip"), ("HARDMACRO", "ic")])
@pytest.mark.parametrize("start,end", [("--from", "--to"), ("--entry-step", "--exit-step")])
def test_physical_window_respects_declaration_without_answers(tmp_path, capsys, declared, route, start, end):
    import _tapeout_declaration as declaration
    from vibe_ic_one_shot_runner import main

    doc = declaration.blank_declaration()
    doc["answers"]["deliverable"] = declared
    doc["answer_provenance"] = {"deliverable": {"answered_by": "owner", "citation": "Deliver a " + declared}}
    engine.write_json(tmp_path / declaration.DECLARATION_REL, doc)
    if start == "--from":
        (tmp_path / "input/phase1_prompt.md").write_text("Build a synchronous counter.")
    name = "submission_and_implementation_interface"
    args = [str(tmp_path), start, name, end, name, "--route"]
    result = tmp_path / "steps" / name / "result.json"
    assert main([*args, route]) == 2
    assert f"conflicts with owner deliverable {declared}" in capsys.readouterr().err
    assert not result.exists()
    assert main([*args, "ic" if declared == "DIE" else "ip"]) == 0
    assert engine.read_json(result)["native_metrics"]["die_outputs_owed"] is (declared == "DIE")


@pytest.mark.parametrize("target,answer,terminal", [
    ("shippable_gds", "37", "design_release"),
    ("foundry_handoff", "38", "design_release"),
    ("ip_hardmacro", "37.5ip", "ip_release_views_and_documentation"),
    ("gds", "37", "stream_out"),
])
def test_default_delivery_route_selects_its_release_endpoint(tmp_path, target, answer, terminal):
    import task_nature_route as router
    route = router.route_decision_receipt(
        "Build a synchronous counter from the design documents.",
        nature="spec_generation", delivery_target=target)
    table = engine.read_json(engine.TABLE)
    features = engine.design_features(tmp_path, route, table)
    selected = engine.select_steps(table, route, features, None, None)
    assert route["answer_step"] == answer
    assert selected[-1]["name"] == terminal
    assert ("design_release" in {row["name"] for row in selected}) == (
        target in {"shippable_gds", "foundry_handoff"})


@pytest.mark.parametrize("boundary", ["37.5ic", "tapeout_precheck"])
def test_default_ic_release_preserves_explicit_precheck_window(tmp_path, boundary):
    import task_nature_route as router
    route = router.route_decision_receipt(
        "Build a synchronous counter from the design documents.",
        nature="spec_generation", delivery_target="shippable_gds")
    table = engine.read_json(engine.TABLE)
    features = engine.design_features(tmp_path, route, table)
    selected = engine.select_steps(table, route, features, boundary, boundary)
    assert [row["name"] for row in selected] == ["tapeout_precheck"]
    explicit = {**route, "entry_step": boundary, "verify_through": boundary}
    selected = engine.select_steps(table, explicit, features, None, None)
    assert [row["name"] for row in selected] == ["tapeout_precheck"]
    with pytest.raises(ValueError, match="outside the Router-selected window"):
        engine.select_steps(table, explicit, features, None, "38")


@pytest.mark.parametrize("native_status,code,expected", [
    ("PASS", 0, "PASS"), ("FAIL", 1, "FAIL"),
    ("NOT_MEASURED", 2, "NOT_MEASURED"),
])
def test_characterized_views_without_schematic_correlation_keep_native_verdict(
        tmp_path, native_status, code, expected):
    row = next(item for item in engine.read_json(engine.TABLE)["steps"]
               if item["name"] == "analog_characterized_views")
    metrics = {"block": {"native_measurement": "phase3/analog/block/a8_measurement.json"}}
    native = engine.ToolResult(True, code, metrics, native_steps=[{
        "name": "A17.block", "ran": True, "status": native_status, "exit_code": code}])
    result = engine.finish_step(tmp_path, row, row["tool"], native, {},
                                {"analog_physical": True}, elapsed=0)
    assert result["status"] == expected
    observation = next(item for item in result["observations"]
                       if item["metric"] == "postlayout_view_correlation")
    assert observation["status"] == "NOT_MEASURED"
    assert observation["values"] == {} and observation["limit"] is None
    assert "not measured: no pre-layout characterized view" in observation["reason"]
    assert result["metrics"] == []
    assert result["native_metrics"] == metrics


@pytest.mark.parametrize("bound,ratios,expected", [
    (None, {"rise.delay": 1.25, "fall.delay": 1.05}, "PASS"),
    ({"max": 1.1}, {"rise.delay": 1.05, "fall.delay": 1.02}, "PASS"),
    ({"max": 1.1}, {"rise.delay": 1.25, "fall.delay": 1.02}, "FAIL"),
    ({"max": 1.1}, {}, "NOT_MEASURED"),
])
def test_characterized_view_ratios_check_only_a_document_declared_limit(
        tmp_path, bound, ratios, expected):
    row = next(item for item in engine.read_json(engine.TABLE)["steps"]
               if item["name"] == "analog_characterized_views")
    if bound is not None:
        docs = tmp_path / "phase1/generated_docs"
        docs.mkdir(parents=True)
        (docs / "L5_ADI_SPEC.json").write_text(json.dumps({
            "analog_blocks": [{"specs": {"postlayout_view_correlation": bound}}]}))
    metrics = {f"postlayout_view_correlation.block.bit_out.{arc}": value
               for arc, value in ratios.items()}
    native = engine.ToolResult(True, 0, metrics, native_steps=[{
        "name": "A17.block", "ran": True, "status": "PASS", "exit_code": 0}])
    result = engine.finish_step(tmp_path, row, row["tool"], native, {},
                                {"analog_physical": True}, elapsed=0)
    assert result["status"] == expected
    observation = next(item for item in result["observations"]
                       if item["metric"] == "postlayout_view_correlation")
    assert observation["values"] == metrics
    assert observation["limit"] == bound
    assert result["native_metrics"] == metrics
    if bound is None:
        assert result["metrics"] == []
    else:
        assert result["metrics"]
        assert all(item["limit"] == bound for item in result["metrics"])


def test_characterized_views_remain_unselected_without_analog_macros(tmp_path):
    row = next(item for item in engine.read_json(engine.TABLE)["steps"]
               if item["name"] == "analog_characterized_views")
    result = execute(tmp_path, [row])
    assert result["selected"] == 0 and result["steps"] == []
    assert result["not_selected"][0]["name"] == "analog_characterized_views"


@pytest.mark.parametrize("ran,native_status,code,expected", [
    (True, "PASS", 0, "PASS"), (True, "FAIL", 1, "FAIL"),
    (True, "NOT_MEASURED", 2, "NOT_MEASURED"),
    (False, "NOT_MEASURED", None, "NOT_MEASURED"),
])
def test_layout_without_matching_measurement_keeps_native_verdict(
        tmp_path, ran, native_status, code, expected):
    row = next(item for item in engine.read_json(engine.TABLE)["steps"]
               if item["name"] == "analog_layout")
    metrics = {"block": {"layout": {"result": "OK", "common_centroid": [],
                                    "deviations": []}}}
    native = engine.ToolResult(ran, code, metrics, native_steps=[{
        "name": "A11.block", "ran": ran, "status": native_status, "exit_code": code}])
    result = engine.finish_step(tmp_path, row, row["tool"], native, {},
                                {"analog_physical": True, "ic": True}, elapsed=0)
    assert result["status"] == expected
    observation = next(item for item in result["observations"]
                       if item["metric"] == "matching_symmetry_guard_constraints")
    assert observation["status"] == "NOT_MEASURED"
    assert observation["values"] == {} and observation["limit"] is None
    assert "does not certify matching quality" in observation["reason"]
    assert result["metrics"] == []
    assert result["native_metrics"] == metrics


@pytest.mark.parametrize("bound,values,expected", [
    (None, {"pair1": 0.4, "pair2": 0.1}, "PASS"),
    ({"max": 0.5}, {"pair1": 0.4, "pair2": 0.1}, "PASS"),
    ({"max": 0.5}, {"pair1": 0.6, "pair2": 0.1}, "FAIL"),
    ({"max": 0.5}, {}, "NOT_MEASURED"),
])
def test_layout_matching_checks_only_a_document_declared_bound(tmp_path, bound, values, expected):
    row = next(item for item in engine.read_json(engine.TABLE)["steps"]
               if item["name"] == "analog_layout")
    if bound is not None:
        docs = tmp_path / "phase1/generated_docs"
        docs.mkdir(parents=True)
        (docs / "L9_CONSTRAINTS.json").write_text(json.dumps({
            "matching_symmetry_guard_constraints": bound}))
    metrics = {f"matching_symmetry_guard_constraints.block.{pair}": value
               for pair, value in values.items()}
    native = engine.ToolResult(True, 0, metrics, native_steps=[{
        "name": "A11.block", "ran": True, "status": "PASS", "exit_code": 0}])
    result = engine.finish_step(tmp_path, row, row["tool"], native, {},
                                {"analog_physical": True, "ic": True}, elapsed=0)
    assert result["status"] == expected
    observation = next(item for item in result["observations"]
                       if item["metric"] == "matching_symmetry_guard_constraints")
    assert observation["values"] == metrics and observation["limit"] == bound
    assert result["native_metrics"] == metrics
    if bound is None:
        assert result["metrics"] == []
    else:
        assert result["metrics"]
        assert all(item["limit"] == bound for item in result["metrics"])


def test_layout_remains_unselected_without_analog_macros(tmp_path):
    row = next(item for item in engine.read_json(engine.TABLE)["steps"]
               if item["name"] == "analog_layout")
    result = execute(tmp_path, [row])
    assert result["selected"] == 0 and result["steps"] == []
    assert result["not_selected"][0]["name"] == "analog_layout"


@pytest.mark.parametrize("case,workload,vectorless,expected", [
    ("workload_over_limit", {"nom_tt": .0064}, {"nom_tt": .0048}, ("FAIL", "PASS")),
    ("vectorless_over_limit", {"nom_tt": .004}, {"nom_tt": .008}, ("PASS", "PASS")),
    ("no_workload", {}, {"nom_tt": .008}, ("NOT_MEASURED", "FAIL")),
    ("wrong_corner", {"nom_ff": .004}, {"nom_tt": .008}, ("PASS", "FAIL")),
    ("changed_limit", {"nom_tt": .004}, {"nom_tt": .008}, ("PASS", "FAIL")),
    pytest.param("stale_other_netlist", {"nom_tt": .004}, {"nom_tt": .008},
                 ("PASS", "FAIL"), id="stale_other_netlist"),
    pytest.param("unfinished_row", {"nom_tt": .004}, {"nom_tt": .008},
                 ("NOT_MEASURED", "FAIL"), id="unfinished_row"),
    pytest.param("same_family_different_corner", {"nom_tt": .004}, {"nom_tt": .004, "max_tt": .008},
                 ("PASS", "FAIL"), id="same_family_different_corner"),
    pytest.param("unscoped_different_corner", {"nom_tt": .004}, {"nom_tt": .004, "nom_ff": .008},
                 ("PASS", "FAIL"), id="unscoped_different_corner"),
    ("different_state", {"nom_tt": .004}, {"nom_tt": .008}, ("PASS", "FAIL")),
    ("different_producer_state", {"nom_tt": .004}, {"nom_tt": .008}, ("NOT_MEASURED", "FAIL")),
    pytest.param("eco_same_path", {"nom_tt": .004}, {"nom_tt": .008},
                 ("PASS", "FAIL"), id="eco_same_path"),
    ("producer_overwritten", {"nom_tt": .004}, {"nom_tt": .008}, ("NOT_MEASURED", "FAIL")),
    ("producer_digest_unavailable", {"nom_tt": .004}, {"nom_tt": .008}, ("NOT_MEASURED", "FAIL")),
    pytest.param("missing_calls", {"nom_tt": .004}, {"nom_tt": .008},
                 ("NOT_MEASURED", "FAIL"), id="missing_calls"),
    pytest.param("during_direct_78", {"nom_tt": .004}, {"nom_tt": .008},
                 ("PASS", "FAIL"), id="during_direct_78"),
    # Expected limitation: the engine assumes a step's inputs stay fixed throughout its run.
    pytest.param("symlink_aba", {"nom_tt": .004}, {"nom_tt": .008},
                 ("PASS", "PASS"), id="symlink_aba"),
    pytest.param("missing_edit_flag", {"nom_tt": .004}, {"nom_tt": .008},
                 ("NOT_MEASURED", "FAIL"), id="missing_edit_flag"),
    pytest.param("prepared_refusal", {"nom_tt": .004}, {"nom_tt": .008},
                 ("NOT_MEASURED", "FAIL"), id="prepared_refusal"),
])
def test_declared_power_uses_qualified_workload_before_vectorless(
        tmp_path, monkeypatch, physical_step_table, case, workload, vectorless, expected):
    docs = tmp_path / "input/docs"
    docs.mkdir(parents=True)
    limit = docs / "power.md"
    scope = "" if case == "unscoped_different_corner" else " (TT)"
    limit.write_text(f"| total power{scope} | < 5 mW | sign-off |\n")
    config = {"STA_CORNERS": ["nom_tt", "max_tt", "nom_ff"]}
    producer, activity, candidate, gate, compliance = (physical_step_table["steps"][i - 1]
                                                      for i in (63, 77, 78, 105, 106))
    route = {"entry_step": producer["name"], "verify_through": compliance["name"],
             "delivery_target": "ip_hardmacro", "input_contract": "structured"}
    if case == "during_direct_78":
        direct = next(profile["tool"] for profile in candidate["tool"]["profiles"]
                      if profile["tool"].get("adapter") == "physical_state")
        physical_step_table["steps"][77] = candidate = {**candidate, "tool": direct}
    features = engine.design_features(tmp_path, route, physical_step_table)
    selected = {row["name"] for row in (producer, activity, candidate, gate, compliance)}
    select_steps = engine.select_steps
    monkeypatch.setattr(engine, "select_steps", lambda *args, **kwargs: [
        row for row in select_steps(*args, **kwargs) if row["name"] in selected])

    current, old = (tmp_path / f"{name}.v" for name in ("current", "old"))
    current.write_text("module dut(input a, output y); assign y = ~a; endmodule\n")
    old.write_text("module dut(input a, output y); assign y = a; endmodule\n")
    metric = "power__total__corner:"
    vector_metrics = {metric + corner: value for corner, value in vectorless.items()}
    producer_dir = tmp_path / "steps" / producer["name"]
    measured_netlist = old if case in {"different_producer_state", "prepared_refusal"} else current
    original_digest = hashlib.sha256(current.read_bytes()).hexdigest()
    state_netlist = current
    if case == "symlink_aba":
        state_netlist = tmp_path / "alias.v"
        state_netlist.symlink_to(current.name)
    producer_result = {"name": producer["name"], "tool_ran": True, "status": "PASS", "tool_exit_code": 0,
                       "native_steps": [{"name": name, "ran": True, "status": "PASS", "exit_code": 0}
                                        for name in producer["tool"]["steps"]],
                       "native_metrics": vector_metrics}
    repeat = producer["tool"]["repeat_while_changed"]
    controller = next(call for call in producer_result["native_steps"] if call["name"] == repeat["steps"][0])
    controller.update(reports=str(producer_dir / controller["name"].lower().replace(".", "_")),
                      metrics={repeat["metric"]: 0})
    if case != "missing_edit_flag":
        restart = repeat["restart_after"]
        edit = next(call for call in producer_result["native_steps"] if call["name"] == restart["producer"])
        edit["metrics"] = {restart["metric"]: 0}
    if case != "producer_digest_unavailable":
        producer_result["power_netlist_sha256"] = hashlib.sha256(measured_netlist.read_bytes()).hexdigest()
    if case == "missing_calls":
        sizing = next(call for call in producer_result["native_steps"] if call["name"] == "Vibeic.PostRouteSizing")
        sizing.update(status="FAIL", exit_code=1)
        producer_result["native_steps"].remove(sizing)
    sta_state = producer_dir / "openroad_stapostpnr" / "state_out.json"
    engine.write_json(sta_state, {"nl": str(measured_netlist), "metrics": vector_metrics})
    producer_result["reports"] = [str(sta_state)]
    engine.write_json(producer_dir / "result.json", producer_result)
    engine.write_json(producer_dir / "state_out.json", {"nl": str(measured_netlist)})
    if case in {"producer_overwritten", "producer_digest_unavailable"}:
        current.write_bytes(old.read_bytes())

    class Chain:
        def __init__(self, *args, **kwargs):
            self.config = config
            self.state = {"nl": str(state_netlist)}

        def prepare(self, **kwargs):
            return None

        def restore(self, directory):
            # Model the latest State, whose netlist may differ from the reused report producer.
            return None

        def preparation_result(self):
            # A resumed window's first row carries the State preparation's native calls.
            if case == "prepared_refusal" and not getattr(self, "prepared", False):
                self.prepared = True
                return engine.ToolResult(True, 0, native_steps=[
                    {"name": "Yosys.JsonHeader", "ran": True, "status": "PASS", "exit_code": 0}])
            return engine.ToolResult()

    monkeypatch.setattr(engine, "NativeChain", Chain)

    bytes_read = {}

    def native_activity(*args, state, **kwargs):
        if args and args[2].get("adapter") == "physical_state":
            current.write_bytes(old.read_bytes())
            bytes_read["candidate"] = Path(state["nl"]).read_bytes()
            return {"ran": True, "exit_code": 0, "metrics": vector_metrics}
        if case == "symlink_aba":
            state_netlist.unlink()
            state_netlist.symlink_to(old.name)
            bytes_read["workload"] = Path(state["nl"]).read_bytes()
            state_netlist.unlink()
            state_netlist.symlink_to(current.name)
        native = {"ran": bool(workload), "exit_code": 0 if workload else None,
                  "metrics": {metric + corner: value for corner, value in workload.items()},
                  "reports": [state["nl"]]}
        if case == "different_state":
            state["nl"] = str(old)
        return native

    monkeypatch.setattr("flow_native_adapters.execute", native_activity)
    finish_step = engine.finish_step

    def finish(*args, **kwargs):
        result = finish_step(*args, **kwargs)
        if result["name"] == activity["name"]:
            if case == "unfinished_row":
                result["status"] = "NOT_MEASURED"
            if case == "eco_same_path":
                current.write_bytes(old.read_bytes())
            if case == "changed_limit":
                limit.write_text("| total power (TT) | < 5.5 mW | sign-off |\n")
        return result

    monkeypatch.setattr(engine, "finish_step", finish)
    start = activity
    if case == "stale_other_netlist":
        stale = finish_step(tmp_path, activity, activity["tool"],
                            engine.ToolResult(**native_activity(state={"nl": str(old)})),
                            config, features, elapsed=0)
        assert stale["status"] == "PASS"
        engine.write_json(tmp_path / "steps" / activity["name"] / "result.json", stale)
        start = candidate

    report = engine.run(tmp_path, table=physical_step_table, route=route,
                        from_name=start["name"], to_name=compliance["name"])
    rows = {row["name"]: row for row in report["steps"]}
    first = stale if start == candidate else rows[activity["name"]]
    second = rows[candidate["name"]]
    assert (first["status"], second["status"]) == expected
    if case in {"different_producer_state", "producer_overwritten", "producer_digest_unavailable",
                "missing_calls", "missing_edit_flag"}:
        assert not first["tool_ran"] and first["native_metrics"] == {}
        assert "refusing activity power" in first["detail"]
    if case == "prepared_refusal":
        assert first["native_metrics"] == {} and "refusing activity power" in first["detail"]
    if case == "eco_same_path":
        assert first["power_netlist_sha256"] == original_digest
        assert first["power_netlist_sha256"] != hashlib.sha256(current.read_bytes()).hexdigest()
    if case == "during_direct_78":
        assert bytes_read["candidate"] == old.read_bytes() == current.read_bytes()
        assert "power_netlist_sha256" not in second
        assert first["power_netlist_sha256"] == original_digest
    if case == "symlink_aba":
        assert bytes_read["workload"] == old.read_bytes() != state_netlist.read_bytes()
        assert first["power_netlist_sha256"] == original_digest
    assert second["native_metrics"] == vector_metrics
    assert "vectorless" in second["detail"]
    overall = "PASS" if expected == ("PASS", "PASS") else "FAIL"
    assert (rows[gate["name"]]["status"], rows[compliance["name"]]["status"]) == (overall, overall)
    observations = {item["metric"]: item for item in second["observations"]
                    if item.get("power_basis") == "vectorless"}
    checks = {item["metric"]: item for item in second["metrics"] if item.get("power_basis") == "vectorless"}
    paired = case in {"workload_over_limit", "vectorless_over_limit",
                      "same_family_different_corner", "unscoped_different_corner", "symlink_aba"}
    nominal = metric + "nom_tt"
    assert set(observations) == ({nominal} if paired else set())
    assert set(checks) == set(vector_metrics) - set(observations)
    if paired:
        assert first["metrics"][0]["limit"] == {"max": 0.005, "max_exclusive": True}
        assert observations[nominal]["status"] == "OBSERVED"
        assert observations[nominal]["value"] == vectorless["nom_tt"]
    if case == "vectorless_over_limit":
        assert "outside the declared limit" in second["detail"]
        assert "Step 77 judged" in second["detail"]


@pytest.mark.parametrize("control", ["success", "limit_fail", "fallback", "missing", "truncated", "wrong_hash"])
def test_routed_activity_requires_adopted_route_state(tmp_path, control):
    producer = tmp_path / "steps/post_route_timing_repair"
    producer.mkdir(parents=True)
    netlist = tmp_path / "input.v"
    netlist.write_text("module example; endmodule\n")
    state = {"nl": str(netlist)}
    digest = engine.power_netlist_sha256(tmp_path, state)
    (producer / "state_out.json").write_text(json.dumps(state))
    result = {"tool_exit_code": 0, "status": "FAIL" if control == "limit_fail" else "PASS",
              "power_netlist_sha256": digest,
              "native_steps": [{"name": "Vibeic.PostRouteSizing", "ran": True,
                                "exit_code": 0, "status": "PASS"},
                               {"name": "OpenROAD.STAPostPNR", "ran": True,
                                "exit_code": 0, "status": "PASS"}]}
    if control == "fallback":
        # Even a later STA call on the fallback netlist is not adoption.
        result["native_steps"][0].update(exit_code=1, status="FAIL")
    if control == "wrong_hash":
        result["power_netlist_sha256"] = "0" * 64
    if control != "missing":
        (producer / "result.json").write_text("{" if control == "truncated" else json.dumps(result))
    tool = {"steps": ["Vibeic.PostRouteSizing", "OpenROAD.STAPostPNR"]}
    assert engine.routed_activity_input(tmp_path, digest, tool) == (control in {"success", "limit_fail"})
    (producer / "native").mkdir()
    old = tmp_path / "gone"
    (producer / "native/config.json").write_text(json.dumps({"DESIGN_DIR": str(old)}))
    (producer / "state_out.json").write_text(json.dumps({"nl": str(old / "input.v")}))
    assert engine.routed_activity_input(tmp_path, digest, tool) == (control in {"success", "limit_fail"})


@pytest.mark.parametrize("prefix", ["preparation", "unconfigured", "failed", "plan_step", "after_start"])
def test_routed_activity_accepts_resumed_window_preparation(tmp_path, prefix):
    # A window resumed at the repair row records its State preparation ahead of the row's plan.
    producer = tmp_path / "steps/post_route_timing_repair"
    netlist = tmp_path / "routed.v"
    netlist.write_text("module mark; endmodule\n")
    state = {"nl": str(netlist)}
    digest = engine.power_netlist_sha256(tmp_path, state)
    tool = {"steps": ["Vibeic.PostRouteSizing", "OpenROAD.STAPostPNR"]}

    def call(name, **changes):
        return {"name": name, "ran": True, "exit_code": 0, "status": "PASS", **changes}

    preparation = [call(name) for name in ("Yosys.JsonHeader", "Yosys.Synthesis",
                                           "OpenROAD.ReportDesignArea", "KLayout.SealRing (PDK footprint)")]
    if prefix == "unconfigured":
        preparation.append({"name": "Native configuration", "ran": False, "exit_code": None,
                            "status": "NOT_MEASURED"})
    if prefix == "failed":
        preparation[2].update(exit_code=1, status="FAIL")
    if prefix == "plan_step":
        preparation.append(call("OpenROAD.STAPostPNR"))
    calls = [*preparation, *(call(name) for name in tool["steps"])]
    if prefix == "after_start":
        calls = [calls[4], *preparation, *calls[5:]]
    engine.write_json(producer / "state_out.json", state)
    engine.write_json(producer / "result.json", {"tool_exit_code": 0, "status": "PASS",
        "power_netlist_sha256": digest, "native_steps": calls})
    assert engine.routed_activity_input(tmp_path, digest, tool) == (prefix == "preparation")


_PLACED_PIN = ("- io + NET io + DIRECTION OUTPUT + USE SIGNAL\n"
               "  + LAYER met2 ( 0 0 ) ( 300 300 ) + FIXED ( 0 1000 ) N ;\n")


@pytest.mark.parametrize("override,fixed_boundary", [
    pytest.param(None, False, id="None"),
    pytest.param({"*_tt": ["custom-pad.lib"]}, False, id="override1"),
    pytest.param({}, False, id="override2"),
    pytest.param(None, True, id="wrapper-inherited"),
    pytest.param({"*_tt": ["custom-pad.lib"]}, True, id="wrapper-override"),
    pytest.param({}, True, id="wrapper-empty"),
])
def test_padless_ip_drops_only_inherited_pad_liberty(tmp_path, monkeypatch, override, fixed_boundary):
    from types import ModuleType, SimpleNamespace
    import flow_config

    class Config(dict):
        def copy(self, **changes):
            return type(self)({**self, **changes})

        def to_raw_dict(self):
            return dict(self)

    defaults = Config(DESIGN_NAME="core", DESIGN_DIR=str(tmp_path),
                      PAD_LIBS={"*_tt": ["pdk-pad.lib"]}, STA_CORNERS=["nom_tt", "min_ss"],
                      MACROS={"child": {"lib": {"*": ["child.lib"]}}})
    if override is not None:
        engine.write_json(tmp_path / "work/flow/native_overrides.json", {"PAD_LIBS": override})
    for name in ("librelane", "librelane.state", "librelane.common"):
        monkeypatch.setitem(sys.modules, name, ModuleType(name))
    sys.modules["librelane.state"].State = dict
    sys.modules["librelane.common"].Toolbox = lambda _: None
    monkeypatch.setattr(engine.vibeic_temp, "current_run", lambda: tmp_path)
    monkeypatch.setattr(flow_config, "build_native_config", lambda *a, **kw: defaults)
    monkeypatch.setattr(flow_config, "create_native_flow",
                        lambda kind, config, **kw: SimpleNamespace(config=config, kind=kind))
    route = "shippable_gds" if fixed_boundary else "ip_hardmacro"
    chain = engine.NativeChain(tmp_path, {"delivery_target": route}, pdk="sky130A")
    if fixed_boundary:
        template = tmp_path / "fixed.def"
        template.write_text(f"DESIGN core ;\nPINS 1 ;\n{_PLACED_PIN}END PINS\nEND DESIGN\n")
        chain.fixed_pinout_template = str(template)
    chain.initialize()
    assert chain.owner.kind == "Classic"
    assert chain.config.get("FP_DEF_TEMPLATE") == chain.fixed_pinout_template
    assert chain.config["PAD_LIBS"] == ({} if override is None else override)
    assert chain.config["STA_CORNERS"] == defaults["STA_CORNERS"]
    assert chain.config["MACROS"] == defaults["MACROS"]


@pytest.mark.parametrize("design_name,def_top,own_ring,uses_parent_pins,unusable", [
    ("top", "top", False, True, False),
    (None, "top", False, True, False),
    ("top", "top", True, False, False),
    ("child", "child", False, False, False),
    (None, "child", False, False, False),
    ("top", "child", False, False, True),
    ("top", None, False, False, True),
    ("top", "", False, False, True),
    ("top", "truncated", False, False, True),
])
def test_floorplan_uses_the_chip_ring_unless_the_parent_fixes_the_top_pins(
        tmp_path, design_name, def_top, own_ring, uses_parent_pins, unusable):
    from _tapeout_declaration import SELF_TAPEOUT_REL

    inputs = tmp_path / "input/design_src"
    config = {"FP_DEF_TEMPLATE": "dir::fixed.def"}
    if design_name:
        config["DESIGN_NAME"] = design_name
    engine.write_json(inputs / "config.json", config)
    template = inputs / "fixed.def"
    if def_top is not None:
        pin = _PLACED_PIN if design_name else _PLACED_PIN.replace("FIXED", "PLACED")
        template.write_text(
            "DESIGN top ;\n" if def_top == "truncated" else
            f"VERSION 5.8 ;\nDESIGN {def_top} ;\nPINS 1 ;\n{pin}END PINS\nEND DESIGN\n"
            if def_top else "")
    if own_ring:
        declaration = tmp_path / SELF_TAPEOUT_REL
        declaration.parent.mkdir(parents=True, exist_ok=True)
        declaration.write_text("Self tapeout\n")
    table = engine.read_json(engine.TABLE)
    route = {"delivery_target": "shippable_gds", "top_name": "top"}
    features = engine.design_features(tmp_path, route, table)
    tool = next(row["tool"] for row in table["steps"] if row["name"] == "die_floorplan_and_macros")
    assert features["ic"]
    assert features["fixed_pinout_wrapper"] == uses_parent_pins
    assert features.get("fixed_pinout_template") == (str(template) if uses_parent_pins else None)
    assert bool(features.get("fixed_pinout_template_error")) == unusable
    assert ("OpenROAD.PadRing" in engine.choose_tool(tool, features)["steps"]) == (not uses_parent_pins)


def _parent_slot(project, slot="top"):
    engine.write_json(project / "input/submission_template/provider_target.json",
                      {"provider": "ChipFoundry", "technical_target": {"slot": slot}})


@pytest.mark.parametrize("package", [{}, {"package_type": "QFN"}])
def test_hard_macro_own_package_keeps_interface_and_declared_model(tmp_path, package):
    engine.write_json(tmp_path / "phase1/generated_docs/L1_DATASHEET.json",
                      {"package_declared": True, "package_info": package})
    table = engine.read_json(engine.TABLE)
    features = engine.design_features(tmp_path, {"delivery_target": "ip_hardmacro"}, table)
    selected = {row["name"] for row in table["steps"] if engine.predicate(row["when"], features)}
    assert {"package_load_and_test_interface_feasibility", "package_and_test_readiness"} <= selected
    assert "package_and_external_load_electrical_models" in selected


@pytest.mark.parametrize("own", [None, "ring", "package_declared", "package_interface", "package_model_required", "package_model", "bounds", "malformed_bounds", "local_type"])
def test_the_parent_chip_owns_the_package_of_a_top_with_fixed_pins(tmp_path, own):
    """A proven parent interface delegates only when the top has no local package obligation."""
    from _tapeout_declaration import SELF_TAPEOUT_REL
    from flow109_package_electrical import BOUNDS

    inputs = tmp_path / "input/design_src"
    engine.write_json(inputs / "config.json", {"DESIGN_NAME": "top", "FP_DEF_TEMPLATE": "dir::fixed.def", "VERILOG_FILES": ["dir::rtl/top.v"]})
    (inputs / "rtl").mkdir()
    (inputs / "rtl/top.v").write_text("module top(output pin); assign pin = 1'b0; endmodule\n")
    (inputs / "fixed.def").write_text(
        f"VERSION 5.8 ;\nDESIGN top ;\nPINS 1 ;\n{_PLACED_PIN}END PINS\nEND DESIGN\n")
    _parent_slot(tmp_path)
    layer = {"package_info": None, "no_package_in_input": True}
    if own in ("ring", "package_declared", "local_type"):
        layer = {"package_info": {"package_type": "WLCSP"}}
    if own in ("package_declared", "package_interface", "package_model_required"):
        layer[own] = True
    elif own == "package_model":
        layer[own] = {"model": "package.sp"}
    elif own == "bounds":
        engine.write_json(tmp_path / BOUNDS, {
            "top": "top", "approval": {"status": "APPROVED", "authority": "requirements_owner"},
            "scope": {"basis": "provided_lumped_rlc", "thermal_required": False,
                      "full_wave_required": False, "other_signal_requirements": []},
            "cases": [{"id": "lead", "limits": {"Rseries": {"min": 9, "max": 11}},
                       "units": {"Rseries": "ohm"}}]})
    elif own == "malformed_bounds":
        target = tmp_path / BOUNDS
        target.parent.mkdir(parents=True)
        target.write_text("not JSON")
    elif own == "ring":
        declaration = tmp_path / SELF_TAPEOUT_REL
        declaration.parent.mkdir(parents=True, exist_ok=True)
        declaration.write_text("Self tapeout\n")
    engine.write_json(tmp_path / "phase1/generated_docs/L1_DATASHEET.json", layer)
    table = engine.read_json(engine.TABLE)
    sources = {}
    features = engine.design_features(tmp_path, {"delivery_target": "shippable_gds", "top_name": "top"},
                                      table, sources=sources)
    assert features["fixed_pinout_wrapper"] is (own != "ring")
    selected = {row["name"] for row in table["steps"] if engine.predicate(row["when"], features)}
    pads = {"package_load_and_test_interface_feasibility", "package_and_test_readiness"}
    model = "package_and_external_load_electrical_models"
    assert pads & selected == (pads if own else set())
    assert (model in selected) is (own in ("ring", "package_declared", "package_model_required", "package_model", "malformed_bounds", "local_type"))
    assert features["parent_checks_pad_esd"] is (own is None)
    assert {"final_physical_verification", "final_perc_esd_and_latch_up", "tapeout_precheck"} <= selected
    if not own:
        assert "input/design_src/config.json" in sources["package_interface"]


@pytest.mark.parametrize("fixed,provider,slot,finished", [
    (True, "ChipFoundry", "other", False), (True, "ChipFoundry", None, False),
    (True, "ChipFoundry", "top", True),       # the shuttle's own chip assembly adds the ring and the fill
    (True, "ihp", "top", False),              # this shuttle's checklist leaves both to the submitter
    (True, "wafer.space", "top", False), (True, None, "top", False),
    (False, "ChipFoundry", "top", False),     # a chip with its own pins owns its die edge
])
def test_the_ring_and_fill_leave_a_fixed_top_only_when_the_shuttle_adds_them(tmp_path, fixed, provider, slot, finished):
    inputs = tmp_path / "input/design_src"
    engine.write_json(inputs / "config.json", {"DESIGN_NAME": "top", **(
        {"FP_DEF_TEMPLATE": "dir::fixed.def"} if fixed else {})})
    (inputs / "fixed.def").write_text(
        f"VERSION 5.8 ;\nDESIGN top ;\nPINS 1 ;\n{_PLACED_PIN}END PINS\nEND DESIGN\n")
    if provider:
        engine.write_json(tmp_path / "input/submission_template/provider_target.json",
                          {"provider": provider, "technical_target": {"slot": slot}})
    table, sources = engine.read_json(engine.TABLE), {}
    features = engine.design_features(tmp_path, {"delivery_target": "shippable_gds", "top_name": "top"},
                                      table, sources=sources)
    assert features["fixed_pinout_wrapper"] is fixed
    selected = {row["name"] for row in table["steps"] if engine.predicate(row["when"], features)}
    finishing = {"seal_ring_and_die_identification", "metal_density_fill"}
    assert finishing & selected == (set() if finished else finishing)
    assert {"finishing_geometry_fidelity", "final_physical_verification", "tapeout_precheck"} <= selected
    if finished:  # the reason names both contracts: who adds them, and that the top's edge is the parent's
        assert "scripts/compositor.py" in sources["parent_finishes_die"]
        assert "scripts/generate_fill.py" in sources["parent_finishes_die"]
        assert "input/design_src/config.json" in sources["parent_finishes_die"]


@pytest.mark.parametrize("obligation", ["perc", "esd", "pad_config", "pad_libs"])
def test_parent_slot_does_not_remove_local_esd_obligations(tmp_path, obligation):
    _parent_slot(tmp_path)
    inputs = tmp_path / "input/design_src"
    config = {"DESIGN_NAME": "top", "FP_DEF_TEMPLATE": "dir::fixed.def"}
    if obligation == "pad_config":
        config["PAD_SOUTH"] = ["u_io"]
    if obligation == "pad_libs":
        engine.write_json(tmp_path / "work/flow/native_overrides.json", {"PAD_LIBS": {"*": ["io.lib"]}})
    engine.write_json(inputs / "config.json", config)
    (inputs / "fixed.def").write_text(f"DESIGN top ;\nPINS 1 ;\n{_PLACED_PIN}END PINS\nEND DESIGN\n")
    if obligation in ("perc", "esd"):
        engine.write_json(tmp_path / "phase1/generated_docs/L25_RELIABILITY.json",
                          {"requires_perc": True} if obligation == "perc" else
                          {"unmeasured_obligations": [{"subject": "ESD"}]})
    table = engine.read_json(engine.TABLE)
    features = engine.design_features(tmp_path, {"delivery_target": "shippable_gds", "top_name": "top"}, table)
    row = next(row for row in table["steps"] if row["name"] == "final_perc_esd_and_latch_up")
    assert "VibeIC.EsdTopology" in engine.choose_tool(row["tool"], features)["steps"]
    assert "final_esd_topology_errors" in {m["metric"] for m in engine.measure(row["checks"], {}, {}, features)}
    if obligation.startswith("pad_"):
        assert features["package_interface"]


@pytest.mark.parametrize("local_package", [False, True])
@pytest.mark.parametrize("fixed,slot,pads,parent", [
    (False, None, False, False), (True, None, True, False),
    (True, None, False, False), (True, "other", False, False),
    (True, "top", True, False), (True, "top", False, False),
    (True, "top", "rtl", False), (True, "top", "core", True),
    (True, "top", "array", False), (True, "top", "indexed", False),
    (True, "top", "nested", False), (True, "top", "external", False),
    (True, "top", "preprocessor", False), (True, "top", "missing", False),
    (True, "top", "omitted", False), (True, "top", "duplicate", False),
    (True, "top", "malformed", False),
])
def test_final_perc_checks_pad_protection_only_where_the_top_has_pads(tmp_path, fixed, slot, pads, parent, local_package):
    inputs = tmp_path / "input/design_src"
    config = {"DESIGN_NAME": "top"}
    if fixed:
        config["FP_DEF_TEMPLATE"] = "dir::fixed.def"
    if isinstance(pads, str):
        config["VERILOG_FILES"] = ["dir::rtl/top.v"]
        (inputs / "rtl").mkdir(parents=True)
        logic = {
            "core": "assign pin = 1'b0;",
            "rtl": "IO_PAD u_io (.PAD(pin));",
            "array": "IO_PAD u_io [1:0] (.PAD({pin, pin}));",
            "indexed": "localparam [1:0] MASK = 2; IO_PAD u_io [MASK[1]:0] (.PAD({pin, pin}));",
            "nested": "child u_child (.out(pin));",
            "external": "unknown_cell u_io (pin);",
            "preprocessor": "`include \"pads.vh\"\nassign pin = 1'b0;",
            "missing": "assign pin = 1'b0;",
            "omitted": "IO_PAD a(pin), b(pin);",
            "duplicate": "assign pin = 1'b0;",
            "malformed": "assign pin = 1'b0;",
        }[pads]
        (inputs / "rtl/top.v").write_text(
            f"module top(output pin); {logic} endmodule\n"
            "module child(output out); IO_PAD u_io (out); endmodule\n"
            "module IO_PAD(inout PAD); endmodule\n")
        if pads == "missing":
            config["VERILOG_FILES"].append("dir::rtl/missing.v")
        if pads in ("duplicate", "malformed"):
            config["VERILOG_FILES"].append("dir::rtl/extra.v")
            (inputs / "rtl/extra.v").write_text(
                "module top(output pin); IO_PAD x(pin); endmodule" if pads == "duplicate" else "module broken(")
    engine.write_json(inputs / "config.json", config)
    components = "COMPONENTS 1 ;\n- u_pad IO_PAD + FIXED ( 0 0 ) N ;\nEND COMPONENTS\n" if pads is True else ""
    (inputs / "fixed.def").write_text(
        f"VERSION 5.8 ;\nDESIGN top ;\n{components}PINS 1 ;\n{_PLACED_PIN}END PINS\nEND DESIGN\n")
    if slot:
        _parent_slot(tmp_path, slot)
    if local_package:
        engine.write_json(tmp_path / "phase1/generated_docs/L1_DATASHEET.json",
                          {"package_info": {"package_type": "QFN"}})
    table = engine.read_json(engine.TABLE)
    features = engine.design_features(tmp_path, {"delivery_target": "shippable_gds", "top_name": "top"}, table)
    row = next(row for row in table["steps"] if row["name"] == "final_perc_esd_and_latch_up")
    inherited = parent and not local_package
    assert engine.predicate(row["when"], features)
    steps = engine.choose_tool(row["tool"], features)["steps"]
    assert steps[:3] == ["VibeIC.ElectricalRules", "VibeIC.PercGeometry", "VibeIC.LatchupRules"]
    assert ("VibeIC.EsdTopology" in steps) is (not inherited)
    judged = {item["metric"]: item["status"] for item in engine.measure(row["checks"], {}, {}, features)}
    assert ("final_esd_topology_errors" in judged) is (not inherited)
    # Everything else the row judges stays, and stays unmeasured without its native report.
    assert {"final_perc_latchup_errors", "cvc_electrical_errors",
            "cvc_overvoltage_errors_at_declared_max_supply"} <= judged.keys()
    assert set(judged.values()) == {"NOT_MEASURED"}
    selected = {row["name"] for row in table["steps"] if engine.predicate(row["when"], features)}
    package = {"package_load_and_test_interface_feasibility", "package_and_test_readiness",
               "package_and_external_load_electrical_models"}
    if local_package:
        assert selected & package == package
    elif inherited:
        assert not selected & package
    else:
        assert "package_load_and_test_interface_feasibility" in selected


@pytest.mark.parametrize('overrides,delegates', [
    ({}, True), ({"CLOCK_PERIOD": 10}, True),
    ({"DESIGN_NAME": "other"}, False), ({"VERILOG_FILES": ["elsewhere.v"]}, False),
    ({"VERILOG_INCLUDE_DIRS": ["elsewhere"]}, False), ({"FP_DEF_TEMPLATE": "different.def"}, False),
    ({"MACROS": {"io": {"gds": ["io.gds"]}}}, False),
    ({"EXTRA_GDS_FILES": ["io.gds"]}, False), ({"EXTRA_LEFS": ["io.lef"]}, False),
    ({"SYNTH_PARAMETERS": ["PAD=1"]}, False),
])
def test_parent_slot_native_source_overrides_do_not_waive_local_verification(tmp_path, overrides, delegates):
    _parent_slot(tmp_path)
    inputs = tmp_path / "input/design_src"
    engine.write_json(inputs / "config.json", {
        "DESIGN_NAME": "top", "FP_DEF_TEMPLATE": "dir::fixed.def", "VERILOG_FILES": ["dir::rtl/top.v"]})
    (inputs / "fixed.def").write_text(f"DESIGN top ;\nPINS 1 ;\n{_PLACED_PIN}END PINS\nEND DESIGN\n")
    (inputs / "rtl").mkdir()
    (inputs / "rtl/top.v").write_text("module top(output pin); assign pin = 1'b0; endmodule\n")
    engine.write_json(tmp_path / "work/flow/native_overrides.json", overrides)
    engine.write_json(tmp_path / "phase1/generated_docs/L1_DATASHEET.json",
                      {"fields": {"package_info": None, "no_package_in_input": True}})
    table = engine.read_json(engine.TABLE)
    features = engine.design_features(tmp_path, {"delivery_target": "shippable_gds", "top_name": "top"}, table)
    assert features["parent_checks_pad_esd"] is delegates
    assert features["parent_finishes_die"] is delegates
    row = next(row for row in table["steps"] if row["name"] == "final_perc_esd_and_latch_up")
    assert ("VibeIC.EsdTopology" in engine.choose_tool(row["tool"], features)["steps"]) is not delegates


@pytest.mark.parametrize("case,delegates", [
    ("pin_only", True), ("explicit_zero_components", True),
    ("inline_components", False), ("pad_other_field", False),
    ("esd_explicit_false", False), ("earlier_perc_true", False), ("non_digital", False),
])
def test_parent_slot_preserves_local_physical_indications(tmp_path, case, delegates):
    _parent_slot(tmp_path)
    inputs = tmp_path / "input/design_src"
    config = {"DESIGN_NAME": "top", "FP_DEF_TEMPLATE": "dir::fixed.def",
              "VERILOG_FILES": ["dir::rtl/top.v"]}
    if case == "pad_other_field":
        # A declared pad-specific field beyond the former hardcoded list.
        config["PAD_BONDPAD_NAME"] = None
    engine.write_json(inputs / "config.json", config)
    (inputs / "rtl").mkdir()
    (inputs / "rtl/top.v").write_text("module top(output pin); assign pin = 1'b0; endmodule\n")
    components = (" COMPONENTS 1 ;\n- u_pad IO_PAD + FIXED ( 0 0 ) N ;\nEND COMPONENTS"
                  if case == "inline_components" else
                  " COMPONENTS 0 ;\nEND COMPONENTS" if case == "explicit_zero_components" else "")
    (inputs / "fixed.def").write_text(
        f"DESIGN top ;{components}\nPINS 1 ;\n{_PLACED_PIN}END PINS\nEND DESIGN\n")
    if case == "esd_explicit_false":
        engine.write_json(tmp_path / "phase1/generated_docs/L25_RELIABILITY.json",
                          {"requires_perc": False, "unmeasured_obligations": [{"subject": "ESD"}]})
    elif case == "non_digital":
        engine.write_json(tmp_path / "phase1/generated_docs/L9_RTL.json", {"has_digital": False})
    elif case == "earlier_perc_true":
        engine.write_json(tmp_path / "phase1/generated_docs/L24_SIGNOFF.json", {"requires_perc": True})
        engine.write_json(tmp_path / "phase1/generated_docs/L25_RELIABILITY.json", {"requires_perc": False})
    table = engine.read_json(engine.TABLE)
    sources = {}
    features = engine.design_features(tmp_path, {"delivery_target": "shippable_gds", "top_name": "top"},
                                      table, sources=sources)
    assert features["parent_finishes_die"]
    assert features["requires_perc"]
    assert features["parent_checks_pad_esd"] is delegates
    row = next(r for r in table["steps"] if r["name"] == "final_perc_esd_and_latch_up")
    assert ("VibeIC.EsdTopology" in engine.choose_tool(row["tool"], features)["steps"]) is not delegates
    judgments = {m["metric"]: m for m in engine.measure(row["checks"], {}, {}, features)}
    assert judgments["final_perc_latchup_errors"]["status"] == "NOT_MEASURED"
    if not delegates:
        assert judgments["final_esd_topology_errors"]["status"] == "NOT_MEASURED"
    if case in {"esd_explicit_false", "earlier_perc_true"}:
        assert "L25_RELIABILITY.json" in sources["parent_checks_pad_esd"] or "L24_SIGNOFF.json" in sources["parent_checks_pad_esd"]


def test_parent_finishing_does_not_erase_declared_seal_clearance(tmp_path):
    engine.write_json(tmp_path / "phase1/generated_docs/L9_PHYSICAL.json",
                      {"seal_core_clearance": {"min": 7.0}})
    features = {"ic": True, "physical": True, "owner_die": True, "parent_finishes_die": True}
    row = next(r for r in engine.read_json(engine.TABLE)["steps"] if r["name"] == "finishing_geometry_fidelity")
    native = engine.ToolResult(True, 0, {"unexplained_stream_xor": 0})
    observations, declared = engine.report_observations(row, tmp_path, native, {}, features, tmp_path)
    bound, = [o for o in observations if o["metric"] == "seal_core_clearance"]
    assert bound["status"] == "NOT_MEASURED" and bound["limit"] == {"min": 7.0}
    check, = engine.measure(declared, native.metrics, {}, features, tmp_path)
    assert check["metric"] == "seal_core_clearance" and check["status"] == "NOT_MEASURED"
    assert engine.measure(row["checks"], native.metrics, {}, features, tmp_path)[0]["status"] == "PASS"


def test_parent_slot_with_explicit_local_package_interface_keeps_esd(tmp_path):
    _parent_slot(tmp_path)
    inputs = tmp_path / "input/design_src"
    engine.write_json(inputs / "config.json", {
        "DESIGN_NAME": "top", "FP_DEF_TEMPLATE": "dir::fixed.def", "VERILOG_FILES": ["dir::rtl/top.v"]})
    (inputs / "fixed.def").write_text(f"DESIGN top ;\nPINS 1 ;\n{_PLACED_PIN}END PINS\nEND DESIGN\n")
    (inputs / "rtl").mkdir()
    (inputs / "rtl/top.v").write_text("module top(output pin); assign pin = 1'b0; endmodule\n")
    engine.write_json(tmp_path / "phase1/generated_docs/L1_DATASHEET.json", {"package_interface": True})
    table = engine.read_json(engine.TABLE)
    features = engine.design_features(tmp_path, {"delivery_target": "shippable_gds", "top_name": "top"}, table)
    assert features["package_interface"]
    assert not features["parent_checks_pad_esd"]


_CLASSIC = {"meta": {"version": 2, "flow": "Classic"}, "DESIGN_NAME": "top"}


def _declared_core_top(project):
    engine.write_json(project / "phase1/generated_docs/L9_INTEGRATION_SPEC.json", {"top_module": "top"})
    rtl = project / "phase2/stage1/rtl"
    rtl.mkdir(parents=True)
    (rtl / "top.v").write_text("module top(); endmodule\n")


@pytest.mark.parametrize("source", ["input/librelane.json", "work/flow/native_overrides.json"])
def test_explicit_pad_views_keep_the_chip_ring(tmp_path, source):
    engine.write_json(tmp_path / "input/librelane.json", _CLASSIC)
    engine.write_json(tmp_path / source, {**engine.read_json(tmp_path / source), "PAD_LIBS": {"*": ["pads.lib"]}})
    _declared_core_top(tmp_path)
    route = {"delivery_target": "shippable_gds", "top_name": "top", "pdk": "nangate45"}
    table = engine.read_json(engine.TABLE)
    features = engine.design_features(tmp_path, route, table, pdk=route["pdk"])
    assert not features["core_only_die"]
    floorplan = next(row["tool"] for row in table["steps"] if row["name"] == "die_floorplan_and_macros")
    assert "OpenROAD.PadRing" in engine.choose_tool(floorplan, features)["steps"]


@pytest.mark.parametrize("cli,override", [("sky130A", None), (None, "sky130A")])
def test_explicit_pad_views_follow_native_platform(tmp_path, cli, override):
    engine.write_json(tmp_path / "input/librelane.json", _CLASSIC)
    engine.write_json(tmp_path / "phase1/generated_docs/L19_CONSTRAINTS_PDK.json",
                      {"fields": {"pdk_target": "nangate45"}})
    if override:
        engine.write_json(tmp_path / "work/flow/native_overrides.json", {"PDK": override})
    _declared_core_top(tmp_path)
    route = {"delivery_target": "shippable_gds", "top_name": "top"}
    features = engine.design_features(tmp_path, route, engine.read_json(engine.TABLE),
                                      **({"pdk": cli} if cli else {}))
    assert not features["core_only_die"]


def test_explicit_pad_views_ignore_archived_constraints(tmp_path):
    engine.write_json(tmp_path / "input/librelane.json", _CLASSIC)
    docs = tmp_path / "phase1/generated_docs"
    engine.write_json(docs / "L19_ARCHIVE.json", {"fields": {"pdk_target": "nangate45"}})
    engine.write_json(docs / "L19_CONSTRAINTS_PDK.json", {"fields": {"pdk_target": "sky130A"}})
    _declared_core_top(tmp_path)
    route = {"delivery_target": "shippable_gds", "top_name": "top"}
    assert not engine.design_features(tmp_path, route, engine.read_json(engine.TABLE))["core_only_die"]


def test_explicit_pad_views_ignore_archived_child(tmp_path):
    engine.write_json(tmp_path / "input/librelane.json", {**_CLASSIC, "DESIGN_NAME": "child"})
    docs = tmp_path / "phase1/generated_docs"
    engine.write_json(docs / "L9_ARCHIVE.json", {"top_module": "child"})
    engine.write_json(docs / "L9_INTEGRATION_SPEC.json", {"top_module": "top"})
    route = {"delivery_target": "shippable_gds"}
    table = engine.read_json(engine.TABLE)
    assert not engine.design_features(tmp_path, route, table, pdk="nangate45")["core_only_die"]
    rtl = tmp_path / "phase2/stage1/rtl"
    rtl.mkdir(parents=True)
    (rtl / "top.v").write_text("module child(); endmodule\nmodule top(); child u(); endmodule\n")
    route = {"delivery_target": "shippable_gds"}
    table = engine.read_json(engine.TABLE)
    features = engine.design_features(tmp_path, route, table, pdk="nangate45")
    assert not features["core_only_die"]


@pytest.mark.parametrize("config,pdk,own_ring,core_only", [
    (_CLASSIC, "nangate45", False, True),
    (_CLASSIC, "nangate45", True, False),
    (_CLASSIC, "sky130A", False, False),
    (_CLASSIC, "gf180mcuD", False, False),
    (_CLASSIC, "asap7", False, False),
    (_CLASSIC, None, False, False),
    ({**_CLASSIC, "DESIGN_NAME": "child"}, "nangate45", False, False),
    ({**_CLASSIC, "meta": {"version": 2, "flow": "Chip"}}, "nangate45", False, False),
    ({"DESIGN_NAME": "top"}, "nangate45", False, False),
    (None, "nangate45", False, False),
])
def test_only_a_platform_without_io_cells_builds_a_classic_die(tmp_path, monkeypatch, config, pdk, own_ring, core_only):
    import flow_config
    from _tapeout_declaration import SELF_TAPEOUT_REL

    if config is not None:
        engine.write_json(tmp_path / "input/librelane.json", config)
    engine.write_json(tmp_path / "phase1/generated_docs/L19_CONSTRAINTS_PDK.json", {"fields": {"pdk_target": pdk}})
    if own_ring:
        declaration = tmp_path / SELF_TAPEOUT_REL
        declaration.parent.mkdir(parents=True, exist_ok=True)
        declaration.write_text("Self tapeout\n")
    table = engine.read_json(engine.TABLE)
    _declared_core_top(tmp_path)
    route = {"delivery_target": "shippable_gds", "top_name": "top"}
    sources = {}
    features = engine.design_features(tmp_path, route, table, sources=sources)
    assert features["ic"] and features["core_only_die"] is core_only
    if core_only:
        assert sources["core_only_die"].startswith("input/librelane.json#/meta/flow=Classic; nangate45 ships no IO")
    tools = {row["name"]: row["tool"] for row in table["steps"]}
    floorplan = engine.choose_tool(tools["die_floorplan_and_macros"], features)["steps"]
    placement = engine.choose_tool(tools["placement_and_optimization"], features)["steps"]
    assert ("OpenROAD.PadRing" in floorplan) == (not core_only)
    assert ("OpenROAD.IOPlacement" in placement) == core_only

    built = []
    monkeypatch.setitem(sys.modules, "librelane", types.ModuleType("librelane"))
    for name, attribute in (("librelane.state", "State"), ("librelane.common", "Toolbox")):
        module = types.ModuleType(name)
        setattr(module, attribute, object)
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.setattr(flow_config, "build_native_config",
                        lambda project, *, route, **options: built.append(route) or {"DESIGN_NAME": "top"})

    def create(kind, *args, **options):
        built.append(kind)
        raise ValueError("stop after the native flow is chosen")

    monkeypatch.setattr(flow_config, "create_native_flow", create)
    chain = engine.NativeChain(tmp_path, route)
    chain.core_only_die = features["core_only_die"]
    with pytest.raises(ValueError, match="stop after"):
        chain.initialize()
    assert built == (["ip", "Classic"] if core_only else ["ic", "Chip"])


def test_fixed_wrapper_floorplan_does_not_measure_die_pad_placement(tmp_path, monkeypatch):
    declare_signoff_inputs(tmp_path)
    inputs = tmp_path / "input/design_src"
    engine.write_json(inputs / "config.json", {"DESIGN_NAME": "top", "FP_DEF_TEMPLATE": "dir::fixed.def"})
    (inputs / "fixed.def").write_text(f"DESIGN top ;\nPINS 1 ;\n{_PLACED_PIN}END PINS\nEND DESIGN\n")
    # A pin-only parent slot still owes an explicitly declared package interface.
    _parent_slot(tmp_path)
    engine.write_json(tmp_path / "phase1/generated_docs/L1_DATASHEET.json", {"package_interface": True})
    package = "package_load_and_test_interface_feasibility"
    producer = "die_floorplan_and_macros"
    select = engine.select_steps
    monkeypatch.setattr(engine, "select_steps",
                        lambda *args: [row for row in select(*args) if row["name"] in (package, producer)])

    def floorplan(self, directory, tool):
        assert "OpenROAD.Floorplan" in tool["steps"] and "OpenROAD.PadRing" not in tool["steps"]
        report = directory / "floorplan.log"
        report.write_text("Floorplan complete.\n")
        return engine.ToolResult(True, 0, {}, [str(report)])

    monkeypatch.setattr(engine.NativeChain, "execute", floorplan)
    route = {"delivery_target": "shippable_gds", "top_name": "top",
             "entry_step": package, "verify_through": producer}
    rows = engine.run(tmp_path, route=route, from_name=package, to_name=producer)["steps"]
    assert rows[1]["status"] == "PASS"
    assert rows[0]["status"] == "NOT_MEASURED"
    assert not rows[0]["tool_ran"]


@pytest.mark.parametrize("pins", [
    pytest.param("", id="no-pins-section"),
    pytest.param("PINS 0 ;\nEND PINS\n", id="zero-pins"),
    pytest.param("PINS 1 ;\n- io + NET io + DIRECTION OUTPUT + USE SIGNAL ;\nEND PINS\n",
                 id="unplaced"),
    pytest.param("PINS 1 ;\n- io + NET io + LAYER met2 ( 0 0 ) ( 300 300 ) ;\n"
                 "# + FIXED ( 0 1000 ) N\nEND PINS\n", id="commented-placement"),
    pytest.param(f"PINS 2 ;\n{_PLACED_PIN}- aux + NET aux ;\nEND PINS\n", id="partly-placed"),
    pytest.param(f"PINS 2 ;\n{_PLACED_PIN}{_PLACED_PIN}END PINS\n", id="duplicate-pin"),
    pytest.param(f"PINS 2 ;\n{_PLACED_PIN}END PINS\n", id="short"),
    pytest.param(f"PINS 1 ;\n{_PLACED_PIN}", id="unterminated"),
])
def test_unusable_top_pinout_keeps_pad_ring_and_stays_unmeasured(tmp_path, pins):
    inputs = tmp_path / "input/design_src"
    engine.write_json(inputs / "config.json", {"DESIGN_NAME": "top", "FP_DEF_TEMPLATE": "dir::fixed.def"})
    (inputs / "fixed.def").write_text(f"DESIGN top ;\n{pins}END DESIGN\n")
    table = engine.read_json(engine.TABLE)
    row = next(r for r in table["steps"] if r["name"] == "die_floorplan_and_macros")
    route = {"delivery_target": "shippable_gds", "top_name": "top",
             "entry_step": row["name"], "verify_through": row["name"]}
    features = engine.design_features(tmp_path, route, table)
    assert not features["fixed_pinout_wrapper"]
    assert "OpenROAD.PadRing" in engine.choose_tool(row["tool"], features)["steps"]
    result = engine.run(tmp_path, table=table, route=route,
                        from_name=row["name"], to_name=row["name"])["steps"][0]
    assert result["status"] == "NOT_MEASURED"
    assert "FP_DEF_TEMPLATE" in result["detail"]


@pytest.mark.parametrize("remove", [None, 2, 4, "metric"])
def test_routed_activity_requires_every_native_repeat(tmp_path, remove):
    producer = tmp_path / "steps/post_route_timing_repair"
    netlist = tmp_path / "routed.v"
    netlist.write_text("module mark; endmodule\n")
    state = {"nl": str(netlist)}
    digest = engine.power_netlist_sha256(tmp_path, state)
    tool = next(row["tool"] for row in engine.read_json(engine.TABLE)["steps"]
                if row["name"] == "post_route_timing_repair")
    repeat = tool["repeat_while_changed"]
    block = repeat["steps"]
    start = tool["steps"].index(block[0])
    end = start + len(block)

    def call(name):
        return {"name": name, "ran": True, "exit_code": 0, "status": "PASS"}

    calls = [call(name) for name in tool["steps"][:start]]
    for n in range(1, 5):
        round_calls = [call(name) for name in block]
        suffix = f"_round{n}" if n > 1 else ""
        report = producer / (block[0].lower().replace(".", "_") + suffix)
        round_calls[0].update(reports=str(report), metrics={repeat["metric"]: int(n < 4)})
        if remove == "metric" and n == 2:
            del round_calls[0]["metrics"]
        if remove != n:
            calls.extend(round_calls)
    calls.extend(call(name) for name in tool["steps"][end:])
    engine.write_json(producer / "state_out.json", state)
    engine.write_json(producer / "result.json", {"tool_exit_code": 0, "status": "FAIL",
        "native_metrics": {repeat["restart_after"]["metric"]: 1},
        "power_netlist_sha256": digest, "native_steps": calls})
    assert engine.routed_activity_input(tmp_path, digest, tool) == (remove is None)


@pytest.mark.parametrize("retained, expected", [
    ('{"status":', "NOT_MEASURED"), ("[]", "NOT_MEASURED"),
    ('{"status": "FAIL"}', "FAIL"), ('{"status": "PASS"}', "PASS"),
])
def test_aggregate_adjudicates_an_unreadable_retained_result(tmp_path, retained, expected):
    rows = [command_row("physical"), *engine.read_json(engine.TABLE)["steps"][104:106]]
    path = tmp_path / "steps/physical/result.json"
    path.parent.mkdir(parents=True)
    path.write_text(retained)
    result = execute(tmp_path, rows, from_name=rows[1]["name"])
    assert len(result["steps"]) == 2
    assert all(row["status"] == ("PASS" if expected == "PASS" else "FAIL") for row in result["steps"])
    aggregate = tmp_path / "steps" / rows[1]["name"] / "aggregate.json"
    assert json.loads(aggregate.read_text()) == {"physical": expected}


def test_release_dependency_with_unreadable_prior_step_is_unmeasured(tmp_path):
    table = engine.read_json(engine.TABLE)["steps"]
    release = table[108]
    aggregation = table[105]
    path = tmp_path / "steps" / aggregation["name"] / "result.json"
    path.parent.mkdir(parents=True)
    path.write_text('{"status":')
    status, detail = engine.release_dependency_verdict(tmp_path, release, {aggregation["name"]})
    assert status == "NOT_MEASURED"
    assert aggregation["title"] in detail


@pytest.mark.parametrize("status, diagnostic, expected", [
    ("PASS", True, "NOT_MEASURED"),
    ("PASS_WITH_WAIVERS", True, "NOT_MEASURED"),
    ("FAIL", True, "FAIL"),
    ("PASS", False, "PASS"),
])
def test_late_signoff_does_not_accept_retained_diagnostics(tmp_path, status, diagnostic, expected):
    table = engine.read_json(engine.TABLE)["steps"]
    aggregate, adoption, release = table[104], table[105], table[108]
    path = tmp_path / "steps/physical/result.json"
    engine.write_json(path, {"status": status, **({"evidence_class": "diagnostic"} if diagnostic else {})})
    result = execute(tmp_path, [command_row("physical"), aggregate, adoption], from_name=aggregate["name"])
    assert [row["status"] for row in result["steps"]] == [
        "PASS" if expected == "PASS" else "FAIL"
    ] * 2
    assert engine.read_json(path.parent.parent / aggregate["name"] / "aggregate.json") == {"physical": expected}

    engine.write_json(tmp_path / "steps" / adoption["name"] / "result.json", engine.read_json(path))
    verdict, _ = engine.release_dependency_verdict(tmp_path, release, {adoption["name"]})
    assert verdict == (None if expected == "PASS" else expected)


@pytest.mark.parametrize("target,expected", [
    ("ip_hardmacro", "final_physical_verification"),
    ("shippable_gds", "final_perc_esd_and_latch_up"),
])
def test_resume_uses_latest_applicable_physical_state(tmp_path, monkeypatch, target, expected):
    table = engine.read_json(engine.TABLE)
    consumer = "final_geometry_rc_and_pex"
    for name in ("final_physical_verification", "final_perc_esd_and_latch_up"):
        directory = tmp_path / "steps" / name
        directory.mkdir(parents=True)
        engine.write_json(directory / "state_out.json", {"gds": name + ".gds"})
        engine.write_json(directory / "result.json", {"name": name, "status": "PASS"})
    restored = []
    monkeypatch.setattr(engine.NativeChain, "prepare", lambda self, **kw: None)
    monkeypatch.setattr(engine.NativeChain, "restore", lambda self, path: restored.append(path.name))
    monkeypatch.setattr(engine.NativeChain, "execute", lambda *args: engine.ToolResult())
    route = {"entry_step": "final_physical_verification", "verify_through": consumer,
             "delivery_target": target, "input_contract": "structured"}
    engine.run(tmp_path, table=table, route=route, from_name=consumer, to_name=consumer)
    assert restored == [expected]


def test_project_state_rebases_only_design_views(tmp_path):
    old = tmp_path / "source/design"
    project = tmp_path / "elsewhere/copy"
    row = project / "steps/extraction"
    engine.write_json(row / "first/config.json", {"DESIGN_DIR": str(old)})
    engine.write_json(row / "second/config.json", {"DESIGN_DIR": str(old) + "/"})
    external = str(old / "../pdk/cell.lib")
    sibling = str(old.with_name("design-extra") / "cell.lib")
    netlist = str(old / "steps/synth/top.v")
    state = {"nl": netlist, "lib": {"tt": [str(old / "top.lib"), external, sibling]},
             "sdc": "relative.sdc", "odb": None, "metrics": {"source": netlist}}
    engine.write_json(row / "state_out.json", state)
    assert engine.project_state(project, row) == {
        **state, "nl": str(project / "steps/synth/top.v"),
        "lib": {"tt": [str(project / "top.lib"), external, sibling]}}
    assert engine.read_json(row / "state_out.json") == state


@pytest.mark.parametrize("config", [[], {"DESIGN_DIR": ["bad"]}, {"DESIGN_DIR": "/"},
                                    {"DESIGN_DIR": "relative"}, {"DESIGN_DIR": "/other"}])
def test_invalid_or_conflicting_design_root_cannot_reuse_original(tmp_path, config):
    project = tmp_path / "copy"
    row = project / "steps/post_route_timing_repair"
    old = tmp_path / "original"
    old.mkdir()
    netlist = old / "top.v"
    netlist.write_text("module top; endmodule\n")
    digest = hashlib.sha256(netlist.read_bytes()).hexdigest()
    sta = "OpenROAD.STAPostPNR"
    engine.write_json(row / "first/config.json", {"DESIGN_DIR": str(old)})
    engine.write_json(row / "second/config.json", config)
    engine.write_json(row / "state_out.json", {"nl": str(netlist)})
    engine.write_json(row / "result.json", {"tool_exit_code": 0, "power_netlist_sha256": digest,
        "native_steps": [{"name": sta, "ran": True, "exit_code": 0, "status": "PASS"}]})
    with pytest.raises(ValueError):
        engine.project_state(project, row)
    assert not engine.routed_activity_input(project, digest, {"steps": [sta]})


def test_restore_moved_state_uses_local_views_even_if_original_exists(tmp_path):
    import shutil

    source = tmp_path / "old"
    row = source / "steps" / "synthesis"
    native = row / "synth"
    native.mkdir(parents=True)
    (native / "config.json").write_text(json.dumps({"DESIGN_DIR": str(source)}))
    netlist = native / "top.v"
    netlist.touch()
    external = tmp_path / "library.lib"
    external.touch()
    (row / "state_out.json").write_text(json.dumps({
        "nl": str(netlist), "lib": {"corner": str(external)}, "metrics": {"source": str(netlist)}}))
    project = tmp_path / "copy"
    shutil.copytree(source, project)
    chain = object.__new__(engine.NativeChain)
    chain.project = project
    chain.restore(project / "steps/synthesis")
    assert str(chain.state["nl"]) == str(project / "steps/synthesis/synth/top.v")
    assert str(chain.state["lib"]["corner"]) == str(external)
    assert chain.state.metrics["source"] == str(netlist)


@pytest.mark.parametrize("root_kind", ["malformed_nul", "unrelated", "missing", "local_symlink",
                                      "local_changed", "local_missing", "local_same"])
def test_moved_routed_state_never_uses_original_netlist(tmp_path, root_kind):
    source = tmp_path / "source"
    source.mkdir()
    original = source / "top.v"
    original.write_text("module neutral; endmodule\n")
    project = tmp_path / "copy"
    row = project / "steps/post_route_timing_repair"
    (row / "native").mkdir(parents=True)
    local = project / "top.v"
    root = str(source)
    if root_kind == "malformed_nul":
        root += "\x00"
    elif root_kind == "unrelated":
        root = str(tmp_path / "other")
    elif root_kind == "local_symlink":
        local.symlink_to(original)
    elif root_kind == "local_changed":
        local.write_text("module changed; endmodule\n")
    elif root_kind == "local_same":
        local.write_bytes(original.read_bytes())
    if root_kind != "missing":
        engine.write_json(row / "native/config.json", {"DESIGN_DIR": root})
    engine.write_json(row / "state_out.json", {"nl": str(original)})
    digest = hashlib.sha256(original.read_bytes()).hexdigest()
    sta = "OpenROAD.STAPostPNR"
    engine.write_json(row / "result.json", {"tool_exit_code": 0, "power_netlist_sha256": digest,
        "native_steps": [{"name": sta, "ran": True, "exit_code": 0, "status": "PASS"}]})
    if root_kind in {"malformed_nul", "unrelated", "missing", "local_symlink"}:
        with pytest.raises(ValueError):
            engine.project_state(project, row)
    assert engine.routed_activity_input(project, digest, {"steps": [sta]}) == (root_kind == "local_same")
    assert original.read_text() == "module neutral; endmodule\n"


@pytest.mark.parametrize("root_kind", ["missing", "current"])
@pytest.mark.parametrize("view", ["nl", "pnl", "odb"])
def test_direct_restore_rejects_external_generated_views_without_move(tmp_path, root_kind, view):
    pytest.importorskip("librelane")
    original = tmp_path / "original"
    original.mkdir()
    stale = original / ("unit." + view)
    stale.touch()
    project = tmp_path / "copy"
    row = project / "steps/synthesis"
    row.mkdir(parents=True)
    if root_kind == "current":
        engine.write_json(row / "native/config.json", {"DESIGN_DIR": str(project)})
    engine.write_json(row / "state_out.json", {view: str(stale)})
    chain = engine.NativeChain(project, {"delivery_target": "ip_hardmacro"})
    with pytest.raises(ValueError, match="outside the current design"):
        chain.restore(row)
    assert chain.state is None and stale.is_file()


@pytest.mark.parametrize("root_kind", ["missing", "current"])
def test_direct_restore_keeps_local_generated_views_and_external_pdk(tmp_path, root_kind):
    pytest.importorskip("librelane")
    project = tmp_path / "copy"
    row = project / "steps/synthesis"
    row.mkdir(parents=True)
    if root_kind == "current":
        engine.write_json(row / "native/config.json", {"DESIGN_DIR": str(project)})
    netlist = row / "unit.v"
    database = row / "unit.odb"
    external = tmp_path / "library.lib"
    for p in (netlist,database,external):p.touch()
    engine.write_json(row / "state_out.json", {"nl": str(netlist), "odb": str(database),
        "lib": {"corner": str(external)}, "metrics": {"source": str(external)}})
    chain = engine.NativeChain(project, {"delivery_target": "ip_hardmacro"})
    chain.restore(row)
    assert str(chain.state["nl"]) == str(netlist)
    assert str(chain.state["odb"]) == str(database)
    assert str(chain.state["lib"]["corner"]) == str(external)
    assert chain.state.metrics["source"] == str(external)


def test_project_state_canonicalizes_relative_generated_views(tmp_path, monkeypatch):
    project = tmp_path / "copy"
    row = project / "steps/synthesis"
    row.mkdir(parents=True)
    unrelated = tmp_path / "worker"
    unrelated.mkdir()
    monkeypatch.chdir(unrelated)
    expected = {"nl": row / "unit.v", "pnl": row / "unit.pnl.v", "odb": row / "unit.odb"}
    for path in expected.values():
        path.touch()
    state = {key: str(path.relative_to(project)) for key, path in expected.items()}
    state.update({"sdc": "not-a-generated-view.sdc", "metrics": {"source": "relative/path"}})
    engine.write_json(row / "state_out.json", state)
    actual = engine.project_state(project, row)
    assert all(actual[key] == str(path) for key, path in expected.items())
    assert actual["sdc"] == state["sdc"] and actual["metrics"] == state["metrics"]
    assert engine.read_json(row / "state_out.json") == state


@pytest.mark.parametrize("root_kind", ["missing", "current", "moved"])
def test_direct_restore_relative_generated_views_do_not_follow_worker_cwd(tmp_path, monkeypatch, root_kind):
    pytest.importorskip("librelane")
    project = tmp_path / "copy"
    row = project / "steps/synthesis"
    row.mkdir(parents=True)
    unrelated = tmp_path / "worker"
    unrelated.mkdir()
    monkeypatch.chdir(unrelated)
    if root_kind != "missing":
        root = project if root_kind == "current" else tmp_path / "old"
        engine.write_json(row / "native/config.json", {"DESIGN_DIR": str(root)})
    expected = {"nl": row / "unit.v", "pnl": row / "unit.pnl.v", "odb": row / "unit.odb"}
    external = tmp_path / "library.lib"
    for path in [*expected.values(), external]:
        path.touch()
    engine.write_json(row / "state_out.json", {**{k: str(p.relative_to(project)) for k,p in expected.items()},
        "lib": {"corner": str(external)}, "metrics": {"source": "relative/path"}})
    chain = engine.NativeChain(project, {"delivery_target": "ip_hardmacro"})
    chain.restore(row)
    assert all(str(chain.state[key]) == str(path) for key, path in expected.items())
    assert str(chain.state["lib"]["corner"]) == str(external)
    assert chain.state.metrics["source"] == "relative/path"


@pytest.mark.parametrize("case", ["logic", "pad", "array", "esd", "blackbox", "missing_pin", "extra_view",
                                  "nested_view", "wrong_net", "missing_instance",
                                  "parent_hook", "child_hook", "conditional", "disconnected",
                                  "pdn_hook", "child_pdn", "wrong_child", "mode_override",
                                  "shared_conditional", "shared_constants", "drc_switch", "shared_flags",
                                  "root_parameter_default", "root_parameter_override",
                                  "root_parameter_override_unstaged", "unused_integer_override",
                                  "bound_port_width", "matching_record", "conflicting_record",
                                  "duplicate_record"])
def test_parent_slot_native_hierarchy(tmp_path, case):
    import shutil
    if not shutil.which("yosys"):
        pytest.skip("Native hierarchy requires Yosys")
    _parent_slot(tmp_path)
    src = tmp_path / "input/design_src"
    rtl = src / "rtl"
    rtl.mkdir(parents=True)
    engine.write_json(src / "config.json", {
        "DESIGN_NAME": "top", "FP_DEF_TEMPLATE": "dir::fixed.def",
        "VERILOG_FILES": ["dir::rtl/top.v"],
        "MACROS": {"child": {"instances": {"u": {}}, "gds": ["dir::child.gds"]}}})
    engine.write_json(src / "block/config.json", {
        "DESIGN_NAME": "child", "VERILOG_FILES": ["dir::../rtl/child.v"]})
    engine.write_json(tmp_path / "phase1/generated_docs/L9_INTEGRATION_SPEC.json", {
        "top_module": "top", "hard_macros": [{"name": "child", "hardening_required": True}]})
    (src / "fixed.def").write_text(
        f"VERSION 5.8 ;\nDESIGN top ;\nPINS 1 ;\n{_PLACED_PIN}END PINS\nEND DESIGN\n")
    port = "other" if case == "missing_pin" else "io"
    (rtl / "top.v").write_text(f"module top(output {port}); child u(.q({port})); endmodule\n")
    body = {"pad": "local_pad p(.PAD(q));", "array": "IO_PAD p [1:0] (.PAD({q,q}));",
            "esd": "esd_clamp p(.out(q));", "blackbox": "opaque p(.out(q));"}.get(case, "assign q = 1'b0;")
    (rtl / "child.v").write_text(
        f"module child(output q); {body} endmodule\n"
        "module local_pad(output PAD); assign PAD = 1'b0; endmodule\n"
        "module esd_clamp(output out); assign out = 1'b0; endmodule\n"
        "(* blackbox *) module opaque(output out); endmodule\n")
    if case in ("parent_hook", "child_hook"):
        root = tmp_path if case == "parent_hook" else tmp_path / "work/flow/children/child"
        engine.write_json(root / "work/flow/native_overrides.json", {"OPENROAD_POST_READ_TCL_FILE": "local.tcl"})
    if case in ("pdn_hook", "child_pdn"):
        root = tmp_path if case == "pdn_hook" else tmp_path / "work/flow/children/child"
        engine.write_json(root / "work/flow/native_overrides.json", {"PDN_CFG": "local.tcl"})
    if case == "drc_switch":
        for path in (src / "config.json", src / "block/config.json"):
            config = engine.read_json(path)
            config["MAGIC_DRC_USE_GDS"] = True
            engine.write_json(path, config)
    if case.startswith("shared_"):
        for path, prefix in ((src / "config.json", "dir::rtl/"), (src / "block/config.json", "dir::../rtl/")):
            config = engine.read_json(path)
            config["VERILOG_FILES"].insert(0, prefix + "common.v")
            engine.write_json(path, config)
        conditional = case == "shared_conditional"
        (rtl / "common.v").write_text(
            "`ifndef __pnr__\n`define DRIVE assign q = 1'b0;\n`else\n`define DRIVE local_pad p(.PAD(q));\n`endif\n"
            if conditional else "`ifndef COMMON_H\n`define COMMON_H\n`define ZERO 1'b0\n`endif\n")
        child = rtl / "child.v"
        child.write_text(child.read_text().replace("assign q = 1'b0;", "\n`DRIVE\n" if conditional else "assign q = `ZERO;"))
    if case == "shared_flags":
        config = engine.read_json(src / "config.json")
        config["SLANG_ARGUMENTS"] = ["-DCOMMON_H", "-DZERO=1"]
        engine.write_json(src / "config.json", config)
        child = rtl / "child.v"
        child.write_text(child.read_text().replace("module child(output q); assign q = `ZERO;", (
            "module child #(parameter integer ENABLE = `ZERO)(output q); "
            "if (ENABLE) begin : g local_pad p(.PAD(q)); end else begin : h assign q = 1'b0; end")))
    if case == "mode_override":
        top = rtl / "top.v"
        top.write_text("`define USE_POWER_PINS\n" + top.read_text())
        child = rtl / "child.v"
        child.write_text(child.read_text().replace("assign q = 1'b0;", (
            "\n`ifdef USE_POWER_PINS\nassign q = 1'b0;\n`else\nlocal_pad p(.PAD(q));\n`endif\n")))
    if case == "wrong_child":
        source = rtl / "top.v"
        source.write_text(source.read_text() + "module child(output q); assign q = 1'b0; endmodule\n")
        (rtl / "child.v").write_text("module other(output q); assign q = 1'b0; endmodule\n")
    if case == "conditional":
        (rtl / "top.v").write_text("`define WRAPPER_BUILD\n" + (rtl / "top.v").read_text())
        source = rtl / "child.v"
        source.write_text(source.read_text().replace("assign q = 1'b0;", (
            "\n`ifndef WRAPPER_BUILD\nlocal_pad p(.PAD(q));\n`else\nassign q = 1'b0;\n`endif\n")))
    if case == "disconnected":
        (rtl / "top.v").write_text("module top(output io); child u(.q()); endmodule\n")
    if case == "nested_view":
        raw = engine.read_json(src / "block/config.json")
        raw["pdk::*"] = {"EXTRA_GDS_FILES": ["dir::pads.gds"]}
        engine.write_json(src / "block/config.json", raw)
    if case == "wrong_net":
        template = src / "fixed.def"
        template.write_text(template.read_text().replace("+ NET io ", "+ NET other "))
    if case == "missing_instance":
        (rtl / "top.v").write_text("module top(output io); child v(.q(io)); endmodule\n")
    if case == "extra_view":
        (src / "child.gds").write_bytes(b"external view")
    if case in ("unused_integer_override", "bound_port_width") or case.endswith("_record"):
        width = "[WIDTH-1:0] " if case == "bound_port_width" else ""
        (rtl / "top.v").write_text(
            f"module top #(parameter WIDTH = 1) (output {width}io); child u(.q(io)); endmodule\n")
        engine.write_json(tmp_path / "phase1/generated_docs/L8_RTL_CONSTANTS.json", {
            "parameters": [{"name": "WIDTH", "value": "16", "override": True}]})
        if case.endswith("_record"):
            values = {"matching_record": ["WIDTH=16"], "conflicting_record": ["WIDTH=1"],
                      "duplicate_record": ["WIDTH=1", "WIDTH=16"]}[case]
            engine.write_json(tmp_path / "steps/synthesis/yosys_synthesis/config.json",
                              {"DESIGN_NAME": "top", "SYNTH_PARAMETERS": values})
    if case.startswith("root_parameter_"):
        (rtl / "top.v").write_text(
            "module top #(parameter ENABLE_LOCAL_PAD = 0) (output io); wire q; child u(.q(q)); "
            "if (ENABLE_LOCAL_PAD) begin : localpath local_pad p(.PAD(io)); end "
            "else begin : directpath assign io=q; end endmodule\n")
        engine.write_json(tmp_path / "phase1/generated_docs/L8_RTL_CONSTANTS.json", {
            "parameters": [{"name": "ENABLE_LOCAL_PAD", "value": "1",
                            "override": case != "root_parameter_default"}]})
        if case != "root_parameter_override_unstaged":
            staged = tmp_path / "phase2/stage1/rtl"
            staged.mkdir(parents=True)
            for path in rtl.iterdir():
                shutil.copy2(path, staged / path.name)
            from flow_config import design_parameters
            assert design_parameters(tmp_path, top="top") == (
                {} if case == "root_parameter_default" else {"ENABLE_LOCAL_PAD": "1"})
    table = engine.read_json(engine.TABLE)
    features = engine.design_features(tmp_path, {"delivery_target": "shippable_gds", "top_name": "top"}, table)
    row = next(row for row in table["steps"] if row["name"] == "final_perc_esd_and_latch_up")
    steps = engine.choose_tool(row["tool"], features)["steps"]
    assert "VibeIC.LatchupRules" in steps and "VibeIC.ElectricalRules" in steps
    delegates = case in ("logic", "shared_constants", "drc_switch", "root_parameter_default",
                         "unused_integer_override", "matching_record")
    assert features["parent_checks_pad_esd"] is delegates
    assert ("VibeIC.EsdTopology" in steps) is not delegates


@pytest.mark.parametrize("case", ["resume", "missing_parent", "different_prefix", "gap", "continuous"])
def test_routed_activity_local_repair_numbering(tmp_path, case):
    producer = tmp_path / "steps/post_route_timing_repair"
    netlist = tmp_path / "current.v"
    netlist.write_text("module example; endmodule\n")
    state = {"nl": str(netlist)}
    digest = engine.power_netlist_sha256(tmp_path, state)
    tool = {"steps": ["Repair", "Edit", "OpenROAD.STAPostPNR"],
            "repeat_while_changed": {"steps": ["Repair"], "metric": "changed",
                                     "restart_after": {"step": "Edit", "producer": "Edit", "metric": "edited"}}}

    def call(name, **extra):
        return dict(name=name, ran=True, exit_code=0, status="PASS", **extra)

    prefix = [call("Repair", reports="repair", metrics={"changed": 1}),
              call("Repair", reports="repair_round2", metrics={"changed": 1}),
              call("Repair", reports="repair_round3", metrics={"changed": 0})]
    edit = call("Edit", metrics={"edited": 1})
    sta = call("OpenROAD.STAPostPNR")
    if case not in ("missing_parent", "continuous"):
        prior = deepcopy(prefix)
        if case == "different_prefix":
            prior[1]["reports"] = "other"
        engine.write_json(tmp_path / "local_route/result.json",
                          {"status": "PASS", "native_steps": [*prior, edit, sta]})
    suffix = {"continuous": 4, "gap": 3}.get(case, 2)
    close = call("Repair", reports=f"repair_round{suffix}", metrics={"changed": 0})
    engine.write_json(producer / "state_out.json", state)
    engine.write_json(producer / "result.json", {"tool_exit_code": 0, "power_netlist_sha256": digest,
                                                "native_steps": [*prefix, edit, close, sta]})
    assert engine.routed_activity_input(tmp_path, digest, tool) == (case in ("resume", "continuous"))
