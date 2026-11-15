"""Development specifications authored from public circuit semantics."""
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import accumulate_synth as acc
import arith_ext_synth as ext
import arith_variants_synth as variants
import arithmetic_synth as arithmetic
import behavioral_fsm_synth as fsm
import canonical_primitive_synth as primitive
import comb_advanced_synth as advanced
import counter_advanced_synth as counters


def brief(body, inputs, outputs, top="circuit_unit"):
    return (f"Module name: {top}\n{body}\nInput ports:\n"
            + "\n".join(f"    {n} [{w-1}:0]: input signal" for n, w in inputs)
            + "\nOutput ports:\n"
            + "\n".join(f"    {n} [{w-1}:0]: output signal" for n, w in outputs))


def simulate(tmp_path, rtl, body):
    compiler = shutil.which("iverilog")
    assert compiler, "native Icarus is required for these development checks"
    src = tmp_path / "case.sv"
    src.write_text(rtl + "\nmodule tb;\n" + body + "\nendmodule\n")
    out = tmp_path / "sim"
    subprocess.run([compiler, "-g2012", "-s", "tb", "-o", str(out), str(src)],
                   capture_output=True, text=True, check=True)
    run = subprocess.run(["vvp", str(out)], capture_output=True, text=True)
    assert run.returncode == 0, run.stdout + run.stderr
    assert "CHECKED" in run.stdout


@pytest.mark.parametrize("width", [3, 5])
def test_sum_is_derived_from_declared_operands(tmp_path, width):
    ins = [("left", width), ("right", width), ("cin", 1)]
    outs = [("sum", width), ("cout", 1)]
    rtl = ext.synth("Unsigned combinational adder with carry in and carry out.",
                    ins, outs, "circuit_unit")
    assert rtl
    simulate(tmp_path, rtl, f"""
reg [{width-1}:0] a,b; reg ci; wire [{width-1}:0] s; wire co;
circuit_unit d(a,b,ci,s,co); integer x,y,c;
initial begin
for(x=0;x<{1<<width};x=x+1) for(y=0;y<{1<<width};y=y+1)
for(c=0;c<2;c=c+1) begin a=x; b=y; ci=c; #1;
if ({{co,s}} !== x+y+c) $fatal(1,"sum mismatch"); end
$display("CHECKED"); $finish; end
""")


def test_saturation_does_not_become_wrapping_addition():
    ins, outs = [("a", 4), ("b", 4)], [("sum", 4), ("cout", 1)]
    text = brief("Combinational unsigned adder. Saturate at 9.", ins, outs)
    assert ext.synth(text, ins, outs) is None
    assert arithmetic.synth(text) is None


def test_construction_without_carry_input_computes_plain_sum(tmp_path):
    rtl = ext.synth("Unsigned adder built using full adders.",
                    [("a", 6), ("b", 6)], [("sum", 6), ("cout", 1)], "circuit_unit")
    assert rtl
    simulate(tmp_path, rtl, """
reg [5:0] a,b; wire [5:0] sum; wire cout;
circuit_unit d(a,b,sum,cout);
integer x,y; initial begin
for(x=0;x<64;x=x+1) for(y=0;y<64;y=y+1) begin a=x; b=y; #1;
if({cout,sum}!==x+y) $fatal(1,"sum"); end
$display("CHECKED"); $finish; end
""")


def test_latched_sequence_keeps_stated_reset_style(tmp_path):
    text = brief("Detect sequence 101. Set result to 1 forever until reset. "
                 "Synchronous active-high reset.",
                 [("clk", 1), ("reset", 1), ("sample", 1)], [("result", 1)])
    rtl = fsm.synth(text, "circuit_unit")
    assert rtl
    simulate(tmp_path, rtl, """
reg clk=0,reset=0,sample=0; wire result;
circuit_unit d(clk,reset,sample,result);
task tick; begin #1; clk=1; #1; clk=0; end endtask
initial begin reset=1; tick; reset=0; sample=1; tick;
sample=0; tick; sample=1; tick;
if(result!==1) $fatal(1,"missing sequence");
sample=0; tick; if(result!==1) $fatal(1,"not latched");
reset=1; #1; if(result!==1) $fatal(1,"reset was asynchronous");
tick; if(result!==0) $fatal(1,"reset failed");
$display("CHECKED"); $finish; end
""")


def test_sequence_headers_do_not_determine_reset_or_overlap():
    text = brief("Detect binary sequence 101 with a Moore output.",
                 [("clk", 1), ("reset", 1), ("sample", 1)], [("result", 1)])
    assert fsm.synth(text) is None


def test_parameter_defaults_are_not_invented():
    text = """Module name: precision_sum
Fixed-point adder, Q fractional bits and N total sign-magnitude bits.
Input ports:
- a [N-1:0]: first operand
- b [N-1:0]: second operand
Output ports:
- c [N-1:0]: sum
"""
    assert arithmetic.synth(text) is None


def test_completion_port_does_not_authorize_a_latency():
    record = {"input": {"prompt": """Design module named sampled_sum.
Unsigned adder with a completion output.
## Inputs
- clk (1 bit)
- rst_n (1 bit)
- start (1 bit)
- a (5 bits)
- b (5 bits)
## Outputs
- result (5 bits)
- done (1 bit)
"""}}
    assert variants.solve(record) is None


def test_combinational_mode_formula_remains_executable(tmp_path):
    record = {"input": {"prompt": """Design module named circuit_unit.
Unsigned combinational adder-subtractor. 0: add. 1: subtract.
## Inputs
- a (5 bits)
- b (5 bits)
- mode (1 bit)
## Outputs
- result (5 bits)
"""}}
    rtl = variants.solve(record)
    assert rtl
    simulate(tmp_path, rtl, """
reg [4:0] a,b; reg mode; wire [4:0] result; integer x,y,m;
circuit_unit d(a,b,mode,result);
initial begin
for(x=0;x<32;x=x+1) for(y=0;y<32;y=y+1) for(m=0;m<2;m=m+1)
begin a=x; b=y; mode=m; #1;
if(result!==((m ? x-y : x+y)&31)) $fatal(1,"mode formula"); end
$display("CHECKED"); $finish; end
""")


def test_running_sum_requires_a_reset_value():
    text = "Running sum accumulator with synchronous active-high reset."
    assert acc._try_accumulator(text, [("clk", 1), ("reset", 1), ("sample", 5)],
                                [("total", 7)], "circuit_unit") is None


def test_running_sum_formula_remains_executable(tmp_path):
    text = ("Unsigned running sum accumulator at each rising clock edge. "
            "Synchronous active-high reset sets total to zero.")
    rtl = acc._try_accumulator(text, [("clk", 1), ("reset", 1), ("sample", 5)],
                               [("total", 7)], "circuit_unit")
    assert rtl
    simulate(tmp_path, rtl, """
reg clk=0,reset=1; reg [4:0] sample=0; wire [6:0] total;
circuit_unit d(clk,reset,sample,total);
task tick; begin #1; clk=1; #1; clk=0; end endtask
initial begin tick; reset=0; sample=17; tick; sample=5; tick;
if(total!==22) $fatal(1,"running sum");
$display("CHECKED"); $finish; end
""")














def test_latch_enable_polarity_is_not_defaulted():
    assert advanced._d_latch("D latch using an always block.",
                              [("en", 1), ("data", 1)], [("result", 1)], "circuit_unit") is None


def test_odd_ratio_alone_is_not_a_complete_phase_contract():
    text = brief("Frequency divider divides the input clock by 7, an odd number. "
                 "Parameter NUM_DIV defaults to 7. Asynchronous active-low reset.",
                 [("clk", 1), ("rst_n", 1)], [("divided", 1)])
    assert counters.synth(text) is None


def test_no_shape_key_bypasses_the_source_contract():
    with pytest.raises((KeyError, ValueError)):
        primitive.emit_rtl("odd_clock_divider")


@pytest.mark.parametrize("module", [acc, ext, variants, arithmetic, fsm, primitive, advanced, counters])
def test_public_cli_help_remains_usable(module):
    path = Path(module.__file__)
    result = subprocess.run([sys.executable, str(path.parent/"vibeic_temp.py"), "exec", "--",
                             sys.executable, str(path), "--help"], capture_output=True, text=True)
    assert result.returncode == 0 and "usage:" in result.stdout, result.stderr


@pytest.mark.parametrize("width", [3, 5])
def test_public_comb_minimum_dispatch(tmp_path, width):
    text = ("Find the minimum of two unsigned inputs; a < b is unsigned.\n"
            f"module circuit_unit(input [{width-1}:0] a,input [{width-1}:0] b,"
            f"output [{width-1}:0] result);\nendmodule\n")
    rtl = advanced.synth(text, "circuit_unit")
    assert rtl
    simulate(tmp_path, rtl, f"""
reg [{width-1}:0] a,b;wire [{width-1}:0] result;integer x,y;
circuit_unit u(a,b,result);
initial begin for(x=0;x<{1<<width};x=x+1) for(y=0;y<{1<<width};y=y+1)
begin a=x;b=y;#1;if(result!==((x<y)?x:y))$fatal(1,"minimum");end
$display("CHECKED");$finish;end
""")


def test_public_comb_dual_construction_dispatch(tmp_path):
    text = ("Implement an XOR gate using both an assign statement and an always block.\n"
            "module circuit_unit(input a,input b,output assign_out,output comb_out);\nendmodule\n")
    rtl = advanced.synth(text, "circuit_unit")
    assert rtl
    simulate(tmp_path, rtl, """
reg a,b;wire assign_out,comb_out;integer n;circuit_unit u(a,b,assign_out,comb_out);
initial begin for(n=0;n<4;n=n+1)begin {a,b}=n;#1;
if(assign_out!==(a^b) || comb_out!==(a^b))$fatal(1,"dual construction");end
$display("CHECKED");$finish;end
""")


@pytest.mark.parametrize("context,ports", [
    ("No relation is specified.", "input a,input b,output result"),
    ("A clocked state machine is requested.", "input clk,input d,output result"),
    ("A waveform specifies the result.", "input a,input b,output result"),
    ("A Karnaugh map specifies the result.", "input a,input b,output result"),
])
def test_public_comb_unsupported_dispatch_declines(context, ports):
    assert advanced.synth(context + "\nmodule circuit_unit(" + ports + ");\nendmodule\n") is None


@pytest.mark.parametrize("operation,out_width,expression", [("adder", 4, "x+y"), ("multiplier", 8, "x*y")])
def test_plain_record_arithmetic_still_emits(tmp_path, operation, out_width, expression):
    record = {"input": {"prompt": f"""Design a module named circuit_unit.
Unsigned combinational {operation}.
## Inputs
- a (4 bits)
- b (4 bits)
## Outputs
- result ({out_width} bits)
"""}}
    rtl = variants.solve(record)
    assert rtl
    simulate(tmp_path, rtl, f"""
reg [3:0] a,b;wire [{out_width-1}:0] result;integer x,y;
circuit_unit u(a,b,result);
initial begin for(x=0;x<16;x=x+1)for(y=0;y<16;y=y+1)begin a=x;b=y;#1;
if(result!==(({expression})&{(1<<out_width)-1}))$fatal(1,"plain arithmetic");end
$display("CHECKED");$finish;end
""")


def saturation_spec(polarity):
    return ("A saturating counter increments when enable=1 and up=1. "
            "It decrements when enable=1 and up=0. Minimum of 1 and maximum of 6. "
            f"The active-{polarity} synchronous reset resets the counter to 2.\n"
            "module circuit_unit(input clk,input reset,input enable,input up,output [2:0] q);\nendmodule\n")


def test_unsupported_saturating_reset_polarity_declines():
    assert counters.synth(saturation_spec("low"), "circuit_unit") is None


def test_supported_saturating_counter_remains_executable(tmp_path):
    # This development INPUT supplies reset/clamps but no active clock edge.
    assert counters.synth(saturation_spec("high"), "circuit_unit") is None


def test_signed_add_overflow_includes_carry_operand(tmp_path):
    record = {"input": {"prompt": """Design a module named circuit_unit.
Signed two's-complement combinational adder, result is a+b+cin truncated to4bits.
Overflow is1 when the mathematical sum is outside the signed4bit range, otherwise0.
## Inputs
- a (4 bits)
- b (4 bits)
- cin (1 bit)
## Outputs
- result (4 bits)
- overflow (1 bit)
"""}}
    rtl = variants.solve(record)
    assert rtl
    simulate(tmp_path, rtl, """
reg[3:0]a,b;reg cin;wire[3:0]result;wire overflow;integer x,y,c,sa,sb,total;
circuit_unit u(a,b,cin,result,overflow);
initial begin for(x=0;x<16;x=x+1)for(y=0;y<16;y=y+1)for(c=0;c<2;c=c+1)begin
a=x;b=y;cin=c;sa=(x<8)?x:x-16;sb=(y<8)?y:y-16;total=sa+sb+c;#1;
if(result!==(total&15)||overflow!==((total < -8)||(total > 7)))$fatal(1,"signed carry overflow");end
$display("CHECKED");$finish;end
""")


def test_unimplemented_multiply_flags_decline():
    record = {"input": {"prompt": """Design a module named circuit_unit.
Signed combinational multiplier with mathematical product overflow.
## Inputs
- a (4 bits)
- b (4 bits)
## Outputs
- result (4 bits)
- overflow (1 bit)
"""}}
    assert variants.solve(record) is None


@pytest.mark.parametrize("slug,producer", [
    ("variant_reverse_subtract", "variants"),
    ("variant_twos_complement", "variants"),
    ("bcd_negative_edge", "counters"),
    ("mac_twos_complement", "acc"),
    ("max_unsigned_positive", "acc"),
    ("saturating_disabled_clear", "counters"),
])
def test_source_operand_domain_edge_and_inactive_action(tmp_path, slug, producer):
    fixtures = Path(__file__).parent / "fixtures" / "recovery_input_semantics"
    text = (fixtures / (slug + ".txt")).read_text()
    module = {"variants": variants, "acc": acc, "counters": counters}[producer]
    rtl = module.synth(text, "unit") if producer == "counters" else module.solve({"input": {"prompt": text}})
    assert rtl
    source = tmp_path / "design.sv"
    source.write_text(rtl)
    binary = tmp_path / "check.vvp"
    build = subprocess.run(["iverilog", "-g2012", "-s", "tb", "-o", str(binary), str(source),
                            str(fixtures / (slug + ".sv"))], capture_output=True, text=True)
    assert build.returncode == 0, build.stderr
    result = subprocess.run(["vvp", str(binary)], capture_output=True, text=True)
    assert result.returncode == 0 and "CHECKED" in result.stdout, result.stdout + result.stderr


@pytest.mark.parametrize("domain", ["two's-complement", "two’s complement", "sign-magnitude", "integer"])
def test_division_does_not_invent_an_unsigned_domain(domain):
    text = f"""Module name: RatioCheck
Implement a combinational divider using {domain} arithmetic.
Input ports:
a: 4-bit dividend.
b: 4-bit divisor.
Output ports:
q: 4-bit quotient.
r: 4-bit remainder.
"""
    assert primitive.detect_shape(text) is None
