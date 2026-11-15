"""Native PDK and Magic comparison widths, including reviewed false matches."""
from decimal import Decimal
import json
from pathlib import Path
import re
import shutil
import subprocess

import pytest

import analog_pdk_availability as availability
from analog_lvs_comparison_prep import prepare_source_netlist

FIXTURES = Path(__file__).parent / 'fixtures/native_wrong_finger'


@pytest.fixture
def native(tmp_path):
    if not shutil.which('magic') or not shutil.which('netgen'):
        pytest.skip('native Magic and Netgen required')
    root = availability.local_pdks_root()
    if root is None:
        pytest.skip('selected native PDK required')
    pdk = Path(root) / 'ihp-sg13g2'
    calls = []

    def run(script):
        path = tmp_path / f'batch-{len(calls)}.tcl'
        path.write_text(script)
        calls.append(path)
        result = subprocess.run(['magic', '-dnull', '-noconsole', '-rcfile',
                                 str(pdk / 'libs.tech/magic/ihp-sg13g2.magicrc'), str(path)],
                                cwd=tmp_path, capture_output=True, text=True)
        (tmp_path / f'{path.stem}.log').write_text(result.stdout + result.stderr)
        assert result.returncode == 0, result.stdout + result.stderr
        return result.stdout

    return run, calls, pdk


@pytest.mark.parametrize('width,ng,fixture', [('.4649', 3, 'drawn.spice'),
                                            ('.57', 2, 'wrong056.spice')])
def test_wrong_drawn_finger_width_must_not_match(tmp_path, native, width, ng, fixture):
    run, calls, pdk = native
    raw = (FIXTURES / fixture).read_text()
    ports = re.search(r'(?im)^\.subckt\s+probe\s+(.+)$', raw)[1].split()
    mapped = ['B' if pin == 'B' else 'G' if pin == 'G'
              else 'D' if re.fullmatch('D[0-9]+', pin)
              else 'S' if re.fullmatch('S[0-9]+', pin) else None for pin in ports]
    assert all(mapped)
    layout = raw + '\n.subckt unit D G S B\nXdrawn ' + ' '.join(mapped) + ' probe\n.ends unit\n'
    source = f'.subckt unit D G S B\nMunit D G S B sg13_lv_nmos w={width}u l=1u ng={ng}\n.ends unit\n'
    comparison, stats = prepare_source_netlist(source, 'unit', magic_runner=run)
    assert stats['native_mos_widths'] == 1
    assert ('w=0.48u' if ng == 3 else 'w=0.58u') in comparison
    comparison = re.sub(r'(?m)^Munit\b', 'Xunit', comparison)
    (tmp_path / 'layout.spice').write_text(layout)
    (tmp_path / 'comparison.spice').write_text(comparison)
    result = subprocess.run(['netgen', '-batch', 'lvs', str(tmp_path / 'layout.spice') + ' unit',
                             str(tmp_path / 'comparison.spice') + ' unit',
                             str(pdk / 'libs.tech/netgen/ihp-sg13g2_setup.tcl'),
                             str(tmp_path / 'lvs.out'), '-json'],
                            cwd=tmp_path, capture_output=True, text=True)
    assert len(calls) == 1
    assert 'Circuits do NOT match uniquely' in result.stdout, result.stdout + result.stderr


def test_reviewer_690_widths_match_native_pdk_and_magic(native, record_testsuite_property):
    run, calls, _ = native
    oracle = (FIXTURES / 'reviewer_690.tcl').read_text()
    cases = re.findall(r'set cv \[sg13g2::(\w+)_convert \[list w (\S+) l (\S+) ng (\d+)\]\]', oracle)
    assert len(cases) == 690
    expected = {}
    for line in run(oracle).splitlines():
        if line.startswith('ROW '):
            _, index, total, scale, *_ = line.split()
            expected[int(index)] = Decimal(total) / Decimal(scale)
    assert len(expected) == 690
    source = '.subckt unit d g s b\n' + '\n'.join(
        f'M{i} d g s b {model} w={width} l={length} ng={ng}'
        for i, (model, width, length, ng) in enumerate(cases)) + '\n.ends unit\n'
    prepared, stats = prepare_source_netlist(source, 'unit', magic_runner=run)
    actual = {int(index): Decimal(width) for index, width in
              re.findall(r'(?m)^M(\d+) .*?\bw=([0-9.eE+-]+)u\b', prepared)}
    mismatch = [(i, str(expected[i]), str(actual.get(i))) for i in expected
                if expected[i] != actual.get(i)]
    record_testsuite_property('native_690_disagreements', json.dumps(mismatch))
    assert len(calls) == 2, 'one oracle process and one production batch for all 690 MOS'
    assert stats['native_mos_widths'] == 690
    assert not mismatch, mismatch[:20]


def test_unanswered_widths_keep_main_behavior():
    source = '.subckt unit d g s b\nM1 d g s b unknown w=.57u l=1u ng=2\n.ends unit\n'
    baseline, _ = prepare_source_netlist(source, 'unit')
    missing, _ = prepare_source_netlist(source, 'unit', magic_runner=lambda script: '')
    assert missing == baseline


def test_failed_magic_keeps_main_behavior():
    source = '.subckt unit d g s b\nM1 d g s b unknown w=.57u l=1u ng=2\n.ends unit\n'
    def unavailable(script):
        raise OSError('native Magic unavailable')
    baseline, _ = prepare_source_netlist(source, 'unit')
    actual, _ = prepare_source_netlist(source, 'unit', magic_runner=unavailable)
    assert actual == baseline


def test_unknown_converter_and_unsupported_cards_keep_main_widths(native):
    run, calls, _ = native
    source = ('.subckt unit d g s b\n'
              'M1 d g s b unknown w=.57u l=1u ng=2\n'
              'M2 d g s b sg13_lv_nmos w=.57u l=1u ng=2 nf=2\n'
              'M3 d g s b sg13_lv_nmos w=.57u l=1u\n'
              'M4 d g s b sg13_lv_nmos w=.57u l=1u ng=2\n'
              '.ends unit\n')
    baseline, _ = prepare_source_netlist(source, 'unit')
    actual, stats = prepare_source_netlist(source, 'unit', magic_runner=run)
    assert len(calls) == 1
    assert stats['native_mos_widths'] == 1
    for before, after in zip(baseline.splitlines(), actual.splitlines()):
        if before.startswith('M4 '):
            assert 'w=0.58u' in after
        else:
            assert before == after


def test_a6_consumes_one_native_batch_in_selected_runtime(tmp_path, native, monkeypatch):
    import analog_a6_native_pv as pv
    import analog_a8_hardmacro_emit as a8
    run, calls, pdk = native
    block = tmp_path / 'block'
    block.mkdir()
    source = block / 'unit.sp'
    source.write_text('.subckt unit d g s b\nM1 d g s b sg13_lv_nmos w=.57u l=1u ng=2\n.ends unit\n')
    (block / 'layout_provenance.json').write_text(json.dumps({
        'pdk_sources': {'magic_tech': str(pdk / 'libs.tech/magic/ihp-sg13g2.tech')}}))
    work = tmp_path / 'work'
    monkeypatch.setattr(pv, '_tool_on_path', lambda *args: 'klayout')
    monkeypatch.setattr(pv, '_to_container_path', lambda container, path: path)
    def magicrc(root, container, tech):
        assert container == 'selected-runtime' and tech == 'ihp-sg13g2'
        assert root == str(pdk.parent)
        return str(pdk / 'libs.tech/magic/ihp-sg13g2.magicrc')
    monkeypatch.setattr(a8, 'magicrc_for', magicrc)
    def execute(container, cmd, **kwargs):
        assert container == 'selected-runtime'
        if 'PDK_ROOT' in cmd:
            return 0, str(pdk.parent), ''
        if cmd.startswith('magic '):
            return 0, run((work / 'unit_mos_widths.tcl').read_text()), ''
        return 1, '', 'stop after comparison preparation'
    monkeypatch.setattr(pv, '_docker_exec', execute)
    monkeypatch.setattr(pv, '_docker_exec_raw', execute)
    pv._klayout_lvs_runset_runner('deck.lvs', 'raw.gds', str(source),
                                  'unit', 'selected-runtime', work)
    assert len(calls) == 1
    assert 'w=0.58u' in (work / 'unit_lvs_source.spice').read_text()
    assert 'w=.57u' in source.read_text()


def test_a6_local_runtime_resolves_native_magicrc_without_docker(tmp_path, native, monkeypatch):
    import analog_a6_native_pv as pv
    run, calls, pdk = native
    source = tmp_path / 'unit.sp'
    source.write_text('.subckt unit d g s b\nM1 d g s b sg13_lv_nmos w=.57u l=1u ng=2\n.ends unit\n')
    (tmp_path / 'layout_provenance.json').write_text(json.dumps({
        'pdk_sources': {'magic_tech': str(pdk / 'libs.tech/magic/ihp-sg13g2.tech')}}))
    work = tmp_path / 'work'
    monkeypatch.setattr(pv, '_tool_on_path', lambda *args: 'klayout')
    monkeypatch.setattr(pv, '_to_container_path', lambda container, path: path)
    def execute(container, cmd, **kwargs):
        assert container == 'host'
        if cmd.startswith('magic '):
            return 0, run((work / 'unit_mos_widths.tcl').read_text()), ''
        return 1, '', 'stop after comparison preparation'
    monkeypatch.setattr(pv, '_docker_exec', execute)
    pv._klayout_lvs_runset_runner('deck.lvs', 'raw.gds', str(source), 'unit', 'host', work)
    assert len(calls) == 1
    assert 'w=0.58u' in (work / 'unit_lvs_source.spice').read_text()
