"""A slang-realized top flattened into a harness is still the proof subject."""

import pytest

from formal_property_run import sby_parameter_binding

SLANG_SNAPSHOT = """module \\core
  wire input 1 \\clk
end
"""


def final_model(module, not_derived):
    return f"""module \\harness
  attribute \\module "{module}"
  attribute \\cell_src "harness.sv:4.5-4.30"
  attribute \\cell_module_not_derived {not_derived}
  cell $scopeinfo \\dut
    parameter \\TYPE "module"
  end
end
"""


SCRIPT = "[script]\nread_slang -GWIDTH=4 --single-unit --top core core.sv\nread_verilog -formal harness.sv\n"


def write(output, final, snapshot=SLANG_SNAPSHOT, name="selected_parameters_slang_1.il", script=SCRIPT):
    model = output / "model"
    model.mkdir(parents=True)
    (output / "config.sby").write_text(script)
    (model / name).write_text(snapshot)
    (model / "parameter_values.il").write_text(final)


def test_flattened_realized_top_is_retained(tmp_path):
    write(tmp_path, final_model("core", 1))
    binding = sby_parameter_binding(tmp_path, {"core": {"WIDTH": "4"}})
    assert binding["matched"], binding
    assert binding["realized_parameters"] == {"core": ["WIDTH"]}


@pytest.mark.parametrize("module,not_derived", [("other", 1), ("core", 0)])
def test_flattened_scope_must_name_the_underived_top(tmp_path, module, not_derived):
    write(tmp_path, final_model(module, not_derived))
    assert not sby_parameter_binding(tmp_path, {"core": {"WIDTH": "4"}})["matched"]


@pytest.mark.parametrize("script", [
    SCRIPT.replace("-GWIDTH=4", "-GWIDTH=3"),          # wrong value
    SCRIPT.replace("-GWIDTH=4 ", ""),                   # value never passed
    SCRIPT.replace("--top core", "--top other"),        # elaborated another top
    "",                                                 # no executed script
])
def test_flattened_scope_needs_the_recorded_frontend_values(tmp_path, script):
    write(tmp_path, final_model("core", 1), script=script)
    assert not sby_parameter_binding(tmp_path, {"core": {"WIDTH": "4"}})["matched"]


def test_flattened_top_with_recorded_values_still_needs_its_module(tmp_path):
    # Values chparam'd onto an RTLIL module must be read back; a scope name is not a value.
    snapshot = "module \\core\n  parameter \\WIDTH 4\nend\n"
    write(tmp_path, final_model("core", 1), snapshot, "selected_parameters_rtlil_1.il")
    assert not sby_parameter_binding(tmp_path, {"core": {"WIDTH": "4"}})["matched"]


def test_unflattened_realized_top_unchanged(tmp_path):
    write(tmp_path, SLANG_SNAPSHOT)
    assert sby_parameter_binding(tmp_path, {"core": {"WIDTH": "4"}})["matched"]
    write_missing = tmp_path / "missing"
    write(write_missing, "module \\harness\nend\n")
    assert not sby_parameter_binding(write_missing, {"core": {"WIDTH": "4"}})["matched"]


def test_native_slang_top_flattened_into_harness_keeps_its_proof(tmp_path):
    """The CDC protocol deck shape: slang realizes the top, a harness flattens it."""
    from flow_native_adapters import Commands, formal
    from test_named_root_parameter_binding import project_with_parameters

    project = project_with_parameters(tmp_path, [{"name": "WIDTH", "value": "4", "override": True}])
    source = project / "phase2/stage1/rtl/word_buffer.sv"
    source.write_text("""module word_buffer #(parameter WIDTH=8)(input clk, output reg [7:0] q);
initial q = 0;
always @(posedge clk) q <= q + WIDTH;
endmodule
""")
    harness = project / "harness.sv"
    harness.write_text("""module harness(input clk);
wire [7:0] q;
word_buffer dut(.clk(clk), .q(q));
reg [1:0] seen = 0;
always @(posedge clk) begin
 seen <= {seen[0], 1'b1};
 // Holds only for the selected WIDTH=4 (bit 2 toggles); the default 8 never sets it.
 if (seen[1]) Good: assert(q[1:0] == 2'd0 && q[2] != $past(q[2]));
end
endmodule
""")
    deck = project / "flattened_slang.sby"
    deck.write_text(f"""[options]
mode prove
depth 8
multiclock on
[engines]
abc --keep-going pdr
[script]
read_slang --single-unit --no-synthesis-define -DFORMAL --top word_buffer word_buffer.sv
read_verilog -formal harness.sv
hierarchy -top harness
proc
flatten
opt -fast
prep -top harness
[files]
{source}
{harness}
""")
    directory = project / "native"
    directory.mkdir()
    result = formal(project, directory, {"properties": [str(deck)]}, Commands(directory))
    assert result["exit_code"] == 0, result
    assert result["metrics"]["unproved_required_properties"] == 0, result
    assert not any(row.get("parameter_binding") for row in result["native_steps"]), result
