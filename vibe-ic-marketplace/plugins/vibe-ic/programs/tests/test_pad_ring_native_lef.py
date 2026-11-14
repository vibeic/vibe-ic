from pathlib import Path

from _pad_ring import IoLibrary


def test_io_library_reads_legal_inline_lef_records(tmp_path: Path):
    lef = tmp_path / 'pads.lef'
    lef.write_text('''VERSION 5.8 ;
BUSBITCHARS "[]" ;
DIVIDERCHAR "/" ;
UNITS DATABASE MICRONS 1000 ; END UNITS
SITE pad_site CLASS PAD ; SIZE 1 BY 10 ; END pad_site
MACRO pad CLASS PAD INPUT ; SIZE 20 BY 30 ; END pad
END LIBRARY
''')
    library = IoLibrary([lef])
    assert library.masters == {'pad': (20.0, 30.0)}
    assert library.resolve_site('pad_site')['size'] == (1.0, 10.0)
    assert library.resolve_site('pad_site')['class'] == 'PAD'


def _library_inputs(tmp_path, body):
    tech = tmp_path / 'tech.lef'
    tech.write_text('''VERSION 5.8 ;
UNITS DATABASE MICRONS 1000 ; END UNITS
LAYER metal TYPE ROUTING ; DIRECTION HORIZONTAL ; PITCH 1 ; WIDTH 0.2 ; END metal
END LIBRARY
''')
    lef = tmp_path / 'pads.lef'
    lef.write_text('VERSION 5.8 ;\n' + body + '\nEND LIBRARY\n')
    liberty = tmp_path / 'pads.lib'
    liberty.write_text('library (pads) {}\n')
    return {'PDK_ROOT': str(tmp_path), 'PDK': 'fixture',
            'PAD_LEFS': [str(lef)], 'PAD_LIBS': [str(liberty)],
            'TECH_LEFS': [str(tech)], 'PAD_CORNER': 'pad'}


def test_pin_geometry_stops_at_bus_pin_end(tmp_path):
    from flow_chip_inputs import _library

    inputs = _library_inputs(tmp_path, '''MACRO pad
 CLASS PAD INOUT ;
 SIZE 20 BY 30 ;
 PIN bus[0]
  DIRECTION INOUT ;
  PORT
   LAYER metal ;
   RECT 1 1 2 2 ;
  END
 END bus[0]
 OBS
  LAYER metal ;
  RECT 0 0 20 30 ;
 END
END pad''')
    assert _library(inputs)['pin_ports']['pad']['bus[0]'] == [
        ('metal', (1.0, 1.0, 2.0, 2.0))]


def test_repeated_pin_records_keep_both_port_shapes(tmp_path):
    from flow_chip_inputs import _library

    inputs = _library_inputs(tmp_path, '''MACRO pad
 CLASS PAD POWER ;
 SIZE 20 BY 30 ;
 PIN rail
  DIRECTION INOUT ;
  USE POWER ;
  PORT
   LAYER metal ;
   RECT 1 1 2 2 ;
  END
 END rail
 PIN rail
  DIRECTION INOUT ;
  USE POWER ;
  PORT
   LAYER metal ;
   RECT 3 3 4 4 ;
  END
 END rail
END pad''')
    assert sorted(_library(inputs)['pin_ports']['pad']['rail']) == [
        ('metal', (1.0, 1.0, 2.0, 2.0)),
        ('metal', (3.0, 3.0, 4.0, 4.0))]


def test_pin_roles_use_lef_defaults(tmp_path):
    from flow_chip_inputs import _library

    inputs = _library_inputs(tmp_path, '''MACRO pad
 CLASS PAD INOUT ;
 SIZE 20 BY 30 ;
 PIN bond
  PORT
   LAYER metal ;
   RECT 1 1 2 2 ;
  END
 END bond
END pad''')
    assert _library(inputs)['roles']['pad']['bond'] == ('INPUT', 'SIGNAL')


def test_library_multiple_sources_preserves_supplied_geometry(tmp_path):
    from flow_chip_inputs import _library

    inputs = _library_inputs(tmp_path, '''MACRO pad
 CLASS PAD POWER ;
 SIZE 20 BY 30 ;
 PIN rail
  DIRECTION INOUT ;
  USE POWER ;
  PORT
   LAYER metal ;
   RECT 1 1 2 2 ;
  END
 END rail
END pad''')
    supplied = Path(inputs['PAD_LEFS'][0])
    shapeless = tmp_path / 'shapeless.lef'
    shapeless.write_text('''VERSION 5.8 ;
MACRO pad
 CLASS PAD POWER ;
 SIZE 20 BY 30 ;
 PIN rail
  DIRECTION INOUT ;
  USE POWER ;
 END rail
END pad
END LIBRARY
''')
    for order in ([supplied, shapeless], [shapeless, supplied]):
        inputs['PAD_LEFS'] = list(map(str, order))
        assert _library(inputs)['pin_ports']['pad']['rail'] == [
            ('metal', (1.0, 1.0, 2.0, 2.0))], order


def test_io_library_uses_native_database_units_when_lef_omits_units(tmp_path):
    lef = tmp_path / 'unscaled.lef'
    lef.write_text('''VERSION 5.8 ;
BUSBITCHARS "[]" ;
DIVIDERCHAR "/" ;
MACRO pad
 CLASS PAD INPUT ;
 SIZE 20 BY 30 ;
END pad
SITE pad_site
 CLASS PAD ;
 SIZE 1 BY 10 ;
END pad_site
END LIBRARY
''')
    library = IoLibrary([lef])
    assert library.masters == {'pad': (20.0, 30.0)}
    assert library.resolve_site('pad_site')['size'] == (1.0, 10.0)
