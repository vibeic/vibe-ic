"""Native SDF records stay complete when cocotb shares simulator stdout."""
from pathlib import Path
import shutil

import pytest

from flow_native_adapters import Commands
from flow_native_verification import gls
from test_gls_stated_vector_workload import stated_bus_project


@pytest.mark.parametrize('path_length', [320, 412, 619])
def test_native_sdf_count_survives_cocotb_logging(tmp_path, monkeypatch, path_length):
    if not all(shutil.which(tool) for tool in ('iverilog', 'vvp', 'cocotb-config', 'make')):
        pytest.skip('Native Icarus and cocotb are required')
    # Fixed total lengths exercise native stdio boundaries independently of the pytest root.
    root = tmp_path
    while len(str(root)) < path_length:
        remaining = path_length - len(str(root))
        root = (root / ('p' * min(100, remaining - 1)) if remaining > 1
                else root.with_name(root.name + 'p'))
    root.mkdir(parents=True, exist_ok=True)
    bench, state, config = stated_bus_project(root / 'project', 'literal')
    directory = root / 'run/timing'
    directory.mkdir(parents=True)
    monkeypatch.setenv('COCOTB_RANDOM_SEED', '314159')
    result = gls(root / 'project', directory,
                 {'testbenches': [str(bench)], 'corners': ['min_fast']},
                 Commands(directory), state=state, config=config)
    rows = result['native_steps']
    assert len(rows) == 1
    assert rows[0]['sdf_delays_applied'] == 8, rows[0]
    assert rows[0]['sdf_errors'] == 0
    assert rows[0]['status'] == 'PASS'
    assert rows[0]['tests'] == rows[0]['passed'] == 2
    assert rows[0]['failures'] == 0
