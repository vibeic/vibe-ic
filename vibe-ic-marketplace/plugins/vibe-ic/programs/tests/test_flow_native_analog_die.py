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
        return die._result('native report', status=status, ran=status != 'NOT_MEASURED',
                           metrics={'native_errors': 2 if status == 'FAIL' else 0})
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
        assert not state.metrics.keys() & {"antenna__violating__nets", "antenna__violating__pins"}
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
        "antenna__violating__nets": 99, "antenna__violating__pins": 99,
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
        assert selected_state.metrics == (metrics if target == "ip_hardmacro" else {})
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
        return {"odb": state["odb"]}

    monkeypatch.setattr(die, "_native", native)
    result = die.execute(consumer, tmp_path, tmp_path / "work", None,
                         route={"delivery_target": "ip_hardmacro"})
    assert result["odb"] == ("old_digital.odb" if published else "current_analog")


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
])
def test_macro_extraction_preserves_tied_boundary_ports(tmp_path, monkeypatch, target, ties, override, expected):
    l9 = tmp_path / "phase1/generated_docs/L9_INTEGRATION_SPEC.json"
    l9.parent.mkdir(parents=True)
    l9.write_text(json.dumps({"ties": ties}))
    config = {"DESIGN_NAME": "sample"}
    if override is not None:
        config["MAGIC_EXT_SHORT_RESISTOR"] = override
    original = dict(config)
    monkeypatch.setattr(die, "_native", lambda *args: args[-1])
    result = die.execute("routed_candidate_physical_checks", tmp_path, tmp_path, None,
                         state=SimpleNamespace(metrics={}), config=config, route={"delivery_target": target})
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
    state = {"gds": "stream.gds"}
    monkeypatch.setattr(die, "_earlier_state", lambda project, step: (state, config))
    monkeypatch.setattr(die, "state_path_for_rows", lambda project, rows: rows[0])
    monkeypatch.setattr(die, "_read_json", lambda path: {"ties": [["a", "b"]], "gds": state["gds"]})

    def native(project, directory, selected, route, previous, settings):
        assert previous is state and selected == tool
        assert settings.get("MAGIC_EXT_SHORT_RESISTOR") is (True if name == "final_physical_verification" else None)
        return dict(die._result("native", ran=True), exit_code=1)

    monkeypatch.setattr(die, "_native", native)
    commands = SimpleNamespace(result=lambda: {"reports": [], "tool_seconds": 0})
    result = physical_state(tmp_path, tmp_path, tool, commands, {"delivery_target": "ip_hardmacro"})
    assert result["ran"] and result["exit_code"] == 1
    assert config == {"PDK": "native-process"}


@pytest.mark.parametrize("stream", ["original.gds", "replacement.gds"])
def test_macro_final_checks_follow_current_stream(tmp_path, monkeypatch, stream):
    from flow_native_adapters import physical_state

    for row, gds in [("stream_out", stream), ("metal_density_fill", "filled.gds")]:
        folder = tmp_path / "steps" / row / "attempt"
        folder.mkdir(parents=True)
        (folder / "config.json").write_text('{"PDK": "native-process"}')
        (folder / "state_out.json").write_text(json.dumps({"gds": str(folder / gds)}))
        (folder.parent / "result.json").write_text(json.dumps({"reports": [str(folder / "state_out.json")]}))
    (folder / "state_in.json").write_text(json.dumps({"gds": str(tmp_path / "steps/stream_out/attempt/original.gds")}))
    monkeypatch.setitem(sys.modules, "librelane.state", SimpleNamespace(State=SimpleNamespace(load=lambda data: data)))
    calls = []

    def native(project, directory, tool, route, state, config):
        calls.append(state["gds"])
        return dict(die._result("native", ran=True), exit_code=0)

    monkeypatch.setattr(die, "_native", native)
    commands = SimpleNamespace(result=lambda **kw: {"reports": [], "tool_seconds": 0, **kw})
    tool = {"step": "final_physical_verification", "steps": ["Magic.DRC"]}
    result = physical_state(tmp_path, tmp_path, tool, commands, {"delivery_target": "ip_hardmacro"})
    if stream == "replacement.gds":
        assert not calls and "stream" in result["detail"]
    else:
        assert calls == [str(folder / "filled.gds")] and result["ran"]
