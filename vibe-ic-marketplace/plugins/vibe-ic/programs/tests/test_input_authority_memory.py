import subprocess

import general_synth as arithmetic
import memory_array_synth as array
import memory_synth as memory
import pytest


def run_native(tmp_path, rtl, body):
    assert rtl is not None
    source = tmp_path / 'unit.sv'
    source.write_text(rtl + '\nmodule check;\n' + body + '\nendmodule\n')
    executable = tmp_path / 'run.vvp'
    result = subprocess.run(['iverilog', '-g2012', '-s', 'check', '-o', str(executable), str(source)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    result = subprocess.run(['vvp', str(executable)], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr


def record(body, ins, outs):
    text = 'Design the Verilog module `unit`.\n' + body
    for kind, ports in [('Input', ins), ('Output', outs)]:
        text += '\n### ' + kind + ' Ports\n'
        text += '\n'.join(f'- {name} ({width}-bit): {kind}.' for name, width in ports)
    return {'input': {'prompt': text, 'context': {}}}


def test_multiplier_retains_complete_unsigned_relation(tmp_path):
    rtl = arithmetic.synth('Unsigned multiplier: product = left * right.', [('left', 3), ('right', 5)], [('product', 8)], 'unit')
    run_native(tmp_path, rtl, '''
reg[2:0]left;reg[4:0]right;wire[7:0]product;integer a,b;unit dut(left,right,product);
initial begin for(a=0;a<8;a=a+1)for(b=0;b<32;b=b+1)begin left=a;right=b;#1;
 if(product!==(a*b))$fatal(1,"multiply");end $finish;end
''')


def test_comparator_retains_explicit_relations(tmp_path):
    rtl = arithmetic.synth('Unsigned comparator: gt = left > right; eq = left == right; lt = left < right.', [('left', 3), ('right', 3)], [('gt', 1), ('eq', 1), ('lt', 1)], 'unit')
    run_native(tmp_path, rtl, '''
reg[2:0]left,right;wire gt,eq,lt;integer a,b;unit dut(left,right,gt,eq,lt);
initial begin for(a=0;a<8;a=a+1)for(b=0;b<8;b=b+1)begin left=a;right=b;#1;
 if(gt!==(a>b)||eq!==(a==b)||lt!==(a<b))$fatal(1,"compare");end $finish;end
''')


def test_record_ram_retains_explicit_write_and_read(tmp_path):
    rec = record('RAM depth = 8. On the positive edge of clk, write data_in at addr when wr_en = 1. Asynchronous read returns the addressed word.', [('clk', 1), ('wr_en', 1), ('addr', 3), ('data_in', 5)], [('data_out', 5)])
    run_native(tmp_path, memory.solve(rec), '''
reg clk=0,wr_en=1;reg[2:0]addr;reg[4:0]data_in;wire[4:0]data_out;integer a;
unit dut(clk,wr_en,addr,data_in,data_out);
initial begin for(a=0;a<8;a=a+1)begin addr=a;data_in=a+9;#1;clk=1;#1;clk=0;end
 wr_en=0;for(a=0;a<8;a=a+1)begin addr=a;#1;if(data_out!==(a+9))$fatal(1,"RAM read");end $finish;end
''')


def test_record_rom_retains_complete_contents(tmp_path):
    rec = record("Combinational ROM. Locations 0 through 3 contain 5'h3, 5'h9, 5'h1A, 5'h10.", [('addr', 2)], [('data_out', 5)])
    run_native(tmp_path, memory.solve(rec), '''
reg[1:0]addr;wire[4:0]data_out;unit dut(addr,data_out);
initial begin addr=0;#1;if(data_out!==3)$fatal(1,"a0");addr=1;#1;if(data_out!==9)$fatal(1,"a1");
 addr=2;#1;if(data_out!==26)$fatal(1,"a2");addr=3;#1;if(data_out!==16)$fatal(1,"a3");$finish;end
''')


def test_array_rom_retains_complete_contents(tmp_path):
    text = "Combinational ROM. Locations 0 through 3 contain 5'h3, 5'h9, 5'h1A, 5'h10.\nmodule unit(input [1:0] addr, output [4:0] data_out);endmodule"
    run_native(tmp_path, array.synth(text, 'unit'), '''
reg[1:0]addr;wire[4:0]data_out;unit dut(addr,data_out);
initial begin addr=0;#1;if(data_out!==3)$fatal(1,"a0");addr=2;#1;if(data_out!==26)$fatal(1,"a2");$finish;end
''')


@pytest.mark.parametrize('extra', ['If left equals 5, product must be zero.', 'The output product is always all ones.'])
def test_unparsed_arithmetic_constraint_declines(extra):
    assert arithmetic.synth('Unsigned multiplier: product = left * right. ' + extra,
                            [('left', 3), ('right', 5)], [('product', 8)], 'unit') is None


@pytest.mark.parametrize('extra_port', [[('reset', 1)], [('rd_en', 1)]])
def test_ram_declines_unimplemented_control(extra_port):
    rec = record('RAM depth = 8. On the positive edge of clk, write when wr_en = 1. Asynchronous read.', [('clk', 1), ('wr_en', 1), ('addr', 3), ('data_in', 5)] + extra_port, [('data_out', 5)])
    assert memory.solve(rec) is None


def test_partial_rom_declines_instead_of_filling_zero():
    rec = record("Combinational ROM. Locations 0 through 2 contain 5'h3, 5'h9, 5'h1A.", [('addr', 2)], [('data_out', 5)])
    assert memory.solve(rec) is None
    text = rec['input']['prompt'] + '\nmodule unit(input [1:0] addr, output [4:0] data_out);endmodule'
    assert array.synth(text, 'unit') is None


def test_incomplete_fifo_protocol_declines():
    rec = record('A synchronous FIFO of depth 8.', [('clk', 1), ('reset', 1), ('wr_en', 1), ('rd_en', 1), ('data_in', 5)], [('data_out', 5), ('full', 1), ('empty', 1)])
    assert memory.solve(rec) is None


def test_fixed_width_shifter_shortcut_declines():
    assert arithmetic.synth('A right shifter.', [('data', 13), ('shift', 4)], [('result', 13)], 'unit') is None


def test_subtractor_retains_stated_signed_overflow(tmp_path):
    rtl = arithmetic.synth('Signed subtractor: diff = left - right; overflow indicates signed overflow.', [('left', 5), ('right', 5)], [('diff', 5), ('overflow', 1)], 'unit')
    run_native(tmp_path, rtl, '''
reg[4:0]left,right;wire[4:0]diff;wire overflow;integer a,b,sa,sb,delta;
unit dut(left,right,diff,overflow);
initial begin for(a=0;a<32;a=a+1)for(b=0;b<32;b=b+1)begin
 left=a;right=b;sa=(a>=16)?a-32:a;sb=(b>=16)?b-32:b;delta=sa-sb;#1;
 if(diff!==((a-b)&31)||overflow!==((delta<(-16))||(delta>15)))$fatal(1,"signed subtraction");
 end $finish;end
''')


def test_single_digit_bcd_retains_decimal_sum(tmp_path):
    rtl = arithmetic.synth('BCD adder: {carry, sum} = left + right + cin.', [('left', 4), ('right', 4), ('cin', 1)], [('sum', 4), ('carry', 1)], 'unit')
    run_native(tmp_path, rtl, '''
reg[3:0]left,right;reg cin;wire[3:0]sum;wire carry;integer a,b,c,total;
unit dut(left,right,cin,sum,carry);
initial begin for(a=0;a<10;a=a+1)for(b=0;b<10;b=b+1)for(c=0;c<2;c=c+1)begin
 left=a;right=b;cin=c;total=a+b+c;#1;if(sum!==(total%10)||carry!==(total>=10))$fatal(1,"BCD sum");
 end $finish;end
''')


def test_divider_retains_stated_nonzero_domain(tmp_path):
    rtl = arithmetic.synth('Unsigned divider (divisor != 0): quotient = dividend / divisor; remainder = dividend % divisor.', [('dividend', 5), ('divisor', 3)], [('quotient', 5), ('remainder', 3)], 'unit')
    run_native(tmp_path, rtl, '''
reg[4:0]dividend;reg[2:0]divisor;wire[4:0]quotient;wire[2:0]remainder;integer a,b;
unit dut(dividend,divisor,quotient,remainder);
initial begin for(a=0;a<32;a=a+1)for(b=1;b<8;b=b+1)begin dividend=a;divisor=b;#1;
 if(quotient!==(a/b)||remainder!==(a%b))$fatal(1,"division");end $finish;end
''')


def test_rom_declines_duplicate_content_assignments():
    rec = record("Combinational ROM. mem[0]=5'h3, mem[1]=5'h9, mem[2]=5'h1A, mem[3]=5'h10, mem[2]=5'h3.", [('addr', 2)], [('data_out', 5)])
    assert memory.solve(rec) is None


@pytest.mark.parametrize("name", ["two-edge", "one-edge-control"])
def test_registered_ram_read_latency_uses_existing_none_handoff(name):
    import json
    from pathlib import Path
    fixture = Path(__file__).parent / "fixtures/input_authority/ram_read_latency"
    supplied = json.loads((fixture / (name + ".json")).read_text())
    assert memory.solve(supplied) is None
