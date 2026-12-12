"""Native activity controls: the trace, not generator spelling, proves its clocks."""
import json
from pathlib import Path
import pytest

import flow_activity
from flow_engine import ToolResult, evaluate
from programs.tests.test_flow_native_activity import activity_case, capture_environment, native_tools


@pytest.mark.parametrize('case', ['generated_port_initial', 'internal_pin_initial',
                                 'initial_forever', 'parameter_half', 'fixed_timeout', 'fixed_timeout_summary',
                                 'initial_matching', 'parameter_matching', 'generated_matching',
                                 'generated_literal_matching', 'short_matching', 'literal_retiming_matching', 'comparison_counter_matching', 'virtual_reference'])
def test_native_activity_observes_declared_clocks_and_checks(activity_case, case):
    native_tools()
    project, state, config, tool = activity_case
    nl = Path(state['nl'])
    nl.write_text('module unit(clk,clk2,a,y);\n input clk,clk2,a; output y;\n'
                  ' plain buffer0(.A(a),.Y(y));\n endmodule\n')
    gen = 'always #5 clk=~clk;\n'
    if case in ('initial_forever', 'internal_pin_initial'):
        gen = 'initial forever #5 clk=~clk;\n'
    elif case == 'parameter_half':
        gen = 'localparam real HALF=5; always #(HALF) clk=~clk;\n'
    elif case == 'initial_matching':
        gen = 'initial forever #16 clk=~clk;\n'
    elif case == 'parameter_matching':
        gen = 'localparam real HALF=16; always #(HALF) clk=~clk;\n'
    elif case == 'generated_matching':
        gen = 'always #16 clk=~clk; initial forever #32 clk2=~clk2;\n'
    if case == 'comparison_counter_matching':
        gen = 'always #16 clk=~clk;\n'
    if case == 'short_matching':
        gen = 'always #16 clk=~clk;\n'
    if case == 'generated_literal_matching':
        gen = 'always #16 clk=~clk; always #32 clk2=~clk2;\n'
    if case == 'generated_port_initial':
        gen += 'initial forever #7 clk2=~clk2;\n'
    bench = Path(tool['testbenches'][0])
    text = ('`timescale 1ns/1ps\nmodule workload;\n'
        'reg clk=0,clk2=0,a=0; wire y; integer checks=0;\n'
        'unit dut(.clk(clk),.clk2(clk2),.a(a),.y(y));\n' + gen +
        'initial begin #1 a=1; #1 a=0; end\n'
        'always @(posedge clk) begin a<=~a; #0.1;\n'
        ' if(y !== a) $fatal(1,"wrong output"); checks=checks+1; end\n')
    text += ('initial begin #100;' if case == 'fixed_timeout' else
             'initial begin repeat(4) @(negedge clk); #1;')
    if case == 'short_matching':
        text = text.replace('repeat(4)', 'repeat(2)').replace('@(negedge clk)', '@(posedge clk)')
    text += '$display("PASS checks=%0d",checks); $finish; end\nendmodule\n'
    if case == 'comparison_counter_matching':
        text = text.replace('PASS checks=', 'PASS comparisons=')
    if case == 'fixed_timeout_summary':
        text = ('`timescale 1ns/1ps\nmodule workload; reg clk=0,clk2=0,a=0; wire y;\n'
            'integer failures=0,cycles=0;\nunit dut(.clk(clk),.clk2(clk2),.a(a),.y(y));\n'
            'always #5 clk=~clk; always @(posedge clk) begin cycles=cycles+1; a<=~a; #0.1;\n'
            ' if(cycles==6) begin if(y !== a) begin failures=failures+1; $display("comparison mismatch"); end end end\n'
            'initial begin #100; if(failures != 0) $fatal(1); $display("PASS"); $finish; end endmodule\n')
    bench.write_text(text)
    period = 400 if case == 'fixed_timeout' else 32
    sdc = Path(config['SIGNOFF_SDC_FILE'])
    constraints = f'create_clock -name primary -period {period} [get_ports clk]\n'
    if case in ('generated_port_initial', 'generated_matching', 'generated_literal_matching'):
        constraints += 'create_generated_clock -name divided -source [get_ports clk] -divide_by 2 [get_ports clk2]\n'
    if case == 'internal_pin_initial':
        constraints = 'create_clock -name internal -period 32 [get_pins buffer0/A]\n'
    if case == 'virtual_reference':
        constraints = 'create_clock -name reference -period 32\n'
    sdc.write_text(constraints + 'set_load 0.1 [all_outputs]\n')
    capture_environment(nl.parent, {'CLOCK_PERIOD': str(period)})
    result = flow_activity.execute(project, project/'result', tool, {}, state=state, config=config)
    expected = 'PASS' if case.endswith('matching') or case == 'virtual_reference' else 'NOT_MEASURED'
    assert evaluate(ToolResult(**result), []) == expected, result
    manifest = json.loads((project/'result/activity/activity.json').read_text())
    assert bench.read_text() == text
    if case.endswith('matching'):
        assert all(clock['qualified'] for clock in manifest['clocks'])
        assert manifest['completed_checks'] == (2 if case == 'short_matching' else 4)
        record = Path(manifest["comparison_report"])
        assert json.loads(record.read_text()) == {"completed_checks": manifest["completed_checks"]}
        assert str(record) in result["reports"]
        assert result['metrics']['activity__annotated_pin_count'] > 0
        if case == 'comparison_counter_matching':
            assert manifest['check_count_source'] == 'self-reported by the bench'
        if case == 'literal_retiming_matching':
            assert manifest['workload']['before']['completed_checks'] == 4
            assert manifest['workload']['after']['completed_checks'] == 4
            assert manifest['workload']['before']['clocks'][0]['observed_periods_s'] == pytest.approx([10e-9])
            assert manifest['workload']['after']['clocks'][0]['observed_periods_s'] == pytest.approx([32e-9])
    elif case == 'virtual_reference':
        assert manifest['clocks'][0]['is_virtual']
        assert not manifest['clocks'][0]['qualified']
        assert not manifest['clocks'][0]['pin']
        assert 'Virtual clock' in manifest['clocks'][0]['reason']
        assert manifest['completed_checks'] == 4
        assert result['metrics']['activity__annotated_pin_count'] > 0
    else:
        assert not result['metrics']
        assert not (project/'result/power.tcl').exists()
        if case != 'fixed_timeout_summary':
            assert 'declared' in result['detail'] and 'observed' in result['detail']
        if case == 'generated_port_initial':
            divided = next(row for row in manifest['clocks'] if row['name'] == 'divided')
            assert divided['period_s'] == pytest.approx(64e-9)
            assert divided['observed_periods_s'] == pytest.approx([14e-9])
        elif case == 'internal_pin_initial':
            assert manifest['clocks'][0]['pin'] == 'buffer0/A'
            assert manifest['clocks'][0]['observed_periods_s']
        elif case == 'fixed_timeout_summary':
            assert all(clock['qualified'] for clock in manifest['clocks'])
            assert manifest['workload']['before']['completed_checks'] == 1
            assert manifest['workload']['after']['completed_checks'] == 0
            assert 'after=0' in result['detail']
        elif case == 'fixed_timeout':
            assert manifest['workload']['before']['completed_checks'] == 10
            assert manifest['workload']['after']['completed_checks'] == 0
            assert manifest['workload']['before']['clocks'][0]['rising_edges'] == 10
            assert manifest['workload']['after']['clocks'][0]['rising_edges'] == 0
            assert 'after=0' in result['detail']
        else:
            assert manifest['clocks'][0]['observed_periods_s'] == pytest.approx([10e-9])


@pytest.mark.parametrize("name", [
    "gated_stop", "late_edges", "initial_unknown", "stops_early_dump", "rounded_mismatch",
    "zero_unrecognized", "fine_ticks", "two_ports_literal", "same_period_two_clocks",
    "two_clocks_one_pin", "generated_match", "non_ns", "virtual", "bad_sdc", "missing_lib",
])
def test_reviewer_activity_window(activity_case, tmp_path, name):
    native_tools()
    project, state, config, tool = activity_case
    nl = Path(state["nl"])
    nl.write_text("module unit(input clk,clk2,a,output y);\n"
                  "plain buffer0(.A(a),.Y(y));\nendmodule\n")
    bench = Path(tool["testbenches"][0])
    window_cases = {"gated_stop", "late_edges", "initial_unknown", "stops_early_dump"}
    generator = {
        "gated_stop": "initial repeat(8) #16 clk=~clk;",
        "late_edges": "initial begin #900; forever #16 clk=~clk; end",
        "initial_unknown": "initial begin clk=1'bx; #140; clk=0; forever #16 clk=~clk; end",
        "two_ports_literal": "always #5 clk=~clk; always #7 clk2=~clk2;",
        "generated_match": "initial forever #16 clk=~clk; initial forever #32 clk2=~clk2;",
    }.get(name, "initial forever #16 clk=~clk;" if name in {
        "stops_early_dump", "fine_ticks", "rounded_mismatch", "zero_unrecognized",
        "same_period_two_clocks"} else "always #5 clk=~clk;")
    precision = {"fine_ticks": "10fs", "rounded_mismatch": "1ns"}.get(name, "1ps")
    text = (f"`timescale 1ns/{precision}\nmodule workload;\n"
            "reg clk=0,clk2=0,a=0; wire y; integer checks=0;\n"
            "unit dut(.clk(clk),.clk2(clk2),.a(a),.y(y));\n"
            f"{generator}\ninitial begin #1 a=1; #1 a=0; end\n")
    if name == "zero_unrecognized":
        text += 'initial begin #200; $display("simulation complete"); $finish; end\n'
    else:
        text += ('always @(posedge clk) begin a<=~a; #0.1;\n'
                 'if(y !== a) $fatal(1,"wrong output"); checks=checks+1; end\n')
        if name in window_cases:
            text += "reg aux=0; always #11 aux=~aux;\n"
            finish = "#1103;"
        else:
            edges = 8 if name == "generated_match" else 4
            finish = f"repeat({edges}) @(negedge clk); #1;"
        text += f'initial begin {finish} $display("PASS checks=%0d",checks); $finish; end\n'
    if name == "stops_early_dump":
        text += "initial $dumplimit(1200);\n"
    bench.write_text(text + "endmodule\n")

    period = {"non_ns": 32000, "rounded_mismatch": 32.4}.get(name, 32)
    constraints = f"create_clock -name primary -period {period} [get_ports clk]\n"
    if name == "generated_match":
        constraints += "create_generated_clock -name divided -source [get_ports clk] -divide_by 2 [get_ports clk2]\n"
    elif name == "two_ports_literal":
        constraints += "create_clock -name second -period 50 [get_ports clk2]\n"
    elif name in {"two_clocks_one_pin", "same_period_two_clocks"}:
        second = 50 if name == "two_clocks_one_pin" else 32
        constraints += f"create_clock -add -name second -period {second} [get_ports clk]\n"
    elif name == "virtual":
        constraints += "create_clock -name ref_only -period 111\n"
    elif name == "bad_sdc":
        constraints += "this_is_not_an_opensta_command\n"
    Path(config["SIGNOFF_SDC_FILE"]).write_text(constraints + "set_load 0.1 [all_outputs]\n")

    lib = tmp_path / "cell.lib"
    unit = "1ps" if name == "non_ns" else "1ns"
    lib.write_text(f"""library(neutral) {{
 time_unit : "{unit}";
 voltage_unit : "1V"; current_unit : "1mA"; leakage_power_unit : "1nW";
 capacitive_load_unit(1,pf); nom_voltage : 1.0; nom_temperature : 25; nom_process : 1;
 operating_conditions(nom) {{ process : 1; temperature : 25; voltage : 1.0; }}
 default_operating_conditions : nom;
 cell(plain) {{ area : 1; cell_leakage_power : 1;
 pin(A) {{ direction : input; capacitance : 0.01; }}
 pin(Y) {{ direction : output; function : "A"; max_capacitance : 1; }}
 }}
}}
""")
    config["LIB"] = {"nominal": [str(tmp_path / "does-not-exist.lib" if name == "missing_lib" else lib)]}
    capture_environment(nl.parent, {"CLOCK_PERIOD": str(period)})
    output = project / "result"
    result = flow_activity.execute(project, output, tool, {}, state=state, config=config)
    verdict = evaluate(ToolResult(**result), [])
    positives = {"fine_ticks", "two_ports_literal", "same_period_two_clocks",
                 "generated_match", "non_ns", "virtual"}
    if name in positives:
        assert verdict == "PASS", result
        assert result["metrics"]["activity__annotated_pin_count"] > 0
        return
    assert verdict == "NOT_MEASURED" or (name in {"bad_sdc", "missing_lib"} and verdict == "FAIL"), result
    assert not (output / "power.tcl").exists()
    reasons = {
        "gated_stop": "whole measurement window",
        "late_edges": "whole measurement window",
        "initial_unknown": "unknown at the start",
        "stops_early_dump": "ends before the measured simulation window",
        "rounded_mismatch": "does not establish the declared period",
        "zero_unrecognized": "Completed-check observation is unavailable",
        "two_clocks_one_pin": "declared",
    }
    if name in reasons:
        assert reasons[name] in result["detail"], result
    if name == "two_clocks_one_pin":
        manifest = json.loads((output / "activity/activity.json").read_text())
        assert {clock["name"] for clock in manifest["clocks"]} == {"primary", "second"}
        assert "observed" in result["detail"]


@pytest.mark.parametrize("model_prints", [False, True])
def test_hdl_activity_ignores_cell_model_comparison_stdout(activity_case, model_prints):
    native_tools()
    project, state, config, tool = activity_case
    Path(state["nl"]).write_text(
        "module unit(input clk,a,output y);\nplain buffer0(.A(a),.Y(y));\nendmodule\n"
    )
    Path(config["SIGNOFF_SDC_FILE"]).write_text(
        "create_clock -name primary -period 32 [get_ports clk]\n"
        "set_load 0.1 [all_outputs]\n"
    )
    if model_prints:
        model = Path(config["CELL_VERILOG_MODELS"][0])
        model.write_text(model.read_text().replace(
            "endmodule", 'initial begin #1; $display("checks=10"); end\nendmodule'
        ))
    bench = Path(tool["testbenches"][0])
    bench.write_text(
        "`timescale 1ns/1ps\nmodule workload; reg clk=0,a=0; wire y;\n"
        "unit dut(.clk(clk),.a(a),.y(y));\n"
        "initial forever #16 clk=~clk; always @(posedge clk) a<=~a;\n"
        "initial begin #161; $finish; end\nendmodule\n"
    )
    output = project / "result"
    result = flow_activity.execute(project, output, tool, {}, state=state, config=config)
    logs = "\n".join(p.read_text() for p in output.glob("command_*.log"))
    assert ("checks=10" in logs) == model_prints
    assert evaluate(ToolResult(**result), []) == "NOT_MEASURED", result
    manifest = json.loads((output / "activity/activity.json").read_text())
    assert manifest["clocks"][0]["qualified"]
    assert manifest["measurement_window"]["vcd_end_s"] == pytest.approx(161e-9)
    assert manifest["completed_checks"] is None
    assert not manifest.get("comparison_report")
    assert not (output / "power.tcl").exists()


@pytest.mark.parametrize("period_ns,report,model_prints", [
    (16, 10, False), (32, 10, False), (32, None, False), (32, 0, False), (32, None, True),
])
def test_cocotb_activity_applies_native_clock_qualification(activity_case, period_ns, report, model_prints):
    import shutil

    native_tools()
    if not shutil.which("cocotb-config"):
        pytest.skip("Native cocotb is required")
    project, state, config, tool = activity_case
    Path(state["nl"]).write_text(
        "`timescale 1ns/1ps\nmodule unit(input clk,a,output y);\n"
        "plain buffer0(.A(a),.Y(y));\nendmodule\n"
    )
    Path(config["SIGNOFF_SDC_FILE"]).write_text(
        "create_clock -name primary -period 32 [get_ports clk]\n"
        "set_load 0.1 [all_outputs]\n"
    )
    if model_prints:
        Path(config["CELL_VERILOG_MODELS"][0]).write_text(
            "module plain(input A, output Y); assign Y=A;\n"
            'initial begin #1; $display("VIBEIC_COMPLETED_CHECKS=10"); end\n'
            "endmodule\n"
        )
    bench = project / "workload.py"
    bench.write_text(
        "import json, os\nfrom pathlib import Path\nimport cocotb\nfrom cocotb.triggers import Timer\n"
        "@cocotb.test()\nasync def workload(dut):\n"
        "    comparisons = 0\n    for index in range(10):\n"
        "        dut.clk.value = index % 2\n"
        "        dut.a.value = (index // 2) % 2\n"
        f"        await Timer({period_ns // 2}, unit='ns')\n"
        + ("        assert int(dut.y.value) == (index // 2) % 2\n"
           "        comparisons += 1\n" if report else "")
        + ("    path = os.environ.get('VIBEIC_COCOTB_COMPARISON_REPORT')\n"
           "    if path:\n"
           "        Path(path).write_text(json.dumps({'completed_checks': comparisons}))\n"
           if report is not None else "")
    )
    tool["testbenches"] = [str(bench)]
    output = project / "result"
    result = flow_activity.execute(project, output, tool, {}, state=state, config=config)
    expected = "PASS" if period_ns == 32 and report else "NOT_MEASURED"
    assert evaluate(ToolResult(**result), []) == expected, result
    manifest = json.loads((output / "activity/activity.json").read_text())
    assert manifest["completed_checks"] == report
    if report is not None:
        assert manifest["check_count_source"] == "self-reported by the bench"
        record = Path(manifest["comparison_report"])
        assert json.loads(record.read_text()) == {"completed_checks": report}
    if model_prints:
        assert any("VIBEIC_COMPLETED_CHECKS=10" in log.read_text()
                   for log in output.glob("command_*.log"))
    if expected == "NOT_MEASURED":
        reason = "Clock primary at clk" if report else "workload reports no completed checks"
        assert reason in result["detail"]
        assert not (output / "power.tcl").exists()
        if period_ns == 32:
            assert manifest["clocks"][0]["qualified"]
    else:
        assert manifest["clocks"][0]["qualified"]
        assert manifest["measurement_window"]["vcd_end_s"] == pytest.approx(160e-9)
        assert result["metrics"]["activity__annotated_pin_count"] > 0


def test_generated_arithmetic_cocotb_reports_executed_comparisons(tmp_path, monkeypatch):
    import shutil

    from flow_native_adapters import Commands, cocotb_run
    from professional_tb_gen import emit_parallel_arith_tb

    native_tools()
    if not shutil.which("cocotb-config"):
        pytest.skip("Native cocotb is required")
    shape = {
        "top": "unit",
        "cr": {"clk": None, "rst": None, "active_high": True, "period_ns": 32},
        "ports": [{"name": name, "dir": "input"} for name in ("a", "b")],
        "spec": {"operand_a": "a", "operand_b": "b", "result": "y",
                 "operand_a_width": 1, "operand_b_width": 1, "result_width": 2,
                 "operator": "+", "signed": False},
    }
    bench = tmp_path / "generated.py"
    bench.write_text(emit_parallel_arith_tb(shape))
    rtl = tmp_path / "unit.v"
    rtl.write_text(
        "`timescale 1ns/1ps\nmodule unit(input a,b,output [1:0] y);\n"
        "assign y = a + b;\nendmodule\n"
    )
    report = tmp_path / "comparisons.json"
    monkeypatch.setenv("VIBEIC_COCOTB_COMPARISON_REPORT", str(report))
    completed = cocotb_run(tmp_path / "simulation", bench, [rtl], "unit", Commands(tmp_path),
                           "icarus", [tmp_path], waves=True)
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert "PROFESSIONAL_TB PASS 4/4" in completed.stdout
    assert report.is_file(), "the generated bench did not write a comparison record"
    assert json.loads(report.read_text()) == {"completed_checks": 4}


def test_full_cocotb_suite_keeps_cases_hidden_by_an_inherited_filter(tmp_path, monkeypatch):
    import shutil

    from _sim_results_bridge import parse_junit
    from flow_native_adapters import Commands, cocotb_run

    if not all(shutil.which(tool) for tool in ("cocotb-config", "iverilog", "vvp")):
        pytest.skip("Native Cocotb and Icarus are required")
    rtl = tmp_path / "unit.v"
    rtl.write_text("module unit(output wire y); assign y = 1'b1; endmodule\n")
    bench = tmp_path / "checks.py"
    bench.write_text(
        "import cocotb\nfrom cocotb.triggers import ReadOnly\n"
        "@cocotb.test()\nasync def selected(dut):\n"
        "    await ReadOnly()\n    assert int(dut.y.value) == 1\n"
        "@cocotb.test()\nasync def missed(dut):\n"
        "    await ReadOnly()\n    assert int(dut.y.value) == 0\n"
    )
    monkeypatch.setenv("COCOTB_TEST_FILTER", "selected")
    run = tmp_path / "simulation"
    cocotb_run(run, bench, [rtl], "unit", Commands(tmp_path), "icarus", [tmp_path], full_suite=True)
    summary = parse_junit(run / "results.xml")
    assert (summary["tests"], summary["failures"], summary["skipped"]) == (2, 1, 0)


def test_pass_counter_bench_reports_its_checks():
    """A bench that counts passed checks and prints FAIL on the else branch of the
    summary observes each counted check, not the summary."""
    from sim_activity_dump import instrument_checks
    bench = ('module tb; integer npass, cycles; reg ok, seen;\n'
             'initial begin npass = 0; cycles = 0;\n'
             '  if (en) cycles = cycles + 1;\n'
             '  if (ok) npass = npass + 1;\n'
             '  if (seen === 1\'b1) npass = npass + 1;\n'
             '  if (npass == 2) $display("PASS");\n'
             '  else $display("[TB] FAIL - %0d of 2", npass);\n'
             'end\nendmodule\n')
    text, sites = instrument_checks(bench, 'report.json')
    assert [site['line'] for site in sites] == [4, 5]
    assert text.count('vibeic_activity_check(!(!(') == 2


def test_else_if_chain_and_unreported_pass_counter_stay_unobserved():
    from sim_activity_dump import instrument_checks
    bench = ('module tb; integer npass;\n'
             'initial begin npass = 0;\n'
             '  if (ok) npass = npass + 1;\n'
             '  if (npass == 1) $display("PASS"); else if (x) $display("FAIL");\n'
             '  if (npass == 1) $display("done"); else $display("not done");\n'
             'end\nendmodule\n')
    # The else-if guard is its own failure check, as before; neither summary
    # makes npass a counted check.
    assert instrument_checks(bench, 'report.json')[1] == [{'line': 4, 'kind': 'if'}]
