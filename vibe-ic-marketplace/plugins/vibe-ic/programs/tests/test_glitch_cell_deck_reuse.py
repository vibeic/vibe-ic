"""Step 70 cell measurements reused between layouts (glitch_deck_cache.CELL_DECKS): the real receiver_capacitance,
characterize and hold_resistance with a stand-in ngspice. Same deck, same simulator: the stored output is read as a
fresh one. Anything different, unreadable or damaged is measured."""
import copy
import gzip
import itertools
import json
import os
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

import glitch_deck_cache as cache_mod
import glitch_noise as glitch

CELLS = (".subckt inv A Y VDD VSS\nM1 Y A VSS VSS n\nM2 Y A VDD VDD p\n.ends\n"
         ".subckt inv2 A Y VDD VSS\nM1 Y A VSS VSS n\nM2 Y A VDD VDD p\n.ends\n")


@pytest.fixture(autouse=True)
def _simulator(monkeypatch, tmp_path):
    monkeypatch.setattr(cache_mod, "simulator_id", lambda executable=None: "ngspice-test 1")
    monkeypatch.setattr(cache_mod, "AUDIT_FRACTION", 0.0)
    monkeypatch.setenv(cache_mod.CELL_DECKS_ENV, str(tmp_path / "cells"))
    monkeypatch.setenv("HOME", str(tmp_path))


class Ngspice:
    """An inverter: 10 fF at the input, a transfer curve that switches at `at` x VDD, 1 kOhm at the output."""
    def __init__(self, at=0.5, status=0):
        self.decks, self.at, self.status = [], at, status

    def __call__(self, argv, cwd):
        deck = Path(argv[-1])
        self.decks.append(deck.name)
        text = deck.read_text()
        vdd = float(re.search(r"VSUP vdd 0 (\S+)", text)[1])
        waves, counts = re.findall(r"wrdata (\S+)", text), []
        if deck.name == "dc.sp":
            points = [vdd * i / 100 for i in range(101)]
            columns = [[(x, vdd / (1 + 10 ** (12 * (x / vdd - self.at)))) for x in xs]
                       for xs in (points, points[::-1])]
        elif deck.name == "hold.sp":
            forced = re.findall(r"^VF(\S+) \S+ 0 (\S+)", text, re.M)
            level = {x: vdd - float(re.search(rf"^V{x}_A \S+ 0 (\S+)", text, re.M)[1]) for x, _ in forced}
            currents = [(level[x] - float(v)) / 1e3 for x, v in forced]
            columns = [[(t, *currents) for t in (0.0, 3e-9)]]
        else:
            points = [float(x) for x in re.search(r"^VIN in 0 PWL\(([^)]*)\)", text, re.M)[1].split()]
            ramp = list(zip(points[0::2], points[1::2]))
            pairs = zip([ramp[0], *ramp], ramp)
            columns = [[(t, v, 1e-14 * (v - v0) / (t - t0) if t > t0 else 0.0) for (t0, v0), (t, v) in pairs]]
        for wave, rows in zip(waves, columns, strict=True):
            Path(wave).write_text("".join(" ".join(f"{x:.12g}" for x in (*row, n)) + "\n"
                                          for n, row in enumerate(rows)))
            counts.append(f"No. of Data Rows : {len(rows)}\n")
        return SimpleNamespace(returncode=self.status, stdout="".join(counts), stderr="")


def libraries(vdd=1.8):
    cell = {"pins": {"A": {"direction": "input", "capacitance_f": 2e-14, "arcs": []},
                     "Y": {"direction": "output", "function": "!A", "capacitance_f": 0.0, "arcs": []}}, "state": {}}
    return [{"voltage": vdd, "temperature": 25.0, "cap_f": 1e-12, "time_s": 1e-9,
             "cells": {"inv": cell, "inv2": copy.deepcopy(cell)}}]


def layout(tmp_path, name, ng, *, cells=("inv",), text=CELLS, models=".model n nmos\n.model p pmos\n", vdd=1.8,
           startup=None):
    """The cell measurements of one layout, in its own folder: (values, cache)."""
    root = tmp_path / name
    root.mkdir()
    (root / "cells.sp").write_text(text)
    (root / "models.sp").write_text(models)
    if startup is not None:
        (root / ".spiceinit").write_text(startup)
    cache = cache_mod.named(root)
    cache.audit_first = False
    run, libs = cache.runner(ng, cache_mod.CELL_DECKS), libraries(vdd)
    devices = glitch.cell_devices(text, "VDD", "VSS")
    common = libs, root / "cells.sp", root / "models.sp", devices
    values = [glitch.receiver_capacitance(*common, {(c, "A") for c in cells}, "VDD", "VSS", root / "cap", run)]
    for c in cells:
        values.append(glitch.characterize(*common, {(c, "A")}, {(c, "Y", "low"), (c, "Y", "high")}, "VDD", "VSS",
                                          root / "dc" / c, run, root))
    return values, cache


def test_a_second_layout_reuses_every_cell_deck_and_reads_the_same_values(tmp_path):
    ng = Ngspice()
    first, wrote = layout(tmp_path, "one", ng)
    assert sorted(set(ng.decks)) == ["cap.sp", "dc.sp", "hold.sp"] and wrote.stored == len(ng.decks) == 6
    (caps, (margins, holding, _)) = first
    assert caps["inv", "A"]["min_f"] == pytest.approx(1e-14) and holding["inv", "Y", "low"] == pytest.approx(1e3)
    assert 0 < margins["inv", "A", "low"] < 0.9
    second, read = layout(tmp_path, "two", lambda argv, cwd: pytest.fail(f"measured again: {argv}"))
    assert second == first
    report = read.summary()
    assert (report["hits"], report["misses"]) == (6, 0)
    assert [(s["project"], s["hits"]) for s in report["hit_sources"]] == [(str(tmp_path / "one"), 6)]
    more = Ngspice()  # a cell the first layout did not use is the only one measured
    third, read = layout(tmp_path, "three", more, cells=("inv", "inv2"))
    assert third[1] == first[1] and len(more.decks) == 6 and read.summary()["hits"] == 6


@pytest.mark.parametrize("change", ["model", "cell", "supply", "startup", "simulator", "option", "method"])
def test_a_changed_input_is_measured_again(tmp_path, monkeypatch, change):
    first, _ = layout(tmp_path, "one", Ngspice())
    options = {"model": {"models": ".model n nmos vto=0.4\n.model p pmos\n"},
               "cell": {"text": CELLS.replace("M1 Y A VSS VSS n", "M1 Y A VSS VSS n w=2")},
               "supply": {"vdd": 1.6}, "startup": {"startup": "set ngbehavior=hsa\n"}}.get(change, {})
    if change == "simulator":
        monkeypatch.setattr(cache_mod, "simulator_id", lambda executable=None: "ngspice-test 2")
    elif change == "option":
        monkeypatch.setattr(glitch, "BINNING", glitch.BINNING + " gmin=1e-13")
    elif change == "method":
        monkeypatch.setattr(glitch, "HOLD_DEVIATION", 0.2)
        monkeypatch.setattr(glitch.hold_resistance, "__kwdefaults__", {"fraction": 0.2})
    ng = Ngspice(at=0.4)
    second, read = layout(tmp_path, "two", ng, **options)
    # Startup files are read from the folder ngspice runs in: only the DC and holding decks run beside this one.
    again = {"startup": ["dc.sp", "hold.sp"], "method": ["hold.sp"]}.get(change, ["cap.sp", "dc.sp", "hold.sp"])
    assert sorted(set(ng.decks)) == again and read.summary()["hits"] == 6 - len(ng.decks)
    if change != "method":
        assert second[1][0] != first[1][0]  # the margins are the new curve's


def test_a_library_the_startup_file_loads_is_part_of_the_key(tmp_path):
    model = tmp_path / "psp.osdi"
    model.write_bytes(b"one")
    layout(tmp_path, "one", Ngspice(), startup=f"osdi '{model}'\n")
    model.write_bytes(b"two")
    ng = Ngspice()
    layout(tmp_path, "two", ng, startup=f"osdi '{model}'\n")
    assert sorted(ng.decks) == ["dc.sp", "hold.sp"]
    model.unlink()  # unreadable: runs, and stores nothing
    ng = Ngspice()
    _, cache = layout(tmp_path, "three", ng, startup=f"osdi '{model}'\n")
    assert sorted(ng.decks) == ["dc.sp", "hold.sp"] and cache.stored == 0 and cache.uncacheable


@pytest.mark.parametrize("damage", ["missing", "empty", "truncated", "bit", "wave", "output", "other_entry", "list"])
def test_a_damaged_store_is_measured_again_and_repaired(tmp_path, damage):
    first, _ = layout(tmp_path, "one", Ngspice())
    entries = sorted((tmp_path / "cells").glob("*/*.gz"))
    whole = [e.read_bytes() for e in entries]
    for entry, other in zip(entries, whole[1:] + whole[:1]):
        os.chmod(entry, 0o644)
        data = entry.read_bytes()
        head, _, body = gzip.decompress(data).partition(b"\n")
        meta = json.loads(head)
        if damage == "missing":
            entry.unlink()
            continue
        entry.write_bytes({
            "empty": b"", "truncated": data[:-9], "bit": data[:len(data) // 2] + bytes([data[len(data) // 2] ^ 4])
            + data[len(data) // 2 + 1:], "other_entry": other, "list": gzip.compress(b"[]\n" + body),
            "wave": gzip.compress(head + b"\n" + body[:-1] + b" "),
            "output": gzip.compress(json.dumps({**meta, "stdout": meta["stdout"] + " "}).encode() + b"\n" + body),
        }[damage])
    ng = Ngspice()
    second, read = layout(tmp_path, "two", ng)
    assert len(ng.decks) == 6 and read.summary()["hits"] == 0 and second == first
    assert read.stored == 6  # the bad entries are replaced
    third, read = layout(tmp_path, "three", lambda argv, cwd: pytest.fail("measured again"))
    assert third == first and read.summary()["hits"] == 6


def test_failed_decks_are_not_stored_and_an_unwritable_folder_only_measures(tmp_path):
    values, cache = layout(tmp_path, "one", Ngspice(status=1), cells=())
    assert values == [{}] and cache.stored == 0
    with pytest.raises(RuntimeError):
        layout(tmp_path, "two", Ngspice(status=1))
    assert not list((tmp_path / "cells").glob("*/*.gz"))
    (tmp_path / "cells").write_text("a file, not a folder")
    values, cache = layout(tmp_path, "three", Ngspice())
    assert values[0] and cache.stored == 0


def test_the_store_needs_a_named_folder_and_a_final_round_does_not_use_it(tmp_path, monkeypatch):
    request = tmp_path / cache_mod.REQUEST_REL
    request.parent.mkdir(parents=True)
    assert cache_mod.named(tmp_path).read
    request.write_text(json.dumps({"victims": {"n": 1}, "final": True}))
    assert cache_mod.named(tmp_path) is None
    request.unlink()
    monkeypatch.delenv(cache_mod.CELL_DECKS_ENV)
    assert cache_mod.named(tmp_path) is None


@pytest.mark.parametrize("where", ["named", "differs", "loop", "off"])
def test_the_step_prepares_with_the_store_and_measures_everything_after_a_differing_audit(tmp_path, monkeypatch, where):
    pytest.importorskip("librelane")
    from flow_ic_checks import GlitchNoise
    from flow_native_adapters import Commands
    monkeypatch.delenv("VIBEIC_GLITCH_JUDGEMENT_SHADOW", raising=False)
    if where in ("loop", "off"):
        monkeypatch.delenv(cache_mod.CELL_DECKS_ENV)
    if where == "loop":
        (tmp_path / "project" / cache_mod.CACHE_REL).mkdir(parents=True)
        request = tmp_path / "project" / cache_mod.REQUEST_REL
        request.write_text(json.dumps({"victims": {"n": 1}}))
    ng, seen, rounds = Ngspice(), [], []
    monkeypatch.setattr(Commands, "run", lambda self, argv, cwd=None, **k: ng(argv, cwd))
    models = tmp_path / "models.sp"
    models.write_text("* models\n")

    def prepare(self, state_in, root, decks, run):
        folder = Path(root) / "dc" / str(len(seen))
        devices = glitch.cell_devices(CELLS, "VDD", "VSS")
        cells = tmp_path / "cells.sp"
        cells.write_text(CELLS)
        seen.append(glitch.characterize(libraries(), cells, models, devices, {("inv", "A")}, {("inv", "Y", "low")},
                                        "VDD", "VSS", folder, run, tmp_path)[0])
        rounds.append({"analysed": [], "report": {"corners": {}, "stage_seconds": {}}, "extra": {}, "default": "tt",
                "spef_paths": {}, "spice_available": False,
                "settings": dict.fromkeys(("cell_sources", "tech_dir", "power", "ground", "two_stage"))})
        return rounds[-1]
    monkeypatch.setattr(GlitchNoise, "prepare", prepare)

    class Prepared(Exception):
        pass

    def stop(*_):
        raise Prepared  # only the preparation is under test
    monkeypatch.setattr(glitch, "linear_peaks", stop)

    def measure(name):
        """The report of the prepared round, and how many decks ngspice ran for it."""
        owner = SimpleNamespace(step_dir=tmp_path / name, config={"DESIGN_DIR": str(tmp_path / "project")})
        owner.step_dir.mkdir()
        before = len(ng.decks)
        with pytest.raises(Prepared):
            GlitchNoise.measure(owner, None)
        return rounds[-1]["report"], len(ng.decks) - before
    assert measure("one")[1] == 2
    if where == "differs":
        monkeypatch.setattr(cache_mod.DeckCache, "_audited", lambda self, key: bool(self.hits))
        ng.at = 0.4
        report, ran = measure("two")
        assert report["cell_decks"]["disabled"] and report["cell_decks_discarded"]
        assert len(rounds) == 3 and ran == 1 + 2  # the audited deck, then the whole preparation again
        report, ran = measure("three")  # the folder stays refused
        assert ran == 2 and report["cell_decks"]["hits"] == 0 and "cell_decks_discarded" not in report
        return
    report, ran = measure("two")
    assert ran == (2 if where == "off" else 1)  # the first hit of a round is simulated again (self-audit)
    assert ("cell_decks" in report) == (where == "named") and seen[0] == seen[1]
    if where == "named":
        assert report["cell_decks"]["hits"] == 1 and report["cell_decks"]["self_audit"]["identical"] == 1
