from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("librelane")
from librelane.state import DesignFormat
from librelane.steps import StepError, StepException

import flow_ic_checks as checks


RULES = ("LU.a", "LU.b", "LU.c", "LU.c1", "LU.d", "LU.d1")


def ihp_case(tmp_path, monkeypatch, *, errors=None, omitted=None,
             completion=True, returncode=0, write_report=True, unassigned=False):
    from flow_native_adapters import Commands

    errors = errors or {}
    tech = tmp_path / "ihp-sg13g2/libs.tech/klayout/tech/drc"
    for path in (tech / "ihp-sg13g2.drc", tech / "rule_decks/sg13g2_maximal.drc"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("native PDK entry\n")
    step = SimpleNamespace(step_dir=str(tmp_path), config={"PDK_ROOT": str(tmp_path),
        "PDK": "ihp-sg13g2", "DESIGN_NAME": "device"})
    state = {DesignFormat.GDS: str(tmp_path / "actual.gds")}
    calls = []

    def run(self, argv, *args, **kwargs):
        argv = list(map(str, argv))
        calls.append(argv)
        options = dict(arg.split("=", 1) for arg in argv if "=" in arg)
        entry = Path(argv[argv.index("-r") + 1]).name
        names = ("LU.b",) if entry == "ihp-sg13g2.drc" else tuple(r for r in RULES if r != "LU.b")
        names = [rule for rule in names if rule != omitted]
        categories = "".join(f"<category><name>{rule}</name></category>" for rule in names)
        items = "".join(f"<item><category>'{rule}'</category></item>"
                        for rule, count in errors.items() if rule in names or rule == "Other.rule"
                        for _ in range(count))
        if unassigned:
            items += "<item><cell>top</cell></item>"
        if write_report:
            Path(options["report"]).write_text(
                f"<report-database><categories>{categories}</categories><items>{items}</items></report-database>")
        text = ("KLayout DRC run for tables 'latchup' completed in 1 seconds"
                if entry == "ihp-sg13g2.drc" else
                "KLayout DRC run for maximum ruleSet completed in 1 seconds")
        return SimpleNamespace(returncode=returncode, stdout=text if completion else "started", stderr="")

    monkeypatch.setattr(Commands, "run", run)
    return step, state, calls


@pytest.mark.parametrize("count", [0, 2])
def test_ihp_consumes_only_six_native_lu_populations(tmp_path, monkeypatch, count):
    step, state, calls = ihp_case(tmp_path, monkeypatch, errors={"LU.b": count, "Other.rule": 9})
    assert checks.LatchupRules.run(step, state)[1] == {"final_perc_latchup_errors": count}
    assert len(calls) == 2
    assert all(f"input={state[DesignFormat.GDS]}" in call for call in calls)
    assert "tables=latchup" in calls[0] and "precheck_drc=false" in calls[0]
    assert "latchUpRules=true" in calls[1]
    assert all("klayout" == call[0] and "run_mode=deep" in call for call in calls)
    assert not list(tmp_path.glob("*context*"))
    assert not list(tmp_path.glob("*supplies*"))


def test_ihp_counts_each_native_rule_without_io_inputs_or_report(tmp_path, monkeypatch):
    step, state, calls = ihp_case(tmp_path, monkeypatch, errors={rule: i + 1 for i, rule in enumerate(RULES)})
    assert checks.LatchupRules.run(step, state)[1] == {"final_perc_latchup_errors": 21}
    assert len(calls) == 2
    assert all("sg13g2.lvs" not in " ".join(call) for call in calls)


@pytest.mark.parametrize("rule", RULES)
def test_ihp_missing_graded_rule_cannot_be_zero(tmp_path, monkeypatch, rule):
    step, state, _ = ihp_case(tmp_path, monkeypatch, omitted=rule)
    with pytest.raises(StepException, match="NOT_MEASURED"):
        checks.LatchupRules.run(step, state)


def test_ihp_incomplete_native_run_cannot_be_zero(tmp_path, monkeypatch):
    step, state, _ = ihp_case(tmp_path, monkeypatch, completion=False)
    with pytest.raises(StepException, match="NOT_MEASURED"):
        checks.LatchupRules.run(step, state)


def test_ihp_missing_native_report_cannot_reuse_old_zero(tmp_path, monkeypatch):
    step, state, _ = ihp_case(tmp_path, monkeypatch, write_report=False)
    (tmp_path / "ihp_lu_b.lyrdb").write_text("old zero")
    with pytest.raises(StepException, match="NOT_MEASURED"):
        checks.LatchupRules.run(step, state)
    assert not (tmp_path / "ihp_lu_b.lyrdb").exists()


def test_ihp_native_failure_remains_failure(tmp_path, monkeypatch):
    step, state, _ = ihp_case(tmp_path, monkeypatch, returncode=7)
    with pytest.raises(StepError, match="exited with code 7"):
        checks.LatchupRules.run(step, state)


def test_ihp_missing_installed_deck_is_controlled(tmp_path, monkeypatch):
    step, state, calls = ihp_case(tmp_path, monkeypatch)
    (tmp_path / "ihp-sg13g2/libs.tech/klayout/tech/drc/rule_decks/sg13g2_maximal.drc").unlink()
    with pytest.raises(StepException, match="NOT_MEASURED"):
        checks.LatchupRules.run(step, state)
    assert calls == []


def test_ihp_declared_scope_is_six_lu_rules_and_excludes_io_guidance():
    from flow_engine import TABLE, choose_tool, read_json
    row = next(r for r in read_json(TABLE)["steps"] if r["name"] == "final_perc_esd_and_latch_up")
    # The chip (digital or mixed die) profile; an analog-only die runs the same steps via the analog adapter.
    tool = choose_tool(row["tool"], {"ic": True, "analog_physical": False, "digital_physical": True, "parent_checks_pad_esd": False})
    assert "VibeIC.ElectricalRules" in tool["steps"]
    for rule in RULES:
        assert rule in row["applicability_reason"]
    assert "7.2.1" in row["applicability_reason"]
    assert "outside" in row["applicability_reason"]
    assert {c["metric"]: c["limit"] for c in row["checks"]} == {
        "final_perc_latchup_errors": 0, "cvc_electrical_errors": 0,
        "cvc_overvoltage_errors_at_declared_max_supply": 0, "final_esd_topology_errors": 0}


def test_unassigned_item_cannot_hide_or_clear_a_latchup_hit(tmp_path, monkeypatch):
    step, state, _ = ihp_case(tmp_path, monkeypatch, errors={"Other.rule": 1}, unassigned=True)
    with pytest.raises(StepException, match="NOT_MEASURED"):
        checks.LatchupRules.run(step, state)
    step, state, _ = ihp_case(tmp_path, monkeypatch, errors={"LU.b": 1}, unassigned=True)
    assert checks.LatchupRules.run(step, state)[1]["final_perc_latchup_errors"] == 1
