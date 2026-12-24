import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import patch

import flow_engine_frontend as frontend
import pytest


@pytest.fixture(autouse=True)
def keep_frontend_unit_tests_out_of_real_exploration(monkeypatch):
    import flow_explore

    def unexpected(*args, **kwargs):
        raise AssertionError("Frontend unit tests must select Level 0 or mock PPA execution")

    monkeypatch.setattr(flow_explore, "explore_public", unexpected)


def test_document_owner_calls_extractor_without_submission_admission(tmp_path):
    import phase1_one_shot_runner as owner
    with patch.object(owner, "_run_docs_mode", return_value=0) as extract:
        assert frontend.document_owner(tmp_path, {"pdk": "sky130A"}) == 0
    extract.assert_called_once_with(tmp_path.resolve(), "UNNAMED_CHIP", ["--pdk", "sky130A"])
    report = json.loads((tmp_path / "reports/orchestrator/phase1_one_shot.json").read_text())
    assert report["expert_review"] == "PENDING"


def test_native_benchmark_argv_preserves_router_window_without_old_manifest(tmp_path, monkeypatch):
    import benchmark_dispatch as dispatcher
    command = dispatcher._solver_argv(Path("vibe_ic_one_shot_runner.py"), tmp_path,
                                      "1", "2", "ip", "original", "rtl")
    for flag, value in (("--entry-step", "1"), ("--exit-step", "2"),
                        ("--rtl-input", "original")):
        assert command[command.index(flag) + 1] == value
    assert not (tmp_path / "input/flow109-manifest.json").exists()


def test_public_native_entry_forwards_the_selected_bounded_window(tmp_path, monkeypatch):
    observed = []
    engine = SimpleNamespace(run=lambda project, **kwargs:
                             observed.append((project, kwargs)) or {"fail": 0, "not_measured": 0})
    args = SimpleNamespace(project=tmp_path, entry_step="1", exit_step="2",
                           rtl_input="original", delivery_target="rtl", route="ip")
    monkeypatch.setitem(sys.modules, "flow_engine", engine)
    assert frontend.run_public(args) == 0
    assert observed == [(tmp_path.resolve(), {"route": {
        "entry_step": "1", "verify_through": "2", "input_contract": "original",
        "delivery_target": "rtl", "verify_closed_steps": ["1", "2"]}})]


def test_rtl_owner_reaches_generator_without_parse_track(tmp_path, monkeypatch):
    import design_one_shot_runner as owner

    class GeneratorReached(Exception):
        pass

    def generate(*args, **kwargs):
        raise GeneratorReached

    monkeypatch.setattr(owner._pl, "select_rtl_input", lambda *args: None)
    monkeypatch.setattr(owner, "step_reused_ip_consume", lambda *args: None)
    monkeypatch.setattr(owner, "detect_ic_class", lambda *args: ("generic", {}))
    monkeypatch.setattr(owner, "step_rtl_gen", generate)
    with pytest.raises(GeneratorReached):
        frontend.rtl_owner(tmp_path, {"entry_step": "1", "verify_through": "2"})


def test_native_lint_without_rtl_does_not_resolve_an_image(tmp_path):
    import librelane_contract
    with patch.object(librelane_contract, "resolve_image", side_effect=AssertionError("image lookup reached")):
        row = frontend.native_lint(tmp_path)
    assert row.status == "NOT_MEASURED"
    assert row.extras["metrics"] == {}
    assert row.extras["native_steps"] == []


def test_owner_session_runs_one_window_for_all_result_readers(tmp_path, monkeypatch):
    report = tmp_path / "reports/orchestrator/phase2_one_shot.json"
    report.parent.mkdir(parents=True)
    measured = {"steps": [
        {"name": "rtl_gen", "status": "PASS", "extras": {}},
        {"name": "rtl_validate", "status": "PASS", "extras": {}},
    ]}
    def publish(*args, **kwargs):
        report.write_text(json.dumps(measured))
        rtl = tmp_path / "phase2/stage1/rtl"
        rtl.mkdir(parents=True)
        (rtl / "unit.v").write_text("module unit; endmodule\n")
        return SimpleNamespace(returncode=0)
    selected = {"entry_step": "1", "verify_through": "2", "input_contract": "original",
                "delivery_target": "rtl"}
    with patch.object(frontend.subprocess, "run", side_effect=publish) as execute:
        session = frontend.OwnerSession(tmp_path, selected)
        authored = session.result(tmp_path / "steps/author", "rtl_gen")
        checked = session.result(tmp_path / "steps/lint", "rtl_validate")
    execute.assert_called_once()
    assert authored["metrics"]["rtl_gen"] == "PASS"
    assert checked["metrics"]["rtl_validate"] == "PASS"
    assert json.loads((tmp_path / "steps/author/phase2_one_shot.json").read_text()) == measured
    assert json.loads((tmp_path / "steps/lint/phase2_one_shot.json").read_text()) == measured


def _owner_output_fixture(project, names, reverse=False, aliased=False):
    rtl = project / "phase2/stage1/rtl/unit.v"
    rtl.parent.mkdir(parents=True)
    rtl.write_text("module unit; endmodule\n")
    outputs = [project / name for name in names]
    for index, source in enumerate(outputs):
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text(json.dumps({"declared_value": index}) + "\n")
    listed = [*reversed(outputs)] if reverse else outputs
    if aliased:
        alias = project.parent / (project.name + "-alias")
        alias.symlink_to(project, target_is_directory=True)
        listed = [alias / source.relative_to(project) for source in listed]
    report = project / "reports/orchestrator/phase2_one_shot.json"
    report.parent.mkdir(parents=True)
    report.write_text(json.dumps({"steps": [{"name": "rtl_gen", "status": "PASS",
        "output_files": [str(source.relative_to(project)) if source.is_relative_to(project)
                         else str(source) for source in [rtl, *listed]]}]}))
    session = frontend.OwnerSession(project, {"delivery_target": "ip_hardmacro"})
    session.executed = True
    return session, project / "steps/author", outputs


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("paths,aliased", [
    (("plugin_output/declaration.json", "declaration.json"), False),
    (("block_a/generated/declaration.json", "block_b/generated/declaration.json"), False),
    (("inputs/data/values.json", "outputs/data/values.json", "metadata/inputs"), False),
    (("plugin_output/declaration.json", "declaration.json"), True),
    (("steps/author/artifacts/declaration.json", "artifacts/declaration.json"), False),
    (("steps/author/note.txt",), False),
    (("steps/author/note.txt",), True),
])
def test_owner_retains_distinct_output_files(tmp_path, paths, aliased, reverse):
    session, directory, outputs = _owner_output_fixture(tmp_path, paths, reverse, aliased)
    original = {source: source.read_bytes() for source in outputs}
    snapshots = []
    for _ in range(2):
        result = session.result(directory, "rtl_gen")
        retained = [Path(path) for path in result["reports"]
                    if Path(path).name in {source.name for source in outputs}]
        assert len(set(retained)) == len(outputs)
        assert {path.read_bytes() for path in retained} == set(original.values())
        assert all(path.is_relative_to(directory) for path in retained)
        assert all(source.read_bytes() == value for source, value in original.items())
        for source in outputs:
            if sum(other.name == source.name for other in outputs) > 1:
                tail = source.relative_to(tmp_path).parts
                assert any(path.parts[-len(tail):] == tail and path.read_bytes() == original[source]
                           for path in retained)
        assert all(path.read_bytes() == value for path, value in snapshots)
        snapshots.extend((path, path.read_bytes()) for path in retained)
    assert (directory / "unit.v").read_bytes() == (tmp_path / "phase2/stage1/rtl/unit.v").read_bytes()
    assert (directory / "phase2_one_shot.json").read_bytes() == (
        tmp_path / "reports/orchestrator/phase2_one_shot.json").read_bytes()


@pytest.mark.parametrize("reverse", [False, True])
def test_owner_reenters_a_legacy_flat_publication(tmp_path, reverse):
    names = ("inputs/data/values.json", "outputs/data/values.json", "metadata/inputs")
    session, directory, outputs = _owner_output_fixture(tmp_path, names, reverse)
    original = {source: source.read_bytes() for source in outputs}
    directory.mkdir(parents=True)
    (directory / "values.json").write_bytes(outputs[1].read_bytes())
    (directory / "inputs").write_bytes(outputs[2].read_bytes())
    result = session.result(directory, "rtl_gen")
    retained = [Path(path) for path in result["reports"]
                if Path(path).name in {source.name for source in outputs}]
    assert len(set(retained)) == len(outputs)
    assert {path.read_bytes() for path in retained} == set(original.values())
    assert all(source.read_bytes() == value for source, value in original.items())
    assert (directory / "inputs").read_bytes() == outputs[2].read_bytes()


@pytest.mark.parametrize("occupied", ["namespace", "directory", "symlink", "hardlink"])
def test_owner_publication_preserves_occupied_targets(tmp_path, occupied):
    names = ("plugin_output/declaration.json", "declaration.json", "metadata/owner-outputs-2")
    if occupied != "namespace":
        names = ("input/value.json", "input/other.json")
    session, directory, outputs = _owner_output_fixture(tmp_path, names)
    original = {source: source.read_bytes() for source in outputs}
    directory.mkdir(parents=True)
    if occupied == "namespace":
        (directory / "owner-outputs-1").write_text("retained before this publication\n")
    elif occupied == "directory":
        (directory / "value.json").mkdir()
    elif occupied == "symlink":
        (directory / "value.json").symlink_to(outputs[1])
    else:
        (directory / "value.json").hardlink_to(outputs[1])
    result = session.result(directory, "rtl_gen")
    retained = [Path(path) for path in result["reports"]
                if Path(path).name in {source.name for source in outputs}]
    assert len(set(retained)) == len(outputs)
    assert {path.read_bytes() for path in retained} == set(original.values())
    assert all(source.read_bytes() == value for source, value in original.items())
    assert all(path.is_relative_to(directory) for path in retained)
    if occupied == "namespace":
        assert (directory / "owner-outputs-1").read_text() == "retained before this publication\n"
        assert (directory / "owner-outputs-2").read_bytes() == outputs[2].read_bytes()


def test_owner_publication_preserves_unlisted_hardlink_target(tmp_path):
    session, directory, outputs = _owner_output_fixture(tmp_path, ("input/value.json",))
    source = outputs[0]
    original = source.read_bytes()
    outside = tmp_path / "unrelated-existing-document.json"
    outside.write_bytes(b"OUTSIDE MUST SURVIVE\n")
    directory.mkdir(parents=True)
    (directory / "value.json").hardlink_to(outside)

    result = session.result(directory, "rtl_gen")

    assert outside.read_bytes() == b"OUTSIDE MUST SURVIVE\n"
    assert source.read_bytes() == original
    retained = [Path(path) for path in result["reports"] if Path(path).name == source.name]
    assert len(retained) == 1
    assert retained[0].is_relative_to(directory)
    assert retained[0].read_bytes() == original


def test_reused_authoring_preserves_existing_hardlink_target(tmp_path):
    session, directory, _ = _owner_output_fixture(tmp_path, ("input/value.json",))
    session.executed = False
    report = tmp_path / "reports/orchestrator/phase2_one_shot.json"
    original = report.read_bytes()
    outside = tmp_path / "outside-authoring.json"
    outside.write_bytes(b"RETAINED AUTHORING MUST SURVIVE\n")
    directory.mkdir(parents=True)
    (directory / "reused_authoring.json").hardlink_to(outside)

    result = session.result(directory, "rtl_gen")

    assert outside.read_bytes() == b"RETAINED AUTHORING MUST SURVIVE\n"
    assert report.read_bytes() == original
    retained = [Path(path) for path in result["reports"]
                if Path(path).name == "reused_authoring.json"]
    assert len(retained) == 1
    assert retained[0].read_bytes() == original


def test_bounded_router_preserves_existing_hardlink_target(tmp_path):
    route = {"entry_step": "1", "verify_through": "1", "delivery_target": "rtl",
             "input_contract": "original"}
    directory = tmp_path / "steps/requirements"
    directory.mkdir(parents=True)
    outside = tmp_path / "outside-router.json"
    original = b'{"outside": "ROUTER MUST SURVIVE"}\n'
    outside.write_bytes(original)
    (directory / "router_selection.json").hardlink_to(outside)

    result = frontend.OwnerSession(tmp_path, route).result(directory, "phase1")

    assert outside.read_bytes() == original
    assert len(result["reports"]) == 1
    retained = Path(result["reports"][0])
    assert retained.is_relative_to(directory)
    assert json.loads(retained.read_text()) == route


def test_owner_log_preserves_existing_hardlink_and_later_reader(tmp_path):
    session, directory, _ = _owner_output_fixture(tmp_path, ("input/value.json",))
    session.executed = False
    rtl = tmp_path / "phase2/stage1/rtl/unit.v"
    rtl.unlink()
    report = tmp_path / "reports/orchestrator/phase2_one_shot.json"
    original = report.read_bytes()
    outside = tmp_path / "outside-owner.log"
    outside.write_bytes(b"RETAINED LOG MUST SURVIVE\n")
    directory.mkdir(parents=True)
    (directory / "owner.log").hardlink_to(outside)
    code = ("from pathlib import Path; import sys; "
            f"Path(sys.argv[1]).write_bytes({original!r}); "
            "Path(sys.argv[2]).write_text('module unit; endmodule\\n'); "
            "sys.stdout.write('OWNER LOG FROM PRODUCER\\n')")
    command = [sys.executable, "-c", code, str(report), str(rtl)]
    with patch.object(session, "_command", return_value=command):
        authored = session.result(directory, "rtl_gen", rerun=True)
    checked = session.result(tmp_path / "steps/lint", "rtl_validate")

    assert outside.read_bytes() == b"RETAINED LOG MUST SURVIVE\n"
    for result in (authored, checked):
        retained = [Path(path) for path in result["reports"] if Path(path).name == "owner.log"]
        assert len(retained) == 1
        assert retained[0].read_bytes() == b"OWNER LOG FROM PRODUCER\n"
    assert session.log.is_file()


def test_authoring_history_hole_preserves_previous_snapshot(tmp_path):
    session, directory, _ = _owner_output_fixture(tmp_path, ("input/value.json",))
    session.executed = False
    report = tmp_path / "reports/orchestrator/phase2_one_shot.json"
    original = report.read_bytes()
    first = session.retain_authoring_report(report)
    changed = {**json.loads(original), "retained_revision": 2}
    report.write_text(json.dumps(changed, indent=2) + "\n")
    second = session.retain_authoring_report(report)
    previous = second.read_bytes()
    first.unlink()
    outside = tmp_path / "outside-history.json"
    outside.hardlink_to(second)
    report.write_bytes(original)

    result = session.result(directory, "rtl_gen")

    assert outside.read_bytes() == previous
    assert second.read_bytes() == previous
    assert report.read_bytes() == original
    assert session.reused_authoring_path != second
    assert session.reused_authoring_path.read_bytes() == original
    retained = [Path(path) for path in result["reports"]
                if Path(path).name == "reused_authoring.json"]
    assert len(retained) == 1
    assert retained[0].read_bytes() == original
    assert session.retain_authoring_report(report) == session.reused_authoring_path


def test_owner_report_survives_framework_result_publication(tmp_path):
    import flow_engine as engine

    _, directory, outputs = _owner_output_fixture(tmp_path, ("diagnostics/result.json",))
    source = outputs[0]
    original = source.read_bytes()
    row = {"name": "author", "title": "author fixture", "when": "always",
           "legacy_id": {"native": ["1"]}, "checks": [],
           "tool": {"kind": "adapter", "function": "step_rtl_gen"}}
    route = {"entry_step": "author", "verify_through": "author",
             "delivery_target": "rtl", "input_contract": "original"}
    with patch.object(frontend.OwnerSession, "_command", return_value=None):
        result = engine.run(tmp_path, table={"steps": [row]}, route=route)
    retained = [Path(path) for path in result["steps"][0]["reports"]
                if Path(path).name == "result.json"]
    assert len(retained) == 1
    assert retained[0].read_bytes() == original
    assert source.read_bytes() == original
    assert json.loads((directory / "result.json").read_text())["name"] == "author"


def test_owner_log_does_not_change_the_project_during_generation(tmp_path):
    report = tmp_path / "reports/orchestrator/phase2_one_shot.json"
    report.parent.mkdir(parents=True)
    directory = tmp_path / "steps/author"
    directory.mkdir(parents=True)
    selected = {"delivery_target": "ip_hardmacro"}
    run = frontend.subprocess.run

    def publish(command, **kwargs):
        run([sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'catalog diagnostic\\xff\\n')"],
            stdout=kwargs["stdout"], check=True)
        assert not (directory / "owner.log").exists()
        report.write_text(json.dumps({"steps": [{"name": "rtl_gen", "status": "PASS"}]}))
        return SimpleNamespace(returncode=0)

    with patch.object(frontend.subprocess, "run", side_effect=publish):
        result = frontend.OwnerSession(tmp_path, selected).result(directory, "rtl_gen")
    assert (directory / "owner.log").read_bytes() == b"catalog diagnostic\xff\n"
    assert str(directory / "owner.log") in result["reports"]


def test_owner_lint_numbers_are_read_from_its_report(tmp_path):
    report = tmp_path / "reports/orchestrator/phase2_one_shot.json"
    report.parent.mkdir(parents=True)
    numbers = {"design__lint_error__count": 0, "design__lint_timing_construct__count": 0}
    report.write_text(json.dumps({"steps": [{"name": "rtl_validate", "status": "PASS",
        "extras": {"exit_code": 0, "metrics": numbers}}]}))
    selected = {"delivery_target": "rtl", "input_contract": "original"}
    session = frontend.OwnerSession(tmp_path, selected)
    session.executed = True
    result = session.result(tmp_path / "steps/lint", "rtl_validate")
    assert all(result["metrics"].get(key) == value for key, value in numbers.items())


@pytest.mark.parametrize("produced", [True, False])
@pytest.mark.parametrize("owner_status", ["WAIVED", "PASS_WITH_WAIVERS", "PASS", "FAIL", "NOT_MEASURED"])
def test_author_fallback_is_decided_by_produced_rtl(tmp_path, produced, owner_status):
    import flow_engine
    report = tmp_path / "reports/orchestrator/phase2_one_shot.json"
    report.parent.mkdir(parents=True)
    report.write_text(json.dumps({"steps": [{"name": "rtl_gen", "status": owner_status}]}))
    if produced:
        rtl = tmp_path / "phase2/stage1/rtl"
        rtl.mkdir(parents=True)
        (rtl / "unit.v").write_text("module unit; endmodule\n")
    session = frontend.OwnerSession(tmp_path, {"delivery_target": "ip_hardmacro"})
    result = flow_engine.ToolResult(**session.result(tmp_path / "steps/author", "rtl_gen"))
    assert flow_engine.evaluate(result, []) == ("PASS" if produced else "FAIL")


def test_pending_author_handoff_keeps_actionable_detail_and_instructions(tmp_path):
    import flow_engine

    stage = tmp_path / "phase2/stage1"
    stage.mkdir(parents=True)
    skill = stage / "fallback_skill.md"
    skill.write_text("Write the required RTL in phase2/stage1/rtl.\n")
    guidance = stage / "lessons.md"
    guidance.write_text("Follow the source clock and reset requirements.\n")
    detail = f"No deterministic producer completed this design. Invoke `spec-to-rtl`. Read {skill}."
    report = tmp_path / "reports/orchestrator/phase2_one_shot.json"
    report.parent.mkdir(parents=True)
    report.write_text(json.dumps({"steps": [{"name": "rtl_gen", "status": "PASS_WITH_WAIVERS",
        "detail": detail, "extras": {"fallback_skill": "spec-to-rtl",
            "fallback_skill_path": str(skill), "knowledge_paths": [str(guidance)]}}]}))
    session = frontend.OwnerSession(tmp_path, {"delivery_target": "ip_hardmacro"})
    session.executed = True
    directory = tmp_path / "steps/rtl_authoring"
    result = flow_engine.ToolResult(**session.result(directory, "rtl_gen"))

    assert flow_engine.evaluate(result, []) == "FAIL"
    assert detail in result.detail
    assert detail in result.native_steps[0]["detail"]
    for source in (skill, guidance):
        retained = directory / source.name
        assert str(retained) in result.reports
        assert retained.read_text() == source.read_text()


def test_public_entry_preserves_router_closure_without_a_stored_receipt(tmp_path, monkeypatch):
    args = SimpleNamespace(project=tmp_path, entry_step="1", exit_step="2",
                           rtl_input="original", delivery_target="rtl", route="ip")
    engine = SimpleNamespace(run=lambda *args, **kwargs: {"route": kwargs["route"]})
    monkeypatch.setitem(sys.modules, "flow_engine", engine)
    with patch.object(engine, "run", wraps=engine.run) as execute:
        assert frontend.run_public(args) == 0
    assert execute.call_args.kwargs["route"]["verify_closed_steps"] == ["1", "2"]


@pytest.mark.parametrize("selected,target", [("ic", "shippable_gds"), ("ip", "ip_hardmacro")])
def test_public_native_delivery_flag_overrides_document_wording(tmp_path, monkeypatch, selected, target):
    import flow_engine
    docs = tmp_path / "input/docs"
    docs.mkdir(parents=True)
    (docs / "requirements.md").write_text("Generate a digital IP block with a clock and data ports.")
    observed = []
    engine = SimpleNamespace(
        TABLE=flow_engine.TABLE, aliases=flow_engine.aliases,
        design_text=lambda project: (docs / "requirements.md").read_text(),
        run=lambda project, **kwargs: observed.append(kwargs["route"]) or {})
    monkeypatch.setitem(sys.modules, "flow_engine", engine)
    args = SimpleNamespace(project=tmp_path, entry_step=None, exit_step=None,
                           rtl_input="structured", delivery_target=None, route=selected, pdk="auto", ppa_level=0)
    assert frontend.run_public(args) == 0
    assert observed[0]["delivery_target"] == target


def test_native_owner_forwards_explicit_pdk_to_document_extraction(tmp_path):
    route = {"delivery_target": "shippable_gds", "pdk": "process_variant"}
    with patch.object(frontend.subprocess, "run") as execute:
        frontend.OwnerSession(tmp_path, route).result(tmp_path / "step", "phase1")
    command = execute.call_args.args[0]
    assert json.loads(command[-2])["pdk"] == "process_variant"


def test_failed_owner_invocation_cannot_reuse_the_previous_report(tmp_path):
    report = tmp_path / "reports/orchestrator/phase2_one_shot.json"
    report.parent.mkdir(parents=True)
    report.write_text(json.dumps({"steps": [{"name": "rtl_validate", "status": "PASS"}]}))
    selected = {"entry_step": "2", "verify_through": "2", "input_contract": "original",
                "delivery_target": "rtl"}
    with patch.object(frontend.subprocess, "run", return_value=SimpleNamespace(returncode=2)):
        result = frontend.OwnerSession(tmp_path, selected).result(tmp_path / "steps/lint", "rtl_validate")
    assert not result["ran"]
    assert result["metrics"] == {}


def test_fresh_physical_project_invokes_the_document_owner(tmp_path):
    selected = {"entry_step": "definition", "verify_through": "release",
                "input_contract": "structured", "delivery_target": "ip_hardmacro"}
    report = tmp_path / "reports/orchestrator/phase1_one_shot.json"

    def publish(command, **kwargs):
        report.parent.mkdir(parents=True)
        report.write_text(json.dumps({"steps": [
            {"name": "phase1_ingest_render", "status": "PASS"}]}))
        assert command[-1] == "phase1"
        assert json.loads(command[-2])["delivery_target"] == "ip_hardmacro"
        assert "pdk" not in json.loads(command[-2])
        return SimpleNamespace(returncode=0)

    with patch.object(frontend.subprocess, "run", side_effect=publish) as execute:
        observed = frontend.OwnerSession(tmp_path, selected).result(tmp_path / "steps/definition", "phase1")
    execute.assert_called_once()
    assert observed["metrics"]["phase1_ingest_render"] == "PASS"


def test_fresh_physical_author_uses_only_the_table_author_window(tmp_path, monkeypatch):
    selected = {"entry_step": "definition", "verify_through": "release",
                "input_contract": "structured", "delivery_target": "ip_hardmacro"}
    report = tmp_path / "reports/orchestrator/phase2_one_shot.json"
    original_read = Path.read_text
    table_path = Path(frontend.__file__).parents[1] / "flow/steps.json"
    table = {"steps": [{"tool": {"function": "step_rtl_gen"},
                        "legacy_id": {"native": ["author-address"]}}]}

    def read(path, *args, **kwargs):
        return json.dumps(table) if path == table_path else original_read(path, *args, **kwargs)

    def publish(command, **kwargs):
        report.parent.mkdir(parents=True)
        report.write_text(json.dumps({"steps": [
            {"name": "rtl_gen", "status": "PASS_WITH_WAIVERS",
             "extras": {"fallback_skill": "spec-to-rtl"}}]}))
        assert command[-1] == "rtl"
        assert json.loads(command[-2])["entry_step"] == "author-address"
        assert json.loads(command[-2])["verify_through"] == "author-address"
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(Path, "read_text", read)
    with patch.object(frontend.subprocess, "run", side_effect=publish) as execute:
        observed = frontend.OwnerSession(tmp_path, selected).result(tmp_path / "steps/author", "rtl_gen")
    execute.assert_called_once()
    assert observed["metrics"]["rtl_gen"] == "FAIL"
    assert observed["native_steps"][0]["status"] == "FAIL"
    assert observed["native_steps"][0]["detail"] == "The owner produced no RTL."


def test_retained_physical_report_needs_an_explicit_rerun(tmp_path):
    selected = {"entry_step": "definition", "verify_through": "release",
                "input_contract": "structured", "delivery_target": "ip_hardmacro"}
    report = tmp_path / "reports/orchestrator/phase1_one_shot.json"
    report.parent.mkdir(parents=True)
    report.write_text(json.dumps({"steps": [{"name": "phase1_ingest_render", "status": "PASS"}]}))
    with patch.object(frontend.subprocess, "run", side_effect=AssertionError("retained owner reran")):
        retained = frontend.OwnerSession(tmp_path, selected).result(tmp_path / "steps/definition", "phase1")
    assert retained["metrics"]["phase1_ingest_render"] == "PASS"
    with patch.object(frontend.subprocess, "run", return_value=SimpleNamespace(returncode=2)) as execute:
        frontend.OwnerSession(tmp_path, selected, force=True).result(tmp_path / "steps/definition", "phase1")
    execute.assert_called_once()


@pytest.mark.parametrize("input_contract", ["original", "structured"])
def test_debug_closure_runs_only_owner_backed_dependencies(tmp_path, input_contract):
    route = {"entry_step": "4", "verify_through": "4", "delivery_target": "rtl",
             "input_contract": input_contract, "verify_closed_steps": ["D1", "0.5ic", "1", "2", "4"]}
    report = tmp_path / "reports/orchestrator/phase2_one_shot.json"
    prior_backup = tmp_path / "phase2/stage1/ai_backup_author.json"
    prior_backup.parent.mkdir(parents=True)
    prior_backup.write_text(json.dumps({"author": {"kind": "AI", "model": "prior-author"}}))
    def publish(command, **kwargs):
        assert json.loads(command[-2])["entry_step"] == "1"
        assert json.loads(command[-2])["verify_through"] == "2"
        assert command[-1] == "rtl"
        report.parent.mkdir(parents=True)
        report.write_text(json.dumps({"steps": [
            {"name": "rtl_gen", "status": "PASS", "extras": {"deterministic_generator": "existing_program"}},
            {"name": "rtl_validate", "status": "PASS"}]}))
        rtl = tmp_path / "phase2/stage1/rtl"
        rtl.mkdir(parents=True)
        (rtl / "unit.v").write_text("module unit; endmodule\n")
        return SimpleNamespace(returncode=0)
    with patch.object(frontend.subprocess, "run", side_effect=publish) as execute:
        session = frontend.OwnerSession(tmp_path, route, table=json.loads(
            (Path(frontend.__file__).parents[1] / "flow/steps.json").read_text()))
        requirements = session.result(tmp_path / "steps/requirements", "phase1")
        assert execute.call_count == 0
        authored = session.result(tmp_path / "steps/author", "rtl_gen")
        checked = session.result(tmp_path / "steps/lint", "rtl_validate")
    execute.assert_called_once()
    assert requirements["native_steps"][0]["source"].startswith("task_nature_route.")
    assert authored["metrics"]["rtl_gen"] == "PASS"
    assert authored["native_steps"][-1]["source"]["author"] == {"kind": "PROGRAM", "program": "existing_program"}
    assert checked["metrics"]["rtl_validate"] == "PASS"
    assert session.route == route
    assert not (tmp_path / "reports/orchestrator/phase1_one_shot.json").exists()


@pytest.mark.parametrize("input_contract", ["original", "structured"])
def test_debug_resume_keeps_ai_canonical_rtl_and_lints_only(tmp_path, input_contract):
    route = {"entry_step": "4", "verify_through": "4", "delivery_target": "rtl",
             "input_contract": input_contract, "verify_closed_steps": ["D1", "0.5ic", "1", "2", "4"]}
    rtl = tmp_path / "phase2/stage1/rtl/unit.v"
    rtl.parent.mkdir(parents=True)
    rtl.write_text("module unit(input a,output y); assign y=~a; endmodule\n")
    original = rtl.read_bytes()
    report = tmp_path / "reports/orchestrator/phase2_one_shot.json"
    report.parent.mkdir(parents=True)
    previous = {"steps": [{"name": "rtl_gen", "status": "WAIVED",
                           "extras": {"fallback_skill": "spec-to-rtl", "candidate_origin": "AI_BACKUP"}}]}
    report.write_text(json.dumps(previous))
    def publish(command, **kwargs):
        assert json.loads(command[-2])["entry_step"] == "2"
        assert json.loads(command[-2])["verify_through"] == "2"
        assert rtl.read_bytes() == original
        report.write_text(json.dumps({"steps": [
            {"name": "rtl_gen", "status": "NOT_APPLICABLE"},
            {"name": "rtl_validate", "status": "PASS"}]}))
        return SimpleNamespace(returncode=0)
    with patch.object(frontend.subprocess, "run", side_effect=publish) as execute:
        session = frontend.OwnerSession(tmp_path, route, force=True)
        result = session.result(tmp_path / "steps/author", "rtl_gen")
        session.result(tmp_path / "steps/lint", "rtl_validate")
    execute.assert_called_once()
    assert rtl.read_bytes() == original
    assert result["native_steps"][-1]["reused"] is True
    assert "C7" in result["detail"]
    assert json.loads((tmp_path / "steps/author/reused_authoring.json").read_text()) == previous


@pytest.mark.parametrize("input_contract", ["original", "structured"])
def test_debug_author_failure_refreshes_from_ai_output_and_retains_history(tmp_path, input_contract):
    import flow_engine
    route = {"entry_step": "4", "verify_through": "4", "delivery_target": "rtl",
             "input_contract": input_contract, "verify_closed_steps": ["D1", "0.5ic", "1", "2", "4"]}
    report = tmp_path / "reports/orchestrator/phase2_one_shot.json"
    report.parent.mkdir(parents=True)
    previous = {"steps": [{"name": "rtl_gen", "status": "FAIL", "detail": "Program could not author RTL.",
                            "extras": {"exit_code": 1, "fallback_skill": "spec-to-rtl"}}]}
    original_report = json.dumps(previous, indent=2) + "\n"
    report.write_text(original_report)
    session = frontend.OwnerSession(tmp_path, route)
    session.executed = True
    failed = session.result(tmp_path / "steps/old-author", "rtl_gen")
    assert flow_engine.evaluate(flow_engine.ToolResult(**failed), []) == "FAIL"

    rtl = tmp_path / "phase2/stage1/rtl/unit.v"
    rtl.parent.mkdir(parents=True)
    rtl.write_text("module unit(input a, output y); assign y = ~a; endmodule\n")
    backup = rtl.parent.parent / "ai_backup_author.json"
    author = {"kind": "AI", "model": "fixture-author-model"}
    backup.write_text(json.dumps({"schema": "vibeic.benchmark.ai_backup_record.v1", "author": author}))
    (rtl.parent.parent / "fallback_skill.md").write_text("Use spec-to-rtl to implement the generic inverter.\n")
    review = tmp_path / "reports/audit/ai_judgements/1.json"
    review.parent.mkdir(parents=True)
    review.write_text(json.dumps({"review": "Reviewed the authored RTL."}))
    def lint_only(command, **kwargs):
        assert json.loads(command[-2])["entry_step"] == "2"
        assert json.loads(command[-2])["verify_through"] == "2"
        report.write_text(json.dumps({"steps": [{"name": "rtl_gen", "status": "NOT_APPLICABLE"},
                                                {"name": "rtl_validate", "status": "PASS"}]}))
        return SimpleNamespace(returncode=0)

    with patch.object(frontend.subprocess, "run", side_effect=lint_only) as execute:
        refreshed = frontend.OwnerSession(tmp_path, route).result(tmp_path / "steps/author", "rtl_gen")
    execute.assert_called_once()
    assert flow_engine.evaluate(flow_engine.ToolResult(**refreshed), []) == "PASS"
    assert refreshed["metrics"]["rtl_gen"] == "PASS"
    output = refreshed["native_steps"][-1]
    assert output["source"]["author"] == author
    assert output["source"]["record"] == str(backup)
    assert all(row["status"] != "FAIL" for row in refreshed["native_steps"])
    assert (tmp_path / "steps/old-author/phase2_one_shot.json").read_text() == original_report
    assert (tmp_path / "steps/author/reused_authoring.json").read_text() == original_report
    assert str(tmp_path / "steps/author/ai_backup_author.json") in refreshed["reports"]
    assert str(tmp_path / "steps/author/1.json") in refreshed["reports"]
    with patch.object(frontend.subprocess, "run", side_effect=lint_only):
        again = frontend.OwnerSession(tmp_path, route).result(tmp_path / "steps/again", "rtl_gen")
    assert flow_engine.evaluate(flow_engine.ToolResult(**again), []) == "PASS"
    assert (tmp_path / "steps/again/reused_authoring.json").read_text() == original_report


@pytest.mark.parametrize("target", ["rtl", "ip_hardmacro"])
def test_existing_canonical_author_output_without_identity_reports_unknown_source(tmp_path, target):
    route = {"entry_step": "1", "verify_through": "1", "delivery_target": target,
             "input_contract": "structured"}
    rtl = tmp_path / "phase2/stage1/rtl/unit.v"
    rtl.parent.mkdir(parents=True)
    rtl.write_text("module unit; endmodule\n")
    judgement = tmp_path / "reports/audit/ai_judgements/1.json"
    judgement.parent.mkdir(parents=True)
    judgement.write_text(json.dumps({"signed_by": "reviewer-is-not-the-author"}))
    with patch.object(frontend.subprocess, "run", side_effect=AssertionError("existing RTL author reran")):
        result = frontend.OwnerSession(tmp_path, route, force=True).result(tmp_path / "steps/author", "rtl_gen")
    assert result["metrics"]["rtl_gen"] == "PASS"
    assert result["native_steps"][-1]["source"]["author"]["kind"] == "UNKNOWN_RETAINED"


def test_bounded_native_lint_does_not_import_librelane(tmp_path, monkeypatch):
    import builtins
    original_import = builtins.__import__
    def guarded(name, *args, **kwargs):
        if name == "librelane" or name.startswith("librelane."):
            raise AssertionError("Bounded native lint imported LibreLane")
        return original_import(name, *args, **kwargs)
    rtl = tmp_path / "phase2/stage1/rtl"
    rtl.mkdir(parents=True)
    (rtl / "unit.v").write_text("module unit(input a,output y); assign y=a; endmodule\n")
    monkeypatch.setattr(builtins, "__import__", guarded)
    result = frontend.native_lint(tmp_path, "unit")
    assert result.name == "rtl_validate"


def test_public_native_resume_forwards_pdk_and_from_without_rerouting(tmp_path, monkeypatch):
    observed = []
    engine = SimpleNamespace(run=lambda project, **kwargs: observed.append(kwargs) or {})
    monkeypatch.setitem(sys.modules, "flow_engine", engine)
    args = SimpleNamespace(project=tmp_path, entry_step="1", exit_step="2", rtl_input="original",
                           delivery_target="rtl", route="ip", from_name="rtl_validation_and_lint", pdk="sky130A")
    assert frontend.run_public(args) == 0
    assert observed[0]["from_name"] == "rtl_validation_and_lint"
    assert observed[0]["pdk"] == "sky130A"
    assert observed[0]["route"]["verify_closed_steps"] == ["1", "2"]


def test_public_entry_runs_one_pass_from_requested_step(tmp_path, monkeypatch):
    import flow_pdn_current
    observed = []
    table = tmp_path / "table.json"
    table.write_text("{}")
    engine = SimpleNamespace(TABLE=table, run=lambda project, **kwargs: observed.append(kwargs) or {})
    monkeypatch.setitem(sys.modules, "flow_engine", engine)
    args = SimpleNamespace(project=tmp_path, entry_step="requirements_and_delivery_route",
                           exit_step="candidate_electromigration", rtl_input="structured",
                           delivery_target="shippable_gds", route="ic", from_name="synthesis", pdk="gf180mcuD")
    assert frontend.run_public(args) == 0
    assert observed[0]["from_name"] == "synthesis"
    assert len(observed) == 1
    assert "to_name" not in observed[0]


def test_public_em_failure_returns_native_failure_without_replay(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import sys
    observed = []
    native = {"fail": 1, "not_measured": 0, "steps": [{
        "name": "candidate_electromigration", "status": "FAIL",
        "native_metrics": {"em_violations": 2}}]}
    monkeypatch.setitem(sys.modules, "flow_engine", SimpleNamespace(
        run=lambda project, **kwargs: observed.append(kwargs) or native))
    args = SimpleNamespace(project=tmp_path, entry_step="requirements_and_delivery_route",
        exit_step="candidate_electromigration", rtl_input="structured",
        delivery_target="ip_hardmacro", route="ip", from_name=None, pdk="auto")
    assert frontend.run_public(args) == 1
    assert len(observed) == 1
    assert native["steps"][0]["native_metrics"] == {"em_violations": 2}


_DIAGNOSTIC_OPTION = "--with-known-fails"


@pytest.mark.parametrize("option", [_DIAGNOSTIC_OPTION[:length]
                                   for length in range(3, len(_DIAGNOSTIC_OPTION) + 1)])
@pytest.mark.parametrize("equals", [False, True])
def test_diagnostic_collector_uses_public_parser_for_every_registry_spelling(
        tmp_path, monkeypatch, option, equals):
    import flow_engine

    registry = tmp_path / "known.json"
    registry.write_text('{"measure":{"ticket":"#1","reason_code":"KNOWN"}}')
    report = tmp_path / "reports/flow_engine.json"
    flow_engine.write_json(report, {"steps": [{"name": "measure", "status": "PASS"}]})
    option_args = [f"{option}={registry}"] if equals else [option, str(registry)]
    args = [str(tmp_path), *option_args]
    requested = []

    def run_public(options):
        requested.append(options.known_fails)
        return 2

    monkeypatch.setattr(frontend, "run_public", run_public)
    rc = frontend.phase_main(args)
    assert requested == [registry]
    process = SimpleNamespace(rc=rc)
    for argv, argv_start in ((args, 0), ([sys.executable, "vibe_ic_one_shot_runner.py", *args], 2)):
        result = frontend.native_diagnostics(process, argv, tmp_path,
                                             parser=frontend.PUBLIC_PARSER, argv_start=argv_start)
        assert result["status"] == "NOT_MEASURED"
        assert "fresh_reports" not in result


@pytest.mark.parametrize("option", ["--f=", "--t"])
def test_diagnostic_collector_uses_the_direct_engine_run_parser(tmp_path, monkeypatch, option):
    import flow_engine as engine

    report = tmp_path / "reports/flow_engine.json"
    engine.write_json(report, {"steps": [{"status": "PASS"}]})
    registry = tmp_path / "known.json"
    registry.write_text('{"measure":{"ticket":"#1","reason_code":"KNOWN"}}')
    window = [option] if option.endswith("=") else [option, ""]
    argv = [sys.executable, "flow_engine.py", "run", "--project", str(tmp_path), "--w", str(registry), *window]
    monkeypatch.setattr(sys, "argv", argv[1:])

    def run(project, *, from_name, to_name, known_fails, **kwargs):
        assert project == tmp_path
        assert known_fails == {"measure": {"ticket": "#1", "reason_code": "KNOWN"}}
        assert (from_name, to_name) == (("", None) if option == "--f=" else (None, ""))
        return {"evidence_class": "diagnostic"}

    monkeypatch.setattr(engine, "run", run)
    rc = engine.main()
    assert rc == 2
    result = frontend.native_diagnostics(SimpleNamespace(rc=rc), argv, tmp_path,
                                         parser=engine.RUN_PARSER, argv_start=3)
    assert result["status"] == "NOT_MEASURED"
    assert "No diagnostic engine report" in result["reason"]
    assert "fresh_reports" not in result


@pytest.mark.parametrize("entry,options,exit_on_error", [
    ("public", ["--t", ""], True), ("engine", ["--unrecognized"], True),
    ("public", ["--help"], True), ("engine", ["--help"], True),
    ("public", ["--native-samples=bad"], False), ("engine", ["--w"], False),
])
def test_unparsable_invocation_does_not_collect_old_reports(
        tmp_path, monkeypatch, entry, options, exit_on_error):
    import flow_engine as engine

    engine.write_json(tmp_path / "reports/flow_engine.json", {"steps": [{"status": "PASS"}]})
    if entry == "public":
        parser, args = frontend.PUBLIC_PARSER, [str(tmp_path), *options]
    else:
        parser, args = engine.RUN_PARSER, ["--project", str(tmp_path), *options]
    monkeypatch.setattr(parser, "exit_on_error", exit_on_error)
    result = frontend.native_diagnostics(SimpleNamespace(rc=2), args, tmp_path, parser=parser)
    assert result["status"] == "NOT_MEASURED"
    assert "native_verdict" not in result
    assert "fresh_reports" not in result


@pytest.mark.parametrize("bounded", [False, True])
@pytest.mark.parametrize("route,target", [
    ("ic", "ip_hardmacro"), ("ip", "shippable_gds"), ("ip", "foundry_handoff"),
])
def test_reject_conflicting_physical_delivery_flags(tmp_path, route, target, bounded):
    (tmp_path / "input").mkdir()
    (tmp_path / "input/phase1_prompt.md").write_text("Build a synchronous counter.")
    args = SimpleNamespace(project=tmp_path, entry_step="submission_and_implementation_interface" if bounded else None,
                           exit_step="submission_and_implementation_interface" if bounded else None,
                           rtl_input="structured", delivery_target=target, route=route, ppa_level=0)
    with patch("flow_engine.run", return_value={}) as run:
        with pytest.raises(ValueError, match="--route.*--delivery-target"):
            frontend.run_public(args)
        run.assert_not_called()

@pytest.mark.parametrize("case", ["unparseable", "diagnostic", "empty_engine",
                                  "missing_owner", "empty_owner"])
def test_native_refusal_has_typed_reason_for_benchmark_consumers(tmp_path, case):
    args = [str(tmp_path)]
    if case == "unparseable":
        args.append("--not-a-native-argument")
    elif case == "diagnostic":
        args.extend(["--known-fails", str(tmp_path / "diagnostic.json")])
    elif case in {"empty_engine", "empty_owner"}:
        path = (tmp_path / "reports/flow_engine.json" if case == "empty_engine"
                else tmp_path / "reports/orchestrator/phase2_one_shot.json")
        path.parent.mkdir(parents=True)
        path.write_text('{"steps":[]}')
    result = frontend.native_diagnostics(SimpleNamespace(rc=1), args, tmp_path,
                                         parser=frontend.PUBLIC_PARSER)
    assert result["status"] == "NOT_MEASURED"
    assert result["reason_class"] == "NOT_MEASURED"
    assert result["reason"]
    assert "fresh_reports" not in result
    assert "native_verdict" not in result
