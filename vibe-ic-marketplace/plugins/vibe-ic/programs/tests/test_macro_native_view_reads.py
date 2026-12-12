"""Native view-reader controls. Synthetic views do not qualify a design or GDS."""
import json
import shutil
from pathlib import Path

import pytest

import flow_engine as engine
import flow_native_adapters as adapters


LEF = '''VERSION 5.8 ;
BUSBITCHARS "[]" ;
DIVIDERCHAR "/" ;
MACRO plain
 CLASS BLOCK ;
 ORIGIN 0 0 ;
 SIZE 10 BY 10 ;
 PIN A
  DIRECTION INPUT ;
 END A
 PIN Y
  DIRECTION OUTPUT ;
 END Y
END plain
END LIBRARY
'''
LIB = 'library(views) { cell(plain) { area : 100; pin(A) { direction : input; } pin(Y) { direction : output; function : "A"; } } }'


def package(project, lef=LEF, lib=LIB):
    docs=project/'phase1/generated_docs'
    docs.mkdir(parents=True)
    (docs/'L19_CONSTRAINTS_PDK.json').write_text(json.dumps({'fields':{'pdk_target':'sky130A'}}))
    (docs/'L9_INTEGRATION_SPEC.json').write_text(json.dumps({'top_module':'plain'}))
    root=project/'input/pdk_local/unit'
    root.mkdir(parents=True)
    (root/'plain.lef').write_text(lef)
    (root/'plain.lib').write_text(lib)
    # Only the existing fileset component reads this placeholder's presence.
    # Native GDS/PV is outside the LEF/Liberty-read control's scope.
    (root/'plain.gds').write_bytes(b'GDS presence fixture, not physical evidence')
    return root


def invoke(project):
    directory=project/'native'
    directory.mkdir()
    commands=adapters.Commands(directory)
    result=adapters.macro_views(project,directory,{},commands,{})
    return result,engine.evaluate(engine.ToolResult(**result),[])


@pytest.mark.skipif(not shutil.which('openroad'),reason='native OpenROAD is unavailable')
@pytest.mark.parametrize('lef,lib,expected',[
    (LEF,LIB,'PASS'),
    ('VERSION not_a_version ;',LIB,'FAIL'),
    (LEF,'library (bad) { cell (plain) { not_liberty !!','FAIL'),
    (LEF,'library (empty) {}','NOT_MEASURED'),
])
def test_native_reader_decides_instead_of_file_presence(tmp_path,lef,lib,expected):
    package(tmp_path,lef,lib)
    result,status=invoke(tmp_path)
    assert status==expected,result


def test_missing_native_reader_does_not_inherit_fileset_pass(tmp_path,monkeypatch):
    package(tmp_path)
    monkeypatch.setattr(adapters.Commands,'run',lambda *a,**k:None)
    _,status=invoke(tmp_path)
    assert status=='NOT_MEASURED'


@pytest.mark.skipif(not shutil.which('openroad'),reason='native OpenROAD is unavailable')
def test_every_supplied_corner_file_is_read(tmp_path):
    root=package(tmp_path)
    (root/'plain_other.lib').write_text('library(broken) {')
    result,status=invoke(tmp_path)
    assert status=='FAIL',result
    assert len([s for s in result['native_steps'] if 'OpenROAD view read' in s['name']])==2


@pytest.mark.skipif(not shutil.which('openroad'),reason='native OpenROAD is unavailable')
def test_native_reader_keeps_tcl_metacharacters_literal(tmp_path):
    project=tmp_path/'literal $value [not_a_command]'
    package(project)
    _,status=invoke(project)
    assert status=='PASS'


@pytest.mark.skipif(not shutil.which('openroad'),reason='native OpenROAD is unavailable')
@pytest.mark.parametrize('wrapped',[False,True])
def test_macro_pin_and_obstruction_geometry_resolve_in_selected_pdk(tmp_path,wrapped):
    lef=LEF.replace('  DIRECTION INPUT ;', '  DIRECTION INPUT ;\n  PORT\n   LAYER met3 ;\n   RECT 1 1 2 2 ;\n  END')
    lef=lef.replace('END plain', ' OBS\n  LAYER met3 ;\n  RECT 3 3 4 4 ;\n END\nEND plain')
    package(tmp_path,lef)
    if wrapped:
        path=tmp_path/'phase1/generated_docs/L9_INTEGRATION_SPEC.json'
        path.write_text(json.dumps({'fields':json.loads(path.read_text())}))
    result,status=invoke(tmp_path)
    assert status=='PASS',result
    log='\n'.join(Path(p).read_text() for p in result['reports'] if str(p).endswith('.log'))
    assert 'ODB-0176' not in log,log
    assert 'ODB-1219' not in log,log
    assert 'NATIVE_VIEW_MASTERS=1' in log
    assert 'NATIVE_VIEW_CELLS=1' in log


@pytest.mark.skipif(not shutil.which('openroad'), reason='native OpenROAD is unavailable')
@pytest.mark.parametrize('lef,lib,expected', [
    (LEF, LIB, 'PASS'),
    (LEF.split('MACRO')[0] + 'END LIBRARY\n', LIB, 'NOT_MEASURED'),
    ('VERSION not_a_version ;', LIB, 'FAIL'),
])
def test_native_reader_counts_macro_lef_masters_separately(tmp_path, lef, lib, expected):
    from flow_macro_views import read_native_views

    package(tmp_path, lef, lib)
    technology = tmp_path / 'technology.lef'
    technology.write_text(LEF.replace('plain', 'technology_cell'))
    directory = tmp_path / 'native'
    directory.mkdir()
    config = {'DEFAULT_CORNER': 'nom_typical', 'TECH_LEFS': {'nom_*': [str(technology)]}}
    result = read_native_views(tmp_path, directory, adapters.Commands(directory),
                               {'ran': True, 'exit_code': 0}, config=config)
    assert engine.evaluate(engine.ToolResult(**result), []) == expected, result


def test_missing_pdk_does_not_read_unresolved_macro_geometry(tmp_path):
    package(tmp_path)
    (tmp_path/'phase1/generated_docs/L19_CONSTRAINTS_PDK.json').unlink()
    result,status=invoke(tmp_path)
    assert status=='NOT_MEASURED',result
    assert not list((tmp_path/'native').glob('view_read_*'))


@pytest.mark.skipif(not shutil.which('openroad'),reason='native OpenROAD is unavailable')
def test_resolved_parent_config_selects_native_tech_corner(tmp_path):
    from flow_macro_views import read_native_views
    from flow109_technology_qualification import execute

    package(tmp_path)
    technology=tmp_path/'technology'
    result=execute(tmp_path,technology)
    assert result['exit_code']==0,result
    config=json.loads((technology/'resolved.json').read_text())
    config['DEFAULT_CORNER']='min_ss_100C_1v60'
    (tmp_path/'phase1/generated_docs/L19_CONSTRAINTS_PDK.json').unlink()
    directory=tmp_path/'native'
    directory.mkdir()
    result=read_native_views(tmp_path,directory,adapters.Commands(directory),
        {'ran':True,'exit_code':0},config=config)
    assert engine.evaluate(engine.ToolResult(**result),[])=='PASS',result
    script=(directory/'view_read_0/read_views.tcl').read_text()
    selected=Path(config['TECH_LEFS']['min_*']).resolve()
    assert script.index(str(selected))<script.index(str(tmp_path/'input/pdk_local/unit/plain.lef'))
    assert str(Path(config['TECH_LEFS']['nom_*']).resolve()) not in script
