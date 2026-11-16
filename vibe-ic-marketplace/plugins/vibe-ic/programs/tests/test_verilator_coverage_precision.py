"""Coverage count ratios, not display rounding, decide explicit caller limits."""
import json
from types import SimpleNamespace

import pytest
import verilator_coverage_measure as coverage


def coverage_data(root, covered):
    source = root / 'unit.v'
    source.write_text('module unit; endmodule\n')
    dat = root / 'coverage.dat'
    records = []
    for category in ('line', 'toggle', 'branch'):
        for index in range(3):
            blob = f'\x01f\x02{source}\x01l\x02{index+1}\x01h\x02tb.dut\x01page\x02v_{category}/unit\x01o\x02point_{category}_{index}'
            records.append(f"C '{blob}' {int(index < covered)}\n")
    dat.write_text('# SystemC::Coverage-3\n' + ''.join(records))
    return source, dat


@pytest.mark.parametrize('category', ['line', 'toggle', 'branch'])
@pytest.mark.parametrize('covered,target,expected', [
    (1, 33.332, 0), (1, 33.334, 1), (2, 66.668, 1), (2, 66.666, 0),
])
def test_measure_compares_exact_counts_with_caller_target(tmp_path, monkeypatch, category, covered, target, expected):
    source, dat = coverage_data(tmp_path, covered)
    monkeypatch.setattr(coverage, 'verilate_and_run', lambda *args: str(dat))
    limits = {f'min_{name}': target if name == category else None for name in ('line', 'toggle', 'branch')}
    output = tmp_path / 'coverage.json'
    args = SimpleNamespace(rtl_dir=str(tmp_path), top='unit', main='source-controlled.cpp',
        build_dir=str(tmp_path / 'build'), out=str(output), container='', **limits)
    assert coverage.cmd_measure(args) == expected
    result = json.loads(output.read_text())
    for name in ('line', 'toggle', 'branch'):
        assert result['totals'][name] == {'covered': covered, 'total': 3, 'pct': 100.0 * covered / 3}
    assert result['scope_files'] == [str(source)]


@pytest.mark.parametrize('covered', [1, 2])
def test_parser_union_scope_and_lcov_keep_same_unrounded_ratio(tmp_path, covered):
    source, dat = coverage_data(tmp_path, covered)
    ratio = 100.0 * covered / 3
    parsed = coverage.parse_coverage_dat(str(dat))
    union = coverage.union_coverage_dats([str(dat)])
    for result in (parsed, union):
        for category in ('line', 'toggle', 'branch'):
            assert result['totals'][category]['pct'] == ratio
            assert result['per_file'][str(source)][category]['pct'] == ratio
        scoped = coverage.scope_totals(result, [str(source)])
        assert scoped['totals']['line']['pct'] == ratio
    lines = {str(source): {index + 1: int(index < covered) for index in range(3)}}
    cross_check = coverage.cross_check_line_union(lines, lines, [str(source)])
    assert cross_check['agree'] is True
    assert cross_check['lcov_line_totals'] == {'covered': covered, 'total': 3, 'pct': ratio}
