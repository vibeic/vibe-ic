"""Native data/valid pipeline alignment."""
import subprocess

import pytest

import deterministic_emit_chain as chain


def _native(tmp_path, rtl, testbench):
    design = tmp_path / "design.sv"
    test = tmp_path / "check.sv"
    executable = tmp_path / "simulation"
    design.write_text(rtl)
    test.write_text(testbench)
    result = subprocess.run(
        ["iverilog", "-g2012", "-s", "check", "-o", str(executable),
         str(design), str(test)], capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr
    result = subprocess.run(["vvp", str(executable)], capture_output=True,
                            text=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "CHECK_PASS" in result.stdout



@pytest.mark.parametrize("width", [3, 9])
def test_pipeline_valid_identifies_the_accepted_sum(tmp_path, width):
    prompt = f"""Module name:
    sum_stream
Implement a pipelined adder. Several registers synchronize the input enable.
The output enable indicates availability of the corresponding accepted sum.
Input ports:
    clock: Clock input.
    rst_n: Active low asynchronous reset.
    input_enable: Input enable.
    left: {width}-bit operand.
    right: {width}-bit operand.
Output ports:
    total: {width + 1}-bit sum.
    out_en: Output enable.
"""
    kind, rtl, rejected = chain.try_emit_ex(prompt, top="sum_stream")
    assert kind == "general_synth" and rtl, rejected
    _native(tmp_path, rtl, f"""module check;
localparam W={width};
reg clock=0, rst_n=1, input_enable=0;
reg [W-1:0] left=0, right=0;
wire [W:0] total;
wire out_en;
sum_stream dut(clock,rst_n,input_enable,left,right,total,out_en);
always #5 clock=~clock;
reg [W:0] expected[0:127];
integer written=0, read=0, i;
task step(input [W-1:0] a,b,input accept);
begin
 @(negedge clock); left=a; right=b; input_enable=accept;
 @(posedge clock);
 if(accept) begin expected[written]={{1'b0,a}}+{{1'b0,b}}; written=written+1; end
 #1;
 if(out_en) begin
  if(read>=written) $fatal(1,"valid without accepted input");
  if(total!==expected[read])
   $fatal(1,"valid/data mismatch got=%d expected=%d",total,expected[read]);
  read=read+1;
 end
end endtask
initial begin
 #1; rst_n=0; #1;
 if(out_en!==0 || total!==0) $fatal(1,"reset did not clear outputs");
 rst_n=1;
 for(i=0;i<32;i=i+1) step(i,i*3+1,(i%5!=1 && i%5!=2));
 repeat(12) step(1,2,0);
 if(read!=written) $fatal(1,"missing accepted sums");
 step(1,1,1);
 @(negedge clock); rst_n=0; #1;
 if(out_en!==0 || total!==0) $fatal(1,"asynchronous reset failed");
 written=0; read=0; input_enable=0; rst_n=1;
 step(2,3,1); step(1,1,0); step(0,1,1);
 repeat(12) step(0,0,0);
 if(read!=written) $fatal(1,"post-reset sum lost");
 $display("CHECK_PASS"); $finish;
end endmodule
""")
