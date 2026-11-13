import json
from pathlib import Path
import shutil
import subprocess
import pytest
import flow_atpg
import flow_native_adapters as adapters
import transition_fault_atpg_run as tdf
STD = '''library(std) { cell(STD_AND) { area:1;
pin(A) { direction:input; } pin(B) { direction:input; }
pin(Y) { direction:output; function:"A & B"; } } }'''
IO = '''library(io) { cell(IO_IN) { area:1;
pin(PAD) { direction:input; } pin(Y) { direction:output; function:"PAD"; } } }'''
CUT = '''module core(d,ff0,y,\\ff0.d );
input d;
input ff0;
output y;
output \\ff0.d ;
wire n;
IO_IN p(.PAD(d),.Y(n));
STD_AND u(.A(n),.B(ff0),.Y(y));
assign \\ff0.d =n;
endmodule
'''

def test_library_selection_keeps_the_used_pad_at_the_selected_corner(tmp_path):
    (std, io, unused, other) = [tmp_path / n for n in ['std.lib', 'io.lib', 'unused.lib', 'other.lib']]
    std.write_text(STD)
    io.write_text(IO)
    unused.write_text(IO.replace('IO_IN', 'UNUSED_IO'))
    other.write_text(IO)
    netlist = tmp_path / 'core.v'
    netlist.write_text(CUT)
    config = {'DEFAULT_CORNER': 'nom_tt', 'CELL_LIBS': {'nom_*': [str(std)]}, 'LIB': {'*': ['wrong.lib']}, 'PAD_LIBS': {'nom_*': [str(io)], 'slow_*': [str(other)]}, 'EXTRA_LIBS': [str(io), str(unused)]}
    assert flow_atpg._atpg_libraries(config, netlist) == (str(std), str(io))
    config['EXTRA_LIBS'].append(str(tmp_path / 'missing.lib'))
    assert flow_atpg._atpg_libraries(config, netlist)[-1] == str(tmp_path / 'missing.lib')

def test_transition_adapter_transports_every_selected_library(tmp_path, monkeypatch):
    (std, io, netlist) = [tmp_path / n for n in ['std.lib', 'io.lib', 'core.v']]
    std.write_text(STD)
    io.write_text(IO)
    netlist.write_text(CUT)

    def run(self, argv, **kwargs):
        argv = list(map(str, argv))
        assert [argv[i + 1] for (i, v) in enumerate(argv) if v == '--liberty'] == [str(std), str(io)]
        Path(argv[argv.index('--json') + 1]).write_text(json.dumps({'verdict': 'PASS', 'tdf_test_coverage_pct': 100}))
        self.records.append({'exit_code': 0, 'log': str(self.directory / 'native.log')})
        return subprocess.CompletedProcess(argv, 0)
    monkeypatch.setattr(adapters.Commands, 'run', run)
    (tmp_path / 'step').mkdir()
    result = flow_atpg.transition(tmp_path, tmp_path / 'step', state={'nl': str(netlist)}, config={'CLOCK_PORT': 'clk', 'DESIGN_NAME': 'core', 'LIB': {'*': [str(std)]}, 'PAD_LIBS': [str(io)]})
    assert result['native_steps'][0]['status'] == 'PASS'

def test_cli_preserves_single_library_and_accepts_a_complete_set(tmp_path, monkeypatch):
    seen = []

    def run(project, **kwargs):
        seen.append(kwargs['liberty'])
        return (0, {'verdict': 'PASS'})
    monkeypatch.setattr(tdf, 'run_tdf_atpg', run)
    for libs in [['std.lib'], ['std.lib', 'io.lib']]:
        args = [str(tmp_path), '--clock', 'clk', '--top', 'core', '--netlist', 'mapped.v', '--observe-only', '--json', str(tmp_path / 'out.json')]
        for lib in libs:
            args += ['--liberty', lib]
        assert tdf.main(args) == 0
    assert seen == ['std.lib', ['std.lib', 'io.lib']]

def test_external_directories_with_equal_filenames_have_distinct_mounts(tmp_path):
    project = tmp_path / 'project'
    project.mkdir()
    libraries = []
    for (name, content) in [('std', STD), ('io', IO)]:
        external = tmp_path / name
        external.mkdir()
        source = external / 'cells.lib'
        source.write_text(content)
        link = project / (name + '.lib')
        link.symlink_to(source)
        libraries.append(link.name)
    (paths, mounts) = tdf._resolve_liberties(project, libraries)
    assert paths == ('/libmnt_0/cells.lib', '/libmnt_1/cells.lib')
    assert mounts == [(str(tmp_path / 'std'), '/libmnt_0'), (str(tmp_path / 'io'), '/libmnt_1')]
    (single, old_mount) = tdf._resolve_liberty_mount(project, libraries[0])
    assert tdf._resolve_liberties(project, libraries[:1]) == ((single,), [old_mount])

def test_same_external_directory_reuses_one_mount(tmp_path):
    project = tmp_path / 'project'
    project.mkdir()
    external = tmp_path / 'models'
    external.mkdir()
    for name in ['one', 'two']:
        (external / (name + '.lib')).write_text(STD)
        (project / (name + '.lib')).symlink_to(external / (name + '.lib'))
    (paths, mounts) = tdf._resolve_liberties(project, ['one.lib', 'two.lib'])
    assert paths == ('/libmnt_0/one.lib', '/libmnt_0/two.lib')
    assert mounts == [(str(external), '/libmnt_0')]

def test_partial_library_structure_is_not_complete_sequential_authority(tmp_path, monkeypatch):
    (tmp_path / 'std.lib').write_text(STD)
    monkeypatch.setattr(tdf, '_run_in_docker', lambda *a, **k: (1, '', 'native file missing'))
    (text, source) = tdf._liberty_structure_text(tmp_path, ['std.lib', 'missing.lib'], None)
    assert text == ''
    assert 'incomplete selected Liberty set' in source
    assert 'unreachable' in source

@pytest.mark.skipif(shutil.which('yosys') is None, reason='Native Yosys required')
def test_native_complete_library_set_levelises_io_and_preserves_its_function(tmp_path, monkeypatch):
    project = tmp_path / 'project'
    project.mkdir()
    for (name, content) in [('std', STD), ('io', IO)]:
        folder = tmp_path / name
        folder.mkdir()
        (folder / 'cells.lib').write_text(content)
        (project / (name + '.lib')).symlink_to(folder / 'cells.lib')
    (project / 'cut.v').write_text(CUT)
    monkeypatch.setattr(tdf._CE, 'no_container_route', lambda : True)
    (only, mounts) = tdf._resolve_liberties(project, 'std.lib')
    (ok, reason) = tdf._gate_levelise(project, 'cut.v', only[0], 'core', 'before/flat.v', None, 30, extra_mounts=mounts)
    assert not ok and 'IO_IN' in reason
    (complete, mounts) = tdf._resolve_liberties(project, ['std.lib', 'io.lib'])
    (ok, reason) = tdf._gate_levelise(project, 'cut.v', list(complete), 'core', 'after/flat.v', None, 30, extra_mounts=mounts)
    assert ok, reason
    script = 'read_verilog after/flat.v; prep -top core; '
    script += '; '.join((f'sat -verify -set d {d} -set ff0 {q} -prove y {d & q}' for d in range(2) for q in range(2)))
    result = subprocess.run(['yosys', '-Q', '-T', '-p', script], cwd=project, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.count('no model found: SUCCESS') == 4

def test_sequential_declarations_include_every_selected_library(tmp_path):
    (tmp_path / 'std.lib').write_text(STD)
    (tmp_path / 'io.lib').write_text('''library(io) { cell(IO_FF) {
ff(IQ,IQN) { clocked_on:"CLK"; next_state:"D"; }
pin(CLK) { direction:input; } pin(D) { direction:input; }
pin(Q) { direction:output; function:"IQ"; } } }''')
    (text, source) = tdf._liberty_structure_text(tmp_path, ['std.lib', 'io.lib'], None)
    assert tdf._far.liberty_sequential_cells(text) == {'IO_FF'}
    assert 'std.lib' in source and 'io.lib' in source

@pytest.mark.skipif(shutil.which('yosys') is None, reason='Native Yosys required')
def test_native_gf180_input_and_output_pad_models_preserve_the_fixture_function(tmp_path, monkeypatch):
    import os
    root = os.environ.get('PDK_ROOT')
    library = Path(root) / 'gf180mcuD/libs.ref/gf180mcu_fd_io/lib/gf180mcu_fd_io__tt_025C_5v00.lib' if root else None
    if library is None or not library.is_file():
        pytest.skip('Native GF180 IO Liberty is required for this qualification fixture')
    (tmp_path / 'std.lib').write_text(STD)
    (tmp_path / 'cut.v').write_text('''module core(d,ff0,y,\\ff0.d );
input d;
input ff0;
output y;
output \\ff0.d ;
wire n,mid;
gf180mcu_fd_io__in_c p(.PAD(d),.Y(n),.PU(1'b0),.PD(1'b0),.VDD(1'b1),.DVDD(1'b1),.VSS(1'b0),.DVSS(1'b0));
STD_AND u(.A(n),.B(ff0),.Y(mid));
gf180mcu_fd_io__bi_24t out(.A(mid),.PAD(y),.IE(1'b0),.OE(1'b1),.CS(1'b1),.SL(1'b0),.PU(1'b0),.PD(1'b0),.VDD(1'b1),.DVDD(1'b1),.VSS(1'b0),.DVSS(1'b0));
assign \\ff0.d =n;
endmodule
''')
    monkeypatch.setattr(tdf._CE, 'no_container_route', lambda : True)
    (ok, reason) = tdf._gate_levelise(tmp_path, 'cut.v', str(tmp_path / 'std.lib'), 'core', 'before/flat.v', None, 30)
    assert not ok and 'gf180mcu_fd_io__' in reason
    selected = flow_atpg._atpg_libraries({'DEFAULT_CORNER': 'nom_tt_025C_5v00', 'LIB': {'*': [str(tmp_path / 'std.lib')]}, 'PAD_LIBS': {'*_tt_025C_5v00': [str(library)]}}, tmp_path / 'cut.v')
    assert selected == (str(tmp_path / 'std.lib'), str(library))
    (ok, reason) = tdf._gate_levelise(tmp_path, 'cut.v', list(selected), 'core', 'after/flat.v', None, 30)
    assert ok, reason
    script = 'read_verilog after/flat.v; prep -top core; '
    script += '; '.join((f'sat -verify -set d {d} -set ff0 {q} -prove y {d & q}' for d in range(2) for q in range(2)))
    result = subprocess.run(['yosys', '-Q', '-T', '-p', script], cwd=tmp_path, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.count('no model found: SUCCESS') == 4

    top, inputs, outputs, pairs = tdf.parse_cut_ports((tmp_path / 'after/flat.v').read_text())
    (tmp_path / 'miter.v').write_text(tdf.build_loc_miter(top, inputs, outputs, pairs))
    faults = [('mid', 'STR', "1'b0", "1'b0"), ('out_A', 'STR', "1'b0", "1'b0"),
              ('mid', 'STF', "1'b1", "1'b1")]
    batch = tdf._build_batch_script('after/flat.v', 'miter.v', top,
        faults, [name for name, _ in inputs])
    for relative, contents in batch.selection_files.items():
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents)
    script_path = tmp_path / 'native-atpg.ys'
    script_path.write_text(tdf._local_script(tmp_path, batch.script))
    result = subprocess.run(['yosys', '-Q', '-T', '-s', str(script_path)], cwd=tmp_path,
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert pairs and ('y', '') in outputs, repr((top, inputs, outputs, pairs)) + '\n' + (tmp_path / 'after/flat.v').read_text()
    results, _, setup = tdf._parse_batch_log(result.stdout, faults, [name for name, _ in inputs])
    assert setup and results == [('mid', 'STR', 'DET'), ('out_A', 'STR', 'DET'),
                                 ('mid', 'STF', 'RED')], repr((inputs, outputs, pairs)) + '\n' + (tmp_path / 'after/flat.v').read_text() + '\n' + (tmp_path / 'miter.v').read_text() + '\n' + result.stdout + result.stderr


def test_local_rewrite_does_not_rewrite_resolved_sources_or_other_mount_ids(tmp_path, monkeypatch):
    project = tmp_path / 'libmnt_3' / 'project'
    project.mkdir(parents=True)
    pdk = tmp_path / 'libmnt_4' / 'pdk'
    pdk.mkdir(parents=True)
    libraries, sources = [], []
    for index in range(11):
        folder = tmp_path / 'vendor' / ('libmnt_1' if index == 0 else str(index))
        folder.mkdir(parents=True)
        source = folder / 'cells.lib'
        source.write_text(STD)
        link = project / f'{index}.lib'
        link.symlink_to(source)
        libraries.append(link.name)
        sources.append(source)
    paths, mounts = tdf._resolve_liberties(project, libraries, pdk)
    script = '\n'.join('read_liberty ' + path for path in paths)
    script += '\nread_verilog /work/design.v\nread_liberty /pdk/native.lib\n'
    monkeypatch.setattr(tdf._CE, 'no_container_route', lambda: True)
    local = tdf._local_script(project, script, pdk, mounts)
    assert local.splitlines()[:11] == ['read_liberty ' + str(source) for source in sources]
    assert 'read_verilog ' + str(project / 'design.v') in local
    assert 'read_liberty ' + str(pdk / 'native.lib') in local
