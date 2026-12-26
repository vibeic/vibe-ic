"""Neutral explicit same-scope contract conflicts, not historical evaluator cases."""
import pytest

from _specrtl_common import extract_spec_contract, explicit_signal_conflicts
from spec_review_lint import explicit_conflict_review, validate_spec_clarification, lint_spec
from design_one_shot_runner import step_rtl_gen


@pytest.mark.parametrize('source,field,values', [
    ('Reset signal r is synchronous.\nReset signal r is asynchronous.', 'reset_mode', {'synchronous','asynchronous'}),
    ('Reset r is active-high and synchronous.\nReset r is active-low and synchronous.', 'reset_polarity', {'active-high','active-low'}),
    ('Output q shall be registered. Output q must be combinational.', 'latency_registered', {True,False}),
    ('Reset r is synchronous and asynchronous.', 'reset_mode', {'synchronous','asynchronous'}),
    ('The `r_n` reset is synchronous.\nReset signal `r_n`: asynchronous.', 'reset_mode', {'synchronous','asynchronous'}),
    ('The q output is unregistered.\nOutput q: registered.', 'latency_registered', {True,False}),
])
def test_same_named_scope_conflict_is_not_a_scalar_preference(source, field, values):
    rows = explicit_signal_conflicts(source)
    assert len(rows) == 1 and rows[0]['field'] == field
    assert {r['value'] for r in rows[0]['readings']} == values
    assert all(r['excerpt'] in source for r in rows[0]['readings'])
    contract = extract_spec_contract(source, confirm=False)
    assert getattr(contract, field) is None
    assert any('source clarification' in n for n in contract.notes)
    findings = lint_spec(source)
    assert [f.severity for f in findings if f.code == 'explicit-signal-conflict'] == ['WARN']


@pytest.mark.parametrize('source', [
    'Reset r is synchronous.\nReset s is asynchronous.',
    'Output q is registered.\nOutput z is combinational.',
    'Reset r is synchronous.\nIf debug mode is active, reset r is asynchronous.',
    'Reset r is synchronous.\nReset r is not asynchronous.',
    'Reset r is synchronous.\nReset r is asynchronous during assertion.',
    'Reset r is asynchronous.\nReset r is synchronous on release.',
    'Reset r is synchronous.\nFor example: reset r is asynchronous.',
    'Reset r is synchronous.\nFor example:\nReset r is asynchronous.',
    'Reset r is synchronous.\n> Reset r is asynchronous.',
    'Reset r is synchronous.\n```text\nReset r is asynchronous.\n```',
    'Reset r is synchronous.\n<!--\nReset r is asynchronous.\n-->',
    '# Mode A\nReset r is synchronous.\n# Mode B\nReset r is asynchronous.',
    '# module alpha\nReset r is synchronous.\n# module beta\nReset r is asynchronous.',
    'Module named alpha.\nReset r is synchronous.\nModule named beta.\nReset r is asynchronous.',
    'Reset r is synchronous.\nDuring diagnostic mode.\nReset r is asynchronous.',
    'Reset r is synchronous.\nDuring diagnostic mode:\n\nReset r is asynchronous.',
    '# Reset\nReset r is synchronous.\n# Other\n# Reset\nReset r is asynchronous.',
    'Reset r is synchronous.\nReset R is asynchronous.',
    'Output q is registered.\nInternal logic is combinational.',
    'Output q is combinational.\nOutput q is unregistered.',
    'Reset r is synchronous.\nReset r is synchronous.',
])
def test_distinct_scope_or_nonaffirmative_context_does_not_create_conflict(source):
    assert explicit_signal_conflicts(source) == []
    assert explicit_conflict_review({'doc':source}) is None
    assert not any(f.code=='explicit-signal-conflict' for f in lint_spec(source))


def test_existing_clarification_schema_bound_to_original_sources():
    src = 'Output q is registered.\nOutput q is combinational.\n'
    originals = {'input/docs/a.md':src, 'input/docs/b.md':'Module auxiliary.\n'}
    review = explicit_conflict_review(originals)
    validated = validate_spec_clarification(review, originals)
    assert validated['status'] == 'SPEC_CLARIFICATION_REQUIRED'
    assert len(validated['requests']) == 1
    assert validate_spec_clarification(review, {**originals,'input/docs/b.md':'changed'})['status'] == 'INVALID'
    # A distinct source document can describe another module with the same pin.
    assert explicit_conflict_review({'a':'Output q is registered.', 'b':'Output q is combinational.'}) is None


def test_runner_routes_conflict_before_rtl_authoring(tmp_path):
    project=tmp_path/'unit'
    src=project/'phase1/input_prompt/request.txt'
    src.parent.mkdir(parents=True)
    src.write_text('Module named unit.\nInput d.\nOutput q is registered.\nOutput q is combinational.\n')
    result=step_rtl_gen(project,'digital')
    assert result.status=='PASS_WITH_WAIVERS',result
    review=result.extras['spec_clarification']
    assert validate_spec_clarification(review,{str(src.relative_to(project)):src.read_text()})['status']=='SPEC_CLARIFICATION_REQUIRED'
    assert not any(p.suffix in ('.sv','.v') for p in project.rglob('*') if p.is_file())
    assert not result.output_files


def test_existing_lint_cli_and_invalid_review_authority(tmp_path, monkeypatch):
    import json
    import sys
    from spec_review_lint import main
    monkeypatch.chdir(tmp_path)
    source=tmp_path/'spec.md'
    source.write_text('Module named unit.\nReset r is synchronous.\nReset r is asynchronous.\n')
    out=tmp_path/'lint.json'
    args=['spec_review_lint',str(source),'--json',str(out)]
    monkeypatch.setattr(sys,'argv',args)
    assert main()==0  # D1 remains advisory even when a source question exists
    got=json.loads(out.read_text())
    assert got['spec_clarification']['status']=='SPEC_CLARIFICATION_REQUIRED'
    assert any(row['code']=='explicit-signal-conflict' for row in got['findings'])
    monkeypatch.setattr(sys,'argv',args+['--strict'])
    assert main()==1
    report=tmp_path/'invalid.json'
    report.write_text('{}')
    monkeypatch.setattr(sys,'argv',args+['--clarification-review',str(report)])
    assert main()==1
    assert json.loads(out.read_text())['spec_clarification']['status']=='INVALID'


def test_unresolved_scalar_not_submitted_to_semantic_confirmation(monkeypatch):
    import llm_semantic_confirm as confirm
    def observe(contract, text, **kwargs):
        assert contract.reset_mode is None
        assert contract.reset_polarity is None
        assert contract.latency_registered is None
        return []
    monkeypatch.setattr(confirm,'confirm_contract',observe)
    source=('Reset r is synchronous and active-high.\nReset r is asynchronous and active-low.\n'
            'Output q is registered.\nOutput q is combinational.')
    result=extract_spec_contract(source,confirm=True)
    assert result.semantic_confirmations==[]
    assert len([n for n in result.notes if 'source clarification' in n])==3


@pytest.mark.parametrize('source', [
    'Clock domain A.\nReset rst is synchronous.\nClock domain B.\nReset rst is asynchronous.',
    'Module A controls the serial interface.\nOutput done is registered.\nModule B controls the parallel interface.\nOutput done is combinational.',
    '- In diagnostic operation.\n- Reset rst is synchronous.\n- In normal operation.\n- Reset rst is asynchronous.',
    'Obsolete behavior.\nReset rst is asynchronous.\n\nCurrent behavior.\nReset rst is synchronous.',
    'Output q is registered.\n\nOutput q is combinational.',
    'Reset r is synchronous.\nThe interface is being described under a different condition.\nReset r is asynchronous.',
])
def test_uncertain_scope_or_original_document_boundary_is_not_conflict(source):
    assert explicit_signal_conflicts(source)==[]
    assert explicit_conflict_review({'doc':source}) is None
    assert not any('source clarification' in note for note in extract_spec_contract(source,confirm=False).notes)


def test_joined_documents_do_not_erase_legacy_latency():
    a='Output q is registered.'
    b='Output q is combinational.'
    assert explicit_conflict_review({'a.md':a,'b.md':b}) is None
    got=extract_spec_contract(a+'\n\n'+b,confirm=False)
    assert got.latency_registered is not None
    assert not any('source clarification' in note for note in got.notes)


def test_selected_module_is_not_cleared_by_other_module_conflict():
    source=('Module named alpha.\nOutput done is registered.\n'
            'Module named beta.\nOutput q is registered.\nOutput q is combinational.')
    alpha=extract_spec_contract(source,top='alpha',confirm=False)
    beta=extract_spec_contract(source,top='beta',confirm=False)
    assert alpha.latency_registered is True
    assert not any('source clarification' in note for note in alpha.notes)
    assert beta.latency_registered is None
    assert any('source clarification' in note for note in beta.notes)


def test_named_other_output_does_not_erase_unassociated_global_scalar():
    source=('Output q is registered.\nOutput q is combinational.\n'
            'Output done is registered.')
    got=extract_spec_contract(source,confirm=False)
    assert got.latency_registered is not None
    assert any('source clarification' in note for note in got.notes)


@pytest.mark.parametrize('source', [
    'Do not use the following obsolete requirements.\nOutput done is registered.\nOutput done is combinational.',
    'These requirements apply only if the optional diagnostics module is installed.\nReset rst is synchronous.\nReset rst is asynchronous.',
    'The following alternatives are quoted for comparison.\nOutput done is registered.\nOutput done is combinational.',
    'Do not use the following obsolete requirements.\n# Module legacy\nOutput done is registered.\nOutput done is combinational.',
    '# Description\nThe following alternatives are quoted for comparison.\n## Module helper\nReset r is synchronous.\nReset r is asynchronous.',
    'These requirements are optional.\nModule named auxiliary.\nReset r is synchronous.\nReset r is asynchronous.',
])
def test_introductory_non_governing_context_is_not_cleared_by_nested_scope(source):
    assert explicit_signal_conflicts(source)==[]
    assert explicit_conflict_review({'doc':source}) is None


def test_explicit_named_signal_mode_still_conflicts():
    source='Output mode is registered.\nOutput mode is combinational.'
    assert len(explicit_signal_conflicts(source))==1
    assert extract_spec_contract(source,confirm=False).latency_registered is None


def test_selected_reset_signal_and_its_semantics_are_bound_atomically():
    source=('Module named alpha.\nReset alpha_rst is synchronous and active-low.\n'
            'Module named beta.\nReset beta_rst is asynchronous and active-high.')
    alpha=extract_spec_contract(source,top='alpha',confirm=False)
    beta=extract_spec_contract(source,top='beta',confirm=False)
    assert (alpha.reset_signal,alpha.reset_mode,alpha.reset_polarity)==('alpha_rst','synchronous','active-low')
    assert (beta.reset_signal,beta.reset_mode,beta.reset_polarity)==('beta_rst','asynchronous','active-high')


def test_absent_polarity_is_not_borrowed_from_other_module():
    source=('Module named alpha.\nReset alpha_rst is synchronous.\n'
            'Module named beta.\nReset beta_rst is asynchronous and active-high.')
    alpha=extract_spec_contract(source,top='alpha',confirm=False)
    assert (alpha.reset_signal,alpha.reset_mode,alpha.reset_polarity)==('alpha_rst','synchronous',None)


def test_scoped_reset_semantics_cannot_be_overwritten_by_global_confirmation(monkeypatch):
    import llm_semantic_confirm as confirm
    seen=[]
    def observe(field, *args, **kwargs):
        seen.append(field)
        assert field not in {'reset_mode','reset_polarity','latency_registered'}
        return confirm.Confirmation(field, args[0], args[0], False, None, 'neutral', 'neutral')
    monkeypatch.setattr(confirm,'confirm_semantic',observe)
    source=('Module named alpha.\nReset alpha_rst is synchronous and active-low.\nOutput a is registered.\n'
            'Module named beta.\nReset beta_rst is asynchronous and active-high.\nOutput b is combinational.')
    alpha=extract_spec_contract(source,top='alpha',confirm=True)
    assert (alpha.reset_signal,alpha.reset_mode,alpha.reset_polarity,alpha.latency_registered)==('alpha_rst','synchronous','active-low',True)

@pytest.mark.parametrize('source,field', [
    ('The reference clock is 50 MHz.\nOutput q is registered.\nOutput q is combinational.', 'latency_registered'),
    ('The reset mode is documented below.\nReset r is synchronous.\nReset r is asynchronous.', 'reset_mode'),
    ('The product has an optional debug interface.\n\n# Module core\nOutput q is registered.\nOutput q is combinational.', 'latency_registered'),
    ('Obsolete behavior.\nOutput q is combinational.\n\nCurrent requirements.\nOutput q is registered.\nOutput q is combinational.', 'latency_registered'),
    ('# Obsolete behavior\nOutput q is combinational.\n# Current requirements\nOutput q is registered.\nOutput q is combinational.', 'latency_registered'),
])
def test_ordinary_context_and_explicit_current_requirements_rearm(source,field):
    rows=explicit_signal_conflicts(source)
    assert len(rows)==1 and rows[0]['field']==field
    assert explicit_conflict_review({'doc':source}) is not None


def test_nested_current_heading_does_not_revoke_quoted_outer_scope():
    source=('# Examples\n## Current requirements\nOutput q is registered.\n'
            'Output q is combinational.')
    assert explicit_signal_conflicts(source)==[]
