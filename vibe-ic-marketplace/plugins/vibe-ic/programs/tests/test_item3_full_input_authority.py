import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'programs'))
sys.path.insert(0, str(ROOT / 'benchmark'))


@pytest.mark.parametrize("key", ["cvdp_copilot_synthetic_widget_0001", "some_other_module", ""])
def test_f001_record_key_is_not_an_interface(key):
    import cvdp_gate
    assert cvdp_gate.candidate_tops_from_id(key) == []


@pytest.mark.parametrize("width", [5, 11])
def test_f001_explicit_adapter_remains_visible_to_native_frontend(tmp_path, width):
    import shutil
    import subprocess
    import cvdp_gate
    import tb_toplevel_alias
    if not shutil.which('verilator'):
        pytest.skip('native frontend unavailable')
    source = 'module unit #(parameter W=9)(input [W-1:0] a, output [W-1:0] y); assign y=a; endmodule'
    adapted = tb_toplevel_alias.maybe_alias_completion(source, 'visible', cvdp_gate.completion_module_names)
    path = tmp_path / 'visible.sv'
    path.write_text(adapted)
    result = subprocess.run(['verilator', '--lint-only', '--top-module', 'visible', '-GW=' + str(width), str(path)], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr


def test_f002_incomplete_firstbit_is_declined():
    import firstbit_synth
    assert firstbit_synth.solve({'input': {'prompt': 'Build a lowest set bit decoder.'}}) is None


@pytest.mark.parametrize('declaration', ['input [0:7] data_in', 'input [7:0] data_in [0:3]', 'input signed [7:0] data_in'])
def test_f002_unsupported_input_shape_is_not_normalized(declaration):
    import firstbit_synth
    prompt = '''Build a lowest set bit decoder. One-cycle output latency on the
    rising edge of clk. Synchronous active-high reset: reset all outputs to zero.
    valid_out follows valid_in. found is high when any bit is set.
    For zero input the index is zero.
    module selected(input clk, input reset, INPUT,
      input valid_in, output [2:0] index, output found, output valid_out);
    endmodule'''.replace('INPUT', declaration)
    assert firstbit_synth.solve({'input': {'prompt': prompt}}) is None


def test_f002_explicit_contract_runs_native(tmp_path):
    import firstbit_synth
    import shutil
    import subprocess
    prompt = '''Build a lowest set bit decoder. One-cycle output latency on the
    rising edge of clk. Synchronous active-high reset: reset all outputs to zero.
    valid_out follows valid_in. found is high when any bit is set.
    For zero input the index is zero.
    module selected(input clk, input reset, input [7:0] data_in,
      input valid_in, output [2:0] index, output found, output valid_out);
    endmodule'''
    rtl = firstbit_synth.solve({'input': {'prompt': prompt}})
    assert rtl is not None
    assert 'parameter' not in rtl
    if not shutil.which('iverilog'):
        pytest.skip('native simulator unavailable')
    dut = tmp_path / 'dut.v'
    dut.write_text(rtl + '''
module tb;
reg clk=0, reset=1, valid_in=0; reg [7:0] data_in=0;
wire [2:0] index; wire found,valid_out;
selected dut(clk, reset, data_in, valid_in, index, found, valid_out);
always #5 clk=~clk;
initial begin
#6; if(index!==0 || found!==0 || valid_out!==0) $fatal;
reset=0; data_in=8'b10110000; valid_in=1;
#10; if(index!==4 || found!==1 || valid_out!==1) $fatal;
data_in=0; valid_in=0;
#10; if(index!==0 || found!==0 || valid_out!==0) $fatal;
$display("EXPLICIT_CONTRACT_PASS"); $finish;
end
endmodule
''')
    exe = tmp_path / 'run.vvp'
    built = subprocess.run(['iverilog', '-g2012', '-s', 'tb', '-o', str(exe), str(dut)], capture_output=True, text=True)
    assert built.returncode == 0, built.stderr
    ran = subprocess.run(['vvp', str(exe)], capture_output=True, text=True)
    assert ran.returncode == 0 and 'EXPLICIT_CONTRACT_PASS' in ran.stdout


@pytest.mark.parametrize('duty,verdict', [('', 'PASS'), (' Duty cycle is 25%.', 'PASS'), (' Duty cycle is 50%.', 'BLOCK')])
def test_f003_native_waveform_compares_only_stated_duty(duty, verdict):
    import clock_divider_ratio_oracle_check as check
    if not check._iverilog():
        pytest.skip('native simulator unavailable')
    rtl = '''module divider(input clk, input rst_n, output reg clk_div);
    reg [1:0] count;
    always @(posedge clk or negedge rst_n)
      if(!rst_n) begin count<=0; clk_div<=0; end
      else begin count<=count+1; clk_div<=(count==0); end
    endmodule'''
    r = check.analyze(rtl, 'A clock divider divides the input clock by 4.' + duty)
    assert r['verdict'] == verdict, r
    assert r['measured_ratio'] == 4


def test_f003_candidate_default_cannot_supply_expected_ratio():
    import clock_divider_ratio_oracle_check as check
    ports = {'clk': ('input', 1), 'out': ('output', 1)}
    assert check.derive_contract('A clock divider using DIV.', ports, {'DIV': 7}, 'out', True) is None


def test_f003_default_is_bound_to_its_named_parameter():
    import clock_divider_ratio_oracle_check as check
    assert check._spec_param_defaults('A clock divider. Parameter NUM_DIV default 4.') == {'NUM_DIV': 4}
    assert check._spec_param_defaults('The NUM_DIV parameter specifies the division factor, default 4.') == {'NUM_DIV': 4}
    assert check._spec_param_defaults('A clock generator. Parameter PERIOD=40.') == {'PERIOD': 40}
    assert check._spec_param_defaults('Parameter NUM_DIV=4. Parameter NUM_DIV=8.') == {}
    assert check.derive_contract('A clock generator. Parameter CHANNELS=40.', {}, {}, 'out', False) is None


def test_f003_native_candidate_cannot_override_input_default():
    import clock_divider_ratio_oracle_check as check
    if not check._iverilog():
        pytest.skip('native simulator unavailable')
    rtl = '''module divider #(parameter NUM_DIV=8)(input clk, input rst_n, output reg clk_div);
    integer count;
    always @(posedge clk or negedge rst_n)
      if(!rst_n) begin count<=0; clk_div<=0; end
      else if(count==NUM_DIV/2-1) begin count<=0; clk_div<=~clk_div; end
      else count<=count+1;
    endmodule'''
    r = check.analyze(rtl, 'A clock divider using NUM_DIV. Parameter NUM_DIV default 4.')
    assert r['verdict'] == 'BLOCK' and r['failure'] == 'ratio_mismatch', r
    assert r['expected_ratio'] == 4 and r['measured_ratio'] == 8


def test_f003_duty_bound_is_not_an_unstated_percentage_band():
    import clock_divider_ratio_oracle_check as check
    if not check._iverilog():
        pytest.skip('native simulator unavailable')
    rtl = '''module generator #(parameter PERIOD=40)(output reg clk);
    initial begin clk=0; forever begin #15 clk=1; #25 clk=0; end end
    endmodule'''
    r = check.analyze(rtl, 'A clock generator. Parameter PERIOD=40. Duty cycle is 60%.')
    assert r['verdict'] == 'BLOCK' and r['failure'] == 'duty_mismatch', r
    assert r['measured_duty'] == 0.625


def test_f003_ratio_has_only_trace_uncertainty_not_a_fixed_acceptance_band():
    import clock_divider_ratio_oracle_check as check
    if not check._iverilog():
        pytest.skip('native simulator unavailable')
    rtl = '''module divider(input clk, input rst_n, output reg clk_div);
    integer count; reg phase;
    always @(clk or negedge rst_n)
      if(!rst_n) begin count<=0; phase<=0; clk_div<=0; end
      else begin
        clk_div <= (count==0);
        if(count == (phase ? 7 : 6)) begin count<=0; phase<=~phase; end
        else count<=count+1;
      end
    endmodule'''
    r = check.analyze(rtl, 'A frequency divider generating a 3.5x division using double-edge clocking.')
    assert r['verdict'] == 'BLOCK' and r['failure'] == 'ratio_mismatch', r
    assert r['measured_ratio'] == 3.75 and r['expected_ratio'] == 3.5


def test_f003_unsupported_tolerance_stays_unresolved():
    import clock_divider_ratio_oracle_check as check
    assert check.derive_contract('A clock divider divides the input clock by 4 with a tolerance of 5%.', {}, {}, 'out', True) is None


def test_f003_stated_duty_is_checked_per_observed_cycle():
    import clock_divider_ratio_oracle_check as check
    if not check._iverilog():
        pytest.skip('native simulator unavailable')
    rtl = '''module divider(input clk, input rst_n, output reg clk_div);
    reg [1:0] count; reg phase;
    always @(posedge clk or negedge rst_n)
      if(!rst_n) begin count<=0; phase<=0; clk_div<=0; end
      else begin count<=count+1; if(count==3) phase<=~phase;
        clk_div <= (count < (phase ? 3 : 1)); end
    endmodule'''
    r = check.analyze(rtl, 'A clock divider divides the input clock by 4. Duty cycle is 50%.')
    assert r['verdict'] == 'BLOCK' and r['failure'] == 'duty_mismatch', r


@pytest.mark.parametrize('reset', ['rst', 'rst_n'])
def test_f003_reset_value_is_observed_during_the_stated_reset(reset):
    import clock_divider_ratio_oracle_check as check
    if not check._iverilog():
        pytest.skip('native simulator unavailable')
    rtl = '''module divider(input clk, input RESET, output clk_div);
    reg count=0, state=0;
    always @(posedge clk or posedge RESET)
      if(RESET) begin count<=0; state<=0; end
      else if(count) begin count<=0; state<=~state; end else count<=1;
    assign clk_div = RESET ? 1'b1 : state;
    endmodule'''.replace('RESET', reset)
    spec = ('A clock divider divides the input clock by 4. Use an active-high reset '
            + reset + '. clk_div is reset to zero.')
    r = check.analyze(rtl, spec)
    assert r['verdict'] == 'BLOCK' and r['failure'] == 'reset_value_mismatch', r


@pytest.mark.parametrize('duty,expected', [('', False), (' Duty cycle is 25%.', True)])
def test_f003_duty_requires_input(duty, expected):
    import clock_divider_ratio_oracle_check as check
    c = check.derive_contract('A clock divider divides the input clock by 4.' + duty,
                              {}, {}, 'out', True)
    assert c is not None
    assert c.duty_check is expected


def test_f004_lint_request_does_not_invent_grading_scope():
    import spec_lint_review_detect
    r = spec_lint_review_detect.detect_lint_review('Perform a lint code review. Fix WIDTH warnings only; keep other warnings in scope unchanged.')
    assert r['is_lint_review']
    for text in ['graded axis', 'EVERY warning', '-Wno-EOFNEWLINE', 'pre-existing']:
        assert text not in r['requirement']


def test_f005_arithmetic_guidance_has_no_named_answer_justification():
    import rtl_hygiene_lint
    assert 'golden CVDP' not in rtl_hygiene_lint.rule_multiop_arith_width_consistency.__doc__
    assert 'golden CVDP' not in rtl_hygiene_lint.rule_booth_shift_before_signext.__doc__


def test_f006_binary_stimulus_does_not_declare_width():
    import spec_complete_extract as extract
    r = extract.assess_spec('Input operand feeds output result.', ['operand'], ['result'],
                            tb='dut.operand.value = random.randint(0, 1)')
    assert not any(p['name'] == 'operand' and p['width'] is not None for p in r['interface'])
    assert any('operand' in g['detail'] for g in r['gaps'])


def test_f006_explicit_header_width_survives():
    import spec_complete_extract as extract
    r = extract.assess_spec('Pass operand to result.', ['operand'], ['result'],
                            ctx_widths={'operand': 8, 'result': 8})
    assert {p['name']: p['width'] for p in r['interface']} == {'operand': 8, 'result': 8}


def test_f026_author_contract_uses_sanitized_metadata_only(tmp_path):
    import cvdp_gate
    path = tmp_path / 'input.jsonl'
    path.write_text(json.dumps({'id': 'synthetic', 'output': {'context': {'secret.v': 'PRIVATE'} }}) + '\n')
    assert cvdp_gate._load_response_contract_map(path) == {}
    path.write_text(json.dumps({'id': 'synthetic', 'response_contract': {'files': ['public.v']}}) + '\n')
    assert cvdp_gate._load_response_contract_map(path) == {'synthetic': ['public.v']}


@pytest.mark.parametrize('row,removed,kept', [
    ('F007', 'register the input into two successive samples and XOR them', 'edge detection follows the input latency contract'),
    ('F008', 'default such reads to a combinational mux', 'register read timing follows the interface contract'),
    ('F009', 'apply it as the default handshake discipline', 'request and acknowledge follow the declared protocol'),
    ('F010', 'inputs are "synchronous to clk" (a registered input stage)', 'synchronous timing is distinct from a registered input stage'),
    ('F011', "matching the testbench's stimulus-hold convention", 'phase advancement follows the supplied event model'),
    ('F012', 'no register stage on the address phase', 'bus bridges preserve the supplied protocol and latency'),
    ('F013', 'carry bit replaces original MSB', 'stream upsizers preserve declared packing and timing'),
    ('F014', 'Insert exactly as many delay registers', 'chained pipelines align data and validity end to end'),
    ('F015', 'a status/error strobe a checker samples several cycles later must be HELD', 'value lifetime follows the declared consumer window'),
    ('F017', 'mismatches a Moore reference on ≈ HALF', 'named circuits follow their stated semantics'),
])
def test_f020_actual_lesson_delivery(row, removed, kept, tmp_path):
    import _lesson_digest
    assert _lesson_digest.render_lesson_digest(tmp_path) > 0
    body = (tmp_path / 'lessons.md').read_text()
    assert removed not in body, row
    assert kept in body, row
    assert 'current supplied input' in body


def test_f016_actual_db_delivery(tmp_path):
    import _lesson_digest
    assert _lesson_digest.render_ic_expert_db_digest(tmp_path, 'arbitration priority output ownership reset polarity synchronicity supplied FSM contract', k=100) > 0
    body = (tmp_path / 'ic_expert_db.md').read_text()
    assert 'Async active-high reset must clear both state and output registers' not in body
    assert 'reset polarity and reset synchronicity from the supplied FSM contract' in body


@pytest.mark.parametrize('topic,removed,kept', [
    ('axi stream datawidth upsizer format packing ready latency',
     'place exactly ONE register stage', 'Derive stream width conversion'),
    ('sipo multiblock crc ecc datapath data validity latency reset',
     'delayed by exactly the consumer', 'Align each validity event with its matching data'),
    ('edge change detector sampling latency mask reset',
     'A change/edge detector must compare', 'Derive an edge/change detector from the supplied sampling event'),
    ('optimization indices counters algorithmic maxima timing equivalence',
     'cuts 3 state bits to 2', 'Bound indices and counters by proven algorithmic maxima'),
    ('bus protocol bridge address phase byte lane downstream acceptance',
     'checker samples them mid-transfer', 'Gate completion on downstream acceptance'),
])
def test_f020_actual_db_delivery_has_no_forced_recipe(topic, removed, kept, tmp_path):
    import _lesson_digest
    assert _lesson_digest.render_ic_expert_db_digest(tmp_path, topic, k=100) > 0
    body = (tmp_path / 'ic_expert_db.md').read_text()
    assert removed not in body
    assert kept in body


def test_f019_no_score_denominator_exception():
    author = (ROOT / 'agents/ic-expert-agent.md').read_text()
    assert "flagged designs don't count against pass rate" not in author


@pytest.mark.parametrize('path,claim', [
    ('skills/benchmark-verify/SKILL.md', 'as complete as\n> the hidden scorer'),
    ('skills/spec-to-rtl/SKILL.md', 'or the hidden TB\n   will catch'),
    ('benchmark/gates_atomic.py', 'bug shapes the hidden TB will catch'),
])
def test_f018_local_coverage_does_not_claim_hidden_coverage(path, claim):
    body = (ROOT / path).read_text()
    assert claim not in body
    assert 'spec_coverage_check' in body or 'structural_emit_block' in body


def test_f023_measurement_convention_is_conditional():
    body = (ROOT / 'skills/spec-to-rtl/SKILL.md').read_text()
    assert 'Never change RTL to match an\ninapplicable measurement convention' in body
    assert '--event <start_port> --output <valid_port> --expect' in body


def test_f025_interface_parser_keeps_input_width():
    import port_parser
    ins, outs = port_parser.parse_ports('module selected(input [8:0] a, output [8:0] y); endmodule')
    assert ins == [('a', 9)] and outs == [('y', 9)]


def test_f027_verification_sources_stay_in_current_input_or_flow(tmp_path):
    import flow_native_adapters
    project = tmp_path / 'project'
    own = project / 'phase2/stage1/sim/tb_own.sv'
    own.parent.mkdir(parents=True)
    own.write_text('module tb_own; endmodule')
    outside = tmp_path / 'tb_private.sv'
    outside.write_text('module tb_private; endmodule')
    (own.parent / 'tb_link.sv').symlink_to(outside)
    assert own in flow_native_adapters.testbenches(project, {})
    supplied = project / 'input/verification/tb_public.sv'
    supplied.parent.mkdir(parents=True)
    supplied.write_text('module tb_public; endmodule')
    assert flow_native_adapters.testbenches(project, {'testbenches': [str(supplied)]}) == [supplied]
    assert flow_native_adapters.testbenches(project, {'testbenches': [str(outside)]}) == [outside]
    assert all(p.resolve() != outside for p in flow_native_adapters.testbenches(project, {}))


def test_f036_f037_f038_actual_author_tool_bundle(tmp_path):
    import emit_author_context
    import subprocess
    prompt = tmp_path / 'prompt.txt'
    prompt.write_text('Design a synchronous counter with the supplied reset and timing.')
    out = tmp_path / 'author'
    r = subprocess.run([sys.executable, str(Path(emit_author_context.__file__)),
                        '--prompt', str(prompt), '--out-dir', str(out)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    tools = out / 'author_tools'
    assert (tools / 'programs/port_parser.py').is_file()
    assert (tools / 'agents/ic_expert_db/ic_expert_db.json').is_file()
    assert not (tools / 'benchmark').exists()
    for name in ['tests', 'calibration', 'cvdp_complete_census_baseline.json', 'benchmark_golden_capture.py', 'verify_fail_triage.py', 'eda_image_preflight.py', 'harness_verdict_forgery_gate.py']:
        assert not (tools / 'programs' / name).exists()
    assert not list(tools.rglob('execution_modes_portfolio.json'))
    assert not list((ROOT / 'benchmark/canonical_samples').rglob('*.sv'))


def test_f038_sibling_symlink_is_not_copied(tmp_path):
    from blind_author_tools import stage
    source = tmp_path / 'source'
    (source / 'programs').mkdir(parents=True)
    (source / 'programs/public.py').write_text('VALUE = 9')
    outside = tmp_path / 'private.py'
    outside.write_text('PRIVATE = 61')
    (source / 'programs/linked.py').symlink_to(outside)
    staged = stage(tmp_path / 'author_tools', source)
    assert (staged / 'programs/public.py').read_text() == 'VALUE = 9'
    assert not (staged / 'programs/linked.py').exists()


def test_f038_context_refresh_discards_stale_private_output(tmp_path):
    from blind_author_tools import stage
    source = tmp_path / 'source'
    (source / 'programs').mkdir(parents=True)
    public = source / 'programs/public.py'
    public.write_text('VALUE = 9')
    output = stage(tmp_path / 'author_tools', source)
    (output / 'programs/tests').mkdir()
    (output / 'programs/tests/private.py').write_text('PRIVATE = 61')
    (output / 'programs/stale.py').write_text('STALE = 29')
    public.write_text('VALUE = 13')
    refreshed = stage(output, source)
    assert (refreshed / 'programs/public.py').read_text() == 'VALUE = 13'
    assert not (refreshed / 'programs/tests').exists()
    assert not (refreshed / 'programs/stale.py').exists()


def test_f039_staged_archetypes_keep_standards_without_supplying_task_facts(tmp_path):
    from blind_author_tools import stage
    tools = stage(tmp_path / 'tools')
    template = (tools / 'agents/class_kb/templates/crypto-engine.yaml').read_text()
    reference = (tools / 'agents/defaults/class_reference.yaml').read_text()
    lesson = (tools / 'agents/lessons/ic_expert_L1.md').read_text()
    assert 'FIPS-197' in template and 'block_width_bits' in template
    assert 'sha256_round_count' in reference
    for body in [template, reference]:
        assert 'Illustrative sample values' in body and 'not missing task facts' in body
    assert 'Populate values from the current\ninput' in lesson


@pytest.mark.parametrize('stated_top', [None, 'visible'])
def test_f001_public_gate_keeps_only_input_declared_names(stated_top, tmp_path):
    import subprocess
    import shutil
    import re
    if not shutil.which('iverilog') or not shutil.which('yosys'):
        pytest.skip('native frontend unavailable')
    key = 'cvdp_copilot_synthetic_widget_0001'
    source = 'module unit(input [7:0] a, output [7:0] y); assign y=a; endmodule\n'
    prompt = 'Pass the 8-bit input a to output y combinationally.'
    if stated_top:
        prompt += '\n```verilog\nmodule visible(input [7:0] a, output [7:0] y);\nendmodule\n```'
    batch, prompts, out = (tmp_path / n for n in ('draft.jsonl', 'input.jsonl', 'out.jsonl'))
    batch.write_text(json.dumps({'id': key, 'completion': source}) + '\n')
    prompts.write_text(json.dumps({'id': key, 'prompt': prompt}) + '\n')
    result = subprocess.run([sys.executable, str(ROOT / 'benchmark/cvdp_gate.py'),
                             '--batch', str(batch), '--prompts', str(prompts),
                             '--out', str(out)], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    rows = [json.loads(line) for line in out.read_text().splitlines() if line.strip()]
    assert len(rows) == 1
    names = set(re.findall(r'\bmodule\s+(\w+)', rows[0]['completion']))
    assert names == {'unit'} if stated_top is None else stated_top in names and names <= {'unit', stated_top}


def test_f031_recipe_and_result_boundaries_are_preserved(tmp_path):
    from _reference_flow_boundary import design_input_denial
    root = tmp_path / 'input/reference_flow'
    root.mkdir(parents=True)
    recipe = root / 'config.mk'
    recipe.write_text('export CLOCK_PERIOD = 10\n')
    assert design_input_denial(tmp_path, recipe) is None
    answer = root / 'expected_rules.json'
    answer.write_text('{}')
    assert design_input_denial(tmp_path, answer) is not None
    unknown = root / 'misc.json'
    unknown.write_text('{}')
    assert design_input_denial(tmp_path, unknown) is not None
