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
                    + separator.join(rows[0][:-1]) + '\n'
                    + separator.join(rows[1]) + '\n')
    assert PST.read_waveform(path, simulator) == {
        'u/a': [(0.0, 1.0), (1e-9, 2.0)],
        'side': [(0.0, 3.0), (1e-9, 4.0)],
    }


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
