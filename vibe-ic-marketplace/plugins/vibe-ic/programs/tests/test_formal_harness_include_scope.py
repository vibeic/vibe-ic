"""The expert fragment belongs to a deck only when that deck includes it.

`formal_expert_properties.svh` sits in the shared `formal/` directory. A deck
whose harness never `include`s it (a second deck beside the generated one)
must not have the fragment's `@observe` bindings injected into its script,
and the fragment's properties/asserts must not be read as that deck's.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import formal_property_run as R  # noqa: E402

FRAG = R.EXPERT_PROPERTIES_SVH
FRAGMENT = """\
// @observe observed_state = dut.state
(* keep *) wire observed_state;
property p_expert_only;
    @(posedge clk) observed_state == 1'b0;
endproperty
a_expert_only: assert property (p_expert_only);
"""


def _deck(d: Path, harness_body: str) -> Path:
    d.mkdir(parents=True, exist_ok=True)
    (d / FRAG).write_text(FRAGMENT)
    (d / "formal_other.sv").write_text(
        "module formal_other(input clk);\n" + harness_body + "endmodule\n")
    sby = d / "other.sby"
    sby.write_text("[script]\n"
                   "read_verilog -formal -sv formal_other.sv\n"
                   "hierarchy -top formal_other\nproc\nflatten\n"
                   "prep -top formal_other\n\n[files]\n"
                   f"formal_other.sv\n{FRAG}\n")
    return sby


def test_a_deck_that_does_not_include_the_fragment_is_not_bound_to_it(tmp_path):
    d = tmp_path / "formal"
    sby = _deck(d, "    a_own: assert property (@(posedge clk) 1'b1);\n"
                   f'    // `include "{FRAG}"\n')
    before = sby.read_text()
    text = R._harness_texts(sby, d, None)
    assert R.parse_observers(text) == []
    assert "p_expert_only" not in R._harness_texts(None, d, d / "formal_other.sv")
    assert "p_expert_only" not in R._model_texts(sby, d, None)
    assert R._ensure_expert_observers_bound(sby, d) is False
    assert sby.read_text() == before
    assert "connect" not in sby.read_text()


def test_a_deck_that_includes_the_fragment_directly_reads_it(tmp_path):
    d = tmp_path / "formal"
    sby = _deck(d, f'`include "{FRAG}"\n')
    assert R.parse_observers(R._harness_texts(sby, d, None)) == [
        ("observed_state", "dut.state")]
    assert R._ensure_expert_observers_bound(sby, d) is True
    assert "connect -nomap -set observed_state dut.state" in sby.read_text()


def test_a_deck_that_includes_the_fragment_through_a_header_reads_it(tmp_path):
    d = tmp_path / "formal"
    sby = _deck(d, '`include "mid.svh"\n')
    (d / "mid.svh").write_text(f'`include "{FRAG}"\n')
    assert "p_expert_only" in R._harness_texts(None, d, d / "formal_other.sv")
    assert R.parse_observers(R._harness_texts(sby, d, None)) == [
        ("observed_state", "dut.state")]


def test_a_staged_fragment_runs_only_in_a_deck_that_includes_it(tmp_path):
    d = tmp_path / "formal"
    stale = _deck(d, "    a_own: assert property (@(posedge clk) 1'b1);\n")
    assert R.deck_runs_expert_fragment(stale, d) is False
    including = _deck(tmp_path / "inc", f'`include "{FRAG}"\n')
    assert R.deck_runs_expert_fragment(including, tmp_path / "inc") is True
    unstaged = tmp_path / "inc" / "unstaged.sby"
    unstaged.write_text("[script]\nread_verilog -formal -sv formal_other.sv\n\n[files]\nformal_other.sv\n")
    assert R.deck_runs_expert_fragment(unstaged, tmp_path / "inc") is False


def test_the_fragment_is_staged_only_into_a_deck_that_includes_it(tmp_path):
    d = tmp_path / "formal"
    sby = _deck(d, "    a_own: assert property (@(posedge clk) 1'b1);\n")
    sby.write_text(sby.read_text().replace(f"{FRAG}\n", ""))
    before = sby.read_text()
    assert R._ensure_expert_fragment_staged(sby, d) is False
    assert sby.read_text() == before


def test_a_macro_or_inline_include_keeps_the_fragment_assume_visible(tmp_path):
    d = tmp_path / "formal"
    sby = _deck(d, f'`define FR "{FRAG}"\n`include `FR\n')
    (d / FRAG).write_text(FRAGMENT + "always @* assume (observed_state == 1'b0);\n")
    assert R.foreign_assumptions(R._model_texts(sby, d, None))
    inline = tmp_path / "inline"
    sby = _deck(inline, "")
    (inline / FRAG).write_text(FRAGMENT + "always @* assume (observed_state == 1'b0);\n")
    sby.write_text(sby.read_text() + f'\n[file formal_inline.sv]\nmodule m;\n`include "{FRAG}"\nendmodule\n')
    assert R.foreign_assumptions(R._model_texts(sby, inline, None))


def test_only_a_literal_include_counts_the_fragment_for_the_contract_count(tmp_path):
    d = tmp_path / "formal"
    _deck(d, f'`define FR "{FRAG}"\n`include `FR\n')
    harness = d / "formal_other.sv"
    assert R._includes_expert_fragment([harness], d) is True
    assert R._includes_expert_fragment([harness], d, macro=False) is False
    (d / "formal_lit.sv").write_text(f'module m;\n`include "{FRAG}"\nendmodule\n')
    assert R._includes_expert_fragment([d / "formal_lit.sv"], d, macro=False) is True
