module tb;
reg[3:0]a=1,b=3;wire[3:0]result;unit u(a,b,result);initial begin #1;if(result!==2)$fatal(1,"b-a expected2 actual%0d",result);$display("CHECKED");$finish;end
endmodule
