"""Supply-plan reuse reads the preceding physical view with native units."""
from pathlib import Path

import pytest

import io_pad_chip_top_gen as pads
import test_io_pad_power_domain_plan as fixture


def _physical_view(tmp_path, *, extra_def_units=0):
    import odb

    project, root = fixture._tree(tmp_path)
    tech = tmp_path / 'technology.lef'
    tech.write_text('''VERSION 5.8 ;
UNITS DATABASE MICRONS 1000 ; END UNITS
MANUFACTURINGGRID 0.001 ;
END LIBRARY
''')
    core = tmp_path / 'core.lef'
    core.write_text('''VERSION 5.8 ;
MACRO fixture_core
 CLASS BLOCK ;
 SIZE 1 BY 1 ;
END fixture_core
END LIBRARY
''')
    io = root / 'testpdk/libs.ref/test_io/lef/test_io.lef'
    current_def = project / pads.PR.FLOORPLAN_DEF_REL
    current_def.parent.mkdir(parents=True)
    current_def.write_text(f'''VERSION 5.8 ;
DESIGN wrapped_physical_top ;
UNITS DISTANCE MICRONS 200 ;
DIEAREA ( 0 0 ) ( {100000 + extra_def_units} 100000 ) ;
COMPONENTS 1 ;
- actual_core fixture_core + FIXED ( 2000 2000 ) N ;
END COMPONENTS
END DESIGN
''')
    database = odb.dbDatabase.create()
    odb_path = tmp_path / 'preceding.odb'
    try:
        for path in (tech, core, io):
            odb.read_lef(database, str(path))
        odb.read_def(database.getTech(), str(current_def))
        odb.write_db(database, str(odb_path))
    finally:
        odb.dbDatabase.destroy(database)
    config = {'DESIGN_NAME': 'wrapped_physical_top', 'DEFAULT_CORNER': 'nominal',
              'TECH_LEFS': {'*': str(tech)}, 'CELL_LEFS': [str(core)],
              'PAD_LEFS': [str(io)]}
    return project, root, config, odb_path


@pytest.mark.parametrize('view', ['odb', 'def'])
def test_supply_plan_reuses_the_actual_native_floorplan(tmp_path, view):
    project, root, config, odb_path = _physical_view(tmp_path)
    plan = {'verdict': 'PLANNED', 'pair_count': 2,
            'subject_def_sha256': 'a' * 64, 'die_side_um': 500}
    rc, record = pads.run(project, str(root), 'testpdk', 'VDD', 'VSS',
                          supply_plan=plan, native_config=config,
                          floorplan_odb=odb_path if view == 'odb' else None)
    assert rc == 0
    assert record['power_pad_plan']['pair_count'] == 2
    assert sum(record['power_pad_plan']['pairs_by_side'].values()) == 2


@pytest.mark.parametrize('extra_def_units', [1, 2])
def test_supply_plan_keeps_the_existing_one_def_unit_die_tolerance(tmp_path, extra_def_units):
    project, root, config, odb_path = _physical_view(tmp_path, extra_def_units=extra_def_units)
    plan = {'verdict': 'PLANNED', 'pair_count': 2,
            'subject_def_sha256': 'a' * 64, 'die_side_um': 500}
    if extra_def_units == 2:
        with pytest.raises(pads.Refusal) as caught:
            pads.run(project, str(root), 'testpdk', 'VDD', 'VSS',
                     supply_plan=plan, native_config=config, floorplan_odb=odb_path)
        assert caught.value.rule == 'SUPPLY_ENTRY_DIE_MISMATCH'
    else:
        assert pads.run(project, str(root), 'testpdk', 'VDD', 'VSS',
                        supply_plan=plan, native_config=config, floorplan_odb=odb_path)[0] == 0
