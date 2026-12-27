import json
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("librelane")
from librelane.state import DesignFormat
from librelane.steps import StepException
from librelane.steps.magic import DRC as MagicDRC

import flow_ic_checks as checks


class Config(dict):
    def copy(self, **updates):
        return Config({**self, **updates})


def sky_case(tmp_path, monkeypatch, *, magic_counts=None, summary=None,
             magic_count=None, write_magic=True, write_klayout=True):
    from flow_native_adapters import Commands
    import _klayout_launch

    magic_counts = magic_counts or {}
    if summary is None:
        summary = {"verdict": "PASS", "violations": 0, "errors": [],
                   "rules": {rule: {"checked": 0, "violations": 0}
                             for rule in ("chipint.1", "chipint.2")}}
    engine = tmp_path / "native/sky130_latchup.py"
    engine.parent.mkdir()
    engine.write_text("native checker\n")
    monkeypatch.setattr(_klayout_launch, "find_engine", lambda *args: engine)
    step = SimpleNamespace(step_dir=str(tmp_path), toolbox=object(), config=Config({
        "PDK": "sky130A", "PDK_ROOT": str(tmp_path), "DESIGN_NAME": "device",
        "MAGIC_DRC_USE_GDS": False, "MAGIC_DRC_MAGLEFS": ["authored.mag"]}))
    state = {DesignFormat.GDS: str(tmp_path / "actual.gds")}
    calls = []

    class NativeMagic:
        def __init__(self, config, state_in):
            calls.append(("magic", config, state_in))

        def start(self, *, toolbox, step_dir):
            assert toolbox is step.toolbox
            root = Path(step_dir) / "reports"
            root.mkdir(parents=True)
            if write_magic:
                categories = "".join(f"<category><name>{r}</name></category>" for r in magic_counts)
                items = "".join(f"<item><category>'{r}'</category></item>"
                                for r, n in magic_counts.items() for _ in range(n))
                (root / "drc.magic.lyrdb").write_text(
                    f"<report-database><categories>{categories}</categories><items>{items}</items></report-database>")
            total = sum(magic_counts.values()) if magic_count is None else magic_count
            return SimpleNamespace(metrics={"magic__drc_error__count": total})

    monkeypatch.setattr(checks, "MagicDRC", NativeMagic, raising=False)

    def run(self, argv, *args, **kwargs):
        argv = list(map(str, argv))
        calls.append(("klayout", argv))
        environment = dict(word.split("=", 1) for word in argv[1:-4])
        if write_klayout:
            Path(environment["PL_OUT"]).write_text(json.dumps(summary))
        return SimpleNamespace(returncode=0, stdout="native complete", stderr="")

    monkeypatch.setattr(Commands, "run", run)
    return step, state, calls


def test_clean_magic_can_have_no_fired_categories(tmp_path, monkeypatch):
    step, state, calls = sky_case(tmp_path, monkeypatch)
    assert checks.LatchupRules.run(step, state)[1] == {"final_perc_latchup_errors": 0}
    assert calls[0][0] == "magic"
    assert calls[0][1]["MAGIC_DRC_USE_GDS"] is True
    assert calls[0][1]["MAGIC_DRC_MAGLEFS"] == ["authored.mag"]
    assert calls[0][2] is state
    assert f"PL_GDS={state[DesignFormat.GDS]}" in calls[1][1]
    assert calls[1][1][-4:] == ["klayout", "-b", "-r", str(tmp_path / "native/sky130_latchup.py")]


def test_counts_only_three_native_magic_lu_ids_and_two_chipint_ids(tmp_path, monkeypatch):
    summary = {"verdict": "FAIL", "violations": 4, "errors": [],
               "rules": {"chipint.1": {"checked": 8, "violations": 1},
                         "chipint.2": {"checked": 8, "violations": 3}}}
    step, state, _ = sky_case(tmp_path, monkeypatch, magic_counts={
        "LU.2": 1, "LU.2.1": 2, "LU.3": 3, "poly.9": 12}, summary=summary)
    assert checks.LatchupRules.run(step, state)[1] == {"final_perc_latchup_errors": 10}


def test_non_latchup_magic_findings_remain_in_original_report(tmp_path, monkeypatch):
    step, state, _ = sky_case(tmp_path, monkeypatch, magic_counts={"poly.9": 5})
    assert checks.LatchupRules.run(step, state)[1] == {"final_perc_latchup_errors": 0}
    assert "poly.9" in (tmp_path / "magic/reports/drc.magic.lyrdb").read_text()


def test_verified_seal_uses_native_views_without_subtracting_findings(tmp_path, monkeypatch):
    import sealring.latchup_abstract
    step, state, calls = sky_case(tmp_path, monkeypatch, magic_counts={"LU.3": 2})
    monkeypatch.setattr(sealring.latchup_abstract, "matching_views", lambda *args: ["pdk-seal.mag"])
    assert checks.LatchupRules.run(step, state)[1] == {"final_perc_latchup_errors": 2}
    assert calls[0][1]["MAGIC_DRC_MAGLEFS"] == ["authored.mag", "pdk-seal.mag"]
    assert calls[0][2] is state
    assert f"PL_GDS={state[DesignFormat.GDS]}" in calls[1][1]


def test_magic_constructor_variables_are_available_at_parent_instantiation():
    assert {v.name for v in MagicDRC.config_vars} <= {v.name for v in checks.LatchupRules.config_vars}


@pytest.mark.parametrize("summary", [
    {"verdict": "ERROR", "violations": 0, "errors": ["Cannot read layout"]},
    {"verdict": "PASS", "violations": 0, "errors": [], "rules": {}},
    {"verdict": "PASS", "violations": 0, "errors": ["Incomplete"],
     "rules": {r: {"checked": 1, "violations": 0} for r in ("chipint.1", "chipint.2")}},
    {"verdict": "PASS", "violations": 0, "errors": [],
     "rules": {r: {"checked": 1, "violations": 1} for r in ("chipint.1", "chipint.2")}},
    {"verdict": "FAIL", "violations": 0, "errors": [],
     "rules": {r: {"checked": 1, "violations": 0} for r in ("chipint.1", "chipint.2")}},
    {"verdict": "PASS", "violations": 0, "errors": [],
     "rules": {r: {"checked": None, "violations": 0} for r in ("chipint.1", "chipint.2")}},
])
def test_incomplete_or_contradictory_native_chipint_report_is_not_pass(tmp_path, monkeypatch, summary):
    step, state, _ = sky_case(tmp_path, monkeypatch, summary=summary)
    with pytest.raises(StepException, match="NOT_MEASURED"):
        checks.LatchupRules.run(step, state)


@pytest.mark.parametrize("missing", ["magic", "klayout"])
def test_missing_native_report_is_not_clean(tmp_path, monkeypatch, missing):
    step, state, _ = sky_case(tmp_path, monkeypatch, write_magic=missing != "magic",
                             write_klayout=missing != "klayout")
    with pytest.raises(StepException, match="NOT_MEASURED"):
        checks.LatchupRules.run(step, state)


def test_missing_native_engine_does_not_run_magic_unnecessarily(tmp_path, monkeypatch):
    import _klayout_launch
    step, state, calls = sky_case(tmp_path, monkeypatch)
    monkeypatch.setattr(_klayout_launch, "find_engine", lambda *args: None)
    with pytest.raises(StepException, match="NOT_MEASURED"):
        checks.LatchupRules.run(step, state)
    assert calls == []


def test_step90_declares_exact_public_scope_and_retains_electrical_limits():
    from flow_engine import TABLE, choose_tool, read_json
    row = next(r for r in read_json(TABLE)["steps"] if r["name"] == "final_perc_esd_and_latch_up")
    # The chip (digital or mixed die) profile; an analog-only die runs the same steps via the analog adapter.
    tool = choose_tool(row["tool"], {"ic": True, "analog_physical": False, "digital_physical": True, "parent_checks_pad_esd": False})
    assert "VibeIC.ElectricalRules" in tool["steps"]
    for rule in ("LU.2", "LU.2.1", "LU.3", "chipint.1", "chipint.2"):
        assert rule in row["applicability_reason"]
    assert "private" in row["applicability_reason"]
    assert {c["metric"]: c["limit"] for c in row["checks"]} == {
        "final_perc_latchup_errors": 0, "cvc_electrical_errors": 0,
        "cvc_overvoltage_errors_at_declared_max_supply": 0, "final_esd_topology_errors": 0}


def test_corrupt_magic_report_is_not_an_empty_clean_run(tmp_path, monkeypatch):
    step, state, _ = sky_case(tmp_path, monkeypatch)
    original = checks.MagicDRC.start

    def start(self, **kwargs):
        result = original(self, **kwargs)
        (Path(kwargs["step_dir"]) / "reports/drc.magic.lyrdb").write_text("<broken")
        return result

    monkeypatch.setattr(checks.MagicDRC, "start", start)
    with pytest.raises(StepException, match="NOT_MEASURED"):
        checks.LatchupRules.run(step, state)
