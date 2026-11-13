"""Native PDK and Magic comparison widths, including reviewed false matches."""
from decimal import Decimal
import json
import os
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
    comparison, _ = prepare_source_netlist(source, 'unit', magic_runner=run)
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
