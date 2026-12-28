#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
from collections import Counter
from dataclasses import asdict
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import vibeic_temp as tempfile
import time


def _public_parser():
    parser = argparse.ArgumentParser(description="Run the Router-selected step table.")
    parser.add_argument("project", type=Path)
    parser.add_argument("--route", choices=("ic", "ip"))
    parser.add_argument("--delivery-target", choices=("rtl", "ip_soft", "ip_model", "ip_hardmacro", "shippable_gds", "foundry_handoff"))
    parser.add_argument("--entry-step")
    parser.add_argument("--exit-step")
    parser.add_argument("--rtl-input", choices=("structured", "original"), default="structured")
    parser.add_argument("--pdk", default="auto")
    parser.add_argument("--ic-name", default="UNNAMED_CHIP")
    parser.add_argument("--mode", choices=("auto", "docs", "prompt"), default="docs")
    parser.add_argument("--execution-mode", choices=("default",), default="default")
    parser.add_argument("--skip-phase2", action="store_true")
    parser.add_argument("--skip-phase3", action="store_true")
    parser.add_argument("--skip-phase1", action="store_true")
    parser.add_argument("--skip-analog", action="store_true")
    parser.add_argument("--skip-hardware", action="store_true")
    parser.add_argument("--no-dashboard", action="store_true")
    parser.add_argument("--force-rtl-regen", action="store_true")
    parser.add_argument("--top-name", default="chip_top")
    parser.add_argument("--container")
    parser.add_argument("--lint-error-categories",
                        help="Explicit source-required Verilator warning categories (comma-separated)")
    parser.add_argument("--from", dest="from_name")
    parser.add_argument("--to", dest="to_name")
    parser.add_argument("--with-known-fails", dest="known_fails", type=Path, help="JSON step registry for a diagnostic run")
    parser.add_argument("--ppa-level", type=int, choices=range(5))
    parser.add_argument("--native-samples", type=int, default=150)
    parser.add_argument("--ppa", action="store_true", help="Request native tool PPA search (Level3)")
    parser.add_argument("--spool", nargs=2, type=Path, metavar=("OUTPUT", "RESULTS"))
    return parser


PUBLIC_PARSER = _public_parser()


def phase_main(argv=None, *, scope="all"):
    """Parse the public interface shared by all phase entries."""
    args = PUBLIC_PARSER.parse_args(argv)
    if args.native_samples < 1:
        PUBLIC_PARSER.error("--native-samples must be positive")
    args.scope = scope
    args.public_arguments = []
    for action in PUBLIC_PARSER._actions:
        if action.dest in {"project", "help", "ppa_level", "ppa", "spool", "native_samples"}:
            continue
        value = getattr(args, action.dest)
        if isinstance(value, bool):
            if value:
                args.public_arguments.append(action.option_strings[0])
        elif value is not None:
            args.public_arguments.extend((action.option_strings[0], str(value)))
    import flow_engine
    try:
        return run_public(args)
    except flow_engine.ConcurrentRunRefused as exc:
        print(str(exc), file=sys.stderr)
        return 3
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 2


def phase1_main(argv=None):
    return phase_main(argv, scope="phase1")


def document_owner(project, route):
    """Extract design documents through the existing document owner."""
    import phase1_one_shot_runner as owner
    project = Path(project).resolve()
    forwarded = ["--pdk", route["pdk"]] if route.get("pdk") else []
    target = route.get("delivery_target")
    if target in {"gds", "shippable_gds", "foundry_handoff", "ip_hardmacro"}:
        forwarded.extend(("--route", "ip" if target == "ip_hardmacro" else "ic"))
    started = time.monotonic()
    code = owner._run_docs_mode(project, route.get("ic_name", "UNNAMED_CHIP"), forwarded)
    status = {0: "PASS", 1: "FAIL"}.get(code, "NOT_MEASURED")
    report = {"project": str(project), "phase": 1, "mode": "docs",
              "verdict": status, "duration_s": time.monotonic() - started,
              "delegated_to": "phase1_doc_one_shot_runner", "delegated_rc": code,
              "steps": [{"name": owner.D1_STEP_NAME, "status": status, "exit_code": code}],
              "expert_review": "PENDING"}
    output = project / "reports/orchestrator/phase1_one_shot.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2) + "\n")
    return code


def rtl_owner(project, route):
    """Run authoring and lint owners without re-entering the public runner."""
    from types import SimpleNamespace
    import design_one_shot_runner as owner
    project = Path(project).resolve()
    first, last = str(route["entry_step"]), str(route["verify_through"])
    contract = route.get("input_contract", "structured")
    owner._pl.select_rtl_input(project, contract, first, "1" if last == "1" else "2")
    args = SimpleNamespace(entry_step=first, exit_step=last)
    force = route.get("force_rtl_regen") is True
    if owner.retained_rtl_refusal(project, owner.retained_rtl_candidates(project)):
        return finish_frontend(project, [owner.step_rtl_gen(project, "unknown")], args, "unknown", [])
    top = route.get("top_name", "chip_top")
    if contract == "original":
        top = owner._phase1_declared_module_name(owner._gather_phase1_plain_spec_text(project).text) or top
    ic_class, evidence = owner.detect_ic_class(project)
    plan = []
    authoring = first in {"1", "D09", "rtl_authoring"}
    # The author answers an opposed reset first. Staging would choose the supplied RTL.
    held = (authoring and not owner.retained_rtl_candidates(project)
            and owner._opposed_supplied_rtl(project))
    if not held:
        plan.append(owner.step_reused_ip_consume(project, top))
    if authoring:
        plan.append(owner.step_rtl_gen(project, ic_class, force_regen=True) if force
                    else owner.step_rtl_gen(project, ic_class))
        if not held:
            plan.append(owner.step_reused_ip_consume(project, top))
        plan.append(owner.step_reset_clock_variant_aliases(project, top))
    if last not in {"1", "D09", "rtl_authoring"}:
        categories = route.get("lint_error_categories")
        if route.get("lint_error_obligations"):
            from task_nature_route import lint_error_obligations
            declared = [item["category"] for item in
                        lint_error_obligations(route["lint_error_obligations"])]
            if categories is not None and list(categories) != declared:
                raise ValueError("Conflicting native lint categories")
            categories = declared
        plan.append(native_lint(project, top, route.get("container"), categories or ()))
    return finish_frontend(project, [row for row in plan if row is not None], args, ic_class, evidence)


def owner_main(project, route, kind):
    return document_owner(project, route) if kind == "phase1" else rtl_owner(project, route)


def native_lint(project, top_name=None, container=None, lint_error_categories=()):
    """Run installed lint tools with the existing diagnostic and hygiene rules."""
    if (not isinstance(lint_error_categories, (tuple, list))
            or any(not isinstance(name, str) or name == "ALL" or not re.fullmatch(r"[A-Z][A-Z0-9_]*", name)
                   for name in lint_error_categories)):
        raise ValueError("Invalid native lint warning category")
    import design_one_shot_runner as owner
    from _rtl_include_hub import silicon_rtl_selection
    import verilator_lint_gate as lint
    from flow_engine_evidence import bound_files
    container = (container or os.environ.get("VIBEIC_EDA_CONTAINER")
                 or os.environ.get("EDA_CONTAINER", "")).strip()
    from _container_exec import no_container_route
    if container and no_container_route():
        container = ""
    project = Path(project).resolve()
    output = project / "reports/phase2/lint"
    output.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    files = list(silicon_rtl_selection(owner._pl.rtl_dir(project)))
    metrics, outputs, runs = {}, [], []
    measured_inputs = None
    status, detail, code = "NOT_MEASURED", "No RTL input for native lint.", None
    top = None
    if files:
        detail = "Native lint cannot resolve the selected RTL top."
        from flow_config import resolve_rtl_inputs, parameter_args
        try:
            # The top is resolved by the same runtime that lints the files.
            files, top, parameters = (resolve_rtl_inputs(project, container)
                                      if container else resolve_rtl_inputs(project))
        except FileNotFoundError as exc:
            detail = str(exc)
    if files and top:
        support_root = owner._pl.rtl_dir(project)
        descendants = list(support_root.rglob("*"))
        support = [p for p in descendants
                   if p.is_file() and p.suffix.lower() in (".v", ".sv", ".vh", ".svh", ".h")]
        support_links = [p for p in descendants if p.is_symlink()]
        commands = [
            ("verilator", lambda path: ["verilator", "--lint-only", "--timing", "--Wall", "-Wno-fatal",
                           *["-Werror-" + name for name in lint_error_categories],
                           "--top-module", top,
                           *parameter_args(parameters, "verilator"),
                           *["-I" + path(p, directory=True) for p in sorted({p.parent for p in support})],
                           *map(path, files)], output / "native-verilator.log"),
            ("rtl_hygiene", lambda path: [sys.executable, path(Path(__file__).with_name("rtl_hygiene_lint.py")),
                             *map(path, files), "--top", top, "--severity", "ERROR",
                             "--json", path(output / "rtl_hygiene.json")], output / "native-hygiene.log"),
            ("rom_init", lambda path: [sys.executable, path(Path(__file__).with_name("rom_init_lint.py")),
                          *map(path, files), "--json", path(output / "rom_init_lint.json")],
                         output / "native-rom-init.log"),
        ]
        measured_paths = [*files, *support, *(p for p in support_links if p.is_file())]
        try:
            measured_inputs = bound_files(project, measured_paths)
        except (OSError, ValueError):
            measured_inputs = None
        if container:
            from _designs_root import (container_mounts, translate, container_host_spelling,
                                       relative_support_path)
            mounts = container_mounts(container)

            def runtime_path(path, *, directory=False):
                mapped = translate(path, mounts=mounts, directory=directory)
                if not mapped.ok:
                    raise FileNotFoundError(mapped.detail)
                return mapped.path

        for name, build_command, log in commands:
            command = build_command(lambda path, **_: str(path))
            # A structured result from an older tool invocation is not output
            # of this one, even when the child fails to create a replacement.
            if name != "verilator":
                Path(command[-1]).unlink(missing_ok=True)
            if not container and shutil.which(command[0]) is None:
                runs.append({"name": name, "ran": False, "exit_code": None,
                             "status": "NOT_MEASURED", "tool_seconds": 0.0})
                continue
            beginning = time.monotonic()
            try:
                if container:
                    from _container_exec import docker_exec_argv
                    # Relative includes and Python imports also read beyond
                    # argv. Check their directory mounts and every support file.
                    for path in dict.fromkeys([*support, *support_links]):
                        if path.is_symlink():
                            link = relative_support_path(path, container, mounts=mounts,
                                                         support_root=support_root)
                            if not link.ok:
                                raise FileNotFoundError(link.detail)
                        else:
                            runtime_path(path)
                    for directory in {path.parent for path in support}:
                        runtime_path(directory, directory=True)
                    command = build_command(runtime_path)
                    if command[0] == sys.executable:
                        runtime_path(Path(__file__).resolve().parent, directory=True)
                        command[0] = "python3"
                    command = docker_exec_argv(container, *command,
                        opts=("-u", f"{os.getuid()}:{os.getgid()}", "-w", runtime_path(project)))
                result = subprocess.run(command, cwd=project, capture_output=True, text=True, check=False)
            except OSError as exc:
                if not container:
                    raise
                log.write_text(str(exc))
                outputs.append(str(log))
                runs.append({"name": name, "ran": False, "exit_code": None,
                             "status": "NOT_MEASURED", "tool_seconds": 0.0})
                continue
            text = result.stdout + result.stderr
            log.write_text(text)
            outputs.append(str(log))
            if container and result.returncode and text.startswith((
                    "Error response from daemon:", "OCI runtime exec failed:")):
                runs.append({"name": name, "ran": False, "exit_code": None,
                             "status": "NOT_MEASURED", "tool_seconds": 0.0})
                continue
            runs.append({"name": name, "ran": True, "exit_code": result.returncode,
                         "status": "PASS" if result.returncode == 0 else "FAIL",
                         "tool_seconds": time.monotonic() - beginning if name == "verilator" else 0.0,
                         "program_seconds": time.monotonic() - beginning if name != "verilator" else 0.0})
            if name == "verilator":
                code = result.returncode
                parsed = lint.parse_transcript(text, calibrate=False)
                diagnostics = parsed["diagnostics"]
                if lint_error_categories and any(
                        row["severity"] == "ERROR" and not row.get("file")
                        and row["message"].startswith("Unknown warning specified:")
                        for row in diagnostics):
                    runs[-1]["status"] = "NOT_MEASURED"
                    continue
                if container:
                    for row in diagnostics:
                        if row["file"] and Path(row["file"]).is_absolute():
                            # Never interpret a container-only location as a
                            # similarly spelled host file when attributing warnings.
                            row["file"] = container_host_spelling(row["file"], mounts=mounts).path
                metrics.update({
                    "design__lint_error__count": parsed["exiting_errors"] if parsed["exiting_errors"] is not None
                        else sum(item["severity"] == "ERROR" for item in diagnostics),
                    "design__lint_warning__count": sum(item["severity"] == "WARNING" for item in diagnostics),
                    "design__inferred_latch__count": sum(item["code"] == "LATCH" for item in diagnostics),
                    "design__lint_timing_construct__count": sum(item["code"] == "NEEDTIMINGOPT" for item in diagnostics),
                    "blocking_lint_diagnostics": len(lint.blocking(diagnostics, map(str, support))),
                })
            else:
                findings_path = output / ("rtl_hygiene.json" if name == "rtl_hygiene" else "rom_init_lint.json")
                if findings_path.is_file():
                    outputs.append(str(findings_path))
                    findings = json.loads(findings_path.read_text())
                    if name == "rtl_hygiene":
                        metrics["blocking_hygiene_findings"] = sum(
                            item.get("block_eligible", True) and item["severity"] in ("ERROR", "WARN")
                            for item in findings)
                        if metrics["blocking_hygiene_findings"]:
                            runs[-1]["status"] = "FAIL"
                else:
                    runs[-1]["status"] = "NOT_MEASURED"
        status = ("FAIL" if any(item["status"] == "FAIL" for item in runs) else
                  "NOT_MEASURED" if any(item["status"] == "NOT_MEASURED" for item in runs) else "PASS")
        detail = "Installed Verilator, existing hygiene rules and ROM initialization checker."
        if lint_error_categories:
            detail += " Requested native warning errors: " + ", ".join(lint_error_categories) + "."
        if container:
            detail += f" Selected container: {container}."
    report_path = output / "native_lint.json"
    try:
        if measured_inputs != bound_files(project, measured_paths if files and top else []):
            measured_inputs = None
        artifacts = bound_files(project, outputs)
    except (OSError, ValueError):
        measured_inputs, artifacts = None, None
    report = {"status": status, "metrics": metrics, "tools": runs,
              "detail": detail, "top": top, "files": list(map(str, files)),
              "measured_inputs": measured_inputs, "artifacts": artifacts}
    raw = (json.dumps(report, indent=2) + "\n").encode()
    report_path.write_bytes(raw)
    return owner.StepResult("rtl_validate", status, time.monotonic() - started, detail,
        [*outputs, str(report_path)], extras={"exit_code": code, "native_lint": str(report_path),
            "native_lint_sha256": hashlib.sha256(raw).hexdigest(),
            "metrics": metrics, "tool_seconds": sum(item["tool_seconds"] for item in runs),
            "native_steps": runs, "input_contract": owner._pl.rtl_input(project)},
        reason_class="input_absent" if not files else "inconclusive" if status == "NOT_MEASURED" else "")


def finish_frontend(project, plan, args, ic_class, evidence):
    statuses = {row.status for row in plan}
    status = ("FAIL" if "FAIL" in statuses else "NOT_MEASURED" if "NOT_MEASURED" in statuses
              else "PASS_WITH_WAIVERS" if "PASS_WITH_WAIVERS" in statuses else "PASS")
    summary = {"project": str(project), "ic_class": ic_class,
               "ic_class_evidence": evidence, "steps": [asdict(row) for row in plan],
               "verdict": status, "expert_review": "PENDING",
               "declared_window": {"entry_step": args.entry_step, "exit_step": args.exit_step}}
    path = Path(project) / "reports/orchestrator/phase2_one_shot.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(summary, indent=2) + "\n")
    print(f"Owner tools {status}: {path}", flush=True)
    return 0 if status in ("PASS", "PASS_WITH_WAIVERS") else 1 if status == "FAIL" else 2


def _publish_owner_outputs(directory: Path, sources: list[Path]) -> dict[Path, Path]:
    sources = [source for source in dict.fromkeys(sources) if source.is_file()]
    destinations = {source: directory / source.name for source in sources}
    names = Counter(source.name for source in sources)
    private = [source for source, target in destinations.items()
               if target.name == "result.json" or names[source.name] > 1
               or target.is_dir() or target.is_symlink()
               or (target.exists() and target.stat().st_nlink > 1)
               or (target.exists() and not target.samefile(source)
                   and any(target.samefile(other) for other in sources))]
    if private:
        flat_names = {source.name for source in sources if source not in private}
        generation = 1
        while True:
            publication = directory / f"owner-outputs-{generation}"
            generation += 1
            if publication.name in flat_names:
                continue
            try:
                publication.mkdir(exist_ok=False)
                break
            except FileExistsError:
                continue
        canonical = {source: source.parent.resolve() / source.name for source in private}
        common = Path(os.path.commonpath([path.parent for path in canonical.values()]))
        for index, source in enumerate(private):
            destinations[source] = publication / f"{index:04d}" / canonical[source].relative_to(common)
    for source, destination in destinations.items():
        destination.parent.mkdir(parents=True, exist_ok=True)
        if not destination.exists() or not destination.samefile(source):
            shutil.copyfile(source, destination)
    return destinations


class OwnerSession:
    """One selected owner invocation shared by all its native result readers."""

    def __init__(self, project, route, force=False, table=None):
        self.project, self.route = Path(project).resolve(), route
        self.table = table
        self.force = force
        self.executed = False
        self.phase1_executed = False
        self.log = None
        self.reused_rtl = []
        self.reused_authoring = {}
        self.reused_authoring_path = None

    def table_steps(self):
        if self.table is None:
            self.table = json.loads((Path(__file__).parents[1] / "flow/steps.json").read_text())
        return self.table["steps"]

    def bounded_owner_rows(self):
        rows = self.table_steps()
        def addresses(row):
            legacy = row.get("legacy_id", {})
            return {row.get("name"), legacy.get("registry"), *legacy.get("native", [])}
        closed = set(self.route.get("verify_closed_steps", []))
        if closed:
            selected = [row for row in rows if closed.intersection(addresses(row))]
        else:
            first = next(i for i, row in enumerate(rows) if str(self.route["entry_step"]) in addresses(row))
            last = next(i for i, row in enumerate(rows) if str(self.route["verify_through"]) in addresses(row))
            selected = rows[first:last + 1]
        return [row for row in selected if row["tool"].get("function") == "step_rtl_gen"
                or "Verilator.Lint" in row["tool"].get("steps", [])]

    def _command(self, kind, route=None):
        code = ("import json,sys; from pathlib import Path; "
                "sys.path.insert(0, sys.argv[1]); "
                "from flow_engine_frontend import owner_main; "
                "raise SystemExit(owner_main(Path(sys.argv[2]), json.loads(sys.argv[3]), sys.argv[4]))")
        return [sys.executable, "-c", code, str(Path(__file__).parent),
                str(self.project), json.dumps(route or self.route), kind]

    def retain_authoring_report(self, path):
        history = path.parent / "rtl_authoring_history"
        previous = sorted(history.glob("*.json"))
        if path.is_file():
            report = json.loads(path.read_text())
            if any(row["name"] == "rtl_gen" and row["status"] != "NOT_APPLICABLE"
                   for row in report.get("steps", [])):
                raw = path.read_bytes()
                if previous and previous[-1].read_bytes() == raw:
                    return previous[-1]
                history.mkdir(exist_ok=True)
                generation = max((int(saved.stem) for saved in previous if saved.stem.isdecimal()), default=0) + 1
                while True:
                    saved = history / f"{generation:06d}.json"
                    generation += 1
                    try:
                        with saved.open("xb") as destination:
                            destination.write(raw)
                        return saved
                    except FileExistsError:
                        continue
        return previous[-1] if previous else None

    def result(self, directory, kind, *, rerun=False):
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="owner-outputs-") as staging:
            return self._result(directory, kind, Path(staging), rerun=rerun)

    def _result(self, directory, kind, staging, *, rerun=False):
        rerun = rerun or self.force
        name = "phase1_one_shot.json" if kind == "phase1" else "phase2_one_shot.json"
        path = self.project / "reports/orchestrator" / name
        bounded = self.route["delivery_target"] == "rtl"
        if bounded and kind == "phase1":
            source = staging / "router_selection.json"
            source.write_text(json.dumps(self.route, indent=2) + "\n")
            retained = _publish_owner_outputs(directory, [source])
            return {"ran": True, "exit_code": 0, "metrics": {}, "reports": list(map(str, retained.values())),
                    "tool_seconds": 0.0, "native_steps": [{"name": "router_selection", "ran": True,
                        "exit_code": 0, "status": "PASS", "reused": True,
                        "source": "task_nature_route.route_decision_receipt supplied output"}],
                    "detail": "C7 reuse of the unchanged Router selection for bounded requirements; no physical document extraction."}
        if kind != "phase1":
            from design_one_shot_runner import retained_rtl_candidates, retained_rtl_refusal
            refusal = retained_rtl_refusal(self.project, retained_rtl_candidates(self.project))
            if refusal:
                reason, detail = refusal
                return {"ran": True, "metrics": {"rtl_gen": "NOT_MEASURED"}, "detail": detail,
                        "native_steps": [{"name": "rtl_output", "ran": False, "exit_code": None,
                                          "status": "NOT_MEASURED", "detail": detail,
                                          "refusal": reason, "output_files": []}]}
        if kind != "phase1" and not self.executed:
            from _rtl_include_hub import silicon_rtl_selection
            self.reused_rtl = list(silicon_rtl_selection(self.project / "phase2/stage1/rtl"))
            self.reused_authoring_path = self.retain_authoring_report(path)
            if self.reused_rtl and self.reused_authoring_path:
                self.reused_authoring = json.loads(self.reused_authoring_path.read_text())
        command = None
        if kind == "phase1" and not self.phase1_executed and (rerun or not path.is_file()):
            command = self._command("phase1")
            self.phase1_executed = True
        elif kind != "phase1" and not self.executed and (bounded or rerun or not path.is_file()):
            if bounded:
                owner_rows = self.bounded_owner_rows()
                if self.reused_rtl:
                    owner_rows = [row for row in owner_rows if row["tool"].get("function") != "step_rtl_gen"]
                first = owner_rows[0]["legacy_id"]["native"][0] if owner_rows else None
                last = owner_rows[-1]["legacy_id"]["native"][0] if owner_rows else None
            else:
                author = next(row for row in self.table_steps() if row["tool"].get("function") == "step_rtl_gen")
                first = last = None if self.reused_rtl else author["legacy_id"]["native"][0]
            command = self._command("rtl", {**self.route, "entry_step": first, "verify_through": last}) if first is not None else None
            self.executed = True
        log_source = self.log
        if command is not None:
            path.unlink(missing_ok=True)
            if kind != "phase1":
                (self.project / "reports/phase2/lint/native_lint.json").unlink(missing_ok=True)
            log_source = staging / "owner.log"
            with tempfile.TemporaryFile() as log:
                subprocess.run(command, stdout=log, stderr=subprocess.STDOUT,
                    cwd=directory, check=False)
                log.seek(0)
                with log_source.open("wb") as destination:
                    shutil.copyfileobj(log, destination)
        report = json.loads(path.read_text()) if path.is_file() else {}
        rows = report.get("steps", [])
        if kind == "phase1":
            own = rows
        elif kind in ("rtl", "rtl_gen"):
            author_rows = self.reused_authoring.get("steps", []) if self.reused_rtl else rows
            own = [row for row in author_rows if row["name"] == "rtl_gen"]
        elif kind == "rtl_validate":
            own = [row for row in rows if row["name"] in ("rtl_validate", "rtl_lint_tool", "determinism_gates")]
        else:
            own = [row for row in rows if row["name"] == kind]
        lint_path = self.project / "reports/phase2/lint/native_lint.json"
        expected_report = next((row.get("extras", {}).get("native_lint_sha256")
                                for row in own if row.get("name") == "rtl_validate"), None)
        measured = {}
        if kind == "rtl_validate" and lint_path.is_file():
            try:
                raw = lint_path.read_bytes()
                if not expected_report or hashlib.sha256(raw).hexdigest() == expected_report:
                    measured = json.loads(raw)
            except (OSError, ValueError):
                pass
        metrics = {key: value for row in own for key, value in row.get("extras", {}).get("metrics", {}).items()}
        metrics.update(measured.get("metrics", {}))
        tools = measured.get("tools", [])
        native = [{"name": row["name"], "ran": row["status"] in ("PASS", "FAIL"),
                   "exit_code": row.get("extras", {}).get("exit_code"), "status": row["status"]}
                  for row in own if row["status"] != "NOT_APPLICABLE"]
        authoring = kind in ("rtl", "rtl_gen")
        author_sources = []
        handoff = None
        handoff_detail = ""
        if authoring:
            from _rtl_include_hub import silicon_rtl_selection
            produced = list(silicon_rtl_selection(self.project / "phase2/stage1/rtl"))
            if not produced:
                handoff = next((row for row in own if row.get("extras", {}).get("fallback_skill")), None)
                if handoff:
                    extras = handoff["extras"]
                    handoff_detail = handoff.get("detail") or (
                        f"Invoke `{extras['fallback_skill']}` to produce RTL in phase2/stage1/rtl.")
                    author_sources.extend(Path(item) for item in [extras.get("fallback_skill_path"),
                        *extras.get("knowledge_paths", [])] if item)
            source = {"author": {"kind": "UNKNOWN_RETAINED" if self.reused_rtl else "UNKNOWN"}}
            backup = self.project / "phase2/stage1/ai_backup_author.json"
            generator = next((row.get("extras", {}).get("deterministic_generator") for row in own
                              if row["status"] == "PASS" and row.get("extras", {}).get("deterministic_generator")), None)
            if generator and not self.reused_rtl:
                source = {"author": {"kind": "PROGRAM", "program": generator}, "record": str(path)}
            if backup.is_file():
                author_sources.append(backup)
                try:
                    recorded_author = json.loads(backup.read_text()).get("author")
                except (OSError, ValueError, AttributeError):
                    recorded_author = None
                if (not generator or self.reused_rtl) and isinstance(recorded_author, dict) and recorded_author.get("kind"):
                    source = {"author": recorded_author, "record": str(backup)}
            judgement = self.project / "reports/audit/ai_judgements/1.json"
            if judgement.is_file():
                author_sources.append(judgement)
            from design_one_shot_runner import ORIGINAL_PUBLIC_TOP_NOT_UNIQUE
            refused = (not produced and handoff and handoff["status"] == "NOT_MEASURED"
                       and handoff["extras"].get("refusal") == ORIGINAL_PUBLIC_TOP_NOT_UNIQUE)
            output_status = "PASS" if produced else "NOT_MEASURED" if refused else "FAIL"
            native = [{"name": "rtl_output", "ran": not refused,
                           "exit_code": None if refused else 0 if produced else 1,
                           "status": output_status,
                           "detail": ("C7 reused existing canonical RTL; its authoring owner was not rerun."
                                      if self.reused_rtl else "Owner produced RTL.") if produced else
                               "The owner produced no RTL." + (
                                   " " + handoff["detail"] if handoff and handoff.get("detail") else ""),
                           "source": source, "output_files": list(map(str, produced)),
                           **({"reused": True} if self.reused_rtl else {})}]
        metrics.update({row["name"]: row["status"] for row in own})
        if authoring:
            metrics["rtl_gen"] = output_status
            if output_status == "PASS" and (
                    (self.reused_rtl and self.route.get("force_rtl_regen") is True)
                    or any(row.get("extras", {}).get("force_rtl_regen_overridden") is True for row in own)):
                metrics["force_rtl_regen_overridden"] = True
                native[0]["force_rtl_regen_overridden"] = True
                native[0]["detail"] += " --force-rtl-regen overridden by existing RTL."
        sources = [path, *author_sources, *([lint_path] if measured else [])]
        if authoring and self.reused_rtl:
            sources.extend(self.reused_rtl)
            if self.reused_authoring_path:
                source = staging / "reused_authoring.json"
                shutil.copyfile(self.reused_authoring_path, source)
                sources.append(source)
        for row in own:
            for output in row.get("output_files", []):
                source = Path(output)
                sources.append(source if source.is_absolute() else self.project / source)
        if log_source:
            sources.append(log_source)
        retained = _publish_owner_outputs(directory, sources)
        if log_source in retained:
            self.log = retained[log_source]
        binding = {}
        if kind == "rtl_validate" and (expected_report or lint_path.is_file()):
            inputs, artifacts = measured.get("measured_inputs"), measured.get("artifacts")
            if (expected_report and isinstance(inputs, dict) and inputs
                    and isinstance(artifacts, dict) and artifacts):
                artifacts = {**artifacts, lint_path.relative_to(self.project).as_posix(): expected_report}
                copied = {source.relative_to(self.project).as_posix(): target
                          for source, target in retained.items() if source.is_relative_to(self.project)}
                if all(key in copied for key in artifacts):
                    binding = {"measured_inputs": inputs, "measured_reports": {
                        copied[key].relative_to(self.project).as_posix(): digest
                        for key, digest in artifacts.items()}}
            if not binding:
                # An incomplete native lint result must never gain a binding
                # by having the engine hash whichever files happen to exist.
                binding = {"measured_reports": {"missing native lint evidence": None}}
        return {"ran": bool(own) or authoring, "exit_code": None, "metrics": metrics,
                **binding,
                "reports": list(map(str, retained.values())), "tool_seconds": sum(item["tool_seconds"] for item in tools),
                "native_steps": [*native, *tools],
                "detail": handoff_detail or ("C7 reused canonical RTL without rerunning its author; rtl_output names its source or UNKNOWN_RETAINED, and native lint uses the current RTL."
                           if self.reused_rtl else "Existing owner report; native verdicts remain in its steps.")}


def run_owner(project, route, directory, kind, *, rerun=False):
    return OwnerSession(project, route).result(directory, kind, rerun=rerun)


def native_diagnostics(process, argv, project, require_phase2=True, *, parser, argv_start=0):
    """Collect a native verdict using the invoked entry's parser and argument slice."""
    from flow_engine_evidence import acceptance_status, diagnostic_path, diagnostic_report

    try:
        options = parser.parse_args(argv[argv_start:])
    except (Exception, SystemExit):
        return {"status": "NOT_MEASURED", "reason_class": "NOT_MEASURED",
                "reason": "Could not parse the invoked runner arguments.",
                "argv": argv, "rc": process.rc}
    if options.known_fails is not None or diagnostic_path(project):
        return {"status": "NOT_MEASURED", "reason_class": "NOT_MEASURED",
                "reason": "No diagnostic engine report was supplied.",
                "argv": argv, "rc": process.rc}
    engine_path = Path(project) / "reports/flow_engine.json"
    if engine_path.is_file():
        try:
            engine = json.loads(engine_path.read_text())
        except (OSError, ValueError):
            engine = {}
        rows = engine.get("steps") if isinstance(engine, dict) else None
        if not isinstance(rows, list) or not rows:
            return {"status": "NOT_MEASURED", "reason_class": "NOT_MEASURED",
                "reason": "The native engine reported no tool results.",
                    "argv": argv, "rc": process.rc}
        diagnostic = diagnostic_report(engine)
        statuses = ([acceptance_status(row, diagnostic=True) for row in rows if isinstance(row, dict)]
                    if diagnostic else [row.get("status") for row in rows if isinstance(row, dict)])
        verdict = ("FAIL" if "FAIL" in statuses else "PASS"
                   if statuses and all(status == "PASS" for status in statuses) else "NOT_MEASURED")
        return {"status": "REPORTS_AVAILABLE", "fresh_reports": ["flow_engine.json"],
                "argv": argv, "rc": process.rc, "native_verdict": verdict}
    name = "phase2_one_shot.json" if require_phase2 else "phase1_one_shot.json"
    path = Path(project) / "reports/orchestrator" / name
    if not path.is_file():
        return {"status": "NOT_MEASURED", "reason_class": "NOT_MEASURED",
                "reason": "The native owner produced no report.",
                "argv": argv, "rc": process.rc}
    try:
        report = json.loads(path.read_text())
    except (OSError, ValueError):
        report = {}
    rows = report.get("steps") if isinstance(report, dict) else None
    if not isinstance(rows, list) or not rows:
        return {"status": "NOT_MEASURED", "reason_class": "NOT_MEASURED",
                "reason": "The native owner reported no tool results.",
                "argv": argv, "rc": process.rc}
    return {"status": "REPORTS_AVAILABLE", "fresh_reports": [name],
            "argv": argv, "rc": process.rc, "native_verdict": report.get("verdict", "NOT_MEASURED")}


def run_public(args):
    """Forward the public entry's selected Router window to the native engine."""
    import flow_engine
    from flow_engine_evidence import diagnostic_path
    from flow_ppa_variants import selected_level

    if diagnostic_path(args.project):
        raise ValueError("Start from the design project, outside the diagnostic run directory.")
    project = args.project.resolve()
    requested = getattr(args, "ppa_level", None)
    if requested is None and getattr(args, "ppa", False):
        requested = 3
    level, level_source = selected_level(project, requested)
    if args.entry_step is not None or args.exit_step is not None:
        if args.entry_step is None or args.exit_step is None:
            raise ValueError("The native entry requires both Router window bounds.")
        route = {"entry_step": args.entry_step, "verify_through": args.exit_step,
                 "input_contract": args.rtl_input,
                 "delivery_target": args.delivery_target or
                    ("ip_hardmacro" if args.route == "ip" else "shippable_gds")}
        if args.rtl_input == "original" and "verify_closed_steps" not in route:
            import route_decision
            dag = route_decision.canonical_dag(input_contract="original")
            joined = route_decision.dependency_closed_join(
                (str(args.entry_step), str(args.exit_step)), dag=dag)
            route["verify_closed_steps"] = joined["closed_steps"]
    else:
        import task_nature_route as router
        text = flow_engine.design_text(project)
        proposal = router.route_task(text)
        target = args.delivery_target
        if target is None and args.route:
            target = "ip_hardmacro" if args.route == "ip" else "shippable_gds"
        if target is None:
            requirements = router.prompt_delivery_requirements(text)
            resolved = router.resolve_prompt_delivery_target(requirements, None)
            if not resolved["ok"]:
                raise ValueError(resolved["reason"])
            target = resolved["target"]
        route = router.route_decision_receipt(
            text, nature=proposal["entry_nature"], delivery_target=target)
    categories = getattr(args, "lint_error_categories", None)
    if categories is not None:
        names = categories.split(",")
        if len(set(names)) != len(names) or any(name == "ALL" or not re.fullmatch(r"[A-Z][A-Z0-9_]*", name)
                                              for name in names):
            raise ValueError("Invalid native lint warning category")
        route["lint_error_categories"] = names
    if getattr(args, "force_rtl_regen", False):
        route = {**route, "force_rtl_regen": True}
    if getattr(args, "pdk", "auto") != "auto":
        route = {**route, "pdk": args.pdk}
    for name, default in (("ic_name", "UNNAMED_CHIP"), ("top_name", "chip_top")):
        if getattr(args, name, default) != default:
            route[name] = getattr(args, name)
    container = getattr(args, "container", None) or os.environ.get("VIBEIC_EDA_CONTAINER", "")
    if container.strip():
        route["container"] = container.strip()
    engine_options = {"pdk": args.pdk} if getattr(args, "pdk", "auto") != "auto" else {}
    scope = getattr(args, "scope", "all")
    complete = scope == "all" and not any(getattr(args, flag, False) for flag in (
        "skip_phase1", "skip_phase2", "skip_phase3", "entry_step", "exit_step", "from_name", "to_name"))
    physical = route["delivery_target"] in {"ip_hardmacro", "gds", "shippable_gds", "foundry_handoff"}
    if physical and getattr(args, "route", None):
        from task_nature_route import delivery_route_for_target
        if args.route != delivery_route_for_target(route["delivery_target"]):
            raise ValueError(f"--route {args.route} conflicts with --delivery-target {route['delivery_target']}")
    registry = getattr(args, "known_fails", None)
    if registry:
        if not complete or level:
            raise ValueError("--with-known-fails requires a complete run at PPA level 0.")
        engine_options["known_fails"] = flow_engine.read_known_fails(registry)
    if complete and physical and level:
        from flow_explore import explore_public
        return explore_public(project, level=level, level_source=level_source,
                              flow_args=getattr(args, "public_arguments", ()),
                              spool=getattr(args, "spool", None),
                              native_samples=getattr(args, "native_samples", 150))

    def finish(summary):
        summary.update(ppa_level=level, ppa_level_source=level_source)
        if registry:
            output = Path(summary["diagnostic_project"]) / "reports/flow_engine.json"
            flow_engine.write_json(output, summary)
        else:
            output = project / "reports/flow_engine.json"
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(json.dumps(summary, indent=2, default=str) + "\n")
        return 1 if summary.get("fail") else 2 if summary.get("not_measured") or registry else 0

    if (scope == "all" and not any(getattr(args, flag, False)
            for flag in ("skip_phase1", "skip_phase2", "skip_phase3"))):
        options = {"route": route, **engine_options}
        for name in ("from_name", "to_name"):
            if getattr(args, name, None):
                options[name] = getattr(args, name)
        summary = flow_engine.run(project, **options)
        return finish(summary)
    table = flow_engine.read_json(flow_engine.TABLE)
    selected = flow_engine.select_steps(table, route,
        flow_engine.design_features(project, route, table), None, None)
    positions = {row["name"]: i for i, row in enumerate(table["steps"])}
    lower, upper = 0, len(table["steps"]) - 1
    scope = getattr(args, "scope", "all")
    if scope == "phase1":
        upper = positions["requirements_and_delivery_route"]
    if scope in {"phase2", "phase23"} or getattr(args, "skip_phase1", False):
        lower = positions["rtl_authoring"]
    if scope == "phase2" or getattr(args, "skip_phase3", False):
        upper = positions["netlist_handoff"]
    if scope == "phase3" or getattr(args, "skip_phase2", False):
        lower = positions["die_floorplan_and_macros"]
    requested = [row for row in selected if lower <= positions[row["name"]] <= upper]
    if not requested:
        raise ValueError("The selected phase does not intersect the Router window")
    first = getattr(args, "from_name", None) or (requested[0]["name"] if lower else None)
    last = getattr(args, "to_name", None) or (requested[-1]["name"] if upper < len(table["steps"]) - 1 else None)
    options = {"route": route, **engine_options}
    if first:
        options["from_name"] = first
    if last:
        options["to_name"] = last
    summary = flow_engine.run(project, **options)

    return finish(summary)


if __name__ == "__main__":
    sys.exit(phase1_main())
