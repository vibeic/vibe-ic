"""Run a prepared Step 70 Tier 2 round in separate queue jobs.

The coordinator owns the prepared directory. Copy it read-only to each job and
collect the job's result file under the coordinator's round results directory.
Case ranges are zero-based, half-open, within the corner occurrence (also
zero-based in STA_CORNERS). Empty corners need no job.

Run merge again after each round. It uses the existing spot check and global
bound-contradiction loop, which write the next round's case list when needed.
To finish through Flow109, set VIBEIC_GLITCH_SHARDS to this prepared directory
when resuming the same project at Candidate signal integrity. The native step
uses valid range records and runs any outstanding cases in its own process.

Reuse between repair rounds (step-70 plan D3, the range form of glitch_deck_cache): each range
result also records, per case, the sha256 of everything that case's simulation reads (its own
case record, the SPEF entries of its victim and aggressors, OpenSTA's slews and arrival windows
at its aggressor drivers, and the corner's libraries, SPICE views, settings and Tier 2 code), and
the ngspice identity of the range. In an intermediate repair round only (the same gate as the
deck cache), a round planned with a previous shard directory as its source simulates only the
cases whose fingerprint that source has no result for; the others take the stored result, which
the step's reducer judges under the current gate as if it had just been simulated. A seeded 2 %
of hits (and the first) are simulated anyway and must match the stored result, or the pass is
reported with the cache disabled and the repair loop runs it again without reuse.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
from pathlib import Path
import pickle
import tempfile
from types import SimpleNamespace

import glitch_noise as glitch


class IncompleteRound(RuntimeError):
    """The step cannot grade a round until every scheduled case is present."""


#: The fingerprint contract (bump when what it covers changes).
REUSE_FORMAT = "glitch-range-reuse/1"
#: Case fields that record a verdict, not a simulation input.
VERDICT_FIELDS = frozenset(("verdict", "reason", "verdict_basis", "reopened_bound_pass", "simulation",
                            "bound_exceeded", "bound_exceeded_detail", "failing_receivers"))
#: Result fields that time the run rather than describe the waveform.
TIMING_FIELDS = frozenset(("stage_seconds", "ngspice_seconds", "parse_seconds"))


def _json(value):
    def plain(item):
        if isinstance(item, (set, frozenset)):
            return sorted(item, key=repr)
        raise TypeError(f"unhashable prepared value {type(item).__name__}")
    return json.dumps(value, sort_keys=True, default=plain, allow_nan=True)


def corner_digest(libs, view, settings):
    """sha256 of what every case of one corner shares: its Liberty data, SPICE view (cell and
    model files, ports, .spiceinit), settings and the Tier 2 code. A view's reduced candidate
    models are left out: they are the original cards of the bins the design binds (v1.48.42)."""
    digest = hashlib.sha256(f"{REUSE_FORMAT}\0".encode())
    digest.update(_json(libs).encode())
    digest.update(_json(settings).encode())
    if len(view) == 2:
        digest.update(f"view error {view[1]}".encode())
    else:
        place, cells, models, ports = view
        startup = Path(place) / ".spiceinit"
        for data in (Path(cells).read_bytes(), Path(models).read_bytes(), _json(ports).encode(),
                     startup.read_bytes() if startup.is_file() else b"absent"):
            digest.update(hashlib.sha256(data).digest())
    for module in (glitch.__file__, __file__):
        digest.update(hashlib.sha256(Path(module).read_bytes()).digest())
    return digest.hexdigest()


def case_fingerprint(case, spef, slews, ports, corner):
    """sha256 of everything settle() reads for this case beyond its corner (`corner_digest`)."""
    nets = spef["nets"]
    ramps, windows = {}, {}
    for agg in case.get("aggressors", ()):
        drv = (nets.get(agg["net"]) or {}).get("driver") or {}
        if drv.get("inst"):
            for port in (ports or {}).get(str(drv.get("cell")).lower(), ()):
                key = glitch._plain(f"{drv['inst']}/{port}")
                ramps[key] = (slews or {}).get(key)
        pin = glitch._plain(f"{drv['inst']}/{drv.get('pin')}" if drv.get("inst") else drv.get("node"))
        windows[pin] = ((slews or {}).get("_windows") or {}).get(pin)
    payload = {"corner": corner, "case": {k: v for k, v in case.items() if k not in VERDICT_FIELDS},
               "nets": {net: nets.get(net) for net in [case["net"], *(a["net"] for a in case.get("aggressors", ()))]},
               "ramps": ramps, "windows": windows, "clocks": (slews or {}).get("_clocks"),
               "propagated": (slews or {}).get("_propagated")}
    return hashlib.sha256(_json(payload).encode()).hexdigest()


def comparable(result):
    """A simulation result without its run times (the self-audit's comparison)."""
    if isinstance(result, dict):
        return {k: comparable(v) for k, v in result.items() if k not in TIMING_FIELDS}
    if isinstance(result, list):
        return [comparable(v) for v in result]
    return result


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


def _simulator():
    """sha256 of this container's ngspice identity (glitch_deck_cache.simulator_id), or None."""
    import glitch_deck_cache

    try:
        return hashlib.sha256(glitch_deck_cache.simulator_id().encode()).hexdigest()
    except (OSError, ValueError):
        return None


def _complete(result):
    """A stored result may be reused only when it measured every receiver (no failed, stopped or
    unmeasured window deck): the reducer then judges it as a fresh one."""
    return (result.get("receiver_max_v") is not None and "error" not in result
            and (result.get("alignment") or {}).get("window_status") != "NOT_MEASURED")


class GlitchShards:
    def __init__(self, directory, *, reuse_from=None, cache=None):
        self.root = Path(directory).resolve()
        self.prepared = self.root / "prepared.pickle.gz"
        # reuse_from: an earlier round's shard directory. Set only in an intermediate repair round:
        # `cache` is that pass's glitch_deck_cache.DeckCache (read=True), the D3 gate.
        self.reuse_from = Path(reuse_from).resolve() if reuse_from else None
        self.cache = cache
        self.reuse_summary = None

    def save(self, data):
        self.root.mkdir(parents=True, exist_ok=True)

        def write(stream):
            with gzip.GzipFile(fileobj=stream, mode="wb", compresslevel=1) as compressed:
                pickle.dump(data, compressed, protocol=5)

        _publish(self.prepared, write)

    def load(self):
        with gzip.open(self.prepared, "rb") as stream:
            return _PreparedData(stream).load()

    def _prepare_views(self, analysed, selected, settings):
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

    def _fingerprints(self, analysed, pending, settings, indexes):
        digests = {}
        out = {}
        for index in indexes:
            case, (key, spef, libs, slews) = pending[index]
            if key not in digests:
                view = self._views(analysed, key)[key]
                digests[key] = (corner_digest(libs, view, settings), view[3] if len(view) == 4 else {})
            corner, ports = digests[key]
            out[index] = case_fingerprint(case, spef, slews, ports, corner)
        return out

    def _plan_reuse(self, name, analysed, pending, settings, path):
        """Write `path` (reused.json): every pending case whose fingerprint has a complete result
        in the source shard directory, from one ngspice identity. Returns the reused indexes."""
        stored, simulators = {}, set()
        for source in sorted(self.reuse_from.glob("*/results/*.json")):
            data = json.loads(source.read_text())
            meta = data[6] if len(data) > 6 and isinstance(data[6], dict) else {}
            if meta.get("format") != REUSE_FORMAT or len(meta.get("fingerprints") or ()) != len(data[5]):
                continue
            simulators.add(meta.get("simulator"))
            for fingerprint, (_, result, *_) in zip(meta["fingerprints"], data[5]):
                if not _complete(result):
                    continue
                origin = f"{source.parent.parent.name}/{source.name}"
                known = stored.setdefault(fingerprint, (result, origin))
                if comparable(known[0]) != comparable(result):
                    stored[fingerprint] = (None, origin)  # two different results: reuse neither
        if len(simulators) != 1 or None in simulators:
            return set()
        records, first = [], True
        import glitch_deck_cache

        for index, fingerprint in self._fingerprints(analysed, pending, settings, range(len(pending))).items():
            result, origin = stored.get(fingerprint, (None, None))
            if result is None:
                continue
            draw = int(hashlib.sha256(f"{glitch_deck_cache.AUDIT_SEED}:{name}:{fingerprint}".encode())
                       .hexdigest()[:8], 16) / 2 ** 32
            records.append([index, fingerprint, result, first or draw < glitch_deck_cache.AUDIT_FRACTION, origin])
            first = False
        data = {"format": REUSE_FORMAT, "source": str(self.reuse_from), "simulator": simulators.pop(),
                "records": records}
        _publish(path, lambda stream: stream.write(json.dumps(data).encode()))
        return {record[0] for record in records if not record[3]}

    def merge(self, name, analysed, pending, settings, workers, *, on_settled=None,
              simulate_missing=None):
        locations = {id(case): (corner, index) for corner, entry in enumerate(analysed)
                     for index, case in enumerate(entry[2])}
        selected = [[] for _ in analysed]
        for index, (case, _) in enumerate(pending):
            corner, case_index = locations[id(case)]
            selected[corner].append([case_index, index])
        round_dir = self.root / name
        results = round_dir / "results"
        plan = round_dir / "cases.json"
        reuse_file = round_dir / "reused.json"
        if not plan.is_file():
            if simulate_missing is not None:
                if any(results.glob("*.json")):
                    raise IncompleteRound(f"{name} has range results with no prepared case list")
                return simulate_missing(pending, on_settled=on_settled)
            round_dir.mkdir(exist_ok=True)
            results.mkdir(exist_ok=True)
            self._prepare_views(analysed, (i for i, cases in enumerate(selected) if cases), settings)
            kept = set()
            if self.reuse_from is not None:
                kept = self._plan_reuse(name, analysed, pending, settings, reuse_file)
            planned = [[entry for entry in cases if entry[1] not in kept] for cases in selected]
            _publish(plan, lambda stream: stream.write(json.dumps(planned).encode()))
        reused = json.loads(reuse_file.read_text()) if reuse_file.is_file() else None
        if reused is not None and self.reuse_from is None:
            raise IncompleteRound(f"{name} was planned to reuse earlier results, which this pass may not "
                                  "use (only an intermediate repair round may): prepare a new shard directory")
        kept = {} if reused is None else {record[0]: record for record in reused["records"] if not record[3]}
        audited = {} if reused is None else {record[0]: record for record in reused["records"] if record[3]}
        selected = [[entry for entry in cases if entry[1] not in kept] for cases in selected]
        if json.loads(plan.read_text()) != selected:
            raise IncompleteRound(f"{name} selection differs from the prepared case list")
        if reused is not None:
            fresh = self._fingerprints(analysed, pending, settings, [*kept, *audited])
            if any(fresh[index] != record[1] for index, record in [*kept.items(), *audited.items()]):
                raise IncompleteRound(f"{name} reuses a result whose case inputs changed since it was planned")

        records = {}
        grants = []
        for path in sorted(results.glob("*.json")):
            round_name, corner, start, stop, grant, native, *meta = json.loads(path.read_text())
            if not (round_name == name and 0 <= corner < len(selected)
                    and 0 <= start < stop <= len(selected[corner])
                    and len(native) == stop - start and grant > 0):
                raise IncompleteRound(f"{name} invalid range in {path.name}")
            if reused is not None and (meta[:1] or [{}])[0].get("simulator") != reused["simulator"]:
                raise IncompleteRound(f"{name} range {path.name} ran another ngspice than the reused results")
            grants.append(grant)
            for offset, (index, result, spent, waiting) in enumerate(native, start):
                expected = selected[corner][offset][1]
                if index != expected or index in records:
                    raise IncompleteRound(f"{name} duplicate or unexpected case {index} in {path.name}")
                records[index] = (index, result, spent, waiting)
        if reused is not None:
            for index, record in kept.items():
                result = {key: value for key, value in record[2].items() if key != "stage_seconds"}
                records[index] = (index, {**result, "reused_from": {"source": record[4],
                                                                    "fingerprint": record[1]}}, 0.0, 0.0)
        if len(records) != len(pending):
            if simulate_missing is None:
                raise IncompleteRound(f"{name} has {len(records)}/{len(pending)} case results")
            missing = [index for index in range(len(pending)) if index not in records]

            def collect(native):
                for index, result, spent, waiting in native:
                    position = missing[index]
                    records[position] = (position, result, spent, waiting)

            simulate_missing([pending[index] for index in missing], collect_records=collect)
            grants.append(workers)
        if reused is not None:
            different = [{"case": index, "fingerprint": record[1], "source": record[4]}
                         for index, record in audited.items()
                         if comparable(records[index][1]) != comparable(record[2])]
            if different and self.cache is not None:
                self.cache.disable(f"range reuse self-audit: a fresh result differs from {different[0]}")
            summary = self.reuse_summary or {"mode": "range-reuse", "format": REUSE_FORMAT, "hits": 0,
                                             "self_audit": {"audited": 0, "identical": 0, "different": []},
                                             "disabled": False, "sources": []}
            summary["hits"] += len(kept)
            summary["self_audit"]["audited"] += len(audited)
            summary["self_audit"]["identical"] += len(audited) - len(different)
            summary["self_audit"]["different"] += different
            summary["disabled"] = summary["disabled"] or bool(different)
            summary["sources"].append({"round": name, "source": reused["source"],
                                       "simulator_sha256": reused["simulator"]})
            self.reuse_summary = summary
        return glitch.reduce_simulations(pending, (records[i] for i in range(len(pending))),
                                         glitch.SIMULATION_SECONDS, max(grants, default=workers),
                                         on_settled=on_settled)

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

    def run_range(self, name, corner, start, stop, output):
        from flow_native_adapters import Commands, container_cpus

        if name != "tier2" and not (name.startswith("tier2_reopen_") and name[13:].isdecimal()):
            raise ValueError(f"Unknown Tier 2 round: {name}")
        prepared = self.load()
        analysed = prepared["analysed"]
        selected = json.loads((self.root / name / "cases.json").read_text())
        if not 0 <= corner < len(selected) or not 0 <= start < stop <= len(selected[corner]):
            raise ValueError(f"Invalid corner {corner} case range [{start}, {stop})")
        _, spef, cases, libs, key, _, slews = analysed[corner]
        # Only case selection changes on reopen: its simulation inputs are the
        # same prepared bound-pass case, even though its reason was reset.
        indexes = selected[corner][start:stop]
        pending = [(cases[case_index], (key, spef, libs, slews)) for case_index, _ in indexes]
        output = Path(output).resolve()
        output.mkdir(parents=True, exist_ok=False)
        workers = container_cpus(thread_budget=False)

        def deck_run(argv, cwd):
            return Commands(Path(str(argv[-1])).parent).run(argv, cwd=cwd)

        view = self._views(analysed, key)
        reused = self.root / name / "reused.json"
        simulator = _simulator()
        if reused.is_file() and json.loads(reused.read_text())["simulator"] != simulator:
            raise ValueError(f"{name} reuses results of another ngspice than this container's")
        found = view[key]
        digest = corner_digest(libs, found, prepared["settings"])
        prints = {case_index: case_fingerprint(cases[case_index], spef, slews,
                                               found[3] if len(found) == 4 else {}, digest)
                  for case_index, _ in indexes}
        position = {index: case_index for case_index, index in indexes}

        def collect(records):
            native = sorted((indexes[i][1], result, spent, waiting)
                            for i, result, spent, waiting in records)
            meta = {"format": REUSE_FORMAT, "simulator": simulator,
                    "fingerprints": [prints[position[record[0]]] for record in native]}
            _publish(output / "result.json", lambda stream: stream.write(
                json.dumps([name, corner, start, stop, workers, native, meta]).encode()))

        glitch.settle(pending, **prepared["settings"], folder=output / "decks", run=deck_run,
                      seconds=glitch.SIMULATION_SECONDS, workers=workers,
                      prepared_views=view, collect_records=collect,
                      batch_candidates=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    prepare = commands.add_parser("prepare", help="Prepare from a native config and State")
    for name in ("directory", "output", "config", "state"):
        prepare.add_argument(name, type=Path)
    worker = commands.add_parser("run", help="Run one native shard in the granted container")
    worker.add_argument("directory", type=Path)
    worker.add_argument("round")
    for name in ("corner", "start", "stop"):
        worker.add_argument(name, type=int)
    worker.add_argument("output", type=Path)
    merge = commands.add_parser("merge", help="Use Step 70's reducer once the round is complete")
    merge.add_argument("directory", type=Path)
    merge.add_argument("output", type=Path)
    merge.add_argument("--project", type=Path,
                       help="The project in its repair loop; with VIBEIC_GLITCH_REUSE_FROM set, an "
                            "intermediate repair round reuses that shard directory's results")
    args = parser.parse_args()
    shards = GlitchShards(args.directory)
    if args.action == "run":
        shards.run_range(args.round, args.corner, args.start, args.stop, args.output)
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
    elif args.project is not None:
        owner.config = {"DESIGN_DIR": str(args.project.resolve())}
    try:
        _, metrics = GlitchNoise.measure(owner, state, shard_directory=shards.root)
    except IncompleteRound as exc:
        parser.exit(2, f"NOT_MEASURED: {exc}\n")
    print(json.dumps(metrics))


if __name__ == "__main__":
    main()
