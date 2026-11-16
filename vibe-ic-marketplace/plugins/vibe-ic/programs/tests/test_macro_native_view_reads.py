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
def test_macro_pin_and_obstruction_geometry_resolve_in_selected_pdk(tmp_path):
    lef=LEF.replace('  DIRECTION INPUT ;', '  DIRECTION INPUT ;\n  PORT\n   LAYER met3 ;\n   RECT 1 1 2 2 ;\n  END')
    lef=lef.replace('END plain', ' OBS\n  LAYER met3 ;\n  RECT 3 3 4 4 ;\n END\nEND plain')
    package(tmp_path,lef)
    result,status=invoke(tmp_path)
    assert status=='PASS',result
    log='\n'.join(Path(p).read_text() for p in result['reports'] if str(p).endswith('.log'))
    assert 'ODB-0176' not in log,log
    assert 'ODB-1219' not in log,log
    assert 'NATIVE_VIEW_MASTERS=1' in log
    assert 'NATIVE_VIEW_CELLS=1' in log
