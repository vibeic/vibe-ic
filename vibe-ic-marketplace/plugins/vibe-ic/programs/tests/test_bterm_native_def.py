import json
import subprocess
import sys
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


@pytest.mark.parametrize('missing_input', ['io', 'tech'])
def test_missing_lef_cli_reporting(tmp_path: Path, missing_input):
    _measure(tmp_path, 'translated')
    missing = tmp_path / ('pad.lef' if missing_input == 'io' else 'tech.lef')
    missing.unlink()
    report_path = tmp_path / 'missing.json'
    result = subprocess.run([
        sys.executable, str(Path(coincidence.__file__)), str(tmp_path),
        '--def', str(tmp_path / 'physical.def'),
        '--tech-lef', str(tmp_path / 'tech.lef'),
        '--io-lef', str(tmp_path / 'pad.lef'), '--json', str(report_path),
    ], capture_output=True, text=True)
    if missing_input == 'tech':
        assert result.returncode == 1
        assert not report_path.exists()
        assert 'FileNotFoundError' in result.stderr
        return
    assert result.returncode == 2, result.stderr
    report = json.loads(report_path.read_text())
    assert report['schema'] == coincidence.SCHEMA
    assert report['program'] == coincidence.PROGRAM
    assert report['n_ports_on_a_pad'] == 0
    assert report['connected_nets'] == report['not_connected_nets'] == report['undecided_nets'] == []
    assert report['nets'] == report['routed_supply_pins'] == []
    assert report['def'] == str(tmp_path / 'physical.def')
    assert str(missing) in report['error']
    assert 'FileNotFoundError' not in result.stderr


@pytest.mark.parametrize('net_use', ['POWER', 'GROUND'])
@pytest.mark.parametrize('pin_use', ['CLOCK', 'ANALOG', 'SIGNAL', None])
def test_pin_on_supply_net_follows_native_net_use(tmp_path: Path, net_use, pin_use):
    rc, report = _measure(tmp_path, 'away', pin_use=pin_use, net_use=net_use,
                          master_class='PAD POWER', terminal_use=net_use)
    assert rc == 2 and report['n_ports_on_a_pad'] == 0
    assert report['connected_nets'] == report['not_connected_nets'] == report['undecided_nets'] == []
    assert report['routed_supply_pins'] == [{
        'pin': 'signal', 'net': 'signal', 'use': net_use, 'source': 'DEF net USE',
        'supply_pad_terminals': [{'instance': 'pad', 'terminal': 'PAD', 'master': 'bond_pad'}]}]


@pytest.mark.parametrize("case", ["direct", "resistor", "open", "no_source", "input", "wrong_layout",
                                  "wrong_master", "missing_terminal", "wrong_net", "no_bond", "status", "mislabeled"])
def test_generated_rail_requires_direct_extracted_bond_and_source(tmp_path, case):
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    source = {"name": "source", "master": "supply", "block_type": "ldo",
              "connections": {"out": "rail" if case != "wrong_net" else "other"}}
    pad = {"name": "bond", "master": "analog_pad", "terminal": "direct",
           "connections": {"direct": "rail", "protected": "rail"}}
    if case == "mislabeled":
        pad["terminal"] = "protected"
    lib = tmp_path / "bond.lib"
    lib.write_text('library (io) { cell (analog_pad) { pin (direct) { direction : inout; is_pad : true; }'
                   ' pin (protected) { direction : inout; } } }')
    (tmp_path / "config.json").write_text(json.dumps({"PAD_LIBS": {"*": [str(lib)]}}))
    (docs / "L9_INTEGRATION_SPEC.json").write_text(json.dumps({
        "instances": [] if case == "no_source" else [source], "pad_instances": [pad]}))
    design = tmp_path / "phase3/analog/supply"
    design.mkdir(parents=True)
    (design / "topology.json").write_text(json.dumps({
        "block_type": "ldo", "port_binding": {"library_ports": ["vout", "status"],
        "renamed": {"vout": "regulated" if case == "status" else "out"}},
        "interface_pins": [{"name": "out", "direction": "input" if case == "input" else "output"}]}))
    spice = tmp_path / "bond_top.spice"
    spice.write_text(".subckt bond_top rail\n.ends\n")
    gds = tmp_path / "bond_top.gds"
    gds.touch()
    (tmp_path / "state_in.json").write_text(json.dumps({"gds": str(gds) if case != "wrong_layout" else "other.gds"}))
    folder = tmp_path / "extraction"
    folder.mkdir()
    ext = ('use analog_pad bond 1 0 0 0 1 0\nuse supply u_core__source 1 0 0 0 1 0\n'
           'port "rail" 1 2 2 3 3 m1\nmerge "rail" "u_core__source/out"\n')
    if case in ("resistor", "mislabeled"):
        ext += 'merge "rail" "bond/protected"\nresist "bond/direct" "bond/protected" 10000\n'
    elif case != "open":
        ext += 'merge "u_core__source/out" "bond/direct"\n'
    (folder / "bond_top.ext").write_text(ext)
    terminals = {("u_core__source", "supply", "out"), ("bond", "analog_pad", "protected")}
    if case != "missing_terminal":
        terminals.add(("bond", "other" if case == "wrong_master" else "analog_pad", "direct"))
    proof = coincidence.generated_supply(tmp_path, spice, gds, "rail", terminals,
                                         [] if case == "no_bond" else ["analog_pad/" + pad["terminal"]])
    assert bool(proof) == (case == "direct")


@pytest.mark.parametrize("case", ["current", "wrong_gds", "unreported", "wrong_spice", "missing",
                                  "swapped_ext", "swapped_spice", "no_hash"])
@pytest.mark.parametrize("row", ["routed_candidate_physical_checks", "candidate_reliability_and_esd"])
def test_package_uses_only_matching_native_report(tmp_path, case, monkeypatch, row):
    import flow109_package_ready as package

    folder = tmp_path / "steps" / row
    folder.mkdir(parents=True)
    spice, gds = folder / "top.spice", folder / "top.gds"
    gds.touch()
    spice.touch()
    (folder / "state_out.json").write_text(json.dumps({
        "gds": str(gds) if case != "wrong_gds" else "other.gds",
        "spice": str(spice) if case != "wrong_spice" else "other.spice"}))
    from flow_engine_evidence import bound_files
    ext = folder / "extraction/top.ext"
    ext.parent.mkdir()
    ext.write_text('port "rail" 1 0 0 1 1 m1\n')
    hashes = bound_files(tmp_path, [spice, ext])
    if case == "swapped_ext":
        ext.write_text('merge "rail" "bond/direct"\n')
    if case == "swapped_spice":
        spice.write_text("R1 protected direct 10000\n")
    if case != "missing":
        (folder / "result.json").write_text(json.dumps({
            "gate_evidence": {"reports": {} if case == "no_hash" else hashes},
            "reports": [] if case == "unreported" else [str(spice)]}))
    active = spice if row == "candidate_reliability_and_esd" else None
    actual = package._reported_extraction(tmp_path, gds, active)
    if active:
        assert package._reported_extraction(tmp_path, gds) is None
    assert actual == (spice if case == "current" else None)

    selected = []
    monkeypatch.setattr(package, "observations", lambda *_: [])
    monkeypatch.setattr(package.pad_side_constraint_check, "check", lambda *_: {})
    monkeypatch.setattr(package, "_bond_pads", lambda *_: [])
    monkeypatch.setattr(coincidence, "run", lambda *a, **kw: (0, selected.append(kw["spice"]) or {}))
    for active in (spice, folder / "unrelated.spice"):
        package.execute(tmp_path, def_path="top.def", tech_lef="tech.lef", io_lefs=["pads.lef"],
                        gds_path=gds, spice_path=active)
    assert selected == [actual, None]


@pytest.mark.parametrize("foreign", [False, True])
def test_active_extraction_cannot_be_borrowed_from_another_row(tmp_path, foreign):
    import flow109_package_ready as package
    from flow_engine_evidence import bound_files

    row = "candidate_reliability_and_esd"
    folder = tmp_path / "steps" / row
    folder.mkdir(parents=True)
    run = tmp_path / "reports/native/run" / ("other" if foreign else row) / "native_run/extract"
    run.mkdir(parents=True)
    spice, gds = run / "top.spice", tmp_path / "top.gds"
    spice.touch()
    gds.touch()
    ext = run / "extraction/top.ext"
    ext.parent.mkdir()
    ext.touch()
    (run / "state_out.json").write_text(json.dumps({"spice": str(spice), "gds": str(gds)}))
    (folder / "result.json").write_text(json.dumps({
        "gate_evidence": {"reports": bound_files(tmp_path, [spice, ext])},
        "reports": [str(spice)]}))
    assert package._reported_extraction(tmp_path, gds, spice) == (None if foreign else spice)
