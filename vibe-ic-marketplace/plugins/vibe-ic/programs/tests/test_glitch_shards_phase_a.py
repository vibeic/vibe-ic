"""Step 70 sharded path inside the flow: with VIBEIC_GLITCH_SHARDS set and no prepared round, GlitchNoise prepares into
the shard directory and stops NOT_MEASURED (glitch_shards_prepared) without simulating; with a prepared round it loads it,
merges the shard results and simulates the missing ranges, as before."""
import pytest

pytest.importorskip("librelane")
from librelane.steps.step import StepException

import flow_ic_checks
from flow_ic_checks import GlitchNoise
from glitch_shards import IncompleteRound


def _step(monkeypatch, outcome):
    calls = []

    def measure(self, state_in, **options):
        calls.append(options)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome
    monkeypatch.setattr(GlitchNoise, "measure", measure)
    return object.__new__(GlitchNoise), calls


def test_an_empty_shard_directory_is_prepared_and_the_row_is_not_measured(monkeypatch, tmp_path):
    monkeypatch.setenv("VIBEIC_GLITCH_SHARDS", str(tmp_path / "shards"))
    step, calls = _step(monkeypatch, IncompleteRound("tier2 has 0/12 case results"))
    with pytest.raises(StepException, match=r"^NOT_MEASURED: glitch_shards_prepared: tier2 has 0/12"):
        step.run(None)
    assert calls == [{"shard_directory": str(tmp_path / "shards")}]  # prepare path: no complete_missing, no simulation


def test_a_prepared_round_with_nothing_pending_returns_its_result(monkeypatch, tmp_path):
    monkeypatch.setenv("VIBEIC_GLITCH_SHARDS", str(tmp_path / "shards"))
    step, calls = _step(monkeypatch, ({}, {"glitch__margin_violation__count": 0}))
    assert step.run(None) == ({}, {"glitch__margin_violation__count": 0})
    assert calls == [{"shard_directory": str(tmp_path / "shards")}]


def test_a_prepared_shard_directory_takes_todays_merge_path(monkeypatch, tmp_path):
    shards = tmp_path / "shards"
    shards.mkdir()
    (shards / "prepared.pickle.gz").write_bytes(b"x")
    monkeypatch.setenv("VIBEIC_GLITCH_SHARDS", str(shards))
    step, calls = _step(monkeypatch, ({}, {"glitch__judged": 1}))
    assert step.run(None) == ({}, {"glitch__judged": 1})
    assert calls == [{"shard_directory": str(shards), "complete_missing": True}]


def test_without_the_variable_nothing_changes(monkeypatch):
    monkeypatch.delenv("VIBEIC_GLITCH_SHARDS", raising=False)
    step, calls = _step(monkeypatch, ({}, {}))
    step.run(None)
    assert calls == [{"shard_directory": None, "complete_missing": True}]


def test_fresh_run_rejudges_only_its_own_round(monkeypatch, tmp_path):
    from pathlib import Path
    from glitch_shards import GlitchShards

    old = tmp_path / "previous" / "inner"
    old.mkdir(parents=True)
    (old / "prepared.pickle.gz").write_bytes(b"old")
    monkeypatch.setenv("VIBEIC_GLITCH_REJUDGE", str(old.parent))
    monkeypatch.delenv("VIBEIC_GLITCH_SHARDS", raising=False)
    events = []

    def measure(self, state_in, *, shard_directory, complete_missing=False):
        fresh = Path(shard_directory)
        assert fresh.parent == tmp_path and fresh != old
        events.append(("measure", fresh, complete_missing))
        if complete_missing:
            return {}, {"glitch__judged": 12}
        (fresh / "prepared.pickle.gz").write_bytes(b"new")
        raise IncompleteRound("tier2 has 0/12 case results")

    def rejudge(self, previous):
        assert self.prepared.read_bytes() == b"new"
        events.append(("rejudge", self.root, previous))
        return 10, [{}, {}]

    monkeypatch.setattr(GlitchNoise, "measure", measure)
    monkeypatch.setattr(GlitchShards, "rejudge", rejudge)
    step = object.__new__(GlitchNoise)
    step.step_dir = str(tmp_path)
    step.config = {"DESIGN_NAME": "inner"}
    assert step.run(None) == ({}, {"glitch__judged": 12})
    fresh = events[0][1]
    assert events == [("measure", fresh, False), ("rejudge", fresh, old), ("measure", fresh, True)]

    # An inherited prepared directory must not leak into a different design.
    monkeypatch.setenv("VIBEIC_GLITCH_SHARDS", str(old))
    step.config = {"DESIGN_NAME": "outer"}
    with pytest.raises(StepException, match="glitch_shards_prepared"):
        step.run(None)
    assert len(events) == 4 and events[-1][1] != fresh and not events[-1][2]
