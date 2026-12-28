"""Clock mapping and measured interface arcs of a routed analog hard macro."""
import pytest

import ip_release_docs_gen as release


def test_delivered_clock_is_bound_by_position_and_uses_threshold_slew():
    deck = """* clock is connected to another node
v_other clk 0 pulse(0 1 0 1n 1n 5n 12n)
v_drive drive 0 pulse(0 1 5n 1n 2n 10n 40n)
xdut drive out unit
"""
    assert release._delivered_clock(deck, ["clk", "data"], "clk") == pytest.approx((40, .6, 1.2))
    with pytest.raises(ValueError):
        release._delivered_clock(deck.replace("v_drive drive", "v_drive away"), ["clk", "data"], "clk")


def test_only_complete_edge_arcs_connect_output_to_clock(tmp_path):
    lib = tmp_path / "unit.lib"
    lib.write_text("""library (unit) {
      cell (unit) {
        pin (a) { direction : output;
          timing () { timing_type : falling_edge; related_pin : "clk";
            cell_rise (scalar) { values ("1"); }
            cell_fall (scalar) { values ("2"); }
          }
        }
        pin (b) { direction : output;
          timing () { timing_type : falling_edge; related_pin : "clk";
            cell_fall (scalar) { values ("2"); }
          }
        }
      }
    }""")
    assert release._edge_arcs(tmp_path, "unit", lib) == {("clk", "a", "falling_edge")}
