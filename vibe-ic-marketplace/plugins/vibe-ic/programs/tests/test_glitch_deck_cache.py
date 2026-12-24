"""Repair-round tier-2 deck reuse (glitch_deck_cache.py, step-70 plan D3 / WP4.2). No EDA tool runs:
a pure-Python ngspice stand-in writes the waveform a deck names."""
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import glitch_deck_cache as cache_mod
import glitch_repair_loop as loop

SIM = "ngspice-47 test build / exe sha256 0000"


def write_deck(folder, name="aligned.sp", *, value="1k", models=None, end="2e-08"):
    folder.mkdir(parents=True, exist_ok=True)
    models = models or folder.parent / "models.sp"
    if not models.exists():
        models.write_text(".model n nmos level=1\n")
    wave = folder / (Path(name).stem.replace("_retry", "") + ".txt")
    deck = folder / name
    deck.write_text(f"* deck\n.include {models}\nR1 a b {value}\n.option method=gear\n.control\n"
                    f"set num_threads=1\ntran 2p {end}\nlet vibeic_sample = vector(length(time))\n"
                    f"wrdata {wave} v(a) v(b) vibeic_sample\n.endc\n.end\n")
    return deck, wave


class Ngspice:
    """Writes `rows` samples up to the deck's transient end; counts its invocations."""
    def __init__(self, *, status=0, short=False, aborted=False, salt=0.0):
        self.calls, self.status, self.short, self.aborted, self.salt = [], status, short, aborted, salt

    def __call__(self, argv, cwd):
        deck = Path(argv[-1])
        self.calls.append(deck)
        text = deck.read_text()
        wave = Path(next(l.split()[1] for l in text.splitlines() if l.startswith("wrdata")))
        end = float(next(l.split()[2] for l in text.splitlines() if l.startswith("tran")))
        stop = end / 2 if self.short else end
        rows = [f"{stop * i / 10:.7g} {0.1 * i + self.salt:.7g} {0.2 * i:.7g} {i}" for i in range(11)]
        wave.write_text("\n".join(rows) + "\n")
        out = "tran simulation(s) aborted\n" if self.aborted else f"No. of Data Rows : {len(rows)}\n"
        return SimpleNamespace(returncode=self.status, stdout=out, stderr="")


def cache(tmp_path, *, read, audit_first=False, simulator=SIM, round_=0):
    return cache_mod.DeckCache(tmp_path / "cache", read=read, source={"round": round_},
                               simulator=simulator, audit_first=audit_first)


def prime(tmp_path, **deck):
    writer = cache(tmp_path, read=False)
    ng = Ngspice()
    d, wave = write_deck(tmp_path / "r0", **deck)
    writer.runner(ng)(["ngspice", "-b", str(d)], d.parent)
    assert writer.stored == 1
    return wave.read_bytes()


def test_hit_returns_the_byte_identical_waveform_and_native_output(tmp_path):
    original = prime(tmp_path)
    reader = cache(tmp_path, read=True, round_=1)
    ng = Ngspice()
    d, wave = write_deck(tmp_path / "r1")  # another run folder: same content key
    process = reader.runner(ng)(["timeout", "-k", "10", "99", "ngspice", "-b", str(d)], d.parent)
    assert ng.calls == [] and process.returncode == 0
    assert "No. of Data Rows : 11" in process.stdout
    assert wave.read_bytes() == original
    summary = reader.summary(tmp_path)
    assert summary["hits"] == 1 and summary["misses"] == 0 and summary["mode"] == "read+write"
    listed = json.loads((tmp_path / "deck_cache.json").read_text())["hit_list"][0]
    assert listed["source"]["round"] == 0 and listed["key"]
    assert json.loads((d.parent / "aligned.cache_hit.json").read_text())["source"]["round"] == 0


@pytest.mark.parametrize("change", ["deck", "include", "simulator", "spiceinit", "format"])
def test_every_key_component_change_misses_and_reruns(tmp_path, monkeypatch, change):
    prime(tmp_path)
    simulator = SIM
    deck = {}
    if change == "deck":
        deck["value"] = "1.001k"
    elif change == "include":
        (tmp_path / "models.sp").write_text(".model n nmos level=1 vto=0.4\n")
    elif change == "simulator":
        simulator = SIM + " (other binary)"
    elif change == "format":
        monkeypatch.setattr(cache_mod, "FORMAT", cache_mod.FORMAT + "+next")
    d, wave = write_deck(tmp_path / "r1", **deck)
    if change == "spiceinit":
        (d.parent / ".spiceinit").write_text("set ngbehavior=hs\n")
    reader = cache(tmp_path, read=True, simulator=simulator, round_=1)
    ng = Ngspice()
    reader.runner(ng)(["ngspice", "-b", str(d)], d.parent)
    assert ng.calls == [d]
    assert reader.summary()["hits"] == 0 and reader.summary()["misses"] == 1


def test_model_file_inside_an_include_is_part_of_the_key(tmp_path):
    inner = tmp_path / "inner.lib"
    inner.write_text("* corner\n.model n nmos level=1\n")
    (tmp_path / "models.sp").write_text(f".lib {inner} tt\n")
    prime(tmp_path)
    inner.write_text("* corner\n.model n nmos level=1 vto=0.5\n")
    d, _ = write_deck(tmp_path / "r1")
    ng = Ngspice()
    cache(tmp_path, read=True).runner(ng)(["ngspice", "-b", str(d)], d.parent)
    assert ng.calls == [d]


def test_missing_include_is_uncacheable_and_runs(tmp_path):
    d, _ = write_deck(tmp_path / "r0", models=tmp_path / "models.sp")
    (tmp_path / "models.sp").unlink()
    c = cache(tmp_path, read=True)
    ng = Ngspice()
    c.runner(ng)(["ngspice", "-b", str(d)], d.parent)
    assert ng.calls == [d] and c.stored == 0 and c.summary()["uncacheable"]


@pytest.mark.parametrize("damage", ["missing", "truncated", "corrupt", "meta"])
def test_damaged_entry_is_a_miss_and_reruns(tmp_path, damage):
    prime(tmp_path)
    entry = next(p for p in (tmp_path / "cache").glob("*/*") if p.is_dir())
    wave = entry / "wave.txt"
    os.chmod(wave, 0o644)
    if damage == "missing":
        wave.unlink()
    elif damage == "truncated":
        wave.write_bytes(wave.read_bytes()[:-5])
    elif damage == "corrupt":
        data = bytearray(wave.read_bytes())
        data[0] ^= 1
        wave.write_bytes(bytes(data))
    else:
        os.chmod(entry / "meta.json", 0o644)
        (entry / "meta.json").write_text("{")
    d, out = write_deck(tmp_path / "r1")
    ng = Ngspice()
    reader = cache(tmp_path, read=True)
    reader.runner(ng)(["ngspice", "-b", str(d)], d.parent)
    assert ng.calls == [d] and reader.summary()["hits"] == 0


@pytest.mark.parametrize("ng,name", [(Ngspice(status=1), "aligned.sp"), (Ngspice(short=True), "aligned.sp"),
                                     (Ngspice(aborted=True), "aligned.sp"), (Ngspice(status=124), "probe.sp"),
                                     (Ngspice(), "aligned_retry.sp"), (Ngspice(), "window_linear.sp")])
def test_failed_incomplete_retried_or_other_decks_are_not_stored(tmp_path, ng, name):
    c = cache(tmp_path, read=True)
    d, _ = write_deck(tmp_path / "r0", name=name)
    c.runner(ng)(["ngspice", "-b", str(d)], d.parent)
    assert c.stored == 0 and not list((tmp_path / "cache").glob("*/*"))


def test_store_is_read_only_and_complete(tmp_path):
    prime(tmp_path)
    entry = next(p for p in (tmp_path / "cache").glob("*/*"))
    assert sorted(p.name for p in entry.iterdir()) == ["meta.json", "wave.txt"]
    assert all(not os.access(p, os.W_OK) or os.geteuid() == 0 for p in entry.iterdir())
    assert not list((tmp_path / "cache").glob("*/.tmp-*"))


def test_self_audit_identical_keeps_and_difference_disables_the_whole_run(tmp_path):
    prime(tmp_path)
    same = cache(tmp_path, read=True, audit_first=True, round_=1)
    ng = Ngspice()
    d, _ = write_deck(tmp_path / "r1")
    same.runner(ng)(["ngspice", "-b", str(d)], d.parent)
    assert ng.calls == [d] and same.summary()["self_audit"]["identical"] == 1 and not same.disabled
    differ = cache(tmp_path, read=True, audit_first=True, round_=2)
    ng = Ngspice(salt=1e-6)
    d, _ = write_deck(tmp_path / "r2")
    differ.runner(ng)(["ngspice", "-b", str(d)], d.parent)
    summary = differ.summary()
    assert summary["disabled"] and summary["self_audit"]["different"]
    d, _ = write_deck(tmp_path / "r3")
    differ.runner(ng)(["ngspice", "-b", str(d)], d.parent)
    assert len(ng.calls) == 2 and differ.summary()["hits"] == 0
    later = cache(tmp_path, read=True, round_=3)  # the rest of the run
    assert later.disabled and not later.read and not later.write


def test_seeded_audit_fraction_is_about_two_percent(tmp_path):
    c = cache(tmp_path, read=True, round_=1)
    drawn = sum(c._audited(f"{i:064x}") for i in range(20000))
    assert 250 <= drawn <= 550


def request(project, value):
    path = project / cache_mod.REQUEST_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))


def test_first_official_and_final_rounds_never_read(tmp_path):
    project = tmp_path
    assert cache_mod.for_project(project) is None  # no repair loop in this run: no cache at all
    loop.begin(project, [loop.PRODUCER, loop.CHECK])
    first = cache_mod.for_project(project)
    assert first is not None and not first.read and first.write  # round 0 / official: write only
    request(project, {"victims": {"n1": 1}})
    assert cache_mod.for_project(project).read  # intermediate repair round
    request(project, {"victims": {"n1": 1}, "final": True})
    assert cache_mod.for_project(project) is None  # final judgement round: neither
    edits = [{"victim": "n1", "target": "n1", "method": "spacing", "attempt": 1}]
    request(project, {"victims": {}, "edits": edits})
    assert cache_mod.for_project(project).read  # a round of spacing edits alone is a repair round too
    request(project, {"victims": {}, "edits": edits, "final": True})
    assert cache_mod.for_project(project) is None
    loop.begin(project, [loop.CHECK])  # a check-only (official) run without the loop
    assert cache_mod.for_project(project) is None


def _result(project, cases, hits, netlist="a", cache=None):
    folder = project / "native_tmp" / loop.CHECK / "vibeic_glitchnoise"
    folder.mkdir(parents=True, exist_ok=True)
    report = {"corners": {"c": {"violation_list": [
        {"net": n, "simulated_v": v, "margin_v": 1.4, "margin_basis": loop.glitch.CONVENTION_LABEL}
        for n, v in cases], "unresolved_list": [], "not_measured": 0}},
        "verdict": {"unresolved_by_reason": {}}, "deck_cache": {"hits": hits, **(cache or {})}}
    (folder / "glitch_noise.json").write_text(json.dumps(report))
    return {loop.PRODUCER: {"status": "PASS", "power_netlist_sha256": netlist, "native_metrics": {loop.CHANGED: 1}},
            loop.CHECK: {"status": "FAIL" if cases else "PASS",
                         "reports": [str(folder / "glitch_noise.json")]}}


def test_a_cached_round_is_judged_and_the_loop_ends_only_on_a_fresh_check(tmp_path):
    """Incremental trial: a round whose unchanged decks came from the cache is judged (every changed
    deck was simulated); the row's verdict comes only from one fresh check of the adopted design."""
    rows = [loop.PRODUCER, loop.CHECK]
    loop.begin(tmp_path, rows)
    assert loop.after_check(tmp_path, _result(tmp_path, [("n1", 1.6)], 0), rows)  # round 0: repair
    assert cache_mod.for_project(tmp_path).read
    asked = json.loads((tmp_path / cache_mod.REQUEST_REL).read_text())
    assert asked["edits"] and not asked.get("final")
    # Round 1 reused decks and found no violation left: adopted on that evidence ...
    assert loop.after_check(tmp_path, _result(tmp_path, [], 120), rows)
    ledger_path = tmp_path / loop.LEDGER_DIR_REL / "ledger.json"
    trial = json.loads(ledger_path.read_text())
    assert trial["adopted"] == 1 and trial["passes"][1]["cache_hits"] == 120
    # ... and since the loop would end there, one more round of the same design, final, every deck simulated.
    assert json.loads((tmp_path / cache_mod.REQUEST_REL).read_text()) == {**asked, "final": True}
    assert cache_mod.for_project(tmp_path) is None
    assert not loop.after_check(tmp_path, _result(tmp_path, [], 0), rows)  # the fresh check agrees: it ends
    assert not (tmp_path / cache_mod.CACHE_REL).exists()
    ledger = json.loads(ledger_path.read_text())
    assert len(ledger["passes"]) == 3 and ledger["passes"][2]["final"] and ledger["passes"][2]["cache_hits"] == 0


def test_a_fresh_check_that_is_still_an_improvement_continues_from_the_fresh_result(tmp_path):
    """The cached trial looked clean; the fresh check of that design shows n1 still failing, but less
    than the design it replaced: it is adopted on the fresh measurement and the loop repairs on."""
    rows = [loop.PRODUCER, loop.CHECK]
    loop.begin(tmp_path, rows)
    assert loop.after_check(tmp_path, _result(tmp_path, [("n1", 1.6)], 0), rows)
    assert loop.after_check(tmp_path, _result(tmp_path, [], 120), rows)
    assert json.loads((tmp_path / cache_mod.REQUEST_REL).read_text())["final"]
    assert loop.after_check(tmp_path, _result(tmp_path, [("n1", 1.5)], 0), rows)
    ledger = json.loads((tmp_path / loop.LEDGER_DIR_REL / "ledger.json").read_text())
    assert ledger["adopted"] == 2 and "continue from it" in ledger["passes"][2]["decision"]
    following = json.loads((tmp_path / cache_mod.REQUEST_REL).read_text())
    assert following == {"victims": {}, "edits": [
        {"victim": "n1", "target": "n1", "method": "spacing", "attempt": 2}]}


def test_a_fresh_check_worse_than_the_replaced_design_goes_back_to_it(tmp_path):
    """Planted (review S3): the cached trial looked clean, the fresh check of that design is worse than
    the baseline it replaced (n1 higher, new victim n2). The loop goes back to the baseline, re-measures
    it fresh and goes on from it; it never ends worse than main's loop would."""
    rows = [loop.PRODUCER, loop.CHECK]
    loop.begin(tmp_path, rows)
    assert loop.after_check(tmp_path, _result(tmp_path, [("n1", 1.45)], 0, netlist="base"), rows)
    regressed = json.loads((tmp_path / cache_mod.REQUEST_REL).read_text())
    assert loop.after_check(tmp_path, _result(tmp_path, [], 100, netlist="up1"), rows)
    assert loop.after_check(tmp_path, _result(tmp_path, [("n1", 1.7), ("n2", 1.6)], 0, netlist="up1"), rows)
    back = json.loads((tmp_path / cache_mod.REQUEST_REL).read_text())
    assert back == {"victims": {}, "final": True}
    ledger = json.loads((tmp_path / loop.LEDGER_DIR_REL / "ledger.json").read_text())
    assert ledger["adopted"] == 0 and "back to pass 0" in ledger["passes"][2]["decision"]
    again = loop.after_check(tmp_path, _result(tmp_path, [("n1", 1.45)], 0, netlist="base"), rows)
    ledger = json.loads((tmp_path / loop.LEDGER_DIR_REL / "ledger.json").read_text())
    assert ledger["passes"][ledger["adopted"]]["excess_v"] == {"n1": pytest.approx(0.05)}
    assert ledger["passes"][ledger["adopted"]]["cache_hits"] == 0
    if again:  # whatever the search tries next starts from the baseline design, never the regressed one
        assert json.loads((tmp_path / cache_mod.REQUEST_REL).read_text()) != regressed


def test_a_last_round_with_cached_decks_is_never_the_published_one(tmp_path):
    """Review B1 a: n1's driver is already the strongest master. A buffer improves it and is adopted
    (no cached deck); the other edits do not help; the last round re-upsizes on the adopted buffer, a
    no-op served entirely from the cache and not adopted. The loop still ends on a fresh round."""
    rows = [loop.PRODUCER, loop.CHECK]
    loop.begin(tmp_path, rows)
    path = tmp_path / cache_mod.REQUEST_REL
    for _ in range(40):
        request = json.loads(path.read_text()) if path.is_file() else {}
        edits = request.get("edits") or []
        reads = bool(cache_mod.for_project(tmp_path) and cache_mod.for_project(tmp_path).read)
        if not edits:
            cases, netlist = [("n1", 1.6)], "base"
        elif [(e["method"], e["attempt"]) for e in edits] == [("buffer", 1)]:
            cases, netlist = [("n1", 1.5)], "buf1"
        else:
            cases, netlist = [("n1", 1.55)], "other%d" % len(edits)
        hits = 100 if reads and netlist in ("base", "buf1") else 0
        if not loop.after_check(tmp_path, _result(tmp_path, cases, hits, netlist=netlist), rows):
            break
    ledger = json.loads((tmp_path / loop.LEDGER_DIR_REL / "ledger.json").read_text())
    assert any(item["cache_hits"] and not item["final"] for item in ledger["passes"])
    assert ledger["passes"][-1]["final"] and ledger["passes"][-1]["cache_hits"] == 0


def test_a_first_round_with_cached_decks_is_checked_fresh(tmp_path):
    """Review B1 b: a run resumed with a saved request reads the cache in its first round; a clean first
    round with hits is not published: one fresh round decides."""
    rows = [loop.PRODUCER, loop.CHECK]
    (tmp_path / cache_mod.REQUEST_REL).parent.mkdir(parents=True)
    (tmp_path / cache_mod.REQUEST_REL).write_text(json.dumps({"victims": {"n1": 2}}))
    loop.begin(tmp_path, rows)
    assert loop.after_check(tmp_path, _result(tmp_path, [], 7), rows)
    assert json.loads((tmp_path / cache_mod.REQUEST_REL).read_text()) == {"victims": {"n1": 2}, "final": True}
    assert not loop.after_check(tmp_path, _result(tmp_path, [], 0), rows)
    ledger = json.loads((tmp_path / loop.LEDGER_DIR_REL / "ledger.json").read_text())
    assert ledger["passes"][-1]["final"] and ledger["passes"][-1]["cache_hits"] == 0


def test_a_regeneration_with_an_edit_error_is_never_adopted(tmp_path):
    rows = [loop.PRODUCER, loop.CHECK]
    loop.begin(tmp_path, rows)
    assert loop.after_check(tmp_path, _result(tmp_path, [("n1", 1.6)], 0), rows)
    assert loop.after_check(tmp_path, _result(tmp_path, [], 120), rows)
    failed = _result(tmp_path, [("n1", 1.7)], 0)
    failed[loop.PRODUCER]["native_metrics"][loop.EDIT_ERRORS] = 1
    assert not loop.after_check(tmp_path, failed, rows)
    ledger = json.loads((tmp_path / loop.LEDGER_DIR_REL / "ledger.json").read_text())
    assert ledger["adopted"] == 1 and ledger["passes"][-1]["edit_errors"] == 1
    assert ledger["passes"][-1]["decision"] == "regenerated the adopted design; the loop ends"


def test_a_round_whose_self_audit_differed_is_run_again_without_the_cache_before_any_decision(tmp_path):
    rows = [loop.PRODUCER, loop.CHECK]
    loop.begin(tmp_path, rows)
    assert loop.after_check(tmp_path, _result(tmp_path, [("n1", 1.6)], 0), rows)  # round 0: repair
    asked = json.loads((tmp_path / cache_mod.REQUEST_REL).read_text())
    c = cache_mod.for_project(tmp_path)
    assert c.read
    # Round 1 served 300 hits, then a self-audit differed: the cache is disabled mid-round.
    c.disable("self-audit: fresh ngspice differs")
    differed = {"disabled": True, "self_audit": {"different": [{"key": "k", "identical": False}]}}
    assert loop.after_check(tmp_path, _result(tmp_path, [], 300, cache=differed), rows)
    ledger = json.loads((tmp_path / loop.LEDGER_DIR_REL / "ledger.json").read_text())
    assert len(ledger["passes"]) == 1 and ledger["adopted"] == 0  # not judged: no adopt / no-adopt decision
    assert "not judged" in ledger["discarded"][0]["decision"]
    assert json.loads((tmp_path / cache_mod.REQUEST_REL).read_text()) == asked  # the same request again
    rerun = cache_mod.for_project(tmp_path)
    assert rerun.disabled and not rerun.read and not rerun.write  # that round runs without the cache
    # The re-run round (cache off, so no hits) is judged as usual.
    assert not loop.after_check(tmp_path, _result(tmp_path, [], 0, cache={"disabled": True}), rows)
    ledger = json.loads((tmp_path / loop.LEDGER_DIR_REL / "ledger.json").read_text())
    assert len(ledger["passes"]) == 2 and ledger["adopted"] == 1


def test_a_round_without_a_glitch_report_removes_the_cache(tmp_path):
    rows = [loop.PRODUCER, loop.CHECK]
    loop.begin(tmp_path, rows)
    assert (tmp_path / cache_mod.CACHE_REL).is_dir()
    assert not loop.after_check(tmp_path, {loop.PRODUCER: {"status": "PASS"}, loop.CHECK: {"reports": []}}, rows)
    assert not (tmp_path / cache_mod.CACHE_REL).exists()


def test_summary_reports_the_cache_disk_size(tmp_path):
    prime(tmp_path)
    assert cache(tmp_path, read=True, round_=1).summary()["disk_bytes"] > 0


def test_loop_ending_on_an_uncached_round_ends_as_before(tmp_path):
    rows = [loop.PRODUCER, loop.CHECK]
    loop.begin(tmp_path, rows)
    assert loop.after_check(tmp_path, _result(tmp_path, [("n1", 1.6)], 0), rows)
    assert not loop.after_check(tmp_path, _result(tmp_path, [], 0), rows)
    assert not (tmp_path / cache_mod.CACHE_REL).exists()


def test_simulate_case_parses_a_hit_exactly_as_a_fresh_run(tmp_path):
    """Through the real simulate_case: a hit gives the same result as the fresh run."""
    helpers = pytest.importorskip("test_glitch_noise")
    glitch = helpers.glitch
    libs = [helpers.library(tmp_path, vil=1.5, vih=3.5)]
    parsed = glitch.read_spef(helpers.spef(tmp_path))
    _, cases, _ = glitch.analyze_corner(helpers.spef(tmp_path), libs, helpers.engine, tmp_path / "run",
                                        helpers.pdk_holding(100.0))
    case = next(c for c in cases if c["net"] == "victim" and c["state"] == "low")
    ports = {"inv": ["A", "Y", "VDD", "VSS"], "dff": ["D", "RN", "CLK", "Q", "VDD", "VSS"]}
    (tmp_path / "cells.sp").write_text("* cells\n")
    (tmp_path / "models.sp").write_text("* models\n")
    args = (parsed, libs, str(tmp_path / "cells.sp"), str(tmp_path / "models.sp"), "VDD", "VSS", ports)
    fresh_ng = helpers._fake_ngspice()
    calls = []

    def counted(argv, cwd):
        calls.append(argv[-1])
        return fresh_ng(argv, cwd)
    writer = cache(tmp_path, read=False)
    fresh = glitch.simulate_case(case, *args, tmp_path / "r0", writer.runner(counted), tmp_path)
    assert fresh["receiver_max_v"] is not None and writer.stored == len(calls) >= 1
    reader = cache(tmp_path, read=True, round_=1)
    reused = glitch.simulate_case(case, *args, tmp_path / "r1", reader.runner(
        lambda argv, cwd: pytest.fail("a stored deck re-ran")), tmp_path)
    strip = lambda r: {k: v for k, v in r.items() if k != "passes"}  # noqa: E731
    assert strip(reused) == strip(fresh) and reader.summary()["hits"] == len(calls)
    for name in ("probe.txt", "aligned.txt"):
        if (tmp_path / "r0" / name).exists():
            assert (tmp_path / "r1" / name).read_bytes() == (tmp_path / "r0" / name).read_bytes()
    # A short (incomplete) stored waveform would still be refused by simulate_case's own checks:
    # the cache never holds one (test_failed_incomplete_retried_or_other_decks_are_not_stored).


def test_a_differing_fresh_check_with_an_unrepairable_victim_ends_the_loop(tmp_path, monkeypatch):
    rows = [loop.PRODUCER, loop.CHECK]
    loop.begin(tmp_path, rows)
    assert loop.after_check(tmp_path, _result(tmp_path, [("n1", 1.6)], 0), rows)
    assert loop.after_check(tmp_path, _result(tmp_path, [], 120), rows)
    real = loop.unrepairable
    monkeypatch.setattr(loop, "unrepairable", lambda report: {"n1": "pad"} if report["corners"]["c"]["violation_list"] else real(report))
    assert not loop.after_check(tmp_path, _result(tmp_path, [("n1", 1.5)], 0), rows)
    ledger = json.loads((tmp_path / loop.LEDGER_DIR_REL / "ledger.json").read_text())
    assert ledger["adopted"] == 2 and "not repaired" in ledger["passes"][2]["decision"]
    # It ends earlier, on its fresh result: the published (last) round is the fresh one, no cached deck.
    assert ledger["passes"][-1]["final"] and ledger["passes"][-1]["cache_hits"] == 0
