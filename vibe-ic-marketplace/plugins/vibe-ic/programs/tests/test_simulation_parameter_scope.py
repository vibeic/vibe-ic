import json

import pytest

from test_named_root_parameter_binding import project_with_parameters


@pytest.mark.parametrize("bench_parameter,native_binding", [(False, False), (True, False), (True, True)])
def test_simulator_uses_the_bench_binding_not_the_root_document_override(tmp_path, bench_parameter, native_binding):
    from flow_native_adapters import execute

    project = project_with_parameters(tmp_path, [
        {"name": "WIDTH", "value": "4", "override": True},
    ])
    if native_binding:
        path = project / "work/flow/native_overrides.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"SYNTH_PARAMETERS": ["WIDTH=6"]}))
    tb = project / "tb_scope.v"
    header = "#(parameter WIDTH=3)" if bench_parameter else ""
    width = "WIDTH" if native_binding else "4"
    check = f"if (WIDTH != {6 if native_binding else 3}) $fatal(1, \"wrong bench binding\");" if bench_parameter else ""
    tb.write_text(f"""`timescale 1ns/1ps
module tb_scope {header};
  reg [{width}-1:0] a;
  wire [{width}-1:0] y;
  word_buffer #(.WIDTH({width})) dut(a,y);
  initial begin
    {check}
    a=0; #1; a='1; #1;
    if (y === a) $display("ORACLE_TB_DONE pass=1/1");
    else $display("ORACLE_TB_DONE pass=0/1");
    $finish;
  end
endmodule
""")
    result = execute(project, project / "simulation", {"adapter": "simulation", "top": "word_buffer",
        "rtl": [str(project / "phase2/stage1/rtl/word_buffer.sv")], "testbenches": [str(tb)]}, {})
    assert result["exit_code"] == 0, result
    assert result["metrics"]["assertion_failures"] == 0, result
