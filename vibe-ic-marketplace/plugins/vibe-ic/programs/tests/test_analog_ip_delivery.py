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


def test_missing_abstract_preserves_existing_library_and_metrics(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from librelane.common import Path
    from librelane.state import State
    import flow_native_analog_die as die

    monkeypatch.setattr(die, "this_run_implementation", lambda project: (None, {}))
    odb = tmp_path / "unit.odb"
    odb.touch()
    lib = tmp_path / "unit.lib"
    lib.touch()
    state = State({"odb": Path(odb), "lib": {"typ": Path(lib)}}, metrics={"count": 13})
    calls = []

    def invoke(argv, *, input_text):
        calls.append(argv[0])
        assert "write_abstract_lef" in input_text
        (tmp_path / "unit.lef").touch()
        return SimpleNamespace(returncode=0)

    derived = release._analog_top_views(tmp_path, tmp_path, state, {"DESIGN_NAME": "unit"},
                                         SimpleNamespace(run=invoke))
    assert calls == ["openroad"]
    assert derived["lib"] == state["lib"] and derived.metrics["count"] == 13
    assert not state.get("lef") and str(derived["lef"]) == str(tmp_path / "unit.lef")
