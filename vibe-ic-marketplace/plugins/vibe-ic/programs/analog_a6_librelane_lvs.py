"""Run LibreLane's native extraction and LVS on an analog block."""
from __future__ import annotations

import json
from pathlib import Path


def run(project: Path, block: str, image: str) -> dict:
    import analog_a6_librelane_drc as drc
    import analog_a7_post_layout_emit as layout
    import librelane_contract as lc

    bdir = project / 'phase3' / 'analog' / block
    gds, source = bdir / f'{block}.gds', bdir / f'{block}.sp'
    result = {'status': 'NOT_MEASURED', 'metrics': {}, 'outputs': []}
    if not gds.is_file():
        result['detail'] = 'analog GDS is absent'
        return result
    work = bdir / 'a6_librelane_lvs'
    work.mkdir(parents=True, exist_ok=True)
    try:
        tech = layout.layout_tech(bdir)
        if tech is None:
            raise ValueError('analog layout technology is absent')
        pdk, root = tech.parents[2].name, str(tech.parents[3])
        arm = drc._Arm(project, image, pdk, root, work)
        cfg = arm.config('Magic.SpiceExtraction', block)
        cfg.update(MAGIC_EXT_USE_GDS=True, MAGIC_EXT_ABSTRACT=False)
        state = work / 'state_in.json'
        state.write_text(json.dumps({'gds': str(gds.resolve()), 'metrics': {}}))
        extraction = arm.run('Magic.SpiceExtraction', cfg, state,
                             f'analog/{block}/a6_magic_extraction', 'magic_extraction')
        result['outputs'].append(str(extraction / 'state_out.json'))
        extracted = json.loads((extraction / 'state_out.json').read_text())
        overlap = extracted.get('metrics', {}).get('magic__illegal_overlap__count')
        if type(overlap) is int and overlap >= 0:
            result['metrics']['magic__illegal_overlap__count'] = overlap
        spice = extracted.get('spice')
        if not isinstance(spice, str) or not Path(spice).is_file():
            raise ValueError('Magic did not produce an extracted SPICE view')
        if not source.is_file():
            raise ValueError('analog source SPICE is absent')
        extracted['cdl'] = str(source.resolve())
        next_state = work / 'netgen_state_in.json'
        next_state.write_text(json.dumps(extracted))
        cfg = arm.config('Netgen.LVS', block)
        compared = arm.run('Netgen.LVS', cfg, next_state,
                           f'analog/{block}/a6_netgen_lvs', 'netgen_lvs')
        result['outputs'].append(str(compared / 'state_out.json'))
        netgen = json.loads((compared / 'state_out.json').read_text())
        errors = netgen.get('metrics', {}).get('design__lvs_error__count')
        if type(errors) is int and errors >= 0:
            result['metrics']['design__lvs_error__count'] = errors
        if any(v > 0 for v in result['metrics'].values()):
            result.update(status='FAIL', detail='native Magic extraction or Netgen LVS found violations')
        elif len(result['metrics']) == 2:
            result.update(status='PASS', detail='native Magic extraction and Netgen LVS counts are zero')
        else:
            result['detail'] = 'native extraction or Netgen LVS count is absent'
    except (lc.Refusal, OSError, ValueError, KeyError, TypeError) as exc:
        result['detail'] = str(exc)
        if any(v > 0 for v in result['metrics'].values()):
            result['status'] = 'FAIL'
    return result
