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
