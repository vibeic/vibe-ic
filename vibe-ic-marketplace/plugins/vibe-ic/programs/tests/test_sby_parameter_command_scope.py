import re

import pytest

from test_named_root_parameter_binding import project_with_parameters


def test_absent_l8_preserves_native_binding_without_root_probe(tmp_path, monkeypatch):
    import flow_config

    project = project_with_parameters(tmp_path, [])
    (project / 'phase1/generated_docs/L8_RTL_CONSTANTS.json').unlink()
    (project / 'phase1/generated_docs/L9_INTEGRATION_SPEC.json').unlink()
    def unexpected(*args, **kwargs):
        raise AssertionError('parameter lookup must not execute root hierarchy without an L8 document')
    monkeypatch.setattr(flow_config, '_authored_rtl_top', unexpected)
    assert flow_config.design_parameters(project, {'SYNTH_PARAMETERS': ['WIDTH=6']}) == {'WIDTH': '6'}


def test_one_native_deck_keeps_each_task_top_binding(tmp_path):
    from flow_native_adapters import Commands, formal

    project = project_with_parameters(tmp_path, [{'name': 'WIDTH', 'value': '4', 'override': True}])
    source = project / 'phase2/stage1/rtl/word_buffer.sv'
    source.write_text('''module word_buffer #(parameter WIDTH=8)(input clk);
reg q=0, valid=0;
always @(posedge clk) begin
 q <= !q; valid <= 1;
 if (valid) Good: assert(WIDTH == 4 && q != $past(q));
end
endmodule
module leaf(input clk);
reg q=0, valid=0;
always @(posedge clk) begin
 q <= !q; valid <= 1;
 if (valid) Good: assert(q != $past(q));
end
endmodule
''')
    deck = project / 'scopes.sby'
    deck.write_text(f'''[tasks]
root
child
[options]
mode prove
depth 8
timeout 60
multiclock on
[engines]
abc pdr
[script]
read_verilog -formal -sv word_buffer.sv
root: prep -top word_buffer
child: hierarchy -check -top leaf
child: prep -top leaf
[files]
{source}
''')
    directory = project / 'native'
    directory.mkdir()
    result = formal(project, directory, {'properties': [str(deck)]}, Commands(directory))
    assert result['exit_code'] == 0, result
    assert result['metrics']['unproved_required_properties'] == 0, result
    assert (directory / 'proof_1_1/status').read_text().startswith('PASS')
    assert (directory / 'proof_1_2/status').read_text().startswith('PASS')


def test_slang_binding_uses_its_own_explicit_top():
    from formal_property_run import bind_sby_parameters

    selected = []
    def parameters(top):
        selected.append(top)
        return {'WIDTH': '4'} if top == 'word_buffer' else {}
    body = '''[script]
root: read_slang --top word_buffer root.sv
child: read_slang --top leaf leaf.sv
root: prep -top word_buffer
child: prep -top leaf
[files]
root.sv
leaf.sv
'''
    result = bind_sby_parameters(body, parameters)
    assert 'root: read_slang -GWIDTH=4 --top word_buffer' in result
    assert 'child: read_slang --top leaf' in result
    assert 'chparam' not in result
    assert 'leaf' in selected


def test_native_auto_top_does_not_guess_a_documented_root():
    from formal_property_run import bind_sby_parameters

    selected = []
    body = "[script]\nread_verilog -formal leaf.v\n{command}\n[files]\nleaf.v\n"
    def parameters(top):
        selected.append(top)
        return {"WIDTH": "4"}
    assert bind_sby_parameters(body, parameters) == body
    assert selected == []


@pytest.mark.parametrize("command", ["prep -auto-top", "flatten\ncheck"])
def test_native_binding_without_a_selected_top_keeps_the_existing_refusal(tmp_path, command):
    import json
    from flow_native_adapters import Commands, formal

    project = project_with_parameters(tmp_path, [])
    runtime = project / "work/flow"
    runtime.mkdir(parents=True)
    (runtime / "native_overrides.json").write_text(json.dumps({"SYNTH_PARAMETERS": ["WIDTH=6"]}))
    leaf = project / "phase2/stage1/rtl/leaf.v"
    leaf.write_text("module leaf(input clk); reg q=0; always @(posedge clk) q<=!q; endmodule")
    deck = project / "leaf.sby"
    deck.write_text(f"[options]\nmode prove\n[engines]\nabc pdr\n[script]\nread_verilog -formal leaf.v\n{command}\n[files]\n{leaf}\n")
    directory = project / "native"
    directory.mkdir()
    with pytest.raises(FileNotFoundError, match="explicit top"):
        formal(project, directory, {"properties": [str(deck)]}, Commands(directory))


def test_multiple_child_decks_do_not_reuse_status_paths_as_native_parameters(tmp_path):
    from flow_native_adapters import Commands, formal

    project = project_with_parameters(tmp_path, [{"name": "WIDTH", "value": "4", "override": True}])
    leaf = project / "phase2/stage1/rtl/leaf.v"
    leaf.write_text("""module leaf(input clk);
reg q=0, valid=0;
always @(posedge clk) begin
 q<=!q; valid<=1;
 if(valid) Good: assert(q != $past(q));
end
endmodule
""")
    decks = []
    for index, command in enumerate(["prep -top leaf", "prep -auto-top"]):
        deck = project / f"child{index}.sby"
        deck.write_text(f"[options]\nmode prove\ndepth 8\ntimeout 60\nmulticlock on\n[engines]\nabc pdr\n[script]\nread_verilog -formal -sv leaf.v\n{command}\n[files]\n{leaf}\n")
        decks.append(str(deck))
    directory = project / "native"
    directory.mkdir()
    result = formal(project, directory, {"properties": decks}, Commands(directory))
    assert result["exit_code"] == 0, result
    assert result["metrics"]["unproved_required_properties"] == 0, result


@pytest.mark.parametrize("hierarchy", [
    "hierarchy -top word_buffer",
    "root: hierarchy -top word_buffer\nchild: hierarchy -top word_buffer",
    "selected: hierarchy -top word_buffer",
])
def test_parameter_binding_survives_flatten_before_final_prep(tmp_path, hierarchy):
    from flow_native_adapters import Commands, formal

    project = project_with_parameters(tmp_path, [{"name": "WIDTH", "value": "4", "override": True}])
    source = project / "phase2/stage1/rtl/word_buffer.sv"
    source.write_text("""module word_buffer #(parameter WIDTH=8)(input clk);
leaf #(.WIDTH(WIDTH)) dut(clk);
endmodule
module leaf #(parameter WIDTH=8)(input clk);
reg q=0, valid=0;
always @(posedge clk) begin
 q<=!q; valid<=1;
 if(valid) Good: assert(WIDTH==4 && q!=$past(q));
end
endmodule
""")
    deck = project / "flattened.sby"
    deck.write_text(f"""[tasks]
root selected
child selected
[options]
mode prove
depth 8
timeout 60
multiclock on
[engines]
abc pdr
[script]
read_verilog -formal -sv word_buffer.sv
{hierarchy}
proc
flatten
opt -fast
prep -top word_buffer
[files]
{source}
""")
    directory = project / "native"
    directory.mkdir()
    result = formal(project, directory, {"properties": [str(deck)]}, Commands(directory))
    assert result["exit_code"] == 0, result
    assert result["metrics"]["unproved_required_properties"] == 0, result
    for index in (1, 2):
        assert (directory / f"proof_1_{index}/status").read_text().startswith("PASS")


def test_parameter_binding_is_restored_after_explicit_design_reload(tmp_path):
    from flow_native_adapters import Commands, formal

    project = project_with_parameters(tmp_path, [{"name": "WIDTH", "value": "4", "override": True}])
    source = project / "phase2/stage1/rtl/word_buffer.sv"
    source.write_text("""module word_buffer #(parameter WIDTH=8)(input clk);
reg valid=0;
always @(posedge clk) begin
 valid<=1;
 if(valid) Good: assert(WIDTH==4);
end
endmodule
""")
    deck = project / "reload.sby"
    deck.write_text(f"""[options]
mode prove
depth 8
timeout 60
multiclock on
[engines]
abc pdr
[script]
read_verilog -formal -sv word_buffer.sv
prep -top word_buffer
design -reset
read_verilog -formal -sv word_buffer.sv
prep -top word_buffer
[files]
{source}
""")
    directory = project / "native"
    directory.mkdir()
    result = formal(project, directory, {"properties": [str(deck)]}, Commands(directory))
    assert result["exit_code"] == 0, result
    assert result["metrics"]["unproved_required_properties"] == 0, result
    assert (directory / "proof_1_1/status").read_text().startswith("PASS")


@pytest.mark.parametrize("selected", [3, 5])
def test_selected_parameter_survives_authored_chparam(tmp_path, selected):
    from flow_native_adapters import Commands, formal

    project = project_with_parameters(tmp_path, [{"name": "WIDTH", "value": str(selected), "override": True}])
    source = project / "phase2/stage1/rtl/word_buffer.sv"
    source.write_text("""module word_buffer #(parameter WIDTH=8)(input clk);
reg [7:0] q=0;
reg valid=0;
always @(posedge clk) begin
 q<=q+WIDTH; valid<=1;
 if(valid) Good: assert(q==($past(q)+8'd3));
end
endmodule
""")
    write = "chparam -set WIDTH 3 word_buffer\n"
    script = "read_verilog -formal -sv word_buffer.sv\nhierarchy -check -top word_buffer\n"
    script += write
    script += "proc\nopt -fast\nprep -top word_buffer\n"
    deck = project / "conflict.sby"
    deck.write_text(f"""[tasks]
p proof
b bounded
[options]
proof: mode prove
bounded: mode bmc
depth 8
timeout 60
multiclock on
[engines]
proof: abc pdr
bounded: abc bmc3
[script]
{script}[files]
{source}
""")
    directory = project / "native"
    directory.mkdir()
    result = formal(project, directory, {"properties": [str(deck)]}, Commands(directory))
    for index in (1, 2):
        proof = directory / f"proof_1_{index}"
        model = (proof / "model/design.il").read_text()
        actual = int(re.search(r"^  parameter \\WIDTH (\d+)$", model, re.M)[1])
        status = (proof / "status").read_text().strip()
        if selected == 3:
            assert status.startswith("PASS"), result
        else:
            assert not (actual != selected and status.startswith("PASS") and result["exit_code"] == 0), result
            if actual != selected:
                assert result["native_steps"][index - 1]["status"] == "NOT_MEASURED", result
                assert "unproved_required_properties" not in result["metrics"], result
    if selected == 3:
        assert result["exit_code"] == 0, result
    else:
        assert result["exit_code"] != 0, result


@pytest.mark.parametrize("late_write", [False, True])
def test_native_slang_keeps_selected_parameter_proof(tmp_path, late_write):
    from flow_native_adapters import Commands, formal

    project = project_with_parameters(tmp_path, [{"name": "WIDTH", "value": "4", "override": True}])
    source = project / "phase2/stage1/rtl/word_buffer.sv"
    source.write_text("""module word_buffer #(parameter WIDTH=8)(input clk);
reg [7:0] q=0;
reg valid=0;
always @(posedge clk) begin
 q<=q+WIDTH; valid<=1;
 if(valid) Good: assert(q==($past(q)+8'dSTEP));
end
endmodule
""".replace("STEP", "3" if late_write else "4"))
    write = "chparam -set WIDTH 3 word_buffer\n" if late_write else ""
    deck = project / "slang.sby"
    deck.write_text(f"""[options]
mode prove
depth 8
timeout 60
multiclock on
[engines]
abc pdr
[script]
read_slang --single-unit --no-synthesis-define -DFORMAL --top word_buffer word_buffer.sv
{write}prep -top word_buffer
[files]
{source}
""")
    directory = project / "native"
    directory.mkdir()
    result = formal(project, directory, {"properties": [str(deck)]}, Commands(directory))
    if late_write:
        assert result["exit_code"] != 0, result
        assert result["metrics"].get("unproved_required_properties") != 0, result
    else:
        assert result["exit_code"] == 0, result
        assert result["metrics"]["unproved_required_properties"] == 0, result
        assert (directory / "proof_1_1/status").read_text().startswith("PASS")
