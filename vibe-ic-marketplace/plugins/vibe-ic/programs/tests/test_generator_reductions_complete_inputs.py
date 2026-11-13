import subprocess

import counter_popcount_synth as counter
import pytest


def simulate(tmp_path, text, body):
    rtl = counter.synth(text, 'unit')
    assert rtl is not None
    design = tmp_path / 'design.sv'
    design.write_text(rtl + '\nmodule check;\n' + body + '\nendmodule\n')
    binary = tmp_path / 'run.vvp'
    build = subprocess.run(['iverilog', '-g2012', '-s', 'check', '-o', str(binary), str(design)], capture_output=True, text=True)
    assert build.returncode == 0, build.stderr
    run = subprocess.run(['vvp', str(binary)], capture_output=True, text=True)
    assert run.returncode == 0, run.stdout + run.stderr


def test_population_count_accepts_definition_with_redundant_facts(tmp_path):
    text = '''Implement a combinational population count: tally is the number of ones in sample.
Each of the six positions contributes one exactly for a set bit. The result fits in three bits.
No clock or memory is present. No truncation. For stable inputs the output settles when observed later.
module unit(input [5:0] sample, output [2:0] tally); endmodule'''
    simulate(tmp_path, text, '''reg[5:0]sample;wire[2:0]tally;integer n,k,expected;
unit dut(sample,tally);initial begin for(n=0;n<64;n=n+1)begin
sample=n;expected=0;for(k=0;k<6;k=k+1)expected=expected+((n>>k)&1);
#1;if(tally!==expected)$fatal(1,"count");end $finish;end''')


@pytest.mark.parametrize('description,expression', [
    ('Compute an even parity bit over the input bus.', '^data'),
    ('Compute an odd parity bit over the input bus.', '~^data'),
    ('Output 1 indicates an even parity input.', '~^data'),
])
def test_parity_generator_and_detector_have_distinct_meaning(tmp_path, description, expression):
    # The third input is preserved from an earlier, incorrectly declined fixture.
    text = description + '\nmodule unit(input [6:0] data, output result);endmodule'
    simulate(tmp_path, text, f'''reg[6:0]data;wire result;integer n;unit dut(data,result);
initial begin for(n=0;n<128;n=n+1)begin data=n;#1;
if(result!==({expression}))$fatal(1,"parity sense");end $finish;end''')


@pytest.mark.parametrize('extra', [
    'When sample is 4, tally must be zero.',
    'The output is always all ones.',
    'tally = sample + 1.',
])
def test_population_count_does_not_override_additional_output_constraints(extra):
    text = 'Count the number of ones in sample. ' + extra
    text += '\nmodule unit(input [5:0] sample, output [2:0] tally);endmodule'
    assert counter.synth(text, 'unit') is None


@pytest.mark.parametrize('modifier', ['saturated at 3', 'modulo 3', 'plus 1'])
def test_population_count_does_not_discard_operation_modifiers(modifier):
    text = 'Return the population count of data, ' + modifier + '.'
    text += '\nmodule unit(input [4:0] data, output [2:0] count);endmodule'
    assert counter.synth(text, 'unit') is None
