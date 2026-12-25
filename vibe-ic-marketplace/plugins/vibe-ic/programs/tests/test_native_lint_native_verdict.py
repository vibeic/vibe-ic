import json
import shutil

import pytest

import flow_engine_frontend as frontend


pytestmark = pytest.mark.skipif(
    not shutil.which("yosys") or not shutil.which("verilator"),
    reason="Native Yosys and Verilator are required",
)


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.delenv("VIBEIC_EDA_CONTAINER", raising=False)
    monkeypatch.delenv("EDA_CONTAINER", raising=False)
    rtl = tmp_path / "phase2/stage1/rtl"
    rtl.mkdir(parents=True)
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L9_INTEGRATION_SPEC.json").write_text(
        json.dumps({"top_module": "StorageUnit"})
    )
    return tmp_path


def write_rtl(project, body):
    source = (
        "module StorageUnit(input logic gate_i, input logic [2:0] data_i, "
        "output logic [2:0] q_o);\n"
        "initial q_o = 3'b101;\n" + body + "\nendmodule\n"
    )
    (project / "phase2/stage1/rtl/StorageUnit.sv").write_text(source)
    prompt = project / "input/phase1_prompt.md"
    prompt.parent.mkdir()
    prompt.write_text("Validate this supplied RTL.\n```verilog\n" + source + "```\n")


def test_nonfatal_native_warning_preserves_a_successful_lint_result(project):
    write_rtl(project, "always_latch if (gate_i) q_o <= data_i;")

    result = frontend.native_lint(project)
    native = next(row for row in result.extras["native_steps"]
                  if row["name"] == "verilator")
    metrics = result.extras["metrics"]

    assert native["exit_code"] == 0
    assert metrics["design__lint_error__count"] == 0
    assert metrics["design__lint_timing_construct__count"] == 0
    assert metrics["design__inferred_latch__count"] == 0
    assert metrics["design__lint_warning__count"] > 0
    assert result.status == "PASS", (native, metrics)


def test_native_lint_error_still_fails(project):
    write_rtl(project, "always_comb q_o = ;")

    result = frontend.native_lint(project)
    native = next(row for row in result.extras["native_steps"]
                  if row["name"] == "verilator")

    assert native["exit_code"] != 0
    assert result.status == "FAIL"


def test_original_inferred_latch_limit_still_fails_the_public_entry(project):
    write_rtl(project, "always @* if (gate_i) q_o = data_i;")

    code = frontend.phase_main([
        str(project), "--route", "ip", "--delivery-target", "rtl",
        "--rtl-input", "original", "--entry-step", "2", "--exit-step", "2",
        "--skip-phase3",
    ])
    report = json.loads((project / "reports/flow_engine.json").read_text())
    lint = next(row for row in report["steps"]
                if row["name"] == "rtl_validation_and_lint")
    limit = next(row for row in lint["metrics"]
                 if row["metric"] == "design__inferred_latch__count")

    assert code == 1
    assert limit["value"] > 0
    assert limit["limit"] == 0
    assert limit["status"] == "FAIL"
    assert lint["status"] == "FAIL"


def test_source_requested_warning_is_native_error_only_for_requested_category(project):
    rtl = project / "phase2/stage1/rtl/StorageUnit.sv"
    rtl.write_text("module StorageUnit(input wire [3:0] a, output wire [7:0] y);\n"
                   "wire [1:0] spare_signal = a[1:0];\n"
                   "assign y=a;\nendmodule\n")
    prompt = project / "input/phase1_prompt.md"
    prompt.parent.mkdir()
    prompt.write_text("Correct all width mismatches. Keep zero extension unchanged.")
    baseline = frontend.native_lint(project)
    assert baseline.status == "PASS"
    assert baseline.extras["metrics"]["design__lint_warning__count"] > 0
    strict = frontend.native_lint(project, lint_error_categories=("WIDTH",))
    log = (project / "reports/phase2/lint/native-verilator.log").read_text()
    assert strict.status == "FAIL" and "%Error-WIDTHEXPAND" in log
    assert strict.extras["metrics"]["design__lint_error__count"] > 0
    rtl.write_text(rtl.read_text().replace("assign y=a;", "assign y={4'b0,a};"))
    corrected = frontend.native_lint(project, lint_error_categories=("WIDTH",))
    corrected_log = (project / "reports/phase2/lint/native-verilator.log").read_text()
    assert corrected.status == "PASS"
    assert "%Warning-UNUSEDSIGNAL" in corrected_log
    assert corrected.extras["metrics"]["design__lint_warning__count"] > 0
    # Explicit unsupported native option is not a finding against the RTL.
    invalid = frontend.native_lint(project, lint_error_categories=("NO_SUCH_LINT_CATEGORY",))
    native = next(row for row in invalid.extras["native_steps"] if row["name"] == "verilator")
    assert invalid.status == native["status"] == "NOT_MEASURED"


def test_route_obligation_preserves_exact_source_and_reentry_option():
    import task_nature_route as tnr
    import route_decision as rd
    import benchmark_dispatch as bd
    from pathlib import Path
    prompt = "Correct all width mismatches. Keep zero extension unchanged."
    obligations = [{"category": "WIDTH", "excerpt": "Correct all width mismatches."}]
    route = tnr.route_decision_receipt(prompt, nature="debug", lint_obligations=obligations)
    assert not rd.validate_route_receipt(route)
    assert route["lint_error_obligations"] == obligations
    altered = {**route, "lint_error_obligations": [{"category": "UNUSEDSIGNAL",
                                                  "excerpt": obligations[0]["excerpt"]}]}
    assert rd.validate_route_receipt(altered)
    for bad in [
        [{"category": "-Wno-fatal", "excerpt": obligations[0]["excerpt"]}],
        [{"category": "ALL", "excerpt": obligations[0]["excerpt"]}],
        [{"category": "WIDTH", "excerpt": "Invented source requirement."}],
    ]:
        with pytest.raises(ValueError):
            tnr.route_decision_receipt(prompt, nature="debug", lint_obligations=bad)
    args = bd._resume_solver_argv(Path("runner"), Path("/project"), True, "4", "4",
                                  lint_obligations=route["lint_error_obligations"])
    assert args[args.index("--lint-error-categories")+1] == "WIDTH"
    ordinary = tnr.route_decision_receipt(prompt, nature="debug")
    assert "lint_error_obligations" not in ordinary
    assert "--lint-error-categories" not in bd._resume_solver_argv(
        Path("runner"), Path("/project"), True, "4", "4")


def test_required_lint_obligations_cannot_leave_lint_out_of_route(project):
    import task_nature_route as tnr
    import route_decision as rd
    import flow_engine

    prompt = "Correct all width mismatches. Keep output behavior unchanged."
    obligation = [{"category": "WIDTH", "excerpt": "Correct all width mismatches."}]
    # Existing source-authority receipt must not admit an existence-only route.
    with pytest.raises(ValueError, match="existing lint validation window"):
        tnr.route_decision_receipt(prompt, nature="spec_generation",
                                  requested_evidence="existence", lint_obligations=obligation)
    ordinary = tnr.route_decision_receipt(prompt, nature="spec_generation",
                                         requested_evidence="existence")
    assert not rd.validate_route_receipt(ordinary)
    # Even a deliberately recomputed ordinary route digest must not validate
    # an early window after attaching an explicit existing lint obligation.
    conflicting = {**ordinary, "lint_error_obligations": obligation}
    conflicting["receipt_sha256"] = rd.sha256_json({
        key: value for key, value in conflicting.items() if key != "receipt_sha256"})
    assert any("existing lint validation window" in reason
               for reason in rd.validate_route_receipt(conflicting))
    invalid = {**conflicting, "verify_closed_steps": 7}
    assert rd.validate_route_receipt(invalid)
    proper = tnr.route_decision_receipt(prompt, nature="debug",
                                       requested_evidence="lint_validated", lint_obligations=obligation)
    assert not rd.validate_route_receipt(proper)
    assert tnr.EVIDENCE_EXIT["lint_validated"]["exit_step"] in proper["verify_closed_steps"]

    # The public/native selector independently consumes only its actual
    # window; an explicit command-line selection cannot skip the owner.
    table = flow_engine.read_json(flow_engine.TABLE)
    with pytest.raises(ValueError, match="existing lint validation window"):
        flow_engine.select_steps(table, {**ordinary, "lint_error_categories": ["WIDTH"]},
                                 {"has_digital": True}, None, None)
    write_rtl(project, "always_comb q_o = data_i;")
    for category in ("WIDTH", "NO_SUCH_LINT_CATEGORY", "-Wno-fatal"):
        rc = frontend.phase_main([
            str(project), "--route", "ip", "--delivery-target", "rtl",
            "--rtl-input", "original", "--entry-step", "1", "--exit-step", "1",
            f"--lint-error-categories={category}", "--skip-phase3",
        ])
        assert rc == 2
        assert not (project / "reports/phase2/lint/native-verilator.log").exists()


def test_original_physical_cannot_reuse_advisory_lint_for_explicit_categories(project, capsys):
    rtl = project / "phase2/stage1/rtl/StorageUnit.sv"
    source = ("module StorageUnit(input wire [3:0] a, output wire [7:0] y);\n"
              "assign y=a;\nendmodule\n")
    rtl.write_text(source)
    prompt = project / "input/phase1_prompt.md"
    prompt.parent.mkdir()
    prompt.write_text("Validate supplied RTL.\n```verilog\n" + source + "```\n")
    common = [str(project), "--route", "ip", "--rtl-input", "original",
              "--entry-step", "2", "--exit-step", "2", "--skip-phase3"]
    log = project / "reports/phase2/lint/native-verilator.log"
    assert frontend.phase_main(common + ["--delivery-target", "rtl"]) == 0
    advisory = log.read_bytes()
    assert b"%Warning-WIDTHEXPAND" in advisory
    strict = ["--lint-error-categories", "WIDTH"]
    assert frontend.phase_main(common + ["--delivery-target", "ip_hardmacro"] + strict) == 2
    assert "unsupported by the selected native lint tool" in capsys.readouterr().err
    assert rtl.read_text() == source
    assert log.read_bytes() == advisory
    assert frontend.phase_main(common + ["--delivery-target", "rtl"] + strict) == 1
    assert b"%Error-WIDTHEXPAND" in log.read_bytes()
    report = json.loads((project / "reports/flow_engine.json").read_text())
    lint = next(row for row in report["steps"] if row["name"] == "rtl_validation_and_lint")
    assert lint["status"] == "FAIL"
