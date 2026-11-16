from sdf_gate_sim import verilog_model_closure


def test_declared_model_precedes_an_earlier_directory_sibling(tmp_path):
    installed = tmp_path / "installed"
    installed.mkdir()
    core = installed / "core.v"
    core.write_text("module core(input A, output Y); assign Y=A; endmodule\n")
    stale = installed / "pad.v"
    stale.write_text("module pad(input A, output Y); assign Y=A; endmodule\n")
    override = tmp_path / "pad.v"
    override.write_text("module pad(input A, input B, output Y); assign Y=A|B; endmodule\n")
    result = verilog_model_closure([core, override], {"core", "pad"})
    assert result["files"] == [str(core), str(override)]
    assert result["unresolved"] == []
    assert result["clashes"] == []
