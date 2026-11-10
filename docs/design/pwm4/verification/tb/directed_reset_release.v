// Directed timing case "Directed reset release" of ../../L7_TEST_DEBUG.md.
// Derived from ../../design_description.md: reset behaviour and reset timing.
`timescale 1ns/1ps
module directed_reset_release;
reg clk;
reg rst_n;
reg spi_sclk;
reg spi_cs_n;
reg spi_mosi;
wire spi_miso;
wire [3:0] pwm_out;
chip_top dut (.clk(clk), .rst_n(rst_n), .spi_sclk(spi_sclk), .spi_cs_n(spi_cs_n), .spi_mosi(spi_mosi), .spi_miso(spi_miso), .pwm_out(pwm_out));
initial clk=0; always #20 clk=~clk;
integer errors=0, checks=0;
integer b;
// One complete 24-bit write frame at 1 MHz: CS low 500 ns before the first
// rising SCLK, MOSI changes on falling SCLK, CS high 500 ns after the last
// falling edge, 1000 ns high before the next frame.
task spi_write(input [6:0] address, input [15:0] value);
 reg [23:0] frame;
 begin
  frame = {1'b1, address, value};
  spi_cs_n = 1'b0;
  spi_mosi = frame[23];
  #500;
  for (b = 23; b >= 0; b = b - 1) begin
   spi_mosi = frame[b];
   spi_sclk = 1'b1; #500;
   spi_sclk = 1'b0; #500;
  end
  spi_cs_n = 1'b1;
  spi_mosi = 1'b0;
  #1000;
 end
endtask
task expect_outputs(input [3:0] value, input [8*40-1:0] what);
 begin
  checks = checks + 1;
  if (pwm_out !== value || spi_miso !== 1'b0) begin
   errors = errors + 1;
   $display("[TB %m] FAIL: %0s: pwm_out=%b spi_miso=%b at %0t", what, pwm_out, spi_miso, $time);
  end
 end
endtask
task finish_case;
 begin
  if (errors == 0) $display("[TB %m] PASS");
  $display("ORACLE_TB_DONE pass=%0d/%0d", checks - errors, checks);
  $finish;
 end
endtask
initial begin #2000000; $display("[TB %m] FAIL: timeout"); $display("ORACLE_TB_DONE pass=0/1"); $finish; end
integer n;
initial begin
 rst_n = 1'b0; spi_sclk = 1'b0; spi_cs_n = 1'b1; spi_mosi = 1'b0;
 // At least two system clock periods of reset; outputs settle within one.
 #40; expect_outputs(4'b0000, "low after 40 ns of reset");
 #40; expect_outputs(4'b0000, "low after 80 ns of reset");
 // Release halfway between rising clock edges: 20 ns before and after one.
 @(negedge clk); rst_n = 1'b1;
 for (n = 0; n < 8; n = n + 1) begin
  @(negedge clk); expect_outputs(4'b0000, "low after release without writes");
 end
 finish_case;
end
endmodule
