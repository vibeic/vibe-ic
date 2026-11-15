from pathlib import Path
import json

import pytest

import analog_a6_librelane_lvs as producer


@pytest.mark.parametrize('overlap,errors,fail_netgen,expected', [
    (0, 0, False, 'PASS'),
    (2, 0, False, 'FAIL'),
    (0, 3, False, 'FAIL'),
    (0, None, True, 'NOT_MEASURED'),
    (2, None, True, 'FAIL'),
])
def test_uses_native_extraction_and_netgen_without_erasing_partial_results(tmp_path, monkeypatch,
                                                                          overlap, errors, fail_netgen, expected):
    import analog_a6_librelane_drc as drc
    import analog_a7_post_layout_emit as layout
    import librelane_contract as lc

    bdir = tmp_path / 'phase3/analog/unit'
    bdir.mkdir(parents=True)
    (bdir / 'unit.gds').write_text('layout')
    (bdir / 'unit.sp').write_text('source')
    tech = tmp_path / 'pdks/process/libs.tech/magic/process.tech'
    monkeypatch.setattr(layout, 'layout_tech', lambda _: tech)
    calls = []
    class Arm:
        def __init__(self, project, image, pdk, root, work):
            self.work = work
        def config(self, step, block):
            return {}
        def run(self, step, cfg, state, namespace, name):
            calls.append(step)
            assert namespace.startswith('analog/unit/')
            inputs = json.loads(state.read_text())
            out = self.work / name
            out.mkdir()
            if step == 'Magic.SpiceExtraction':
                assert cfg['MAGIC_EXT_USE_GDS'] and not cfg['MAGIC_EXT_ABSTRACT']
                assert inputs['gds'] == str((bdir / 'unit.gds').resolve())
                spice = out / 'extracted.spice'
                spice.write_text('extracted')
                result = {'spice': str(spice), 'metrics': {'magic__illegal_overlap__count': overlap}}
            else:
                assert inputs['cdl'] == str((bdir / 'unit.sp').resolve())
                if fail_netgen:
                    raise lc.Refusal('NO_NETGEN', 'not executed')
                result = {'metrics': {'design__lvs_error__count': errors}}
            (out / 'state_out.json').write_text(json.dumps(result))
            return out
    monkeypatch.setattr(drc, '_Arm', Arm)
    result = producer.run(tmp_path, 'unit', '')
    assert calls == ['Magic.SpiceExtraction', 'Netgen.LVS']
    assert result['status'] == expected
    assert result['metrics']['magic__illegal_overlap__count'] == overlap
    assert result['metrics'].get('design__lvs_error__count') == errors


def test_missing_source_keeps_the_actual_extraction_count(tmp_path, monkeypatch):
    import analog_a6_librelane_drc as drc
    import analog_a7_post_layout_emit as layout
    bdir = tmp_path / 'phase3/analog/unit'
    bdir.mkdir(parents=True)
    (bdir / 'unit.gds').write_text('layout')
    tech = tmp_path / 'pdks/process/libs.tech/magic/process.tech'
    monkeypatch.setattr(layout, 'layout_tech', lambda _: tech)
    class Arm:
        def __init__(self, project, image, pdk, root, work):
            self.work = work
        def config(self, step, block):
            return {}
        def run(self, step, cfg, state, namespace, name):
            assert step == 'Magic.SpiceExtraction'
            out = self.work / name
            out.mkdir()
            spice = out / 'extracted.spice'
            spice.write_text('extracted')
            (out / 'state_out.json').write_text(json.dumps({
                'spice': str(spice), 'metrics': {'magic__illegal_overlap__count': 0}}))
            return out
    monkeypatch.setattr(drc, '_Arm', Arm)
    result = producer.run(tmp_path, 'unit', '')
    assert result['status'] == 'NOT_MEASURED'
    assert result['metrics'] == {'magic__illegal_overlap__count': 0}
    assert 'source SPICE is absent' in result['detail']
