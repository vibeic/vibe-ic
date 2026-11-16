"""Row4 applicability follows explicit design targets, without a safety verdict."""
import json

import pytest
import flow_engine as engine

NAME='functional_safety_plan_and_tool_confidence'


def run(project,payload,wrapped=True):
    docs=project/'phase1/generated_docs'
    docs.mkdir(parents=True)
    (docs/'L1_DATASHEET.json').write_text(json.dumps({'fields':payload} if wrapped else payload))
    return engine.run(project,route={'delivery_target':'ip_hardmacro',
        'entry_step':NAME,'verify_through':NAME},from_name=NAME,to_name=NAME,keep_temp=True)


@pytest.mark.parametrize('wrapped',[False,True])
@pytest.mark.parametrize('payload',[
    {},{'requires_functional_safety':True},{'requires_safety_plan':True},
    {'safety_standard':'NOT_STATED'},{'asil':'UNKNOWN'},{'sil_target':None},
    {'safety_standard':True},{'safety_standard':2},{'sil':True},{'safety_standards':[]},
])
def test_undeclared_target_is_not_applicable_never_pass(tmp_path,payload,wrapped):
    report=run(tmp_path,payload,wrapped)
    assert report['selected_names']==[]
    assert report['pass']==0
    row=next(r for r in report['not_selected'] if r['name']==NAME)
    assert row['status']=='NOT_APPLICABLE'
    assert row['reason']=='Design input declares no functional safety standard, ASIL, or SIL target.'


@pytest.mark.parametrize('wrapped',[False,True])
@pytest.mark.parametrize('payload',[
    {'asil':'B'},{'asil_target':'ASIL-D'},{'sil':2},{'sil_target':'SIL 3'},
    {'safety_standard':'IEC 61508'},{'functional_safety_standard':'ISO 26262:2018'},
    {'safety_standards':['IEC 62061']},
    {'functional_safety':{'standard':'ISO 26262','asil':'A'}},
    {'requires_functional_safety':False,'requires_safety_plan':False,'sil_target':1},
])
def test_declared_target_selects_only_plan_and_has_no_measured_verdict(tmp_path,payload,wrapped):
    report=run(tmp_path,payload,wrapped)
    assert report['selected_names']==[NAME]
    assert report['pass']==0
    row=report['steps'][0]
    assert row['status']=='NOT_MEASURED'
    assert not row['tool_ran']
    source=report['feature_sources']['requires_safety_plan']
    assert 'L1_DATASHEET.json#/' in source
    assert ('#/fields/' in source)==wrapped
    if 'sil' in payload or 'sil_target' in payload or 'safety_standard' in payload:
        assert report['features']['requires_functional_safety'] is False
