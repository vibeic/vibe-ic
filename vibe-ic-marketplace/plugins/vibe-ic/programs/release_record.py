"""Explicit local copy of existing native release views; never a release gate."""
from __future__ import annotations

import argparse
import gzip
import json
from pathlib import Path
import shutil
import sys
import tempfile

import flow_engine as engine
from flow_engine_evidence import acceptance_status, bound_files, diagnostic_path, diagnostic_report, rtl_inputs

RELEASE_ROWS = {"design_release", "ip_release_views_and_documentation"}


def relative_file(project, key):
    """An ordinary, project-local file without linked path components."""
    if not isinstance(key, str):
        raise ValueError("Expected a project-relative file path")
    path = Path(key)
    if not key or path.is_absolute() or path.as_posix() != key or ".." in path.parts:
        raise ValueError("Expected a project-relative file path")
    current = project
    for part in path.parts:
        current /= part
        if current.is_symlink():
            raise ValueError(f"Linked path: {key}")
    if not current.is_file():
        raise ValueError(f"Missing file: {key}")
    return current


def recorded_views(project):
    """Read the existing release row and its already bound native report identities."""
    if diagnostic_path(project):
        raise ValueError("Diagnostic project")
    summary = json.loads(relative_file(project, "reports/flow_engine.json").read_text())
    if diagnostic_report(summary):
        raise ValueError("Diagnostic report")
    selected = engine.select_steps(engine.read_json(engine.TABLE), summary["route"], summary["features"], None, None)
    if not selected or selected[-1]["name"] not in RELEASE_ROWS:
        raise ValueError("No physical release row selected")
    step = selected[-1]
    receipt = relative_file(project, f"steps/{step['name']}/result.json")
    receipt_bytes = receipt.read_bytes()
    row = json.loads(receipt_bytes)
    status = acceptance_status(row)
    if (row.get("name") != step["name"] or status not in {"PASS", "PASS_WITH_WAIVERS"}
            or row.get("tool_ran") is not True or row.get("tool_exit_code") != 0):
        raise ValueError("No accepted native release row is recorded")
    evidence = row.get("gate_evidence") or {}
    reports = evidence.get("reports")
    if not isinstance(reports, dict) or not reports:
        raise ValueError("No bound native release reports")
    if evidence.get("rtl") != rtl_inputs(project):
        raise ValueError("Recorded release RTL differs from current RTL")
    root = Path(step["tool"]["destination"])
    suffixes = set(step["tool"]["formats"].values())
    # The current table names the actual snapshot directory and view formats.
    # Only its top-level view files bound by the native row are eligible; no
    # arbitrary reports, logs, docs, unbound source or entire directory export.
    eligible = {key: digest for key, digest in reports.items() if isinstance(key, str)
                and Path(key).parent == root and Path(key).suffix in suffixes}
    gds = [Path(key) for key in eligible if Path(key).suffix == ".gds"]
    if len(gds) != 1:
        raise ValueError("Expected one bound native release GDS")
    required = {(root / (gds[0].stem + suffix)).as_posix() for suffix in suffixes}
    if not required <= eligible.keys():
        raise ValueError("Missing bound native release views")
    return receipt_bytes, status, {key: eligible[key] for key in sorted(required)}


def check_output(project, output):
    output = output.absolute()
    if output.exists() or output.is_symlink() or not output.parent.is_dir():
        raise ValueError("Output must be a new folder in an existing directory")
    resolved = output.resolve()
    if resolved.is_relative_to(project):
        raise ValueError("Output cannot be inside the project")
    return output


def copy_view(source, destination, expected, *, compressed):
    # Copy into a private snapshot, then verify the exact copied bytes using
    # the existing native report helper and the already recorded binding.
    # Compression reads only that verified snapshot; it cannot race a
    # subsequent change to the native source or create another identity.
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent, prefix=".view-") as temp:
        snapshot = Path(temp) / "view"
        shutil.copyfile(source, snapshot)
        if bound_files(Path(temp), [snapshot]) != {"view": expected}:
            raise ValueError(f"Bound native release file changed: {source.name}")
        if compressed:
            with snapshot.open("rb") as incoming, destination.open("xb") as raw:
                with gzip.GzipFile(filename="", fileobj=raw, mode="wb", mtime=0) as outgoing:
                    shutil.copyfileobj(incoming, outgoing)
        else:
            snapshot.rename(destination)


def build(project, output, *, public=False, share_files=(), copy_project=False):
    """Create only a local folder. `public` selects raw allowlisted copies, not publication."""
    project = Path(project).resolve(strict=True)
    if public and (copy_project or not share_files):
        raise ValueError("An explicit --public local export needs --share-file and cannot copy the project")
    if public:
        # Absence of this marker grants no sharing permission. Even this
        # local export is refused for a marked confidential project.
        marker = project / "input/confidential"
        if marker.exists() or marker.is_symlink():
            raise ValueError("Project is marked confidential")
    output = check_output(project, Path(output))
    receipt, status, views = recorded_views(project)
    chosen = list(share_files) if share_files else list(views)
    if len(chosen) != len(set(chosen)) or any(key not in views for key in chosen):
        raise ValueError("Select only distinct bound native release views")
    sources = {key: relative_file(project, key) for key in chosen}
    if public and any(source.stat().st_nlink != 1 for source in sources.values()):
        raise ValueError("Linked export artifact")
    # Prepare in a private sibling first. Native project files are never
    # written. If any copy fails, no final output folder has been created.
    with tempfile.TemporaryDirectory(dir=output.parent, prefix=".release-copy-") as temp:
        stage = Path(temp)
        for key, source in sources.items():
            name = key if public else key + ".gz"
            copy_view(source, stage / name, views[key], compressed=not public)
        if not public:
            (stage / "native-result.json").write_bytes(receipt)
            if copy_project:
                # Explicit local backup convenience only; do not follow
                # external links or include this unrestricted copy in export.
                shutil.copytree(project, stage / "project", symlinks=True)
        output.mkdir(mode=0o700)
        for child in stage.iterdir():
            child.rename(output / child.name)
    return status, tuple(chosen)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("project", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--share-file", action="append", default=[], metavar="RELATIVE_PATH")
    parser.add_argument("--public", action="store_true", help="Prepare explicit raw local views only; does not publish")
    parser.add_argument("--copy-project", action="store_true", help="Also copy the project locally; symlinks preserved")
    args = parser.parse_args(argv)
    try:
        project = args.project.resolve(strict=True)
        if args.public and args.output is None:
            raise ValueError("Choose --output for the selected local export")
        output = args.output or project.with_name(project.name + "-record")
        status, chosen = build(project, output, public=args.public, share_files=args.share_file,
                               copy_project=args.copy_project)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        print(f"Local copy unavailable: {exc}. Native verdict unchanged.", file=sys.stderr)
        return 2
    print(f"Copied {len(chosen)} recorded native view(s) to {output}. Native row: {status}; unchanged.")
    if args.public:
        print("Local folder only. Inspect all contents and obtain sharing permission separately.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
