module tb;
reg clk=0,reset=1;reg[2:0]data_in=0;wire[2:0]peak;unit u(clk,reset,data_in,peak);initial begin #1;clk=1;#1;clk=0;reset=0;data_in=7;#1;clk=1;#1;if(peak!==7)$fatal(1,"unsigned maximum");$display("CHECKED");$finish;end
endmodule
