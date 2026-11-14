`timescale 1ns/1ps
// VIBEIC_ARITHMETIC_SCENARIO: {"binding": {"<project>/phase1/generated_docs/L10_TEST_CASES.json": "5b6f7fb0b1634c91bc2ce3e64ee5d4ed4e59332ee675e6b833f32d1909afb5d0", "<project>/phase1/generated_docs/L2_FRS.json": "964971fb846018324b6ddb598b2befbed1c1c394a124aca22aac78e36c8221b3", "<project>/phase1/generated_docs/L9_INTEGRATION_SPEC.json": "8102a1f3b5a41890d4141a2cf9873313402d56b92290be9ab5036461ae189104", "<project>/phase2/stage1/rtl/neutral_serial.v": "1f44b8a5913a395ae931aac1858a4d3e099a059261d7d2eeb29b9a8cdb36aa95", "<project>/plugin_output/declaration.json": "38ba33f7a93e97115f3a762a8321057f6feb1855e5e5ed736a76f3477d3a94ce"}, "case": "operand_limits", "case_sha256": "d2e9b2845abb050444a9e21bccdf756d2722aa03f69e5b750553a0325e1f5315", "comparisons": 72, "framing": {"bit_order": "LSB", "latency": 0, "latency_origin": "settled_edge_offset", "parallel_hold": "through_final_product_bit", "rearm_reset_cycles": 1, "reset_active_low": false, "settled_latency": 0, "signed": false, "transaction_rearm": "clocked_reset"}, "latency_origin": "settled_edge_offset", "observation": {"basis": "one precision tick before capturing edge", "binding": {}, "clock": "clk", "clock_period_ns": 10, "input_delays_ns": {}, "output": "p", "sample_offset_ns": 9.999, "settle_ns": 0, "top": "neutral_serial"}, "pairs": [[0, 0], [0, 1], [0, 255], [1, 0], [1, 1], [1, 255], [255, 0], [255, 1], [255, 255]], "scenario": "operand_boundaries", "schema": "vibeic.arithmetic_scenario.v1", "spec": {"clk": "clk", "declared_bit_order": "LSB", "declared_latency": 0, "operator": "&", "other_inputs": [], "parallel": "x", "parallel_is_lhs": true, "ports": [{"dir": "input", "is_parametric": false, "name": "clk", "numeric_width": 1, "raw": {"direction": "input", "name": "clk", "width": 1}}, {"dir": "input", "is_parametric": false, "name": "rst", "numeric_width": 1, "raw": {"direction": "input", "name": "rst", "width": 1}}, {"dir": "input", "is_parametric": false, "name": "x", "numeric_width": 8, "raw": {"direction": "input", "name": "x", "width": 8}}, {"dir": "input", "is_parametric": false, 
// VIBEIC_ARITHMETIC_SCENARIO: "name": "y", "numeric_width": 1, "raw": {"direction": "input", "name": "y", "width": 1}}, {"dir": "output", "is_parametric": false, "name": "p", "numeric_width": 1, "raw": {"direction": "output", "name": "p", "width": 1}}], "reset_active_low": false, "rst": "rst", "serial_in": "y", "serial_out": "p", "signed": false, "top": "neutral_serial", "topology": "serial_parallel", "width": 8}, "transactions": 9}
module non_dft_case;
localparam integer N=8, NV=9, L=0;
reg clk;
reg rst;
reg [7:0] x;
reg y;
wire p;
neutral_serial dut (.clk(clk), .rst(rst), .x(x), .y(y), .p(p));
initial clk=0; always #5 clk=~clk;
reg [N-1:0] av[0:NV-1], bv[0:NV-1], gv[0:NV-1];
integer errors=0, comparisons=0, transactions=0, held_edges=0;
integer vi,k,h,a; reg held_value;
integer pending_observers=0;
integer passed_transactions=0, prior_errors;
task automatic begin_transaction; begin
 #9.999; prior_errors=errors; pending_observers=pending_observers-1;
end endtask
task automatic observe_hold(input integer hold_index); begin
 #9.999;
 if (p !== 1'b0 && p !== 1'b1) errors=errors+1;
 if(hold_index>0 && p !== held_value) errors=errors+1;
 held_value=p; held_edges=held_edges+1;
 pending_observers=pending_observers-1;
end endtask
task automatic observe_product(input integer bit_index,input expected_bit); begin
 #9.999;
 if(bit_index>=L) begin
  if(p !== expected_bit) begin
   errors=errors+1;
   $display("FAIL: non_dft_case fixed-window bit=%0d",bit_index-L);
  end
  comparisons=comparisons+1;
 end
 if(bit_index==N+L-1) begin
  transactions=transactions+1;
  if(errors==prior_errors) passed_transactions=passed_transactions+1;
 end
 pending_observers=pending_observers-1;
end endtask
task clear_state(input integer holds); begin
 wait(pending_observers==0); @(negedge clk);
 rst=1'b1; y=0; x=0;
 for(h=0;h<holds;h=h+1) begin
  @(posedge clk);
  pending_observers=pending_observers+1;
  fork observe_hold(h); join_none
  @(negedge clk);
 end
 rst=1'b0;
end endtask
task compare_transaction(input integer v,input integer reset_first,input integer pulse); begin
 pending_observers=pending_observers+1;
 fork begin_transaction(); join_none
 if(reset_first) clear_state(1);
 x=av[v];
 for(k=0;k<N+L;k=k+1) begin
  y=(k<N) ? bv[v][k] : 0;
  if(pulse>0 && k==pulse) begin rst=1'b1; #1; rst=1'b0; #1; end
  @(posedge clk);
  pending_observers=pending_observers+1;
  fork observe_product(k,gv[v][k-L]); join_none
  @(negedge clk);
 end
end endtask
task interrupted(input integer v,input integer position,input integer holds); begin
 x=~av[v];
 for(a=0;a<position;a=a+1) begin
  y=~bv[v][a];
  @(posedge clk); @(negedge clk);
 end
 clear_state(holds); compare_transaction(v,0,0);
end endtask
initial begin
 rst=0;
 x=0;
 y=0;
 rst=1'b1;
 av[0]=8'd0; bv[0]=8'd0; gv[0]=8'd0;
 av[1]=8'd0; bv[1]=8'd1; gv[1]=8'd0;
 av[2]=8'd0; bv[2]=8'd255; gv[2]=8'd0;
 av[3]=8'd1; bv[3]=8'd0; gv[3]=8'd0;
 av[4]=8'd1; bv[4]=8'd1; gv[4]=8'd1;
 av[5]=8'd1; bv[5]=8'd255; gv[5]=8'd1;
 av[6]=8'd255; bv[6]=8'd0; gv[6]=8'd0;
 av[7]=8'd255; bv[7]=8'd1; gv[7]=8'd1;
 av[8]=8'd255; bv[8]=8'd255; gv[8]=8'd255;
 @(negedge clk); clear_state(1);
 for(vi=0;vi<NV;vi=vi+1) begin
 compare_transaction(vi,1,0);
 end
 wait(pending_observers==0);
$display("ARITH_SCENARIO_DONE transactions=%0d comparisons=%0d errors=%0d held_edges=%0d", transactions,comparisons,errors,held_edges);
 if(errors) $fatal(1,"FAIL: non_dft_case scenario comparator");
 $display("[TB non_dft_case] PASS: declared arithmetic scenario");
$finish;
end endmodule
