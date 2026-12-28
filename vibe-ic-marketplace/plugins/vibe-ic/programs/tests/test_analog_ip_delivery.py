"""Clock mapping and measured interface arcs of a routed analog hard macro."""
import pytest

import ip_release_docs_gen as release


def test_delivered_clock_is_bound_by_position_and_uses_threshold_slew():
    deck = """* clock is connected to another node
v_other clk 0 pulse(0 1 0 1n 1n 5n 12n)
v_drive drive 0 pulse(0 1 5n 1n 2n 10n 40n)
xdut clk other helper
XU drive out unit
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


def test_missing_measured_output_is_not_a_smaller_interface():
    with pytest.raises(ValueError):
        release._required_arcs("ck", ["a", "b"], {("ck", "a", "falling_edge")})
    assert release._required_arcs(None, [], set()) == set()


def test_changed_clock_period_is_not_the_characterized_period():
    deck = """v_drive drive 0 pulse(0 1 0 1n 1n 8n 20n)
V_A8_clock_pin drive inside 0
"""
    release._check_period(deck, 20)
    with pytest.raises(ValueError):
        release._check_period(deck, 40)
