import json
from pathlib import Path

from flow_native_adapters import Commands
import flow_native_verification
import gls_workload


def test_both_simulators_receive_the_routed_chip_and_pad_models(tmp_path, monkeypatch):
    chip = tmp_path / 'work/flow/chip'
    chip.mkdir(parents=True)
    (chip / 'preparation.json').write_text('{}')
    (chip / 'config.json').write_text(json.dumps({'DESIGN_NAME': 'chip'}))
    bench = tmp_path / 'tb.v'
    bench.write_text('module tb; endmodule')
    state = {'nl': str(tmp_path / 'routed.v'), 'sdf': {'nom': 'chip.sdf'}}
    Path(state['nl']).write_text('module chip; endmodule')
    config = {'DESIGN_NAME': 'chip', 'PAD_VERILOG_MODELS': ['native_pads.v']}
    launched = []

    def simulate(project, directory, tool, commands, *, state, config, first_stage_selection=None):
        launched.append((tool.get('simulator', 'icarus'), state.copy(), config.copy()))
        return {'metrics': {'gls_failures': 0}, 'reports': [], 'tool_seconds': 0,
                'native_steps': [{'name': 'GLS', 'ran': True, 'status': 'PASS', 'exit_code': 0}]}

    monkeypatch.setattr(flow_native_verification, 'gls', simulate)
    gls_workload.run(tmp_path, tmp_path, {'testbenches': [str(bench)]},
                     Commands(tmp_path), state=state, config=config)
    assert [arm[0] for arm in launched] == ['icarus', 'verilator']
    for _, actual_state, actual_config in launched:
        assert actual_state == state
        assert actual_config == config
    assert Path(state['nl']).read_text() == 'module chip; endmodule'
