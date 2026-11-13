import subprocess

import general_synth as arithmetic
import pytest


def simulate(tmp_path, text, ins, outs, body):
    rtl = arithmetic.synth(text, ins, outs, 'unit')
    assert rtl is not None
    design = tmp_path / 'design.sv'
    design.write_text(rtl + '\nmodule check;\n' + body + '\nendmodule\n')
    binary = tmp_path / 'run.vvp'
    build = subprocess.run(['iverilog', '-g2012', '-s', 'check', '-o', str(binary), str(design)], capture_output=True, text=True)
    assert build.returncode == 0, build.stderr
    run = subprocess.run(['vvp', str(binary)], capture_output=True, text=True)
    assert run.returncode == 0, run.stdout + run.stderr


def test_full_unsigned_product_accepts_semantic_definition(tmp_path):
    text = '''The output answer is the exact multiplication of the two nonnegative inputs.
It has no state. Neither clips nor truncates a product; no saturation is used.'''
    simulate(tmp_path, text, [('left', 3), ('right', 2)], [('answer', 5)], '''
reg[2:0]left;reg[1:0]right;wire[4:0]answer;integer a,b;unit dut(left,right,answer);
initial begin for(a=0;a<8;a=a+1)for(b=0;b<4;b=b+1)begin left=a;right=b;#1;
if(answer!==(a*b))$fatal(1,"full product");end $finish;end''')


@pytest.mark.parametrize('text', [
    'Unsigned comparator: down = beta < alpha; same = beta == alpha; up = beta > alpha.',
    'Build an unsigned comparator. down is 1 exactly when beta<alpha, same is 1 exactly when beta=alpha, and up is 1 exactly when beta>alpha; each is otherwise 0.',
    'Compare the nonnegative numbers encoded by beta and alpha, without signed interpretation. Assert only up when the first number is larger, only same when the two numbers match, or only down when the first is smaller. All inactive outputs must be zero.',
])
def test_comparator_binds_relations_independently_of_interface_order(tmp_path, text):
    simulate(tmp_path, text, [('alpha', 3), ('beta', 3)], [('down', 1), ('same', 1), ('up', 1)], '''
reg[2:0]alpha,beta;wire down,same,up;integer a,b;unit dut(alpha,beta,down,same,up);
initial begin for(a=0;a<8;a=a+1)for(b=0;b<8;b=b+1)begin alpha=a;beta=b;#1;
if(down!==(b<a)||same!==(b==a)||up!==(b>a))$fatal(1,"operand binding");end $finish;end''')


@pytest.mark.parametrize('extra', [
    'If left equals 4, product must be zero.',
    'When right is 2, product must be zero.',
    'The output product is always all ones.',
    'product = left + right.',
    'product = left * right + 1.',
    'Report the product modulo 3.',
    'The product is saturated at 5.',
    'Add 1 to product.',
    'Subtract 1 from product.',
    'Invert product.',
])
def test_product_does_not_silently_drop_extra_constraints(extra):
    text = 'Unsigned multiplier: product = left * right. ' + extra
    assert arithmetic.synth(text, [('left', 3), ('right', 2)], [('product', 5)]) is None


@pytest.mark.parametrize('extra', [
    'When alpha is 2, up must be zero.',
    'The output up is always all ones.',
    'up = alpha > beta.',
    'same = alpha + beta.',
    'same = alpha == beta + 1.',
])
def test_comparator_does_not_silently_drop_extra_constraints(extra):
    text = 'Unsigned comparator: down = beta < alpha; same = beta == alpha; up = beta > alpha. ' + extra
    assert arithmetic.synth(text, [('alpha', 3), ('beta', 3)], [('down', 1), ('same', 1), ('up', 1)]) is None


def test_unsigned_emitter_declines_explicit_signed_interpretation():
    assert arithmetic.synth('Signed multiplier: product = left * right.', [('left', 3), ('right', 2)], [('product', 5)]) is None


@pytest.mark.parametrize('interpretation', ['', "two's-complement", 'two’s complement', 'sign-magnitude'])
def test_unsigned_emitter_requires_affirmative_input_signedness(interpretation):
    text = 'Implement a combinational multiplier. '
    if interpretation:
        text += 'Treat both operands as ' + interpretation + ' numbers. '
    text += 'product is their exact product.'
    assert arithmetic.synth(text, [('left', 3), ('right', 3)], [('product', 6)], 'unit') is None


def test_unsigned_prose_does_not_override_conflicting_encoding():
    text = "Unsigned multiplier: product = left * right. Treat operands as two's-complement numbers."
    assert arithmetic.synth(text, [('left', 3), ('right', 3)], [('product', 6)], 'unit') is None


@pytest.mark.parametrize('output_fact', [
    'product is an unsigned integer.',
    'product is a nonnegative number.',
    'The output values are unsigned numbers.',
])
def test_output_signedness_does_not_define_operand_interpretation(output_fact):
    text = 'Implement a combinational multiplier. ' + output_fact
    assert arithmetic.synth(text, [('left', 3), ('right', 3)], [('product', 6)], 'unit') is None


@pytest.mark.parametrize('input_fact', [
    'left and right are unsigned.',
    'Both operands are nonnegative.',
    'left is unsigned. right is unsigned.',
    'Multiply left and right without signed interpretation.',
])
def test_operand_scoped_unsigned_facts_are_accepted(input_fact):
    text = 'Implement a combinational multiplier. ' + input_fact
    assert arithmetic.synth(text, [('left', 3), ('right', 3)], [('product', 6)], 'unit') is not None


def test_one_operand_signedness_does_not_define_the_other():
    text = 'Implement a combinational multiplier. left is an unsigned input.'
    assert arithmetic.synth(text, [('left', 3), ('right', 3)], [('product', 6)], 'unit') is None
