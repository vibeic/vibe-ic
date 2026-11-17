import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from flow_native_adapters import Commands, _clock_model  # noqa: E402

DESIGNS = {
    "single": ("module unit(input clk, input rst, input d, output reg q);\n"
               "always @(posedge clk) if (rst) q <= 0; else q <= d;\nendmodule\n", True),
    "async_reset": ("module unit(input clk, input rst_n, input d, output reg q);\n"
                    "always @(posedge clk or negedge rst_n) if (!rst_n) q <= 0; else q <= d;\nendmodule\n", False),
    "clock_read_as_data": ("module unit(input clk, input d, output reg q);\n"
                           "always @(posedge clk) q <= d;\n"
                           "always @(posedge clk) clock_low: assert (!clk);\nendmodule\n", False),
    "two_clocks": ("module unit(input clk, input clk2, input d, output reg q, output reg r);\n"
                   "always @(posedge clk) q <= d;\nalways @(posedge clk2) r <= q;\nendmodule\n", False),
}


@pytest.mark.parametrize("name", sorted(DESIGNS))
def test_clock_model_follows_the_netlist(tmp_path, name):
    if not (shutil.which("sby") and shutil.which("yosys")):
        pytest.skip("Native formal tools are required")
    text, expected = DESIGNS[name]
    (tmp_path / "unit.v").write_text(text)
    deck = tmp_path / "unit.sby"
    deck.write_text("[tasks]\nprove\n\n[options]\nprove: mode prove\nmulticlock on\n\n[engines]\nabc pdr\n\n"
                    "[script]\nread_verilog -formal unit.v\nhierarchy -top unit\nproc\nflatten\nprep -top unit\n\n"
                    "[files]\nunit.v\n")
    single, reason = _clock_model(Commands(tmp_path), deck, tmp_path, "prove", tmp_path / "model")
    assert single is expected, reason
