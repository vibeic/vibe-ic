"""Run a prepared Step 70 Tier 2 round in separate queue jobs.

The coordinator owns the prepared directory. Copy it read-only to each job and
collect the job's result file under the coordinator's round results directory.
Case ranges are zero-based, half-open, within the corner occurrence (also
zero-based in STA_CORNERS). Empty corners need no job.

When only a receiver margin, guard band or search allowance changed, `prepare`
the round again and run `rejudge <decided round> <new round>` before any job:
every stored native result that decides its case under the new limits is taken
over, and tier2/to_simulate.json lists the cases left for `run`, which reads the
earlier jobs' search decks with --legal-journal. `merge` stays the only verdict.

Run `plan DIRECTORY tier2 --repaired NET --first WORST SECOND` after preparation
and as results arrive. Execute each argv in writable scratch, then execute the
job's publish_argv on the coordinator (with its result.json available at the
indicated scratch path). The publisher atomically links a complete result without
replacing an existing file. If the destination or case range is occupied, it refuses;
the scratch file remains intact on both success and failure.
Replan only after outstanding jobs finish. When jobs is empty use merge; a plan
is never a round verdict.

Use `pack <prepared> <output> <corner> [<corner> ...]` once before dispatch to
give each worker just its corner's input. Pass <output>/<corner> to `run`
and keep the full prepared directory on the coordinator for `merge`.

Run merge again after each round. It uses the existing spot check and global
bound-contradiction loop, which write the next round's case list when needed.
To finish through Flow109, set VIBEIC_GLITCH_SHARDS to this prepared directory
when resuming the same project at Candidate signal integrity. The native step
uses valid range records and runs any outstanding cases in its own process.

For a fresh whole run, including its newly built children, set VIBEIC_GLITCH_REJUDGE
to an absolute directory containing a previous prepared round under each design
name. This takes precedence over VIBEIC_GLITCH_SHARDS. Each step prepares its own
layout, rejudges the earlier tier2 records and simulates whatever remains. A
design with no earlier preparation stops after preparation for sharding.

The preparation of another layout reuses the cell measurements (receiver
capacitance, DC curves, holding currents) when VIBEIC_GLITCH_CELL_DECKS names
the folder an earlier preparation filled; see glitch_deck_cache.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager, ExitStack
import fcntl
import gc
import gzip
import hashlib
import marshal
import json
import math
import os
import re
import stat
from pathlib import Path
import pickle
import shutil
import tempfile
from types import SimpleNamespace

import glitch_noise as glitch


class IncompleteRound(RuntimeError):
    """The step cannot grade a round until every scheduled case is present."""


class _PreparedData(pickle.Unpickler):
    # Preserve parsed SPEF, Liberty and OpenSTA data, including tuples, sets and
    # shared references. Preparation writes only standard Python data.
    def find_class(self, module, name):
        raise pickle.UnpicklingError(f"Unexpected prepared object: {module}.{name}")


def _publish(path, write):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            write(stream)
            stream.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def _circuit(case):
    """A prepared case without what follows from a receiver margin. A distributed case's bound decides nothing."""
    judged = [name for name in glitch.JUDGED_AGAINST if name != "bound_v" or case.get("endpoint_gaps")]
    return {**{k: v for k, v in case.items() if k not in (
                *glitch.JUDGED_AGAINST, "verdict", "reason", "verdict_basis", "liberty_edge_pass", "pad_aggressors")},
            "receivers": [{k: v for k, v in r.items() if k not in judged} for r in case["receivers"]]}


class GlitchShards:
    def __init__(self, directory):
        self.root = Path(directory).resolve()
        self.prepared = self.root / "prepared.pickle.gz"

    def save(self, data):
        self.root.mkdir(parents=True, exist_ok=True)
        # Only the coordinator builds the spot decks. Keep its ordered sources,
        # including generated pad cells, before the preparation directory goes away.
        # A round that is saved again keeps what its preparation read: this host may lack the PDK.
        if data.get("spice_available") and not {"cell_spice", "cell_spice_error"} & data.keys():
            try:
                sources = [Path(p).read_bytes() for p in data["settings"]["cell_sources"]]
            except OSError as exc:
                data = dict(data, cell_spice_error=str(exc))
            else:
                data = dict(data, cell_spice=sources)

        def write(stream):
            with gzip.GzipFile(fileobj=stream, mode="wb", compresslevel=1) as compressed:
                pickle.dump(data, compressed, protocol=5)

        _publish(self.prepared, write)

    def spot_sources(self, prepared):
        # Rounds saved again without the PDK carry an error beside the cells their preparation read.
        if "cell_spice_error" in prepared and "cell_spice" not in prepared:
            raise OSError(prepared["cell_spice_error"])
        if "cell_spice" not in prepared:  # path-only rounds
            return prepared["settings"]["cell_sources"]
        import vibeic_temp

        folder = Path(vibeic_temp.mkdtemp(prefix="glitch-cells-"))
        sources = []
        for index, content in enumerate(prepared["cell_spice"]):
            path = folder / f"{index}.spice"
            path.write_bytes(content)
            sources.append(str(path))
        return sources

    def load(self):
        # The round is millions of long-lived objects: collecting garbage while they load costs as much as
        # reading them, and nothing here makes a cycle.
        enabled = gc.isenabled()
        gc.disable()
        try:
            with gzip.open(self.prepared, "rb") as stream:
                return _PreparedData(stream).load()
        finally:
            if enabled:
                gc.enable()

    def pack(self, output, corners):
        prepared = self.load()
        analysed = prepared["analysed"]
        if any(not 0 <= corner < len(analysed) for corner in corners):
            raise ValueError("Corner outside the prepared round")
        plans = {path.parent.name: json.loads(path.read_text())
                 for path in self.root.glob("tier2*/cases.json")}
        keys = [entry[4] for entry in analysed]
        # Keep the original occurrence numbers and the first occurrence of
        # each shared view key. The worker uses all cases of its own corner
        # for holding chords, even when it runs only one range.
        empty = [(None, None, (), None, key, None, None) for key in keys]
        for corner in corners:
            target = GlitchShards(Path(output) / str(corner))
            target.root.mkdir(parents=True, exist_ok=False)
            entries = empty.copy()
            entries[corner] = analysed[corner]
            for name, plan in plans.items():
                if not plan[corner]:
                    continue
                round_dir = target.root / name
                round_dir.mkdir()
                selected = [[] for _ in plan]
                selected[corner] = plan[corner]
                _publish(round_dir / "cases.json", lambda stream: stream.write(json.dumps(selected).encode()))
            view = Path("views") / str(keys.index(keys[corner]))
            shutil.copytree(self.root / view, target.root / view)
            target.save({"analysed": entries, "settings": prepared["settings"]})

    def _prepare_views(self, analysed, selected, settings):
        from _progress_run import Stalled

        directory = self.root / "views"
        directory.mkdir(exist_ok=True)
        keys = {entry[4]: position for position, entry in reversed(list(enumerate(analysed)))}
        for position in selected:
            _, _, _, libs, key, _, _ = analysed[position]
            place = directory / str(keys[key])
            meta = place / "files.json"
            if meta.is_file():
                continue
            try:
                cells, models, ports = glitch.spice_views(
                    libs, settings["cell_sources"], settings["tech_dir"],
                    settings["power"], settings["ground"], place)
                files = [str(Path(path).resolve().relative_to(place)) for path in (cells, models)]
            except (Stalled, InterruptedError):
                raise  # Native stalls/cancellation are not unmeasured view metadata.
            except Exception as exc:
                # Carry the same native view-generation failure to each affected case.
                data = {"error": repr(exc)}
            else:
                tech_dir = Path(settings["tech_dir"])
                if settings["two_stage"] and tech_dir.parent.parent.name == "sky130A":
                    from flow_native_adapters import Commands

                    spefs = (spef for _, spef, _, _, view_key, _, _ in analysed if view_key == key)
                    glitch.prepare_candidate_models(place, cells, models, ports, spefs, libs,
                                                    settings["power"], settings["ground"], Commands(place).run)
                data = {"paths": files, "ports": ports}
            place.mkdir(exist_ok=True)
            _publish(meta, lambda stream: stream.write(json.dumps(data).encode()))

    def _views(self, analysed, key):
        position = next(i for i, entry in enumerate(analysed) if entry[4] == key)
        place = self.root / "views" / str(position)
        data = json.loads((place / "files.json").read_text())
        if "error" in data:
            return {key: (None, data["error"])}
        cells, models = (place / file for file in data["paths"])
        if not cells.is_file() or not models.is_file():
            raise IncompleteRound(f"missing prepared SPICE view for corner {position}")
        return {key: (place, cells, models, data["ports"])}

    @staticmethod
    def whole(project, analysed, settings, views):
        """Scope one-case ranges to freshly prepared simulation inputs, excluding report timings."""
        import glitch_deck_cache as cache

        key = hashlib.sha256()
        def bind(value):
            # No object IDs or reference sharing in the wire representation.
            key.update(marshal.dumps(value, 2))

        bind((cache.simulator_id(), settings, glitch.declared_guards(), glitch.SIMULATION_SECONDS))
        programs = Path(__file__).parent
        for path in sorted([*programs.glob("glitch*.py"), programs / "flow_ic_checks.py",
                            programs / "flow_native_adapters.py"]):
            bind((path.name, path.read_bytes()))
        for corner, spef, cases, libs, view, _, slews in analysed:
            bind((corner, spef, cases, libs, view, slews))
        for view, files in views.items():
            if files[0] is None:
                raise ValueError("SPICE view unavailable")
            place, cells, models, ports = files
            # The transient deck starts in empty scratch, not the view cwd.
            bind((view, ports, cache._startup_content(None, place)))
            for path in (cells, models, place / "candidate_models.sp"):
                bind(cache.expanded(path) if path.is_file() else None)
        return GlitchShards(Path(project) / "work/flow/glitch_ranges" / key.hexdigest())

    @classmethod
    @contextmanager
    def whole_with_views(cls, project, root, analysed, corners, settings):
        """Own optional checkpoint preparation scratch for precisely the native round."""
        from _progress_run import Stalled

        with ExitStack() as stack:
            try:
                directory = stack.enter_context(tempfile.TemporaryDirectory(
                    dir=root, ignore_cleanup_errors=True))
                source = cls(directory)
                source._prepare_views(analysed, corners, settings)
                views = {}
                for corner in corners:
                    views.update(source._views(analysed, analysed[corner][4]))
                checkpoint = cls.whole(project, analysed, settings, views)
            except (Stalled, InterruptedError):
                # A real native no-progress finding or interruption is not a
                # cache-admission problem and must never authorize a retry.
                raise
            except Exception:
                # Optional preparation cannot invalidate the original native path.
                checkpoint, views = None, {}
                stack.close()
            yield checkpoint, views

    def _range_name(self, content):
        return hashlib.sha256(self.root.name.encode() + content).hexdigest() + ".json"

    @staticmethod
    def _validated_selection(name, selected):
        """An actual prepared case may be selected at most once per round."""
        seen = set()
        if type(selected) is not list:
            raise IncompleteRound(f"{name} invalid prepared case list")
        for entries in selected:
            if type(entries) is not list:
                raise IncompleteRound(f"{name} invalid prepared corner list")
            local = set()
            for pair in entries:
                if (type(pair) is not list or len(pair) != 2
                        or any(type(n) is not int or n < 0 for n in pair)):
                    raise IncompleteRound(f"{name} invalid prepared case identity")
                case_index, index = pair
                if index in seen or case_index in local:
                    raise IncompleteRound(f"{name} duplicate prepared case identity {index}")
                seen.add(index)
                local.add(case_index)
        return selected

    def _round_inputs(self, name):
        if name != "tier2" and not re.fullmatch(r"tier2_reopen_[0-9]+", name):
            raise IncompleteRound(f"unknown Tier 2 round: {name}")
        folder = self.root / name
        results = folder / "results"
        cases = folder / "cases.json"
        if (not results.is_dir() or results.resolve() != results
                or not cases.is_file() or cases.resolve() != cases):
            raise IncompleteRound(f"{name} missing or linked prepared case list/results directory")
        # Explicit coordinator ranges require a prepared round; a whole-run
        # checkpoint has a separate writer and content-addressed records.
        if not self.prepared.is_file() or self.prepared.resolve() != self.prepared:
            raise IncompleteRound(f"{name} missing or linked prepared round data")
        try:
            return results, self._validated_selection(name, json.loads(cases.read_text()))
        except (TypeError, ValueError, KeyError, IndexError) as exc:
            raise IncompleteRound(f"{name} invalid prepared case list") from exc

    @staticmethod
    def _range_record(name, selected, raw, label):
        """Validate identity against the actual prepared case selection."""
        try:
            round_name, corner, start, stop, grant, native = json.loads(raw)
            if not (round_name == name and all(type(n) is int for n in (corner, start, stop, grant))
                    and 0 <= corner < len(selected) and 0 <= start < stop <= len(selected[corner])
                    and isinstance(native, list) and len(native) == stop - start and grant > 0):
                raise ValueError("invalid range")
            seen = set()
            for offset, (index, result, spent, waiting) in enumerate(native, start):
                expected = selected[corner][offset][1]
                if type(index) is not int or type(expected) is not int or index != expected or index in seen:
                    raise ValueError("duplicate or unexpected case")
                seen.add(index)
                if not isinstance(result, dict):
                    raise ValueError("missing native result")
                if any(type(value) not in (int, float) or not math.isfinite(value) or value < 0
                       for value in (spent, waiting)):
                    raise ValueError("invalid native timing")
        except (TypeError, ValueError, IndexError, KeyError, OverflowError) as exc:
            raise IncompleteRound(f"{name} invalid range in {label}") from exc
        return corner, start, stop, grant, native

    def _records(self, name, selected, *, checkpoint=False):
        """({case index: its native record}, CPU grants) of a round's range results."""
        self._validated_selection(name, selected)
        records = {}
        grants = []
        directory = self.root / name / "results"
        if directory.is_symlink() or (directory.exists() and not directory.is_dir()):
            raise IncompleteRound(f"{name} invalid results directory")
        for path in sorted(directory.glob("*.json")):
            if path.is_symlink() or not path.is_file():
                raise IncompleteRound(f"{name} invalid result file: {path.name}")
            content = path.read_bytes()
            if checkpoint and path.name != self._range_name(content):
                raise IncompleteRound(f"{name} mismatched range in {path.name}")
            _, _, _, grant, native = self._range_record(name, selected, content, path.name)
            grants.append(grant)
            for index, result, spent, waiting in native:
                if index in records:
                    raise IncompleteRound(f"{name} duplicate or unexpected case {index} in {path.name}")
                records[index] = (index, result, spent, waiting)
        return records, grants

    def publish_result(self, name, source, destination):
        """Coordinator-only no-replace publication; preserve source on every exit."""
        results, selected = self._round_inputs(name)
        source, destination = Path(source).absolute(), Path(destination).absolute()
        if (destination.parent != results or destination.resolve() != destination
                or source.resolve() != source or not source.is_file() or source.is_relative_to(results)):
            raise IncompleteRound(f"{name} invalid result source or destination")
        with os.fdopen(os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
            before = os.fstat(stream.fileno())
            if not stat.S_ISREG(before.st_mode):
                raise IncompleteRound(f"{name} result source is not an ordinary file")
            raw = stream.read()
            after = os.fstat(stream.fileno())
            if ((before.st_size, before.st_mtime_ns, before.st_ctime_ns)
                    != (after.st_size, after.st_mtime_ns, after.st_ctime_ns) or len(raw) != before.st_size):
                raise IncompleteRound(f"{name} result source changed during capture")
        corner, start, stop, _, native = self._range_record(name, selected, raw, source.name)
        tag = f"{corner}-{start}-{stop}"
        if not re.fullmatch(re.escape(tag) + r"(?:-[0-9a-f]{32})?\.json", destination.name):
            raise IncompleteRound(f"{name} result destination does not match its range")
        # Serialize cooperating publishers, including different filenames
        # which might otherwise publish duplicate case ranges. Readers need
        # no lock: the hidden temporary is never part of their *.json roster.
        lockfd = os.open(results / ".publish.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        with os.fdopen(lockfd, "rb+") as lock:
            if not stat.S_ISREG(os.fstat(lock.fileno()).st_mode):
                raise IncompleteRound(f"{name} invalid publication lock")
            fcntl.flock(lock, fcntl.LOCK_EX)
            current_results, current_selection = self._round_inputs(name)
            if current_results != results or current_selection != selected:
                raise IncompleteRound(f"{name} case selection changed before publication")
            if destination.exists() or destination.is_symlink():
                raise IncompleteRound(f"{name} result destination already occupied: {destination.name}")
            records, _ = self._records(name, selected)
            if any(index in records for index, *_ in native):
                raise IncompleteRound(f"{name} case range already occupied")
            with tempfile.NamedTemporaryFile(prefix=".publish-", dir=results, delete=False) as stream:
                temporary = Path(stream.name)
                try:
                    stream.write(raw)
                    stream.flush()
                    os.fsync(stream.fileno())
                    stream.close()
                    # Atomic, same filesystem, never replaces a directory entry.
                    try:
                        os.link(temporary, destination, follow_symlinks=False)
                    except FileExistsError as exc:
                        raise IncompleteRound(f"{name} result destination already occupied: {destination.name}") from exc
                finally:
                    temporary.unlink(missing_ok=True)

    def plan(self, name, repaired, first, size):
        """Prioritize likely violations without changing selection or grading."""
        import sys
        import uuid

        attempt = Path("jobs") / uuid.uuid4().hex

        results, selected = self._round_inputs(name)
        if size < 1 or any(not 0 <= c < len(selected) for c in first):
            raise ValueError("Expected a positive range size and valid corner indices")
        records, _ = self._records(name, selected)
        analysed = self.load()["analysed"]
        non_pass = []
        priority, hard, bulk = [], [], []
        for corner in dict.fromkeys([*first, *range(len(selected))]):
            cases = analysed[corner][2]
            for pos, (index, number) in enumerate(selected[corner]):
                case = cases[index]
                if number in records:
                    glitch._decide(case, records[number][1])
                    if case["verdict"] != "PASS":
                        non_pass.append(dict(corner=corner, position=pos, net=case["net"],
                                             state=case["state"], verdict=case["verdict"], reason=case["reason"]))
                elif case["net"] in repaired:
                    priority.append((corner, pos, pos + 1))
                elif ((case.get("peak_v") or 0) >= 0.85 * case["margin_v"]
                      or (case.get("pad_driven") and len(case["aggressors"]) > 1)):
                    hard.append((corner, pos, pos + 1))
                elif bulk and bulk[-1][0] == corner and bulk[-1][2] == pos and pos - bulk[-1][1] < size:
                    bulk[-1] = (corner, bulk[-1][1], pos + 1)
                else:
                    bulk.append((corner, pos, pos + 1))
        jobs = []
        for bounds in priority + hard + bulk:
            tag = "-".join(map(str, bounds))
            output = attempt / tag
            destination = results / (tag + ".json")
            # A result's range is determined by its content, not its filename.
            # Preserve any existing range record even when its filename looks
            # like the range we are about to dispatch.
            if destination.exists() or destination.is_symlink():
                destination = results / f"{tag}-{attempt.name}.json"
                if destination.exists() or destination.is_symlink():
                    raise IncompleteRound(f"{name} result destination already occupied: {destination.name}")
            jobs.append(dict(range=bounds, argv=[sys.executable, str(Path(__file__).resolve()), "run",
                             str(self.root), name, *map(str, bounds), str(output)],
                             destination=str(destination),
                             publish_argv=[sys.executable, str(Path(__file__).resolve()), "publish",
                                           str(self.root), name, str(output / "result.json"), str(destination)]))
        return dict(done=len(records), total=sum(map(len, selected)), non_pass=non_pass, jobs=jobs)

    @staticmethod
    def _view_identity(view):
        """Native view identity, captured around range execution (never inferred from old paths)."""
        import glitch_deck_cache as cache

        if view[0] is None:
            return None
        place, cells, models, _ = view

        def view_content(path):
            data = Path(path).read_bytes()
            return (hashlib.sha256(data).hexdigest(),
                    hashlib.sha256(cache.expanded(path, data=data).encode()).hexdigest())

        try:
            reduced = Path(place) / "candidate_models.sp"
            # Transient transistor decks run in the prepared view; linear
            # window and screen decks run in a fresh scratch directory. A
            # view-local startup can mask a different HOME/device startup.
            for name in ("SPICE_USERINIT_DIR", "HOME", "USERPROFILE"):
                path = os.environ.get(name)
                if path and not Path(path).is_absolute():
                    return None  # relative search cannot be proven for both cwd contexts
            with tempfile.TemporaryDirectory() as scratch:
                scratch_startup = cache._startup_content(None, scratch)
            inputs = ([view_content(path) for path in (cells, models)],
                      view_content(reduced) if reduced.is_file() else None,
                      cache._startup_content(None, place), scratch_startup, cache.simulator_id())
            return hashlib.sha256(json.dumps(inputs).encode()).hexdigest()
        except (OSError, ValueError):
            # Unbound includes/startup do not invalidate a native result,
            # but cannot establish that it is safe to reuse it.
            return None

    def _corner_inputs(self, prepared, corner):
        """What every deck of a corner is built from besides its case, and the clock uncertainty of its searches."""
        name, spef, cases, libs, key, _, slews = prepared["analysed"][corner]
        view = self._views(prepared["analysed"], key)[key]
        ports = view[3] if view[0] is not None else None
        views = self._view_identity(view)
        settings = prepared["settings"]
        two_stage = {k: v for k, v in (settings["two_stage"] or {}).items()
                     if k not in ("candidate_error_v", "base_error_v", "evidence")}
        widening = "_clock_uncertainty_s"  # of a search's windows: it is in no deck
        uncertainty = (slews or {}).get(widening)
        slews = {k: {n: x for n, x in v.items() if n != widening} if isinstance(v, dict) else v
                 for k, v in (slews or {}).items() if k != widening}
        return uncertainty, (
            name, spef, libs, slews, glitch.holding_chords(cases), views, ports, two_stage,
            settings["power"], settings["ground"])

    def rejudge(self, decided, name="tier2"):
        """Take over from the round `decided` every native record that decides its case under this round's margins and
        today's guard bands (glitch_noise.decided_again); (cases taken, cases to simulate). Nothing is simulated."""
        decided = GlitchShards(decided)
        now, then = self.load(), decided.load()
        plan, former = (json.loads((s.root / name / "cases.json").read_text()) for s in (self, decided))
        stored, _ = decided._records(name, former)
        present, _ = self._records(name, plan)
        guards, two_stage = glitch.declared_guards(), now["settings"]["two_stage"]
        taken, open_cases = 0, []
        for corner, listed in enumerate(plan):
            if not listed:
                continue
            _, spef, cases, libs, _, _, slews = now["analysed"][corner]
            uncertainty, inputs = self._corner_inputs(now, corner)
            input_nets = glitch._driver_input_nets(spef["nets"])
            same, old = False, {}
            if corner < len(former) and former[corner]:
                searched, before = decided._corner_inputs(then, corner)
                same = inputs[5] is not None and inputs == before
                old = {(c["net"], c["state"]): (c, index) for c, index in
                       ((then["analysed"][corner][2][i], index) for i, index in former[corner])}
            run = []

            def publish():
                if run:
                    start, stop = run[0][0], run[-1][0] + 1
                    _publish(self.root / name / "results" / f"rejudged-{corner:02d}-{start:06d}-{stop:06d}.json",
                             lambda stream: stream.write(json.dumps(
                                 [name, corner, start, stop, 1, [record for _, record in run]]).encode()))
                    run.clear()

            for position, (case_index, index) in enumerate(listed):
                if index in present:
                    publish()
                    continue
                case, (before, number) = cases[case_index], old.get(
                    (cases[case_index]["net"], cases[case_index]["state"]), (None, None))
                result, why = None, ""
                if not same or before is None or number not in stored:
                    why = "the corner's inputs differ" if not same else "no stored result"
                elif stored[number][1].get("native_view_identity") != inputs[5]:
                    why = "the record lacks matching native view identity"
                elif _circuit(case) != _circuit(before):
                    why = "the prepared case differs"
                elif not case.get("endpoint_gaps") and glitch.gate_path_gaps(case, input_nets, spef, libs):
                    why = "the round was prepared without a gate path the case has: prepare it again"
                else:
                    ports = inputs[6]

                    def same_loads(then):
                        return (glitch._receiver_screen_caps(case, spef, libs, ports, guards)
                                == glitch._receiver_screen_caps(before, spef, libs, ports, then))
                    result, why = glitch.decided_again(case, before, stored[number][1], two_stage, guards, same_loads)
                    if result is not None and any(
                            (r.get("standard_b") or {}).get("legal_search")
                            and r["standard_b"]["legal_search"]["clock_uncertainty_s"] < (uncertainty or 0.0)
                            for r in [result, *(h.get("result") or {} for h in result.get("hold_scenarios", ()))]):
                        result, why = None, "searched under a smaller clock uncertainty"
                    if result is not None and not glitch.holds_simulated(
                            result, glitch.victim_hold_scenarios(glitch.simulated_as(case, result), spef, libs, ports),
                            any((result.get("receivers_level_v") or {}).get(f"{r['inst']}/{r['pin']}", 0.0) > r["margin_v"]
                                for r in case["receivers"])):
                        result, why = None, "the record's hold states are not today's"
                if result is None:
                    publish()
                    open_cases.append({"corner": corner, "position": position, "case": index, "net": case["net"],
                                       "state": case["state"], "why": why})
                else:
                    taken += 1
                    run.append((position, (index, result, *stored[number][2:])))
            publish()
        _publish(self.root / name / "to_simulate.json",
                 lambda stream: stream.write(json.dumps(open_cases, indent=1).encode()))
        return taken, open_cases

    def merge(self, name, analysed, pending, settings, workers, *, on_settled=None,
              simulate_missing=None, checkpoint=False, checkpoint_fallback=None):
        options = dict(on_settled=on_settled, simulate_missing=simulate_missing,
                       checkpoint=checkpoint, checkpoint_fallback=checkpoint_fallback)
        if not checkpoint:
            return self._merge(name, analysed, pending, settings, workers, **options)
        # A checkpoint is optional. Only one live writer may admit and publish
        # records for this round; a competing native run can proceed uncached.
        with ExitStack() as stack:
            try:
                round_dir = self.root / name
                round_dir.mkdir(parents=True, exist_ok=True)
                lock = stack.enter_context((round_dir / ".checkpoint.lock").open("a+b"))
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                if checkpoint_fallback is None:
                    raise
                return checkpoint_fallback()
            return self._merge(name, analysed, pending, settings, workers, **options)

    def _merge(self, name, analysed, pending, settings, workers, *, on_settled,
               simulate_missing, checkpoint, checkpoint_fallback):
        locations = {id(case): (corner, index) for corner, entry in enumerate(analysed)
                     for index, case in enumerate(entry[2])}
        selected = [[] for _ in analysed]
        for index, (case, _) in enumerate(pending):
            corner, case_index = locations[id(case)]
            selected[corner].append([case_index, index])
        round_dir = self.root / name
        results = round_dir / "results"
        plan = round_dir / "cases.json"
        try:
            if not plan.is_file():
                if checkpoint or simulate_missing is not None:
                    if results.exists() and any(p.suffix == ".json" for p in results.iterdir()):
                        raise IncompleteRound(f"{name} has range results with no prepared case list")
                if simulate_missing is not None and not checkpoint:
                    return simulate_missing(pending, on_settled=on_settled)
                round_dir.mkdir(parents=True, exist_ok=True)
                results.mkdir(exist_ok=True)
                if not checkpoint:
                    self._prepare_views(analysed, (i for i, cases in enumerate(selected) if cases), settings)
                _publish(plan, lambda stream: stream.write(json.dumps(selected).encode()))
            elif json.loads(plan.read_text()) != selected:
                raise IncompleteRound(f"{name} selection differs from the prepared case list")
            records, grants = self._records(name, selected, checkpoint=checkpoint)
        except (OSError, ValueError, TypeError, KeyError, IndexError, IncompleteRound):
            # Only admission can fall back. No native result or settled callback
            # has happened yet, so this is the exact original simulation path.
            if not checkpoint or checkpoint_fallback is None:
                raise
            return checkpoint_fallback()
        if checkpoint:
            offsets = {index: (corner, offset) for corner, entries in enumerate(selected)
                       for offset, (_, index) in enumerate(entries)}
            if on_settled:
                for index, result, *_ in records.values():
                    on_settled(pending[index][0], result)
        if len(records) != len(pending):
            if simulate_missing is None:
                raise IncompleteRound(f"{name} has {len(records)}/{len(pending)} case results")
            missing = [index for index in range(len(pending)) if index not in records]

            def collect(native):
                for index, result, spent, waiting in native:
                    position = missing[index]
                    records[position] = (position, result, spent, waiting)
                    if checkpoint:
                        # Incomplete decks remain visible this run and retry on restart.
                        case = pending[position][0].copy()
                        glitch._decide(case, result)
                        if case["verdict"] in ("PASS", "FAIL"):
                            c, start = offsets[position]
                            try:
                                content = json.dumps([name, c, start, start + 1, workers, [records[position]]]).encode()
                                _publish(results / self._range_name(content), lambda stream: stream.write(content))
                            except (OSError, TypeError, ValueError):
                                pass  # Keep the native result even if persistence is unavailable.
                        if on_settled:
                            on_settled(pending[position][0], result)

            simulate_missing([pending[index] for index in missing], collect_records=collect)
            grants.append(workers)
        return glitch.reduce_simulations(pending, (records[i] for i in range(len(pending))),
                                         glitch.SIMULATION_SECONDS, max(grants, default=workers),
                                         on_settled=None if checkpoint else on_settled)

    def correlate(self, measure, report, extra):
        path = self.root / "correlation.json"
        keys = ("spice_correlation", "spice_correlation_error")
        if not path.is_file():
            measure()
            data = ({key: report[key] for key in keys if key in report},
                    report["stage_seconds"].get("correlate"), extra.get("spot_check_missing"))
            _publish(path, lambda stream: stream.write(json.dumps(data).encode()))
        else:
            fields, seconds, missing = json.loads(path.read_text())
            report.update(fields)
            if seconds is not None:
                report["stage_seconds"]["correlate"] = seconds
            if missing:
                extra["spot_check_missing"] = missing

    def run_range(self, name, corner, start, stop, output, *, journal=None, clock_uncertainty_s=None):
        """`journal`: a directory of finished legal-search decks to continue from (glitch_legal_search); without one
        the range starts its own in its output. `clock_uncertainty_s` is the constraints' set_clock_uncertainty for a
        round prepared before Step 70 recorded it (without either, a legal search is NOT_MEASURED): it only widens the
        searched windows, never the legal ones."""
        from flow_native_adapters import Commands, MeasuredProcess, container_cpus
        from flow_ppa_record import plugin_version

        if name != "tier2" and not (name.startswith("tier2_reopen_") and name[13:].isdecimal()):
            raise ValueError(f"Unknown Tier 2 round: {name}")
        prepared = self.load()
        gc.freeze()  # a range's own decks are short-lived; a full collection must not walk the whole round again
        analysed = prepared["analysed"]
        selected = self._validated_selection(name, json.loads((self.root / name / "cases.json").read_text()))
        if not 0 <= corner < len(selected) or not 0 <= start < stop <= len(selected[corner]):
            raise ValueError(f"Invalid corner {corner} case range [{start}, {stop})")
        _, spef, cases, libs, key, _, slews = analysed[corner]
        if slews and clock_uncertainty_s is not None:
            slews["_clock_uncertainty_s"] = max(clock_uncertainty_s, slews.get("_clock_uncertainty_s") or 0.0)
        # Only case selection changes on reopen: its simulation inputs are the
        # same prepared bound-pass case, even though its reason was reset.
        indexes = selected[corner][start:stop]
        pending = [(cases[case_index], (key, spef, libs, slews)) for case_index, _ in indexes]
        output = Path(output).resolve()
        output.mkdir(parents=True, exist_ok=False)
        workers = container_cpus(thread_budget=False)
        version = plugin_version()
        views = self._views(analysed, key)
        # An explicitly resumed journal may contain historical decks without
        # this execution-time identity. Preserve journal behavior, but do not
        # label its aggregate as a newly measured reusable range.
        identity = self._view_identity(views[key]) if journal is None else None

        def deck_run(argv, cwd):
            commands = Commands(Path(str(argv[-1])).parent)
            commands.process = MeasuredProcess
            return commands.run(argv, cwd=cwd)

        def collect(records):
            # Shared include/startup files may have changed since preparation
            # or an earlier range. Only carry a stable execution-time identity.
            stable = identity if identity == self._view_identity(views[key]) else None
            native = sorted((indexes[i][1], {**result, "plugin_version": version,
                                             "native_view_identity": stable}, spent, waiting)
                            for i, result, spent, waiting in records)
            _publish(output / "result.json",
                     lambda stream: stream.write(json.dumps([name, corner, start, stop, workers, native]).encode()))

        glitch.settle(pending, **prepared["settings"], folder=output / "decks", run=deck_run,
                      seconds=glitch.SIMULATION_SECONDS, workers=workers,
                      prepared_views=views, collect_records=collect,
                      batch_candidates=True, holding_chords={id(spef): glitch.holding_chords(cases)},
                      legal_journal=Path(journal).resolve() if journal else output / "legal_search")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    prepare = commands.add_parser("prepare", help="Prepare from a native config and State")
    for name in ("directory", "output", "config", "state"):
        prepare.add_argument(name, type=Path)
    plan = commands.add_parser("plan", help="Report non-PASS cases and list missing range commands in priority order")
    plan.add_argument("directory", type=Path)
    plan.add_argument("round")
    plan.add_argument("--first", type=int, nargs="+", default=[], help="Corner indices, worst first")
    plan.add_argument("--repaired", action="append", default=[], help="Prioritize this net (repeatable)")
    plan.add_argument("--size", type=int, default=80)
    publish = commands.add_parser("publish", help="Atomically publish one completed worker result without replacement")
    publish.add_argument("directory", type=Path)
    publish.add_argument("round")
    publish.add_argument("source", type=Path)
    publish.add_argument("destination", type=Path)
    worker = commands.add_parser("run", help="Run one native shard in the granted container")
    worker.add_argument("directory", type=Path)
    worker.add_argument("round")
    for name in ("corner", "start", "stop"):
        worker.add_argument(name, type=int)
    worker.add_argument("output", type=Path)
    worker.add_argument("--legal-journal", type=Path, help="Continue the legal-alignment search from these decks")
    worker.add_argument("--clock-uncertainty-s", type=float,
                        help="set_clock_uncertainty of a round prepared without it")
    pack = commands.add_parser("pack", help="Copy only the requested corners for range workers")
    pack.add_argument("directory", type=Path)
    pack.add_argument("output", type=Path)
    pack.add_argument("corners", type=int, nargs="+")
    again = commands.add_parser("rejudge", help="Decide a new round from an earlier one's native results where they tell")
    again.add_argument("decided", type=Path, help="The earlier round, with its range results")
    again.add_argument("directory", type=Path, help="The round prepared with the new margins")
    merge = commands.add_parser("merge", help="Use Step 70's reducer once the round is complete")
    merge.add_argument("directory", type=Path)
    merge.add_argument("output", type=Path)
    args = parser.parse_args()
    shards = GlitchShards(args.directory)
    if args.action == "plan":
        print(json.dumps(shards.plan(args.round, args.repaired, args.first, args.size)))
        return
    if args.action == "publish":
        shards.publish_result(args.round, args.source, args.destination)
        return
    if args.action == "run":
        shards.run_range(args.round, args.corner, args.start, args.stop, args.output,
                         journal=args.legal_journal, clock_uncertainty_s=args.clock_uncertainty_s)
        return
    if args.action == "rejudge":
        from collections import Counter

        taken, left = shards.rejudge(args.decided)
        stored, _ = shards._records("tier2", json.loads((shards.root / "tier2/cases.json").read_text()))
        print(json.dumps({"taken_over": taken, "to_simulate": len(left), "why": Counter(c["why"] for c in left),
                          "simulated_by": Counter(r[1].get("plugin_version") or "version not recorded"
                                                  for r in stored.values())}))
        return
    if args.action == "pack":
        shards.pack(args.output, args.corners)
        return

    from flow_ic_checks import GlitchNoise

    args.output.mkdir(parents=True, exist_ok=True)
    state = None
    owner = SimpleNamespace(step_dir=args.output)
    if args.action == "prepare":
        from librelane.common import Toolbox
        from librelane.state import State

        if shards.prepared.exists():
            parser.error("Prepared data already exists. Use merge.")
        state = State.load(json.loads(args.state.read_text()), validate_path=False)
        owner.config = json.loads(args.config.read_text())
        owner.toolbox = Toolbox(args.output / "toolbox")
    elif not shards.prepared.is_file():
        parser.error("Missing prepared data. Run prepare first.")
    try:
        _, metrics = GlitchNoise.measure(owner, state, shard_directory=shards.root)
    except IncompleteRound as exc:
        parser.exit(2, f"NOT_MEASURED: {exc}\n")
    print(json.dumps(metrics))


if __name__ == "__main__":
    main()
