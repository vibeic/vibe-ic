"""Published package types reach the ordinary L1 and L9 consumers."""
import json
import sys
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
