from pathlib import Path
import os
import signal
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import field_solver_spot_correlation as correlation


def test_spef_total_uses_name_map_and_units(tmp_path):
    path = tmp_path / 'net.spef'
    path.write_text('*C_UNIT 1 PF\n*NAME_MAP\n*1 clk\n*D_NET *1 0.123\n')
    assert correlation.spef_totals(path) == {'clk': pytest.approx(123)}


def test_core_rows_exclude_pad_ring(tmp_path):
    pytest.importorskip('klayout.db')
    path = tmp_path / 'chip.def'
    path.write_text('UNITS DISTANCE MICRONS 2000 ;\n'
                    'ROW A site 20000 20000 N DO 100 BY 1 STEP 1000 0 ;\n'
                    'ROW B site 20000 24000 FS DO 100 BY 1 STEP 1000 0 ;\n')
    assert str(correlation.core_bbox(path, .001)) == '(10000,10000;60000,14000)'


def test_fastercap_diagonal_is_grounded_total(tmp_path):
    path = tmp_path / 'matrix.csv'
    path.write_text('g1_clk;g2_neighbor\n1.2e-14;-2e-15\n-2e-15;8e-15\n')
    assert correlation.fastercap_total(path, 'clk') == (pytest.approx(12), 1)


def test_pieces_joined_through_a_pin_are_one_node(tmp_path):
    # Two conductors carry the net's name: their mutual term is internal.
    path = tmp_path / 'matrix.csv'
    path.write_text('g1_VSUBS;g2_clk;g3_clk;g4_clk_2\n'
                    '5e-14;-1e-14;-2e-14;-1e-15\n'
                    '-1e-14;1.5e-14;-1e-15;0\n'
                    '-2e-14;-1e-15;2.5e-14;0\n'
                    '-1e-15;0;0;3e-15\n')
    assert correlation.fastercap_total(path, 'clk') == (pytest.approx(38), 2)


def test_reader_without_rcx_state_is_not_measured_and_keeps_verdict(tmp_path):
    report = correlation.observe(tmp_path / 'openroad_rcx', {'PDK': 'gf180mcuD'})
    assert 'native_steps' not in report
    [observation] = report['observations']
    assert observation['status'] == 'NOT_MEASURED' and observation['limit'] is None


def test_stalled_gmres_is_not_a_measurement(tmp_path):
    (tmp_path / 'net__TOP').mkdir()
    (tmp_path / 'net__TOP' / 'TOP_FasterCap_Output.txt').write_text(
        'Iteration number #1\nError: not converging after 1000 iterations, norm of the residual is 0.027, '
        'while targeting 0.025\nTotal time: 1s\n')
    assert correlation.solver_not_converged(tmp_path).startswith('Error: not converging after 1000')
    (tmp_path / 'net__TOP' / 'TOP_FasterCap_Output.txt').write_text('Total time: 1s\n')
    assert correlation.solver_not_converged(tmp_path) is None


def test_live_gmres_failure_stops_only_the_failed_solver(tmp_path):
    log = tmp_path / 'TOP_FasterCap_Output.txt'
    failure = 'Error: not converging after 1000 iterations\n'
    log.write_text(failure)
    stamp = tmp_path / 'clock.gds'
    stamp.touch()
    input_mtime = stamp.stat().st_mtime
    os.utime(log, (input_mtime - 10, input_mtime - 10))
    with subprocess.Popen(['sleep', '60'], start_new_session=True) as solver:
        try:
            assert not correlation._solver_finished(solver, tmp_path, input_mtime)
            log.write_text(failure)
            assert correlation._solver_finished(solver, tmp_path, input_mtime)
            assert solver.returncode == -signal.SIGKILL
            assert correlation.solver_not_converged(tmp_path) == failure.strip()
        finally:
            if solver.poll() is None:
                solver.kill()


def _rcx_step(tmp_path):
    directory = tmp_path / 'openroad_rcx'
    directory.mkdir()
    (directory / 'state_out.json').write_text(
        '{"def": "chip.def", "spef": {"nom_*": "chip.nom.spef"}}')
    return directory, {'PDK': 'gf180mcuD', 'KLAYOUT_DEF_LAYER_MAP': 'pdk.map',
                       'TECH_LEFS': {'nom_*': 'tech.lef'}}


def test_search_trial_skips_the_solver(tmp_path, monkeypatch):
    from flow_explore import SEARCH_TRIAL
    directory, config = _rcx_step(tmp_path)
    monkeypatch.setenv(SEARCH_TRIAL, 'trial-7')
    monkeypatch.setattr(correlation, 'correlate', lambda cfg: pytest.fail('solver ran in a search trial'))
    [observation] = correlation.observe(directory, config)['observations']
    assert observation['status'] == 'NOT_MEASURED'
    assert observation['reason'] == 'Not run in a search trial.'


def test_normal_run_solves_with_the_step_thread_count(tmp_path, monkeypatch):
    from flow_explore import SEARCH_TRIAL
    directory, config = _rcx_step(tmp_path)
    monkeypatch.delenv(SEARCH_TRIAL, raising=False)
    monkeypatch.setenv('_OPENLANE_MAX_CORES', '6')
    monkeypatch.setattr(correlation.shutil, 'which', lambda name: '/bin/' + name)
    seen = {}

    def solved(cfg):
        seen.update(cfg)
        return {'observations': {'clock': {'status': 'OBSERVED'}}}

    monkeypatch.setattr(correlation, 'correlate', solved)
    [observation] = correlation.observe(directory, config)['observations']
    assert observation['status'] == 'OBSERVED'
    assert seen['threads'] == 6 and seen['spef'] == {'nom_*': 'chip.nom.spef'}


def test_other_conductors_share_one_grounded_name(tmp_path):
    kdb = pytest.importorskip('klayout.db')
    ly = kdb.Layout(); ly.dbu = .001
    top = ly.create_cell('TOP')
    metal = ly.layer(34, 0)
    net = kdb.Box(0, 0, 10000, 500)
    top.shapes(metal).insert(net)
    top.shapes(metal).insert(kdb.Box(0, 1000, 4000, 1500))      # two separate neighbors
    top.shapes(metal).insert(kdb.Box(6000, 1000, 10000, 1500))
    top.shapes(metal).insert(kdb.Box(0, 9000, 10000, 9500))     # outside the halo
    foot = kdb.Region(net).sized(2000)
    clip = kdb.Layout(); clip.dbu = ly.dbu
    cell = clip.create_cell('TOP')
    correlation.label_environment(ly, top, foot, {(34, 0): (34, 10)}, {metal: kdb.Region(net)}, clip, cell)
    texts = [shape.text for shape in cell.shapes(clip.layer(34, 10)).each()]
    assert sorted(text.string for text in texts) == [correlation.ENVIRONMENT] * 2
    assert not any(net.contains(text.trans.disp.to_p()) for text in texts)
