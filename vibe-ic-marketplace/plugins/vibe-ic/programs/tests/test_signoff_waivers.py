import json
from pathlib import Path

import pytest

import signoff_waivers as waiver

k = pytest.importorskip('klayout.db')
r = pytest.importorskip('klayout.rdb')


def geometry(name='unit', transform=None, mutation=0):
    layout = k.Layout()
    layout.dbu = 0.001
    cell = layout.create_cell(name)
    layer = layout.layer(1, 0)
    shape = k.Polygon([k.Point(0, 0), k.Point(1200 + mutation, 0),
                       k.Point(1200, 700), k.Point(200, 900), k.Point(0, 400)])
    marker = k.Polygon(k.Box(1100, 100, 1250, 500))
    if transform is not None:
        shape = shape.transformed(transform)
        marker = marker.transformed(transform)
    cell.shapes(layer).insert(shape)
    cell.shapes(layout.layer(2, 1)).insert(k.Box(-200, -100, 150, 350).transformed(transform or k.Trans()))
    return layout, cell, marker


@pytest.mark.parametrize('mirror', [False, True])
@pytest.mark.parametrize('angle', [0, 90, 180, 270])
def test_hash_survives_rename_translation_and_d4(angle, mirror):
    layout, cell, marker = geometry()
    expected = waiver.location_hash(layout, cell, 'metal.1', [marker])
    layout, cell, marker = geometry('renamed', k.ICplxTrans(1, angle, mirror, 7501, -991))
    assert waiver.location_hash(layout, cell, 'metal.1', [marker]) == expected


def test_one_dbu_edit_other_rule_and_other_layer_do_not_attach():
    layout, cell, marker = geometry()
    expected = waiver.location_hash(layout, cell, 'metal.1', [marker])
    changed, other, mark = geometry(mutation=1)
    assert waiver.location_hash(changed, other, 'metal.1', [mark]) != expected
    assert waiver.location_hash(layout, cell, 'metal.2', [marker]) != expected
    cell.shapes(layout.layer(3, 0)).insert(k.Box(0, 0, 20, 20))
    assert waiver.location_hash(layout, cell, 'metal.1', [marker]) != expected


def test_native_rdb_and_flattened_child_geometry(tmp_path):
    layout, cell, marker = geometry()
    child = layout.create_cell('child')
    child.shapes(layout.layer(4, 0)).insert(k.Box(0, 0, 100, 100))
    cell.insert(k.CellInstArray(child.cell_index(), k.Trans(600, 0)))
    gds, report = tmp_path / 'unit.gds', tmp_path / 'drc.lyrdb'
    layout.write(str(gds))
    db = r.ReportDatabase()
    item = db.create_item(db.create_cell(cell.name).rdb_id(), db.create_category('metal.1').rdb_id())
    item.add_value(r.RdbItemValue(marker.to_dtype(layout.dbu)))
    db.save(str(report))
    found = waiver.findings(gds, report)
    assert len(found) == 1
    assert found[0]['location_hash'] == waiver.location_hash(layout, cell, 'metal.1', [marker])
    child.shapes(layout.layer(4, 0)).insert(k.Box(0, 0, 101, 100))
    assert waiver.location_hash(layout, cell, 'metal.1', [marker]) != found[0]['location_hash']


def test_librelane_magic_utf8_alias_loads_without_changing_report(tmp_path):
    layout, cell, _ = geometry()
    gds = tmp_path / 'unit.gds'
    layout.write(str(gds))
    report = tmp_path / 'drc.magic.lyrdb'
    original = b"<?xml version='1.0' encoding='utf8'?><report-database><cells/><categories/><items/></report-database>"
    report.write_bytes(original)
    assert waiver.findings(gds, report) == []
    assert report.read_bytes() == original


def entry(**updates):
    return dict(rule='metal.1', location_hash='a' * 64, manual_clause='DRM section 5',
                reason='Reviewed geometric exception', approver='Test Reviewer',
                approver_role='owner', approved=True,
                deck_version='b' * 64, context_um=2.0, **updates)


@pytest.mark.parametrize('approver', ['agent', 'Claude', 'Codex', 'AI', 'TODO', 'unknown', '', 'auto reviewer', 'N/A'])
def test_agent_and_placeholder_approvers_are_invalid(approver):
    item = entry()
    item['approver'] = approver
    result = waiver.match([], {'waivers': [item]}, {'klayout': 'b' * 64})
    assert result['invalid_waivers'] == 1


def test_empty_invalid_stale_and_exact_matches():
    finding = {'rule': 'metal.1', 'location_hash': 'a' * 64, 'context_um': 2.0, 'tool': 'klayout'}
    versions = {'klayout': 'b' * 64}
    assert waiver.match([finding], {'waivers': []}, versions)['unwaived_findings'] == 1
    missing = entry()
    del missing['manual_clause']
    stale = entry()
    stale['deck_version'] = 'c' * 64
    result = waiver.match([finding], {'waivers': [missing, stale, entry()]}, versions)
    assert (result['invalid_waivers'], result['stale_waivers'], result['waived_findings']) == (1, 1, 1)
    assert result['affects_native_verdict'] is False
    finding['tool'] = 'magic'
    assert waiver.match([finding], {'waivers': [entry()]}, versions)['unwaived_findings'] == 1


@pytest.mark.parametrize('field,value', [('approved', False), ('approver_role', 'engineer')])
def test_only_explicit_owner_approval_matches(field, value):
    approved = entry()
    approved[field] = value
    assert waiver.match([], {'waivers': [approved]}, {'klayout': 'b' * 64})['invalid_waivers'] == 1


def test_one_waiver_does_not_cover_a_cloned_finding():
    finding = {'rule': 'metal.1', 'location_hash': 'a' * 64, 'context_um': 2.0, 'tool': 'klayout'}
    result = waiver.match([finding, finding], {'waivers': [entry()]}, {'klayout': 'b' * 64})
    assert result['waived_findings'] == result['unwaived_findings'] == 1


def native_project(project, extra_finding=False):
    layout, cell, marker = geometry()
    gds = project / 'input.gds'
    layout.write(str(gds))
    for tool, folder, filename in [('klayout', 'klayout_drc', 'drc.klayout.lyrdb'),
                                   ('magic', 'magic_drc', 'drc.magic.lyrdb')]:
        directory = project / 'steps/final_physical_verification' / folder
        directory.mkdir(parents=True)
        runset = directory / 'run.drc'
        runset.write_text('native rule deck fixture\n')
        waiver.write_json(directory / 'config.json', {'KLAYOUT_DRC_RUNSET': str(runset), 'MAGICRC': str(runset)})
        waiver.write_json(directory / 'state_in.json', {'gds': '/work/project/input.gds'})
        db = r.ReportDatabase()
        if tool == 'klayout':
            cid, rid = db.create_cell(cell.name).rdb_id(), db.create_category('metal.1').rdb_id()
            item = db.create_item(cid, rid)
            item.add_value(r.RdbItemValue(marker.to_dtype(layout.dbu)))
            if extra_finding:
                item = db.create_item(cid, rid)
                item.add_value(r.RdbItemValue(k.DBox(0, 0, .1, .1)))
        (directory / 'reports').mkdir()
        db.save(str(directory / 'reports' / filename))
    _, report = waiver.aggregate(project, {})
    approved = entry()
    approved.update(location_hash=report['findings'][0]['location_hash'], deck_version=report['deck_versions']['klayout'])
    return approved


@pytest.mark.parametrize('missing', ['category', 'cell'])
def test_unassigned_marker_stays_unwaived_before_an_approved_match(tmp_path, missing):
    from copy import deepcopy
    from xml.etree import ElementTree

    approved = native_project(tmp_path)
    waiver.write_json(tmp_path / 'input/waiver_register.json', {'waivers': [approved]})
    report = tmp_path / 'steps/final_physical_verification/klayout_drc/reports/drc.klayout.lyrdb'
    tree = ElementTree.parse(report)
    items = tree.find('items')
    items.append(deepcopy(items[0]))
    items[0].remove(items[0].find(missing))
    tree.write(report)

    _, matches = waiver.aggregate(tmp_path, {})
    unassigned, intact = matches['findings']
    assert matches['unwaived_findings'] == matches['waived_findings'] == 1
    assert unassigned['location_hash'] is None and unassigned['waiver'] is None
    assert unassigned['rule'] == (None if missing == 'category' else 'metal.1')
    assert unassigned['cell'] == (None if missing == 'cell' else 'unit')
    assert intact['waiver'] == approved


@pytest.mark.parametrize('change,expected', [('clean', 'PASS'), ('approved', 'PASS_WITH_WAIVERS'),
    ('mixed', 'FAIL'), ('missing_approval', 'FAIL'), ('location', 'FAIL'), ('deck', 'FAIL'), ('lvs', 'FAIL')])
def test_step_89_keeps_native_failure_and_waives_only_complete_drc(tmp_path, change, expected):
    import flow_engine as engine
    approved = native_project(tmp_path, extra_finding=change == 'mixed')
    if change == 'missing_approval':
        approved['approved'] = False
    elif change == 'location':
        approved['location_hash'] = 'f' * 64
    elif change == 'deck':
        approved['deck_version'] = 'f' * 64
    waiver.write_json(tmp_path / 'input/waiver_register.json', {'waivers': [approved]} if change != 'clean' else {'waivers': []})
    metrics = {'klayout__drc_error__count': 0 if change == 'clean' else 2 if change == 'mixed' else 1,
               'magic__drc_error__count': 0, 'magic__illegal_overlap__count': 0,
               'design__lvs_error__count': 1 if change == 'lvs' else 0,
               'klayout__soft_connection_error__count': 0, 'klayout__extraction_error__count': 0}
    native = engine.ToolResult(True, 0 if change == 'clean' else 1, metrics,
        native_steps=[{'name': 'Checker.KLayoutDRC', 'ran': True,
                       'exit_code': 0 if change == 'clean' else 1, 'status': 'PASS' if change == 'clean' else 'FAIL'}])
    row = next(item for item in engine.read_json(engine.TABLE)['steps'] if item['name'] == 'final_physical_verification')
    features = {'physical': True, 'hard_ip': False, 'package_interface': True}
    result = engine.finish_step(tmp_path, row, row['tool'], native, {}, features, elapsed=0)
    assert result['status'] == expected
    assert result['native_result']['status'] == ('PASS' if change == 'clean' else 'FAIL')
    if expected == 'PASS_WITH_WAIVERS':
        assert result['waived_findings'] == 1
        assert result['metrics'][1]['status'] == 'FAIL'


def test_shuttle_accepts_waiver_volume_needs_written_acknowledgement():
    import flow_engine as engine
    from flow_engine_evidence import milestone_readiness, evidence_summary, publishing_text
    row = {'name': 'physical', 'title': 'Physical', 'status': 'PASS_WITH_WAIVERS',
           'native_result': {'status': 'FAIL'}, 'tool_ran': True, 'waived_findings': 1,
           'approved_waivers': [entry()], 'metrics': [], 'observations': []}
    table = {'steps': [{'name': 'physical', 'when': 'always', 'milestone': 'shuttle'}]}
    report = {'steps': [row]}
    readiness = milestone_readiness(report, table, engine.predicate)
    assert readiness['milestones']['shuttle']['readiness_status'] == 'READY_WITH_WAIVERS'
    assert readiness['milestones']['volume']['measurement_status'] == 'INCOMPLETE'
    row['approved_waivers'][0]['written_acknowledgement'] = {
        'source': 'foundry', 'written': True, 'reference': 'synthetic written acknowledgement'}
    assert milestone_readiness(report, table, engine.predicate)['milestones']['volume']['readiness_status'] == 'READY_WITH_WAIVERS'
    report.update(evidence_summary=evidence_summary(report, table), milestone_readiness=readiness)
    text = publishing_text(report)
    assert 'FAIL | PASS_WITH_WAIVERS | 1' in text
    row['approved_waivers'][0]['written_acknowledgement']['reference'] = 'TODO'
    assert milestone_readiness(report, table, engine.predicate)['milestones']['volume']['measurement_status'] == 'INCOMPLETE'


def test_deck_digest_changes_with_included_rule(tmp_path):
    runset = tmp_path / 'run.drc'
    runset.write_text('load rules\n')
    rules = tmp_path / 'rule_decks'
    rules.mkdir()
    rule = rules / 'metal.rb'
    rule.write_text('width 1\n')
    digest = waiver.deck_version(runset)
    rule.write_text('width 2\n')
    assert waiver.deck_version(runset) != digest


@pytest.mark.parametrize('errors', [0, 1])
def test_aggregate_preserves_native_verdict_with_register(tmp_path, errors):
    import flow_engine as engine
    from test_flow_engine import command_row, execute
    measure = command_row('native_measure', errors)
    row = next(item for item in engine.read_json(engine.TABLE)['steps'] if item['name'] == 'signoff_aggregation')
    first = execute(tmp_path, [measure, row])
    assert not (tmp_path / 'input/waiver_register.json').exists()
    absent = json.loads((tmp_path / 'steps/signoff_aggregation/waiver_match.json').read_text())
    assert absent['invalid_waivers'] == absent['stale_waivers'] == absent['waived_findings'] == 0
    waiver.write_json(tmp_path / 'input/waiver_register.json', {'waivers': [entry()]})
    second = execute(tmp_path, [measure, row])
    a, b = first['steps'][-1], second['steps'][-1]
    assert a['status'] == b['status'] == ('FAIL' if errors else 'PASS')
    assert a['metrics'] == b['metrics']
    assert b['native_metrics']['non_passing_steps'] == errors
    assert all(item['limit'] is None for item in b['observations'])
    assert json.loads((tmp_path / 'steps/signoff_aggregation/waiver_match.json').read_text())['affects_native_verdict'] is False


def test_release_record_does_not_sign_or_create_approval_files(tmp_path, monkeypatch):
    monkeypatch.setattr(waiver, 'HERE', tmp_path / 'plugin/programs')
    matrix = tmp_path / 'plugin/flow/pdk_manual_coverage/test.json'
    waiver.write_json(matrix, {'status': 'PARTIAL', 'rules': [{'id': 'A.1', 'coverage': 'review'}]})
    waiver.write_json(tmp_path / 'input/manual_rule_review.json', {'reviews': [
        {'id': 'A.1', 'reviewer': 'agent', 'status': 'REVIEWED', 'reason': 'not a human'}]})
    gds = tmp_path / 'chip.gds'
    gds.write_bytes(b'gds')
    destination = tmp_path / 'release'
    record = waiver.release_record(tmp_path, destination,
        {'PDK': 'test', 'DESIGN_NAME': 'chip'}, gds,
        current={'name': 'design_release', 'status': 'FAIL'})
    assert record['signatures'] == []
    assert record['per_step_status']['design_release'] == 'FAIL'
    assert record['image_identity'] is None
    assert record['manual_rule_review']['rules'][0]['reviewer'] is None
    assert record['manual_rule_review']['rules'][0]['status'] == 'UNREVIEWED'
    assert not (destination / 'release_manifest.json').exists()
    assert not (destination / 'SHA256SUMS').exists()
    assert not (tmp_path / 'input/release_approval.json').exists()


@pytest.mark.parametrize('suffix', ['.tech', '.drc', '.json'])
def test_native_rule_and_parameter_mutations_stale_waivers(tmp_path, suffix):
    runset = tmp_path / 'run.drc'
    runset.write_text('include rules\n')
    nested = tmp_path / 'rules'
    nested.mkdir()
    source = nested / ('rule' + suffix)
    source.write_text('original\n')
    approved = entry()
    approved['deck_version'] = waiver.deck_version(runset)
    source.write_text('changed\n')
    assert waiver.match([], {'waivers': [approved]}, {'klayout': waiver.deck_version(runset)})['stale_waivers'] == 1


def test_magic_digest_covers_declared_external_technology(tmp_path):
    rc = tmp_path / 'project/pad.magicrc'
    rc.parent.mkdir()
    rc.write_text('tech load native\n')
    tech = tmp_path / 'pdk/native.tech'
    tech.parent.mkdir()
    tech.write_text('width 1\n')
    old = waiver.deck_version(rc, [tech])
    tech.write_text('width 2\n')
    assert waiver.deck_version(rc, [tech]) != old


@pytest.mark.parametrize('change', ['missing_state', 'unmeasured_native'])
def test_incomplete_native_measurement_cannot_be_waived(tmp_path, change):
    approved = native_project(tmp_path)
    waiver.write_json(tmp_path / 'input/waiver_register.json', {'waivers': [approved]})
    if change == 'missing_state':
        (tmp_path / 'steps/final_physical_verification/klayout_drc/state_in.json').unlink()
    _, matches = waiver.aggregate(tmp_path, {})
    native = [{'name': 'Checker.KLayoutDRC', 'ran': True, 'exit_code': 1, 'status': 'FAIL'}]
    if change == 'unmeasured_native':
        native.append({'name': 'Netgen.LVS', 'ran': True, 'exit_code': None, 'status': 'NOT_MEASURED'})
    result = {'status': 'FAIL', 'metrics': [{'metric': 'klayout__drc_error__count', 'status': 'FAIL', 'value': 1}],
              'native_steps': native}
    assert waiver.accepted_drc_waivers(result, matches) == []


def test_manual_review_does_not_sign_same_id_in_another_section(tmp_path, monkeypatch):
    monkeypatch.setattr(waiver, 'HERE', tmp_path / 'plugin/programs')
    waiver.write_json(tmp_path / 'plugin/flow/pdk_manual_coverage/test.json', {'rules': [
        {'id': 'A.1', 'section': '1', 'coverage': 'review'},
        {'id': 'A.1', 'section': '2', 'coverage': 'added', 'review': {'reason': 'Partial'}}]})
    waiver.write_json(tmp_path / 'input/manual_rule_review.json', {'reviews': [
        {'id': 'A.1', 'section': '1', 'reviewer': 'Test Reviewer', 'status': 'REVIEWED', 'reason': 'synthetic'}]})
    gds = tmp_path / 'chip.gds'
    gds.write_bytes(b'gds')
    record = waiver.release_record(tmp_path, tmp_path / 'release', {'PDK': 'test'}, gds)
    assert [item['status'] for item in record['manual_rule_review']['rules']] == ['REVIEWED', 'UNREVIEWED']


@pytest.mark.parametrize('change', ['revoked', 'deck_changed'])
def test_aggregate_preserves_native_pass_and_revalidates_cached_waivers(tmp_path, monkeypatch, change):
    from copy import deepcopy
    import flow_engine as engine
    from test_flow_engine import execute
    approved = native_project(tmp_path)
    waiver.write_json(tmp_path / 'input/waiver_register.json', {'waivers': [approved]})
    rows = [deepcopy(row) for row in engine.read_json(engine.TABLE)['steps']
            if row['name'] in {'final_physical_verification', 'signoff_aggregation', 'compliance_and_final_adoption'}]
    for row in rows:
        row['when'] = 'always'
        if row['tool'].get('kind') == 'profiles':
            # This synthetic table has no die predicates: take the chip (digital die) profile.
            row['tool'] = next(p['tool'] for p in row['tool']['profiles'] if p['when'] == 'otherwise')
    native = engine.ToolResult(True, 1,
        {'klayout__drc_error__count': 1, 'magic__drc_error__count': 0,
         'magic__illegal_overlap__count': 0, 'design__lvs_error__count': 0,
         'klayout__soft_connection_error__count': 0, 'klayout__extraction_error__count': 0},
        native_steps=[{'name': 'Checker.KLayoutDRC', 'status': 'FAIL', 'ran': True, 'exit_code': 1}])
    def measured(*args):
        native_project(tmp_path)
        return native
    monkeypatch.setattr(engine.NativeChain, 'execute', measured)
    report = execute(tmp_path, rows)
    physical, aggregation, adoption = report['steps']
    assert physical['status'] == aggregation['status'] == adoption['status'] == 'PASS_WITH_WAIVERS'
    assert physical['native_result']['status'] == 'FAIL'
    assert aggregation['native_result']['status'] == 'PASS'
    assert adoption['native_result']['status'] == 'PASS'
    assert aggregation['waived_findings'] == 1
    assert adoption['waived_findings'] == 1
    assert report['pass'] == 0
    assert report['pass_with_waivers'] == 3
    if change == 'revoked':
        waiver.write_json(tmp_path / 'input/waiver_register.json', {'waivers': []})
    else:
        (tmp_path / 'steps/final_physical_verification/klayout_drc/run.drc').write_text('changed deck\n')
    route = {'entry_step': rows[0]['name'], 'verify_through': rows[-1]['name'],
             'delivery_target': 'rtl', 'input_contract': 'original'}
    replay = engine.run(tmp_path, table={'steps': rows}, route=route,
                        from_name='signoff_aggregation', to_name='compliance_and_final_adoption')
    assert replay['steps'][-1]['status'] == 'FAIL'
    assert replay['steps'][0]['native_metrics']['non_passing_steps'] == 1
    assert replay['steps'][-1]['native_metrics']['non_passing_steps'] == 2
