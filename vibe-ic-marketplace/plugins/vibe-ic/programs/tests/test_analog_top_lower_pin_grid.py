"""A lower-layer macro pin reaches a mesh through native PDN connections."""
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import analog_macro_top_pdn as pdn


@pytest.mark.parametrize('pin_width', [0.4, 1.2])
def test_native_lower_pin_is_connected(tmp_path, pin_width):
    import odb
    cli = shutil.which('openroad')
    assert cli is not None
    lef = tmp_path / 'tech.lef'
    lines = ['VERSION 5.8 ;', 'BUSBITCHARS "[]" ; DIVIDERCHAR "/" ;',
             'UNITS DATABASE MICRONS 1000 ; END UNITS', 'MANUFACTURINGGRID 0.001 ;']
    for level in range(1, 6):
        direction = 'VERTICAL' if level % 2 == 0 else 'HORIZONTAL'
        lines.append(f'LAYER M{level} TYPE ROUTING ; DIRECTION {direction} ; PITCH 1 ; '
                     'WIDTH 0.2 ; MINWIDTH 0.2 ; SPACING 0.2 ; '
                     f'RESISTANCE RPERSQ 1 ; CAPACITANCE CPERSQDIST 0.01 ; END M{level}')
        if level < 5:
            lines.append(f'LAYER C{level} TYPE CUT ; SPACING 0.1 ; END C{level}')
    for level in range(1, 5):
        half = 0.15 if level <= 2 else 0.4
        lines.append(f'VIA V{level} DEFAULT LAYER M{level} ; RECT -{half} -{half} {half} {half} ; '
                     f'LAYER C{level} ; RECT -0.05 -0.05 0.05 0.05 ; '
                     f'LAYER M{level+1} ; RECT -{half} -{half} {half} {half} ; END V{level}')
    lines += ['SITE coreSite CLASS CORE ; SIZE 1 BY 1 ; SYMMETRY Y ; END coreSite',
              'MACRO macro_cell CLASS BLOCK ; ORIGIN 0 0 ; SIZE 20 BY 20 ;',
              'PIN P DIRECTION INOUT ; USE POWER ; PORT LAYER M2 ; '
              f'RECT {5-pin_width/2} 0 {5+pin_width/2} 2 ; END END P',
              'END macro_cell', 'END LIBRARY']
    lef.write_text('\n'.join(lines)+'\n')
    source = tmp_path / 'input.odb'
    db = odb.dbDatabase.create()
    odb.read_lef(db, str(lef))
    chip = odb.dbChip.create(db, db.getTech())
    block = odb.dbBlock.create(chip, 'neutral_top')
    block.setDefUnits(1000)
    block.setDieArea(odb.Rect(0, 0, 100000, 100000))
    supply = odb.dbNet.create(block, 'SUPPLY')
    supply.setSigType('POWER')
    supply.setSpecial()
    ground = odb.dbNet.create(block, 'RETURN')
    ground.setSigType('GROUND')
    ground.setSpecial()
    inst = odb.dbInst.create(block, db.findMaster('macro_cell'), 'block0')
    inst.setLocation(30000, 30000)
    inst.setPlacementStatus('FIRM')
    inst.findITerm('P').connect(supply)
    initial = tmp_path / 'initial.odb'
    odb.write_db(db, str(initial))
    setup = tmp_path / 'setup.tcl'
    setup.write_text(f'read_db {{{initial}}}\n'
                     'initialize_floorplan -die_area {0 0 100 100} -core_area {0 0 100 100} -site coreSite\n'
                     f'write_db {{{source}}}\nexit\n')
    made = subprocess.run([cli, '-exit', str(setup)], capture_output=True, text=True)
    assert made.returncode == 0, made.stdout + made.stderr
    config = {'PDN_VERTICAL_LAYER': 'M4', 'PDN_HORIZONTAL_LAYER': 'M5'}
    for axis in ('V', 'H'):
        for key, value in [('WIDTH', 1), ('PITCH', 20), ('OFFSET', 3), ('SPACING', 2)]:
            config['PDN_' + axis + key] = value
        for key, value in [('WIDTH', 1), ('SPACING', 2), ('OFFSET', 2)]:
            config['PDN_CORE_RING_' + axis + key] = value
    intent = {'rails': {'SUPPLY': 'POWER', 'RETURN': 'GROUND'}, 'pads': [],
              'core_instances': ['block0']}
    recipe = tmp_path / 'pdn.tcl'
    pdn.prepare_recipe(source, config, intent, '', recipe)
    script = tmp_path / 'run.tcl'
    script.write_text(f'read_db {{{source}}}\n' + recipe.read_text()
                      + 'pdngen\ncheck_power_grid -net SUPPLY\nexit\n')
    result = subprocess.run([cli, '-exit', str(script)], capture_output=True, text=True)
    (tmp_path / 'native.log').write_text(result.stdout + result.stderr)
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'All shapes on net SUPPLY are connected' in result.stdout
