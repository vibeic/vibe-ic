module check;
reg[4:0]alpha=3,beta=11;wire greater,less,equal;
CompareNeutral dut(.*);
initial begin #1;$display("expected flags=100 actual=%b%b%b",greater,less,equal);
 if({greater,less,equal}!==3'b100)$fatal(1,"operand binding reversed");$finish;end
endmodule
