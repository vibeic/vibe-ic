module check;
reg clk=0,reset=1;reg[4:3]sense=0;wire valve,rise_seen;
LevelNeutral dut(.*);
task tick;begin #1;clk=1;#1;clk=0;end endtask
initial begin tick;reset=0;sense=1;tick;
 if(rise_seen!==1)$fatal(1,"upward setup");sense=0;tick;
 $display("downward to Lower expected=0 actual=%b",rise_seen);
 if(rise_seen!==0)$fatal(1,"reset value was applied outside reset");$finish;end
endmodule
