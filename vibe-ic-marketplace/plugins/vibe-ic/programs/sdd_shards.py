"""Grade Step 73 Small-delay-defect ATPG from fault shards run in separate jobs.

Set VIBEIC_SDD_SHARDS to an absolute directory when the runner reaches
small_delay_defect_atpg (VIBEIC_SDD_SHARD_SPANS: how many simulator spans to
prepare; default the job's CPU grant, as an unsharded grade). With no plan in
the directory, Step 73 generates and exports its transition patterns there,
compiles the timed bench, runs the fault-free controls, writes the span plan
and ends NOT_MEASURED (sdd_shards_prepared). The bench has absolute paths:
give every worker the directory at the same path (`pack` writes what it
needs) and run `run <directory> FIRST LAST OUTPUT` for whole prepared spans.
Collect each OUTPUT under <directory>/shards/ and run the step again with the
same VIBEIC_SDD_SHARDS: it checks the prepared content, merges every span once
with the normal grader and judges the row as the single-host grade does.
The re-entry refuses a changed netlist, SDF, small-delay size or Liberty file
(sealed in bundle.json); a merged row names the plan digest and the shard
count and lists the seal, the plan and the shard files in its reports. Only
`run` output may be merged. The simulator is bound by the first line of
`vvp -V`: run Phase A and every shard on one EDA image tag.
VIBEIC_SDD_SHARD_SCREEN=off prepares without the static small-delay screen, so
every slack-screened and held fault is simulated (default on, as on one host,
where a missed floor reruns the grade without it). A directory prepared with
the screen on is refused with it off: prepare a new, empty directory.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import tarfile

import production_test_fault_grade as grader

GRADE = Path("serial/sdd_fault_grade")
BUNDLE = "bundle.json"
SCREEN_INPUT = "VIBEIC_SDD_SHARD_SCREEN"
# What the row reads from preparation besides the fault plan, relative to the directory.
PREPARED = ("atpg/transition_fault_atpg_run.json", "serial/transition_serial.stil",
            "serial/native_transition_serial_readback/native_stil_expanded.json",
            "serial/native_transition_serial_readback/stil_roundtrip.json")


class SddShards:
    def __init__(self, root, spans=None, screen=True):
        self.root = Path(root)
        self.spans = spans
        self.screen = screen

    @classmethod
    def from_environment(cls):
        """None without VIBEIC_SDD_SHARDS; ValueError for a value the grade cannot use."""
        root = os.environ.get("VIBEIC_SDD_SHARDS")
        if not root:
            return None
        if not Path(root).is_absolute():
            raise ValueError(f"VIBEIC_SDD_SHARDS must be an absolute path (the bench has absolute paths): {root}")
        screen = os.environ.get(SCREEN_INPUT, "on")
        if screen not in ("on", "off"):
            raise ValueError(f"{SCREEN_INPUT} must be on or off: {screen}")
        spans = os.environ.get("VIBEIC_SDD_SHARD_SPANS")
        if spans is None:
            from flow_native_adapters import container_cpus
            return cls(root, container_cpus(thread_budget=False), screen == "on")
        if not spans.isdecimal() or int(spans) < 1:
            raise ValueError(f"VIBEIC_SDD_SHARD_SPANS must be a positive span count: {spans}")
        return cls(root, int(spans), screen == "on")

    @property
    def grade(self):
        return self.root / GRADE

    def prepared(self):
        return (self.grade / "fault_shards.json").is_file()

    def attach(self, folder):
        """Make the step's transition folder this directory. A directory with files but no
        plan is an unfinished preparation: refuse it rather than mix two runs."""
        if not self.prepared():
            if self.root.exists() and any(self.root.iterdir()):
                raise ValueError(f"{self.root} holds files but no prepared plan; give a new, empty directory.")
            self.root.mkdir(parents=True, exist_ok=True)
        folder.symlink_to(self.root, target_is_directory=True)

    def _inputs(self, netlist, sdf, delay_ps=None, libraries=()):
        """What the grade reads from the State and the configuration: the netlist, the default-corner SDF,
        the small-delay size, and the Liberty files that classify the faults (by file name)."""
        return {"netlist": grader._file_digest(netlist), "sdf": grader._file_digest(sdf), "small_delay_ps": delay_ps,
                "libraries": sorted([Path(path).name, grader._file_digest(path)] for path in libraries)}

    def seal(self, netlist, sdf, delay_ps=None, libraries=()):
        """Record the content the row reads besides the fault plan, and the State inputs."""
        files = {name: grader._file_digest(self.root / name) for name in PREPARED}
        record = {"binding": grader.shard_binding(self.grade), "files": files,
                  "inputs": self._inputs(netlist, sdf, delay_ps, libraries)}
        pending = self.root / (BUNDLE + ".part")
        pending.write_text(json.dumps(record, indent=1) + "\n")
        pending.replace(self.root / BUNDLE)

    def check(self, netlist, sdf, delay_ps=None, libraries=()):
        """ValueError naming the first prepared file or State input that differs."""
        path = self.root / BUNDLE
        if not path.is_file():
            raise ValueError(f"{path} is missing: the preparation did not finish.")
        try:
            record = json.loads(path.read_text())
            binding, files, inputs = record["binding"], dict(record["files"]), dict(record["inputs"])
        except (ValueError, KeyError, TypeError) as exc:
            raise ValueError(f"{path} is not a complete seal ({exc!r}); prepare the directory again.") from exc
        plan = grader.check_prepared_bundle(self.grade)
        if grader.shard_binding(self.grade) != binding:
            raise ValueError(f"Prepared plan {self.grade / 'fault_shards.json'} differs from the sealed one.")
        for name, digest in files.items():
            if not (self.root / name).is_file() or grader._file_digest(self.root / name) != digest:
                raise ValueError(f"Prepared file {self.root / name} is missing or differs from the sealed one.")
        for name, value in self._inputs(netlist, sdf, delay_ps, libraries).items():
            if name not in inputs:
                raise ValueError(f"{path} does not seal the {name}; prepare the directory again.")
            if inputs[name] != value:
                if name == "small_delay_ps":
                    raise ValueError(f"The small-delay size {value} ps differs from the {inputs[name]} ps the shards "
                                     "were prepared and graded at.")
                raise ValueError(f"The State's {name} differs from the one the shards were prepared on.")
        if plan["report"].get("small_delay_ps") != delay_ps:
            raise ValueError(f"The small-delay size {delay_ps} ps differs from the plan's "
                             f"{plan['report'].get('small_delay_ps')} ps.")
        if not self.screen and grader.screen_kept(plan["report"]):
            raise ValueError(f"{self.grade / 'fault_shards.json'} was prepared with the static screen on; "
                             f"{SCREEN_INPUT}=off needs a new, empty directory.")

    def merged_detail(self):
        """The route a merged grade came from: the plan's digest and the shard files."""
        return (f"Merged from {len(self.outputs())} shard files of plan {grader.shard_binding(self.grade)} "
                f"(sdd_shards, {self.root}). ")

    def disclosed(self):
        """The files that show the grade was merged from shards: seal, plan and every shard."""
        return [self.root / BUNDLE, self.grade / "fault_shards.json", *self.outputs()]

    def outputs(self):
        return sorted((self.root / "shards").glob("*.json"))

    def prepared_detail(self):
        plan = grader._fault_shard_plan(self.grade)
        return (f"sdd_shards_prepared: {len(plan['spans'])} simulator spans of {plan['report']['faults']} faults "
                f"in {self.root}. Grade whole spans with `sdd_shards.py run {self.root} FIRST LAST OUTPUT` "
                f"(the directory at the same path), collect the outputs in {self.root / 'shards'} and run "
                "small_delay_defect_atpg again with the same VIBEIC_SDD_SHARDS.")

    def pack(self, output):
        """The files a worker reads: the plan and every file it names."""
        plan = grader.check_prepared_bundle(self.grade, controls=False)
        with tarfile.open(output, "w:gz", compresslevel=1) as archive:
            for path in [self.grade / "fault_shards.json", *map(Path, plan["files"])]:
                archive.add(path, arcname=str(path.relative_to(self.root.parent)), recursive=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="action", required=True)
    run = commands.add_parser("run", help="Grade prepared spans FIRST..LAST (inclusive fault ordinals)")
    run.add_argument("directory", type=Path)
    run.add_argument("first", type=int)
    run.add_argument("last", type=int)
    run.add_argument("output", type=Path)
    pack = commands.add_parser("pack", help="Archive what a worker needs, relative to the directory's parent")
    pack.add_argument("directory", type=Path)
    pack.add_argument("output", type=Path)
    args = parser.parse_args()
    shards = SddShards(args.directory.resolve())
    if args.action == "pack":
        shards.pack(args.output)
        return 0
    from flow_native_adapters import container_cpus

    try:
        complete = grader.run_fault_shard(shards.grade, args.first, args.last, args.output,
                                          jobs=container_cpus(thread_budget=False))
    except (OSError, ValueError) as exc:
        parser.exit(2, f"NOT_MEASURED: {exc}\n")
    return 0 if complete else 1


if __name__ == "__main__":
    raise SystemExit(main())
