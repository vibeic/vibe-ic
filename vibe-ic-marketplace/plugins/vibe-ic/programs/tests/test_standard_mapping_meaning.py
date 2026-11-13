import subprocess

import mux_compare_synth as generator


ORDERED = """An unsigned combinational comparator of two unsigned 3-bit values beta and alpha.
Outputs greater, less and equal report the standard greater/less/equal relations.
module OrderUnit(input [2:0] alpha, input [2:0] beta, output greater, output less, output equal);
"""


def emit(text):
    return generator.solve({"input":{"prompt":text,"context":{}}})


def simulate(tmp_path, rtl, body):
    assert rtl is not None
    source, binary = tmp_path/'unit.sv', tmp_path/'unit.vvp'
    source.write_text(rtl+'\nmodule probe;\n'+body+'\nendmodule\n')
    compile_result=subprocess.run(['iverilog','-g2012','-s','probe','-o',str(binary),str(source)],capture_output=True,text=True)
    assert compile_result.returncode==0, compile_result.stderr
    run=subprocess.run(['vvp',str(binary)],capture_output=True,text=True)
    assert run.returncode==0, run.stdout+run.stderr
    assert 'SOURCE_MEANING=PASS' in run.stdout


FLAGS = """reg [2:0] alpha=1,beta=6;wire greater,less,equal;
OrderUnit dut(.*);
initial begin #1;if({greater,less,equal}!==3'b100)$fatal;
$display("SOURCE_MEANING=PASS");$finish;end"""


def test_body_operand_order_overrides_header_order_natively(tmp_path):
    simulate(tmp_path,emit(ORDERED),FLAGS)


def test_symbolic_binding_overrides_standard_order_and_conflicts_decline(tmp_path):
    text=ORDERED.replace('values beta and alpha','values alpha and beta')
    text+='\ngreater=(beta>alpha);less=(beta<alpha);equal=(alpha==beta);\n'
    simulate(tmp_path,emit(text),FLAGS)
    assert emit(text+'greater=(alpha>beta);\n') is None
    assert emit(ORDERED.replace('values beta and alpha','values alpha and beta')+'\nCompare beta with alpha.\n') is None
    unknown_enable=ORDERED.replace('input [2:0] alpha,','input enable,input [2:0] alpha,')
    assert emit(unknown_enable) is None


def demux_prompt(names):
    return ('A standard 1-to-8 demultiplexer routes its 5-bit payload by the 3-bit selector pick.\n'
            'Channels: '+', '.join(names)+'.\n'
            'module NumberUnit(input [4:0] payload,input [2:0] pick,'+
            ','.join('output [4:0] '+name for name in names)+');\n')


def test_numbered_demux_uses_channel_index_with_scrambled_header_natively(tmp_path):
    names=['lane5','lane2','lane7','lane0','lane6','lane1','lane4','lane3']
    body='reg [4:0] payload=19;reg [2:0] pick;integer index;\n'
    body+='\n'.join('wire [4:0] lane'+str(index)+';' for index in range(8))
    body+='\nNumberUnit dut(.*);initial begin for(index=0;index<8;index=index+1)begin pick=index;#1;\n'
    body+='\n'.join(f"if(lane{index}!==((pick=={index})?payload:5'd0))$fatal;" for index in range(8))
    body+='\nend $display("SOURCE_MEANING=PASS");$finish;end'
    simulate(tmp_path,emit(demux_prompt(names)),body)


def test_unnumbered_or_duplicate_demux_channels_do_not_gain_an_index():
    assert emit(demux_prompt(['amber','birch','cedar','dune','elm','fern','gale','heath'])) is None
    assert emit(demux_prompt(['lane0','lane00','lane2','lane3','lane4','lane5','lane6','lane7'])) is None
