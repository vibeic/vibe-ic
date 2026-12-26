"""Keep the exported views with the reports and build a local record.

LibreLane exports a snapshot but does not archive the release or assemble
release files across resumed flow windows. Never infer PASS from a window.
"""
import argparse
import functools
import gzip
import hashlib
import itertools
import json
import lzma
import os
from pathlib import Path
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import zlib

from _eda_pin import IMAGE_REPO_DEFAULT, reference_digest

import flow_engine as engine
from _ic_release_artefacts import rel
from _release_docs_contract import doc_dir
from foundry_handoff_package_check import sha256_file


def inventory(project, tool, top):
    root = project / tool["destination"]
    roots = [root]
    if tool.get("adapter") == "ip_release_docs":
        roots.append(project / doc_dir("ip") / top)
    files = {rel(project, p): p for folder in roots for p in folder.rglob("*") if p.is_file()}
    for suffix in tool["formats"].values():
        if rel(project, root / (top + suffix)) not in files:
            raise ValueError(f"Missing release view {top}{suffix}")
    return files


def archive_hash(path):
    digest = hashlib.sha256()
    try:
        with gzip.open(path, "rb") as stream:
            for chunk in iter(lambda: stream.read(1 << 20), b""):
                digest.update(chunk)
    except (EOFError, zlib.error, OSError) as exc:
        raise ValueError("Missing or corrupt compressed release file") from exc
    return digest.hexdigest()


def retain(project, tool, top):
    folder = project / "reports/release"
    folder.mkdir(parents=True, exist_ok=True)
    records = {}
    for name, path in sorted(inventory(project, tool, top).items()):
        digest = sha256_file(path)
        target = folder / (digest + ".gz")
        if not target.exists():
            with tempfile.TemporaryDirectory(dir=folder) as temp:
                stage = Path(temp) / "data"
                with path.open("rb") as src, gzip.open(stage, "wb", compresslevel=6) as dst:
                    shutil.copyfileobj(src, dst)
                stage.replace(target)
        if archive_hash(target) != digest:
            raise ValueError(f"Changed release file {name}")
        records[name] = dict(bytes=path.stat().st_size, sha256=digest, archive=rel(project, target))
    return records


def check(project):
    summary = engine.read_json(project / "reports/flow_engine.json")
    if engine.diagnostic_path(project) or engine.diagnostic_report(summary):
        raise ValueError("Diagnostic project")
    table = engine.read_json(engine.TABLE)
    selected = engine.select_steps(table, summary["route"], summary["features"], None, None)
    rows = {}
    for step in selected:
        name = step["name"]
        row = engine.read_json(project / "steps" / name / "result.json")
        native = engine.ToolResult(row.get("tool_ran"), row.get("tool_exit_code"),
                                   native_steps=row.get("native_steps", []))
        # finish_step reuses a producer verdict for report-only rows.
        reused = (engine.choose_tool(step["tool"], summary["features"])["kind"] == "native_report" and row.get("reports")
                  and not row.get("metrics") and not native.native_steps)
        if (row.get("name") != name or engine.acceptance_status(row) != "PASS"
                or native.ran is not True or "tool_exit_code" not in row or native.exit_code not in (0, None)
                or row.get("ai_review") == "FINDING" or row.get("waived_findings")
                or any(m.get("status") != "PASS" for m in row["metrics"])
                or (not reused and engine.evaluate(native, row["metrics"]) != "PASS")):
            raise ValueError(f"{name} lacks a native PASS")
        rows[name] = row
    if not selected or selected[-1]["name"] not in ("design_release", "ip_release_views_and_documentation"):
        raise ValueError("No physical release selected")
    layout = verify_release(project, selected[-1]["tool"], rows[selected[-1]["name"]])
    return summary, rows, layout


def verify_release(project, tool, row):
    root = project / tool["destination"]
    layouts = list(root.glob("*.gds"))
    if len(layouts) != 1:
        raise ValueError("Expected one top-level release GDS")
    layout = layouts[0]
    files = inventory(project, tool, layout.stem)
    # Earlier releases already bound the exported views in their native report hashes.
    records = row.get("release_files")
    evidence = row.get("gate_evidence", {})
    if "rtl" in evidence and evidence["rtl"] != engine.rtl_inputs(project):
        raise ValueError("The released RTL has changed")
    hashes = evidence.get("reports", {})
    expected = {k: v for k, v in hashes.items() if k.startswith("phase3/")}
    if "release_files" not in row:
        records = {k: {"sha256": v} for k, v in expected.items()}
    if not isinstance(records, dict) or records.keys() != files.keys():
        raise ValueError("Release file list changed")
    for name, path in files.items():
        item = records[name]
        digest = sha256_file(path)
        if (digest != item["sha256"] or digest != expected.get(name, digest)
                or ("release_files" in row and (item["bytes"] != path.stat().st_size
                    or item["archive"] != f"reports/release/{digest}.gz"
                    or archive_hash(project / item["archive"]) != digest))):
            raise ValueError(f"Changed release file {name}")
    return layout


def announce(project, summary):
    if (not summary.get("steps") or summary["steps"][-1].get("name") not in
            ("design_release", "ip_release_views_and_documentation")
            or summary.get("pass") != summary.get("selected") or engine.diagnostic_report(summary)):
        return
    try:
        check(project)
    except (KeyError, ValueError, OSError, EOFError, TypeError):
        return
    folder = shlex.quote(str(project / "reports/release"))
    print(f"Chip passed. Release files in {folder} stay on this machine. "
          f"Copy them with cp -R -- {folder} /your/chosen/folder "
          f"or save the complete project with python3 programs/release_record.py {shlex.quote(str(project))}",
          flush=True)


def private(match):
    # Distinct path keys in JSON must remain distinct after redaction.
    return "<private-" + hashlib.sha256(match[0].encode()).hexdigest()[:16] + ">"


@functools.lru_cache(maxsize=1)
def identities():
    return {socket.gethostname(), os.getenv("USER"), Path.home().name}


def clean(text):
    text = re.sub(r'(?<=")/(?=[\w.~-])[^"\\\n]+', private, text)
    text = re.sub(r"(?<![\w.+-])[\w.+-]+@(?!sha256:[a-f0-9]{64})[\w.-]+", "[email removed]", text)
    text = re.sub(r"(?<=reports/native/)[^/\s\"]+", private, text)
    text = re.sub(r"/(?:home|root|mnt|Users|scratch|tmp|work)/[\w./@+-]+", private, text)
    text = re.sub(r"(?<![\w./:])/(?:[\w.+@:-]+/)+[\w.+@:-]*", private, text)
    text = re.sub(r"(?<![\w./:])/(?:home|root|tmp|mnt|Users|scratch|work)\b", private, text)
    text = re.sub(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", "<address>", text)
    identity = r"(?:host(?:name)?|user(?:name)?|worker|login)"
    text = re.sub(r'("' + identity + r'"\s*:\s*")[^"]*"', r'\1<private>"', text, flags=re.I)
    text = re.sub(r'(\b' + identity + r'\s*[:=]\s*)[\w.-]+(?![\w.=-])', r"\1<private>", text, flags=re.I)
    for value in identities():
        if value and len(value) > 2:
            text = re.sub(r"(?<![\w-])" + re.escape(value) + r"(?![\w-])", "<private>", text, flags=re.I)
    return text


AUTHOR = "phase2/stage1/ai_backup_author.json"


def authored_path(project, key):
    path = project / key
    if (Path(key).as_posix() != key or Path(key).is_absolute() or ".." in Path(key).parts or key == AUTHOR
            or Path(key).parts[:1] not in (("input",), ("phase1",), ("phase2",))
            or path.resolve() != project.resolve() / key):
        raise ValueError("Expected a project-relative authored source")
    return path


def write_authored(project, key, data, model, version):
    """Write the supplied bytes and record their actual author at the same handoff."""
    if not all(value and value.strip() for value in (model, version)):
        raise ValueError("Supply the model and version at authoring time")
    path = authored_path(project, key)
    backup = project / AUTHOR
    if backup.resolve() != project.resolve() / AUTHOR:
        raise ValueError("Linked author record")
    path.parent.mkdir(parents=True, exist_ok=True)
    backup.parent.mkdir(parents=True, exist_ok=True)
    import fcntl
    with backup.open("a+b") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        record = json.loads(backup.read_bytes() or b"{}")
        record.setdefault("author", {"kind": "AI_BACKUP"})
        record.setdefault("authored_files", {})[key] = dict(
            model=model, version=version, sha256=hashlib.sha256(data).hexdigest())
        with tempfile.TemporaryDirectory(dir=path.parent) as folder:
            stage = Path(folder) / "source"
            stage.write_bytes(data)
            stage.replace(path)
        stream.truncate(0)
        stream.write(json.dumps(record, indent=2).encode())


def authors(project):
    files = engine.read_json(project / AUTHOR).get("authored_files", {})
    for key, item in files.items():
        path = authored_path(project, key)
        if not path.is_file() or sha256_file(path) != item["sha256"]:
            raise ValueError(f"Authored file changed: {key}")
    return files


def public_commit(head):
    # Anonymous lookup, independent of the user's private remotes and credentials.
    if not re.fullmatch("[0-9a-f]{40}", head or ""):
        return False
    url = "https://api.github.com/repos/vibeic/vibe-ic/commits/" + head
    try:
        with urllib.request.urlopen(url) as response:
            return response.status == 200 and json.load(response).get("sha") == head
    except urllib.error.HTTPError as exc:
        if exc.code in (404, 422):
            return False
        raise


def replay(project, rows, summary, route, pdk, *, public=False):
    files = authors(project)
    lines = ["## Run it again", "Run `bash rerun.sh` from this record in a fresh directory with Git and Docker.",
             "This reuses the saved inputs and authored sources. It does not call an LLM to recreate them.",
             "The commands follow selected rows in order. Review any manual interventions in the author disclosures.",
             "", "### File authors"]
    seeds = set(files)
    for path in (project / "phase2/stage1").rglob("*"):
        if (path.is_file() and path.suffix in {".v", ".sv", ".vhd", ".vh", ".svh", ".sby", ".hex", ".py", ".sdc"}
                and "/functional/models/" not in path.as_posix()):
            seeds.add(rel(project, path))
    for key in sorted(seeds):
        item = files.get(key)
        model = f"{item['model']} version {item['version']} ({item['sha256']})" if item else "not recorded"
        lines.append(f"- `{key}` — LLM {model}")
    if not seeds:
        lines.append("LLM name and version not recorded.")
    commands = ["#!/bin/bash", "set -eu", "mkdir replay", "mkdir replay/project replay/tmp",
                "cp -R input replay/project/", "git init -q replay/plugin"]
    if not public:
        commands = ["#!/bin/bash", "set -eu",
                    "mkdir replay", "mkdir replay/project replay/tmp", "cp -R project/input replay/project/"]
        lines[1] = ("Set VIBEIC_PLUGIN_ROOT to the original local plugin directory and run `bash rerun.sh` "
                    "with the original Docker image available locally. Set VIBEIC_EDA_IMAGE for missing references.")
    for key in sorted(seeds):
        if public and clean(key) != key:
            raise ValueError("Private replay filename")
        prefix = "" if public else "(cd project && "
        dest = " replay/project/" if public else " ../replay/project/)"
        commands.append(prefix + "cp --parents -- " + shlex.quote(key) + dest)
    lines.extend(["", "### Pinned runs"])
    verified = set()
    roots = {}
    for producer, group in itertools.groupby(rows.values(), lambda row: row.get("produced_by") or {}):
        head = producer.get("plugin_commit")
        version = producer.get("plugin_version")
        image = producer.get("image") or {}
        digest = reference_digest(image.get("reference"))
        names = [row["name"] for row in group]
        if public:
            if head not in verified:
                if not public_commit(head):
                    raise ValueError("A public plugin commit is required for every selected row")
                verified.add(head)
            if not re.fullmatch(r"[0-9]+[.][0-9]+[.][0-9]+", version or ""):
                raise ValueError("Missing plugin tag")
            if not digest or image.get("digest", digest) != digest:
                raise ValueError("Missing or inconsistent runtime image digest")
            pinned = IMAGE_REPO_DEFAULT + "@" + digest
            lines.append(f"- {names[0]} through {names[-1]}: plugin v{version} at `{head}`, image `{pinned}`.")
        else:
            lines.append(f"- {names[0]} through {names[-1]}: {version or 'unknown'} at {head or 'local'}, "
                         f"source SHA-256 {producer.get('plugin_sha256') or 'not recorded'}, "
                         f"image {image.get('reference') or 'not recorded'}.")
        args = ["--route", route, "--pdk", pdk, "--ppa-level", "0",
                "--from", names[0], "--to", names[-1]]
        for key in ("top_name", "ic_name", "delivery_target"):
            if summary["route"].get(key):
                args.extend(["--" + key.replace("_", "-"), summary["route"][key]])
        if summary["route"].get("input_contract") == "original":
            args.extend(["--rtl-input", "original"])
        if not public:
            ref = image.get("reference")
            identity = (head, version, producer.get("plugin_sha256"))
            variable = roots.setdefault(identity, "VIBEIC_PLUGIN_ROOT" + (f"_{len(roots)+1}" if roots else ""))
            lines.append(f"  Set `{variable}` to this local source directory.")
            commands.append("plugin=${" + variable + ":?Set the local plugin directory}")
            commands += ["image=" + (shlex.quote(ref) if ref else '"${VIBEIC_EDA_IMAGE:?Set the local image}"'),
                         'docker run --pull=never --network=none --rm --user "$(id -u):$(id -g)" '
                         '-v "$PWD/replay:/replay" -v "$plugin:/plugin:ro" -w /plugin '
                         '-e VIBEIC_TMP=/replay/tmp -e PYTHONDONTWRITEBYTECODE=1 -e VIBEIC_EDA_IMAGE="$image" '
                         '--entrypoint python3 "$image" programs/vibeic_temp.py exec -- '
                         'python3 programs/vibe_ic_one_shot_runner.py /replay/project ' + shlex.join(args)]
            continue
        if any(clean(arg) != arg for arg in args):
            raise ValueError("Private rerun argument")
        commands += [
            f"git -C replay/plugin fetch --depth=1 https://github.com/vibeic/vibe-ic.git {head}",
            f"git -C replay/plugin checkout --detach {head}",
            'docker run --rm --user "$(id -u):$(id -g)" -v "$PWD/replay:/replay" '
            '-w /replay/plugin/vibe-ic-marketplace/plugins/vibe-ic -e VIBEIC_TMP=/replay/tmp '
            '-e PYTHONDONTWRITEBYTECODE=1 '
            f'-e VIBEIC_PLUGIN_COMMIT={head} -e VIBEIC_EDA_IMAGE={pinned} --entrypoint python3 {pinned} '
            'programs/vibeic_temp.py exec -- python3 programs/vibe_ic_one_shot_runner.py /replay/project '
            + shlex.join(args)]
    return seeds, lines, "\n".join(commands) + "\n"


def versions(producer):
    version, head = producer.get("plugin_version"), producer.get("plugin_commit")
    image = producer.get("image") or {}
    ahead = "UNKNOWN"
    if re.fullmatch(r"[0-9.]+", version or "") and re.fullmatch(r"[a-f0-9]{7,40}(-dirty)?", head or ""):
        git = ["git", "-C", str(Path(__file__).parent)]
        tag, commit = "v" + version, head.split("-")[0]
        try:
            subprocess.run([*git, "merge-base", "--is-ancestor", tag, commit], check=True, capture_output=True)
            ahead = subprocess.check_output([*git, "rev-list", "--count", tag + ".." + commit],
                                            text=True, stderr=subprocess.DEVNULL).strip()
        except (OSError, subprocess.CalledProcessError):
            pass
    return (f"Plugin {version or 'UNKNOWN'}, commit {head or 'UNKNOWN'}, unreleased commits {ahead}, "
            f"image {image.get('reference') or image.get('version') or 'UNKNOWN'}")


def benches(root):
    return {rel(root, p): sha256_file(p) for p in (root / "phase2/stage1").glob("**/tb/**/*")
            if p.is_file() and p.suffix in (".sv", ".v", ".vhd", ".py")}


def local_record(project, output, rows, lines, commands):
    from flow_ppa_record import plugin_sha256
    target = output / "project"
    shutil.copytree(project, target, symlinks=True)
    (output / "RESULT.md").write_text("\n".join(lines) + "\n")
    (output / "rerun.sh").write_text(commands)
    hashes = {rel(output, p): sha256_file(p) for p in sorted(output.rglob("*"))
              if not p.is_symlink() and p.is_file()}
    manifest = {"plugin_sha256": plugin_sha256(), "sha256": hashes,
                "rows": {name: row.get("produced_by") for name, row in rows.items()}}
    (output / "MANIFEST.json").write_text(json.dumps(manifest, indent=2) + "\n")


def check_disclosure(project, previous):
    roots = [project]
    if previous:
        roots.extend([previous, previous / "project"])
    if any(os.path.lexists(root / "input/confidential") for root in roots):
        raise ValueError("Design is confidential")


def build(project, output, notes="", previous=None, *, public=False):
    if public:
        check_disclosure(project, previous)
    summary, rows, layout = check(project)
    if public and (not notes.strip() or re.search(r"(?i)\b(?:TODO|TBD)\b|{{", notes)):
        raise ValueError("Fill the author notes before building")
    if output.resolve().is_relative_to(project.resolve()):
        raise ValueError("Choose an output outside the project")
    table = engine.read_json(engine.TABLE)["steps"]
    route = "ic" if "design_release" in rows else "ip"
    pdk = summary["route"].get("pdk", "UNKNOWN")
    files, recipe, commands = replay(project, rows, summary, route, pdk, public=public)
    labels = {s["name"]: f"{i} {s['name']}" for i, s in enumerate(table, 1)}
    groups = {}
    for name, row in rows.items():
        groups.setdefault(json.dumps(row.get("produced_by", {}), sort_keys=True), []).append(name)
    lines = [f"# {layout.stem} {pdk} {route.upper()}", "", f"{len(rows)} selected native rows passed.",
             "The flow report describes the last invocation. Step results cover the full selection.", "",
             *recipe, "", "## Versions"]
    for producer, names in groups.items():
        lines.append(f"- {versions(json.loads(producer)) if public else producer}. Rows {', '.join(names)}")
    lines += ["", "## Outside the selected route", ", ".join(labels[n] for n in labels if n not in rows),
              "", "## Test benches"]
    current = benches(project)
    if previous:
        if (previous / "project").is_dir():
            previous = previous / "project"
        if not (previous / "phase2/stage1").is_dir():
            raise ValueError("Missing previous bench tree")
        old = benches(previous)
        for key in sorted(old.keys() | current.keys()):
            if current.get(key) != old.get(key):
                change = "added" if key not in old else "removed" if key not in current else "changed"
                lines.append(f"- {change} {key}")
    else:
        lines.append("Changes UNKNOWN without --previous. Present benches: " + ", ".join(sorted(current)))
    lines += ["", "## Author disclosures", notes, "", "## Native results and limits"]
    lines.extend(f"- [{labels.get(n, n)}]({'' if public else 'project/'}steps/{n}/result.json) PASS" for n in rows)
    if not public:
        return local_record(project, output, rows, lines, commands)
    sources = {f"steps/{n}/result.json": f"steps/{n}/result.json" for n in rows}
    sources.update({key: key for key in files})
    sources["reports/flow_engine.json"] = "flow_engine.json"
    for n in rows:
        for tail in ("aggregate.json", "waiver_match.json", "*/reports/lvs.netgen.rpt",
                     "*/reports/lvs.netgen.json", "*/reports/drc.magic.rpt", "*/reports/drc.klayout.json"):
            for path in (project / "steps" / n).glob(tail):
                sources[rel(project, path)] = rel(project, path)
    for tree in ("input", "phase1", "phase2/stage1", "reports/runtime"):
        for path in (project / tree).rglob("*"):
            if (path.is_file() and "/functional/models/" not in path.as_posix()
                    and path.suffix.lower() in {".json", ".md", ".txt", ".v", ".sv", ".vhd", ".vh",
                                               ".svh", ".sby", ".log", ".hex", ".py", ".yaml", ".sdc"}):
                sources[rel(project, path)] = rel(project, path)
    for name in ("reports/public-command.json", "reports/metrics.json"):
        if (project / name).is_file():
            sources[name] = name
    for path in (project / "steps/stream_out/klayout_render").glob("*.png"):
        sources[rel(project, path)] = rel(project, path)
    lef = layout.with_suffix(".lef")
    if lef.is_file():
        sources[rel(project, lef)] = "phase3/stage4/lef/" + lef.name
    gds = "phase3/stage4/gds/" + layout.name
    sources[rel(project, layout)] = gds + ".xz"
    for row in rows.values():
        for key, digest in row.get("gate_evidence", {}).get("reports", {}).items():
            if key in sources and sha256_file(project / key) != digest:
                raise ValueError(f"Changed published report {key}")
    output.mkdir(parents=True, exist_ok=False)
    records = []

    def put(name, data):
        path = output_path(output, name)
        path.write_bytes(data)
        return dict(path=name, bytes=len(data), sha256=sha256_file(path))

    # Group large scratch populations by directory, keeping a digest of the
    # sorted member hashes. Do not publish private scratch filenames.
    scratch = {}
    for path in sorted(project.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        key = rel(project, path)
        if key.startswith("reports/release/"):
            continue
        if key not in sources and key.startswith(("reports/native/", "work/")):
            folder = rel(project, path.parent)
            count, size, digest = scratch.get(folder, (0, 0, hashlib.sha256()))
            digest.update(f"{sha256_file(path)}  {path.name}\n".encode())
            scratch[folder] = count + 1, size + path.stat().st_size, digest
            continue
        item = dict(source_path=clean(key), source_bytes=path.stat().st_size, source_sha256=sha256_file(path),
                    decision="OUT_OF_PUBLISHED_SCOPE", published=[])
        records.append(item)
        if key not in sources:
            continue
        if not path.resolve().is_relative_to(project.resolve()):
            raise ValueError("External publication input")
        name = sources[key]
        if clean(name) != name:
            raise ValueError("Private publication filename")
        if path == layout:
            with path.open("rb") as src, lzma.open(output_path(output, name), "wb") as dst:
                shutil.copyfileobj(src, dst)
            packed = output / name
            published = dict(path=name, bytes=packed.stat().st_size, sha256=sha256_file(packed))
            manifest = (f"{layout.name} {item['source_bytes']}B sha256:{item['source_sha256']}\n"
                        f"{packed.name} {published['bytes']}B sha256:{published['sha256']}\n")
        else:
            raw = path.read_bytes()
            data = raw if path.suffix == ".png" else clean(raw.decode()).encode()
            if path.suffix == ".json":
                json.loads(data)
            published = put(name, data)
            published["redacted"] = data != raw
        item.update(decision="PUBLISHED", published=[published])
    if sources.keys() - {i["source_path"] for i in records if i["published"]}:
        raise ValueError("Incomplete publication inputs")
    for folder, (count, size, digest) in scratch.items():
        records.append(dict(source_path=clean(folder) + "/", source_files=count, source_bytes=size,
                            source_sha256=digest.hexdigest(), source_sha256_of="file hashes sorted by name",
                            decision="OUT_OF_PUBLISHED_SCOPE", published=[]))
    generated = {
        "rerun.sh": commands,
        "RESULT.md": "\n".join(lines) + "\n",
        "GDS_MANIFEST.txt": manifest,
        "phase3/stage4/gds/GDS_MANIFEST.txt": manifest,
        "STEP_ROUTING.txt": "".join(f"{n} PASS steps/{n}/result.json\n" for n in rows),
        "OUTPUTS_MANIFEST.txt": "".join(f"{i['source_path']} {i['source_bytes']}B sha256:{i['source_sha256']} "
                                        f"{i['decision']}\n" for i in records),
    }
    generated["RESULT.md"] = clean(generated["RESULT.md"])
    labels = [put(name, text.encode()) for name, text in generated.items()]
    put("PUBLICATION-MANIFEST.json", json.dumps(dict(route=route, pdk=clean(pdk), records=records,
        generated_publication_files=labels), indent=1).encode())


def output_path(output, name):
    path = output / name
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--public", action="store_true", help="Prepare a shareable folder and verify remote commits")
    parser.add_argument("project", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--write-authored", metavar="RELATIVE_PATH", help="Write one authored source from stdin")
    parser.add_argument("--model")
    parser.add_argument("--model-version")
    parser.add_argument("--notes", type=Path)
    parser.add_argument("--previous", type=Path, help="Previous record for bench comparison")
    args = parser.parse_args()
    project = args.project.resolve()
    output = args.output or project.with_name(project.name + "-record")
    notes = args.notes or project.with_name(project.name + "-notes.md")
    try:
        if args.write_authored:
            write_authored(project, args.write_authored, sys.stdin.buffer.read(), args.model, args.model_version)
            return
        if args.public:
            check_disclosure(project, args.previous)
        if args.public and not notes.exists():
            check(project)
            with notes.open("x") as stream:
                stream.write("TODO Describe run windows, source changes, coverage gaps and limitations.\n")
            parser.error(f"Complete {notes} and repeat this command")
        if output.resolve().is_relative_to(project):
            raise ValueError("Choose an output outside the project")
        with tempfile.TemporaryDirectory(dir=output.parent) as temp:
            stage = Path(temp) / "record"
            build(project, stage, notes.read_text() if args.public or args.notes else "", args.previous,
                  public=args.public)
            if output.exists():
                raise ValueError("Output already exists")
            stage.rename(output)
    except (ValueError, OSError, KeyError, TypeError, EOFError) as exc:
        parser.error(str(exc))
    print(output)


if __name__ == "__main__":
    main()
