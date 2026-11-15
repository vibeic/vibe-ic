import json
import shutil
from pathlib import Path

import pytest

import flow_engine as engine
from flow_native_adapters import execute
import vibeic_temp


drive='a=0; #1; a=1; #1; a=0; #1; a=1; #1; '
summary='PASS check_inverter checked_bits=2 errors=0'
cases={
 'positive_checks': 'integer checked_bits=0; integer errors=0; initial begin a=0; #1; checked_bits=checked_bits+1; if(z!==1) errors=errors+1; a=1; #1; checked_bits=checked_bits+1; if(z!==0) errors=errors+1; $display("PASS check_inverter checked_bits=%0d errors=%0d",checked_bits,errors); $finish; end',
 'positive_errors': 'integer checked_bits=0; integer errors=0; initial begin a=0; #1; checked_bits=checked_bits+1; if(z!==0) errors=errors+1; a=1; #1; checked_bits=checked_bits+1; if(z!==1) errors=errors+1; $display("FAIL check_inverter checked_bits=%0d errors=%0d",checked_bits,errors); $finish; end',
 'only_errors_no_checks':'initial begin '+drive+'$display("PASS check_inverter errors=0"); $finish; end',
 'missing_checked_count':'initial begin '+drive+'$display("PASS check_inverter transactions=2 errors=0"); $finish; end',
 'zero_checked_bits':'initial begin '+drive+'$display("PASS check_inverter checked_bits=0 errors=0"); $finish; end',
 'no_checks_printed_count':'initial begin '+drive+'$display("'+summary+'"); $finish; end',
 'early_stop_after_summary':'initial begin '+drive+'$display("'+summary+'"); $finish; #10; assert(z===a) else $fatal(1,"late check fails"); end',
 'native_assert_failure':'initial begin '+drive+'assert(z===a) else $error("assert failure"); $display("'+summary+'"); $finish; end',
 'nonzero_exit':'initial begin '+drive+'$display("'+summary+'"); $fatal(1,"native stop"); end',
 'assert_diagnostic_text':'initial begin '+drive+'$display("'+summary+'"); $display("/assert failure: checker rejected observed value"); $finish; end',
 'stale_echo':'integer fd; integer n; reg [2047:0] line; initial begin '+drive+'fd=$fopen("stale.log","r"); n=$fgets(line,fd); $write("%0s",line); $fclose(fd); $finish; end',
 'stale_file_unused':'initial begin '+drive+'$finish; end',
 'duplicate_summary':'initial begin '+drive+'$display("'+summary+'"); $display("'+summary+'"); $finish; end',
 'empty_case_label':'initial begin '+drive+'$display("PASS errors=7 checked_bits=2 errors=0"); $finish; end',
}

cases["wrong_dut_unchecked"] = cases["no_checks_printed_count"]
cases["malformed_checked_count"] = ('initial begin ' + drive +
    '$display("PASS check_inverter checked_bits=2x errors=0"); $finish; end')

cases["input_only_check"] = ('integer errors=0; initial begin ' + drive +
    'if(a!==0) errors=errors+1; $display("PASS check_inverter checked_bits=2 errors=%0d",errors); $finish; end')
cases["output_without_failure_action"] = ('initial begin ' + drive +
    'if(z!==0) $display("observed"); $display("PASS check_inverter checked_bits=2 errors=0"); $finish; end')
cases["native_errors_printed_zero"] = cases["positive_errors"].replace(
    '$display("FAIL check_inverter checked_bits=%0d errors=%0d",checked_bits,errors);',
    '$display("ERROR_COUNT errors=%0d",errors); $display("PASS check_inverter checked_bits=2 errors=0");')

cases["mixed_unsupported_increment"] = ('integer errors=0; integer other=0; initial begin ' + drive +
    'if(z!==0) errors=errors+1; if(z!==1) other=other+2; '
    '$display("secondary errors=%0d",other); '
    '$display("PASS check_inverter checked_bits=2 errors=%0d",errors); $finish; end')
cases["mixed_opaque_action"] = ('integer errors=0; task report_mismatch; begin '
    '$display("mismatch observed"); end endtask initial begin ' + drive +
    'if(z!==0) errors=errors+1; if(z!==1) report_mismatch; '
    '$display("PASS check_inverter checked_bits=2 errors=%0d",errors); $finish; end')

cases["fatal_check_with_unsupported_alias"] = ('integer errors=0; reg snapshot; initial begin ' + drive +
    'if(z!==0) $fatal(1,"direct check"); snapshot=z; if(snapshot!==1) errors=errors+1; '
    '$display("FAIL check_inverter checked_bits=2 errors=%0d",errors); $finish; end')

@pytest.mark.parametrize("name,expected,failures", [
    ("positive_checks", "PASS", 0),
    ("positive_errors", "FAIL", 2),
    ("native_errors_printed_zero", "FAIL", 2),
    ("input_only_check", "NOT_MEASURED", None),
    ("mixed_unsupported_increment", "NOT_MEASURED", None),
    ("mixed_opaque_action", "NOT_MEASURED", None),
    ("fatal_check_with_unsupported_alias", "NOT_MEASURED", None),
    ("output_without_failure_action", "NOT_MEASURED", None),
    ("only_errors_no_checks", "NOT_MEASURED", None),
    ("missing_checked_count", "NOT_MEASURED", None),
    ("zero_checked_bits", "NOT_MEASURED", None),
    ("no_checks_printed_count", "NOT_MEASURED", None),
    ("wrong_dut_unchecked", "NOT_MEASURED", None),
    ("early_stop_after_summary", "NOT_MEASURED", None),
    ("native_assert_failure", "NOT_MEASURED", None),
    ("nonzero_exit", "FAIL", None),
    ("assert_diagnostic_text", "NOT_MEASURED", None),
    ("stale_echo", "NOT_MEASURED", None),
    ("stale_file_unused", "NOT_MEASURED", None),
    ("duplicate_summary", "NOT_MEASURED", None),
    ("empty_case_label", "NOT_MEASURED", None),
    ("malformed_checked_count", "NOT_MEASURED", None),
])
def test_native_check_execution_controls(tmp_path, name, expected, failures):
    if not all(shutil.which(tool) for tool in
               ("iverilog", "vvp", "verilator", "verilator_coverage")):
        pytest.skip("Native Icarus and Verilator coverage tools are required")
    docs = tmp_path / "input/docs"
    docs.mkdir(parents=True)
    (docs / "spec.md").write_text(
        "A combinational single-bit inverter, z equals the inverse of a. "
        "Exercise both input values and check both results before successful completion.\n")
    rtl = tmp_path / "inverter.v"
    expression = "a" if name == "wrong_dut_unchecked" else "~a"
    rtl.write_text(f"module inverter(input a, output z); assign z={expression}; endmodule\n")
    tb = tmp_path / "tb_check.sv"
    tb.write_text("module tb_check; reg a; wire z; inverter dut(a,z); " + cases[name] + " endmodule\n")
    (tmp_path / "stale.log").write_text(summary + "\n")
    row = next(r for r in engine.read_json(engine.TABLE)["steps"]
               if r["name"] == "functional_simulation_and_coverage")
    with vibeic_temp.execution("executed-checks", name, destination=tmp_path / "native") as work:
        result = execute(tmp_path, tmp_path / "output", {
            "adapter": "simulation", "rtl": [str(rtl)], "top": "inverter",
            "testbenches": [str(tb)]}, {})
        checks = engine.measure(row["checks"], result["metrics"], {}, {"always": True}, tmp_path)
        verdict = engine.evaluate(engine.ToolResult(**result), checks)
        work.publish()
        result = vibeic_temp.relocate(result, work.mapping)
    (tmp_path / "native-result.json").write_text(json.dumps({
        "case": name, "tool": result, "checks": checks, "verdict": verdict}, indent=2) + "\n")
    functional = result["native_steps"][0]
    backend = [step for step in result["native_steps"] if step["name"] == "Verilator.Functional"]
    if backend:
        assert functional["name"] == "Icarus.Execution" and functional["ran"], result
        assert functional["status"] == ("FAIL" if functional["exit_code"] else "PASS"), result
        assert backend[0]["status"] == expected, result
    else:
        assert functional["name"] == "Icarus.Functional" and functional["ran"], result
    assert functional["exit_code"] == (1 if name == "nonzero_exit" else 0), result
    limits = {check["metric"]: check["limit"] for check in row["checks"]}
    assert limits == {"assertion_failures": 0, "coverage_line_pct": 70.0,
                      "coverage_toggle_pct": 60.0, "coverage_branch_pct": 70.0}
    if name not in {"native_assert_failure", "nonzero_exit"}:
        assert result["native_steps"][1]["status"] == "PASS", result
        assert result["metrics"]["coverage_line_pct"] == 100.0, result
        assert result["metrics"]["coverage_toggle_pct"] >= 60.0, result
        assert result["metrics"]["coverage_branch_points"] == 0, result
        branch = next(check for check in checks if check["metric"] == "coverage_branch_pct")
        assert branch["status"] == "NOT_APPLICABLE" and branch["limit"] == 70.0, checks
    if failures is not None:
        assert result["metrics"]["assertion_failures"] == failures, result
    else:
        assert "assertion_failures" not in result["metrics"], result
    assert verdict == expected, (result, checks)
