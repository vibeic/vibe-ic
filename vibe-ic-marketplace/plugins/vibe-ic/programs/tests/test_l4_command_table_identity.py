"""Command encodings and register addresses are different documentary populations."""
import sys
from pathlib import Path
import pytest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import l4_regmap_declared_register_coverage_check as coverage


@pytest.mark.parametrize('heading', ['Opcode', 'OPCODES', 'Op code', 'Operation code', 'Command code'])
def test_command_encoding_is_not_a_register_address(heading):
    table = [f'| {heading} | Command | Payload |', '|---|---|---|',
             '| 0x80 | WRITE_PERIOD0 | 16-bit unsigned value |',
             '| 0x81 | WRITE_PERIOD1 | 16-bit unsigned value |']
    assert coverage._block_declarations(table, 'input/docs/interface.md') == []


@pytest.mark.parametrize('heading', ['Address', 'Offset', '地址'])
def test_real_register_table_still_has_address_bound_identity(heading):
    table = [f'| {heading} | Register | Width |', '|---|---|---|',
             '| 0x00 | period0 | 16 |', '| 0x01 | period1 | 16 |']
    rows = coverage._block_declarations(table, 'input/docs/interface.md')
    assert [(r['names'], r['addr_lo'], r['width_bits']) for r in rows] == [
        (['period0'], 0, 16), (['period1'], 1, 16)]


def test_absent_register_is_still_not_covered():
    rows = coverage._block_declarations([
        '| Address | Register | Width |', '|---|---|---|',
        '| 0x00 | period0 | 16 |', '| 0x01 | period1 | 16 |'], 'input/docs/interface.md')
    bindings = coverage.documentary_bindings(rows)
    result = coverage.documentary_coverage(bindings, coverage.carried_index({
        'registers': [{'name': 'period0', 'address': '0x00', 'width': 16}]}))
    assert result[0]['outcome'] == 'COVERED'
    assert result[1]['outcome'] != 'COVERED'
