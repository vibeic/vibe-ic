module check;
reg clk=0,load=0,ena=0,amount=0;reg[5:0]data=37;wire[5:0]q;
ShiftNeutral dut(.*);
initial begin #1;clk=1;#1;$display("active-low load expected=37 actual=%d",q);
 if(q!==37)$fatal(1,"input load polarity violated");$finish;end
endmodule
