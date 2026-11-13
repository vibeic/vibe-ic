"""Input-authorized behavior survives removal of benchmark-shaped transformations."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import aid_class_rtl_gen as aid
import iface_conformance_v2 as iface
import rtl_hygiene_lint as hygiene
import shape_b_sample_export as export
import gate_directed_rtl_repair as repair
import clock_divider_phase_form_check as phase


PHASE_OR = '''module div(input clk, input rst_n, output clk_div);
reg clk_div1, clk_div2;
always @(posedge clk or negedge rst_n)
 if (!rst_n) clk_div1 <= 0; else clk_div1 <= ~clk_div1;
always @(negedge clk or negedge rst_n)
 if (!rst_n) clk_div2 <= 0; else clk_div2 <= ~clk_div2;
assign clk_div = clk_div1 | clk_div2;
endmodule
'''
SOURCE = 'module unit(input [7:0] a, output [7:0] y); assign y=a; endmodule\n'


def aid_input(root, op='0x74'):
    docs = root / 'phase1/generated_docs'
    docs.mkdir(parents=True)
    (docs / 'L3_CMD_PROTOCOL.json').write_text(json.dumps({
        'commands': [{'opcode': op}], 'crc_parameters': {'init_hex': "8'hA5"}}))
    (docs / 'L8_TIMING_SPEC.json').write_text(json.dumps({
        'timing_constants': [{'name': 'T_BIT0_LOW_TICKS', 'value': 391}]}))


def test_h06_no_unrequested_get_info_stub(tmp_path):
    aid_input(tmp_path)
    aid.gen(tmp_path, spec_compliance=True)
    fsm = (tmp_path / 'phase2/stage1/rtl/main_fsm.sv').read_text()
    assert "8'h76: begin" not in fsm
    assert 'PASS_GET_INFO' not in fsm


def test_h06_required_get_info_declines_instead_of_stub(tmp_path):
    aid_input(tmp_path, '0x76')
    with pytest.raises(ValueError, match='GET_INFO'):
        aid.gen(tmp_path, spec_compliance=True)
    assert not list((tmp_path / 'phase2/stage1/rtl').glob('*.v'))


def test_h06_input_timing_and_crc_survive(tmp_path):
    aid_input(tmp_path)
    aid.gen(tmp_path, spec_compliance=True)
    rtl = tmp_path / 'phase2/stage1/rtl'
    assert "8'hA5" in (rtl / 'crc8.v').read_text()
    assert '391' in (rtl / 'rtl_constants_pkg.sv').read_text()


def test_h12_export_never_reads_adjacent_or_dataset_testbench(tmp_path, monkeypatch):
    rtl = tmp_path / 'project/phase2/stage1/rtl'
    rtl.mkdir(parents=True)
    (rtl / 'unit.v').write_text(SOURCE)
    dataset = tmp_path / 'dataset'
    case = dataset / 'unit'
    case.mkdir(parents=True)
    for path in [case / 'testbench.v', rtl.parent / 'tb.v']:
        path.write_text('module tb; unit #(.GUESSED(61)) dut(); endmodule\n')
    original = Path.read_text
    forbidden = {p.resolve() for p in [case / 'testbench.v', rtl.parent / 'tb.v']}
    def read(path, *args, **kwargs):
        assert path.resolve() not in forbidden, 'unauthorized testbench read'
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'read_text', read)
    result = export.export(rtl, 'unit', tmp_path / 'samples',
                           dataset=dataset, design='unit', project=tmp_path / 'project')
    assert result['verdict'] == 'PASS', result
    assert (tmp_path / 'samples/unit.v').read_text() == SOURCE


def test_h12_existing_input_parameter_and_order_survive(tmp_path):
    rtl = tmp_path / 'rtl'; rtl.mkdir()
    text = 'module unit #(parameter W=9)(input [W-1:0] a, output [W-1:0] y); assign y=a; endmodule\n'
    (rtl / 'unit.v').write_text(text)
    result = export.export(rtl, 'unit', tmp_path / 'samples')
    assert result['verdict'] == 'PASS', result
    assert (tmp_path / 'samples/unit.v').read_text() == text


def test_h02_phase_pattern_is_not_a_veto(tmp_path, capsys):
    rtl = tmp_path / 'div.v'; rtl.write_text(PHASE_OR)
    assert phase.main([str(rtl), '--strict']) == 0
    message = capsys.readouterr().out
    assert 'BLOCK' not in message and 'reset HIGH' not in message


def test_h03_export_does_not_impose_phase_form(tmp_path):
    rtl = tmp_path / 'div.v'; rtl.write_text(PHASE_OR)
    ok, findings = export.guard_export(rtl)
    assert ok, findings


def test_h10_no_phase_contract_does_not_force_repair():
    result = repair.repair(PHASE_OR, 'Divide the input frequency by five.')
    assert result.get('defect') != 'clock-divider-phase-form', result
    assert result.get('rtl') is None


def test_h04_record_id_cannot_require_module_case():
    assert not [f for f in iface.check_conformance('unit_123', '',
                'module Unit(input a, output y); assign y=a; endmodule')
                if f.kind == 'MODULE-NAME-CASE']


def test_h04_explicit_input_module_case_still_checked():
    findings = iface.check_conformance('unrelated_123',
        'module Unit(input a, output y); endmodule', SOURCE)
    assert any(f.kind == 'MODULE-NAME-CASE' for f in findings)


def test_h07_blocking_delay_toggle_is_advisory():
    src = 'module osc(output reg clk); initial clk=0; always #5 clk=~clk; endmodule'
    findings = hygiene.rule_delayed_blocking_clock_toggle(src, 'osc.v')
    assert findings and all(not f.block_eligible for f in findings)
    assert all('Use `<=' not in f.message for f in findings)


def test_h08_variable_input_is_not_rewritten_without_dialect(tmp_path):
    src = 'module unit(input reg a, output wire y); assign y=a; endmodule\n'
    path = tmp_path / 'unit.sv'; path.write_text(src)
    findings = [f for f in hygiene.lint_file(path) if f.rule == 'input-port-reg']
    assert all(not f.block_eligible for f in findings)
    assert all('must never' not in f.message for f in findings)


def test_h09_forward_reference_is_not_a_universal_error(tmp_path):
    src = 'module unit(input a, output y);\nassign y=later;\nwire later=a;\nendmodule'
    path = tmp_path / 'unit.sv'; path.write_text(src)
    assert not [f for f in hygiene.lint_file(path) if f.rule == 'use-before-declaration']


def test_h11_repair_advice_does_not_force_history_or_discard():
    advice = str(repair.NOT_REPAIRABLE.get('edge-history-reset-to-constant', {}))
    assert 'prev <= sig' not in advice
    assert 'discard the first' not in advice


def test_h05_cli_does_not_guess_an_alias(tmp_path):
    import leaf_typo_alias_emit as alias
    rtl = tmp_path / 'substractor.v'
    rtl.write_text('module substractor(input a, output y); assign y=a; endmodule\n')
    assert alias.main(['--rtl', str(rtl), '--leaf', 'substractor']) == 0
    assert sorted(p.name for p in tmp_path.glob('*.v')) == ['substractor.v']


def test_h05_explicit_adapter_keeps_input_ports_and_parameters():
    from leaf_typo_alias_emit import emit_alias_wrapper
    text = emit_alias_wrapper('unit', 'public_unit',
        [('input', '[W-1:0]', 'a'), ('output', '[W-1:0]', 'y')],
        param_block='parameter W=9', param_names=['W'])
    assert 'module public_unit' in text
    assert '.W(W)' in text and '.a(a)' in text and '.y(y)' in text


def run_fix(path):
    import subprocess
    return subprocess.run([sys.executable, str(Path(hygiene.__file__)),
                           '--fix', str(path)], capture_output=True, text=True)


@pytest.mark.parametrize('operator', ['=', '<='])
def test_h07_fix_preserves_explicit_scheduling_without_contract(tmp_path, operator):
    path = tmp_path / 'osc.sv'
    src = f'`timescale 1ns/1ps\nmodule osc(output reg clk); initial clk=0; always #5 clk {operator} ~clk; endmodule\n'
    path.write_text(src)
    result = run_fix(path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert path.read_text() == src


def test_h08_fix_preserves_variable_port_type(tmp_path):
    path = tmp_path / 'unit.sv'
    src = 'module unit(input reg a, output wire y); assign y=a; endmodule\n'
    path.write_text(src)
    result = run_fix(path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert path.read_text() == src


def test_h09_explicit_frontend_option_owns_declaration_order(tmp_path):
    src = 'module unit(input a, output y);\nassign y=later;\nwire later=a;\nendmodule\n'
    path = tmp_path / 'unit.sv'; path.write_text(src)
    import subprocess
    compiled = subprocess.run(['yosys', '-p',
        f'read_slang --allow-use-before-declare --top unit {path}; hierarchy -check -top unit; proc; check -assert'],
        capture_output=True, text=True)
    assert compiled.returncode == 0, compiled.stdout + compiled.stderr
    assert not [f for f in hygiene.lint_file(path) if f.rule == 'use-before-declaration']


def test_h09_selected_native_frontend_still_rejects_unresolved_name(tmp_path):
    path = tmp_path / 'unit.sv'
    path.write_text('`default_nettype none\nmodule unit(input a, output y); assign y=missing; endmodule\n')
    with pytest.raises(ValueError, match='native Yosys elaboration failed'):
        hygiene._native_driver_view([path], 'unit', [], [], [], tmp_path / 'native')


def test_h12_named_tb_override_cannot_add_a_parameter(tmp_path):
    rtl = tmp_path / 'rtl'; rtl.mkdir()
    (rtl / 'unit.v').write_text(SOURCE)
    case = tmp_path / 'dataset/unit'; case.mkdir(parents=True)
    (case / 'testbench.v').write_text(
        'module tb; reg [7:0] a; wire [7:0] y; unit #(.GUESSED(61)) dut(a,y); endmodule\n')
    result = export.export(rtl, 'unit', tmp_path / 'samples',
                           dataset=case.parent, design='unit')
    assert result['verdict'] == 'PASS', result
    assert (tmp_path / 'samples/unit.v').read_text() == SOURCE


def test_h11_no_rearming_contract_does_not_escalate_history_shape():
    text = """module edge_unit(input clk, input rst_n, input sig, output rise);
reg prev;
always @(posedge clk or negedge rst_n)
 if (!rst_n) prev <= 0; else prev <= sig;
assign rise = sig & ~prev;
endmodule
"""
    result = repair.repair(text, 'Detect rising transitions of sig.')
    assert result.get('defect') != 'edge-history-reset-to-constant', result
    assert result.get('rtl') is None


@pytest.mark.parametrize('style', ['blocking', 'nonblocking'])
def test_h07_declared_scheduling_survives_no_contract(tmp_path, style):
    operator = '=' if style == 'blocking' else '<='
    text = f'`timescale 1ns/1ps\nmodule osc(output reg clk); initial clk=0; always #5 clk {operator} ~clk; endmodule\n'
    path = tmp_path / 'osc.sv'; path.write_text(text)
    assert export.guard_export(path)[0]
    assert path.read_text() == text



def test_h12_explicit_input_order_adapter_preserves_interface():
    text = export.reorder_top_ports(SOURCE, 'unit', port_order=['y', 'a'])
    assert text.index('output [7:0] y') < text.index('input [7:0] a')
    assert 'assign y=a;' in text
    assert export.reorder_top_ports(SOURCE, 'unit', port_order=['unknown']) == SOURCE



def test_h11_standalone_has_no_rearming_verdict_without_input_contract(tmp_path):
    import edge_history_reset_phantom_check as history
    text = """module edge_unit(input clk, input rst_n, input sig, output rise);
reg prev;
always @(posedge clk or negedge rst_n)
 if (!rst_n) prev <= 0; else prev <= sig;
assign rise = sig & ~prev;
endmodule
"""
    findings, status = history.check_text(text)
    assert status == 'NOT_MEASURED'
    assert findings and all(f.severity == 'INFO' for f in findings)
    assert all('discard the first' not in f.message for f in findings)
    path = tmp_path / 'edge_unit.v'; path.write_text(text)
    result = history.audit(str(path))
    assert result.passed is None and result.summary['violations'] is None
    import subprocess
    cli = subprocess.run([sys.executable, history.__file__, str(path), '--strict', '--json'],
                         capture_output=True, text=True)
    assert cli.returncode == 0, cli.stdout + cli.stderr
    assert json.loads(cli.stdout)['passed'] is None



def test_h05_h12_author_instructions_require_input_contracts():
    agent = Path(__file__).resolve().parents[2] / 'agents/ic-expert-agent.md'
    text = agent.read_text()
    assert 'add a canonical-spelling passthrough alias wrapper' not in text
    assert 'decides it without judgment' not in text
    assert 'genre_order_policy(ic_class)' not in text
    assert 'the input explicitly names the compatibility interface' in text
    assert 'positional interfaces follow the declared input order' in text


@pytest.mark.parametrize("key", ["cvdp_copilot_neutral_widget_0001", "cvdp_copilot_other_device_0001"])
def test_public_emit_does_not_append_record_key_aliases(key, tmp_path):
    import subprocess
    import shutil
    if not shutil.which("iverilog") or not shutil.which("yosys"):
        pytest.skip("native frontend unavailable")
    plugin = Path(__file__).resolve().parents[2]
    batch, prompts, out = (tmp_path / n for n in ("draft.jsonl", "input.jsonl", "out.jsonl"))
    batch.write_text(json.dumps({"id": key, "completion": SOURCE}) + "\n")
    prompts.write_text(json.dumps({"id": key, "prompt": "Pass an 8-bit input a to the 8-bit output y combinationally."}) + "\n")
    result = subprocess.run([sys.executable, str(plugin / "benchmark/cvdp_gate.py"),
                             "--batch", str(batch), "--prompts", str(prompts),
                             "--out", str(out)], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    rows = [json.loads(line) for line in out.read_text().splitlines() if line.strip()]
    assert len(rows) == 1
    import re
    assert re.findall(r"\bmodule\s+(\w+)", rows[0]["completion"]) == ["unit"]


@pytest.mark.parametrize("leaf", ['', '   ', 'addr', 'alu', 'asyncronous', 'axi_stream_encode', 'barrel_shifter', 'combinatorial_alu', 'counter', 'counters', 'counting', 'deceiver', 'decode', 'decoded', 'decoder', 'decoders', 'decrement', 'demultiplex', 'deserialiser', 'divider', 'diviner', 'dut', 'encode', 'encoded', 'encoder', 'encoders', 'fast_multiplier', 'fifo', 'frobnicator', 'increment', 'multiplex', 'multiplier', 'mux', 'my_block', 'normaliser', 'parallel_in_serial_out', 'pipeline_mac', 'pipelined_subtractor', 'prim_diff_decode', 'ram', 'recorder', 'register', 'registered_output', 'registers', 'reminder', 'resister', 'rgb_color_decode', 'ripple_carry_adder', 'scheduled', 'serialiser', 'shifted', 'shifter', 'shifting', 'spi_core', 'substractor_multipler', 'subtract', 'subtractor', 'synchronus', 'syncronous', 'top', 'uart_tx', 'unidirectional_bridge', 'widget'])
def test_legitimate_names_keep_no_implicit_alias_cli_behavior(leaf, tmp_path):
    import leaf_typo_alias_emit as alias
    import re
    declared = leaf if re.fullmatch(r"[A-Za-z_]\w*", leaf) else "unit"
    path = tmp_path / "design.v"
    source = f"module {declared}(input a, output y); assign y=a; endmodule\n"
    path.write_text(source)
    assert alias.main(["--rtl", str(path), "--leaf", leaf]) == 0
    assert path.read_text() == source
    assert list(tmp_path.glob("*.v")) == [path]
