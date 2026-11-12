import subprocess

import encoder_decoder_synth as lsb
import encoder_synth as encoder
import ff_truth_table_synth as ff
import fsm_prose_synth as fsm
import gf_synth as gf
import kmap_grid_synth as grid
import kmap_sop_synth as sop
import pytest
import vector_ops_synth as vector


def spec(body, ports):
    return body + '\nmodule unit(' + ports + ');\nendmodule\n'


def run_native(tmp_path, rtl, body):
    assert rtl is not None
    source = tmp_path / 'unit.sv'
    source.write_text(rtl + '\nmodule check;\n' + body + '\nendmodule\n')
    executable = tmp_path / 'run.vvp'
    result = subprocess.run(['iverilog', '-g2012', '-s', 'check', '-o', str(executable), str(source)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    result = subprocess.run(['vvp', str(executable)], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize('module', [lsb, encoder])
def test_encoder_stated_direction_and_default(tmp_path, module):
    text = spec('A priority encoder reports the lowest set bit. If input is zero, output zero.', 'input [4:0] data, output [2:0] result')
    run_native(tmp_path, module.synth(text, 'unit'), '''
reg [4:0] data; wire [2:0] result; integer n,k,expected,found;
unit dut(data,result);
initial begin
 for(n=0;n<32;n=n+1) begin
  expected=0; found=0;
  for(k=0;k<5;k=k+1) if(((n>>k)&1)&&!found) begin expected=k;found=1;end
  data=n; #1; if(result!==expected) $fatal(1,"priority/default");
 end
 $finish;
end
''')


def test_gf_multiplier_uses_stated_polynomial(tmp_path):
    text = spec('A combinational GF(2^3) Galois Field multiplier uses irreducible polynomial x^3+x+1.', 'input [2:0] left, input [2:0] right, output [2:0] product')
    record = {'input': {'prompt': text, 'context': {}}}
    run_native(tmp_path, gf.solve(record), '''
reg [2:0] left,right; wire [2:0] product; integer a,b,k,raw;
unit dut(left,right,product);
initial begin
 for(a=0;a<8;a=a+1) for(b=0;b<8;b=b+1) begin
  raw=0; for(k=0;k<3;k=k+1) if((b>>k)&1) raw=raw^(a<<k);
  for(k=4;k>=3;k=k-1) if((raw>>k)&1) raw=raw^(11<<(k-3));
  left=a;right=b;#1;if(product!==raw) $fatal(1,"polynomial reduction");
 end
 $finish;
end
''')


@pytest.mark.parametrize('module', [sop, grid])
def test_complete_grid_retains_truth_function(tmp_path, module):
    text = 'Karnaugh map for result:\na\nb 0 1\n0 | 0 | 1 |\n1 | 1 | 0 |\nmodule unit(\ninput a,\ninput b,\noutput result\n);\nendmodule\n'
    run_native(tmp_path, module.synth(text, 'unit'), '''
reg a,b;wire result;integer n;unit dut(a,b,result);
initial begin for(n=0;n<4;n=n+1) begin a=n&1;b=(n>>1)&1;#1;
 if(result!==(a^b)) $fatal(1,"grid truth");end $finish;end
''')


def test_truth_table_binds_header_order(tmp_path):
    text = spec('A flip-flop updates on the positive edge of clk.\ns | r | q\n0 | 0 | 0\n0 | 1 | 1\n1 | 0 | ~Qold\n1 | 1 | Qold', 'input clk, input r, input s, output q')
    run_native(tmp_path, ff.synth(text, 'unit'), '''
reg clk=0,r=0,s=0;wire q;unit dut(.clk(clk),.r(r),.s(s),.q(q));
task tick;begin #1;clk=1;#1;clk=0;end endtask
initial begin tick;if(q!==0)$fatal(1,"zero");r=1;tick;if(q!==1)$fatal(1,"header mapping");
 r=0;s=1;tick;if(q!==0)$fatal(1,"toggle");r=1;tick;if(q!==0)$fatal(1,"hold");$finish;end
''')


def test_fsm_explicit_map_retains_decode(tmp_path):
    text = spec("One-hot state is always exactly one bit set. A=3'b100, B=3'b001, C=3'b010.\nA | B, C | 0\nB | A, C | 1\nC | C, A | 0", 'input bitin, input [2:0] state, output [2:0] next_state, output hit')
    run_native(tmp_path, fsm.synth(text, 'unit'), '''
reg bitin;reg[2:0]state;wire[2:0]next_state;wire hit;unit dut(bitin,state,next_state,hit);
initial begin state=4;bitin=0;#1;if(next_state!==1||hit!==0)$fatal(1,"A0");
 state=1;bitin=1;#1;if(next_state!==2||hit!==1)$fatal(1,"B1");
 state=2;bitin=1;#1;if(next_state!==4||hit!==0)$fatal(1,"C1");$finish;end
''')


@pytest.mark.parametrize('operation,expected', [('reverse bit order', '((n&1)<<4)|((n&2)<<2)|(n&4)|((n&8)>>2)|((n&16)>>4)'), ('zero-extend', 'n'), ('sign-extend', '(n&16)?(n|224):n')])
def test_vector_mapping_retains_declared_operation(tmp_path, operation, expected):
    width = 5 if operation.startswith('reverse') else 8
    text = spec(operation + '.', f'input [4:0] data, output [{width-1}:0] result')
    run_native(tmp_path, vector.synth(text, 'unit'), f'''
reg[4:0]data;wire[{width-1}:0]result;integer n,expected;unit dut(data,result);
initial begin for(n=0;n<32;n=n+1)begin data=n;expected={expected};#1;
 if(result!==expected)$fatal(1,"vector mapping");end $finish;end
''')


@pytest.mark.parametrize('module,text', [
    (lsb, spec('A priority encoder reports the first set bit. If input is zero, output zero.', 'input[4:0]data,output[2:0]result')),
    (encoder, spec('A priority encoder reports the lowest set bit.', 'input[4:0]data,output[2:0]result,output valid')),
    (grid, spec('Karnaugh map for result:\na\nbc 0 1\n00 | 0 | 1\n01 | 1 | 0', 'input a,input b,input c,output result')),
    (vector, spec('Split into upper and lower halves, hi gets the lower half.', 'input[7:0]data,output[3:0]hi,output[3:0]lo')),
    (ff, spec('A flip-flop.\ns | r | q\n0|0|0\n0|1|1\n1|0|0\n1|1|1', 'input clk,input r,input s,output q')),
    (fsm, spec('One-hot state order A through C.\nA | B, C | 0\nB | A, C | 1\nC | C, A | 0', 'input bitin,input[2:0]state,output[2:0]next_state,output hit')),
])
def test_unsupported_mapping_declines(module, text):
    assert module.synth(text, 'unit') is None


def test_async_reset_table_uses_existing_none_handoff():
    from pathlib import Path
    fixture = Path(__file__).parent / "fixtures/input_authority/async_ff"
    assert ff.synth((fixture / "input.txt").read_text(), "temporal_unit") is None


def test_synchronous_reset_table_retains_clocked_behavior(tmp_path):
    from pathlib import Path
    fixture = Path(__file__).parent / "fixtures/input_authority/async_ff"
    rtl = ff.synth((fixture / "sync_input.txt").read_text(), "temporal_unit")
    assert rtl is not None
    design = tmp_path / "design.sv"
    design.write_text(rtl)
    executable = tmp_path / "check.vvp"
    compiled = subprocess.run(["iverilog", "-g2012", "-s", "tb", "-o", str(executable),
                               str(design), str(fixture / "sync_check.sv")], capture_output=True, text=True)
    assert compiled.returncode == 0, compiled.stderr
    run = subprocess.run(["vvp", str(executable)], capture_output=True, text=True)
    assert run.returncode == 0, run.stdout + run.stderr
