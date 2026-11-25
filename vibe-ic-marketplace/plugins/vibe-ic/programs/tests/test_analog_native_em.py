from fractions import Fraction
import gzip
import json
from pathlib import Path
import struct

import pytest
import _plugin_tree  # noqa: F401
import analog_native_em as em
import _analog_a8_extraction_wrapper as wrapper


TABLE='''2.15 Maximum Current Densities
(11 years @105°C)
Metal1 IMAXM1 mA 0.36 A.v w = 0.16 ... 0.36 µm
Metal1 JMAXM1 mA/µm 1 A.v w > 0.36 µm
Metal2 IMAXM2 mA 0.6 A.v w = 0.2 … 0.3 µm
Metal2 JMAXM2 mA/µm 2 A.v w > 0.3 µm
Metal4 JMAXM4 mA/µm 2 A.v w > 0.3 µm
Via1 JMAXVIA1 mA/Via 0.4 A.v
Contact JMAXCNT mA/Cnt 0.3 A.v
2.16 Layer Thickness Values
'''
TECH='''planes
 metal1,m1
 metal2,m2
 active
end
types
 metal1 metal1,m1
 metal2 metal2,m2
 active diffusion,nd
 metal1 via1,v
 active contact,cnt
end
contact
 via1 metal1 metal2
 contact diffusion metal1
end
lef
 routing m1 Metal1
 routing m2 Metal2
 cut via1 Via1
end
'''


@pytest.mark.parametrize('material,width,current,status',[
 ('metal1','0.2',.0003,'PASS'),
 ('metal2','0.3',.0007,'FAIL'),
 ('metal2','0.31',.00061,'PASS'),
 ('metal2','0.199',.0001,'NOT_MEASURED'),
 ('metal4','0.5',.001,'PASS'),
])
def test_source_width_regimes_and_exact_units(material,width,current,status):
    limits=em.parse_process_limits(TABLE)
    result=em.evaluate_row({'current_a':current,'is_contact':False},limits[material],Fraction(width))
    assert result['status']==status


@pytest.mark.parametrize('cuts,current,status',[(1,.00045,'FAIL'),(4,.0007,'NOT_MEASURED'),(4,.00039,'PASS')])
def test_actual_single_cut_and_conservative_array_bound(cuts,current,status):
    result=em.evaluate_row({'current_a':current,'is_contact':True,'cuts_x':cuts,'cuts_y':1},
                           em.parse_process_limits(TABLE)['via1'],None)
    assert result['status']==status
    assert 'per_cut_current' not in result
    if cuts>1:assert result['current_scope']=='whole-array upper bound only'


@pytest.mark.parametrize('reverse', [False, True])
@pytest.mark.parametrize('cuts,extra_limit,current,expected', [
    (1, '0.8', .0001, 'NOT_MEASURED'),
    (1, '0.8', .00045, 'NOT_MEASURED'),
    (1, '0.8', .0009, 'FAIL'),
    (1, '0.4', .00045, 'FAIL'),
    (4, '0.8', .0001, 'NOT_MEASURED'),
])
def test_duplicate_cut_ratings_cannot_grant_pass(reverse, cuts, extra_limit, current, expected):
    original = 'Via1 JMAXVIA1 mA/Via 0.4 A.v'
    duplicate = f'Via1 JMAXVIA1 mA/Via {extra_limit} A.v'
    tables = em.parse_process_limits(TABLE.replace(original, original + '\n' + duplicate))
    rules = tables['via1']
    if reverse:
        rules.reverse()
    result = em.evaluate_row(
        {'current_a': current, 'is_contact': True, 'cuts_x': cuts, 'cuts_y': 1},
        rules, None,
    )
    assert result['status'] == expected
    assert result['limit_mA'] == float(extra_limit)
    assert result['cuts'] == [cuts, 1]


@pytest.mark.parametrize('drc,current,status',[(False,.0001,'NOT_MEASURED'),
                                             (True,.0001,'PASS'),
                                             (True,.0003,'NOT_MEASURED')])
def test_subminimum_sheet_partition_uses_lower_bound_of_complete_source_regimes(drc,current,status):
    rules=em.parse_process_limits(TABLE)['metal2']
    result=em.evaluate_row({'current_a':current,'is_contact':False},rules,Fraction('0.1'),
                           drc_qualified=drc)
    assert result['status']==status
    if drc:
        assert result['density_bound_mA_per_um_exact']=='2'
        assert result['limit_mA']==.2
        assert 'DRC-clean drawn wire' in result['current_scope']


def test_partition_bound_requires_complete_source_width_coverage():
    rules=em.parse_process_limits(TABLE)['metal2']
    rules[1]['width_gt_um']='0.4'
    result=em.evaluate_row({'current_a':1e-9,'is_contact':False},rules,Fraction('0.1'),
                           drc_qualified=True)
    assert result['status']=='NOT_MEASURED'


@pytest.mark.parametrize('header',['d g s b','d g s b\n+ w=0.35u l=0.34u ng=1 m=1',
                                    'd g s b params: w=0.35u l=0.34u'])
def test_native_mos_pairs_bind_typed_identity_terminals_and_consumed_model_order(header):
    source='.subckt unit d g s b\nXswitch d g s b opaque_foundry_42 w=1u l=1u\n.ends unit\n'
    topology={'block':'unit','devices':[{'name':'switch','role':'nmos','nets':['d','g','s','b']}]}
    raw='.subckt extracted nd ng ns nb\nXnative nd ng ns nb opaque_foundry_42 w=1u l=1u\n.ends extracted\n'
    models=['.subckt opaque_foundry_42 '+header+'\n.ends opaque_foundry_42\n']
    values={'actual.nd':1.1,'actual.ng':.8,'actual.ns':.1,'actual.nb':0}
    result=em.mos_stress(source,topology,'unit',raw,models,values,lambda n:'actual.'+n)
    assert result['status']=='PASS' and result['devices'][0]['role']=='nmos'
    assert result['devices'][0]['pairs_v']=={'gs':.8-.1,'gd':1.1-.8,'gb':.8,'ds':1.1-.1,'db':1.1,'sb':.1}
    assert result['source_models']['opaque_foundry_42']['source_instances']==['switch']
    assert result['maxima_by_model']['opaque_foundry_42']['db']=={'value_v':1.1,'instance':'Xnative'}
    topology['devices'][0]['nets']=['g','d','s','b']
    with pytest.raises(ValueError,match='terminals differ'):
        em.mos_stress(source,topology,'unit',raw,models,values,lambda n:'actual.'+n)


def test_native_mos_pair_export_does_not_guess_subcircuit_pin_order():
    source='.subckt unit d g s b\nXswitch d g s b opaque_model\n.ends unit\n'
    topology={'block':'unit','devices':[{'name':'switch','role':'pmos','nets':['d','g','s','b']}]}
    with pytest.raises(ValueError,match='d/g/s/b order'):
        em.mos_stress(source,topology,'unit','Xnative d g s b opaque_model',
                      ['.subckt opaque_model g d s b\n'],{},lambda n:n)


@pytest.mark.parametrize('unindented',[False,True])
def test_materials_come_from_actual_tech_aliases_and_contacts(unindented):
    text=TECH.replace(' routing','routing').replace(' cut','cut') if unindented else TECH
    aliases,known=em.material_map(text)
    assert aliases['m1']=='metal1' and aliases['v']=='via1'
    assert aliases['cnt']=='contact'
    assert 'nd' in known and 'nd' not in aliases
    assert 'unknown_metal' not in aliases


def put(path,text):
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(text,indent=2) if isinstance(text,dict) else text)
    return path


@pytest.fixture
def measured_case(tmp_path):
    bdir=tmp_path/'phase3/analog/unit'
    source=put(bdir/'unit.sp','.subckt unit a b\nRcore a b 1\n.ends unit\n')
    top=put(bdir/'topology.json',{'rails':{'vdd':'a','vss':'b'}})
    gds=put(bdir/'unit.gds','native geometry fixture')
    work=tmp_path/'native';raw=put(work/'unit__em.spice','.subckt unit__em a b\nR0 a b 1.0005\n.ends unit__em\n')
    text,interface=wrapper.build_wrapper(raw.read_text(),'unit__em',['a','b'])
    wp=put(work/'interface.sp',text)
    pp=put(work/'post.sp','.subckt unit a b\nXrcx a b '+interface['wrapper_subckt']+'\n.ends unit\n')
    dp=put(work/'op.sp','* native OP fixture\nxdut a b unit\n.control\nop\n.endc\n.end\n')
    scale=struct.unpack('f',struct.pack('f',.005))[0]
    header={'scale_um':scale,'scale_um_numerator':1,'scale_um_denominator':200,'resist_scale':1000}
    row={'node_a':'a','node_b':'b','type':'m2','type_long':'metal2','network':'a',
         'resistance_ohm':1.0,'ext_resistance_value':1,'is_contact':False,
         'width_grid':60,'length_grid':200,'width_um':60*scale,'length_um':200*scale}
    geometry=put(work/'geometry.jsonl',json.dumps(header)+'\n'+json.dumps(row)+'\n')
    capture=put(work/'op.raw','Title: native fixture\nPlotname: Operating Point\nFlags: real\nNo. Variables: 2\nNo. Points: 1\nVariables:\n0 v(a) voltage\n1 v(b) voltage\nValues:\n0 0.0001\n0\n')
    log=put(work/'native.log','Doing analysis at TEMP = 105\nNo. of Data Rows : 1\n')
    mapping=dict(row,spice_resistor='R0',spice_nodes=['a','b'],spice_resistance_ohm=1.0005,
                 voltage_vectors=['a','b'],voltage_v=[.0001,0],current_a=.0001/1.0005)
    currents=put(work/'currents.jsonl',json.dumps(mapping)+'\n')
    rec={'status':'PASS','returncode':0,'unchanged':True,'interface':interface,
         'inputs_before':[str(p) for p in [source,top,raw,geometry,wp,pp,dp]],
         'outputs':[str(p) for p in [capture,log,currents]]}
    receipt=put(work/'command.json',rec)
    extraction=put(work/'extraction.json',{'returncode':0,'unchanged':True,
        'source_inputs_before':[str(gds)],'outputs':[str(raw)]})
    setting={'receipt':str(receipt),'geometry':str(geometry),'spice':str(raw),'extraction_receipt':str(extraction)}
    return tmp_path,setting,{'receipt':receipt,'geometry':geometry,'capture':capture,'log':log,'currents':currents,'source':source,'gds':gds}


def grade(project,setting):
    aliases,known=em.material_map(TECH)
    return em.grade_case(project,setting,em.parse_process_limits(TABLE),aliases,known,
                         block='unit',rating_context=em.process_rating_context(TABLE))


def test_real_consumer_recomputes_native_current_and_pg_ranges(measured_case):
    project,setting,_=measured_case
    result,views=grade(project,setting)
    assert result['status']=='PASS' and result['graded_segments']==1
    assert result['pg_voltage_ranges']['a']=={'min_v':0.,'max_v':.0001,'sampled_endpoints':2}
    assert result['feed_voltages']=={'a':.0001,'b':0.}
    assert str(project/'phase3/analog/unit/unit.gds') in views


@pytest.mark.parametrize('copy_kind',['relative','absolute'])
@pytest.mark.parametrize('damage',[None,'missing'])
def test_limit_pdf_copy_is_resolved_from_project(
        measured_case, monkeypatch, tmp_path_factory, copy_kind, damage):
    project,case,_=measured_case
    original='source-owned limit bytes'
    pdf=put(project/'current-density.pdf',original)
    copy=str(pdf.relative_to(project)) if copy_kind=='relative' else str(pdf)
    source=put(project/'current-density-source.json',
               {'copy':copy})
    cwd=tmp_path_factory.mktemp('unrelated-cwd')
    put(cwd/pdf.name,original if damage else 'unrelated working-directory PDF')
    if damage=='missing':
        pdf.unlink()
    monkeypatch.chdir(cwd)
    converted=type('Converted',(),{'stdout':TABLE})()
    monkeypatch.setattr(em.subprocess,'run',lambda *a,**k:converted)
    monkeypatch.setattr(em,'read_technology',lambda *a,**k:(TECH,{}))
    result=em.run(project,'unit',{
        'limits_source':str(source.relative_to(project)),
        'magic_tech':'source.tech','cases':[case]})
    assert result['status']==('NOT_MEASURED' if damage else 'PASS'),result
    if damage:
        assert result['cases']==[]
        if damage=='missing':
            assert str(pdf) in result['detail']
    else:
        assert result['cases'][0]['graded_segments']==1


def test_a16_real_consumer_runs_native_em_case_without_promoting_missing_mission(
        measured_case, monkeypatch):
    import analog_native_physical as physical
    project,case,_=measured_case
    pdf=put(project/'current-density.pdf','source-owned limit bytes')
    source=put(project/'current-density-source.json',
               {'copy':str(pdf)})
    converted=type('Converted',(),{'stdout':TABLE})()
    monkeypatch.setattr(em.subprocess,'run',lambda *a,**k:converted)
    monkeypatch.setattr(em,'read_technology',lambda *a,**k:(TECH,{}))
    result=physical._reliability(project,'unit','native','','process',{
        'em':{'limits_source':str(source),'magic_tech':'source.tech','cases':[case]},
        '_features':{'requires_thermal':False,'requires_ir':False,'requires_aging':False}})
    assert result['status']=='NOT_MEASURED'
    assert result['metrics']['mission']['status']=='NOT_MEASURED'
    assert result['metrics']['em']['status']=='PASS'
    assert result['metrics']['em']['result']['cases'][0]['status']=='PASS'


@pytest.mark.parametrize('temperature,expected',[
    (105,'PASS'),(125,'NOT_MEASURED'),(None,'NOT_MEASURED')])
def test_a16_mission_pass_cannot_promote_unrated_native_em(
        measured_case, monkeypatch, temperature, expected):
    import analog_native_physical as physical
    import analog_real_corner_sweep as ars
    import _designs_root as dr
    project,case,paths=measured_case
    paths['log'].write_text((f'Doing analysis at TEMP = {temperature}\n'
                             if temperature is not None else 'No native temperature marker\n'))
    pdf=put(project/'current-density.pdf','source-owned limit bytes')
    source=put(project/'current-density-source.json',
               {'copy':str(pdf)})
    converted=type('Converted',(),{'stdout':TABLE})()
    monkeypatch.setattr(em.subprocess,'run',lambda *a,**k:converted)
    monkeypatch.setattr(em,'read_technology',lambda *a,**k:(TECH,{}))
    put(project/'mission.sp','.control\nop\n.endc\n.end\n')
    put(project/'mission-spec.json',{'specs':[{'name':'max_stress','max':1.0}]})
    monkeypatch.setattr(dr,'resolve_host_root',lambda *a:str(project))
    monkeypatch.setattr(ars,'_container_path',lambda c,root,path:str(path))
    monkeypatch.setattr(ars,'_run_ngspice',lambda *a,**k:(
        True,{'max_stress':.8},'native mission PASS',{}))
    result=physical._reliability(project,'unit','native','','process',{
        'deck':'mission.sp','spec':'mission-spec.json',
        'em':{'limits_source':str(source),'magic_tech':'source.tech','cases':[case]},
        '_features':{'requires_thermal':False,'requires_ir':False,'requires_aging':False}})
    assert result['metrics']['mission']['status']=='PASS'
    assert all(result['metrics'][name]['status']=='NOT_APPLICABLE'
               for name in ('thermal','ir','aging'))
    assert result['metrics']['em']['status']==expected
    assert result['metrics']['em']['result']['cases'][0]['status']==expected
    assert result['status']==expected


def test_frozen_executed_driver_is_preferred_to_mutable_source_path(measured_case):
    project,setting,paths=measured_case
    first,views=grade(project,setting)
    assert first['status']=='PASS'


def corrected_alias_case(measured_case):
    project,setting,paths=measured_case
    lines=paths['geometry'].read_text().splitlines();header=json.loads(lines[0]);row=json.loads(lines[1])
    header.update(reader_resistance_offset_ohm=0,zero_resistance='ideal-equivalence')
    row.update(node_a='alias_a',ideal_short=False)
    ideal=dict(row,node_a='a',node_b='alias_a',type='nd',type_long='diffusion',
               resistance_ohm=0,ext_resistance_value=0,ideal_short=True)
    paths['geometry'].write_text('\n'.join(json.dumps(r) for r in (header,row,ideal))+'\n')
    raw=Path(setting['spice']);raw.write_text(raw.read_text().replace('1.0005','1'))
    mapping=json.loads(paths['currents'].read_text());mapping.update(row)
    mapping.update(spice_resistance_ohm=1,current_a=.0001)
    paths['currents'].write_text(json.dumps(mapping)+'\n')
    return project,setting,paths


def test_corrected_ideal_alias_uses_emitted_positive_resistor_and_actual_vector(measured_case):
    project,setting,_=corrected_alias_case(measured_case)
    result,_=grade(project,setting)
    assert result['status']=='PASS' and result['graded_segments']==1
    assert result['ideal_connections']['count']==1
    assert result['ideal_connections']['alias_groups']==[['a','alias_a']]
    assert result['non_interconnect_materials']=={'nd':1}


@pytest.mark.parametrize('damage',['wrong-alias','legacy-header','historical-floor','false-ideal'])
def test_corrected_alias_cannot_relabel_wrong_nodes_or_historical_resistance(measured_case,damage):
    project,setting,paths=corrected_alias_case(measured_case)
    rows=[json.loads(line) for line in paths['geometry'].read_text().splitlines()]
    if damage=='wrong-alias':rows[2]['node_a']='unrelated'
    elif damage=='legacy-header':
        rows[0].pop('reader_resistance_offset_ohm');rows[0].pop('zero_resistance')
    elif damage=='false-ideal':rows[2]['ext_resistance_value']=.001
    else:
        raw=Path(setting['spice']);raw.write_text(raw.read_text().replace('R0 a b 1','R0 a b 1.0005'))
    paths['geometry'].write_text(''.join(json.dumps(row)+'\n' for row in rows))
    with pytest.raises(ValueError):grade(project,setting)


def test_ideal_interconnect_does_not_invent_zero_current(measured_case):
    project,setting,paths=corrected_alias_case(measured_case)
    rows=[json.loads(line) for line in paths['geometry'].read_text().splitlines()]
    rows[2].update(type='m2',type_long='metal2')
    paths['geometry'].write_text(''.join(json.dumps(row)+'\n' for row in rows))
    result,_=grade(project,setting)
    assert result['status']=='NOT_MEASURED'
    assert 'ideal interconnect current is not measured' in result['unmeasured'][0]['detail']


@pytest.mark.parametrize('damage',[None,'wrong-alias','legacy-reader'])
def test_native_magic_zero_material_artifact_binds_only_real_positive_edges(damage):
    data=json.loads((Path(__file__).parent/'fixtures/native_em_ideal_resistors.json').read_text())
    header,rows=data['header'],data['geometry']
    if damage=='wrong-alias':
        next(row for row in rows if row['ideal_short'])['node_a']='unrelated'
    elif damage=='legacy-reader':
        header.pop('reader_resistance_offset_ohm');header.pop('zero_resistance')
    if damage:
        with pytest.raises(ValueError):em.bind_native_resistors(header,rows,data['spice'])
    else:
        bound=em.bind_native_resistors(header,rows,data['spice'])
        assert sorted(r for _,_,r in bound)==[.0625,.5]
        assert all(not row['ideal_short'] for _,row,_ in bound)
        assert sum(row['ideal_short'] for row in rows)==1


@pytest.mark.parametrize('temperature,scope,expected',[
    (105,'source-rated native temperature','PASS'),
    (125,'numeric current comparison only','NOT_MEASURED'),
    (None,'numeric current comparison only','NOT_MEASURED')])
def test_source_rating_is_distinct_from_bound_native_temperature(
        measured_case,temperature,scope,expected):
    project,setting,paths=measured_case
    paths['log'].write_text((f'Doing analysis at TEMP = {temperature} and TNOM = 27\n'
                             if temperature is not None else 'No native temperature marker\n'))
    rec=em._read(paths['receipt'])
    if temperature is not None:
        rec['source_binding']={'conditions':{'temperature_c':temperature}}
    put(paths['receipt'],rec)
    aliases,known=em.material_map(TECH)
    result,_=em.grade_case(project,setting,em.parse_process_limits(TABLE),aliases,known,
                           block='unit',rating_context=em.process_rating_context(TABLE))
    assert result['status']==expected
    assert result['graded_segments']==1 and result['violations']==[]
    context=result['rating_context']
    assert context['source_rating']['duration_years']==11 and context['source_rating']['temperature_c']==105
    assert context['native_temperature_c']==temperature and context['comparison_scope']==scope
    assert 'no temperature/lifetime extrapolation' in context['lifetime_scope']


def test_rating_uses_native_temperature_and_refuses_source_condition_misbinding():
    with pytest.raises(ValueError,match='native temperature differs'):
        em.native_rating_context('Doing analysis at TEMP = 125',em.process_rating_context(TABLE),
                                 {'conditions':{'temperature_c':105}})
    result=em.native_rating_context('',em.process_rating_context(TABLE),{})
    assert result['native_temperature_c'] is None and result['comparison_scope']=='numeric current comparison only'


def transient_case(measured_case,scale):
    import numpy as np
    project,setting,paths=measured_case;work=paths['receipt'].parent
    analysis={'kind':'TRAN','step_s':.001,'stop_s':2,'start_s':0,'temperature_c':105,'window_s':[0,2]}
    raw=work/'tran.raw'
    matrix=np.array([[0,-scale,0],[.1,-.8*scale,0],[1,scale,0],[2,3*scale,0]],dtype='<f8')
    raw.write_bytes(b'Title: native fixture\nPlotname: Transient Analysis\nFlags: real\nNo. Variables: 3\nNo. Points: 4\nVariables:\n0 time time\n1 v(a) voltage\n2 v(b) voltage\nBinary:\n'+matrix.tobytes())
    stats=em.window_statistics(em.NativeRaw(raw),analysis['window_s'],[('a','b',1.0005)])[0]
    w0,w1=analysis['window_s']
    halves=[em.window_statistics(em.NativeRaw(raw),w,[('a','b',1.0005)])[0] for w in ((w0,(w0+w1)/2),((w0+w1)/2,w1))]
    mapping=json.loads(paths['currents'].read_text());mapping.pop('current_a');mapping.pop('voltage_v')
    mapping['current_statistics_a']=stats;mapping['current_statistics_halves_a']=halves
    paths['currents'].write_text(json.dumps(mapping)+'\n')
    settings=put(work/'settings.json',{'analysis':analysis})
    deck=work/'op.sp';deck.write_text('xdut a b unit\n.tran .001 2 0\n.end\n')
    bench=put(work/'bench.sp','* the bench declares its own stop\nxdut a b unit\n.tran .001 2\n.end\n')
    setting['testbench']=str(bench)
    rec=em._read(paths['receipt']);rec.update(analysis=analysis,deck=str(deck))
    rec['source_binding']={'source_testbench':str(bench)};rec['inputs_before'].append(str(bench))
    rec['inputs_before'].append(str(settings))
    rec['outputs'].remove(str(paths['capture']));rec['outputs'].append(str(raw))
    put(paths['receipt'],rec)
    return project,setting,paths,stats


@pytest.mark.parametrize('scale,expected',[(.0001,'PASS'),(.0003,'NOT_MEASURED'),(.001,'NOT_MEASURED')])
def test_native_transient_current_uses_integrals_and_peak_excess_is_not_lifetime_fail(measured_case,scale,expected):
    project,setting,_,statistics=transient_case(measured_case,scale)
    result,_=grade(project,setting)
    assert result['status']==expected and result['measurement_status']=='PASS'
    assert statistics['avg']==pytest.approx(scale/1.0005)
    assert result['pg_voltage_ranges']['a']['min_v']==-scale
    assert result['pg_voltage_ranges']['a']['max_v']==3*scale
    assert result['feed_voltages']=={'a':3*scale,'b':0.}
    assert result['analysis']['window_s']==[0,2]
    if expected=='NOT_MEASURED':
        # peak 0.9 mA above the 0.6 mA rule, window average 0.3 mA within it
        assert result['violations']==[]
        row=result['unmeasured'][0]
        assert row['numeric_peak_comparison']=='ABOVE_DC_TABLE'
        assert row['current_statistics_a']==statistics and len(row['current_statistics_halves_a'])==2
        assert row['peak_ratio']>1
        if scale==.001:
            # the whole-window average 1 mA is above 0.6 mA but the first half
            # (the ramp up from negative) is not: one half only stays NOT_MEASURED
            assert row['average_comparison']['status']=='FAIL'
            assert row['half_average_comparisons'][0]['status']=='PASS'


@pytest.mark.parametrize('damage',['statistics','settings','deck','native-failure'])
def test_transient_stats_and_executed_analysis_are_current_and_native_fail_stays_fail(measured_case,damage):
    project,setting,paths,_=transient_case(measured_case,.0001)
    rec=em._read(paths['receipt'])
    if damage=='statistics':
        row=json.loads(paths['currents'].read_text());row['current_statistics_a']['peak_abs']=0
        paths['currents'].write_text(json.dumps(row)+'\n')
    elif damage=='settings':rec['analysis']['window_s']=[.1,2]
    elif damage=='deck':
        deck=Path(rec['deck']);deck.write_text(deck.read_text().replace('.tran .001 2 0','.tran .002 2 0'))
    else:
        paths['log'].write_text(';;RESIDUAL_FAIL actual native refusal\n')
    put(paths['receipt'],rec)
    if damage=='native-failure':assert grade(project,setting)[0]['status']=='FAIL'
    else:
        with pytest.raises(ValueError):grade(project,setting)


@pytest.mark.parametrize('wrong_gds',[False])
def test_partition_consumer_uses_same_layout_native_drc(measured_case,wrong_gds):
    project,setting,paths=measured_case
    rows=paths['geometry'].read_text().splitlines();row=json.loads(rows[1]);row['width_grid']=20
    row['width_um']=20*json.loads(rows[0])['scale_um']
    paths['geometry'].write_text(rows[0]+'\n'+json.dumps(row)+'\n')
    mapping=json.loads(paths['currents'].read_text());mapping.update(row)
    paths['currents'].write_text(json.dumps(mapping)+'\n')
    pv=put(project/'pv.json',{'status':'NOT_MEASURED' if wrong_gds else 'PASS','metrics':{'drc':{'executed':True,'verdict':'PASS','returncode':0,
        'native':{'block':'unit',
                  'engines':{'native':{'judge':'PASS','metric':{'status':'MEASURED','value':0}}}}}}})
    setting['pv_receipt']=str(pv)
    result,views=grade(project,setting)
    assert result['status']==('NOT_MEASURED' if wrong_gds else 'PASS')
    assert result['native_drc_bound_partitions']==(0 if wrong_gds else 1)
    assert str(pv) in views


# 'source' and 'gds' (an input edited after the capture) were the hash/staleness
# gate the owner retired on 2026-11-06 (b25d104ebb); the native data itself is
# still bound: a changed capture, width or vector cannot pass.
@pytest.mark.parametrize('damage',['capture','width','vector'])
def test_changed_or_misbound_native_data_cannot_pass(measured_case,damage):
    project,setting,paths=measured_case
    if damage=='capture':
        paths[damage].write_text(paths[damage].read_text()+'\nchanged')
    elif damage=='width':
        rows=paths['geometry'].read_text().splitlines();row=json.loads(rows[1]);row['width_grid']*=2
        paths['geometry'].write_text(rows[0]+'\n'+json.dumps(row)+'\n')
    else:
        row=json.loads(paths['currents'].read_text());row.update(voltage_vectors=['b','b'],voltage_v=[0,0],current_a=0)
        paths['currents'].write_text(json.dumps(row)+'\n')
    with pytest.raises(ValueError):grade(project,setting)


@pytest.mark.parametrize('damage',[
    'missing', 'empty', 'truncated', 'invalid-utf8', 'nan', 'duplicate',
    'stale-current', 'other-resistor', 'other-vector',
])
@pytest.mark.parametrize('over_limit', [False, True])
@pytest.mark.parametrize('damage_first', [False, True])
def test_wire_mapping_damage_does_not_hide_an_independent_failure(
        measured_case, monkeypatch, damage, over_limit, damage_first):
    project,case,paths=measured_case
    voltage=.001 if over_limit else .0001
    paths['capture'].write_text(paths['capture'].read_text().replace('0.0001',str(voltage)))
    record=json.loads(paths['currents'].read_text())
    record.update(voltage_v=[voltage,0],current_a=voltage/1.0005)
    valid=(json.dumps(record)+'\n').encode()
    mutations={
        'truncated': valid[:len(valid)//2]+b'\n',
        'invalid-utf8': b'\xff\n',
        'nan': (json.dumps(dict(record,current_a=float('nan')))+'\n').encode(),
        'duplicate': valid,
        'stale-current': (json.dumps(dict(record,current_a=.0002/1.0005))+'\n').encode(),
        'other-resistor': (json.dumps(dict(record,spice_resistor='Rother'))+'\n').encode(),
        'other-vector': (json.dumps(dict(record,voltage_vectors=['other','b']))+'\n').encode(),
    }
    if damage=='missing':
        paths['currents'].unlink()
    elif damage=='empty':
        paths['currents'].write_bytes(b'')
    else:
        damaged=mutations[damage]
        paths['currents'].write_bytes(damaged+valid if damage_first else valid+damaged)
    pdf=put(project/'current-density.pdf','source-owned limit bytes')
    source=put(project/'current-density-source.json',{'copy':str(pdf)})
    converted=type('Converted',(),{'stdout':TABLE})()
    monkeypatch.setattr(em.subprocess,'run',lambda *a,**k:converted)
    monkeypatch.setattr(em,'read_technology',lambda *a,**k:(TECH,{}))
    result=em.run(project,'unit',{'limits_source':str(source),
                                  'magic_tech':'source.tech','cases':[case]})
    expected='FAIL' if over_limit and damage not in {'missing','empty'} else 'NOT_MEASURED'
    assert result['status']==expected,result
    if expected=='FAIL':
        graded=result['cases'][0]
        assert graded['measurement_status']=='NOT_MEASURED'
        assert [r['resistor'] for r in graded['violations']]==['R0']


def test_native_residual_failure_keeps_fail_precedence(measured_case):
    project,setting,paths=measured_case
    paths['log'].write_text(';;RESIDUAL_FAIL native equations invalid\n')
    paths['source'].write_text('changed source')
    result,_=grade(project,setting)
    assert result['status']=='FAIL'


def compressed_case(measured_case,kind='OP'):
    if kind=='TRAN':
        project,setting,paths,_=transient_case(measured_case,.0001)
        plain=paths['receipt'].parent/'tran.raw'
    else:
        import numpy as np
        project,setting,paths=measured_case;plain=paths['capture']
        plain.write_bytes(b'Title: native fixture\nPlotname: Operating Point\nFlags: real\nNo. Variables: 2\n'
                          b'No. Points: 1\nVariables:\n0 v(a) voltage\n1 v(b) voltage\nBinary:\n'
                          +np.array([.0001,0],dtype='<f8').tobytes())
    before,_=grade(project,setting);original=plain.read_bytes();stored=plain.with_name(plain.name+'.gz')
    stored.write_bytes(gzip.compress(original,mtime=0))
    rec=em._read(paths['receipt'])
    rec['native_raw']={'executed_path':str(plain),'stored_path':str(stored),'encoding':'gzip'}
    rec['outputs'].remove(str(plain));rec['outputs'].append(str(stored))
    plain.unlink();put(paths['receipt'],rec)
    return project,setting,paths,stored,before


@pytest.mark.parametrize('kind',['OP','TRAN'])
def test_actual_em_consumer_plain_and_gzip_have_identical_electrical_results(measured_case,kind):
    project,setting,_,stored,before=compressed_case(measured_case,kind)
    result,views=grade(project,setting)
    assert result==before and result['status']=='PASS'


@pytest.mark.parametrize('damage',['compressed_changed','metadata_absent','wrong_kind',
                                  'ambiguous_plain','relabelled_stored_path','truncated_gzip'])
def test_real_gzip_consumer_refuses_changed_missing_or_relabelled_native_capture(measured_case,damage):
    project,setting,paths,stored,_=compressed_case(measured_case)
    rec=em._read(paths['receipt'])
    if damage=='compressed_changed':stored.write_bytes(stored.read_bytes()+b'changed')
    elif damage=='metadata_absent':rec.pop('native_raw')
    elif damage=='wrong_kind':rec['native_raw']['executed_path']=str(stored.parent/'tran.raw')
    elif damage=='ambiguous_plain':
        plain=stored.with_suffix('');plain.write_bytes(gzip.decompress(stored.read_bytes()))
        rec['outputs'].append(str(plain))
    elif damage=='relabelled_stored_path':
        other=stored.parent/'copied.raw.gz';other.write_bytes(stored.read_bytes())
        rec['native_raw']['stored_path']=str(other);rec['outputs'].append(str(other))
    else:
        stored.write_bytes(stored.read_bytes()[:-5])
    put(paths['receipt'],rec)
    with pytest.raises((ValueError,OSError)):grade(project,setting)


def test_actual_native_failure_remains_fail_even_if_compressed_capture_is_missing(measured_case):
    project,setting,paths,stored,_=compressed_case(measured_case)
    stored.unlink();paths['log'].write_text(';;RESIDUAL_FAIL retained native electrical failure\n')
    assert grade(project,setting)[0]['status']=='FAIL'


@pytest.mark.parametrize('residual,expected',[(False,'NOT_MEASURED'),(True,'FAIL')])
def test_execution_bound_is_incomplete_unless_native_equations_already_failed(measured_case,residual,expected):
    project,setting,paths=measured_case
    if residual:paths['log'].write_text(';;RESIDUAL_FAIL native equations invalid\n')
    rec=em._read(paths['receipt']);rec.update(returncode=124,status='FAIL')
    put(paths['receipt'],rec)
    paths['capture'].unlink()
    result,_=grade(project,setting)
    assert result['status']==expected


@pytest.mark.parametrize('em_status,expected',[('PASS','NOT_MEASURED'),('FAIL','FAIL')])
def test_a16_integrates_native_em_without_promoting_missing_mission(tmp_path,monkeypatch,em_status,expected):
    import analog_native_physical as physical
    monkeypatch.setattr(em,'run',lambda *a,**k:{'status':em_status,'outputs':[],'native_inputs':{},'cases':[]})
    result=physical._reliability(tmp_path,'unit','native','','process',{'em':{'cases':[{'receipt':'native'}]},
        '_features':{'requires_thermal':False,'requires_ir':False,'requires_aging':False}})
    assert result['status']==expected
    assert result['metrics']['em']['status']==em_status


@pytest.mark.parametrize('row_status,expected',[('PASS','PASS'),('FAIL','NOT_MEASURED'),(None,'NOT_MEASURED')])
def test_partition_bound_follows_the_block_pv_row_result(measured_case,row_status,expected):
    """The A6 row owns "DRC clean": its per-block result qualifies the bound, read not re-judged.
    Magic's 5 MIM.c that A6 deferred to the authoritative deck do not matter here."""
    project,setting,paths=measured_case
    rows=paths['geometry'].read_text().splitlines();row=json.loads(rows[1]);row['width_grid']=20
    row['width_um']=20*json.loads(rows[0])['scale_um']
    paths['geometry'].write_text(rows[0]+'\n'+json.dumps(row)+'\n')
    mapping=json.loads(paths['currents'].read_text());mapping.update(row)
    paths['currents'].write_text(json.dumps(mapping)+'\n')
    engines={'KLayout.DRC':{'judge':'PASS','metric':{'status':'MEASURED','value':0}},
             'Magic.DRC':{'judge':'PASS','metric':{'status':'MEASURED','value':5}}}
    native={'block':'unit','engines':engines,'authoritative_runsets':['sg13g2_maximal'],
            'union':{'rule':'KLayout is authoritative','deferred_by_capability_control':{'MIM.c':5}}}
    steps=[{'name':'A12.unit','status':row_status}] if row_status else []
    step=put(project/'steps/analog_block_physical_verification/result.json',{
        'name':'analog_block_physical_verification','status':row_status or 'NOT_MEASURED','native_steps':steps,
        'native_metrics':{'unit':{'drc':{'executed':True,'verdict':'PASS','returncode':0,'native':native}}}})
    setting['pv_receipt']=str(step)
    result,_=grade(project,setting)
    assert result['status']==expected
    assert result['native_drc_bound_partitions']==(1 if expected=='PASS' else 0)
    q=result['drc_qualification']
    assert q['qualified'] is (row_status=='PASS') and q['row']=='analog_block_physical_verification'
    assert q['deferred_by_authority']=={'MIM.c':5} and q['authoritative_runsets']==['sg13g2_maximal']


def test_a_pv_record_outside_the_project_does_not_qualify_the_bound(measured_case,tmp_path_factory):
    """Review r5 M1: a physical-verification PASS of another project (an absolute
    path) must not qualify this project's narrow-tile bound."""
    project,setting,paths=measured_case
    rows=paths['geometry'].read_text().splitlines();row=json.loads(rows[1]);row['width_grid']=20
    row['width_um']=20*json.loads(rows[0])['scale_um']
    paths['geometry'].write_text(rows[0]+'\n'+json.dumps(row)+'\n')
    mapping=json.loads(paths['currents'].read_text());mapping.update(row)
    paths['currents'].write_text(json.dumps(mapping)+'\n')
    native={'block':'unit','engines':{'KLayout.DRC':{'judge':'PASS','metric':{'status':'MEASURED','value':0}}}}
    doc={'name':'analog_block_physical_verification','status':'PASS','native_steps':[{'name':'A12.unit','status':'PASS'}],
         'native_metrics':{'unit':{'drc':{'executed':True,'verdict':'PASS','returncode':0,'native':native}}}}
    setting['pv_receipt']=str(put(tmp_path_factory.mktemp('another_project')/'result.json',doc))
    result,_=grade(project,setting)
    assert result['native_drc_bound_partitions']==0 and result['status']=='NOT_MEASURED'
    assert result['drc_qualification']['qualified'] is False and 'outside' in result['drc_qualification']['detail']
    setting['pv_receipt']=str(put(project/'steps/analog_block_physical_verification/result.json',doc))
    assert grade(project,setting)[0]['native_drc_bound_partitions']==1  # the same record inside the project
def bitstream_case(measured_case,unit,bits,startup=None,covered=True):
    """A non-repeating bitstream current: period k carries unit*bit_k for its
    first half (or a start-up level) and unit/10 for its second half."""
    import numpy as np
    project,setting,paths=measured_case;work=paths['receipt'].parent
    n=len(bits);analysis={'kind':'TRAN','step_s':.001,'stop_s':float(n),'start_s':0,'temperature_c':105,
                          'window_s':[0,float(n)]}
    rows=[]
    for k,bit in enumerate(bits):
        level=startup[k] if startup and k<len(startup) else unit*bit
        rows+=[[k,level*1.0005,0],[k+.5,level*1.0005,0],[k+.5+1e-6,unit*.1*1.0005,0],[k+1-1e-6,unit*.1*1.0005,0]]
    rows.append([n,unit*.1*1.0005,0])
    raw=work/'tran.raw';matrix=np.array(rows,dtype='<f8')
    raw.write_bytes(('Title: f\nPlotname: Transient Analysis\nFlags: real\nNo. Variables: 3\nNo. Points: %d\n'
                     'Variables:\n0 time time\n1 v(a) voltage\n2 v(b) voltage\nBinary:\n'%len(rows)).encode()+matrix.tobytes())
    native=em.NativeRaw(raw);expr=[('a','b',1.0005)]
    stats=em.window_statistics(native,analysis['window_s'],expr)[0]
    halves=[em.window_statistics(native,w,expr)[0] for w in ((0,n/2),(n/2,n))]
    mapping=json.loads(paths['currents'].read_text());mapping.pop('current_a');mapping.pop('voltage_v')
    mapping.update(current_statistics_a=stats,current_statistics_halves_a=halves)
    paths['currents'].write_text(json.dumps(mapping)+'\n')
    put(work/'settings.json',{'analysis':analysis})
    deck=work/'op.sp';deck.write_text(f'xdut a b unit\n.tran .001 {float(n)!r} 0\n.end\n')
    # covered=False: a caller budget that stops before the bench's own stop
    bench_stop=float(n) if covered else float(2*n)
    bench=put(work/'bench.sp',f'xdut a b unit\n.tran .001 {bench_stop!r}\n.end\n')
    setting['testbench']=str(bench)
    rec=em._read(paths['receipt']);rec.update(analysis=analysis,deck=str(deck))
    rec['inputs_before'].append(str(work/'settings.json'))
    rec['source_binding']={'source_testbench':str(bench)};rec['inputs_before'].append(str(bench))
    rec['outputs'].remove(str(paths['capture']));rec['outputs'].append(str(raw))
    put(paths['receipt'],rec)
    return project,setting


BITS=[1,0,1,1,0,1,0,0,1,1,1,0,1,0,1,1]  # density 10/16, no period repeats


@pytest.mark.parametrize('unit,startup,expected',[
    (.0005,None,'PASS'),              # every peak 0.5 mA <= 0.6 mA
    (.003,None,'FAIL'),               # average ~1.1 mA > 0.6 mA on the window and on each half
    (.001,None,'NOT_MEASURED'),       # peak 1 mA over, average ~0.36 mA within
    (.0005,[.004]*6,'NOT_MEASURED'),  # start-up 4 mA: average over on the first half only
])
def test_non_repeating_bitstream_current_by_the_half_rule(measured_case,unit,startup,expected):
    project,setting=bitstream_case(measured_case,unit,BITS,startup)
    result,_=grade(project,setting)
    assert result['status']==expected,result
    row=result['interconnect_results'][0]
    if expected=='FAIL':
        assert all(c['status']=='FAIL' for c in [row['average_comparison'],*row['half_average_comparisons']])
    if startup:
        assert [c['status'] for c in row['half_average_comparisons']]==['FAIL','PASS']




@pytest.mark.parametrize('mutation', ['truncated','duplicate','stale-half','foreign-resistor'])
@pytest.mark.parametrize('damage_first', [False,True])
@pytest.mark.parametrize('amplitude,expected',[(.0005,'NOT_MEASURED'),(.003,'FAIL')])
def test_mapping_damage_keeps_sustained_transient_wire_failure(
        measured_case, monkeypatch, mutation, damage_first, amplitude, expected):
    project,setting=bitstream_case(measured_case,amplitude,BITS)
    source=Path(setting['receipt']).parent/'currents.jsonl'
    valid=source.read_bytes()
    changed=json.loads(valid)
    if mutation=='truncated':
        damaged=valid[:len(valid)//2]+b'\n'
    else:
        if mutation=='stale-half':
            changed['current_statistics_halves_a'][0]['avg']=0
        elif mutation=='foreign-resistor':
            changed['spice_resistor']='Rother'
        damaged=(json.dumps(changed)+'\n').encode()
    source.write_bytes(damaged+valid if damage_first else valid+damaged)
    pdf=put(project/'current-density.pdf','source-owned limit bytes')
    limits=put(project/'current-density-source.json',{'copy':str(pdf)})
    converted=type('Converted',(),{'stdout':TABLE})()
    monkeypatch.setattr(em.subprocess,'run',lambda *a,**k:converted)
    monkeypatch.setattr(em,'read_technology',lambda *a,**k:(TECH,{}))
    result=em.run(project,'unit',{'limits_source':str(limits),'magic_tech':'source.tech','cases':[setting]})
    case=result['cases'][0]
    assert result['status']==expected,result
    if expected=='FAIL':
        assert case['measurement_status']=='NOT_MEASURED'
        assert [row['resistor'] for row in case['violations']]==['R0']
        row=case['violations'][0]
        assert all(c['status']=='FAIL' for c in [row['average_comparison'],*row['half_average_comparisons']])


@pytest.mark.parametrize('unit,expected',[(.0005,'NOT_MEASURED'),(.003,'FAIL')])
def test_a_window_short_of_one_common_period_cannot_pass_but_its_fail_stands(measured_case,unit,expected):
    project,setting=bitstream_case(measured_case,unit,BITS,covered=False)
    result,_=grade(project,setting)
    assert result['status']==expected and result['workload_covered'] is False
    assert 'workload length not declared' in result['workload_rule']['not_covered_because'][-1]
    assert result['numeric_status']==('PASS' if expected=='NOT_MEASURED' else 'FAIL')


# --- reviewer rev-adc-em adversarial probes ---

def test_rev_tampered_half_statistics_fail(measured_case):
    project,setting,paths,_=transient_case(measured_case,.0001)
    row=json.loads(paths['currents'].read_text());row['current_statistics_halves_a'][1]['avg']=0
    paths['currents'].write_text(json.dumps(row)+'\n')
    with pytest.raises(ValueError):grade(project,setting)


def test_rev_grader_recomputes_window_and_coverage_from_executed_deck(measured_case):
    """A producer that shrinks window_s (receipt + settings consistently) and
    claims coverage must not be believed: the grader has the executed deck."""
    project,setting,paths,_=transient_case(measured_case,.0003)
    assert grade(project,setting)[0]['status']=='NOT_MEASURED'  # honest window: peak .9 mA > .6 mA
    rec=em._read(paths['receipt'])
    for target in (rec['analysis'],):
        target['window_s']=[0,.05]
        target['workload_rule']={'covers_every_periodic_source':True}
    # .05 s of a 2 s declared stop: the executed deck still says .tran .001 2 0
    put(paths['receipt'],rec)
    settings=[p for p in rec['inputs_before'] if Path(p).name=='settings.json'][0]
    put(Path(settings),{'analysis':rec['analysis']})
    row=json.loads(paths['currents'].read_text())
    raw=em.NativeRaw(Path([p for p in rec['outputs'] if p.endswith('tran.raw')][0]))
    row['current_statistics_a']=em.window_statistics(raw,[0,.05],[('a','b',1.0005)])[0]
    row['current_statistics_halves_a']=[em.window_statistics(raw,w,[('a','b',1.0005)])[0] for w in ((0,.025),(.025,.05))]
    paths['currents'].write_text(json.dumps(row)+'\n')
    result,_=grade(project,setting)
    assert result['status']!='PASS',result


# --- reviewer rev-adc-em r2 probes (expected to FAIL on 4a452871ce) ---

def _clocked_short_of_bench(measured_case):
    """Executed run of 2 s (two 1 s clock periods) on a bench that declares 100 s."""
    project,setting,paths,_=transient_case(measured_case,.0001)
    rec=em._read(paths['receipt'])
    Path(rec['deck']).write_text('vclk c 0 pulse(0 1 0 1n 1n .4 1)\nxdut a b unit\n.tran .001 2 0\n.end\n')
    long_bench=put(Path(rec['deck']).parent/'bench_long.sp',
                   '* own bench\nvclk c 0 pulse(0 1 0 1n 1n .4 1)\nxdut a b unit\n.tran .001 100\n.end\n')
    setting['testbench']=str(long_bench)
    rec.setdefault('source_binding',{})['source_testbench']=str(long_bench);put(paths['receipt'],rec)
    assert grade(project,setting)[0]['status']=='NOT_MEASURED'  # honest: short of the bench, no declared conversion
    return project,setting,paths


def test_rev2_declared_workload_source_must_exist_and_state_the_count(measured_case):
    project,setting,_=_clocked_short_of_bench(measured_case)
    setting['workload']={'periods':2,'source':'no/such/document.md:1'}
    assert grade(project,setting)[0]['status']!='PASS'


def test_rev2_case_bench_must_be_the_bench_the_producer_ran(measured_case):
    project,setting,paths=_clocked_short_of_bench(measured_case)
    rec=em._read(paths['receipt'])
    setting['testbench']=str(put(Path(rec['deck']).parent/'bench_short.sp',
                                 '* substituted\nxdut a b unit\n.tran .001 2\n.end\n'))
    assert grade(project,setting)[0]['status']!='PASS'


DEVICES='''2.7   Rsil
Max. Current Density          is limited by contacts, please refer chapter 2.9
2.8   Rppd
Max. Current Density         IMRPPD       mA/μm                     1.2            11 years @105°C
2.9   Rhigh
Max. Current Density         IMRHIGH        mA/μm                        0.6            11 years @105°C
'''


def test_pdk_rated_resistor_bodies_keep_a_case_from_passing(measured_case):
    project,setting,paths=measured_case
    ratings=em.parse_device_ratings(DEVICES)
    assert ratings['rppd']['value']=='1.2' and ratings['rhigh']['symbol']=='IMRHIGH'
    assert ratings['rsil']=={'limited_by':'contacts','source_row':ratings['rsil']['source_row']}
    aliases,known=em.material_map(TECH)
    def grade_with_bodies():
        return em.grade_case(project,setting,em.parse_process_limits(TABLE),aliases,known,block='unit',
                             rating_context=em.process_rating_context(TABLE),device_ratings=ratings)[0]
    assert grade_with_bodies()['status']=='PASS'  # no rated body in this extraction
    raw=Path(setting['spice']);raw.write_text(raw.read_text().replace(
        '.ends unit__em','Xr1 a b b rppd w=0.5u l=2u\n.ends unit__em'))
    result=grade_with_bodies()
    # its terminals are ports of the extracted block: outside current is not in the capture
    assert result['status']=='NOT_MEASURED' and result['numeric_status']=='NOT_MEASURED'
    assert result['resistor_bodies']['rppd']['count']==1 and 'IMRPPD 1.2' in result['detail']
    assert 'port' in result['resistor_body_results'][0]['detail']


SEGMENTS={'r1':(['p','n1'],2e-4),'r2':(['n2','q'],2e-4),'r3':(['n1','n9'],0.)}


@pytest.mark.parametrize('line,status,why',[
    ('Xb n1 n2 vss rppd w=0.5u l=10u','PASS',None),        # 0.2 mA <= 1.2 mA/um x 0.5 um
    ('Xb n1 n2 vss rppd w=0.1u l=10u','FAIL',None),        # 0.2 mA > 0.12 mA
    ('Xb n1 n2 vss rppd w=0.5u l=10u m=2','PASS',None),
    ('Xb n1 n2 vss rhigh w=0.5u l=10u\nXm n2 g s b nmos','NOT_MEASURED','also joins Xm'),
    ('Xb n1 n2 vss rppd w=0.5u l=10u\nC1 n1 0 1f','PASS',None),  # an OP capacitor carries no current
])
def test_body_current_is_the_wire_current_at_its_terminal(line,status,why):
    spice='.subckt blk p q vss\n'+line+'\n.ends blk\n'
    got=em.resistor_body_currents(spice,em.parse_device_ratings(DEVICES),SEGMENTS,[],transient=False)
    assert got[0]['status']==status,got
    if why:assert why in got[0]['detail']
    else:
        assert got[0]['terminal_currents_mA']==pytest.approx([0.2,0.2]) and got[0]['self_test_difference_mA']==0
        assert got[0]['limit_mA']==pytest.approx((0.6 if 'w=0.5u' in line else 0.12)*(2 if 'm=2' in line else 1))


def test_transient_body_current_is_not_measured_while_capacitors_are_unseen():
    spice='.subckt blk p q vss\nXb n1 n2 vss rppd w=0.5u l=10u\n.ends blk\n'
    got=em.resistor_body_currents(spice,em.parse_device_ratings(DEVICES),SEGMENTS,[],transient=True)
    assert got[0]['status']=='NOT_MEASURED' and 'transient' in got[0]['detail']


# --- rated resistor bodies graded from the body current the simulator saves ---

def body_library(root):
    """IHP-shaped model tree: a corner file whose sections include the device
    library; rppd's body is its one r3_cmc element NR1."""
    put(root/'models/cornerRES.lib','.lib res_typ\n.include resistors_mod.lib\n.endl\n'
                                     '.lib res_other\n.include other.lib\n.endl\n')
    put(root/'models/resistors_mod.lib',
        '.subckt rppd 1 2 bn\n.param w=0.5e-6 l=0.5e-6 m=1\n'
        'NR1 1 bn 2 dt rmod_rppd L=l\n+W=w m=m\n.model rmod_rppd r3_cmc\n+rsh=260\n.ends rppd\n'
        '.subckt twobody 1 2 bn\nNA 1 bn 3 dt rmod_a\nNB 3 bn 2 dt rmod_a\n.model rmod_a r3_cmc\n.ends twobody\n'
        '.subckt rplain 1 2\nR1 1 2 100\n.ends rplain\n')
    put(root/'models/other.lib','.subckt rppd 1 2 bn\nNX 1 bn 2 dt rmod_x\n.model rmod_x r3_cmc\n.ends rppd\n')
    return root/'models/cornerRES.lib'


def test_library_body_element_follows_the_decks_lib_section(tmp_path):
    lib=body_library(tmp_path)
    post=put(tmp_path/'native/post.sp','.lib ../models/cornerRES.lib res_typ\n')
    elements=em.library_body_elements(post)
    # The unselected rppd (NX) is ignored. The two-body model has no unique save vector.
    assert elements=={'rppd':('nr1','r3_cmc','ibody'),'twobody':None}
    vectors=em.saved_body_vectors('.subckt blk a b\nX5 a b vss rppd w=0.5u l=2u\nXt a b vss twobody\n.ends blk\n',
                                  'xdut.xrcx.xnative.',elements)
    # the native name probe adcem-bodysave-probe2-cla read from ngspice's OP and TRAN raw
    assert vectors=={'x5':('.save @n.xdut.xrcx.xnative.x5.nr1[ibody]','i(@n.xdut.xrcx.xnative.x5.nr1[ibody])')}


@pytest.mark.parametrize('saved,status',[(2e-4,'PASS'),(-7e-4,'FAIL'),(None,'NOT_MEASURED')])
def test_a_saved_body_current_is_graded_against_the_pdk_rating(measured_case,saved,status):
    project,setting,paths=measured_case
    lib=body_library(project)
    work=paths['receipt'].parent;post=work/'post.sp'
    post.write_text(f'.lib {lib} res_typ\n'+post.read_text())
    raw=Path(setting['spice']);raw.write_text(raw.read_text().replace(
        '.ends unit__em','Xr1 a b b rppd w=0.5u l=2u\n.ends unit__em'))
    if saved is not None:
        paths['capture'].write_text('Title: native fixture\nPlotname: Operating Point\nFlags: real\nNo. Variables: 3\n'
                                    'No. Points: 1\nVariables:\n0 v(a) voltage\n1 v(b) voltage\n'
                                    '2 i(@n.xdut.xrcx.xnative.xr1.nr1[ibody]) current\n'
                                    f'Values:\n0 0.0001\n0\n{saved!r}\n')
    aliases,known=em.material_map(TECH)
    result=em.grade_case(project,setting,em.parse_process_limits(TABLE),aliases,known,block='unit',
                         rating_context=em.process_rating_context(TABLE),
                         device_ratings=em.parse_device_ratings(DEVICES))[0]
    body=result['resistor_body_results'][0]
    assert result['status']==status and body['status']==status,result
    if saved is not None:
        assert body['current_source']=='simulator-saved body current'
        assert body['current_mA']==pytest.approx(abs(saved)*1000) and body['limit_mA']==pytest.approx(0.6)
    else:
        assert 'port' in body['detail']  # not saved: the KCL path, whose terminals are block ports


def stats(avg,peak):
    return {'avg':avg,'peak_abs':peak,'min':-peak,'max':peak,'rms':abs(avg),'abs_avg':abs(avg)}


@pytest.mark.parametrize('whole,halves,status',[
    (stats(3e-4,5e-4),[stats(3e-4,5e-4)]*2,'PASS'),            # every peak within 0.6 mA
    (stats(7e-4,9e-4),[stats(7e-4,9e-4)]*2,'FAIL'),            # average over on the window and both halves
    (stats(4e-4,9e-4),[stats(4e-4,9e-4)]*2,'NOT_MEASURED'),    # peak over, average within
    (stats(7e-4,9e-4),[stats(9e-4,9e-4),stats(5e-4,9e-4)],'NOT_MEASURED'),  # one half within
])
def test_a_saved_transient_body_current_follows_the_half_rule(whole,halves,status):
    spice='.subckt blk p q vss\nXb n1 n2 vss rppd w=0.5u l=10u\n.ends blk\n'
    got=em.resistor_body_currents(spice,em.parse_device_ratings(DEVICES),{},[],transient=True,
                                  saved={'xb':(whole,*halves)})
    assert got[0]['status']==status,got
    assert got[0]['limit_mA']==pytest.approx(0.6) and got[0]['peak_mA']==pytest.approx(whole['peak_abs']*1000)
