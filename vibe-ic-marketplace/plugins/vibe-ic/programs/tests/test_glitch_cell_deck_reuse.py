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

SIMULATOR_ID = cache_mod.simulator_id
CELLS = (".subckt inv A Y VDD VSS\nM1 Y A VSS VSS n\nM2 Y A VDD VDD p\n.ends\n"
         ".subckt inv2 A Y VDD VSS\nM1 Y A VSS VSS n\nM2 Y A VDD VDD p\n.ends\n")


@pytest.fixture(autouse=True)
def _simulator(monkeypatch, tmp_path):
    monkeypatch.setattr(cache_mod, "simulator_id", lambda executable=None: "ngspice-test 1")
    monkeypatch.setattr(cache_mod, "AUDIT_FRACTION", 0.0)
    monkeypatch.setenv(cache_mod.CELL_DECKS_ENV, str(tmp_path / "cells"))
    monkeypatch.setenv("HOME", str(tmp_path))
    for name in ("SPICE_USERINIT_DIR", "USERPROFILE", *cache_mod.NGSPICE_ENV):
        monkeypatch.delenv(name, raising=False)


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
           startup=None, audit=False):
    """The cell measurements of one layout, in its own folder: (values, cache)."""
    root = tmp_path / name
    root.mkdir()
    (root / "cells.sp").write_text(text)
    (root / "models.sp").write_text(models)
    if startup is not None:
        (root / ".spiceinit").write_text(startup)
    cache = cache_mod.named(root)
    cache.audit_first = audit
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


def test_the_order_a_host_lists_the_cell_files_in_does_not_change_the_decks(tmp_path):
    bodies = {"b.spice": "* b\n.subckt bb A VDD\nR1 A VDD 1\n.ends\n", "a.spice": ".subckt zz A VDD\nR1 A VDD 2\n.ends\n",
              "c.spice": ".subckt aa A VDD\n.param x=1\nR1 A VDD 3\n.ends aa\n\n.subckt cc A VDD\n+ B\n.ends\n"}
    for name, text in bodies.items():
        (tmp_path / name).write_text(text)
    files = [tmp_path / name for name in bodies]
    expected = [tmp_path / name for name in ("c.spice", "b.spice", "a.spice")]
    assert all(glitch.ordered_cell_sources(order) == expected for order in itertools.permutations(files))
    for extra in (".subckt BB A VDD\n.ends\n",  # defined twice: the first one counts
                  ".param w=1\n.subckt dd A VDD\n.ends\n", "* no cell\n", ".subckt dd A VDD\n"):
        (tmp_path / "d.spice").write_text(extra)
        listed = [*files, tmp_path / "d.spice"]
        assert glitch.ordered_cell_sources(listed) == listed


PLACES = ("deck", "SPICE_USERINIT_DIR", "cwd", "HOME", "USERPROFILE")  # ngspice's search order


@pytest.fixture
def startup(tmp_path, monkeypatch):
    """(places, key): the folder of every startup place, and the key of one deck as they are now."""
    places = {name: tmp_path / "places" / name for name in PLACES}
    for name, folder in places.items():
        folder.mkdir(parents=True)
        if name.isupper():
            monkeypatch.setenv(name, str(folder))
    (places["deck"] / "dc.sp").write_text("* deck\n")
    return places, lambda: cache_mod.deck_key(places["deck"] / "dc.sp", "sim", places["cwd"])[0]


@pytest.mark.parametrize("name", [".spiceinit", "spice.rc"])
@pytest.mark.parametrize("place", PLACES)
def test_the_startup_file_ngspice_picks_is_in_the_key_wherever_it_is(startup, place, name):
    places, key = startup
    none = key()
    (places[place] / name).write_text("option reltol=0.02\n")
    one = key()
    (places[place] / name).write_text("option reltol=0.03\n")
    two = key()
    assert len({none, one, two}) == 3
    at = PLACES.index(place)
    for later in PLACES[at + 1:]:  # ngspice stops at the first one
        (places[later] / ".spiceinit").write_text("option gmin=1e-9\n")
    if name == ".spiceinit":
        (places[place] / "spice.rc").write_text("option gmin=1e-9\n")
    assert key() == two
    if at:
        (places[PLACES[at - 1]] / "spice.rc").write_text("option trtol=1\n")
        assert key() not in (none, one, two)


@pytest.mark.parametrize("line", ["source more.cmd", "set a = 1 ; source more.cmd", "osdi psp.osdi",
                                  "osdi $sourcepath/psp.osdi", "osdi /no/such/psp.osdi"])
def test_a_startup_file_whose_loads_are_not_known_gives_no_key(startup, line):
    places, key = startup
    (places["cwd"] / ".spiceinit").write_text(f"* source of nothing\n{line}\n")
    with pytest.raises((ValueError, OSError)):
        key()


def test_the_library_section_and_file_are_in_the_key_and_an_unparsed_line_gives_none(tmp_path):
    deck, lib = tmp_path / "dc.sp", tmp_path / "x.lib"

    def key(line, text=".lib tt\n.model n nmos\n.endl\n"):
        lib.write_text(text)
        deck.write_text(f"* deck\n{line}\n")
        return cache_mod.deck_key(deck, "sim", tmp_path)[0]
    assert len({key(".lib 'x.lib' tt"), key(".lib 'x.lib' ff"), key(".lib 'x.lib' tt", ".lib tt\n.endl\n")}) == 3
    for line in (".lib 'x.lib' tt $ typical", ".lib 'a b.lib' tt", ".include x.lib $ typical"):
        with pytest.raises(ValueError):
            key(line)


def test_an_included_file_changed_in_place_is_read_again(tmp_path):
    deck, models = tmp_path / "dc.sp", tmp_path / "models.sp"
    deck.write_text("* deck\n.include models.sp\n")
    models.write_text("vto=0.4")
    os.utime(models, ns=(1, 1))
    first = cache_mod.deck_key(deck, "sim", tmp_path)[0]
    models.write_text("vto=0.5")  # same size
    os.utime(models, ns=(2, 2))
    assert cache_mod.deck_key(deck, "sim", tmp_path)[0] != first


def test_the_simulator_identity_holds_the_executable_its_spinit_and_the_environment(tmp_path, monkeypatch):
    exe, spinit = tmp_path / "bin/ngspice", tmp_path / "share/ngspice/scripts/spinit"
    for path, text in ((exe, "one"), (spinit, "* one\n")):
        path.parent.mkdir(parents=True)
        path.write_text(text)
    monkeypatch.setattr(cache_mod.subprocess, "run", lambda *a, **k: SimpleNamespace(
        returncode=0, stdout="ngspice-47", stderr=""))
    seen = [SIMULATOR_ID(exe)]
    exe.write_text("two")
    seen.append(SIMULATOR_ID(exe))
    spinit.write_text("* two\n")
    seen.append(SIMULATOR_ID(exe))
    for name in cache_mod.NGSPICE_ENV:
        with monkeypatch.context() as local:
            local.setenv(name, "2")
            seen.append(SIMULATOR_ID(exe))
    other = tmp_path / "scripts"
    other.mkdir()
    monkeypatch.setenv("SPICE_SCRIPTS", str(other))  # ngspice then reads this folder's spinit
    for text in ("* three\n", "* four\n"):
        (other / "spinit").write_text(text)
        seen.append(SIMULATOR_ID(exe))
    assert len(set(seen)) == len(seen)


def test_the_first_hit_of_every_kind_of_deck_is_simulated_again(tmp_path):
    layout(tmp_path, "one", Ngspice())
    ng = Ngspice()
    _, read = layout(tmp_path, "two", ng, audit=True)
    assert sorted(ng.decks) == ["cap.sp", "dc.sp", "hold.sp"]
    assert read.summary()["self_audit"]["identical"] == 3 and read.summary()["hits"] == 3


def test_a_running_round_stops_reading_a_folder_another_round_switched_off(tmp_path):
    layout(tmp_path, "one", Ngspice())
    _, running = layout(tmp_path, "two", Ngspice())
    assert running.summary()["hits"] == 6 and not running.switched_off()
    other = cache_mod.named(tmp_path)
    other.disable("differs")
    ng = Ngspice()
    deck = tmp_path / "one/dc/inv/hold.sp"
    running.runner(ng, cache_mod.CELL_DECKS)(["ngspice", "-b", str(deck)], tmp_path / "one")
    assert ng.decks == ["hold.sp"] and running.switched_off() and running.summary()["disabled"]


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
        record = Path(root) / "receiver_cap" / "record.json"  # receiver_capacitance's own records of this round
        assert not record.exists()
        record.parent.mkdir(parents=True)
        record.write_text("{}")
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
        monkeypatch.setattr(cache_mod.DeckCache, "_audited", lambda self, key, kind: bool(self.hits))
        ng.at = 0.4
        report, ran = measure("two")
        assert report["cell_decks"]["disabled"] and report["cell_decks_discarded"]
        assert len(rounds) == 3 and ran == 1 + 2  # the audited deck, then the whole preparation again
        report, ran = measure("three")  # the folder stays refused
        assert ran == 2 and report["cell_decks"]["hits"] == 0 and "cell_decks_discarded" not in report
        return
    report, ran = measure("two")
    assert ran == 2  # no store: both decks; a store: the first hit of each kind is simulated again (self-audit)
    assert ("cell_decks" in report) == (where == "named") and seen[0] == seen[1]
    if where == "named":
        assert report["cell_decks"]["self_audit"]["identical"] == 2


def test_nested_model_edit_with_preserved_mtime_invalidates_cell_decks(tmp_path):
    model = tmp_path / "device.sp"
    models = f".include {model}\n"
    model.write_text(".model n nmos vto=0.4\n")
    os.utime(model, ns=(1, 1))
    layout(tmp_path, "one", Ngspice(), models=models)
    model.write_text(".model n nmos vto=0.5\n")
    os.utime(model, ns=(1, 1))
    ng = Ngspice()
    _, read = layout(tmp_path, "two", ng, models=models)
    assert len(ng.decks) == 6 and not read.hits


def test_local_cap_json_cannot_bypass_named_deck_checks(tmp_path):
    first, _ = layout(tmp_path, "one", Ngspice())
    root = tmp_path / "one"
    record, = (root / "cap" / "receiver_cap").glob("*.json")
    record.write_text("{}")
    cache = cache_mod.named(root)
    cache.audit_first = False
    run = cache.runner(Ngspice(), cache_mod.CELL_DECKS)
    caps = glitch.receiver_capacitance(libraries(), root / "cells.sp", root / "models.sp",
                                      glitch.cell_devices(CELLS, "VDD", "VSS"), {("inv", "A")},
                                      "VDD", "VSS", root / "cap", run)
    assert caps == first[0] and len(cache.hits) == 4


def test_simultaneous_cell_deck_writers(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=2) as pool:
        one, two = pool.map(lambda name: layout(tmp_path, name, Ngspice())[0], ("one", "two"))
    ng = Ngspice()
    third, read = layout(tmp_path, "three", ng)
    assert one == two == third and not ng.decks and len(read.hits) == 6


@pytest.mark.parametrize("outer", [False, True])
def test_nested_include_shadowed_in_working_or_outer_directory(tmp_path, outer):
    models = tmp_path / "models"
    models.mkdir()
    (models / "part.sp").write_text("R1 1 0 1000\n")
    (models / "top.sp").write_text(".include part.sp\n")
    deck = tmp_path / "dc.sp"
    deck.write_text("test\n.include models/top.sp\nV1 1 0 1\n.control\nop\nprint i(v1)\nquit\n.endc\n.end\n")
    cwd = tmp_path / "work" if outer else tmp_path
    cwd.mkdir(exist_ok=True)
    cache_mod.deck_key(deck, "ngspice", cwd)
    for resistance in (2000, 4000):
        (tmp_path / "part.sp").write_text(f"R1 1 0 {resistance}\n")
        with pytest.raises(ValueError, match="ambiguous include"):
            cache_mod.deck_key(deck, "ngspice", cwd)


def test_local_receiver_summary_includes_nested_model_contents(tmp_path, monkeypatch):
    # Without a shared deck store the old local JSON key skipped every native
    # deck even when the underlying model changed. Keep the same work directory.
    monkeypatch.delenv(cache_mod.CELL_DECKS_ENV)
    root = tmp_path / "local"
    root.mkdir()
    cells = root / "cells.sp"
    cells.write_text(CELLS)
    models = root / "models.sp"
    models.write_text(".include sub/top.sp\n")
    nested = root / "sub"
    nested.mkdir()
    (nested / "top.sp").write_text(".include part.sp\n")
    leaf = nested / "part.sp"
    leaf.write_text(".model n nmos vto=0.4\n")
    os.utime(leaf, ns=(1, 1))
    common = libraries(), cells, models, glitch.cell_devices(CELLS, "VDD", "VSS")
    def measure(run):
        return glitch.receiver_capacitance(*common, {("inv", "A")}, "VDD", "VSS", root / "cap", run)["inv", "A"]
    first_run = Ngspice()
    first = measure(first_run)
    assert first_run.decks and first["min_f"] == pytest.approx(1e-14)
    assert measure(lambda *a: pytest.fail("unchanged local summary should be reused")) == first
    leaf.write_text(".model n nmos vto=0.5\n")
    os.utime(leaf, ns=(1, 1))
    changed = Ngspice()
    def new_measurement(argv, cwd):
        result = changed(argv, cwd)
        # Neutral stand-in native output, distinct from the prior cached value.
        deck = Path(argv[-1])
        assert "vto=0.5" in leaf.read_text()
        wave = Path(re.search(r"wrdata (\S+)", deck.read_text())[1])
        rows = [line.split() for line in wave.read_text().splitlines()]
        wave.write_text("".join(" ".join([*r[:2], str(2 * float(r[2])), *r[3:]]) + "\n" for r in rows))
        return result
    second = measure(new_measurement)
    assert changed.decks and second["min_f"] == pytest.approx(2e-14)
    assert first["key"] != second["key"]
    assert measure(lambda *a: pytest.fail("changed local summary should now be reused")) == second
    # A namesake in one actual deck's working folder makes the nested model
    # source ambiguous; the prior summary must not suppress execution.
    deck_folder = next(p.parent for p in (root / "cap").rglob("cap.sp"))
    (deck_folder / "part.sp").write_text(".model n nmos vto=0.6\n")
    again = Ngspice()
    measure(again)
    assert again.decks
    (deck_folder / "part.sp").unlink()
    assert measure(lambda *a: pytest.fail("unambiguous changed summary should be reused")) == second
    (deck_folder / ".spiceinit").write_text("set numdgt=9\n")
    startup_changed = Ngspice()
    refreshed = measure(startup_changed)
    assert startup_changed.decks and refreshed["min_f"] == pytest.approx(1e-14)
    assert refreshed["key"] != second["key"]
    assert measure(lambda *a: pytest.fail("new startup summary should be reused")) == refreshed
