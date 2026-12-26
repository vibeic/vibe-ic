"""Published package types reach the ordinary L1 and L9 consumers."""
import json
import sys
import subprocess
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import phase1_doc_one_shot_runner as producer
import l1_pin_bus_width_actionable_check as gate


FIXTURE = Path(__file__).parent / 'fixtures/phase1_local/native_package_port'
DOC = (FIXTURE / 'interface.md').read_text()


def stage(project, bits=16, with_package=True):
    docs = project / 'input/docs'
    docs.mkdir(parents=True)
    (docs / 'interface.md').write_text(DOC)
    rtl = project / 'input/vendor_rtl'
    rtl.mkdir()
    if with_package:
        (rtl / 'defs.sv').write_text((FIXTURE / 'defs.sv').read_text().replace(
            'W=16', f'W={bits}'))
    (rtl / 'top.sv').write_text((FIXTURE / 'top.sv').read_text())
    (project / 'reports').mkdir()
    (project / 'reports/ic_class.json').write_text(
        json.dumps({'ic_class': 'crypto_accelerator'}))


@pytest.mark.parametrize('bits', [16, 24])
def test_source_package_width_reaches_l1_and_l9(tmp_path, bits):
    stage(tmp_path, bits)
    l1 = json.loads(producer.gen_l1_datasheet(
        tmp_path, {'interface.md': DOC}).path.read_text())
    pin = next(p for p in l1['pin_table'] if p['name'] == 'payload_i')
    assert pin.get('width') == 2 * bits + 1, pin
    l9 = json.loads(producer.gen_l9_integration_spec(
        tmp_path, {'interface.md': DOC}, {}).path.read_text())
    port = next(p for p in l9['top_ports'] if p['name'] == 'payload_i')
    assert port['width'] == 2 * bits + 1
    assert gate.evaluate(tmp_path)['verdict'] == 'PASS'


def test_missing_package_keeps_width_unresolved(tmp_path):
    stage(tmp_path, with_package=False)
    l1 = json.loads(producer.gen_l1_datasheet(
        tmp_path, {'interface.md': DOC}).path.read_text())
    pin = next(p for p in l1['pin_table'] if p['name'] == 'payload_i')
    assert pin.get('width') is None
    assert gate.evaluate(tmp_path)['verdict'] == 'FAIL'


def test_unpacked_package_port_stays_unresolved(tmp_path):
    stage(tmp_path)
    doc = DOC.replace('typo_pkg', 'transport_pkg').replace(
        'The payload consumer reads payload_i[32:0].',
        'The port is an unpacked array of four packed payload elements.')
    (tmp_path / 'input/docs/interface.md').write_text(doc)
    rtl = tmp_path / 'input/vendor_rtl'
    top = rtl / 'top.sv'
    top.write_text(top.read_text().replace('payload_i,', 'payload_i [0:3],'))
    probe = tmp_path / 'actual_port_probe.sv'
    probe.write_text('module actual_port_probe; packet_unit dut(); initial begin '
                     '$display("ACTUAL_WIDTH=%0d", $bits(dut.payload_i)); '
                     '$finish; end endmodule\n')
    obj = tmp_path / 'actual_obj'
    built = subprocess.run([
        'verilator', '--binary', '--timing', '-j', '2', '-Wno-fatal',
        '--Mdir', str(obj), '--top-module', 'actual_port_probe',
        str(rtl / 'defs.sv'), str(top), str(probe)], capture_output=True, text=True)
    assert built.returncode == 0, built.stdout + built.stderr
    measured = subprocess.run([str(obj / 'Vactual_port_probe')],
                              capture_output=True, text=True, check=True)
    assert 'ACTUAL_WIDTH=132' in measured.stdout
    l1 = json.loads(producer.gen_l1_datasheet(
        tmp_path, {'interface.md': doc}).path.read_text())
    pin = next(p for p in l1['pin_table'] if p['name'] == 'payload_i')
    assert pin.get('width') is None, pin


@pytest.mark.parametrize('mode', ['direct57', 'direct61', 'nested', 'symlink', 'symlink_parent'])
def test_outside_input_include_stays_unresolved(tmp_path, mode):
    stage(tmp_path)
    rtl = tmp_path / 'input/vendor_rtl'
    outside = tmp_path / 'reference/width.svh'
    outside.parent.mkdir()
    outside.write_text('`define PAYLOAD_BITS ' + ('61' if mode == 'direct61' else '57') + '\n')
    include = '../../reference/width.svh'
    if mode == 'nested':
        (rtl / 'bridge.svh').write_text('`include "../../reference/width.svh"\n')
        include = 'bridge.svh'
    if mode == 'symlink':
        (rtl / 'width.svh').symlink_to(outside)
        include = 'width.svh'
    if mode == 'symlink_parent':
        (outside.parent / 'nested').mkdir()
        (rtl / 'alias').symlink_to(outside.parent / 'nested', target_is_directory=True)
        (rtl / 'width.svh').write_text('`define PAYLOAD_BITS 44\n')
        include = 'alias/../width.svh'
    (rtl / 'defs.sv').write_text(
        f'`include "{include}"\npackage transport_pkg; '
        'typedef logic [`PAYLOAD_BITS-1:0] payload_t; endpackage\n')
    l1 = json.loads(producer.gen_l1_datasheet(
        tmp_path, {'interface.md': DOC}).path.read_text())
    pin = next(p for p in l1['pin_table'] if p['name'] == 'payload_i')
    assert pin.get('width') is None, pin


def test_transitive_include_inside_input_remains_measured(tmp_path):
    stage(tmp_path)
    rtl = tmp_path / 'input/vendor_rtl'
    headers = tmp_path / 'input/headers'
    headers.mkdir()
    (headers / 'width.svh').write_text('`define PAYLOAD_BITS 57\n')
    (rtl / 'bridge.svh').write_text('`include "../headers/width.svh"\n')
    (rtl / 'defs.sv').write_text(
        '`include "bridge.svh"\npackage transport_pkg; '
        'typedef logic [`PAYLOAD_BITS-1:0] payload_t; endpackage\n')
    l1 = json.loads(producer.gen_l1_datasheet(
        tmp_path, {'interface.md': DOC}).path.read_text())
    pin = next(p for p in l1['pin_table'] if p['name'] == 'payload_i')
    assert pin.get('width') == 57, pin


@pytest.mark.parametrize('suffix', ['.svh', '.vh'])
@pytest.mark.parametrize('first_package', ['transport_pkg', 'other_pkg'])
def test_outside_declaration_header_cannot_select_package_type(tmp_path, suffix, first_package):
    stage(tmp_path)
    rtl = tmp_path / 'input/vendor_rtl'
    top = (rtl / 'top.sv').read_text()
    (rtl / 'top.sv').unlink()
    (rtl / 'other.sv').write_text(
        'package other_pkg; typedef logic [60:0] payload_t; endpackage\n')
    outside = tmp_path / ('reference/ports' + suffix)
    outside.parent.mkdir()
    (rtl / ('ports' + suffix)).symlink_to('../../reference/' + outside.name)
    second_package = 'other_pkg' if first_package == 'transport_pkg' else 'transport_pkg'
    for pkg in [first_package, second_package, None]:
        if pkg is None:
            outside.unlink()
        else:
            outside.write_text(top.replace('transport_pkg', pkg))
        l1 = json.loads(producer.gen_l1_datasheet(
            tmp_path, {'interface.md': DOC}).path.read_text())
        pin = next(p for p in l1['pin_table'] if p['name'] == 'payload_i')
        assert pin.get('width') is None, (pkg, pin)


@pytest.mark.parametrize('suffix', ['.svh', '.vh'])
def test_inside_declaration_header_still_selects_package_type(tmp_path, suffix):
    stage(tmp_path)
    rtl = tmp_path / 'input/vendor_rtl'
    (rtl / 'top.sv').rename(rtl / ('ports' + suffix))
    l1 = json.loads(producer.gen_l1_datasheet(
        tmp_path, {'interface.md': DOC}).path.read_text())
    pin = next(p for p in l1['pin_table'] if p['name'] == 'payload_i')
    assert pin.get('width') == 33, pin


@pytest.mark.parametrize('suffix', ['.sv', '.v', '.svh', '.vh'])
def test_declaration_scan_ignores_outside_symlink_before_reading(tmp_path, suffix, monkeypatch):
    from module_port_audit import scan_rtl_directory

    stage(tmp_path)
    root = tmp_path / 'input'
    rtl = root / 'vendor_rtl'
    outside = tmp_path / ('reference/ports' + suffix)
    outside.parent.mkdir()
    outside.write_text('module external_top(input logic a, input logic b); endmodule\n')
    link = rtl / ('outside' + suffix)
    link.symlink_to(outside)
    original_read = Path.read_text

    def read_inside_only(path, *args, **kwargs):
        assert path.resolve().is_relative_to(root.resolve()), path
        return original_read(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'read_text', read_inside_only)
    modules = scan_rtl_directory(rtl, source_root=root)
    assert set(modules) == {'packet_unit'}


@pytest.mark.parametrize('scalar', ['logic', 'reg'])
def test_package_port_described_as_scalar(tmp_path, scalar):
    stage(tmp_path)
    doc = DOC.replace('typo_pkg::payload_t', scalar).split('The payload consumer')[0]
    (tmp_path / 'input/docs/interface.md').write_text(doc)
    docs = {'interface.md': doc}
    l1 = json.loads(producer.gen_l1_datasheet(tmp_path, docs).path.read_text())
    pin = next(p for p in l1['pin_table'] if p['name'] == 'payload_i')
    assert pin['width'] == 33, pin
    l9 = json.loads(producer.gen_l9_integration_spec(tmp_path, docs, {}).path.read_text())
    port = next(p for p in l9['top_ports'] if p['name'] == 'payload_i')
    assert port['width'] == 33, port


def test_missing_package_does_not_confirm_scalar_description(tmp_path):
    stage(tmp_path, with_package=False)
    doc = DOC.replace('typo_pkg::payload_t', 'logic').split('The payload consumer')[0]
    (tmp_path / 'input/docs/interface.md').write_text(doc)
    l1 = json.loads(producer.gen_l1_datasheet(
        tmp_path, {'interface.md': doc}).path.read_text())
    pin = next(p for p in l1['pin_table'] if p['name'] == 'payload_i')
    assert pin.get('width') is None, pin
    assert gate.evaluate(tmp_path)['verdict'] == 'FAIL'


def test_explicit_scalar_width_is_not_an_inferred_default(tmp_path):
    stage(tmp_path)
    doc = """# Packet interface
Module name: packet_unit

| Signal | Direction | Type | Width | Description |
| --- | --- | --- | --- | --- |
| payload_i | input | logic | 1 | Explicit width. |
| clk_i | input | logic | 1 | Input clock. |
"""
    (tmp_path / 'input/docs/interface.md').write_text(doc)
    l1 = json.loads(producer.gen_l1_datasheet(
        tmp_path, {'interface.md': doc}).path.read_text())
    pin = next(p for p in l1['pin_table'] if p['name'] == 'payload_i')
    assert pin['width'] == 1, pin
    assert 'native_package_type_width' not in pin['extraction_strategy']


@pytest.mark.parametrize('explicit_first', [True, False])
@pytest.mark.parametrize('with_package', [True, False])
def test_explicit_width_survives_duplicate_default(tmp_path, explicit_first, with_package):
    stage(tmp_path, with_package=with_package)
    rows = ['| payload_i | input | logic | 1 | Packed payload. |',
            '| payload_i | input | logic |   | Packed payload. |']
    if not explicit_first:
        rows.reverse()
    doc = """# Packet interface
Module name: packet_unit

| Signal | Direction | Type | Width | Description |
| --- | --- | --- | --- | --- |
""" + '\n'.join(rows) + '\n| clk_i | input | logic | 1 | Input clock. |\n'
    (tmp_path / 'input/docs/interface.md').write_text(doc)
    docs = {'interface.md': doc}
    l1 = json.loads(producer.gen_l1_datasheet(tmp_path, docs).path.read_text())
    l9 = json.loads(producer.gen_l9_integration_spec(tmp_path, docs, {}).path.read_text())
    for ports in (l1['pin_table'], l9['top_ports']):
        pin = next(p for p in ports if p['name'] == 'payload_i')
        assert pin['width'] == 1, pin
