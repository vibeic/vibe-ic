"""Original thermal input authority; source controls, no physical reruns."""
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import thermal_screen_check as thermal


def write(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj))
    return path


def declared(project, code, **fields):
    return write(project / f'phase1/generated_docs/{code}_TEST.json', {'fields': fields})


def run(project, **measured):
    report = write(project / 'native.json', measured)
    return thermal.evaluate(report, None, 1, None, None, None, None, None, project=project)


@pytest.mark.parametrize('value,expected', [(100,'FAIL'), (90,'PASS'), (None,'SKIP')])
def test_document_junction_max_is_not_lost(tmp_path, value, expected):
    source = declared(tmp_path, 'L1', junction_temperature_range_c={'min_c':-20,'max_c':90})
    measured = {'total_power_w':.1}
    if value is not None:
        measured['tj_c'] = value
    status, result = run(tmp_path, **measured)
    assert status == expected
    assert result['original_limit_checks'][0]['source']['file'] == str(source.relative_to(tmp_path))
    assert result['original_limit_checks'][0]['source']['field'] == 'fields.junction_temperature_range_c'


def test_package_power_does_not_require_area_or_invent_temperature(tmp_path):
    declared(tmp_path, 'L1', package_info={'max_power_w':.2})
    p = write(tmp_path/'native.json', {'total_power_w':.3})
    status, result = thermal.evaluate(p,None,None,None,None,None,12,25,project=tmp_path)
    assert status == 'FAIL'
    assert result['measured']['tj_c'] is None


def test_l25_operating_range_is_not_a_junction_or_ambient_rating(tmp_path):
    declared(tmp_path,'L25',temp_range={'min_c':-40,'max_c':85})
    assert run(tmp_path,total_power_w=.1,tj_c=110)[0] == 'SKIP'
    assert run(tmp_path,total_power_w=.1,tj_c=110,operating_temperature_c=85)[0] == 'PASS'
    assert run(tmp_path,total_power_w=.1,operating_temperature_c=-41)[0] == 'FAIL'


def test_ambient_and_junction_limits_do_not_shadow_each_other(tmp_path):
    declared(tmp_path,'L1',ambient_temperature_range_c=[-40,85],tj_max_c=130)
    assert run(tmp_path,total_power_w=.1,tj_c=120,ambient_temperature_c=90)[0] == 'FAIL'
    assert run(tmp_path,total_power_w=.1,tj_c=120,ambient_temperature_c=80)[0] == 'PASS'


def test_no_targets_no_pdk_stays_observed(tmp_path):
    status, result = run(tmp_path,total_power_w=20,tj_c=180)
    assert status == 'PASS'
    assert result['original_limit_checks'] == []
    assert any(f['rule']=='THERMAL_OBSERVATIONS' for f in result['findings'])


def test_report_cannot_supply_its_own_limit(tmp_path):
    status,result=run(tmp_path,total_power_w=20,tj_c=180,tj_max_c=90)
    assert status=='PASS'
    assert not result['original_limit_checks']


@pytest.mark.parametrize('bound', [{'max_c':'bad'}, {'min_c':100,'max_c':90}, {'max_c':True}])
def test_invalid_declared_target_is_not_silently_an_observation(tmp_path,bound):
    declared(tmp_path,'L1',junction_temperature_range_c=bound)
    status,result=run(tmp_path,total_power_w=.1,tj_c=80)
    assert status=='SKIP'
    assert result['original_limit_checks'][0]['status']=='NOT_MEASURED'


def test_measured_fail_wins_over_another_missing_metric(tmp_path):
    declared(tmp_path,'L1',tj_max_c=90,package_info={'max_power_w':.1})
    status,result=run(tmp_path,total_power_w=.2)
    assert status=='FAIL'
    assert {r['status'] for r in result['original_limit_checks']}=={'FAIL','NOT_MEASURED'}


def test_selected_pdk_range_with_citation_and_no_burnin_default(tmp_path):
    p=write(tmp_path/'native.json', {'tj_c':130})
    status,result=thermal.evaluate(p,None,None,None,None,None,None,None,project=tmp_path,pdk='gf180mcuD')
    assert status=='FAIL'
    check=result['original_limit_checks'][0]
    assert check['min']==-40 and check['max']==125
    assert check['source']['section']=='14.1.1 Temperature Limits'
    assert check['source']['commit']=='de3240d7529a6970437ac3344820aaae7839f215'
    assert thermal.evaluate(p,None,None,None,None,None,None,None,project=tmp_path,pdk='unknown')[0]=='PASS'


def test_cli_file_argument_keeps_project_and_declared_limits(tmp_path,capsys):
    declared(tmp_path,'L1',tj_max_c=90)
    p=write(tmp_path/'native.json',{'tj_c':100})
    assert thermal.main([str(p),'--project',str(tmp_path)])==1
    assert json.loads(capsys.readouterr().out)['original_limit_checks'][0]['status']=='FAIL'


def test_legacy_ladder_does_not_drop_document_target(tmp_path):
    import signoff_ladder_run as ladder
    declared(tmp_path,'L1',tj_max_c=90)
    write(tmp_path/'reports/phase3/power.json',{'tj_c':100})
    result=ladder.check_tier_thermal(tmp_path)
    assert result.verdict=='FAIL'
    assert result.details['original_limit_checks'][0]['max']==90


def test_document_and_pdk_limits_both_decide(tmp_path):
    declared(tmp_path,'L1',tj_max_c=90)
    declared(tmp_path,'L19',pdk_target='gf180mcuD')
    status,result=run(tmp_path,tj_c=100,total_power_w=.1)
    assert status=='FAIL'
    assert len(result['original_limit_checks'])==2
    assert {c['status'] for c in result['original_limit_checks']}=={'PASS','FAIL'}


def test_selected_pdk_is_not_an_alternate_document_target(tmp_path):
    declared(tmp_path,'L19',pdk_target='gf180mcuD')
    p=write(tmp_path/'native.json',{'tj_c':130})
    status,result=thermal.evaluate(p,None,None,None,None,None,None,None,project=tmp_path,pdk='other')
    assert status=='PASS'
    assert not result['original_limit_checks']


def test_lower_junction_edge_and_no_default_burnin_allowance(tmp_path):
    p=write(tmp_path/'native.json',{'tj_c':-41})
    assert thermal.main([str(p),'--pdk','gf180mcuD'])==1


@pytest.mark.parametrize('value', [float('nan'),float('inf'),True])
def test_invalid_measurement_cannot_satisfy_original_limit(tmp_path,value):
    declared(tmp_path,'L1',tj_max_c=90)
    assert run(tmp_path,total_power_w=.1,tj_c=value)[0]=='SKIP'


def test_null_l25_skeleton_and_informational_targets_do_not_gate(tmp_path):
    declared(tmp_path,'L25',temp_range={'min_c':None,'max_c':None})
    declared(tmp_path,'L1',tj_max_c={'max':90,'informational':True})
    status,result=run(tmp_path,total_power_w=.1,tj_c=100)
    assert status=='PASS'
    assert result['original_limit_checks']==[]


def test_l1_flat_target_and_exclusive_edge(tmp_path):
    write(tmp_path/'phase1/generated_docs/L1_TEST.json',{'tj_max_c':{'max':90,'max_exclusive':True}})
    assert run(tmp_path,tj_c=90)[0]=='FAIL'


def test_cli_argument_does_not_replace_stricter_document_limit(tmp_path,capsys):
    declared(tmp_path,'L1',tj_max_c=90)
    p=write(tmp_path/'native.json',{'tj_c':100})
    assert thermal.main([str(p),'--project',str(tmp_path),'--tj-max','150'])==1


def test_a16_keeps_project_and_selected_pdk_authority(tmp_path):
    import analog_native_physical as physical
    declared(tmp_path,'L1',tj_max_c=90)
    write(tmp_path/'native.json',{'total_power_w':.1,'tj_c':100})
    result=physical._reliability(tmp_path,'unit','','','gf180mcuD',{
        'thermal':{'report':'native.json','arguments':{'pdk':'other'}}})
    row=result['metrics']['thermal']
    assert row['status']=='FAIL'
    assert len(row['result']['original_limit_checks'])==2
    assert result['status']=='FAIL'


def test_absent_report_keeps_cited_unmeasured_target(tmp_path,capsys):
    declared(tmp_path,'L1',tj_max_c=90)
    assert thermal.main([str(tmp_path)])==3
    report=json.loads(capsys.readouterr().out)
    assert report['original_limit_checks'][0]['status']=='NOT_MEASURED'
    assert report['original_limit_checks'][0]['max']==90


def test_invalid_total_power_does_not_satisfy_package_limit(tmp_path):
    declared(tmp_path,'L1',package_info={'max_power_w':.2})
    assert run(tmp_path,total_power_w=-.1,tj_c=80)[0]=='SKIP'


def test_datasheet_operating_range_capital_c(tmp_path):
    declared(tmp_path,'L1',operating_temperature_range_C=[-20,70])
    assert run(tmp_path,operating_temperature_c=71,total_power_w=.1)[0]=='FAIL'


def test_synthesized_protocol_temperature_is_not_a_datasheet_authority(tmp_path):
    declared(tmp_path,'L5',operating_temperature_range_C=[-40,85])
    declared(tmp_path,'L9',operating_temperature_range_C=[-40,85])
    assert run(tmp_path,operating_temperature_c=100,total_power_w=.1)[1]['original_limit_checks']==[]


def test_partial_envelope_does_not_hide_an_original_flat_target(tmp_path):
    write(tmp_path/'phase1/generated_docs/L1_TEST.json',{
        'tj_max_c':90,'fields':{'package_info':{'max_power_w':.2}}})
    status,result=run(tmp_path,tj_c=100,total_power_w=.1)
    assert status=='FAIL'
    assert len(result['original_limit_checks'])==2
