import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

import flow_native_analog_die as die


NAMES = sorted(set(die.NATIVE) | {
    "candidate_signal_integrity", "candidate_power_analysis", "candidate_ir_drop", "final_electrical_analysis"})


@pytest.mark.parametrize('name', NAMES)
def test_missing_products_need_no_hand_authored_step_input(tmp_path, monkeypatch, name):
    original = Path.read_text
    def read(path, *args, **kwargs):
        assert not ('input' in path.parts and 'flow109' in path.parts)
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'read_text', read)
    result = die.execute(name, tmp_path, tmp_path / 'work', None)
    assert result['status'] == 'NOT_MEASURED'
    assert not result['native_ran']
    assert result['detail']
    assert '.json' not in result['detail']


@pytest.mark.parametrize('name', sorted(die.NATIVE))
@pytest.mark.parametrize('status', ['PASS', 'FAIL', 'NOT_MEASURED'])
def test_each_native_connection_uses_captured_state_and_preserves_result(tmp_path, monkeypatch, name, status):
    state, config = SimpleNamespace(metrics={}), {'PDK': 'native-process'}
    calls = []
    def native(project, directory, tool, route, captured, settings):
        calls.append((tool, captured, settings))
        result = die._result('native report', status=status, ran=status != 'NOT_MEASURED',
                             metrics={'native_errors': 2 if status == 'FAIL' else 0})
        if name == "routed_candidate_physical_checks":
            result["metrics"]["design__disconnected_pin__count"] = 0
            result["native_steps"] = [{"name": "Odb.ReportDisconnectedPins", "ran": True,
                                       "exit_code": 0, "status": "PASS"}]
        return result
    monkeypatch.setattr(die, "_current_a18_route_owner", lambda *args: True)
    monkeypatch.setattr(die, '_native', native)
    result = die.execute(name, tmp_path, tmp_path / 'work', None, state=state, config=config,
                         route={'delivery_target': 'ip_hardmacro'})
    assert calls == [(die.NATIVE[name], state, config)]
    assert result['status'] == status
    assert result['metrics']['native_errors'] == (2 if status == 'FAIL' else 0)


def test_native_state_is_read_from_an_earlier_tool_product(tmp_path, monkeypatch):
    folder = tmp_path / 'steps/candidate_parasitic_extraction/magic_rcx'
    folder.mkdir(parents=True)
    (folder / 'state_out.json').write_text(json.dumps({'spice': 'native.spice'}))
    (folder / 'config.json').write_text(json.dumps({'PDK': 'native-process'}))
    (folder.parent / 'result.json').write_text(json.dumps({'reports': [str(folder / 'config.json')]}))
    monkeypatch.setitem(sys.modules, 'librelane.state', SimpleNamespace(State=SimpleNamespace(load=lambda data: data)))
    state, config = die._earlier_state(tmp_path, 'final_geometry_rc_and_pex')
    assert state == {'spice': 'native.spice'}
    assert config == {'PDK': 'native-process'}


def test_delivery_power_does_not_promote_partial_block_measurements(tmp_path):
    path = tmp_path / 'steps/analog_reliability/result.json'
    path.parent.mkdir(parents=True)
    rails = {'supply': {'current_a': {'avg': 0.0005}}}
    path.write_text(json.dumps({'tool_ran': True, 'native_metrics': {'rails': rails}}))
    result = die.execute('candidate_power_analysis', tmp_path, tmp_path / 'work', None)
    assert result['native_ran'] and result['reused_native']
    assert result['metrics']['rails'] == rails
    assert result['status'] == 'NOT_MEASURED'
    assert 'coverage' in result['detail']


@pytest.mark.parametrize('code,status', [(0, 'PASS'), (1, 'FAIL')])
def test_ir_uses_the_existing_native_consumer(tmp_path, monkeypatch, code, status):
    def ir(project, directory, tool, route, *, state=None, config=None):
        assert tool['steps'] == ['VibeIC.IRDropCorners', 'VibeIC.TransientIRCorners']
        return {'ran': True, 'exit_code': code, 'metrics': {'ir__drop__worst__pct': 6 if code else 2},
                'native_steps': [{'name': 'native IR', 'ran': True, 'exit_code': code, 'status': status}]}
    monkeypatch.setitem(sys.modules, 'flow_ir_corners', SimpleNamespace(execute=ir))
    result = die.execute('candidate_ir_drop', tmp_path, tmp_path / 'work', None,
                         state=object(), config={'PDK': 'native-process'},
                         route={'delivery_target': 'ip_hardmacro'})
    assert result['status'] == status and result['native_ran']
    assert result['metrics']['ir__drop__worst__pct'] == (6 if code else 2)


@pytest.mark.parametrize('kind,target', [('Chip', 'shippable_gds'), ('Classic', 'ip_hardmacro')])
def test_state_from_another_native_flow_takes_this_flows_step_switch_defaults(tmp_path, monkeypatch, kind, target):
    from librelane.flows import Flow
    import flow_engine
    seen = {}
    def execute(self, directory, tool):
        seen.update(self.config)
        return flow_engine.ToolResult(True, 0, {}, [])
    monkeypatch.setattr(flow_engine.NativeChain, 'execute', execute)
    flow = Flow.factory.get(kind)
    gates = sorted({key for keys in flow.gating_config_vars.values() for key in keys})
    defaults = {var.name: var.default for var in flow.config_vars if var.name in gates}
    produced = {'PDK': 'native-process', gates[0]: not defaults[gates[0]]}
    die._native(tmp_path, tmp_path / 'work', {'steps': []}, {'delivery_target': target}, object(), produced)
    assert seen[gates[0]] is (not defaults[gates[0]])
    assert {key: seen[key] for key in gates[1:]} == {key: defaults[key] for key in gates[1:]}
    assert seen['PDK'] == 'native-process'


@pytest.mark.parametrize('producer,checker', [('KLayout.DRC', 'Checker.KLayoutDRC'),
                                              ('Magic.SpiceExtraction', 'Checker.IllegalOverlap'),
                                              ('Netgen.LVS', 'Checker.LVS')])
def test_die_physical_counts_are_judged_by_librelanes_own_checker(producer, checker):
    from librelane.flows import Flow
    stock = [step.id for step in Flow.factory.get('Chip').Steps]
    assert stock.index(producer) < stock.index(checker)
    steps = die.NATIVE['routed_candidate_physical_checks']['steps']
    assert steps.index(checker) == steps.index(producer) + 1


def test_antenna_count_is_judged_by_librelanes_own_checker(tmp_path, monkeypatch):
    from librelane.flows import Flow

    producer, checker = 'KLayout.Antenna', 'Checker.KLayoutAntenna'
    stock = [step.id for step in Flow.factory.get('Chip').Steps]
    assert stock.index(producer) < stock.index(checker)
    monkeypatch.setattr(die, "_earlier_state", lambda *args: (None, {}))
    monkeypatch.setattr(die, "_native", lambda project, directory, tool, route, state, config: tool)
    from librelane.state import State
    state = State()
    steps = die.execute("antenna_checks", tmp_path, tmp_path, None, state=state,
                        config={"PAD_PLACE_IO_TERMINALS": ["pad/signal"]},
                        route={"delivery_target": "gds"})["steps"]
    assert steps.index(checker) == steps.index(producer) + 1


class AntennaState(dict):
    def __init__(self, views, *, metrics):
        super().__init__(views)
        self.metrics = metrics


@pytest.mark.parametrize("prior,current,openroad,expected", [
    (0, {}, 0, "NOT_MEASURED"),
    (4, {}, 0, "NOT_MEASURED"),
    (0, {}, 2, "FAIL"),
    (4, {"klayout__antenna_error__count": 0}, 0, "PASS"),
    (0, {"klayout__antenna_error__count": 3}, 0, "FAIL"),
])
def test_antenna_only_grades_counts_emitted_for_this_layout(
        tmp_path, monkeypatch, prior, current, openroad, expected):
    import flow_engine as engine

    def native(project, directory, tool, route, state, config):
        assert not state.metrics.keys() & {"antenna__violating__nets", "antenna__violating__pins", "antenna__ratio__compared__count"}
        assert state["gds"] == "current.gds"
        assert state.metrics["unrelated"] == 11
        # A native KLayout no-op emits no metrics. Its MetricChecker reads
        # the State, which normally also contains metrics from earlier rows.
        counts = {**state.metrics, **current}
        return die._result("native tools", ran=True, status="PASS", metrics={
            **counts, "antenna__violating__nets": openroad, "antenna__violating__pins": openroad,
            "antenna__ratio__compared__count": 13,
        })

    monkeypatch.setattr(die, "_native", native)
    stale = AntennaState({"gds": "current.gds"}, metrics={
        "klayout__antenna_error__count": prior, "unrelated": 11,
        "antenna__violating__nets": 99, "antenna__violating__pins": 99, "antenna__ratio__compared__count": 99,
    })
    result = die.execute("antenna_checks", tmp_path, tmp_path / "work", None,
                         state=stale, config={"PDK": "native-process", "PAD_PLACE_IO_TERMINALS": ["pad/signal"]},
                         route={"delivery_target": "gds"})
    checks = next(row["checks"] for row in engine.read_json(engine.TABLE)["steps"]
                  if row["name"] == "antenna_checks")
    features = {"physical": True, "analog_physical": True, "digital_physical": False}
    measured = engine.measure(checks, result["metrics"], {}, features)
    assert engine.evaluate(engine.ToolResult(ran=True, exit_code=0), measured) == expected
    assert stale.metrics["klayout__antenna_error__count"] == prior


@pytest.mark.parametrize("target,producer_pads,expected_extra", [
    ("gds", ["pad/signal"], True),
    ("gds", [], False),
    ("ip_hardmacro", ["pad/signal"], False),
])
def test_only_a_pad_die_state_uses_klayout_antenna(
        tmp_path, monkeypatch, target, producer_pads, expected_extra):
    metrics = {"klayout__antenna_error__count": 7}
    state = AntennaState({}, metrics=metrics)

    def earlier(*args):
        return state, {"PAD_PLACE_IO_TERMINALS": producer_pads}

    def native(project, directory, tool, route, selected_state, config):
        assert tool["steps"] == (
            ["OpenROAD.CheckAntennas", "KLayout.Antenna", "Checker.KLayoutAntenna"]
            if expected_extra else ["OpenROAD.CheckAntennas"]
        )
        assert selected_state.metrics == {}
        assert config.get("KLAYOUT_ANTENNA_REPORT_COUNT_REQUIRED", False) is expected_extra
        return {}

    monkeypatch.setattr(die, "_earlier_state", earlier)
    monkeypatch.setattr(die, "_native", native)
    die.execute("antenna_checks", tmp_path, tmp_path, None,
                config={"PAD_PLACE_IO_TERMINALS": ["fallback/signal"]},
                route={"delivery_target": target})
    assert state.metrics == metrics


A18 = "analog_top_interconnect_pads_and_power"


def _publish(root, run, attempt):
    folder = root / "reports/native" / run / A18 / attempt
    folder.mkdir(parents=True)
    (folder / "state_out.json").write_text(json.dumps({"odb": run}))
    (folder / "config.json").write_text(json.dumps({"DESIGN_NAME": "top"}))
    return folder


def _result(root, status, reports):
    folder = root / "steps" / A18
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "result.json").write_text(json.dumps({"name": A18, "status": status, "reports": reports}))


def _load_plain(monkeypatch, tmp_path):
    import sys
    import vibeic_temp
    from types import SimpleNamespace
    monkeypatch.setattr(vibeic_temp, "current_run", lambda *a, **k: tmp_path / "run")
    monkeypatch.setitem(sys.modules, "librelane.state", SimpleNamespace(State=SimpleNamespace(load=lambda d: d)))


def test_a_state_left_by_an_earlier_run_is_not_this_runs_producer_result(tmp_path, monkeypatch):
    _load_plain(monkeypatch, tmp_path)
    _publish(tmp_path, "20261117-old", "native_a")
    # A18 ran in this run, failed, published no State; its result names its own attempt only.
    _result(tmp_path, "FAIL", [f"/work/project/reports/native/20261122-new/{A18}/native_b/analog_results.json"])
    rejected = []
    assert die._earlier_state(tmp_path, "stream_out", rejected) == (None, {})
    assert [row for row, _ in rejected] == [A18]
    result = die.execute("stream_out", tmp_path, tmp_path / "d", None, route={"delivery_target": "ip_hardmacro"})
    assert result["status"] == "NOT_MEASURED" and A18 in result["detail"]


def test_a_retained_producer_result_keeps_its_state_for_a_from_replay(tmp_path, monkeypatch):
    import vibeic_temp

    project = tmp_path / "copied"
    original = tmp_path / "original"
    _load_plain(monkeypatch, tmp_path)
    _publish(project, "20261117-old", "native_a")
    relative_report = f"reports/native/20261117-old/{A18}/native_a/command_1.log"
    _result(project, "NOT_MEASURED", [str(original / relative_report)])

    # Before the explicit copy relocation, a matching suffix is insufficient.
    assert die._earlier_state(project, "stream_out") == (None, {})
    vibeic_temp.relocate_project(project, {original: project})
    assert die._earlier_state(project, "stream_out") == ({"odb": "20261117-old"}, {"DESIGN_NAME": "top"})


def test_a_foreign_producer_report_cannot_select_a_local_state_with_the_same_suffix(tmp_path, monkeypatch):
    project = tmp_path / "project"
    other = tmp_path / "different-project"
    _load_plain(monkeypatch, tmp_path)
    folder = _publish(project, "20261117-old", "native_a")
    _result(project, "FAIL", [str(other / folder.relative_to(project) / "command_1.log")])

    rejected = []
    assert die._earlier_state(project, "stream_out", rejected) == (None, {})
    assert rejected == [(A18, folder / "state_out.json")]
    result = die.execute("stream_out", project, project / "d", None, route={"delivery_target": "ip_hardmacro"})
    assert result["status"] == "NOT_MEASURED"
    producer = json.loads((project / "steps" / A18 / "result.json").read_text())
    assert producer["status"] == "FAIL"


def test_without_a_producer_result_no_native_state_is_read(tmp_path, monkeypatch):
    _load_plain(monkeypatch, tmp_path)
    _publish(tmp_path, "20261117-old", "native_a")
    assert die._earlier_state(tmp_path, "stream_out") == (None, {})


D31, D32 = "die_floorplan_and_macros", "io_pad_ring_and_power_distribution"


def _receipt_and_record(project, status="PASS", record=None):
    """What the real macro-top producer writes; row 19 keeps both beside its State."""
    folder = Path(project) / "reports/phase3"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "analog_macro_top_run.json").write_text(json.dumps({"component_status": status, "outputs": []}))
    (folder / "analog_macro_top.json").write_text(json.dumps(record if record is not None else {"outputs": []}))


def test_the_floorplan_row_produces_this_runs_state_and_the_supply_row_reads_it(tmp_path, monkeypatch):
    import analog_native_flow as native
    _load_plain(monkeypatch, tmp_path)
    loaded = SimpleNamespace(metrics={"design__die__area": 547600.0, "design__core__area": 547600.0,
                                      "design__power_grid_violation__count": 0})
    monkeypatch.setitem(sys.modules, "librelane.state", SimpleNamespace(State=SimpleNamespace(load=lambda d: loaded)))
    attempt = tmp_path / "reports/native/20261123-now" / D31 / "native_x"
    attempt.mkdir(parents=True)
    calls = []

    def views(step, project, block, options, run):
        calls.append((step, options["attempt_dir"]))
        (Path(options["attempt_dir"]) / "state_out.json").write_text("{}")
        (Path(options["attempt_dir"]) / "config.json").write_text(json.dumps({"DESIGN_NAME": "top"}))
        _receipt_and_record(project)
        return {"status": "NOT_MEASURED", "outputs": [], "native_evidence": {"component_status": "PASS"}}

    monkeypatch.setattr(native, "_views", views)
    first = die.physical_rows(D31, tmp_path, attempt, {"features": {}, "route": {"delivery_target": "gds"}}, None)
    assert calls == [("A18", str(attempt))]
    assert first["status"] == "PASS"
    assert {k: first["metrics"][k] for k in ("design__die__area", "design__core__area")} == {
        "design__die__area": 547600.0, "design__core__area": 547600.0}
    assert first["metrics"]["state_identity"]["state"] == str(attempt / "state_out.json")
    (attempt / "analog_results.json").write_text("{}")
    _result_d31 = tmp_path / "steps" / D31
    _result_d31.mkdir(parents=True)
    (_result_d31 / "result.json").write_text(json.dumps({"status": "PASS", "reports": [str(attempt / "analog_results.json")]}))
    second = die.physical_rows(D32, tmp_path, tmp_path / "d32", {"features": {}, "route": {"delivery_target": "gds"}}, None)
    assert calls == [("A18", str(attempt))]  # the supply row reads this run's State, it does not run the producer
    assert second["metrics"]["design__power_grid_violation__count"] == 0
    assert second["metrics"]["state_identity"] == first["metrics"]["state_identity"]  # the same layout


def test_a_failed_producer_leaves_the_floorplan_row_failed_with_its_reason(tmp_path, monkeypatch):
    import analog_native_flow as native
    _load_plain(monkeypatch, tmp_path)
    monkeypatch.setattr(native, "_views", lambda *a, **k: {"status": "FAIL", "detail": "A18 PDN failed", "outputs": []})
    result = die.physical_rows(D31, tmp_path, tmp_path / "a", {"features": {}, "route": {"delivery_target": "gds"}}, None)
    assert result["status"] == "FAIL" and "A18 PDN failed" in result["detail"]


def test_one_producer_run_serves_floorplan_power_and_a18(tmp_path, monkeypatch):
    import analog_native_flow as native
    import analog_macro_top_gen as top
    real_views = native._views
    test_the_floorplan_row_produces_this_runs_state_and_the_supply_row_reads_it(tmp_path, monkeypatch)
    monkeypatch.setattr(native, "_views", real_views)
    attempt = tmp_path / "reports/native/20261123-now" / D31 / "native_x"
    (attempt / "state_out.json").write_text(json.dumps({"metrics": {"design__die__bbox": "280 280 1020 1020",
                                                                    "design__core__bbox": "280 280 1020 1020"}}))
    (attempt / "analog_macro_top_run.json").write_text(json.dumps({"component_status": "PASS", "checks": {}}))
    (tmp_path / "reports/phase3").mkdir(parents=True, exist_ok=True)
    (tmp_path / top.RECORD).write_text(json.dumps({"outputs": []}))
    ran = []
    monkeypatch.setattr(top, "generate", lambda *a, **k: ran.append("generate"))
    options = {"features": {"digital_physical": False}, "config": {}, "attempt_dir": str(tmp_path / "a18"),
               "a18_io_supply": {"status": "NOT_APPLICABLE"}}
    result = native._views("A18", tmp_path, {"name": "die"}, options, lambda *a, **k: ran.append("run"))
    assert ran == []  # A18 consumed the floorplan row's implementation of this run
    assert result["state_identity"] == {"state": str(attempt / "state_out.json"),
                                        "design__die__bbox": "280 280 1020 1020",
                                        "design__core__bbox": "280 280 1020 1020"}
    assert "Consumed this run's floorplan-row State" in result["detail"]
    assert die.state_identity(attempt / "state_out.json", None) == result["state_identity"]


def test_a18_still_produces_when_this_run_has_no_floorplan_state(tmp_path, monkeypatch):
    import analog_native_flow as native
    _load_plain(monkeypatch, tmp_path)
    assert native._this_run_floorplan(tmp_path, {}) is None


@pytest.mark.parametrize("target,deliverable,status", [
    ("ip_hardmacro", None, "NOT_MEASURED"),        # pad-ring die State is not the IP deliverable
    ("gds", None, "PASS"),                         # IC route: the die with its pad ring is the deliverable
    ("ip_hardmacro", "HARDMACRO", "PASS"),         # a hard-macro State is the IP deliverable
    ("gds", "HARDMACRO", "NOT_MEASURED"),          # a hard macro is not the die route's deliverable (review N1)
])
def test_rows_19_20_grade_only_the_routes_deliverable_and_name_the_build(tmp_path, monkeypatch, target, deliverable, status):
    import analog_native_flow as native
    _load_plain(monkeypatch, tmp_path)
    monkeypatch.setitem(sys.modules, "librelane.state", SimpleNamespace(State=SimpleNamespace(
        load=lambda d: SimpleNamespace(metrics=d.get("metrics", {})))))
    attempt = tmp_path / "reports/native/run" / D31 / "native_x"

    def views(step, project, block, options, run):
        folder = Path(options["attempt_dir"])
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "state_out.json").write_text(json.dumps({"metrics": {
            "design__die__area": 1.0, "design__core__area": 1.0, "design__die__bbox": "0 0 1300 1300"}}))
        (folder / "config.json").write_text("{}")
        _receipt_and_record(project, record={"deliverable": deliverable} if deliverable else {"outputs": []})
        return {"status": "PASS", "outputs": [], "executions": [{"returncode": 0}]}

    monkeypatch.setattr(native, "_views", views)
    result = die.physical_rows(D31, tmp_path, attempt, {"route": {"delivery_target": target}}, None)
    assert result["status"] == status
    build = "hard macro" if deliverable == "HARDMACRO" else "die with pad ring"
    assert f"Graded build: {build}" in result["detail"] and "0 0 1300 1300" in result["detail"]
    if status == "NOT_MEASURED":
        assert "is not graded here" in result["detail"] and target in result["detail"]


@pytest.mark.parametrize(("row", "metrics", "expected"), [
    (D31, {"design__die__area": 1.0}, "NOT_MEASURED"),
    (D31, {"design__die__area": 1.0, "design__core__area": float("nan")}, "NOT_MEASURED"),
    (D31, {"design__die__area": False, "design__core__area": 1.0}, "NOT_MEASURED"),
    (D32, {"design__power_grid_violation__count": False}, "NOT_MEASURED"),
    (D32, {"design__power_grid_violation__count": ""}, "NOT_MEASURED"),
    (D32, {"design__power_grid_violation__count": 3}, "FAIL"),
])
def test_physical_rows_require_native_numbers_and_keep_real_failures(tmp_path, monkeypatch, row, metrics, expected):
    import analog_native_flow as native

    _load_plain(monkeypatch, tmp_path)
    monkeypatch.setitem(sys.modules, "librelane.state", SimpleNamespace(State=SimpleNamespace(
        load=lambda data: SimpleNamespace(metrics=data["metrics"]))))
    attempt = tmp_path / "reports/native/run" / D31 / "native_one"
    attempt.mkdir(parents=True)
    (attempt / "state_out.json").write_text(json.dumps({"metrics": metrics}))
    (attempt / "config.json").write_text("{}")
    report = attempt / "analog_results.json"
    report.write_text("{}")
    folder = tmp_path / "steps" / D31
    folder.mkdir(parents=True)
    (folder / "result.json").write_text(json.dumps({"reports": [str(report)]}))
    (attempt / die.RECEIPT).write_text(json.dumps({"component_status": "PASS"}))
    (attempt / "analog_macro_top.json").write_text(json.dumps({"deliverable": "HARDMACRO"}))
    _receipt_and_record(tmp_path, record={"deliverable": "HARDMACRO"})
    monkeypatch.setattr(native, "_views", lambda *a, **k: {"status": "PASS"})
    result = die.physical_rows(row, tmp_path, attempt, {"route": {"delivery_target": "ip_hardmacro"}}, None)
    if expected == "NOT_MEASURED":
        assert result["status"] == expected and "Missing native measurement" in result["detail"]
        assert not set(die.FLOORPLAN_METRICS[row]) <= result["metrics"].keys()
    else:
        from flow_engine import TABLE, measure

        spec = next(item for item in json.loads(TABLE.read_text())["steps"] if item["name"] == row)
        checks = measure(spec["checks"], result["metrics"], {}, {"die_physical": True})
        assert checks[0]["status"] == expected


def test_the_pad_ring_row_states_supply_pins_on_a_rail_of_another_name(tmp_path, monkeypatch):
    """Leader ruling 2026-11-23: the receipt's supply_pin_ties (e.g. iovss on vss)
    are stated in row 20's detail as a design fact; the verdict is unchanged."""
    import analog_native_flow as native
    _load_plain(monkeypatch, tmp_path)
    monkeypatch.setitem(sys.modules, "librelane.state", SimpleNamespace(State=SimpleNamespace(
        load=lambda d: SimpleNamespace(metrics=d.get("metrics", {})))))
    attempt = tmp_path / "reports/native/run" / D31 / "native_x"

    def views(step, project, block, options, run):
        folder = Path(options["attempt_dir"])
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "state_out.json").write_text(json.dumps({"metrics": {
            "design__die__area": 1.0, "design__core__area": 1.0, "design__power_grid_violation__count": 0}}))
        (folder / "config.json").write_text("{}")
        _receipt_and_record(project)
        receipt = Path(project) / "reports/phase3/analog_macro_top_run.json"
        receipt.write_text(json.dumps({"component_status": "PASS", "outputs": [],
                                       "supply_pin_ties": [{"pin": "iovss", "rail": "vss", "count": 130}]}))
        return {"status": "PASS", "outputs": [], "executions": [{"returncode": 0}]}

    monkeypatch.setattr(native, "_views", views)
    route = {"route": {"delivery_target": "gds"}}
    first = die.physical_rows(D31, tmp_path, attempt, route, None)
    (attempt / "analog_results.json").write_text("{}")
    (tmp_path / "steps" / D31).mkdir(parents=True)
    (tmp_path / "steps" / D31 / "result.json").write_text(json.dumps({"reports": [str(attempt / "analog_results.json")]}))
    second = die.physical_rows(D32, tmp_path, tmp_path / "d32", route, None)
    assert first["status"] == second["status"] == "PASS"
    assert "iovss -> vss" in second["detail"] and "not graded" in second["detail"]
    assert "iovss" not in first["detail"]


@pytest.mark.parametrize("consumer", ["routed_candidate_physical_checks", "antenna_checks"])
@pytest.mark.parametrize("published", [True, False])
def test_routed_analog_checks_ignore_unpublished_nested_digital_state(
        tmp_path, monkeypatch, consumer, published):
    _load_plain(monkeypatch, tmp_path)
    old = tmp_path / "steps/post_route_timing_repair/openroad_stapostpnr"
    old.mkdir(parents=True)
    (old / "state_out.json").write_text(json.dumps({"odb": "old_digital.odb"}))
    report = old / "config.json"
    report.write_text(json.dumps({"DESIGN_NAME": "digital_top"}))
    if published:
        (old.parent / "result.json").write_text(json.dumps({"reports": [str(report)]}))
    candidate = _publish(tmp_path, "current_analog", "native_a")
    _result(tmp_path, "PASS", [str(candidate / "config.json")])

    def native(project, directory, tool, route, state, config):
        if consumer == "routed_candidate_physical_checks":
            from flow109_route_check import STEPS
            assert tool["steps"][:len(STEPS)] == STEPS
            assert "KLayout.DRC" in tool["steps"] and "Netgen.LVS" in tool["steps"]
        return {"odb": state["odb"], "status": "PASS", "detail": "Native report", "metrics": {},
                "native_steps": []}

    monkeypatch.setattr(die, "_native", native)
    result = die.execute(consumer, tmp_path, tmp_path / "work", None,
                         route={"delivery_target": "ip_hardmacro"})
    assert result["odb"] == ("old_digital.odb" if published else "current_analog")
    if consumer == "routed_candidate_physical_checks":
        # The selected State is still passed to the native tools, but this
        # fixture has no current A18 producer record granting required-pin scope.
        assert result["status"] == "NOT_MEASURED"


@pytest.mark.parametrize("has_digital", [False, True])
def test_rows_after_an_analog_die_read_the_state_its_rows_published(tmp_path, monkeypatch, has_digital):
    """An analog-only die runs no native chain, so its later rows found no State at all."""
    import flow_engine as engine
    import flow_native_adapters

    _load_plain(monkeypatch, tmp_path)
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L1_DATASHEET.json").write_text(json.dumps({"fields": {"has_analog": True, "has_digital": has_digital}}))
    _publish(tmp_path, "20261117-run", "native_a")
    _result(tmp_path, "PASS", [f"reports/native/20261117-run/{A18}/native_a/command_1.log"])
    seen = []

    def execute(project, directory, tool, route, *, state=None, config=None, **kwargs):
        seen.append((state, config))
        return {"ran": True, "exit_code": 0, "metrics": {}, "reports": []}
    monkeypatch.setattr(flow_native_adapters, "execute", execute)
    row = "finishing_geometry_fidelity"
    engine.run(tmp_path, route={"delivery_target": "shippable_gds", "entry_step": row, "verify_through": row},
               from_name=row, to_name=row)
    if has_digital:
        assert seen == [] or seen[0][0] is None
    else:
        assert seen == [({"odb": "20261117-run"}, {"DESIGN_NAME": "top"})]


def test_finishing_xor_finds_the_analog_seal_state_in_its_attempt_folder(tmp_path, monkeypatch):
    import flow_native_verification as verification

    monkeypatch.setattr(verification, "layout_step", lambda directory, tool, commands, state, config, step, metric,
                        overrides, report: overrides)
    monkeypatch.setitem(sys.modules, "librelane_plugins.librelane_plugin_vibeic.signoff",
                        SimpleNamespace(FinishingXOR=object))
    import vibeic_temp
    monkeypatch.setattr(vibeic_temp, "current_run", lambda *a, **k: tmp_path / "run")
    row = "seal_ring_and_die_identification"
    folder = tmp_path / "reports/native/20261117-run" / row / "native_a"
    folder.mkdir(parents=True)
    (folder / "state_out.json").write_text(json.dumps({"gds": "sealed.gds"}))
    (folder / "config.json").write_text("{}")
    (tmp_path / "steps" / row).mkdir(parents=True)
    (tmp_path / "steps" / row / "result.json").write_text(json.dumps({"reports": [str(folder / "native.log")]}))

    class State(dict):
        metrics = {"design__seal_ring__verified": 1}
    result = verification.finishing_xor(tmp_path, tmp_path / "work", {}, None, state=State(gds="final.gds", mag_gds="pre.gds"),
                                        config={"PRIMARY_GDSII_STREAMOUT_TOOL": "magic", "CORE_AREA": [1, 1, 9, 9]})
    assert result["VIBEIC_FINISHING_SEALED_GDS"] == "sealed.gds"


@pytest.mark.parametrize("has_seal", [False, True])
def test_finishing_xor_requires_the_seal_row_in_live_run(tmp_path, monkeypatch, has_seal):
    import flow_native_verification as verification
    from flow_native_adapters import Commands

    monkeypatch.setattr(die.vibeic_temp, "current_run", lambda: tmp_path / "run")
    monkeypatch.setitem(sys.modules, "librelane_plugins.librelane_plugin_vibeic.signoff",
                        SimpleNamespace(FinishingXOR=object))
    calls = []
    monkeypatch.setattr(verification, "layout_step", lambda *args: calls.append(args[7]))
    rows = {"stream_out": "stream.gds"}
    if has_seal:
        rows["seal_ring_and_die_identification"] = "sealed.gds"
    for row, gds in rows.items():
        folder = tmp_path / "run" / row / "tool"
        folder.mkdir(parents=True)
        (folder / "config.json").write_text("{}")
        (folder / "state_out.json").write_text(json.dumps({"gds": gds}))

    class State(dict):
        metrics = {"design__seal_ring__verified": 1}

    result = verification.finishing_xor(
        tmp_path, tmp_path / "work", {}, Commands(tmp_path),
        state=State(gds="filled.gds", klayout_gds="stream.gds"),
        config={"PRIMARY_GDSII_STREAMOUT_TOOL": "klayout", "CORE_AREA": [0, 0, 10, 10]})
    if has_seal:
        assert calls[0]["VIBEIC_FINISHING_PRE_GDS"] == "stream.gds"
        assert calls[0]["VIBEIC_FINISHING_SEALED_GDS"] == "sealed.gds"
    else:
        assert not calls
        assert not result["ran"] and "seal-ring output" in result["detail"]


@pytest.mark.parametrize("target,ties,override,expected", [
    ("ip_hardmacro", {"serial": "data"}, None, True),
    ("ip_hardmacro", {"serial": "data"}, False, False),
    ("ip_hardmacro", {}, None, None),
    ("shippable_gds", {"serial": "data"}, None, None),
    ("ip_hardmacro", {"serial": "VSS"}, None, True),
    ("ip_hardmacro", {"serial": "ghost"}, None, None),
    ("ip_hardmacro", {"sample": "data"}, None, None),
    ("ip_hardmacro", {"serial": "data", "data": "serial"}, None, None),
    ("ip_hardmacro", {"serial": []}, None, None),
    ("ip_hardmacro", ["serial"], None, None),
    ("ip_hardmacro", "serial=data", None, None),
])
def test_macro_extraction_preserves_tied_boundary_ports(tmp_path, monkeypatch, target, ties, override, expected):
    l9 = tmp_path / "phase1/generated_docs/L9_INTEGRATION_SPEC.json"
    l9.parent.mkdir(parents=True)
    l9.write_text(json.dumps({"ties": ties, "ports": [
        {"name": "serial", "direction": "output"}, {"name": "data", "direction": "output"},
        {"name": "sample", "direction": "input"}, {"name": "VSS", "direction": "inout"}]}))
    config = {"DESIGN_NAME": "sample", "VDD_NETS": ["VDD"], "GND_NETS": ["VSS"]}
    if override is not None:
        config["MAGIC_EXT_SHORT_RESISTOR"] = override
    original = dict(config)
    result = die.extraction_config(tmp_path, die.NATIVE["routed_candidate_physical_checks"],
                                   {"delivery_target": target}, config)
    assert result.get("MAGIC_EXT_SHORT_RESISTOR") is expected
    assert config == original


@pytest.mark.parametrize("name", ["metal_density_fill", "final_physical_verification"])
def test_analog_macro_finishes_on_produced_state(tmp_path, monkeypatch, name):
    import flow_engine as engine
    from flow_native_adapters import physical_state

    row = next(row for row in engine.read_json(engine.TABLE)["steps"] if row["name"] == name)
    features = dict(analog_physical=True, digital_physical=False, hard_ip=True,
                    package_interface=False, ic=False, assembly_only=False)
    tool = engine.choose_tool(row["tool"], features)
    assert (tool["kind"], tool.get("adapter"), tool.get("step")) == ("adapter", "physical_state", name)
    assert engine.choose_tool(row["tool"], dict(features, ic=True, hard_ip=False))["adapter"] == "analog"
    digital = engine.choose_tool(row["tool"], dict(features, digital_physical=True, analog_physical=False))
    assert digital["kind"] == ("native_report" if name == "metal_density_fill" else "librelane")
    if name == "metal_density_fill":
        assert tool["steps"] == ["KLayout.Filler", "VibeIC.FillGuidelines"]
        assert tool["imports"] == ["flow_manual_guidelines"]
    else:
        assert tool["steps"] == digital["steps"]
        assert tool["imports"] == digital["imports"]

    config = {"PDK": "native-process"}
    stream, filled = _finished_states(tmp_path)
    state = {"gds": filled if name == "final_physical_verification" else stream}
    l9 = tmp_path / "phase1/generated_docs/L9_INTEGRATION_SPEC.json"
    l9.parent.mkdir(parents=True)
    l9.write_text(json.dumps({"ties": {"serial": "data"}, "ports": [
        {"name": "serial", "direction": "output"}, {"name": "data", "direction": "output"}]}))
    monkeypatch.setattr(die, "_earlier_state", lambda project, step: (state, config))

    def native(project, directory, selected, route, previous, settings):
        assert previous is state and selected == tool
        assert settings.get("MAGIC_EXT_SHORT_RESISTOR") is (True if name == "final_physical_verification" else None)
        return dict(die._result("native", ran=True), exit_code=1)

    monkeypatch.setattr(die, "_native", native)
    commands = SimpleNamespace(result=lambda: {"reports": [], "tool_seconds": 0})
    result = physical_state(tmp_path, tmp_path, tool, commands, {"delivery_target": "ip_hardmacro"})
    assert result["ran"] and result["exit_code"] == 1
    assert config == {"PDK": "native-process"}



def _finished_states(project):
    paths = {}
    for row, filename in [("stream_out", "stream.gds"), ("metal_density_fill", "filled.gds")]:
        attempt = project / "steps" / row / "attempt"
        attempt.mkdir(parents=True)
        gds = attempt / filename
        gds.write_bytes(b"neutral source-only file " + filename.encode())
        state = attempt / "state_out.json"
        state.write_text(json.dumps({"gds": str(gds)}))
        (attempt / "config.json").write_text('{"PDK": "native-process"}')
        (attempt.parent / "result.json").write_text(json.dumps({"reports": [str(state)]}))
        paths[row] = str(gds)
    filled = Path(paths["metal_density_fill"])
    filled.with_name("state_in.json").write_text(json.dumps({"gds": paths["stream_out"]}))
    return paths["stream_out"], paths["metal_density_fill"]


@pytest.mark.parametrize("problem", [None, "new_stream", "missing_stream", "missing_fill",
                                    "missing_input", "unfilled", "wrong_native_output",
                                    "wrong_supplied_state", "foreign_fill_result"])
def test_macro_final_checks_follow_current_stream(tmp_path, monkeypatch, problem):
    from flow_native_adapters import physical_state
    stream, filled = _finished_states(tmp_path)
    state = {"gds": filled}
    if problem == "new_stream":
        new = Path(stream).with_name("replacement.gds")
        new.write_bytes(b"replacement stream")
        Path(stream).with_name("state_out.json").write_text(json.dumps({"gds": str(new)}))
    elif problem == "missing_stream":
        Path(stream).unlink()
    elif problem == "missing_fill":
        Path(filled).unlink()
    elif problem == "missing_input":
        Path(filled).with_name("state_in.json").unlink()
    elif problem == "unfilled":
        state["gds"] = stream
        Path(filled).with_name("state_out.json").write_text(json.dumps({"gds": stream}))
    elif problem == "wrong_native_output":
        # The selected row reports an inherited stale output but the actual Filler
        # output State records another GDS.
        final = Path(filled).parent.parent / "last"
        final.mkdir()
        (final / "state_out.json").write_text(json.dumps({"gds": filled}))
        (final / "config.json").write_text('{"PDK": "native-process"}')
        Path(filled).with_name("state_out.json").write_text(json.dumps({"gds": stream}))
        (final.parent / "result.json").write_text(json.dumps({"reports": [str(final / "state_out.json")]}))
    elif problem == "wrong_supplied_state":
        state["gds"] = stream
    elif problem == "foreign_fill_result":
        (Path(filled).parent.parent / "result.json").write_text(json.dumps({"reports": [str(tmp_path / "foreign/state_out.json")]}))
    calls = []
    def native(project, directory, tool, route, state, config):
        calls.append(state["gds"])
        return dict(die._result("native", ran=True), exit_code=1)
    monkeypatch.setattr(die, "_native", native)
    commands = SimpleNamespace(result=lambda **kw: {"reports": [], "tool_seconds": 0, **kw})
    tool = {"step": "final_physical_verification", "steps": ["Magic.DRC"]}
    result = physical_state(tmp_path, tmp_path, tool, commands, {"delivery_target": "ip_hardmacro"},
                            state=state, config={"PDK": "native-process"})
    if problem is None:
        assert calls == [filled] and result["ran"] and result["exit_code"] == 1
    else:
        assert not calls and "stream" in result["detail"]


@pytest.mark.parametrize("ties,override,expected", [
    ({"serial": "data"}, None, True),
    ({"serial": "data"}, False, False),
    ({"serial": "ghost"}, None, None),
    ({"sample": "data"}, None, None),
    ({"serial": "data", "data": "serial"}, None, None),
    ([["serial", "data"]], None, None),
])
def test_final_adapter_reuses_validated_output_ties(tmp_path, monkeypatch, ties, override, expected):
    from flow_native_adapters import physical_state
    _, filled = _finished_states(tmp_path)
    l9 = tmp_path / "phase1/generated_docs/L9_INTEGRATION_SPEC.json"
    l9.parent.mkdir(parents=True)
    l9.write_text(json.dumps({"ties": ties, "ports": [
        {"name": "serial", "direction": "output"}, {"name": "data", "direction": "output"},
        {"name": "sample", "direction": "input"}]}))
    config = {"PDK": "native-process"}
    if override is not None:
        config["MAGIC_EXT_SHORT_RESISTOR"] = override
    before = dict(config)
    def native(project, directory, tool, route, state, received):
        assert received.get("MAGIC_EXT_SHORT_RESISTOR") is expected
        return dict(die._result("native", ran=True), exit_code=0)
    monkeypatch.setattr(die, "_native", native)
    commands = SimpleNamespace(result=lambda **kw: {"reports": [], "tool_seconds": 0, **kw})
    tool = {"step": "final_physical_verification", "steps": ["Magic.SpiceExtraction"]}
    result = physical_state(tmp_path, tmp_path, tool, commands, {"delivery_target": "ip_hardmacro"},
                            state={"gds": filled}, config=config)
    assert result["ran"] and result["exit_code"] == 0 and config == before


@pytest.mark.parametrize("relocated", [False, True])
def test_current_local_state_must_not_select_foreign_gds(tmp_path, monkeypatch, relocated):
    from flow_native_adapters import physical_state
    foreign = tmp_path / "original"
    project = tmp_path / "copied"
    foreign_stream, foreign_fill = _finished_states(foreign)
    stream, filled = _finished_states(project)
    if not relocated:
        stream, filled = foreign_stream, foreign_fill
        for row, view in [("stream_out", stream), ("metal_density_fill", filled)]:
            (project / "steps" / row / "attempt/state_out.json").write_text(json.dumps({"gds": view}))
    calls = []
    def native(*args):
        calls.append(args[4]["gds"])
        return dict(die._result("native", ran=True), exit_code=0)
    monkeypatch.setattr(die, "_native", native)
    commands = SimpleNamespace(result=lambda **kw: {"reports": [], "tool_seconds": 0, **kw})
    tool = {"step": "final_physical_verification", "steps": ["Magic.DRC"]}
    result = physical_state(project, project, tool, commands, {"delivery_target": "ip_hardmacro"},
                            state={"gds": filled}, config={"PDK": "native-process"})
    assert calls == ([filled] if relocated else [])
    assert bool(result.get("ran")) is relocated


@pytest.mark.parametrize("storage", ["archived", "live"])
def test_same_current_attempt_native_sibling_state_valid(tmp_path, monkeypatch, storage):
    project = tmp_path / "project"
    root = project / "reports/native/run1" if storage == "archived" else tmp_path / "live"
    root.mkdir(parents=True)
    if storage == "live":
        monkeypatch.setattr(die.vibeic_temp, "current_run", lambda *a: root)
    stream_path = root / "stream_out/native_a/klayout_streamout"
    fill_path = root / "metal_density_fill/native_b/klayout_filler"
    result_path = fill_path.parent / "vibeic_fillguidelines"
    for path in (stream_path, fill_path, result_path):
        path.mkdir(parents=True)
    stream, filled = str(stream_path / "stream.gds"), str(fill_path / "filled.gds")
    Path(stream).write_bytes(b"neutral original")
    Path(filled).write_bytes(b"neutral fill")
    for directory, gds in [(stream_path, stream), (fill_path, filled), (result_path, filled)]:
        (directory / "state_out.json").write_text(json.dumps({"gds": gds}))
        (directory / "config.json").write_text('{"PDK": "native-process"}')
    (fill_path / "state_in.json").write_text(json.dumps({"gds": stream}))
    if storage == "archived":
        for row, directory in (("stream_out", stream_path), ("metal_density_fill", result_path)):
            d = project / "steps" / row
            d.mkdir(parents=True)
            (d / "result.json").write_text(json.dumps({"reports": [str(directory / "state_out.json")]}))
    from flow_native_adapters import physical_state
    calls = []
    def native(*args):
        calls.append(args[4]["gds"])
        return dict(die._result("native", ran=True), exit_code=0)
    monkeypatch.setattr(die, "_native", native)
    commands = SimpleNamespace(result=lambda **kw: {"reports": [], "tool_seconds": 0, **kw})
    tool = {"step": "final_physical_verification", "steps": ["Magic.DRC"]}
    result = physical_state(project, project, tool, commands, {"delivery_target": "ip_hardmacro"},
                            state={"gds": filled}, config={"PDK": "native-process"})
    assert calls == [filled] and result["ran"]
    # A different attempt of the same fill row is still foreign.
    other = root / "metal_density_fill/native_other/klayout_filler"
    other.mkdir(parents=True)
    alternate = other / "foreign.gds"
    alternate.write_bytes(Path(filled).read_bytes())
    (other / "state_in.json").write_text(json.dumps({"gds": stream}))
    (other / "state_out.json").write_text(json.dumps({"gds": str(alternate)}))
    (result_path / "state_out.json").write_text(json.dumps({"gds": str(alternate)}))
    (fill_path / "state_out.json").write_text(json.dumps({"gds": str(alternate)}))
    calls.clear()
    blocked = physical_state(project, project, tool, commands, {"delivery_target": "ip_hardmacro"},
                             state={"gds": str(alternate)}, config={"PDK": "native-process"})
    assert not calls and not blocked.get("ran")


@pytest.mark.parametrize("stream_options,fill_options,expected,refuse", [
    ({"MAGIC_EXT_USE_GDS": True, "MAGIC_DRC_USE_GDS": True}, {},
     {"MAGIC_EXT_USE_GDS": True, "MAGIC_DRC_USE_GDS": True}, False),
    ({"MAGIC_EXT_USE_GDS": False, "MAGIC_DRC_USE_GDS": False}, {},
     {"MAGIC_EXT_USE_GDS": False, "MAGIC_DRC_USE_GDS": False}, False),
    ({}, {}, {}, False),
    ({"MAGIC_EXT_SHORT_RESISTOR": False}, {}, {"MAGIC_EXT_SHORT_RESISTOR": False}, False),
    ({"MAGIC_EXT_USE_GDS": True}, {"MAGIC_EXT_USE_GDS": False}, {}, True),
    ({"MAGIC_EXT_USE_GDS": False}, {"MAGIC_EXT_USE_GDS": True}, {}, True),
    ({"MAGIC_EXT_USE_GDS": "true"}, {}, {}, True),
    ({}, {"MAGIC_EXT_USE_GDS": False}, {"MAGIC_EXT_USE_GDS": False}, False),
    ({"MAGIC_EXT_USE_GDS": True, "UNRELATED_TEST_OPTION": "stream"},
     {"UNRELATED_TEST_OPTION": "fill"}, {"MAGIC_EXT_USE_GDS": True, "UNRELATED_TEST_OPTION": "fill"}, False),
])
def test_final_macro_current_stream_native_options(tmp_path, monkeypatch, stream_options, fill_options, expected, refuse):
    from flow_native_adapters import physical_state
    stream, filled = _finished_states(tmp_path)
    stream_config = Path(stream).with_name("config.json")
    stream_config.write_text(json.dumps({"PDK":"native-process", **stream_options}))
    l9 = tmp_path/"phase1/generated_docs/L9_INTEGRATION_SPEC.json"
    l9.parent.mkdir(parents=True)
    # Without the inherited explicit opt-out, the validated tie helper would
    # automatically enable the short-resistor option.
    if "MAGIC_EXT_SHORT_RESISTOR" in stream_options:
        l9.write_text(json.dumps({"ties":{"serial":"data"},"ports":[
            {"name":"serial","direction":"output"},{"name":"data","direction":"output"}]}))
    config = {"PDK":"native-process", **fill_options}
    before = dict(config)
    calls=[]
    def native(project,directory,tool,route,state,received):
        calls.append(received)
        return dict(die._result("native",ran=True),exit_code=1)
    monkeypatch.setattr(die,"_native",native)
    commands=SimpleNamespace(result=lambda **kw:{"reports":[],"tool_seconds":0,**kw})
    tool={"step":"final_physical_verification","steps":["Magic.DRC","Magic.SpiceExtraction","Netgen.LVS"]}
    result=physical_state(tmp_path,tmp_path,tool,commands,{"delivery_target":"ip_hardmacro"},
                          state={"gds":filled},config=config)
    assert config==before
    if refuse:
        assert not calls and not result.get("ran")
    else:
        assert calls==[{"PDK":"native-process",**expected}]
        assert result["ran"] and result["exit_code"]==1


def test_final_macro_never_reads_foreign_stream_config(tmp_path, monkeypatch):
    from flow_native_adapters import physical_state
    stream, filled = _finished_states(tmp_path)
    foreign = tmp_path.parent / (tmp_path.name+"-foreign-config.json")
    foreign.write_text('{"MAGIC_EXT_USE_GDS": true}')
    local = Path(stream).with_name("config.json")
    local.unlink()
    local.symlink_to(foreign)
    calls=[]
    def native(*args):
        calls.append(args)
        return dict(die._result("native",ran=True),exit_code=0)
    monkeypatch.setattr(die,"_native",native)
    commands=SimpleNamespace(result=lambda **kw:{"reports":[],"tool_seconds":0,**kw})
    result=physical_state(tmp_path,tmp_path,{"step":"final_physical_verification","steps":["Magic.SpiceExtraction"]},
                          commands,{"delivery_target":"ip_hardmacro"},state={"gds":filled},config={"PDK":"native-process"})
    assert not calls and not result.get("ran")


@pytest.mark.parametrize("owner,count,critical,reporter,expected", [
    (True, 0, 0, True, "PASS"),
    (True, 1, 0, True, "FAIL"),  # actual native passive/PG disconnect observations
    (True, 2, 1, True, "FAIL"),
    (True, None, 0, True, "NOT_MEASURED"),
    (True, 0, 0, False, "NOT_MEASURED"),
    (False, 0, 0, True, "NOT_MEASURED"),
    (False, 1, 0, True, "NOT_MEASURED"),
])
def test_late_a18_required_disconnect_authority(owner, count, critical, reporter, expected):
    metrics = {"design__critical_disconnected_pin__count": critical}
    if count is not None:
        metrics["design__disconnected_pin__count"] = count
    result = {"status": "PASS", "detail": "Native result.", "metrics": metrics, "exit_code": 0,
              "native_steps": [{"name": "Odb.ReportDisconnectedPins", "ran": reporter,
                                "exit_code": 0 if reporter else None,
                                "status": "PASS" if reporter else "NOT_MEASURED"},
                               {"name": "Checker.DisconnectedPins", "ran": True,
                                "exit_code": 0, "status": "PASS"}]}
    judged = die._a18_required_disconnections(result, owner)
    assert judged["status"] == expected
    assert judged["native_steps"] == result["native_steps"]
    assert judged["metrics"] == metrics and judged["exit_code"] == 0


def test_late_a18_native_failure_is_not_overwritten_by_missing_authority():
    result = {"status": "FAIL", "detail": "Existing native failure.",
              "metrics": {}, "exit_code": 1, "native_steps": []}
    assert die._a18_required_disconnections(result, False) == result


@pytest.mark.parametrize("live", [False, True])
def test_late_a18_owner_is_current_actual_state_and_generator(tmp_path, monkeypatch, live):
    project = tmp_path / "project"
    execution = tmp_path / "live-execution" if live else project / "reports/native/actual-execution"
    monkeypatch.setattr(die.vibeic_temp, "current_run", lambda *a: execution if live else tmp_path / "unused-run")
    native_run = execution / "macro_top/run-actual"
    native_run.mkdir(parents=True)
    odb = native_run / "10-odb-reportdisconnectedpins/native.odb"
    odb.parent.mkdir()
    odb.write_bytes(b"neutral exact native view identity")
    marker = native_run / "check-final-pdn.log"
    marker.write_text("native existing final PDN result")
    row = project / "steps/die_floorplan_and_macros"
    attempt = row / "actual-attempt"
    attempt.mkdir(parents=True)
    p = attempt / "state_out.json"
    raw = {"odb": str(odb)}
    p.write_text(json.dumps(raw))
    (attempt / "config.json").write_text(json.dumps({"PDK": "neutral"}))
    final = project / "phase3/analog_top/final_state.json"
    final.parent.mkdir(parents=True)
    final.write_text(json.dumps(raw))
    gen = attempt / "analog_macro_top.json"
    gen.write_text(json.dumps({"producer": "analog_macro_top_gen", "verdict": "WROTE",
                               "deliverable": "HARDMACRO", "stand_in": False}))
    receipt = {"producer": "analog_macro_top_run", "stand_in": False,
               "component_status": "PASS", "run_dir": str(native_run),
               "outputs": [str(final), str(marker)]}
    receipt_path = attempt / "analog_macro_top_run.json"
    receipt_path.write_text(json.dumps(receipt))
    result = row / "result.json"
    result.write_text(json.dumps({"reports": [str(p), str(marker)]}))
    route = {"delivery_target": "ip_hardmacro"}
    assert die._current_a18_route_owner(project, {"odb": str(odb)}, route)
    assert not die._current_a18_route_owner(project, {"odb": str(tmp_path / "foreign.odb")}, route)
    assert not die._current_a18_route_owner(project, {"odb": str(odb)}, {"delivery_target": "gds"})
    receipt["stand_in"] = True
    receipt_path.write_text(json.dumps(receipt))
    assert not die._current_a18_route_owner(project, {"odb": str(odb)}, route)
    receipt["stand_in"] = False
    receipt_path.write_text(json.dumps(receipt))
    result.write_text(json.dumps({"reports": [str(p)]}))
    assert not die._current_a18_route_owner(project, {"odb": str(odb)}, route)
    result.write_text(json.dumps({"reports": [str(p), str(marker)]}))
    final.write_text(json.dumps({"odb": str(tmp_path / "foreign.odb")}))
    assert not die._current_a18_route_owner(project, {"odb": str(odb)}, route)
    final.write_text(json.dumps(raw))
    # Even a matching copied companion, foreign live-looking native run,
    # current result path, and final state do not authorize other-project data.
    foreign = tmp_path / "other-project/reports/native/execution/macro_top/run-foreign"
    foreign.mkdir(parents=True)
    fodb = foreign / "foreign.odb"
    fodb.write_bytes(b"foreign native identity")
    fmarker = foreign / "check-final-pdn.log"
    fmarker.write_text("foreign result")
    for path in (p, final):
        path.write_text(json.dumps({"odb": str(fodb)}))
    receipt.update(run_dir=str(foreign), outputs=[str(final), str(fmarker)])
    receipt_path.write_text(json.dumps(receipt))
    result.write_text(json.dumps({"reports": [str(p), str(fmarker)]}))
    assert not die._current_a18_route_owner(project, {"odb": str(fodb)}, route)


def test_late_a18_entry_removes_stale_disconnect_counts_and_preserves_native_rc(tmp_path, monkeypatch):
    captured = AntennaState({"odb": "actual-selected"}, metrics={
        "design__disconnected_pin__count": 0,
        "design__critical_disconnected_pin__count": 0, "other": 1})
    monkeypatch.setattr(die, "_earlier_state", lambda *args: (captured, {"PDK": "native-process"}))
    monkeypatch.setattr(die, "_current_a18_route_owner", lambda *args: True)
    def native(project, directory, tool, route, state, config):
        assert state.metrics == {"other": 1}
        assert state["odb"] == "actual-selected"
        return {"status": "PASS", "detail": "native actual", "exit_code": 0,
                "metrics": {"design__disconnected_pin__count": 1,
                            "design__critical_disconnected_pin__count": 0},
                "native_steps": [{"name": "Odb.ReportDisconnectedPins", "ran": True,
                                  "exit_code": 0, "status": "PASS"},
                                 {"name": "Checker.DisconnectedPins", "ran": True,
                                  "exit_code": 0, "status": "PASS"}]}
    monkeypatch.setattr(die, "_native", native)
    result = die.execute("routed_candidate_physical_checks", tmp_path, tmp_path, None,
                         route={"delivery_target": "ip_hardmacro"})
    assert result["status"] == "FAIL" and result["exit_code"] == 0
    assert result["native_steps"][-1]["status"] == "PASS"
    assert captured.metrics["design__disconnected_pin__count"] == 0


def _owned_antenna_state(project, monkeypatch, state, config, build="HARDMACRO", *, row="routed_candidate_physical_checks"):
    """Current project-owned State/config and producer's existing build record.

    No native tool is run by these source-only controls.
    """
    folder = project / "steps" / row / "published"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "state_out.json").write_text(json.dumps({**state, "metrics": state.metrics}))
    (folder / "config.json").write_text(json.dumps(config))
    if build is not None:
        (folder / "analog_macro_top.json").write_text(json.dumps({"deliverable": build}))
        (folder / "analog_macro_top_run.json").write_text(json.dumps({"component_status": "PASS"}))
    (folder.parent / "result.json").write_text(json.dumps({"reports": [str(folder / "config.json")], "status": "NOT_MEASURED"}))
    monkeypatch.setattr(die.vibeic_temp, "current_run", lambda: project / "empty-run")
    monkeypatch.setitem(sys.modules, "librelane.state", SimpleNamespace(State=SimpleNamespace(
        load=lambda d: AntennaState({k: v for k, v in d.items() if k != "metrics"}, metrics=d.get("metrics", {})))))
    return folder / "state_out.json"


def test_routed_analog_macro_measures_antenna_on_its_gds(tmp_path, monkeypatch):
    prior = AntennaState({"gds": "routed.gds"}, metrics={
        "klayout__antenna_error__count": 0, "antenna__violating__nets": 2, "other": 9})
    _owned_antenna_state(tmp_path, monkeypatch, prior, {"PDK": "native-process"})

    def native(project, directory, tool, route, state, config):
        assert tool["steps"] == ["OpenROAD.CheckAntennas", "KLayout.Antenna", "Checker.KLayoutAntenna"]
        assert config["KLAYOUT_ANTENNA_REPORT_COUNT_REQUIRED"] is True
        assert state["gds"] == "routed.gds"
        assert state.metrics == {"other": 9}
        return die._result("native violation", ran=True, status="FAIL")

    monkeypatch.setattr(die, "_native", native)
    result = die.execute("antenna_checks", tmp_path, tmp_path, None, route={"delivery_target": "ip_hardmacro"})
    assert result["status"] == "FAIL"
    assert prior.metrics["antenna__violating__nets"] == 2


@pytest.mark.parametrize("target,produced,views,pads", [
    ("ip_hardmacro", True, {"gds": "current.gds"}, []),
    ("ip_hardmacro", True, {}, []),
    ("ip_hardmacro", False, {"gds": "fallback.gds"}, []),
    ("gds", True, {}, []),
    ("gds", True, {"gds": "current.gds"}, ["pad/signal"]),
])
def test_antenna_native_input_owns_only_current_counts_and_population(tmp_path, monkeypatch, target, produced, views, pads):
    # Check the actual adapter's selected State handed to its native consumer.
    # This is an input-ownership control, not a claim of a native measurement.
    counts = {"antenna__violating__nets": 0, "antenna__violating__pins": 0,
              "klayout__antenna_error__count": 0, "antenna__ratio__compared__count": 19}
    prior = AntennaState(views, metrics={**counts, "unrelated": 9})
    config = {"PDK": "native-process", "PAD_PLACE_IO_TERMINALS": pads}
    if produced:
        _owned_antenna_state(tmp_path, monkeypatch, prior, config, "HARDMACRO" if target == "ip_hardmacro" else "DIE")
    else:
        monkeypatch.setattr(die, "_earlier_state", lambda *args: (None, {}))
    def native(project, directory, tool, route, state, config):
        add = (target == "ip_hardmacro" and produced and bool(views.get("gds"))) or (target == "gds" and bool(pads))
        assert tool["steps"] == ["OpenROAD.CheckAntennas"] + (["KLayout.Antenna", "Checker.KLayoutAntenna"] if add else [])
        assert config.get("KLAYOUT_ANTENNA_REPORT_COUNT_REQUIRED", False) is add
        assert state.metrics == {"unrelated": 9}
        return die._result("synthetic neutral input-ownership witness", ran=True, status="PASS")
    calls = []
    def capture(*args):
        calls.append(True)
        return native(*args)
    monkeypatch.setattr(die, "_native", capture)
    result = die.execute("antenna_checks", tmp_path, tmp_path, None, state=prior, config=config, route={"delivery_target": target})
    if not produced and target == "ip_hardmacro" and views.get("gds"):
        assert not calls and result["status"] == "NOT_MEASURED" and not result["metrics"]
    else:
        assert calls == [True]
    assert prior.metrics == {**counts, "unrelated": 9}


@pytest.mark.parametrize("emitted,expected", [
    ({"klayout__antenna_error__count": 0, "antenna__violating__nets": 0, "antenna__violating__pins": 0}, "NOT_MEASURED"),
    ({"klayout__antenna_error__count": 0, "antenna__violating__nets": 0, "antenna__violating__pins": 0, "antenna__ratio__compared__count": 3}, "PASS"),
    ({"klayout__antenna_error__count": 1, "antenna__violating__nets": 0, "antenna__violating__pins": 0, "antenna__ratio__compared__count": 3}, "FAIL"),
])
def test_current_antenna_counts_and_population_keep_original_row_verdict(tmp_path, monkeypatch, emitted, expected):
    import flow_engine as engine
    prior = AntennaState({"gds": "routed.gds"}, metrics={"antenna__ratio__compared__count": 19, "klayout__antenna_error__count": 0})
    _owned_antenna_state(tmp_path, monkeypatch, prior, {"PDK": "native-process"})
    def native(project, directory, tool, route, state, config):
        assert not state.metrics, "inherited report count/population is not a current native input"
        return die._result("neutral emitted report control", ran=True, status="PASS", metrics=emitted)
    monkeypatch.setattr(die, "_native", native)
    result = die.execute("antenna_checks", tmp_path, tmp_path, None, route={"delivery_target": "ip_hardmacro"})
    row = next(r for r in engine.read_json(engine.TABLE)["steps"] if r["name"] == "antenna_checks")
    observed = engine.measure(row["checks"], result["metrics"], {}, {"physical": True, "analog_physical": True, "digital_physical": False})
    assert engine.evaluate(engine.ToolResult(ran=True, exit_code=0), observed) == expected
    assert prior.metrics == {"antenna__ratio__compared__count": 19, "klayout__antenna_error__count": 0}


@pytest.mark.parametrize("selected_build,producer_build,same_gds,expected", [
    ("HARDMACRO", None, False, True),
    ("DIE", None, False, False),
    (None, None, False, False),
    (None, "HARDMACRO", True, True),
    (None, "HARDMACRO", False, False),
    (None, "DIE", True, False),
    ("DIE", "HARDMACRO", True, False),
])
def test_antenna_routed_macro_requires_the_selected_deliverable_build(
        tmp_path, monkeypatch, selected_build, producer_build, same_gds, expected):
    selected_gds = str(tmp_path / "selected.gds")
    config = {"PDK": "native-process", "DESIGN_NAME": "neutral"}
    selected = AntennaState({"gds": selected_gds}, metrics={"klayout__antenna_error__count": 0})
    if producer_build is not None:
        producer_gds = selected_gds if same_gds else str(tmp_path / "different.gds")
        producer = AntennaState({"gds": producer_gds}, metrics={})
        _owned_antenna_state(tmp_path, monkeypatch, producer, config, producer_build,
                             row="analog_top_interconnect_pads_and_power")
    path = _owned_antenna_state(tmp_path, monkeypatch, selected, config, selected_build)
    assert die.earlier_state_path(tmp_path, "antenna_checks") == path
    calls = []
    def native(project, directory, tool, route, state, config):
        calls.append(tool["steps"])
        assert state.get("gds") == selected_gds and state.metrics == {}
        return die._result("neutral captured native input; no native execution")
    monkeypatch.setattr(die, "_native", native)
    result = die.execute("antenna_checks", tmp_path, tmp_path / "work", None,
                         route={"delivery_target": "ip_hardmacro"})
    if expected:
        assert calls == [["OpenROAD.CheckAntennas", "KLayout.Antenna", "Checker.KLayoutAntenna"]]
    else:
        assert not calls and result["status"] == "NOT_MEASURED" and not result["metrics"]
        assert "deliverable" in result["detail"]


@pytest.mark.parametrize("selected_config,expected", [
    ({}, False),
    (None, False),
    ({"PDK": "native-process"}, False),
    ({"PDK": "native-process", "DESIGN_NAME": "other"}, False),
    ({"PDK": "native-process", "DESIGN_NAME": "neutral"}, True),
])
def test_antenna_build_inference_uses_selected_config_not_external(
        tmp_path, monkeypatch, selected_config, expected):
    gds = str(tmp_path / "same.gds")
    producer_config = {"PDK": "native-process", "DESIGN_NAME": "neutral"}
    state = AntennaState({"gds": gds}, metrics={})
    _owned_antenna_state(tmp_path, monkeypatch, state, producer_config, "HARDMACRO",
                        row="analog_top_interconnect_pads_and_power")
    selected = _owned_antenna_state(tmp_path, monkeypatch, state, selected_config, None)
    assert die.earlier_state_path(tmp_path, "antenna_checks") == selected
    assert die._read_json(selected.with_name("config.json")) == (selected_config or {})
    calls = []
    def capture(project, directory, tool, route, state, config):
        calls.append(tool["steps"])
        # Existing external native execution config still works when source
        # identity was established by the selected producer's own config.
        assert config["DESIGN_NAME"] == "neutral"
        return die._result("neutral source capture, no EDA")
    monkeypatch.setattr(die, "_native", capture)
    result = die.execute("antenna_checks", tmp_path, tmp_path / "work", None,
                         config=producer_config, route={"delivery_target": "ip_hardmacro"})
    if expected:
        assert calls == [["OpenROAD.CheckAntennas", "KLayout.Antenna", "Checker.KLayoutAntenna"]]
    else:
        assert not calls and result["status"] == "NOT_MEASURED" and not result["metrics"]


@pytest.mark.parametrize("case", ["missing", "inherited", "absent_file", "truncated", "mismatch", "empty", "bare", "complete", "failure"])
def test_native_rcx_needs_its_own_completed_spice(tmp_path, monkeypatch, case):
    import flow_engine

    folder = tmp_path / "magic_rcx"
    folder.mkdir()
    path = (tmp_path if case == "inherited" else folder) / "top.rcx.spice"
    if case != "absent_file":
        body = "+ c d\n* no devices\n" if case == "empty" else "R1 a b 4\nC1 a 0 1f\n"
        end = {"truncated": "", "mismatch": ".ends wrong", "bare": ".ends"}.get(case, ".ends top")
        path.write_text(".subckt top a b\n" + body + end + "\n")
    state = {"spice": "layout.spice"} if case == "missing" else {"spice_rcx": str(path)}
    (folder / "state_out.json").write_text(json.dumps(state))
    code = int(case == "failure")

    def execute(self, directory, tool):
        return flow_engine.ToolResult(True, code, native_steps=[{
            "name": "Magic.RCX", "reports": str(folder), "ran": True, "exit_code": code,
            "status": "FAIL" if code else "PASS"}])

    monkeypatch.setattr(flow_engine.NativeChain, "execute", execute)
    result = die._native(tmp_path, tmp_path / "work", die.NATIVE["candidate_parasitic_extraction"],
                         {"delivery_target": "shippable_gds"}, object(), {"DESIGN_NAME": "top"})
    assert result["status"] == ("FAIL" if code else "PASS" if case in ("complete", "bare") else "NOT_MEASURED")


@pytest.mark.parametrize("latest", ["klayout_filler", "vibeic_denserfill/density"])
def test_relocated_density_child_does_not_replace_final_fill(tmp_path, monkeypatch, latest):
    import os
    row = "metal_density_fill"
    monkeypatch.setattr(die.vibeic_temp, "current_run", lambda: tmp_path / "live")
    root = tmp_path / "reports/native/run" / row / "native_x"
    final = root / "vibeic_fillguidelines/state_out.json"
    child = root / latest / "state_out.json"
    result = tmp_path / "steps" / row / "result.json"
    result.parent.mkdir(parents=True)
    for path, data, stamp in [
        (final, {"gds": "final.gds", "metrics": {"design__core__bbox": "1 2 3 4"}}, 1),
        (child, {"gds": "first.gds" if latest == "klayout_filler" else "final.gds"}, 2),
    ]:
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(data))
        path.with_name("config.json").write_text("{}")
        os.utime(path, (stamp, stamp))
    result.write_text(json.dumps({"reports": [str(child), str(final)]}))
    assert die.state_path_for_rows(tmp_path, [row]) == final
    result.write_text(json.dumps({"reports": [str(child)]}))
    assert die.state_path_for_rows(tmp_path, [row]) == child
