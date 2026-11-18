import json

import flow_atpg
import flow_engine
import pytest
import signoff_inputs


def project(tmp_path, target):
    docs = tmp_path / 'input/docs'
    docs.mkdir(parents=True)
    (docs / 'spec.md').write_text(
        'This revision has no scan chain and no DFT insertion is requested.\n'
        + ('Production stuck-at fault test coverage must be at least 98 %.\n' if target else
           ''))
    generated = tmp_path / 'phase1/generated_docs'
    generated.mkdir(parents=True)
    (generated / 'L20_DFT_SCAN_TOPOLOGY.json').write_text(json.dumps({
        'fields': {'dft_intent_status': 'NOT_REQUIRED', 'scan_required': False}}))
    return tmp_path


def selected(project):
    table = flow_engine.read_json(flow_engine.TABLE)
    route = {'delivery_target': 'shippable_gds',
             'entry_step': table['steps'][0]['name'],
             'verify_through': table['steps'][-1]['name']}
    features = flow_engine.design_features(project, route, table)
    rows = flow_engine.select_steps(table, route, features, None, None)
    return features, {row['name'] for row in rows}



def _finish_with_synthetic_bounds(subject, metrics):
    features, _ = selected(subject)
    row = next(row for row in flow_engine.read_json(flow_engine.TABLE)['steps']
               if row['name'] == 'final_test_pattern_replay')
    native = flow_engine.ToolResult(True, 0, {'final_pattern_good_machine_errors': 0, **metrics})
    return flow_engine.finish_step(subject, row, row['tool'], native, {}, features, elapsed=0)


REVIEW_DOCUMENTS = [
    ('real_stuck_at', 'Production stuck-at fault test coverage must be at least 98 %.', True),
    ('code_coverage_injector', 'The stuck-at fault injection software must achieve at least 98 % code coverage.', True),
    ('functional_coverage_injector', 'The stuck-at fault injection testbench must achieve at least 98 % functional coverage.', True),
    ('requirements_coverage', 'Requirements coverage for the stuck-at testbench shall be at least 98 %.', True),
    ('plain_code', 'Code coverage must be at least 98 %.', False),
    ('plain_functional', 'Functional coverage must be at least 98 %.', False),
    ('negated_target', 'Stuck-at fault test coverage is not required to reach 98 %.', True),
    ('explicit_conditional_false', 'The optional scan feature is disabled for this delivered design. If that optional scan feature is enabled, stuck-at fault test coverage must be at least 98 %.', True),
    ('different_block', 'The external companion controller, which is not part of this delivery, must have stuck-at fault test coverage of at least 98 %.', True),
    ('historical_target', '# Historical reference only\nThe previous chip required stuck-at fault test coverage of at least 98 %.', True),
    ('future_plan', 'For a future revision only, stuck-at fault test coverage must be at least 98 %.', True),
    ('real_without_word_coverage', 'Production tests must detect at least 98 % of all modeled single stuck-at faults on every delivered chip.', True),
    ('real_non_scan_functional', 'The functional production pattern set must achieve at least 98 % stuck-at fault test coverage. No scan chain is used.', True),
    ('negated_context', 'Do not apply the following requirement to this delivery.\n\nProduction stuck-at fault test coverage must be at least 93 %.', True),
    ('fenced_example', 'The following is a parser example, not a requirement.\n\n```text\n\nProduction stuck-at fault test coverage must be at least 94 %.\n\n```', True),
    ('retrospective_scope', 'Production stuck-at fault test coverage must be at least 95 %.\n\nThe preceding figure is illustrative only; no coverage obligation applies to this revision.', True),
    ('positive_shall', 'Manufacturing stuck-at fault test coverage shall be at least 97 %.', True),
    ('other_coverage_then_real', 'The stuck-at fault injection program must achieve 96 % statement coverage.\n\nProduction stuck-at fault test coverage must be at least 99 %.', True),
    ('future-plural', 'The following requirements apply only to a future revision.\n\nProduction stuck-at fault test coverage must be at least 94 %.\n\nProduction stuck-at fault test coverage must be at least 98 %.', True),
    ('superseded', 'Production stuck-at fault test coverage must be at least 99 %.\n\nProduction stuck-at fault test coverage must be at least 90 %.\n\nThe 99 % requirement is superseded. The binding floor for this delivery is 90 %.', True),
    ('concurrent', 'Production stuck-at fault test coverage must be at least 90 %.\n\nProduction stuck-at fault test coverage must be at least 96 %.', True),
    ('directional', 'Production stuck-at fault test coverage must be at least 99 %.\n\nThe preceding requirement is obsolete and does not apply to this delivery.\n\nProduction stuck-at fault test coverage must be at least 90 %.', True),
    ('intervening-fence', 'Production stuck-at fault test coverage must be at least 99 %.\n\n```text\n\nProduction stuck-at fault test coverage must be at least 97 %.\n\n```\n\nThe preceding requirement is obsolete and does not apply to this delivery.\n\nProduction stuck-at fault test coverage must be at least 90 %.', True),
    ('number-and-none', 'Production stuck-at fault test coverage must be at least 96 %.\n\nStuck-at fault test coverage: no coverage target.', True),
    ('qualified-same-model', 'Production stuck-at fault test coverage must be at least 92 %.\n\nFor a future revision only, production stuck-at fault test coverage must be at least 99 %.', True),
    ('duplicate', 'Production stuck-at fault test coverage must be at least 92 %.\n\nProduction stuck-at fault test coverage must be at least 92 %.', True),
    ('explicit-denial', 'Production stuck-at fault test coverage must be at least 96 %.\n\nStuck-at fault test coverage is not required to reach 98 %.', True),
    ('future-single', 'The following requirement applies only to a future revision.\n\nProduction stuck-at fault test coverage must be at least 98 %.', True),
    ('obsolete-single', 'Production stuck-at fault test coverage must be at least 99 %.\n\nThe preceding requirement is obsolete.', True),
    ('heading-no-blank', '# Signoff requirements\nProduction stuck-at fault test coverage must be at least 98 %.', True),
    ('heading-with-blank', '# Signoff requirements\n\nProduction stuck-at fault test coverage must be at least 98 %.', True),
    ('separate-fenced-example', 'Production stuck-at fault test coverage must be at least 98 %.\n\n```text\n\nProduction stuck-at fault test coverage must be at least 70 %.\n\n```', True),
    ('unrelated-section', '# Production Test\n\nProduction stuck-at fault test coverage must be at least 98 %.\n\n# Packaging\n\nThe following requirements apply only to a future revision.\n\nUse a metal lid.', True),
    ('percent-word', 'Production tests must detect at least 98 percent of all modeled single stuck-at faults on every delivered chip.', True),
    ('percent-sign', 'Production tests must detect at least 98 % of all modeled single stuck-at faults on every delivered chip.', True),
    ('no-floor', 'Production stuck-at fault test coverage is required for every delivered chip.', True),
    ('unparsed-floor', 'Production tests must detect at least ninety-eight percent of all modeled single stuck-at faults on every delivered chip.', True),
    ('r5_standalone_fence', '```text\n\nProduction stuck-at fault test coverage must be at least 94 %.\n\n```', True),
    ('r5_nested_fence', '````markdown\n```text\n\nProduction stuck-at fault test coverage must be at least 98 %.\n\n```\n````', True),
    ('r5_setext_no_blank', 'Signoff requirements\n====================\nProduction stuck-at fault test coverage must be at least 98 %.', True),
    ('r5_setext_with_blank', 'Signoff requirements\n====================\n\nProduction stuck-at fault test coverage must be at least 98 %.', True),
    ('r5_setext_history', 'Historical reference only\n=========================\n\nProduction stuck-at fault test coverage must be at least 98 %.', True),
    ('r5_hash_history', '# Historical reference only\n\nProduction stuck-at fault test coverage must be at least 98 %.', True),
    ('prose_none', 'No numeric fault coverage target is stated for this delivery.', True),
]



MODELS = ("stuck_at", "transition", "path_delay", "small_delay")
CITED = [{"document": "input/docs/spec.md", "line": 1, "text": "Expert declaration."}]


def _typed(subject, **entries):
    (subject / "phase1/generated_docs/L24_SIGNOFF.json").write_text(json.dumps({
        "fields": {"fault_coverage_targets": entries}}))


def _stated(value):
    return {"declaration": "STATED", "value": value, "citations": CITED}


def _absent(status="EXPLICIT_NONE"):
    return {model: {"declaration": status, "citations": CITED} for model in MODELS}


@pytest.mark.parametrize('text', [
    '',
    *(text for _, text, _ in REVIEW_DOCUMENTS),
    'Production test coverage must be at least 98 percent on every shipped die.',
    'Production coverage is required for every shipped die.',
    'Stuck-at coverage of the test set applied to every delivered die must be at least 98 percent.',
    'During manufacturing, stuck-at detection shall reach 98 percent on all delivered parts.',
    'Production fault test coverage must be at least 98 percent on every shipped die.',
    'Production stuck-at coverage must be at least 98 percent.',
    'Production tests must detect at least 98 % of all modeled single stuck-at faults on every delivered chip.',
    'Factory screening coverage of modeled faults must reach at least 98 percent on every outgoing unit.',
    'Before shipment, the final test shall screen out at least 98 percent of all modeled single stuck-at defects.',
])
def test_missing_structured_entries_ask_for_each_model(tmp_path, text):
    subject = project(tmp_path, False)
    (subject / 'input/docs/spec.md').write_text(text)
    assert 'final_test_pattern_replay' in selected(subject)[1]
    result = _finish_with_synthetic_bounds(subject, {
        'production_test_coverage_lower': 93, 'production_test_coverage_upper': 93})
    assert result['status'] == 'NOT_MEASURED'
    metrics = {m['metric']: m for m in result['metrics']}
    for model in MODELS:
        metric = metrics[f'signoff_input:fault_coverage_targets:{model}']
        assert metric['missing'] == f'production coverage declaration not recorded for {model}'
        assert metric['status'] == 'NOT_MEASURED' and metric['limit'] is None
        assert metric['source']['citations'] == []


@pytest.mark.parametrize('status', ['EXPLICIT_NONE', 'NOT_THIS_DELIVERY'])
@pytest.mark.parametrize('dft', [False, True])
def test_closed_models_keep_only_existing_dft_selection(tmp_path, status, dft):
    subject = project(tmp_path, True)
    _typed(subject, **_absent(status))
    if dft:
        (subject / "phase1/generated_docs/L20_DFT_SCAN_TOPOLOGY.json").write_text(json.dumps({
            "fields": {"dft_intent_status": "REQUIRED", "scan_required": True}}))
    assert ('final_test_pattern_replay' in selected(subject)[1]) is dft
    assert not flow_atpg.declared_production_test_checks(subject)


@pytest.mark.parametrize('bound,verdict', [(93, 'NOT_MEASURED'), (91, 'FAIL')])
@pytest.mark.parametrize('explicit_question', [False, True])
def test_producer_floor_is_independent_of_pending_model(tmp_path, bound, verdict, explicit_question):
    subject = project(tmp_path, False)
    entries = _absent()
    entries['stuck_at'] = _stated(92)
    if explicit_question:
        question = "Which transition grade applies to this delivery?"
        citations = CITED
        entries['transition'] = {"declaration": "QUESTION", "question": question, 'citations': citations}
    else:
        question = "production coverage declaration not recorded for transition"
        citations = []
        del entries['transition']
    _typed(subject, **entries)
    result = _finish_with_synthetic_bounds(subject, {
        'production_test_coverage_lower': bound, 'production_test_coverage_upper': bound})
    assert result['status'] == verdict
    checks = {m['metric']:m for m in result['metrics']}
    pending = checks['signoff_input:fault_coverage_targets:transition']
    assert pending['missing'] == question and pending['source']['citations'] == citations
    graded = checks['production_test_coverage_upper' if verdict == 'FAIL' else 'production_test_coverage_lower']
    assert graded['limit'] == {'min': 92}
    assert graded['source']['citations'][0]['text'] == CITED[0]['text']


@pytest.mark.parametrize('answer,cited,expected', [(77, True, 77), (77, False, 82),
    (101, True, None), ('none_stated', True, 'none_stated')])
def test_cited_owner_overrides_only_its_model(tmp_path, answer, cited, expected):
    subject = project(tmp_path, True)
    _typed(subject, **{**_absent(), 'stuck_at': _stated(82), 'transition': _stated(70)})
    (subject / signoff_inputs.ANSWERS_REL).write_text(json.dumps({
        'answers': {'signoff_inputs': {'fault_coverage_targets': {'stuck_at': answer}}},
        'answer_provenance': {'signoff_inputs.fault_coverage_targets': {
            'answered_by': 'owner', 'citation': 'Owner declaration.' if cited else ''}}}))
    record = signoff_inputs.resolve(subject, 'ic')['inputs']['fault_coverage_targets']
    assert record['value'].get('stuck_at') == expected
    assert record['value']['transition'] == 70
    assert set(record['pending_models']) == ({'stuck_at'} if expected is None else set())
    result = _finish_with_synthetic_bounds(subject, {
        'production_test_coverage_lower': 93, 'production_test_coverage_upper': 93,
        'production_test_transition_coverage_lower': 25, 'production_test_transition_coverage_upper': 25})
    assert result['status'] == 'FAIL'
    check = next(m for m in result['metrics'] if m['metric'] == 'production_test_transition_coverage_upper')
    assert check['limit'] == {'min': 70} and check['status'] == 'FAIL'

def test_expert_question_without_a_current_quote_keeps_empty_citations(tmp_path):
    subject = project(tmp_path, False)
    _typed(subject, **{**_absent(), 'stuck_at': {
        'declaration': 'QUESTION', 'question': 'What is the production floor?', 'citations': []}})
    check, = flow_atpg.declared_production_test_checks(subject)
    assert check['missing'] == 'What is the production floor?'
    assert check['limit'] is None and check['source']['citations'] == []


@pytest.mark.parametrize('citation', [None, '', '  ', 42, True])
def test_owner_without_a_citation_string_cannot_close_l24_floor(tmp_path, citation):
    subject = project(tmp_path, False)
    _typed(subject, **{**_absent(), 'stuck_at': _stated(98)})
    (subject / signoff_inputs.ANSWERS_REL).write_text(json.dumps({
        'answers': {'signoff_inputs': {'fault_coverage_targets': {'stuck_at': 'none_stated'}}},
        'answer_provenance': {'signoff_inputs.fault_coverage_targets': {
            'answered_by': 'owner', 'citation': citation}}}))
    assert 'final_test_pattern_replay' in selected(subject)[1]
    result = _finish_with_synthetic_bounds(subject, {
        'production_test_coverage_lower': 91, 'production_test_coverage_upper': 91})
    assert result['status'] == 'FAIL'
    check = next(m for m in result['metrics'] if m['metric'] == 'production_test_coverage_upper')
    assert check['limit'] == {'min': 98}
    assert check['source']['citations'][0]['document'] == CITED[0]['document']


@pytest.mark.parametrize('with_floor', [False, True], ids=['closed', 'stated-floor'])
def test_l24_root_coverage_is_not_a_structured_entry(tmp_path, with_floor):
    subject = project(tmp_path, False)
    entries = _absent()
    if with_floor:
        entries['stuck_at'] = _stated(98)
    (subject / 'phase1/generated_docs/L24_SIGNOFF.json').write_text(json.dumps({
        'fault_coverage_targets': entries}))
    assert 'final_test_pattern_replay' in selected(subject)[1]
    result = _finish_with_synthetic_bounds(subject, {
        'production_test_coverage_lower': 91, 'production_test_coverage_upper': 91})
    assert result['status'] == 'NOT_MEASURED'
    checks = {m['metric']:m for m in result['metrics']}
    assert not {'production_test_coverage_lower', 'production_test_coverage_upper'} & checks.keys()
    for model in MODELS:
        check = checks[f'signoff_input:fault_coverage_targets:{model}']
        assert check['missing'] == f'production coverage declaration not recorded for {model}'
        assert check['limit'] is None and check['source']['citations'] == []
