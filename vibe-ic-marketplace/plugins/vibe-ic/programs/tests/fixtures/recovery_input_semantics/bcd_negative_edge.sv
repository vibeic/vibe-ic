module tb;
reg clk=0,reset=1;wire[7:0]q;unit u(clk,reset,q);initial begin #1;clk=1;#1;clk=0;#1;if(q!==0)$fatal(1,"reset");reset=0;#1;clk=1;#1;if(q!==0)$fatal(1,"inactive positive edge expected0 actual%0d",q);clk=0;#1;if(q!==1)$fatal(1,"active negative edge");$display("CHECKED");$finish;end
endmodule
