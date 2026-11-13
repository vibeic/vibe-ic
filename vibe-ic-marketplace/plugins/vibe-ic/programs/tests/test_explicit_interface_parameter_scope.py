import json

import pytest

from test_named_root_parameter_binding import project_with_parameters


@pytest.mark.parametrize("consumer", ["professional_interface", "native_cdc"])
def test_explicit_child_interface_keeps_the_child_binding(tmp_path, consumer):
    project = project_with_parameters(tmp_path, [
        {"name": "WIDTH", "value": "4", "override": True},
    ])
    leaf = project / "phase2/stage1/rtl/leaf.v"
    leaf.write_text("module leaf(input a, output y); assign y=a; endmodule\n")
    if consumer == "professional_interface":
        from professional_tb_gen import _native_top_ports

        top, ports, error = _native_top_ports(project, rtl=[leaf], top="leaf")
        log = project / "reports/phase2/professional_interface/yosys.log"
        assert top == "leaf", log.read_text() if log.is_file() else error
        assert {p["name"]: p["numeric_width"] for p in ports} == {"a": 1, "y": 1}
    else:
        import _cdc_netlist as native

        try:
            path = native.build(project, [leaf], "leaf")
        except native.Refusal:
            pytest.fail((project / native.NETLIST_LOG_REL).read_text())
        graph = json.loads(path.read_text())
        assert len(graph["modules"]["leaf"]["ports"]["a"]["bits"]) == 1
