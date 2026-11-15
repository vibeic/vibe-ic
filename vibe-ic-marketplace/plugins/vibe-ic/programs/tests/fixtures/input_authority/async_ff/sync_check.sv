module tb;
reg clk=0,rst=0,d=1;wire q;
temporal_unit dut(clk,rst,d,q);
task tick;begin #2;clk=1;#1;clk=0;#1;end endtask
initial begin
 tick;if(q!==1)$fatal(1,"data prime");
 rst=1;#1;
 if(q!==1)$fatal(1,"sync reset changed outside edge");tick;if(q!==0)$fatal(1,"sync reset not applied");
 $display("ASYNC_PASS");$finish;
end
endmodule
