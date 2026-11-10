// Directed timing case "Directed register writes and PWM edges" of
// ../../L7_TEST_DEBUG.md. Derived from ../../design_description.md: SPI
// transactions, command table, external timing and the PWM count rule.
`timescale 1ns/1ps
module directed_register_writes_and_pwm_edges;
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
integer n, c, first, period, duty;
reg [3:0] seen [0:31];
initial begin
 rst_n = 1'b0; spi_sclk = 1'b0; spi_cs_n = 1'b1; spi_mosi = 1'b0;
 #80; @(negedge clk); rst_n = 1'b1;
 // Reset release at least 200 ns before any SPI transaction; the 13 ns keeps
 // the asynchronous SPI edges off the system clock edges.
 #213;
 spi_write(7'h00, 16'd3); spi_write(7'h04, 16'd1);
 spi_write(7'h01, 16'd4); spi_write(7'h05, 16'd2);
 spi_write(7'h02, 16'd5); spi_write(7'h06, 16'd3);
 spi_write(7'h03, 16'd6); spi_write(7'h07, 16'd4);
 for (n = 0; n < 4; n = n + 1) begin
  @(negedge clk); expect_outputs(4'b0000, "low before the enable write");
 end
 spi_write(7'h08, 16'h000f);
 // Pending within eight clocks of CS rising, adopted at each period boundary.
 for (n = 0; n < 16; n = n + 1) @(negedge clk);
 for (n = 0; n < 32; n = n + 1) begin
  @(negedge clk); seen[n] = pwm_out;
 end
 for (c = 0; c < 4; c = c + 1) begin
  period = c + 3; duty = c + 1; first = -1;
  for (n = 1; n <= period && first < 0; n = n + 1)
   if (seen[n-1][c] === 1'b0 && seen[n][c] === 1'b1) first = n;
  checks = checks + 1;
  if (first < 0) begin
   errors = errors + 1;
   $display("[TB %m] FAIL: channel %0d shows no rising edge within one period", c);
  end else begin
   for (n = 0; n < 2 * period; n = n + 1) begin
    checks = checks + 1;
    if (seen[first+n][c] !== ((n % period) < duty)) begin
     errors = errors + 1;
     $display("[TB %m] FAIL: channel %0d clock %0d of period %0d duty %0d is %b", c, n, period, duty, seen[first+n][c]);
    end
   end
  end
 end
 checks = checks + 1;
 if (spi_miso !== 1'b0) begin errors = errors + 1; $display("[TB %m] FAIL: spi_miso is %b", spi_miso); end
 finish_case;
end
endmodule
