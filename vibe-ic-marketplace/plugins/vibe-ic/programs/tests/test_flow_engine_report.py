import json

import flow_engine as engine


def test_report_preserves_plain_row_and_native_durations(tmp_path):
    name = engine.read_json(engine.TABLE)["steps"][0]["name"]
    row = {"name": name, "title": "Neutral measurement", "status": "PASS", "metrics": [],
           "tool_exit_code": 0, "tool_seconds": 9, "program_seconds": 1, "ai_seconds": 2,
           "wall_seconds": 10, "tool_ran": True,
           "native_steps": [{"name": "Neutral native tool", "tool_seconds": 9}]}
    engine.write_json(tmp_path / "steps" / name / "result.json", row)
    engine.write_json(tmp_path / "reports/flow_engine.json", {
        "steps": [row], "selected_names": [name], "selected": 1})
    refreshed = engine.refresh_report(tmp_path)
    assert {key: refreshed[key] for key in ("tool_seconds", "program_seconds", "ai_seconds", "wall_seconds")} == {
        "tool_seconds": 9, "program_seconds": 1, "ai_seconds": 2, "wall_seconds": 10}
    assert refreshed["steps"][0]["native_steps"] == row["native_steps"]


def test_every_row_names_what_produced_it_and_the_verdict_does_not_read_it(tmp_path, monkeypatch):
    import flow_ppa_record

    row = {"name": "neutral_row", "title": "Neutral measurement", "checks": []}
    known = {"plugin_version": "9.8.7", "plugin_commit": "a" * 40,
             "image": {"reference": "registry/eda:1", "version": "1"}}
    unknown = {"plugin_version": None, "plugin_commit": None, "image": {"reference": None, "version": None}}

    def finish(produced, code):
        monkeypatch.setattr(flow_ppa_record, "row_record", lambda: produced)
        native = engine.ToolResult(ran=True, exit_code=code, native_steps=[
            {"name": "tool", "ran": True, "exit_code": code}])
        (tmp_path / "steps/neutral_row").mkdir(parents=True, exist_ok=True)
        result = engine.finish_step(tmp_path, row, {"kind": "command"}, native, {}, {}, elapsed=0)
        return {key: value for key, value in result.items() if not key.endswith("_seconds")}

    for code, status in ((0, "PASS"), (1, "FAIL")):
        with_record, without = finish(known, code), finish(unknown, code)
        assert with_record.pop("produced_by") == known
        assert without.pop("produced_by") == unknown
        assert with_record == without and with_record["status"] == status


def test_the_row_record_states_the_running_image_and_leaves_an_unstated_one_unknown(monkeypatch):
    import flow_ppa_record

    monkeypatch.setenv("VIBEIC_EDA_IMAGE", "registry/eda:1")
    monkeypatch.setenv("VIBEIC_EDA_VERSION", "1")
    assert flow_ppa_record.row_record()["image"] == {"reference": "registry/eda:1", "version": "1"}
    assert flow_ppa_record.row_record()["plugin_version"] == flow_ppa_record.plugin_version() is not None
    monkeypatch.delenv("VIBEIC_EDA_IMAGE")
    monkeypatch.delenv("VIBEIC_EDA_VERSION")
    assert flow_ppa_record.row_record()["image"] == {"reference": None, "version": None}


def test_a_retained_row_without_the_record_stays_readable(tmp_path):
    path = tmp_path / "steps/old/result.json"
    engine.write_json(path, {"name": "old", "status": "PASS"})
    assert engine.retained_step_result(path) == {"name": "old", "status": "PASS"}
    engine.record_review(tmp_path, "old", 1.0)
    assert "produced_by" not in engine.read_json(path)


def test_untimed_review_preserves_native_failure_and_unknown_total(tmp_path, monkeypatch):
    import sys

    path = tmp_path / "steps/neutral/result.json"
    engine.write_json(path, {"name": "neutral", "status": "FAIL", "tool_exit_code": 1})
    args = ["flow_engine.py", "review", "--project", str(tmp_path), "--step", "neutral"]
    monkeypatch.setattr(sys, "argv", args + ["--finding", "Incorrect output"])
    assert engine.main() == 0
    row = engine.read_json(path)
    assert row["ai_review"] == "FINDING" and row["ai_finding"] == "Incorrect output"
    assert row["status"] == "FAIL" and row["tool_exit_code"] == 1
    assert row["ai_seconds"] is None
    engine.record_review(tmp_path, "neutral", 3.0)
    assert engine.read_json(path)["ai_seconds"] is None
    monkeypatch.setattr(sys, "argv", args + ["--seconds", "nan"])
    assert engine.main() == 2
    monkeypatch.setattr(sys, "argv", args + ["--step", "absent"])
    assert engine.main() == 2
    assert not (tmp_path / "steps/absent/result.json").exists()
