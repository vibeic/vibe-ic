"""Source-bound active native generate-driver resolution, not basename credit."""
import copy
import shutil
import subprocess
import sys

import pytest

import rtl_hygiene_lint as lint

SOURCE = '''module child(input wire a, output wire y);
assign y=a;
endmodule
module outer #(parameter ACTIVE=1)(input wire [3:0] x, output wire [3:0] y);
genvar j;
generate
 if(ACTIVE) begin : active_scope
   wire [3:0] lanes;
   for(j=0;j<4;j=j+1) begin : loop_scope
     child u(.a(x[j]), .y(lanes[j]));
   end
   assign y=lanes;
 end else begin : inactive_scope
   assign y=0;
 end
endgenerate
endmodule
'''

def native_view(tmp_path, source=SOURCE, params=()):
    if not shutil.which('yosys'):
        pytest.skip('native Yosys required')
    probe = subprocess.run(['yosys', '-Q', '-T', '-p', 'help read_slang'],
                           capture_output=True, text=True)
    if 'read_slang' not in probe.stdout or 'No such command' in probe.stdout:
        pytest.skip('native SystemVerilog frontend required')
    path = tmp_path / 'outer.sv'
    path.write_text(source)
    design = lint._native_driver_view([path], 'outer', [], list(params),
                                      [tmp_path], tmp_path)
    assert design is not None
    return path, design

def target(path, line=8, symbol='lanes'):
    return lint.Finding(str(path), line, 'ERROR', 'undriven-wire', symbol,
                        'ordinary lexical missing-driver candidate')

def check(path, design, finding):
    return lint._resolve_native_driver_findings([finding], path, design)

def test_native_active_generated_wire_is_exact_source_bound(tmp_path):
    p, d = native_view(tmp_path)
    assert not check(p, d, target(p))
    assert not any(f.rule == 'undriven-wire' for f in lint.lint_file(p, d))

def test_inactive_generated_wire_is_not_credited_from_absent_graph(tmp_path):
    p, d = native_view(tmp_path, params=('ACTIVE=0',))
    assert check(p, d, target(p))
    assert not any(name.endswith('.lanes') for name in d['modules']['outer']['netnames'])

def test_sibling_same_name_needs_exact_declaration(tmp_path):
    p, d = native_view(tmp_path, SOURCE.replace(
        'assign y=0;', 'wire [3:0] lanes; assign lanes=x; assign y=lanes;'))
    # Active scoped net has no authority for the inactive sibling declaration.
    assert not check(p, d, target(p, 8))
    assert check(p, d, target(p, 14))

def test_partial_or_unknown_native_driver_proof_stays_blocking(tmp_path):
    p, d = native_view(tmp_path)
    mutated = copy.deepcopy(d)
    module = mutated['modules']['outer']
    n = next(v for k,v in module['netnames'].items() if k.endswith('.lanes'))
    one = n['bits'][0]
    for cell in module['cells'].values():
        for port, direction in cell['port_directions'].items():
            if direction in ('output', 'inout'):
                cell['connections'][port] = [b for b in cell['connections'][port] if b != one]
    assert check(p, mutated, target(p))
    n['bits'][0] = 'x'
    assert check(p, mutated, target(p))

def test_source_identity_wrong_file_line_column_or_missing_receipt(tmp_path):
    p, d = native_view(tmp_path)
    for replacement in ('other.sv:8.15-8.20',
                        f'{p}:9.15-9.20', f'{p}:8.1-8.6', ''):
        changed = copy.deepcopy(d)
        for key, value in changed['modules']['outer']['netnames'].items():
            if key.endswith('.lanes'):
                value['attributes']['src'] = replacement
        assert check(p, changed, target(p)), replacement
    stale = copy.deepcopy(d)
    p.write_text(p.read_text() + '\n')
    assert check(p, stale, target(p))

def test_all_generated_expansions_need_driven_bits(tmp_path):
    p, d = native_view(tmp_path)
    module = d['modules']['outer']
    n = next(v for k,v in module['netnames'].items() if k.endswith('.lanes'))
    extra = copy.deepcopy(n)
    extra['bits'] = [999999]
    module['netnames']['separate_scope.lanes'] = extra
    assert check(p, d, target(p))

@pytest.mark.parametrize('replacement', [
    '.y()',  # completely unconnected
    '.y(lanes[0])',  # repeated drive / incomplete bus
])
def test_native_bad_generated_driver_rejected(tmp_path, replacement):
    p = tmp_path / 'broken.sv'
    p.write_text(SOURCE.replace('.y(lanes[j])', replacement))
    result = subprocess.run([sys.executable, lint.__file__, '--top', 'outer',
                             str(p)], capture_output=True, text=True)
    assert result.returncode != 0
    assert 'native-elaboration-unresolved' in result.stdout

@pytest.mark.parametrize('origin', [None, '', 123, [], 'broken',
    'missing.sv:8.15-8.20'])
def test_unbound_same_basename_expansion_remains_blocking(tmp_path, origin):
    p, d = native_view(tmp_path)
    module = d['modules']['outer']
    n = next(v for k,v in module['netnames'].items() if k.endswith('.lanes'))
    extra = copy.deepcopy(n)
    extra['attributes']['src'] = origin
    module['netnames']['unknown_scope.lanes'] = extra
    assert check(p, d, target(p))

def test_valid_distinct_active_sibling_does_not_confuse_source_identity(tmp_path):
    source = SOURCE.replace('output wire [3:0] y);', 'output wire [3:0] y, output wire [3:0] z);').replace(
        'endgenerate\nendmodule', '''endgenerate
generate
 if(ACTIVE) begin : other_scope
   wire [3:0] lanes;
   assign lanes=x;
   assign z=lanes;
 end else begin
   assign z=0;
 end
endgenerate
endmodule''')
    p, d = native_view(tmp_path, source)
    lines = [n for n,line in enumerate(source.splitlines(),1) if 'wire [3:0] lanes;' in line]
    assert len(lines) == 2
    assert not check(p, d, target(p, lines[0]))
    assert not check(p, d, target(p, lines[1]))
    # Both source-qualified independent siblings were validated, not pooled.
    assert len([n for n in d['modules']['outer']['netnames'] if n.endswith('.lanes')]) == 2

@pytest.mark.parametrize('line_text', ['assign y=lanes;', 'child u(.a(x[j]), .y(lanes[j]));'])
def test_origin_at_usage_not_declaration_is_not_sibling_authority(tmp_path, line_text):
    p, d = native_view(tmp_path)
    module = d['modules']['outer']
    n = next(v for k,v in module['netnames'].items() if k.endswith('.lanes'))
    extra = copy.deepcopy(n)
    line, text = next((i,line) for i,line in enumerate(SOURCE.splitlines(),1)
                      if line_text in line)
    start = text.index('lanes') + 1
    extra['attributes']['src'] = f'{p}:{line}.{start}-{line}.{start+5}'
    module['netnames']['unknown_scope.lanes'] = extra
    assert check(p, d, target(p))

def test_active_and_inactive_scoped_same_basename_as_unqualified_wire(tmp_path):
    source = SOURCE.replace('genvar j;', 'wire [3:0] lanes;\nassign lanes=x;\ngenvar j;').replace(
        'assign y=0;', 'assign y=lanes;')
    lines = [n for n,line in enumerate(source.splitlines(),1) if 'wire [3:0] lanes;' in line]
    assert len(lines) == 2
    q = tmp_path/'active';q.mkdir()
    p, d = native_view(q, source)
    assert not check(p, d, target(p, lines[0]))
    assert not check(p, d, target(p, lines[1]))
    q = tmp_path/'inactive';q.mkdir()
    p, d = native_view(q, source, params=('ACTIVE=0',))
    assert not check(p, d, target(p, lines[0]))
    assert check(p, d, target(p, lines[1]))
