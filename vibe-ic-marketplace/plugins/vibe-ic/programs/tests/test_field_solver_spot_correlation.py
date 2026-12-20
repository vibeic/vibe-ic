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
    labels = {(34, 0): (34, 10), (36, 0): (36, 10)}
    ly = kdb.Layout(); ly.dbu = .001
    top = ly.create_cell('TOP')
    m1, cut, m2 = ly.layer(34, 0), ly.layer(35, 0), ly.layer(36, 0)
    via = ly.create_cell('via1')
    for layer, box in ((m1, kdb.Box(-200, -200, 200, 200)), (cut, kdb.Box(-100, -100, 100, 100)),
                       (m2, kdb.Box(-200, -200, 200, 200))):
        via.shapes(layer).insert(box)
    assert correlation.via_pairs(ly, labels) == {((35, 0), (34, 0)), ((35, 0), (36, 0))}

    clip = kdb.Layout(); clip.dbu = ly.dbu
    cell = clip.create_cell('TOP')
    wire = kdb.Box(0, -200, 10000, 200)                       # the net, on metal2
    shapes = {(36, 0): [wire, kdb.Box(0, 1000, 10000, 1400)],  # one metal2 neighbor
              (35, 0): [kdb.Box(-100, -100, 100, 100)],         # via down to a metal1 pad of the net
              (34, 0): [kdb.Box(-200, -200, 200, 200),          # that pad: part of the net
                        kdb.Box(3000, -200, 4000, 200),          # a metal1 neighbor under the wire
                        kdb.Box(6000, -200, 7000, 200)]}         # and another, apart from it
    for key, boxes in shapes.items():
        for box in boxes:
            cell.shapes(clip.layer(*key)).insert(box)
    pairs = correlation.via_pairs(ly, labels)
    correlation.label_environment(clip, cell, labels, pairs, {(36, 0): kdb.Region(wire)})
    found = {key: sorted((text.trans.disp.x, text.trans.disp.y) for text in
                         (shape.text for shape in cell.shapes(clip.layer(*label)).each()))
             for key, label in labels.items()}
    assert found == {(34, 0): [(3500, 0), (6500, 0)], (36, 0): [(5000, 1200)]}
    assert {shape.text.string for label in labels.values()
            for shape in cell.shapes(clip.layer(*label)).each()} == {correlation.ENVIRONMENT}
