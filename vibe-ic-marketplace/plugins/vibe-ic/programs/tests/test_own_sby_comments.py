import pytest
from test_named_root_parameter_binding import project_with_parameters

@pytest.mark.parametrize('binding',['hierarchy','slang'])
def test_native_comment_does_not_select_project_root(tmp_path,binding):
 from flow_native_adapters import Commands,formal
 project=project_with_parameters(tmp_path,[{'name':'WIDTH','value':'4','override':True}])
 source=project/'phase2/stage1/rtl/leaf.sv'
 source.write_text("""module leaf #(parameter WIDTH=3)(input clk);
reg q=0,valid=0;
always @(posedge clk) begin q<=!q; valid<=1; if(valid) Good: assert(WIDTH==3 && q!=$past(q)); end
endmodule
""")
 script=("read_verilog -formal -sv leaf.sv\nprep -auto-top # -top word_buffer" if binding=='hierarchy' else
 "read_slang --single-unit --no-synthesis-define --ignore-timing -DFORMAL leaf.sv # --top word_buffer\nprep -top leaf")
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
