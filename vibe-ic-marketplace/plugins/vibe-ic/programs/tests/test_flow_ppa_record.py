import json
import sys

import flow_ppa_record as record
from flow_ppa_comparison import compare_fields, trial_fields


def steps(tmp_path):
    manifest = tmp_path / "activity/activity.json"
    manifest.parent.mkdir()
    manifest.write_text(json.dumps({"tb": "/p/sim/tb/case_3.v", "scope": "case_3/dut"}))
    measured = {"power__total": 9e-3, "power__total__corner:max_ff": 9e-3, "power__total__corner:nom_tt": 7e-3,
                "timing__setup__ws": 7.0, "timing__setup__ws__corner:max_ss": 7.0,
                "timing__setup__ws__corner:nom_tt": 12.0, "timing__hold__ws": .18,
                "timing__hold__ws__corner:max_ff": .18, "timing__hold__ws__corner:nom_tt": .49}
    return [{"name": "post_route_timing_repair", "native_metrics": measured,
             "native_steps": [{"name": "OpenROAD.RCX"}, {"name": "OpenROAD.STAPostPNR"}]},
            {"name": "functional_activity_and_external_loads", "status": "PASS",
             "native_metrics": {"activity__annotated_pin_count": 63, "power__total__corner:nom_tt": 5.6e-3},
             "native_steps": [{"name": "sta"}], "reports": [str(manifest)]},
            {"name": "candidate_power_analysis", "native_metrics": dict(measured), "native_steps": []}]


def merged(rows):
    out = {}
    for row in rows:
        out.update(row["native_metrics"])
    return out


def test_headline_corners_and_power_basis_name_the_measuring_step(tmp_path):
    rows = steps(tmp_path)
    metrics = merged(rows)
    assert record.headline_corners(metrics) == {"timing__setup__ws": ["max_ss"], "timing__hold__ws": ["max_ff"],
                                                "power__total": ["max_ff"]}
    power = record.power_basis(rows, metrics)
    assert power["power__total"]["step"] == "post_route_timing_repair"
    assert power["power__total"]["tool"] == "OpenROAD.STAPostPNR"
    assert power["power__total"]["activity"].startswith("vectorless")
    assert power["step77"] == {"status": "PASS", "corner": "nom_tt", "power__total": 5.6e-3,
                               "activity__annotated_pin_count": 63,
                               "scenario": "/p/sim/tb/case_3.v", "scope": "case_3/dut"}


def test_power_without_a_named_activity_is_not_measured():
    rows = [{"name": "imported", "native_metrics": {"power__total": 1e-3}, "native_steps": []}]
    power = record.power_basis(rows, merged(rows))
    assert power["power__total"]["activity"].startswith("NOT_MEASURED")
    assert power["step77"] is None


def test_area_record_keeps_native_names_and_says_how_the_die_was_set():
    metrics = {"design__instance__area__stdcell": 531716, "design__instance__utilization": 1.082,
               "design__die__area": 3166240.0, "design__instance__area__class:fill_cell": 463802}
    fixed = record.area_record(metrics, {"FP_SIZING": "absolute", "DIE_AREA": [0, 0, 1, 1]})
    assert fixed["design__instance__area__stdcell"] == 531716
    assert fixed["classes"] == {"design__instance__area__class:fill_cell": 463802}
    assert fixed["die"].startswith("fixed die")
    assert record.area_record(metrics, {"FP_SIZING": "relative"})["die"].startswith("die from utilisation")
    assert record.area_record(metrics, {})["die"].startswith("NOT_MEASURED")


def test_tool_versions_are_what_the_tools_print(monkeypatch):
    monkeypatch.setattr(record, "TOOLS", {"Good": [sys.executable, "-c", "print('Tool 1.2.3'); print('more')"],
                                          "Bad": [sys.executable, "-c", "import sys; sys.exit(3)"],
                                          "Missing": ["vibeic-no-such-tool", "--version"]})
    record.tool_versions.cache_clear()
    try:
        versions = record.tool_versions()
    finally:
        record.tool_versions.cache_clear()
    assert versions["Good"]["version"] == "Tool 1.2.3"
    assert versions["Bad"]["version"] is None and versions["Bad"]["reason"].startswith("NOT_MEASURED: exit 3")
    assert versions["Missing"]["version"] is None and versions["Missing"]["reason"].startswith("NOT_MEASURED")


def test_run_record_names_image_and_plugin_version(monkeypatch):
    monkeypatch.setenv("VIBEIC_EDA_IMAGE", "ghcr.io/vibeic/vibeic-eda:0.5.0")
    monkeypatch.setenv("VIBEIC_EDA_VERSION", "0.5.0")
    monkeypatch.setattr(record, "tool_versions", lambda: {})
    run = record.run_record()
    assert run["image"] == {"reference": "ghcr.io/vibeic/vibeic-eda:0.5.0", "version": "0.5.0"}
    assert run["plugin_version"] == json.loads((record.PLUGIN / ".claude-plugin/plugin.json").read_text())["version"]


def test_same_die_is_a_fixed_die_not_a_win():
    a = trial_fields({"metrics": {"design__die__area": 100.0, "design__instance__area__stdcell": 40}})
    b = trial_fields({"metrics": {"design__die__area": 100.0, "design__instance__area__stdcell": 50}})
    rows = compare_fields(a, b)
    assert rows["die_area"]["verdict"] == "FIXED_DIE"
    assert rows["stdcell_area"]["verdict"] == "SUBJECT_BETTER"
    smaller = compare_fields(trial_fields({"metrics": {"design__die__area": 90.0}}), b)
    assert smaller["die_area"]["verdict"] == "SUBJECT_BETTER"


def _git(where, *args):
    import subprocess
    return subprocess.run(["git", "-C", str(where), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                          check=True, capture_output=True, text=True).stdout.strip()


def test_plugin_commit_is_the_plugins_own_checkout_or_the_named_one_or_unknown(tmp_path, monkeypatch):
    plugin = tmp_path / "repo/plugin"
    manifest = plugin / ".claude-plugin/plugin.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text('{"version": "9.8.7"}')
    _git(tmp_path, "init", "-q", "repo")
    (tmp_path / "repo/other").write_text("x")
    _git(tmp_path / "repo", "add", "other")
    _git(tmp_path / "repo", "commit", "-qm", "someone else's repository")
    monkeypatch.setattr(record, "PLUGIN", plugin)
    monkeypatch.delenv("VIBEIC_PLUGIN_COMMIT", raising=False)

    def commit():
        record.plugin_commit.cache_clear()
        return record.plugin_commit()

    try:
        # Untracked in that repository: its commit is not the plugin's.
        assert commit() is None
        monkeypatch.setenv("VIBEIC_PLUGIN_COMMIT", "b" * 40)
        assert commit() == "b" * 40
        _git(tmp_path / "repo", "add", "plugin")
        _git(tmp_path / "repo", "commit", "-qm", "plugin")
        head = _git(tmp_path / "repo", "rev-parse", "HEAD")
        assert commit() == head
        manifest.write_text('{"version": "9.8.8"}')
        assert commit() == head + "-dirty"
    finally:
        record.plugin_commit.cache_clear()
