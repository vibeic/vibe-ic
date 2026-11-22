"""The per-block power table only regroups OpenSTA's own per-instance power."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import power_blocks


def test_register_bus_name_drops_bit_indices():
    assert power_blocks._register_name("u_core.block_words[3][5]") == "u_core.block_words"
    assert power_blocks._register_name("\\u_core/state [2]") == "\\u_core/state"
    assert power_blocks._register_name("u_core.a") == "u_core.a"


def test_table_sums_opensta_instance_power_by_block(tmp_path):
    power = [{"name": n, "internal": 0, "switching": 0, "leakage": 0, "total": w} for n, w in
             [("clkbuf_1", 3e-3), ("pad_0", 2e-3), ("ff_0", 1e-3), ("ff_1", 1e-3), ("ff_2", 0.5e-3), ("and_0", 0.5e-3)]]
    (tmp_path / "instances.json").write_text(json.dumps(power))
    (tmp_path / "instances.tsv").write_text("\n".join([
        "clkbuf_1\tclkbuf_4\tclock\tclk_leaf", "pad_0\tiopad\tmacro\tcore_a",
        "ff_0\tdfxtp_1\tregister\tu.blk[0][1]", "ff_1\tdfxtp_1\tregister\tu.blk[1][0]",
        "ff_2\tdfxtp_1\tregister\tu.state[0]", "and_0\tand2_1\tother\tn1", "absent\tand2_1\tother\tn2"]) + "\n")
    written = power_blocks.write(tmp_path, tmp_path / "instances.json", tmp_path / "instances.tsv")
    result = json.loads((tmp_path / power_blocks.TABLE_JSON).read_text())
    blocks = {row["block"]: row for row in result["blocks"]}
    assert blocks["clock network"]["total_w"] == 3e-3
    assert blocks["macros and pads"]["cells"] == 1
    assert blocks["register u.blk"]["cells"] == 2 and abs(blocks["register u.blk"]["total_w"] - 2e-3) < 1e-12
    assert blocks["register u.state"]["cells"] == 1
    assert blocks["combinational"]["cells"] == 1
    assert abs(result["total_w"] - 8e-3) < 1e-12
    assert [p.name for p in written] == [power_blocks.TABLE_JSON, power_blocks.TABLE_MD]
    assert "| clock network | 1 | 3.000 | 37.5 |" in (tmp_path / power_blocks.TABLE_MD).read_text()


def test_missing_inputs_write_nothing(tmp_path):
    assert power_blocks.write(tmp_path, tmp_path / "none.json", tmp_path / "none.tsv") == []


def test_a_partial_instance_list_writes_no_table(tmp_path):
    """An aborted Tcl loop leaves a short list; a table from it would understate every block."""
    (tmp_path / "instances.json").write_text(json.dumps([
        {"name": n, "internal": 0, "switching": 0, "leakage": 0, "total": 1e-3} for n in ("a", "b")]))
    (tmp_path / "instances.tsv").write_text("a\tcell\tother\tn\n")
    import pytest
    with pytest.raises(ValueError):
        power_blocks.write(tmp_path, tmp_path / "instances.json", tmp_path / "instances.tsv")
    assert not (tmp_path / power_blocks.TABLE_JSON).exists()
