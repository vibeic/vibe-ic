import json
from test_named_root_parameter_binding import project_with_parameters

def test_selected_child_files_keep_native_auto_top(tmp_path):
 from _cdc_netlist import build
 project=project_with_parameters(tmp_path,[{'name':'WIDTH','value':'4','override':True}])
 leaf=project/'phase2/stage1/rtl/leaf.v'
 leaf.write_text('module leaf(input [2:0] a,output [2:0] y); assign y=a; endmodule\n')
 graph=build(project,[leaf],None)
 modules=json.loads(graph.read_text())['modules']
 assert 'leaf' in modules,modules
 assert len(modules['leaf']['ports']['a']['bits'])==3
 assert len(modules['leaf']['ports']['y']['bits'])==3
