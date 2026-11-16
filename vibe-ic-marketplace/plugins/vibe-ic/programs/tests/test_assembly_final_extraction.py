"""Final assembly extraction runs on the final native State, without parent RTL."""
import json
import os
import re
import shutil
from pathlib import Path

import pytest
import flow_engine as engine
from test_assembly_candidate_extraction import DEF, project

NAME = 'final_geometry_rc_and_pex'


def invoke(root, target='ip_hardmacro'):
    return engine.run(root, route={'delivery_target': target, 'entry_step': NAME,
        'verify_through': NAME}, from_name=NAME, to_name=NAME, keep_temp=True)


def test_final_assembly_profile_uses_native_extraction():
    row = next(r for r in engine.read_json(engine.TABLE)['steps'] if r['name'] == NAME)
    tool = engine.choose_tool(row['tool'], {'assembly_only': True,
        'analog_physical': False, 'digital_physical': False})
    assert tool.get('adapter') == 'physical_state'
    assert tool['steps'] == ['OpenROAD.RCX']
    assert tool['step'] == NAME


def test_final_extraction_without_native_state_is_unmeasured(tmp_path):
    row = invoke(project(tmp_path))['steps'][0]
    assert row['status'] == 'NOT_MEASURED'
    assert not row['tool_ran']
    assert 'State' in row['detail']


@pytest.mark.skipif(not shutil.which('openroad'), reason='native OpenROAD unavailable')
@pytest.mark.parametrize('target', ['ip_hardmacro', 'shippable_gds'])
@pytest.mark.parametrize('condition', ['valid', 'malformed', 'missing_def', 'missing_models'])
def test_native_final_rcx_uses_final_state_and_all_pdk_rulesets(tmp_path, condition, target):
    from flow_config import create_native_flow
    from flow_native_analog_die import _earlier_state
    from librelane.state import State, DesignFormat
    from librelane.common import Path as NativePath

    root = project(tmp_path)
    config = create_native_flow('Classic', {'DESIGN_NAME': 'assembly_fixture',
        'PDK': 'sky130A', 'VERILOG_FILES': []}, design_dir=str(root),
        pdk_root=os.environ['PDK_ROOT']).config
    candidate = root / 'candidate.def'
    candidate.write_text(DEF.replace('90000', '20000'))
    earlier = root / 'steps/candidate_parasitic_extraction/native_fixture'
    earlier.mkdir(parents=True)
    (earlier / 'config.json').write_text(config.dumps())
    (earlier / 'state_out.json').write_text(State({DesignFormat.DEF: NativePath(str(candidate))}).dumps())
    final = root / 'final.def'
    final.write_text('VERSION not_a_def ;' if condition == 'malformed' else DEF)
    if condition == 'missing_models':
        config = config.copy(RCX_RULESETS={})
    captured = root / 'steps/stream_out/native_fixture'
    captured.mkdir(parents=True)
    (captured / 'config.json').write_text(config.dumps())
    views = {} if condition == 'missing_def' else {DesignFormat.DEF: NativePath(str(final))}
    (captured / 'state_out.json').write_text(State(views).dumps())

    report = invoke(root, target)
    assert report['selected_names'] == [NAME]
    row = report['steps'][0]
    expected = {'valid': 'PASS', 'malformed': 'FAIL',
        'missing_def': 'NOT_MEASURED', 'missing_models': 'NOT_MEASURED'}[condition]
    assert row['status'] == expected, row
    assert row['tool_ran'] == (condition in {'valid', 'malformed'})
    if condition == 'missing_models':
        assert 'RCX_RULESETS' in row['detail']
        assert not row['native_steps']
    else:
        native = next(s for s in row['native_steps'] if s['name'] == 'OpenROAD.RCX')
        assert native['status'] == expected
        if condition in {'valid', 'malformed'}:
            assert native['exit_code'] == (0 if condition == 'valid' else 1)
    if condition == 'valid':
        states = list((root / 'reports/native').rglob('openroad_rcx/state_out.json'))
        assert len(states) == 1
        output = json.loads(states[0].read_text())
        assert output['def'] == str(final)
        assert set(output['spef']) == set(config['RCX_RULESETS'])
        for path in output['spef'].values():
            assert str(states[0].parent) in path
            text = Path(path).read_text()
            assert float(re.search(r'(?m)^\*D_NET \S+ (\S+)', text)[1]) > 0
            assert float(text.split('*RES\n', 1)[1].splitlines()[0].split()[-1]) > 0
        downstream, recovered = _earlier_state(root, 'final_electrical_analysis')
        assert str(downstream[DesignFormat.DEF]) == str(final)
        assert dict(downstream[DesignFormat.SPEF]) == output['spef']
        assert recovered['RCX_RULESETS'] == dict(config['RCX_RULESETS'])
    assert not (root / 'phase2').exists()
