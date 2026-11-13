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
