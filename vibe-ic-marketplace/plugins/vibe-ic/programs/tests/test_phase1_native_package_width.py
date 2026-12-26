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
                     '$display("ACTUAL_WIDTH=%0d UNPACKED_DIMS=%0d", '
                     '$bits(dut.payload_i), $unpacked_dimensions(dut.payload_i)); '
                     '$finish; end endmodule\n')
    obj = tmp_path / 'actual_obj'
    built = subprocess.run([
        'verilator', '--binary', '--timing', '-j', '2', '-Wno-fatal',
        '--Mdir', str(obj), '--top-module', 'actual_port_probe',
        str(rtl / 'defs.sv'), str(top), str(probe)], capture_output=True, text=True)
    assert built.returncode == 0, built.stdout + built.stderr
    measured = subprocess.run([str(obj / 'Vactual_port_probe')],
                              capture_output=True, text=True, check=True)
    assert 'ACTUAL_WIDTH=132 UNPACKED_DIMS=1' in measured.stdout.splitlines()
    l1 = json.loads(producer.gen_l1_datasheet(
        tmp_path, {'interface.md': doc}).path.read_text())
    pin = next(p for p in l1['pin_table'] if p['name'] == 'payload_i')
    assert pin.get('width') is None, pin


@pytest.mark.parametrize('width', [None, 1, 12])
def test_unpacked_package_port_preserves_only_documented_width(tmp_path, width):
    stage(tmp_path)
    top = tmp_path / 'input/vendor_rtl/top.sv'
    top.write_text(top.read_text().replace('payload_i,', 'payload_i [1:0][0:2],'))
    doc = f"""# Packet interface
Module name: packet_unit

| Signal | Direction | Type | Width | Description |
| --- | --- | --- | --- | --- |
| payload_i | input | logic | {width if width is not None else ''} | Payload array. |
| clk_i | input | logic |   | Input clock. |
"""
    (tmp_path / 'input/docs/interface.md').write_text(doc)
    docs = {'interface.md': doc}
    l1 = json.loads(producer.gen_l1_datasheet(tmp_path, docs).path.read_text())
    l9 = json.loads(producer.gen_l9_integration_spec(tmp_path, docs, {}).path.read_text())
    for ports in (l1['pin_table'], l9['top_ports']):
        pin = next(p for p in ports if p['name'] == 'payload_i')
        assert pin.get('width') == width, pin
        assert 'native_package_type_width' not in pin['extraction_strategy']
        if width is None:
            assert 'msb' not in pin and 'lsb' not in pin
            assert pin['type_ref'] == 'transport_pkg::payload_t'
        assert next(p for p in ports if p['name'] == 'clk_i')['width'] == 1


def test_unpacked_package_typedef_is_not_a_flat_bus(tmp_path):
    stage(tmp_path)
    (tmp_path / 'input/vendor_rtl/defs.sv').write_text(
        'package transport_pkg; typedef logic [7:0] payload_t [0:2]; endpackage\n')
    doc = DOC.replace('typo_pkg::payload_t', 'reg').split('The payload consumer')[0]
    (tmp_path / 'input/docs/interface.md').write_text(doc)
    l1 = json.loads(producer.gen_l1_datasheet(
        tmp_path, {'interface.md': doc}).path.read_text())
    measurements = tmp_path / 'reports/phase1/port_types/widths.log'
    assert 'VIBEIC_WIDTH|payload_i|24|1' in measurements.read_text().splitlines()
    pin = next(p for p in l1['pin_table'] if p['name'] == 'payload_i')
    assert pin.get('width') is None, pin
    assert 'msb' not in pin and 'lsb' not in pin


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


@pytest.mark.parametrize('explicit_first', [True, False])
@pytest.mark.parametrize('kind', ['package', 'symbolic-width'])
def test_explicit_symbolic_claim_survives_duplicate_scalar_default(tmp_path, explicit_first, kind):
    # No staged RTL: independently test document conflict resolution.
    stage(tmp_path, with_package=False)
    (tmp_path/'input/vendor_rtl/top.sv').unlink()
    explicit = ('| payload_i | input | transport_pkg::payload_t |   | Declared package type. |'
                if kind == 'package' else
                '| payload_i | input | logic | [M-1:0] | Declared symbolic range. |')
    rows = [explicit, '| payload_i | input | logic |   | Unspecified scalar description. |']
    if not explicit_first:
        rows.reverse()
    doc = """# Packet interface
Module name: packet_unit

| Signal | Direction | Type | Width | Description |
| --- | --- | --- | --- | --- |
""" + '\n'.join(rows) + '\n| clk_i | input | logic | 1 | Input clock. |\n'
    (tmp_path / 'input/docs/interface.md').write_text(doc)
    l1 = json.loads(producer.gen_l1_datasheet(tmp_path, {'interface.md':doc}).path.read_text())
    p = next(p for p in l1['pin_table'] if p['name'] == 'payload_i')
    assert p.get('width') != 1 and 'msb' not in p and 'lsb' not in p,p
    if kind == 'package':
        assert p.get('width') is None and p['type_ref'] == 'transport_pkg::payload_t',p
        assert p['width_symbolic'] == 'transport_pkg::payload_t',p
    else:
        assert p['width_symbolic'] == 'M-1:0',p
        assert p.get('width') in (None, '[M-1:0]'),p


@pytest.mark.parametrize('packed', ['', '[1:0]'])
@pytest.mark.parametrize('width', [None, 1, 12])
def test_builtin_unpacked_port_never_inherits_flat_rtl_or_default_width(tmp_path, packed, width):
    import _staged_top_module as staged
    stage(tmp_path, with_package=False)
    rtl=tmp_path/'input/vendor_rtl';top=rtl/'top.sv'
    top.write_text(top.read_text().replace('transport_pkg::payload_t payload_i,',
                                           f'logic {packed} payload_i [0:2],'))
    doc=f"""# Packet interface
Module name: packet_unit

| Signal | Direction | Type | Width | Description |
| --- | --- | --- | --- | --- |
| payload_i | input | logic | {width if width is not None else ''} | Payload array. |
| clk_i | input | logic | 1 | Input clock. |
"""
    (tmp_path/'input/docs/interface.md').write_text(doc)
    ports=staged.staged_top_ports(tmp_path,rtl,['payload_i','clk_i'])
    port=next(p for p in ports if p['name']=='payload_i')
    assert port['unpacked_dims']=='[0:2]' and port['width_expr']==packed and 'width' not in port,port
    l1=json.loads(producer.gen_l1_datasheet(tmp_path,{'interface.md':doc}).path.read_text())
    l9=json.loads(producer.gen_l9_integration_spec(tmp_path,{'interface.md':doc},{}).path.read_text())
    for rows in (l1['pin_table'],l9['top_ports']):
        p=next(p for p in rows if p['name']=='payload_i')
        assert p.get('width')==width,p
        if width is None:
            assert 'msb' not in p and 'lsb' not in p,p
        assert next(p for p in rows if p['name']=='clk_i')['width']==1


@pytest.mark.parametrize('dims', ['[1:0]', '[1:0][2:0]', '[LOCAL-1:0]'])
def test_typed_packed_range_never_claims_element_count(tmp_path, dims):
    from _staged_top_module import staged_top_ports
    stage(tmp_path)
    rtl = tmp_path / 'input/vendor_rtl'
    top = rtl / 'top.sv'
    top.write_text(top.read_text().replace('payload_t payload_i,',
                                           f'payload_t {dims} payload_i,').replace(
        'module packet_unit(', 'module packet_unit #(parameter LOCAL=2) ('))
    rows = staged_top_ports(tmp_path, rtl, ['payload_i', 'clk_i'])
    row = next(p for p in rows if p['name'] == 'payload_i')
    assert row['width_expr'] == dims and 'width' not in row, row
    assert next(p for p in rows if p['name'] == 'clk_i')['width'] == 1


@pytest.mark.parametrize('documented,dims,expected', [
    (None, '[1:0]', 66), (None, '[1:0][2:0]', 198),
    (1, '[1:0]', 1), (12, '[1:0]', 12),
    (None, '[LOCAL-1:0]', None),
])
def test_packed_package_port_whole_width(tmp_path, documented, dims, expected):
    stage(tmp_path)
    rtl = tmp_path / 'input/vendor_rtl'
    top = rtl / 'top.sv'
    top.write_text(top.read_text().replace('payload_t payload_i,',
                                           f'payload_t {dims} payload_i,').replace(
        'module packet_unit(', 'module packet_unit #(parameter LOCAL=2) ('))
    doc = f"""# Packet interface
Module name: packet_unit

| Signal | Direction | Type | Width | Description |
| --- | --- | --- | --- | --- |
| payload_i | input | logic | {documented if documented is not None else ''} | Packed payload. |
| clk_i | input | logic |   | Input clock. |
"""
    (tmp_path / 'input/docs/interface.md').write_text(doc)
    docs = {'interface.md': doc}
    l1 = json.loads(producer.gen_l1_datasheet(tmp_path, docs).path.read_text())
    l9 = json.loads(producer.gen_l9_integration_spec(tmp_path, docs, {}).path.read_text())
    for rows in (l1['pin_table'], l9['top_ports']):
        port = next(p for p in rows if p['name'] == 'payload_i')
        assert port.get('width') == expected, port
        if expected is None:
            assert 'msb' not in port and 'lsb' not in port
        assert ('native_package_type_width' in port['extraction_strategy']) == (
            documented is None and expected is not None)


def test_packed_package_type_continues_grouped_port_declaration(tmp_path):
    from _staged_top_module import staged_top_ports
    stage(tmp_path)
    rtl = tmp_path / 'input/vendor_rtl'
    top = rtl / 'top.sv'
    top.write_text(top.read_text().replace('payload_t payload_i,',
                                          'payload_t [1:0] payload_i, payload_j,'))
    rows = {p['name']: p for p in staged_top_ports(
        tmp_path, rtl, ['payload_i', 'payload_j', 'clk_i'])}
    for name in ('payload_i', 'payload_j'):
        assert rows[name]['data_type'] == 'transport_pkg::payload_t'
        assert rows[name]['width_expr'] == '[1:0]' and 'width' not in rows[name]
    assert rows['clk_i']['width'] == 1


def _stage_mixed_types(project):
    stage(project)
    rtl = project / 'input/vendor_rtl'
    (rtl / 'defs.sv').write_text((rtl / 'defs.sv').read_text().replace(
        'endpackage', 'typedef logic [6:0] other_t; endpackage'))
    (rtl / 'top.sv').write_text("""module packet_unit(
 input transport_pkg::payload_t [1:0] payload_i, payload_copy,
 logic flag_i, flag_copy,
 transport_pkg::other_t code_i, code_copy,
 logic [4:0] vector_i, vector_copy,
 wire plain_i, plain_copy,
 input logic clk_i);
endmodule
""")
    names = ('payload_i', 'payload_copy', 'flag_i', 'flag_copy',
             'code_i', 'code_copy', 'vector_i', 'vector_copy', 'plain_i',
             'plain_copy', 'clk_i')
    doc = ('# Packet interface\nModule name: packet_unit\n\n'
           '| Signal | Direction | Type | Width | Description |\n'
           '| --- | --- | --- | --- | --- |\n'
           + ''.join(f'| {name} | input | logic | {5 if name.startswith("vector_") else ""} | Input signal. |\n' for name in names))
    (project / 'input/docs/interface.md').write_text(doc)
    return rtl, names, doc


def test_mixed_ansi_explicit_declarations_reset_inherited_type_and_width(tmp_path):
    from _staged_top_module import staged_top_ports
    rtl, names, _ = _stage_mixed_types(tmp_path)
    rows = {row['name']: row for row in staged_top_ports(tmp_path, rtl, names)}
    assert set(rows) == set(names)
    for names2, typ, dims, width in [
        (('payload_i', 'payload_copy'), 'transport_pkg::payload_t', '[1:0]', None),
        (('flag_i', 'flag_copy'), '', '', 1),
        (('code_i', 'code_copy'), 'transport_pkg::other_t', '', None),
        (('vector_i', 'vector_copy'), '', '[4:0]', 5),
        (('plain_i', 'plain_copy', 'clk_i'), '', '', 1),
    ]:
        for name in names2:
            row = rows[name]
            assert (row['data_type'], row['width_expr'], row.get('width')) == (typ, dims, width), row


def test_mixed_ansi_native_and_l1_l9_widths(tmp_path):
    rtl, names, doc = _stage_mixed_types(tmp_path)
    expected = [66, 66, 1, 1, 7, 7, 5, 5, 1, 1, 1]
    probe = tmp_path / 'mixed_native.sv'
    probe.write_text('module mixed_native; packet_unit dut(); initial begin '
                     + ''.join(f'$display("{name}=%0d", $bits(dut.{name})); '
                               for name in names)
                     + '$finish; end endmodule\n')
    obj = tmp_path / 'mixed_obj'
    built = subprocess.run(['verilator', '--binary', '--timing', '-j', '2',
        '-Wno-fatal', '--Mdir', str(obj), '--top-module', 'mixed_native',
        str(rtl / 'defs.sv'), str(rtl / 'top.sv'), str(probe)],
        capture_output=True, text=True)
    assert built.returncode == 0, built.stdout + built.stderr
    measured = subprocess.run([str(obj / 'Vmixed_native')], capture_output=True,
                              text=True, check=True)
    assert all(f'{name}={width}' in measured.stdout.splitlines()
               for name, width in zip(names, expected)), measured.stdout
    l1 = json.loads(producer.gen_l1_datasheet(tmp_path, {'interface.md': doc}).path.read_text())
    l9 = json.loads(producer.gen_l9_integration_spec(tmp_path, {'interface.md': doc}, {}).path.read_text())
    for rows in (l1['pin_table'], l9['top_ports']):
        by_name = {row['name']: row for row in rows}
        for name, width in zip(names, expected):
            assert by_name[name].get('width') == width, by_name[name]
