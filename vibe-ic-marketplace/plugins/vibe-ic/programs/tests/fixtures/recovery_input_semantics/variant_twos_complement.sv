module tb;
reg[2:0]a=7,b=2;wire[5:0]product;unit u(a,b,product);initial begin #1;if(product!==62)$fatal(1,"two's complement product expected62 actual%0d",product);$display("CHECKED");$finish;end
endmodule
