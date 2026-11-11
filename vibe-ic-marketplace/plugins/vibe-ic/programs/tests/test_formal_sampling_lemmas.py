"""Sampling helpers must prove with the preserved original native checks."""
import json
import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from formal_sampling_lemmas import MARKER, expand_sby


def test_marker_is_explicit_and_stays_inside_native_script():
    untouched = '[options]\nmode prove\n[script]\nprep -top fixture\n[files]\n'
    assert expand_sby(untouched) == untouched
    expanded = expand_sby(untouched.replace('prep -top fixture', 'prep -top fixture\n' + MARKER))
    assert 'read_rtlil ../model/sampling_after.il' in expanded
    assert 'vibeic_sampling_lemmas.py ' in expanded.split('[files]\n')[1]
    controls = expand_sby(untouched.replace('prep -top fixture', 'prep -top fixture\n' + MARKER + '\n# vibeic: control invariant Control*'))
    assert 'vibeic_invariant_lemmas.py' in controls and '--support=Control*' in controls
    scoped = untouched.replace('prep -top fixture', 'prep -top fixture\nkey: ' + MARKER + '\nkey: # vibeic: control invariant Control*')
    expanded = expand_sby(scoped)
    script = expanded.split('[script]\n')[1].split('[files]')[0]
    generated = script.splitlines()[1:]
    assert generated and all(line.startswith('key: ') for line in generated)
    with pytest.raises(AssertionError):
        expand_sby(scoped.replace('key: # vibeic: control invariant', '# vibeic: control invariant'))
    with pytest.raises(ValueError):
        expand_sby(untouched.replace('prep -top fixture', 'prep -top fixture\n# vibeic: control invariant Control'))
    for bad in [MARKER + '\n' + untouched, untouched + MARKER, untouched.replace('prep -top fixture', MARKER + '\n' + MARKER)]:
        with pytest.raises(AssertionError):
            expand_sby(bad)


@pytest.mark.parametrize('invariants', [False, True])
@pytest.mark.parametrize('target', ['good', 'false_original', 'false_strengthening'])
def test_native_helpers_cannot_hide_a_failed_original_or_strengthening(tmp_path, target, invariants):
    if any(shutil.which(tool) is None for tool in ('yosys', 'sby', 'bitwuzla')):
        pytest.fail('Run this gate through cpu_queue in the pinned stock EDA image')
    from flow_native_adapters import Commands, formal

    predicate = 'eq_q != (qa == qb)' if target == 'false_original' else 'eq_q == (qa == qb)'
    extra = 'ClockOnly: assert property (@(posedge clk) !clk);' if target == 'false_strengthening' else ''
    source = tmp_path / 'fixture.sv'
    source.write_text(f'''module fixture(input logic clk, input logic [7:0] a, b);
      logic [7:0] qa, qb;
      logic eq_q;
      logic valid = 0;
      logic [1:0] phase = 0;
      always @(posedge clk) begin
        qa <= a;
        qb <= b;
        eq_q <= (a == b);
        valid <= 1;
        phase <= (phase == 2) ? 0 : phase + 1;
      end
      Original: assert property (@(posedge clk) !valid || ({predicate}));
      Control: assert property (@(posedge clk) phase < 3);
      {extra}
    endmodule
    ''')
    control_marker = '# vibeic: control invariant Control' if invariants else ''
    deck = tmp_path / 'fixture.sby'
    deck.write_text(f'''[options]
mode prove
depth 40
timeout 300
multiclock on
aigsmt none

[engines]
smtbmc bitwuzla

[script]
read_slang --single-unit --no-synthesis-define --ignore-timing -DFORMAL --top fixture fixture.sv
prep -top fixture
{MARKER}
{control_marker}
prep -top fixture

[files]
{source}
''')
    if target == 'false_strengthening':
        original = deck.read_text()
        selection = "\n".join([
            "select -module fixture", "select -assert-count 1 c:ClockOnly",
            "select t:$check t:$assert %u c:ClockOnly %d", "chformal -assert -remove",
            "select *", "chformal -cover -remove", "opt_clean -purge",
        ])
        deck.write_text(original.replace(MARKER, selection).replace(control_marker, '') if control_marker
                        else original.replace(MARKER, selection))
        baseline = tmp_path / 'clocked-original'
        baseline.mkdir()
        measured = formal(tmp_path, baseline, {'top': 'fixture', 'properties': [str(deck)]}, Commands(baseline))
        assert any(row['name'] == 'SymbiYosys.' and row['status'] == 'PASS'
                   for row in measured['native_steps']), measured
        deck.write_text(original)
    output = tmp_path / 'native'
    output.mkdir()
    result = formal(tmp_path, output, {'top': 'fixture', 'properties': [str(deck)]}, Commands(output))
    rows = [row for row in result['native_steps'] if row['name'] == 'SymbiYosys.']
    assert len(rows) == 1, result
    expected = 'PASS' if target == 'good' else 'FAIL'
    assert rows[0]['status'] == expected, result
    before = output / 'proof_1_1/model/sampling_before.il'
    after = output / 'proof_1_1/model/sampling_after.il'
    metadata = json.loads(after.with_suffix('.relations.json').read_text())
    assert metadata['new_assumptions'] == 0
    assert metadata['comparison_transfers'] >= 1
    assert metadata['original_bytes_preserved']
    assert not {'source_sha256', 'output_sha256', 'generator_sha256'} & metadata.keys()
    # Read the retained artifact: every original check/FF is unchanged verbatim.
    assert after.read_text().startswith(before.read_text()[:-4])
    assert 'parameter \\FLAVOR "assume"' not in after.read_text()


def test_native_task_condition_retains_the_original_failure(tmp_path):
    """The public deck can add a marked task without changing its whole task."""
    from flow_native_adapters import Commands, formal

    source = tmp_path / 'fixture.sv'
    source.write_text('''module fixture(input logic clk, input logic [7:0] a, b);
      logic [7:0] qa, qb;
      logic eq_q;
      logic valid = 0;
      logic [1:0] phase = 0;
      always @(posedge clk) begin
        qa <= a;
        qb <= b;
        eq_q <= (a == b);
        valid <= 1;
        phase <= (phase == 2) ? 0 : phase + 1;
      end
      Original: assert property (@(posedge clk) !valid || eq_q == (qa == qb));
      Control: assert property (@(posedge clk) phase < 3);
      Bad: assert property (@(posedge clk) 1'b0);
    endmodule
    ''')
    deck = tmp_path / 'fixture.sby'
    deck.write_text(f'''[tasks]
whole_prove whole
scoped_prove key

[options]
mode prove
depth 40
timeout 300
multiclock on
aigsmt none

[engines]
smtbmc bitwuzla

[script]
read_slang --single-unit --no-synthesis-define --ignore-timing -DFORMAL --top fixture fixture.sv
prep -top fixture
key: select -module fixture
key: select -assert-count 2 c:Original c:Control %u
key: select t:$check t:$assert %u c:Original c:Control %u %d
key: chformal -assert -remove
key: select *
key: chformal -cover -remove
key: {MARKER}
key: # vibeic: control invariant Control
prep -top fixture

[files]
{source}
''')
    output = tmp_path / 'native'
    output.mkdir()
    result = formal(tmp_path, output, {'top': 'fixture', 'properties': [str(deck)]}, Commands(output))
    rows = {row['name']: row['status'] for row in result['native_steps'] if row['name'].startswith('SymbiYosys.')}
    assert rows == {'SymbiYosys.whole_prove': 'FAIL', 'SymbiYosys.scoped_prove': 'PASS'}, result
    assert result['exit_code'] != 0
    assert result['metrics']['unproved_required_properties'] == 1
    assert not list((output / 'proof_1_1').rglob('invariant_after.il'))
    metadata = list((output / 'proof_1_2').rglob('invariant_after.invariants.json'))
    assert len(metadata) == 1 and json.loads(metadata[0].read_text())['candidate_clauses'] > 0
    assert 'original_aig_sha256' not in json.loads(metadata[0].read_text())
