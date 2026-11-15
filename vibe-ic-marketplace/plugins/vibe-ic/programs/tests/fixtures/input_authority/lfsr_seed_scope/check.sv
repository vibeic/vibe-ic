module tb;
reg clk=0,reset=1;wire [6:0] q;
feedback_unit dut(clk,reset,q);
task tick;begin #2;clk=1;#1;clk=0;#1;end endtask
initial begin
 tick;
 if(q!==7'd1)begin $display("SEED_FAIL expected=01 actual=%02h",q);$fatal(1,"explicit reset seed ignored");end
 reset=0;tick;if(q!==7'd72)$fatal(1,"mask/shift update");
 tick;if(q!==7'd36)$fatal(1,"right-shift update");
 $display("SEED_PASS");$finish;
end
endmodule
