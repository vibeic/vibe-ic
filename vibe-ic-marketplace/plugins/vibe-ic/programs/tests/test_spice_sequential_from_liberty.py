"""The selected Liberty cell owns sequential identity, independent of its name."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import spice_correlation_check as scc
import path_spice_tool as pst
from programs.tests._native_liberty_fixture import library as native_library


@pytest.mark.parametrize('declaration', [
    'ff (IQ, IQ_N) { clocked_on : "CLK"; next_state : "D"; }',
    'latch (IQ, IQ_N) { enable : "G"; data_in : "D"; }',
    'statetable ("CLK D", "IQ") { table : "R L : - : L"; }',
    'clock_gating_integrated_cell : latch_posedge;',
])
def test_cell_own_state_declaration_is_sequential(declaration):
    liberty = 'library (test) { cell (unfamiliar_name) { ' + declaration + ' } }'
    assert scc.is_sequential_cell('unfamiliar_name', [native_library(liberty)])


@pytest.mark.parametrize('body', [
    '',
    '/* ff (IQ) { } */',
    '// latch (IQ) { }\n',
    'comment : "ff (IQ) { } clock_gating_integrated_cell : latch_posedge";',
    'pin (Y) { test_cell () { ff (IQ) { } } }',
])
def test_sequential_spelling_and_opaque_text_do_not_supply_state(body):
    assert not scc.is_sequential_cell('DFFHQD1', [native_library("library(test) {" + ('cell (DFFHQD1) { ' + body + ' }') + "}")])


def test_missing_cell_names_the_absent_cell_in_an_error():
    with pytest.raises(scc.Refusal, match='LL_SPICE_LIBERTY_CELL_MISSING.*missing_launch'):
        scc.is_sequential_cell('missing_launch', [native_library("library(test) {" + ('cell (other) { }') + "}")])


def test_missing_launch_cell_is_reported_by_the_path_reader():
    report = '''Startpoint: launch
Endpoint: capture
 0.01 0.02 1.0 ^ launch/CLK (missing_launch)
 0.01 0.10 1.1 v launch/Q (missing_launch)
 0.01 0.20 1.3 v capture/D (other)
 1.3 data arrival time
'''
    with pytest.raises(scc.Refusal, match='LL_SPICE_LIBERTY_CELL_MISSING.*missing_launch'):
        pst.parse_path_report(report, [native_library("library(test) {" + ('cell (other) { }') + "}")])


@pytest.mark.parametrize('opaque', ['comment : "}";', '/* } */', '// }\n'])
def test_opaque_brace_does_not_hide_the_cell_own_state(opaque):
    liberty = 'cell (named) { ' + opaque + ' ff (IQ, IQ_N) { } }'
    assert scc.is_sequential_cell('named', [native_library("library(test) {" + (liberty) + "}")])


def test_opaque_brace_does_not_import_state_from_the_next_cell():
    liberty = 'cell (named) { comment : "{"; } cell (other) { ff (IQ, IQ_N) { } }'
    assert not scc.is_sequential_cell('named', [native_library("library(test) {" + (liberty) + "}")])


@pytest.mark.parametrize('opaque', [
    '/* cell (named) { ff (IQ, IQ_N) { } } */',
    'comment : "cell (named) { ff (IQ, IQ_N) { } }";',
])
def test_opaque_cell_spelling_does_not_replace_the_actual_cell(opaque):
    assert not scc.is_sequential_cell('named', [native_library("library(test) {" + (opaque + ' cell (named) { }') + "}")])
