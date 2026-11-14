"""Stage the plugin runtime for an author without private host/test assets.

The caller mounts this directory, the current input and the work directory.
The source checkout, benchmark datasets and host result storage stay outside
that mount. This does not sandbox an actor running directly on the host.
"""
from pathlib import Path
import shutil


_PRIVATE_DIRS = {"tests", "test", "calibration", "benchmark", "node_modules",
                 "__pycache__", ".pytest_cache", ".git"}
_HOST_FILES = {
    "cvdp_complete_census_baseline.json", "published_record_staleness_baseline.json",
    "execution_backend_policy.json", "execution_analog_contracts.json",
    "execution_modes_portfolio.json", "verify_fail_triage.py",
    "tb_vcs_only_construct_detect.py", "tb_vcs_only_construct_remediate.py",
    "verilator_timing_fallback_check.py", "blindness_audit.py",
    "eda_image_preflight.py", "harness_verdict_forgery_gate.py",
}


def stage(destination: Path, source: Path = Path(__file__).resolve().parents[1]) -> Path:
    destination, source = Path(destination), Path(source)
    if (destination.resolve().is_relative_to(source.resolve())
            or source.resolve().is_relative_to(destination.resolve())):
        raise ValueError("Author support output must be outside the plugin source")
    # This is the caller-owned runtime output, rebuilt on context refresh so
    # stale private files cannot survive a later, narrower source selection.
    if destination.is_symlink():
        destination.unlink()
    elif destination.exists():
        shutil.rmtree(destination)
    destination.mkdir(parents=True, exist_ok=False)
    def ignore(directory, names):
        return {name for name in names if name in _PRIVATE_DIRS or name in _HOST_FILES
                or name.startswith("benchmark_") or (Path(directory) / name).is_symlink()}
    # Copy only runtime roots. Nothing under host benchmark/history is inspected.
    for name in ("programs", "agents", "skills", "flow", "schemas", "templates", ".claude-plugin"):
        root = source / name
        if root.is_dir() and not root.is_symlink():
            shutil.copytree(root, destination / name, ignore=ignore, dirs_exist_ok=True)
    return destination
