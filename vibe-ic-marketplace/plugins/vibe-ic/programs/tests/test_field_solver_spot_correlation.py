from pathlib import Path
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
