import json
import os
import pytest
from pathlib import Path
import subprocess
import sys


@pytest.mark.parametrize('image_only', [False, True])
def test_latchup_cli_reads_recorded_lefs_in_native_context(tmp_path, image_only):
    project = tmp_path / 'project'
    routed = project / 'phase3/stage3/pnr/routed.def'
    routed.parent.mkdir(parents=True)
    lef = project / 'pad.lef'
    lef.write_text('VERSION 5.8 ;\nUNITS DATABASE MICRONS 1000 ; END UNITS\n'
                   'MACRO pad\n CLASS PAD INOUT ;\n SIZE 4 BY 4 ;\nEND pad\nEND LIBRARY\n')
    rows = [f'- p{i} pad + PLACED ( {i * 2000} 2000 ) N ;' for i in range(60)]
    routed.write_text('VERSION 5.8 ;\nDESIGN test ;\nUNITS DISTANCE MICRONS 1000 ;\n'
                      'DIEAREA ( 0 0 ) ( 200000 200000 ) ;\nCOMPONENTS 60 ;\n'
                      + '\n'.join(rows) + '\nEND COMPONENTS\nEND DESIGN\n')
    receipt = project / 'reports/phase3/io_pad_chip_top.json'
    receipt.parent.mkdir(parents=True)
    if image_only:
        container_lef = os.environ.get('VIBEIC_TEST_CONTAINER_LEF')
        if not container_lef:
            pytest.skip('requires a selected container with an image-only LEF')
        assert not Path(container_lef).exists()
        lef = Path(container_lef)
    receipt.write_text(json.dumps({'verdict': 'WROTE', 'io_library_lefs': [str(lef)]}))
    program = Path(__file__).resolve().parents[1] / 'latchup_esd_spacing_check.py'
    result = subprocess.run([sys.executable, str(program), str(routed)],
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'ODB-' in result.stderr
    report = json.loads(result.stdout)
    assert report['spacing']['lef_noncore_masters'] == ['pad']
    assert report['spacing']['status'] == 'INCOMPLETE'


def test_latchup_cli_keeps_symlinked_project_authority(tmp_path):
    (tmp_path / 'actual/subdir').mkdir(parents=True)
    (tmp_path / 'alias').symlink_to('actual/subdir', target_is_directory=True)
    for project, master in ((tmp_path / 'actual/project', 'true_pad'),
                            (tmp_path / 'project', 'other_pad')):
        routed = project / 'phase3/stage3/pnr/routed.def'
        routed.parent.mkdir(parents=True)
        (project / 'pad.lef').write_text(
            f'VERSION 5.8 ;\nUNITS DATABASE MICRONS 1000 ; END UNITS\n'
            f'MACRO {master}\n CLASS PAD INOUT ;\n SIZE 4 BY 4 ;\nEND {master}\nEND LIBRARY\n')
        rows = [f'- p{i} {master} + PLACED ( {i * 2000} 2000 ) N ;' for i in range(60)]
        routed.write_text('VERSION 5.8 ;\nDESIGN test ;\nUNITS DISTANCE MICRONS 1000 ;\n'
                          'DIEAREA ( 0 0 ) ( 200000 200000 ) ;\nCOMPONENTS 60 ;\n'
                          + '\n'.join(rows) + '\nEND COMPONENTS\nEND DESIGN\n')
        receipt = project / 'reports/phase3/io_pad_chip_top.json'
        receipt.parent.mkdir(parents=True)
        receipt.write_text(json.dumps({'verdict': 'WROTE', 'io_library_lefs': ['pad.lef']}))
    program = Path(__file__).resolve().parents[1] / 'latchup_esd_spacing_check.py'
    result = subprocess.run([sys.executable, str(program),
        'alias/../project/phase3/stage3/pnr/routed.def'], cwd=tmp_path,
        capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout)['spacing']['lef_noncore_masters'] == ['true_pad']
