"""Native driver isolation and FIFO behavior of the archived RTL fixture."""
from pathlib import Path
import subprocess

import pytest

import canonical_primitive_synth as primitive
from test_public_arithmetic_and_clock_contracts import native


def fifo_rtl():
    with pytest.raises(KeyError):
        primitive.emit_rtl("async_gray_fifo")
    fixture = Path(__file__).parent / "fixtures/canonical_metadata_rtl/async_gray_fifo.sv"
    return fixture.read_text().replace("asyn_fifo", "queue_unit")



def test_gray_conversion_has_no_cross_clock_native_driver_conflict(tmp_path):
    source = tmp_path / "queue.sv"
    source.write_text(fifo_rtl())
    result = subprocess.run(
        ["yosys", "-Q", "-T", "-p",
         f"read_slang --single-unit --no-synthesis-define --top queue_unit {source}; "
         "hierarchy -check -top queue_unit; proc; check -assert"],
        capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr



def test_generated_fifo_retains_dual_clock_data_behavior(tmp_path):
    native(tmp_path, fifo_rtl(), '''`timescale 1ns/1ps
module check;
reg wclk=0,rclk=0,wrstn=1,rrstn=1,winc=0,rinc=0;
reg [4:0] wdata=0; wire wfull,rempty; wire [4:0] rdata; integer k;
always #3 wclk=~wclk;
always #5 rclk=~rclk;
queue_unit #(.WIDTH(5),.DEPTH(8)) d(wclk,rclk,wrstn,rrstn,winc,rinc,wdata,wfull,rempty,rdata);
initial begin
 #1; wrstn=0; rrstn=0; #1; if(rempty!==1 || wfull!==0) $fatal(1,"reset flags");
 wrstn=1; rrstn=1;
 for(k=0;k<5;k=k+1) begin
  @(negedge wclk); winc=1; wdata=k+9;
  @(posedge wclk); #1; if(wfull) $fatal(1,"early full");
 end
 @(negedge wclk); winc=0;
 repeat(4) @(posedge rclk);
 for(k=0;k<5;k=k+1) begin
  @(negedge rclk); if(rempty) $fatal(1,"early empty"); rinc=1;
  @(posedge rclk); #1; if(rdata!==k+9) $fatal(1,"queue data order");
 end
 @(negedge rclk); rinc=0;
 repeat(4) @(posedge rclk); #1; if(!rempty) $fatal(1,"missing empty");
 $display("CHECK_PASS"); $finish;
end endmodule''')
