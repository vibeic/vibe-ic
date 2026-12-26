"""Neutral isolated RAM interface and explicitly stated invalid-address behavior."""
import re
from pathlib import Path
import shutil
import subprocess

import pytest

import memory_synth


def record(*, depth=16, width=8, address=4, read_address=None, reverse=False,
           clock=1, extra=""):
    if read_address is None:
        ports = f"- addr ({address} bits): address."
    else:
        pair = [f"- wr_addr ({address} bits): write address.",
                f"- rd_addr ({read_address} bits): read address."]
        if reverse:
            pair.reverse()
        ports = "\n".join(pair)
    return {"input": {"prompt": f"""Design the Verilog module named neutral_store, a RAM.
### Parameters
- DATA_WIDTH (default = {width})
- DEPTH (default = {depth})
### Input Ports
- clk ({clock} bits): clock.
- we (1 bit): write enable.
{ports}
- data_in ({width} bits): write data.
### Output Ports
- data_out ({width} bits): read data.
Read is asynchronous. Write on the rising clock edge when we is high.
{extra}
""", "context": {}}}


def emitted(**kwargs):
    return memory_synth.solve(record(**kwargs))


@pytest.mark.parametrize("reverse", [False, True])
def test_separate_read_write_address_roles_are_distinct(reverse):
    rtl = emitted(read_address=4, reverse=reverse)
    assert rtl is not None
    assert rtl.count("input [3:0] wr_addr") == 1
    assert rtl.count("input [3:0] rd_addr") == 1
    assert "mem[wr_addr] <= data_in" in rtl
    assert "assign data_out = mem[rd_addr]" in rtl


@pytest.mark.parametrize("kwargs", [
    {"address": 3},
    {"address": 5},
    {"address": 4, "read_address": 3},
    {"address": 5, "read_address": 4},
    {"clock": 2},
    {"address": 5, "extra": "Out-of-range reads return one. Out-of-range writes are ignored."},
    {"address": 5, "extra": "Out-of-range reads return zero. Out-of-range writes are ignored. Out-of-range reads hold previous data."},
    {"address": 5, "extra": "Only addresses 0 through 14 may be accessed."},
    {"address": 5, "extra": "Do not assume out-of-range reads return zero. Out-of-range writes are ignored."},
    {"address": 5, "extra": "Out-of-range reads return zero if enabled. Out-of-range writes are ignored."},
    {"address": 5, "extra": "It is not true that only addresses 0 through 15 may be accessed."},
    {"address": 5, "extra": "Not all out-of-range reads return zero. Out-of-range writes are ignored."},
    {"address": 5, "extra": "Only addresses 0 through 15 may be accessed. Only addresses 0 through 7 may be accessed."},
    {"address": 5, "extra": "Out-of-range reads return zero. Out-of-range writes are ignored. Addresses above the last location are mapped to the first location."},
    {"address": 5, "extra": "Out-of-range reads return zero. Out-of-range writes are ignored. Accesses above the last location wrap to location zero."},
    {"address": 5, "extra": "Only addresses 0 through 15 may be accessed. Truncate the higher address bits."},
])
def test_unsupported_or_inconsistent_address_contract_declines(kwargs):
    request = record(**kwargs)
    assert memory_synth.solve(request) is None
    assert memory_synth.family_of(request) is None


def test_explicit_valid_address_domain_preserves_wider_port():
    rtl = emitted(address=5, extra="Only addresses 0 through 15 may be accessed.")
    assert rtl and "input [4:0] addr" in rtl
    assert "assign data_out = mem[addr]" in rtl


@pytest.mark.parametrize("single", [True, False])
def test_explicit_zero_read_ignored_write_range_preserves_interface(single):
    rtl = emitted(depth=10, address=5, read_address=None if single else 6,
                  extra="Out-of-range reads return zero. Out-of-range writes are ignored.")
    assert rtl
    write, read = ("addr", "addr") if single else ("wr_addr", "rd_addr")
    assert f"input [4:0] {write}" in rtl
    if not single:
        assert "input [5:0] rd_addr" in rtl
    assert f"if (we && {write} < DEPTH)" in rtl
    assert f"assign data_out = ({read} < DEPTH) ? mem[{read}] : 8'd0" in rtl


def test_affirmative_combined_range_contract():
    rtl = emitted(depth=10,address=5,
                  extra="Out-of-range reads return zero and out-of-range writes are ignored.")
    assert rtl and "input [4:0] addr" in rtl and "if (we && addr < DEPTH)" in rtl


def test_one_bit_word_is_data_not_control():
    rtl = emitted(width=1)
    assert rtl
    assert "input data_in," in rtl and "output data_out" in rtl
    assert "reg [0:0] mem" in rtl


@pytest.mark.parametrize("kind", ["dual", "oversized", "minimal_nonpow2", "single_bit"])
def test_native_ram_transaction_contract(tmp_path, kind):
    iverilog=shutil.which("iverilog");vvp=shutil.which("vvp");yosys=shutil.which("yosys")
    if not (iverilog and vvp and yosys):
        pytest.skip("native Icarus/Yosys unavailable")
    if kind == "dual":
        rtl=emitted(read_address=4, extra="On a same-address collision, the read returns new data after the write edge.")
        assert rtl
        tb="""module tb;
reg clk=0,we=0; reg [3:0] wr_addr=0,rd_addr=0; reg [7:0] data_in=0; wire [7:0] data_out;
neutral_store dut(.*);
task write(input [3:0] a,input [7:0] d);
begin wr_addr=a;data_in=d;we=1;#2;clk=1;#2;clk=0;we=0;end endtask
initial begin
  write(3,8'h35);write(9,8'hc9);
  rd_addr=3;wr_addr=9;#1;if(data_out!==8'h35)$fatal(1,"separate read");
  rd_addr=9;wr_addr=3;#1;if(data_out!==8'hc9)$fatal(1,"separate read");
  rd_addr=3;wr_addr=3;we=1;data_in=8'h4b;#1;
  if(data_out!==8'h35)$fatal(1,"write leaked before the edge");
  clk=1;#1;if(data_out!==8'h4b)$fatal(1,"async read after same-address write");
  clk=0;we=0;rd_addr=9;#1;if(data_out!==8'hc9)$fatal(1,"alias after collision");
  $display("NEUTRAL_PASS");$finish;
end endmodule"""
    elif kind == "oversized":
        rtl=emitted(depth=10,address=5,read_address=6,
                    extra="Out-of-range reads return zero. Out-of-range writes are ignored.")
        tb="""module tb;
reg clk=0,we=0; reg [4:0] wr_addr=0;reg [5:0] rd_addr=0;reg [7:0] data_in=0;wire [7:0] data_out;
neutral_store dut(.*);
task write(input [4:0] a,input [7:0] d);
begin wr_addr=a;data_in=d;we=1;#2;clk=1;#2;clk=0;we=0;end endtask
initial begin
  write(0,8'h51);write(9,8'h99);write(16,8'hff);write(10,8'hff);
  rd_addr=0;#1;if(data_out!==8'h51)$fatal(1,"invalid write alias");
  rd_addr=9;#1;if(data_out!==8'h99)$fatal(1,"valid end");
  rd_addr=16;#1;if(data_out!==0)$fatal(1,"invalid read");
  rd_addr=32;#1;if(data_out!==0)$fatal(1,"wider read alias");
  $display("NEUTRAL_PASS");$finish;
end endmodule"""
    elif kind == "minimal_nonpow2":
        rtl=emitted(depth=10,address=4,read_address=4,
                    extra="Out-of-range reads return zero. Out-of-range writes are ignored.")
        tb="""module tb;
reg clk=0,we=0; reg [3:0] wr_addr=0,rd_addr=0;reg [7:0] data_in=0;wire [7:0] data_out;
neutral_store dut(.*);
task write(input [3:0] a,input [7:0] d);
begin wr_addr=a;data_in=d;we=1;#2;clk=1;#2;clk=0;we=0;end endtask
initial begin
  write(0,8'h51);write(9,8'h99);write(10,8'hff);write(15,8'hff);
  rd_addr=0;#1;if(data_out!==8'h51)$fatal(1,"invalid write alias");
  rd_addr=9;#1;if(data_out!==8'h99)$fatal(1,"valid end");
  rd_addr=10;#1;if(data_out!==0)$fatal(1,"invalid read first");
  rd_addr=15;#1;if(data_out!==0)$fatal(1,"invalid read last");
  $display("NEUTRAL_PASS");$finish;
end endmodule"""
    else:
        rtl=emitted(width=1)
        tb="""module tb;
reg clk=0,we=0;reg [3:0] addr=0;reg data_in=0;wire data_out;
neutral_store dut(.*);
initial begin
addr=3;we=1;data_in=1;#2;clk=1;#2;clk=0;we=0;
#1;if(data_out!==1)$fatal(1,"one-bit stored");
addr=8;we=1;data_in=0;#2;clk=1;#2;clk=0;we=0;
#1;if(data_out!==0)$fatal(1,"second word");
addr=3;#1;if(data_out!==1)$fatal(1,"address isolation");
$display("NEUTRAL_PASS");$finish;end endmodule"""
    assert rtl
    design=tmp_path/"design.v";design.write_text(rtl);bench=tmp_path/"tb.sv";bench.write_text(tb)
    sim=tmp_path/"sim";build=subprocess.run([iverilog,"-g2012","-s","tb","-o",str(sim),str(design),str(bench)],capture_output=True,text=True)
    (tmp_path/"iverilog.log").write_text(build.stdout+build.stderr)
    assert build.returncode==0,build.stderr
    run=subprocess.run([vvp,str(sim)],capture_output=True,text=True);(tmp_path/"vvp.log").write_text(run.stdout+run.stderr)
    assert run.returncode==0 and "NEUTRAL_PASS" in run.stdout,run.stdout+run.stderr
    synth=subprocess.run([yosys,"-p",f"read_verilog {design}; hierarchy -check -top neutral_store; proc; memory_collect; check -assert"],capture_output=True,text=True)
    (tmp_path/"yosys.log").write_text(synth.stdout+synth.stderr)
    assert synth.returncode==0,synth.stderr


@pytest.mark.parametrize("extra", [
    "Read-first on a same-address collision.",
    "The read output holds its value during a write to the same address.",
    "Return old data on read-during-write.",
    "When rd_addr equals wr_addr the output holds its previous value.",
    "On a same-address collision, the read returns new data after the write edge. Otherwise return old data.",
    "Do not assume that a same-address collision returns new data.",
    "Simultaneous read/write to matching addresses gives no change.",
])
def test_no_unstated_write_through(extra):
    assert emitted(read_address=4, extra=extra) is None


def test_conflicting_port_width_or_role_declines_in_either_order():
    for decl in ["- wr_addr (6 bits): write address.", "- data_out (8 bits): shared wire."]:
        for before in [True, False]:
            r = record(read_address=4)
            separator = "- wr_addr (4 bits): write address."
            r["input"]["prompt"] = r["input"]["prompt"].replace(
                separator, "\n".join([decl, separator] if before else [separator, decl]))
            assert memory_synth.solve(r) is None
            assert memory_synth.family_of(r) is None


@pytest.mark.parametrize("extra", [
    "Simultaneous read and write to the same location returns the stored contents from before the write.",
    "When rd_addr equals wr_addr, return the contents from before the write.",
])
def test_explicit_prior_contents_collision_declines(extra):
    assert emitted(read_address=4, extra=extra) is None


def test_distinct_address_read_during_write_remains_supported():
    assert emitted(read_address=4, extra="Reads from a different address are unaffected by the write.")
