import json
import pytest

from test_named_root_parameter_binding import project_with_parameters


@pytest.mark.parametrize('suffix', ['v', 'sv'])
def test_native_runtime_parameters_follow_the_selected_auto_top(tmp_path, suffix):
    from _cdc_netlist import build

    project = project_with_parameters(tmp_path, [{'name': 'WIDTH', 'value': '4', 'override': True}])
    leaf = project / f'phase2/stage1/rtl/leaf.{suffix}'
    leaf.write_text('module leaf #(parameter WIDTH=3)(input [WIDTH-1:0] a, output [WIDTH-1:0] y); assign y=a; endmodule\n')
    runtime = project / 'work/flow'
    runtime.mkdir(parents=True)
    (runtime / 'native_overrides.json').write_text(json.dumps({'SYNTH_PARAMETERS': ['WIDTH=6']}))
    graph = json.loads(build(project, [leaf], None).read_text())['modules']
    assert 'leaf' in graph, graph
    assert len(graph['leaf']['ports']['a']['bits']) == 6
    assert len(graph['leaf']['ports']['y']['bits']) == 6
