"""A scoped native proof retains the original failed task and its input model."""
import json
import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


@pytest.mark.parametrize("target", ["Good", "Missing"])
def test_native_projection_cannot_clear_an_original_failure(tmp_path, target):
    if any(shutil.which(tool) is None for tool in ("yosys", "sby")):
        from _tool_probes import skip_not_verified
        skip_not_verified("native projection needs yosys/sby", "Run in the pinned EDA image")
    from flow_native_adapters import Commands, formal

    rtl = tmp_path / "fixture.sv"
    rtl.write_text("""module fixture(input clk);
  reg valid = 0;
  reg q = 0;
  always @(posedge clk) begin
    valid <= 1;
    q <= !q;
    if (valid) begin
      Good: assert(q != $past(q));
      Bad: assert(q == $past(q));
    end
  end
endmodule
""")
    deck = tmp_path / "fixture.sby"
    deck.write_text(f"""[tasks]
all_prove all
all_bmc all
one_prove one
one_bmc one

[options]
all_prove: mode prove
all_bmc: mode bmc
one_prove: mode prove
one_bmc: mode bmc
depth 8
timeout 60
multiclock on
aigsmt none

[engines]
all_prove: abc pdr
all_bmc: abc bmc3
one_prove: abc pdr
one_bmc: abc bmc3

[script]
read_verilog -formal -sv fixture.sv
prep -top fixture
one: select -module fixture
one: select -assert-count 1 c:{target}
one: select t:$check t:$assert %u c:{target} %d
one: chformal -assert -remove
one: select *
one: chformal -cover -remove
one: opt_clean -purge
one: prep -top fixture

[files]
{rtl}
""")
    directory = tmp_path / "native"
    directory.mkdir()
    result = formal(tmp_path, directory, {"top": "fixture", "properties": [str(deck)]}, Commands(directory))
    rows = {r["name"]: r for r in result["native_steps"] if r["name"].startswith("SymbiYosys.")}
    assert rows["SymbiYosys.all_prove"]["status"] == "FAIL", result
    assert rows["SymbiYosys.all_bmc"]["status"] == "FAIL", result
    expected = "PASS" if target == "Good" else "NOT_MEASURED"
    assert rows["SymbiYosys.one_prove"]["status"] == expected, result
    assert rows["SymbiYosys.one_bmc"]["status"] == expected, result
    assert result["exit_code"] != 0, result
    if target == "Good":
        assert result["metrics"]["unproved_required_properties"] == 1, result
        ywa = json.loads((directory / "proof_1_3/model/design_aiger.ywa").read_text())
        assert ywa["asserts"] == [["\\Good"]], ywa
        assert ywa["assumes"] == [], ywa
