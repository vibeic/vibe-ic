from pathlib import Path

from test_named_root_parameter_binding import project_with_parameters


def test_supplied_child_deck_controls_its_actual_top(tmp_path):
    from flow_native_adapters import Commands, formal

    project = project_with_parameters(tmp_path, [
        {"name": "WIDTH", "value": "4", "override": True},
    ])
    leaf = project / "phase2/stage1/rtl/leaf.v"
    leaf.write_text("""module leaf(input clk);
  reg q = 0;
  reg valid = 0;
  always @(posedge clk) begin
    q <= !q;
    valid <= 1;
    if (valid) Good: assert(q != $past(q));
  end
endmodule
""")
    deck = project / "leaf.sby"
    deck.write_text(f"""[options]
mode prove
depth 8
timeout 60
multiclock on

[engines]
abc pdr

[script]
read_verilog -formal -sv leaf.v
prep -top leaf

[files]
{leaf}
""")
    directory = project / "child_proof"
    directory.mkdir()
    result = formal(project, directory, {"properties": [str(deck)]}, Commands(directory))
    logs = "\n".join(Path(path).read_text(errors="replace") for path in result["reports"]
                     if Path(path).suffix == ".log" and Path(path).is_file())
    print("OWN_CHILD_SBY", result)
    assert result["exit_code"] == 0, logs or result
    assert result["metrics"]["unproved_required_properties"] == 0, result
