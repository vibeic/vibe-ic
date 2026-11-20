"""An IC chip wrapper over a documented reused IP must not discard L9 (AES IC: no resets)."""

import json

import pytest

from _staged_top_module import bind_selected_interface

CORE = "module core(input clk_i, input rst_ni, output q_o); endmodule\n"
WRAPPER = """module chip_top(input clk_i, input rst_ni, output q_o);
  // core is reached through this wrapper
  core #(.W(1)) u_core (.clk_i, .rst_ni, .q_o);
endmodule
"""
PLAIN = "module chip_top(input clk_i, input rst_ni, output q_o); assign q_o = 1'b0; endmodule\n"


def project(tmp_path, chip_top):
    (tmp_path / "plugin_output").mkdir()
    (tmp_path / "plugin_output/declaration.json").write_text(json.dumps({"top_module": "chip_top"}))
    rtl = tmp_path / "phase2/stage1/rtl"
    rtl.mkdir(parents=True)
    (rtl / "SOURCE_MANIFEST.json").write_text(json.dumps({"reused_ip": True}))
    (rtl / "core.sv").write_text(CORE)
    (rtl / "chip_top.sv").write_text(chip_top)
    return tmp_path


def documented():
    return {"top_module": "core", "resets": [{"name": "rst_ni", "polarity": "active_low"}],
            "top_ports": [{"name": n} for n in ("clk_i", "rst_ni", "q_o")]}


def test_first_time_wrapper_top_publishes_documented_l9_unbound(tmp_path):
    content = documented()
    assert bind_selected_interface(project(tmp_path, WRAPPER), content) == documented()


def test_bound_l9_whose_top_changes_is_still_refused(tmp_path):
    content = {**documented(), "selected_interface_binding": {"selected_source": "phase2/stage1/rtl/core.sv"}}
    with pytest.raises(ValueError, match="differs from L9"):
        bind_selected_interface(project(tmp_path, WRAPPER), content)


def test_unrelated_selected_top_is_still_refused(tmp_path):
    with pytest.raises(ValueError, match="differs from L9"):
        bind_selected_interface(project(tmp_path, PLAIN), documented())


def test_commented_instance_is_not_a_wrapper(tmp_path):
    with pytest.raises(ValueError, match="differs from L9"):
        bind_selected_interface(project(tmp_path, PLAIN.replace("assign", "// core u(.clk_i);\n assign")), documented())
