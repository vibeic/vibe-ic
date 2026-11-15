module tb;
reg clk=0,reset=1;reg[2:0]a=0,b=0;wire[5:0]acc;unit u(clk,reset,a,b,acc);initial begin #1;clk=1;#1;clk=0;reset=0;a=7;b=2;#1;clk=1;#1;if(acc!==62)$fatal(1,"MAC expected62 actual%0d",acc);$display("CHECKED");$finish;end
endmodule
