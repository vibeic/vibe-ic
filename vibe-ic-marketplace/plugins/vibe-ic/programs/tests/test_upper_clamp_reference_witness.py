"""A one-sided output clamp requires real interior/overflow/hold samples."""
import pytest
from spec_coverage_check import run

RTL = """module accumulator(input clk,reset,output reg [7:0] result);
always @(posedge clk or posedge reset) begin
if(reset) result <= 0;
else if(result < 8'hff) begin
if(result > 8'hf5) result<=8'hff;
else result<=result+10;
end end endmodule"""
SPEC = "If result exceeds the 8-bit maximum (8'hFF), it saturates at this maximum value, preventing overflow."
TB = """module tb;
reg clk=0,reset=0; wire [7:0] result; reg [15:0] n,raw;reg [7:0] want;
accumulator dut(clk,reset,result);
always #5 clk=~clk;
initial begin
#1;reset=1;#1; reset=0;
for(n=1;n<=30;n=n+1)begin
@(posedge clk); raw=n*10;
if(raw>16'hff)want=8'hff;else want=raw[7:0];
#1;if(result!==want)begin $display("FAIL");$fatal(1);end
end
$finish;
end endmodule"""

def covered(tb, spec=SPEC, rtl=RTL):
    d=run({"user_prompt":spec},rtl,tb,None,True)
    items=d["items"] if isinstance(d,dict) else d
    assert items
    return next(x['covered'] if isinstance(x,dict) else x.covered for x in items if (x['kind'] if isinstance(x,dict) else x.kind)=='saturation')

def test_real_monotone_upper_clamp():
    assert covered(TB)

@pytest.mark.parametrize("tb", [
    TB.replace("n<=30","n<=25"), # never overflow
    TB.replace("n<=30","n<=26"), # no sustained clamp
    TB.replace("raw=n*10","raw=n"), # never cross
    TB.replace("reg [15:0] n,raw","reg [7:0] n,raw"), # raw arithmetic wraps
    TB.replace("$fatal(1);","$display(\"ignore\");"),
    TB.replace("if(result!==want)","if(want!==want)"),
    TB.replace("for(n=1;","force result=8'hff;for(n=1;"),
    TB.replace("for(n=1;","$finish;reset=0;for(n=1;"),
    TB.replace("#1;if(result", "#11;if(result"),
    TB.replace("initial begin","assign raw=16'hffff;initial begin"),
    TB.replace("reg [15:0] n,raw","reg signed [15:0] n,raw"),
    TB.replace("for(n=1;","if(0)begin for(n=1;").replace("$finish;","end $finish;"),
])
def test_no_unmeasured_or_unbound_clamp(tb):
    assert not covered(tb)
