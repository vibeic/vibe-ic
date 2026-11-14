import json
from pathlib import Path

import pytest

import pad_bterm_coincidence_check as coincidence


def _measure(tmp_path: Path, ports: str, *, pin_use='SIGNAL', net_use=None,
             master_class='PAD INOUT', terminal_use='SIGNAL'):
    tech = tmp_path / 'tech.lef'
    tech.write_text('''VERSION 5.8 ;
UNITS DATABASE MICRONS 2000 ; END UNITS
MANUFACTURINGGRID 0.001 ;
LAYER metal
 TYPE ROUTING ;
 DIRECTION HORIZONTAL ;
 PITCH 1 ;
 WIDTH 0.4 ;
END metal
END LIBRARY
''')
    lef = tmp_path / 'pad.lef'
    lef.write_text(f'''VERSION 5.8 ;
BUSBITCHARS "[]" ;
DIVIDERCHAR "/" ;
MACRO bond_pad
 CLASS {master_class} ;
 SIZE 20 BY 20 ;
 PIN PAD
  DIRECTION INOUT ;
  USE {terminal_use} ;
  PORT
   LAYER metal ;
   RECT 8 8 10 10 ;
  END
 END PAD
END bond_pad
END LIBRARY
''')
    pin_ports = {
        'translated': '+ PORT + LAYER metal ( 0 0 ) ( 4000 4000 ) + PLACED ( 16000 16000 ) N',
        'away': '+ PORT + LAYER metal ( 0 0 ) ( 4000 4000 ) + PLACED ( 60000 60000 ) N',
        'rotated': '+ PORT + LAYER metal ( 0 0 ) ( 4000 4000 ) + PLACED ( 20000 20000 ) S',
        'multiple': ('+ PORT + LAYER metal ( 0 0 ) ( 4000 4000 ) + PLACED ( 50000 50000 ) N\n'
                     ' + PORT + LAYER metal ( 0 0 ) ( 4000 4000 ) + PLACED ( 16000 16000 ) N'),
    }
    physical = tmp_path / 'physical.def'
    physical.write_text(f'''VERSION 5.8 ;
DIVIDERCHAR "/" ;
BUSBITCHARS "[]" ;
DESIGN bond_top ;
UNITS DISTANCE MICRONS 2000 ;
DIEAREA ( 0 0 ) ( 100000 100000 ) ;
COMPONENTS 1 ;
- pad bond_pad + PLACED ( 0 0 ) N ;
END COMPONENTS
PINS 1 ;
- signal + NET signal + DIRECTION INPUT {f'+ USE {pin_use}' if pin_use else ''}
 {pin_ports[ports]} ;
END PINS
NETS 1 ;
- signal ( PIN signal ) ( pad PAD ) {f'+ USE {net_use}' if net_use else ''} ;
END NETS
END DESIGN
''')
    report_path = tmp_path / 'coincidence.json'
    rc = coincidence.main([str(tmp_path), '--def', str(physical), '--tech-lef', str(tech),
                           '--io-lef', str(lef), '--json', str(report_path)])
    report = json.loads(report_path.read_text())
    return rc, report


@pytest.mark.parametrize('ports', ['translated', 'rotated', 'multiple'])
def test_native_def_pin_shapes_decide_bond_coincidence(tmp_path: Path, ports: str):
    rc, report = _measure(tmp_path, ports)
    assert rc == 0
    assert report['connected_nets'] == ['signal']
    assert report['not_connected_nets'] == report['undecided_nets'] == []
    assert report['nets'][0]['terminal_rect'] == [16000, 16000, 20000, 20000]
    assert report['layer_min_widths']['metal'] == 800


@pytest.mark.parametrize('pin_use', ['SIGNAL', None])
def test_explicit_signal_pin_on_power_net_is_supply(tmp_path: Path, pin_use):
    rc, report = _measure(tmp_path, 'away', pin_use=pin_use, net_use='POWER',
                          master_class='PAD POWER', terminal_use='POWER')
    assert rc == 2 and report['n_ports_on_a_pad'] == 0
    assert report['connected_nets'] == report['not_connected_nets'] == report['undecided_nets'] == []
    assert report['routed_supply_pins'] == [{
        'pin': 'signal', 'net': 'signal', 'use': 'POWER', 'source': 'DEF net USE',
        'supply_pad_terminals': [{'instance': 'pad', 'terminal': 'PAD', 'master': 'bond_pad'}]}]
