"""Unrequested aliases must not be added to a supplied interface."""
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import leaf_typo_alias_emit as L

def test_spurious_orphan_alias_not_emitted_for_verb_root(tmp_path):
    # end-to-end: a real verb-root leaf module must NOT cause an alias wrapper
    # to be written (the spurious orphan crediting #517 must not appear).
    rtl = tmp_path / "design.v"
    rtl.write_text(
        "module prim_diff_decode (\n"
        "    input clk_i,\n"
        "    input rst_ni,\n"
        "    input [1:0] diff_pi,\n"
        "    output level_o,\n"
        "    output rise_o,\n"
        "    output fall_o,\n"
        "    output event_o,\n"
        "    output sigint_o\n"
        ");\n"
        "    assign level_o = diff_pi[0];\n"
        "    assign rise_o = 1'b0;\n"
        "    assign fall_o = 1'b0;\n"
        "    assign event_o = 1'b0;\n"
        "    assign sigint_o = diff_pi[0] == diff_pi[1];\n"
        "endmodule\n")
    rc = L.main(["--rtl", str(rtl), "--leaf", "prim_diff_decode"])
    assert rc == 0
    # no spurious `prim_diff_decoder.v` orphan was written
    assert not (tmp_path / "prim_diff_decoder.v").exists()
    # only the original design.v exists
    assert sorted(p.name for p in tmp_path.glob("*.v")) == ["design.v"]

