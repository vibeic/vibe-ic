from copy import deepcopy
import json

import flow_engine as engine
from flow_engine_evidence import evidence_summary, milestone_readiness, publishing_text, publishing_html


def result(name, **kw):
    return dict(name=name, status='PASS', tool_ran=True, metrics=[], **kw)


def check(value=0, status='PASS', limit=0):
    return dict(metric='errors', value=value, operator='==', limit=limit, status=status)


def test_four_groups_keep_failures_pending_and_aliases_distinct():
    rows=[result('bounded'),result('observation'),result('alias',tool_kind='native_report'),
          result('aggregate',tool_kind='aggregate'),result('missing'),result('failed')]
    rows[0]['metrics']=[check()]
    rows[4]['tool_ran']=False
    rows[5].update(status='FAIL', metrics=[check(1,'FAIL')])
    report=dict(steps=rows, selected_names=[r['name'] for r in rows]+['pending'])
    before=deepcopy(report)
    summary=evidence_summary(report)
    assert summary['counts']==dict(measured_within_limit=1,observed_only=1,reused_another_step_report=2,not_measured=2)
    assert summary['native_failures']==summary['measured_outside_limit']==['failed']
    assert report==before


def test_partial_measurement_does_not_look_complete():
    report={'steps':[result('partial')]}
    report['steps'][0]['metrics']=[check(),dict(check(),metric='missing',value=None,status='NOT_MEASURED')]
    s=evidence_summary(report)
    assert s['counts']['not_measured']==1
    assert s['rows'][0]['native_status']=='PASS'
    assert s['rows'][0]['unmeasured_subchecks']==['missing']


def test_obsolete_literals_do_not_qualify_as_original_limits():
    report={'steps':[result('ir')]}
    report['steps'][0]['metrics']=[check(limit=5)]
    table={'steps':[dict(name='ir',checks=[])]}
    s=evidence_summary(report,table)
    assert s['counts']['observed_only']==1
    assert len(s['rows'][0]['historical_checks_not_in_current_table'])==1
    declared=dict(check(limit=3),declared_limit_from={'kind':'design_or_pdk'})
    report['steps'][0]['metrics']=[declared]
    assert evidence_summary(report,table)['counts']['measured_within_limit']==1


def test_milestones_include_applicable_rows_outside_run_window_without_selecting_them():
    table={'steps':[dict(name='design',when='always',milestone='prototype'),
                    dict(name='precheck',when='ic',milestone='shuttle'),
                    dict(name='release',when='always',milestone='volume'),
                    dict(name='analog',when='analog',milestone='shuttle')]}
    report={'features':dict(ic=True,analog=False),'steps':[result('design')],'selected_names':['design']}
    before=deepcopy(report)
    stages=milestone_readiness(report,table,engine.predicate)['milestones']
    assert stages['prototype']['measurement_status']=='COMPLETE'
    assert stages['shuttle']['not_measured']==['precheck']
    assert stages['volume']['not_measured']==['precheck','release']
    assert report==before


def test_unknown_scope_and_unmeasured_subchecks_are_disclosed():
    table={'steps':[dict(name='ir',when='always',milestone='shuttle'),
                    dict(name='unknown',when='undeclared_feature',milestone='shuttle')]}
    row=result('ir', observations=[dict(metric='dynamic_ir',status='NOT_MEASURED')])
    r=milestone_readiness({'steps':[row]},table,engine.predicate)['milestones']['shuttle']
    assert r['measurement_status']=='INCOMPLETE'
    assert r['unmeasured_subchecks']=={'ir':['dynamic_ir']}
    assert r['unknown_applicability']==['unknown']


def test_all_real_rows_cite_milestone_mapping_and_change_no_limits():
    table=engine.read_json(engine.TABLE)
    for row in table['steps']:
        assert row['milestone'] in {'prototype','shuttle','volume'}
        assert row['milestone_reference']['url'].startswith('https://')
        assert 'engineering mapping' in row['milestone_reference']['basis']


def test_refresh_and_publishing_share_engine_summary(tmp_path):
    name=engine.read_json(engine.TABLE)['steps'][0]['name']
    row=result(name)
    engine.write_json(tmp_path/'steps'/name/'result.json',row)
    engine.write_json(tmp_path/'reports/flow_engine.json',dict(steps=[row],selected_names=[name],features={}))
    report=engine.refresh_report(tmp_path)
    assert report['evidence_summary']['counts']['observed_only']==1
    text=publishing_text(report)
    assert 'observed-only: 1' in text
    assert 'Shuttle row measurement readiness: INCOMPLETE' in text
    assert json.loads((tmp_path/'steps'/name/'result.json').read_text())==row


def test_publishing_html_escapes_report_text_and_shows_milestone_sources():
    row=result('unsafe', title='<script>alert(1)</script>')
    report={'steps':[row]}
    table={'steps':[dict(name='unsafe',milestone='shuttle',milestone_reference={'url':'https://example.org/practice'})]}
    report['evidence_summary']=evidence_summary(report,table)
    rendered=publishing_html(report)
    assert '<script>' not in rendered
    assert '&lt;script&gt;' in rendered
    assert '<a href="https://example.org/practice">shuttle</a>' in rendered


def test_diagnostic_absence_does_not_add_a_milestone_gate():
    row=result('budget',observations=[dict(metric='repair_budget',status='NOT_MEASURED')])
    table={'steps':[dict(name='budget',when='always',milestone='shuttle')]}
    stage=milestone_readiness({'steps':[row]},table,engine.predicate)['milestones']['shuttle']
    assert stage['measurement_status']=='COMPLETE'
    assert stage['unmeasured_subchecks']=={'budget':['repair_budget']}


def test_alias_cannot_hide_unmeasured_producer_result():
    row=result('alias',tool_kind='native_report')
    row['status']='NOT_MEASURED'
    summary=evidence_summary({'steps':[row]})
    assert summary['counts']['not_measured']==1
    assert summary['counts']['reused_another_step_report']==0


def test_retained_step98_applicability_does_not_treat_missing_flags_as_false():
    row = next(row for row in engine.read_json(engine.TABLE)["steps"]
               if row["name"] == "final_test_pattern_replay")
    table = {"steps": [row]}
    retained = {"features": {"requires_dft": False}}
    closed = {"features": {**retained["features"], "production_coverage_declared": False,
                           "production_coverage_unresolved": False}}
    unknown = milestone_readiness(retained, table, engine.predicate)["milestones"]["volume"]
    inapplicable = milestone_readiness(closed, table, engine.predicate)["milestones"]["volume"]
    assert unknown["unknown_applicability"] == [row["name"]]
    assert inapplicable["unknown_applicability"] == []


def test_publishing_discloses_implementation_decisions_from_their_structured_record():
    row=result('r')
    report={'steps':[row],
            'feature_sources':{'requires_scan':'L20#/fields/scan_chains (worded any way at all)',
                               'requires_cts':'L8#/clock_domains'},
            'implementation_decisions':{'requires_scan':{'status':'applied','source':'d.json#/dft','reason':'<reason>'}}}
    report['evidence_summary']=evidence_summary(report,{'steps':[dict(name='r')]})
    text=publishing_text(report)
    assert 'Implementation decision (requires_scan): applied - d.json#/dft: <reason>' in text
    assert 'requires_cts' not in text
    rendered=publishing_html(report)
    assert 'Implementation decision (requires_scan)' in rendered and '&lt;reason&gt;' in rendered
    # prose alone, without the structured record, is not a disclosure source
    prose={'steps':[row],'feature_sources':{'requires_scan':'scan added by implementation decision'}}
    prose['evidence_summary']=report['evidence_summary']
    assert 'Implementation decision' not in publishing_text(prose)


def test_a_step70_pass_through_standard_b_says_what_it_rests_on():
    """A Step 70 PASS that includes cases passed through standard B must not read as a bare PASS: the row states that
    the PASS rests on declared guard bands over a calibrated method, with the guard values."""
    guarded=result('candidate_signal_integrity',
                   native_metrics={'glitch__standard_b__pass__count': 12,
                                   'glitch__standard_b__guard__g_screen': 0,
                                   'glitch__standard_b__guard__a_screen_margin_fraction': 0.05,
                                   'glitch__standard_b__guard__g_align_margin_fraction': 0.03})
    plain=result('other_row', native_metrics={'glitch__standard_b__pass__count': 0})
    guarded['metrics']=[check()]; plain['metrics']=[check()]
    report={'steps':[guarded, plain]}
    report['evidence_summary']=evidence_summary(report)
    rows={r['name']: r for r in report['evidence_summary']['rows']}
    assert rows['candidate_signal_integrity']['native_status']=='PASS'
    assert 'native_qualification' not in rows['other_row']
    text=publishing_text(report)
    line=next(l for l in text.splitlines() if l.startswith('| candidate_signal_integrity |'))
    assert 'PASS (12 case(s) PASS through standard B: resting on declared guard bands over a calibrated method' in line
    assert 'a_screen_margin_fraction=0.05' in line and 'g_align_margin_fraction=0.03' in line and 'g_screen=0' in line
    assert '| other_row | measured_within_limit | PASS |' in text
    assert 'declared guard bands over a calibrated method' in publishing_html(report)


def test_physical_milestones_require_the_routes_own_release():
    table = engine.read_json(engine.TABLE)
    macro, die = 'ip_release_views_and_documentation', 'design_release'
    endpoints = {'steps': [row for row in table['steps'] if row['name'] in (macro, die)]}
    for hard_ip, required, other in [(True, macro, die), (False, die, macro)]:
        features = {'ic': not hard_ip, 'ip': hard_ip, 'hard_ip': hard_ip}
        for present in (required, other):
            report = {'steps': [result(present)], 'features': features}
            stages = milestone_readiness(report, endpoints, engine.predicate)['milestones']
            for stage in ('shuttle', 'volume'):
                assert stages[stage]['required_rows'] == [required]
                assert stages[stage]['not_measured'] == ([] if present == required else [required])


def test_owned_native_report_publication_binds_before_copy(tmp_path, monkeypatch):
    import hashlib
    import vibeic_temp
    from flow_engine_evidence import capture_report_bindings, validate_report_publication
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setenv("VIBEIC_TMP", str(tmp_path / "scratch"))
    with vibeic_temp.execution("test", "report", destination=project / "reports/native") as work:
        report = work.run / "native.log"
        report.write_bytes(b"actual native output\n")
        structured = work.run / "native.json"
        structured.write_text(json.dumps({"native_path": str(report), "unicode": "測試"}, ensure_ascii=False))
        project_report = project / "report.json"
        project_report.write_text(json.dumps({"native_path": str(report), "unicode": "測試"}, ensure_ascii=False))
        script = work.run / "native.tcl"
        script.write_text("read " + str(report) + "\n")
        paths = list(map(str, (report, structured, project_report, script)))
        binding, raw, custody = capture_report_bindings(project, paths, work)
        final_relative = (work.destination / work.run.name / report.name).relative_to(project).as_posix()
        assert raw[final_relative] == hashlib.sha256(report.read_bytes()).hexdigest()
        assert custody[final_relative]["source_scope"] == "owned_execution"
        assert not (project / final_relative).exists()
        row = {"name": "native", "reports": paths,
               "gate_evidence": {"reports": binding, "report_publication": custody}}
        assert work.publish() is not None
        vibeic_temp.relocate_project(project, work.mapping)
        row = vibeic_temp.relocate(row, work.mapping)
        assert validate_report_publication(project, [row]) == []
        (project / final_relative).write_bytes(b"modified after publication\n")
        assert validate_report_publication(project, [row])[0][0] == "native"


def test_native_evidence_refuses_foreign_or_missing_report(tmp_path, monkeypatch):
    import pytest
    import vibeic_temp
    from flow_engine_evidence import capture_report_bindings
    project = tmp_path / "project"
    project.mkdir()
    foreign = tmp_path / "foreign.log"
    foreign.write_text("unowned file")
    monkeypatch.setenv("VIBEIC_TMP", str(tmp_path / "scratch"))
    with vibeic_temp.execution("test", "report", destination=project / "reports/native") as work:
        with pytest.raises(ValueError):
            capture_report_bindings(project, [str(foreign)], work)
        with pytest.raises(ValueError):
            capture_report_bindings(project, [str(work.run / "absent.log")], work)
        link = work.run / "link.log"
        link.symlink_to(foreign)
        with pytest.raises(ValueError):
            capture_report_bindings(project, [str(link)], work)


def test_native_report_changed_between_capture_and_publication_is_not_bound(tmp_path, monkeypatch):
    import vibeic_temp
    from flow_engine_evidence import capture_report_bindings, validate_report_publication
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setenv("VIBEIC_TMP", str(tmp_path / "scratch"))
    with vibeic_temp.execution("test", "report", destination=project / "reports/native") as work:
        report = work.run / "native.json"
        report.write_text(json.dumps({"verdict": "FAIL", "owner": str(work.run)}))
        binding, _, custody = capture_report_bindings(project, [str(report)], work)
        row = {"name": "native", "reports": [str(report)],
               "gate_evidence": {"reports": binding, "report_publication": custody}}
        # Same pathname, different result after the measurement: never bind it.
        report.write_text(json.dumps({"verdict": "PASS", "owner": str(work.run)}))
        work.publish()
        row = vibeic_temp.relocate(row, work.mapping)
        assert validate_report_publication(project, [row])[0][0] == "native"
