"""Rounded extraction percentages must not promote an incomplete document to OK."""
import json

import pytest
import phase1_coverage_report_gen as report
from test_phase1_coverage_report_gen import _put_l, _put_patterns, _run


@pytest.mark.parametrize('missing', [0, 1])
def test_public_report_doc_status_matches_unrounded_literal_population(tmp_path, missing):
    literals = [f'REQ_TOKEN_{index:04d}' for index in range(2001)]
    _put_patterns(tmp_path, {'source.txt': [{'literal': value, 'label': 'required'} for value in literals]})
    retained = literals[:len(literals)-missing]
    _put_l(tmp_path, 'L1.json', {f'item_{index}': value for index, value in enumerate(retained)})
    process = _run(tmp_path)
    assert process.returncode == 0, process.stdout + process.stderr
    folder = tmp_path / 'reports/phase1'
    data = json.loads((folder / 'extraction_coverage_report.json').read_text())
    assert len(data['per_doc']) == 1
    doc = data['per_doc'][0]
    assert doc['hit'] == len(retained)
    assert doc['total'] == len(literals)
    assert doc['pct'] == 100.0
    assert len(doc['missing_literals']) == missing
    assert data['ll38_verdict'] == ('FAIL' if missing else 'PASS')
    text = (folder / 'extraction_coverage_report.md').read_text()
    row = next(line for line in text.splitlines() if line.startswith('| `source.txt`'))
    assert row.endswith('| GAP |' if missing else '| OK |'), row


def test_empty_document_status_retains_gap_without_dividing_by_zero():
    data = {'project_dir': 'source-control', 'generated_at': 'source-control',
        'plugin_version': 'source-control', 'pattern_source': 'explicit',
        'overall': {'hit': 0, 'total': 0, 'pct': 0.0},
        'per_doc': [{'doc': 'empty.txt', 'hit': 0, 'total': 0, 'pct': 0.0,
                     'hit_literals': [], 'missing_literals': []}],
        'll38_verdict': 'skipped'}
    text = report._emit_md(data)
    assert '| `empty.txt` | 0 / 0 | 0.0% | GAP |' in text
