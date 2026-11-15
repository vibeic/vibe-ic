"""Table-reader controls. Synthetic tables do not establish IC acceptance."""
import json
from pathlib import Path
import subprocess
import sys

import pytest

import _plugin_tree  # noqa: F401
import path_spice_tool as PST
from test_step76_native_thresholds import fixture


@pytest.mark.parametrize('simulator,separator,index', [
    ('ngspice', ' ', False), ('xyce', ',', True), ('xyce', ' ', True),
])
def test_public_reader_keeps_every_node_and_last_normalized_column(tmp_path, simulator, separator, index):
    path = tmp_path / 'table'
    header = ['time', r'V(U\/A)', 'v(side)', 'u/a']
    rows = [['0', '8', '3', '1'], ['1e-9', '9', '4', '2']]
    if index:
        header.insert(0, 'Index')
        rows = [[str(i), *row] for i, row in enumerate(rows)]
    path.write_text(separator.join(header) + '\n\n'
                    + separator.join(rows[0]) + '\n'
                    + separator.join(rows[1]) + '\n')
    assert PST.read_waveform(path, simulator) == {
        'u/a': [(0.0, 1.0), (1e-9, 2.0)],
        'side': [(0.0, 3.0), (1e-9, 4.0)],
    }


def test_public_reader_still_converts_overwritten_duplicate_column(tmp_path):
    path = tmp_path / 'table'
    path.write_text('time V(U\\/A) u/a\n0 invalid 1\n')
    with pytest.raises(ValueError):
        PST.read_waveform(path, 'ngspice')


@pytest.mark.parametrize('simulator,separator,index', [
    ('ngspice', ' ', False), ('xyce', ',', True), ('xyce', ' ', True),
])
@pytest.mark.parametrize('only_side', [False, True])
def test_measure_still_rejects_invalid_unselected_values(tmp_path, simulator, separator, index, only_side):
    deck, _, sta = fixture(tmp_path)
    path = deck.with_suffix('.wave')
    header = ['time', 'v(side)'] if only_side else ['time', 'v(u/launch/q)', 'v(u/capture/d)', 'v(side)']
    rows = [['0', 'invalid']] if only_side else [
        [*line.split(), 'invalid'] for line in path.read_text().splitlines()[1:]]
    if index:
        header.insert(0, 'Index')
        rows = [[str(i), *row] for i, row in enumerate(rows)]
    path.write_text(separator.join(header) + '\n'
                    + '\n'.join(separator.join(row) for row in rows) + '\n')
    if simulator == 'xyce':
        deck.write_text(deck.read_text() + f'.print tran format=csv file={path}\n')
    with pytest.raises(ValueError):
        PST.measure(deck, simulator, sta, {})


@pytest.mark.parametrize('simulator,separator,index', [
    ('ngspice', ' ', False), ('xyce', ',', True), ('xyce', ' ', True),
])
def test_measure_keeps_native_delay_across_table_formats(tmp_path, simulator, separator, index):
    deck, _, sta = fixture(tmp_path)
    path = deck.with_suffix('.wave')
    lines = path.read_text().splitlines()
    header = [*lines[0].split(), 'v(unrelated)', 'u/launch/q']
    rows = [line.split() for line in lines[1:]]
    rows = [[row[0], '0', row[2], '9', row[1]] for row in rows]
    if index:
        header.insert(0, 'Index')
        rows = [[str(i), *row] for i, row in enumerate(rows)]
    path.write_text(separator.join(header) + '\n\n'
                    + '\n'.join(separator.join(row) for row in rows) + '\n')
    if simulator == 'xyce':
        deck.write_text(deck.read_text() + f'.print tran format=csv file={path}\n')
    assert PST.measure(deck, simulator, sta, {}) == {
        'status': 'MEASURED', 'spice_ns': pytest.approx(2),
        'start_pin': 'u/launch/Q', 'end_pin': 'u/capture/D', 'edges': ['rise', 'rise'],
    }


@pytest.mark.parametrize('simulator,separator,index', [
    ('ngspice', ' ', False), ('xyce', ',', True), ('xyce', ' ', True),
])
@pytest.mark.parametrize('damage', ['short', 'long', 'bad_index', 'nonfinite_time', 'nonfinite_signal', 'empty_csv', 'extra_csv'])
@pytest.mark.parametrize('consumer', ['public', 'measure'])
def test_malformed_nonempty_samples_are_rejected(tmp_path, simulator, separator, index, damage, consumer):
    if damage == 'bad_index' and not index:
        pytest.skip('Only Xyce has an Index column')
    if damage in ('empty_csv', 'extra_csv') and separator != ',':
        pytest.skip('Only CSV has empty delimited fields')
    deck, _, sta = fixture(tmp_path)
    path = deck.with_suffix('.wave')
    header = ['time', 'v(u/launch/q)', 'v(u/capture/d)']
    rows = [line.split() for line in path.read_text().splitlines()[1:]]
    if index:
        header.insert(0, 'Index')
        rows = [[str(i), *row] for i, row in enumerate(rows)]
    if damage == 'short':
        rows[2].pop()
    elif damage == 'long':
        rows[2].append('0')
    elif damage == 'bad_index':
        rows[2][0] = 'not-a-number'
    elif damage == 'nonfinite_time':
        rows[2][int(index)] = 'NaN'
    elif damage == 'nonfinite_signal':
        rows[2][-1] = 'inf'
    elif damage == 'empty_csv':
        rows[2][-1] = ''
    else:
        rows[2].append('')
    path.write_text(separator.join(header) + '\n' + '\n'.join(separator.join(r) for r in rows) + '\n')
    if simulator == 'xyce':
        deck.write_text(deck.read_text() + f'.print tran format=csv file={path}\n')
    with pytest.raises(ValueError):
        if consumer == 'public':
            PST.read_waveform(path, simulator)
        else:
            PST.measure(deck, simulator, sta, {})


def test_xyce_native_prn_trailer_and_blank_lines(tmp_path):
    path = tmp_path / 'table'
    path.write_text('Index TIME V(in)\n0 0 0\n\n1 1e-9 1\nEnd of Xyce(TM) Simulation\n\n')
    assert PST.read_waveform(path, 'xyce') == {'in': [(0.0, 0.0), (1e-9, 1.0)]}
    with path.open('a') as output:
        output.write('2 2e-9 0\n')
    with pytest.raises(ValueError):
        PST.read_waveform(path, 'xyce')


def _write_wide_table(path, count):
    unrelated = ' 1.00000000e-01' * 128
    with path.open('w') as table:
        table.write('time v(u\\/launch/q) v(u\\/capture/d) '
                    + ' '.join(f'v(side_{i})' for i in range(128)) + '\n')
        for i in range(count):
            a = 1.2 if i >= count - 4 else 0.0
            b = 1.8 if i >= count - 2 else 0.0
            table.write(f'{i * 1e-9:.12g} {a} {b}{unrelated}\n')


@pytest.mark.skipif(sys.platform != 'linux', reason='Linux address-space budget')
def test_measure_wide_table_with_limited_address_space(tmp_path):
    deck, _, sta = fixture(tmp_path)
    script = '''
import json
from pathlib import Path
import resource
import sys
sys.path.insert(0, sys.argv[1])
import path_spice_tool as spice
budget = 256 * 1024 * 1024
resource.setrlimit(resource.RLIMIT_AS, (budget, budget))
print(json.dumps(spice.measure(Path(sys.argv[2]), 'ngspice', json.loads(sys.argv[3]), {})))
'''
    results = []
    for count in (8, 50_000):
        _write_wide_table(deck.with_suffix('.wave'), count)
        run = subprocess.run([sys.executable, '-c', script, str(Path(PST.__file__).parent),
                              str(deck), json.dumps(sta)], capture_output=True, text=True, timeout=60)
        assert run.returncode == 0, run.stderr
        measured = json.loads(run.stdout)
        assert measured['status'] == 'MEASURED'
        assert measured['spice_ns'] == pytest.approx(2)
        results.append(measured)
    assert results[0]['start_pin'] == results[1]['start_pin'] == 'u/launch/Q'
    assert results[0]['end_pin'] == results[1]['end_pin'] == 'u/capture/D'
    assert results[0]['edges'] == results[1]['edges'] == ['rise', 'rise']
