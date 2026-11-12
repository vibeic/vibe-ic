"""Self-contained native trials in the caller's existing job-folder spool."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tarfile
import time
import uuid


PLUGIN = Path(__file__).resolve().parent.parent
RUN_SCRIPT = '''#!/usr/bin/env bash
set -uo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")" || exit 1
job_dir=$(pwd -P)
native_rc=2
finish() {
    python3 plugin/programs/flow_ppa_spool.py collect "$native_rc"
    date -u +%FT%TZ > ended.txt
    printf '%s\\n' "$native_rc" > exit-code.txt
}
trap finish EXIT
date -u +%FT%TZ > started.txt
container=$(python3 -c 'import json; print(json.load(open("job.json"))["container"])')
image=$(python3 -c 'import json; print(json.load(open("config.json"))["image"])')
task_scratch="${FLEET_SCRATCH:-${TMPDIR:?A job scratch directory is required}}"
docker run --rm --name "$container" --cpus CPU_COUNT --memory MEMORYg --memory-swap MEMORYg \\
    --user "$(id -u):$(id -g)" --network none --shm-size 4g \\
    -v "$job_dir:/work:rw" -v "$task_scratch:/scratch:rw" \\
    -e VIBEIC_TMP=/scratch -e TMPDIR=/scratch -e PYTHONDONTWRITEBYTECODE=1 \\
    -e VIBEIC_EDA_IMAGE="$image" -w /work --entrypoint bash "$image" -lc '
        ll_site=$(python3 -c "import pathlib,librelane; print(pathlib.Path(librelane.__file__).parent.parent)")
        export PYTHONPATH="/work/plugin/programs:$ll_site:${PYTHONPATH:-}"
        exec python3 /work/plugin/programs/vibeic_temp.py exec -- python3 /work/plugin/programs/flow_ppa_spool.py worker
    ' > native.log 2>&1
native_rc=$?
exit "$native_rc"
'''


def trial_resources(reference):
    """Size one trial from its reference, including scratch and collection margin."""
    usage = (reference or {}).get("resource_usage", {})
    request = {}
    if usage.get("disk_bytes", 0) > 0:
        request["disk_gb"] = math.ceil(2 * usage["disk_bytes"] / 10**9 + 2)
    if usage.get("memory_peak_bytes", 0) > 0:
        request["memory_gib"] = max(4, math.ceil(1.5 * usage["memory_peak_bytes"] / 2**30 + 1))
    return request


OOM_COUNTERS = (Path("/sys/fs/cgroup/memory.events"),
                Path("/sys/fs/cgroup/memory/memory.oom_control"))


def memory_kills():
    """The kernel's count of processes killed at this container's memory limit."""
    for path in OOM_COUNTERS:
        try:
            for line in path.read_text().splitlines():
                key, _, count = line.partition(" ")
                if key == "oom_kill":
                    return int(count)
        except (OSError, ValueError):
            continue
    return None


def memory_killed(row):
    """A memory-limit kill, or a container that ended by SIGKILL without a report."""
    return bool((row.get("resource_usage") or {}).get("memory_kills")) or row.get("exit_code") == 137


def memory_limit():
    """This container's own memory limit in bytes, or None when it has none."""
    for path in (Path("/sys/fs/cgroup/memory.max"), Path("/sys/fs/cgroup/memory/memory.limit_in_bytes")):
        try:
            value = int(path.read_text())
        except (OSError, ValueError):
            continue
        return value if value < 2**60 else None
    return None


def larger_memory(row):
    """Twice the request when the job filled its own limit and was killed there.

    A kill below the limit came from the host, which a larger request cannot change.
    """
    usage, request = row.get("resource_usage") or {}, (row.get("resource_request") or {}).get("memory_gib")
    if usage.get("memory_kills") and request and usage.get("memory_peak_bytes", 0) >= .99 * request * 2**30:
        return 2 * request
    return None


def publish(project, outbox, variant, *, cpus, flow_args, level, image,
            entry_level=0, native_samples=150, avg_cpus=None, disk_gb=60, memory_gib=None):
    """Publish only after inputs, programs and the two contract files are ready."""
    project, outbox = Path(project).resolve(), Path(outbox).resolve()
    if outbox.is_relative_to(project) or outbox.is_relative_to(PLUGIN):
        raise ValueError("The job spool must be outside the project and plugin")
    outbox.mkdir(parents=True, exist_ok=True)
    job = "vibeic-ppa-" + uuid.uuid4().hex
    staging = outbox / ("." + job)
    staging.mkdir()
    try:
        shutil.copytree(PLUGIN, staging / "plugin",
                        ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache", ".git"))
        shutil.copytree(project, staging / "inputs", ignore=lambda path, names: {
            item for item in names if item == ".git" or (Path(path) == project
            and entry_level != 3 and item in {"steps", "reports", "work", "runs"})})
        from vibeic_temp import relocate_project
        relocate_project(staging / "inputs", {str(project): "/work/inputs"})
        name, overrides = variant
        (staging / "config.json").write_text(json.dumps({
            "name": name, "overrides": overrides, "public_args": list(flow_args),
            "cpus": cpus, "ppa_level": level, "image": image,
            "entry_level": entry_level, "native_samples": native_samples}, indent=2) + "\n")
        memory_gib = cpus * 4 if memory_gib is None else memory_gib
        (staging / "job.json").write_text(json.dumps({
            "cpus": cpus, "label": "Native PPA trial " + name, "container": job,
            "avg_cpus": avg_cpus if avg_cpus is not None else max(1, cpus * .75),
            "memory_gib": memory_gib, "disk_gb": disk_gb,
            "priority": 10 if name == "reference" else 0, "keep_run": False}, indent=2) + "\n")
        script = RUN_SCRIPT.replace("CPU_COUNT", str(cpus)).replace("MEMORY", str(memory_gib))
        (staging / "run.sh").write_text(script)
        (staging / "run.sh").chmod(0o755)
        staging.rename(outbox / job)
    except Exception:
        shutil.rmtree(staging)
        raise
    return job


def discard_job(directory, job):
    """Delete consumed spool payloads even if they were already removed."""
    def on_error(function, path, error):
        if not isinstance(error[1], FileNotFoundError):
            raise error[1]

    shutil.rmtree(Path(directory) / job, onerror=on_error)


def worker(root):
    from flow_explore import run_variant
    import vibeic_temp

    config = json.loads((root / "config.json").read_text())
    cpus = config["cpus"]
    if config.get("entry_level") == 3:
        from flow_ppa_native import search_native
        from vibeic_temp import relocate_project

        project = root / "project"
        project.mkdir()
        reference = project / "reference"
        shutil.move(root / "inputs", reference)
        relocate_project(reference, {"/work/inputs": str(reference)})
        report = search_native(reference, project / "searches", cpus=cpus,
                               samples=config["native_samples"])
        row = {"name": config["name"], "project": str(root / "project"),
               "exit_code": 0, "all_pass": False, "rows": [], "metrics": {},
               "state": "COMPLETED", "native_report": report}
    else:
        row = run_variant(root / "inputs", root, ("project", config["overrides"]),
                          cpus, config["public_args"], config["ppa_level"])
    row["name"] = config["name"]
    usage = {}
    try:
        sizes = subprocess.check_output(["du", "-sb", str(root),
            str(vibeic_temp.current_run()), str(vibeic_temp.scratch())], text=True)
        usage["disk_bytes"] = sum(int(line.split()[0]) for line in sizes.splitlines())
    except (OSError, ValueError, subprocess.CalledProcessError):
        pass
    for path in (Path("/sys/fs/cgroup/memory.peak"),
                 Path("/sys/fs/cgroup/memory/memory.max_usage_in_bytes")):
        try:
            usage.update(memory_peak_bytes=int(path.read_text()), memory_peak_source=str(path))
            break
        except (OSError, ValueError):
            continue
    kills = memory_kills()
    if kills is not None:
        usage["memory_kills"] = kills
    row["resource_usage"] = usage
    spec = json.loads((root / "job.json").read_text())
    row["resource_request"] = {key: spec[key] for key in ("cpus", "avg_cpus", "disk_gb", "memory_gib")}
    if kills:
        # A tool killed for memory did not measure the design.
        ours = usage.get("memory_peak_bytes", 0) >= .99 * spec["memory_gib"] * 2**30
        row.update(state="NOT_MEASURED", all_pass=False, killed_rows=row.get("rows", []), rows=[],
                   detail=(f"Not measured: {kills} process(es) were stopped by our budget, the job's "
                           f"container memory limit of {spec['memory_gib']} GiB (memory_gib in "
                           "programs/flow_ppa_spool.py); the native rows are not a verdict" if ours else
                           f"Not measured: {kills} process(es) were killed for memory below the job's "
                           f"limit of {spec['memory_gib']} GiB, so the host ran out; the native rows "
                           "are not a verdict"))
    (root / "metrics.json").write_text(json.dumps(row, indent=2) + "\n")
    return row["exit_code"] if row["exit_code"] is not None else 2


def finish(root, code):
    """Keep native evidence in returned names before exit-code.txt is written."""
    reports = root / "reports"
    reports.mkdir(exist_ok=True)
    config = json.loads((root / "config.json").read_text())
    metrics = root / "metrics.json"
    if not metrics.is_file():
        metrics.write_text(json.dumps({"name": config["name"], "exit_code": code,
            "all_pass": False, "state": "NOT_MEASURED", "rows": [], "metrics": {},
            "project": str(root / "project"), "overrides": config["overrides"],
            "resolved_settings": {}, "native_activity": {}, "violation_metrics": {},
            "ppa_level": config["ppa_level"], "wall_seconds": None,
            "detail": "Native trial launch did not produce a report"}) + "\n")
    for source, target in (("project.log", "public-entry.log"), ("native.log", "native.log")):
        log = root / source
        if log.is_file():
            shutil.copyfile(log, reports / target)
    project = root / "project"
    project.mkdir(exist_ok=True)
    try:
        with tarfile.open(reports / "project.tar.gz", "w:gz", compresslevel=1) as archive:
            archive.add(project, arcname="project")
        row = json.loads(metrics.read_text())
        usage = row.get("resource_usage", {})
        if usage.get("disk_bytes"):
            usage["disk_bytes"] += (reports / "project.tar.gz").stat().st_size
            metrics.write_text(json.dumps(row, indent=2) + "\n")
    except OSError as exc:
        row = json.loads(metrics.read_text())
        row.update(state="NOT_MEASURED", all_pass=False, collection_error=str(exc))
        metrics.write_text(json.dumps(row, indent=2) + "\n")

    shutil.copyfile(metrics, reports / "trial.json")


def deadline():
    """Bound queue/return waiting, separately from native engineering limits."""
    seconds = float(os.environ.get("VIBEIC_PPA_SPOOL_TIMEOUT_SECONDS", 7 * 24 * 3600))
    if not 0 < seconds < float("inf"):
        raise ValueError("VIBEIC_PPA_SPOOL_TIMEOUT_SECONDS must be positive and finite")
    return time.monotonic() + seconds


def not_returned(job, destination, variant):
    name, overrides = variant
    return {"name": name, "project": str(destination), "overrides": overrides,
            "exit_code": None, "all_pass": False, "rows": [], "metrics": {},
            "resolved_settings": {}, "native_activity": {}, "violation_metrics": {},
            "state": "NOT_MEASURED", "spool_job": job,
            "detail": "No complete native result returned before the spool wait deadline "
                      "(VIBEIC_PPA_SPOOL_TIMEOUT_SECONDS); no retry was submitted"}


def collect(job, results, destination):
    """Read completed native payloads; a partly transferred archive stays pending."""
    result = Path(results) / job
    code_file, metrics_file = result / "exit-code.txt", result / "metrics.json"
    archive = result / "reports/project.tar.gz"
    if not all(path.is_file() for path in (code_file, metrics_file)):
        return None
    import vibeic_temp

    try:
        code = int(code_file.read_text().strip())
        row = json.loads(metrics_file.read_text())
        if row.get("collection_error"):
            destination = Path(destination)
            destination.mkdir(parents=True, exist_ok=True)
        else:
            if not archive.is_file():
                return None
            with vibeic_temp.TemporaryDirectory(prefix="ppa-result-") as staging:
                with tarfile.open(archive) as bundle:
                    bundle.extractall(staging, filter="data")
                destination = Path(destination)
                shutil.move(str(Path(staging) / "project"), destination)
    except (EOFError, tarfile.ReadError, ValueError):
        return None
    mapping = {str(row.get("project") or "/work/project"): str(destination),
               "/work/inputs": str(destination)}
    # The returned archive preserves raw worker files; local State paths must
    # name the collected views so downstream native consumers can load them.
    for path in destination.rglob("*.json"):
        try:
            before = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        after = vibeic_temp.relocate(before, mapping)
        if after != before:
            mode = stat.S_IMODE(path.stat().st_mode)
            path.chmod(mode | stat.S_IWUSR)
            try:
                path.write_text(json.dumps(after, indent=2) + "\n")
            finally:
                path.chmod(mode)
    returned_reports = destination / "reports/spool"
    shutil.copytree(result / "reports", returned_reports, dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("project.tar.gz"))
    row = vibeic_temp.relocate(row, mapping)
    row.update(exit_code=code, all_pass=bool(row.get("all_pass")) and code == 0,
               spool_job=job, spool_result=str(returned_reports))
    return row


if __name__ == "__main__":
    if sys.argv[1:] == ["worker"]:
        sys.exit(worker(Path.cwd()))
    if len(sys.argv) == 3 and sys.argv[1] == "collect":
        finish(Path.cwd(), int(sys.argv[2]))
    else:
        sys.exit("Internal worker invocation requires its job folder")
