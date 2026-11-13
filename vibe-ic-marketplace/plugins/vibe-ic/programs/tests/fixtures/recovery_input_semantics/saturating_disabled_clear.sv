module tb;
reg clk=0,reset=1,valid=0,up=1;wire[2:0]q;unit u(clk,reset,valid,up,q);initial begin #1;clk=1;#1;clk=0;reset=0;#1;clk=1;#1;if(q!==0)$fatal(1,"inactive clear expected0 actual%0d",q);$display("CHECKED");$finish;end
endmodule
