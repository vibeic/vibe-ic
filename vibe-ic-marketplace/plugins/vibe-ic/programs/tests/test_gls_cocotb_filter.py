"""Exercise the final GLS timing arm with an inherited Cocotb case filter."""
import shutil

import pytest

from flow_engine import TABLE, ToolResult, evaluate, read_json
from flow_native_adapters import Commands
from flow_native_verification import gls
from test_flow_native_verification import gls_fixture


@pytest.mark.parametrize("different, expected", [(True, "FAIL"), (False, "PASS")])
def test_final_gls_runs_cases_hidden_by_an_inherited_cocotb_filter(
        tmp_path, monkeypatch, different, expected):
    if not all(shutil.which(tool) for tool in ("iverilog", "vvp", "verilator", "cocotb-config")):
        pytest.skip("Native Icarus, Verilator and Cocotb are required")
    project, directory = tmp_path / "project", tmp_path / "run"
    directory.mkdir()
    state, config = gls_fixture(project, cocotb=True)
    bench = project / "phase2/stage1/sim/tb_unit.py"
    with bench.open("a") as stream:
        stream.write("\n@cocotb.test()\nasync def second(dut):\n"
                     "    dut.a.value=1\n    await Timer(3,unit='ns')\n"
                     f"    assert int(dut.y.value)=={int(not different)}\n")
    monkeypatch.setenv("COCOTB_TEST_FILTER", "function")
    row = read_json(TABLE)["steps"][95]
    result = gls(project, directory, row["tool"], Commands(directory), state=state, config=config)
    timing = result["native_steps"][0]
    assert timing["status"] == expected, result
    assert timing["tests"] == 2
    assert evaluate(ToolResult(**result), []) == expected
