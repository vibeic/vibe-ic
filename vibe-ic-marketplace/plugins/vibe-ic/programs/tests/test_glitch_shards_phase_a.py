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
