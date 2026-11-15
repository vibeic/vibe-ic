import pytest
from test_named_root_parameter_binding import project_with_parameters

@pytest.mark.parametrize('binding',['hierarchy','slang'])
def test_native_literal_without_l8_remains_supported(tmp_path,binding):
 from flow_native_adapters import Commands,formal
 project=project_with_parameters(tmp_path,[{'name':'WIDTH','value':'4','override':True}])
 (project/'phase1/generated_docs/L8_RTL_CONSTANTS.json').unlink()
 source=project/'phase2/stage1/rtl/leaf.sv'
 source.write_text("""module leaf #(parameter WIDTH=3)(input clk);
reg q=0,valid=0;
always @(posedge clk) begin q<=!q; valid<=1; if(valid) Good: assert(WIDTH==3 && q!=$past(q)); end
endmodule
""")
 script=("read_verilog -formal -sv leaf.sv\nhierarchy -top leaf -chparam WIDTH 32'd3\nprep -top leaf" if binding=='hierarchy' else
 "read_slang --single-unit --no-synthesis-define --ignore-timing -DFORMAL -GWIDTH=32'd3 --top leaf leaf.sv\nprep -top leaf")
 deck=project/'literal.sby'
 deck.write_text(f"""[options]
mode prove
depth 8
timeout 60
multiclock on
[engines]
abc pdr
[script]
{script}
[files]
{source}
""")
 directory=project/'native';directory.mkdir()
 result=formal(project,directory,{'properties':[str(deck)]},Commands(directory))
 assert result['exit_code']==0,result
 assert result['metrics']['unproved_required_properties']==0,result
