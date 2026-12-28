"""CVC connectivity follows the installed tap extraction semantics."""
import pytest

from _cvc_pdk import normalize_cdl


TAPS = "R ptap1 R=262.8\nR ntap1 R=262.8\n"
OTHER = "R poly R=l/w*260\nR tap R=262.8\n"
CDL = "X1 g b ptap1 R=10\nX2 p n ntap1 R=12\n"


def connections(root, text):
    deck = root / "libs.tech/klayout/tech/lvs/rule_decks/tap_connections.lvs"
    deck.parent.mkdir(parents=True)
    deck.write_text(text)


def test_native_conducting_tie_models_preserve_both_nodes(tmp_path):
    connections(tmp_path, "  connect(ptap1_tie, ptap1_sub)\n  connect(ntap1_tie, ntap1_well)\n")
    netlist, models = normalize_cdl(CDL, tmp_path, TAPS + OTHER)
    assert netlist == "RX1 g b ptap1 R=10\nRX2 p n ntap1 R=12\n"
    assert models == "R ptap1 model=switch_on\nR ntap1 model=switch_on\n" + OTHER


@pytest.mark.parametrize("line", [None, "# connect(ptap1_tie, ptap1_sub)",
                                  "connect(ptap1_tie, ptap1_well)", "connect(poly_tie, poly_sub)"])
def test_resistor_name_or_comment_is_insufficient(tmp_path, line):
    if line:
        connections(tmp_path, line)
    assert normalize_cdl(CDL, tmp_path, TAPS + OTHER)[1] == TAPS + OTHER


def test_conditional_or_rated_tap_model_is_not_overridden(tmp_path):
    connections(tmp_path, "connect(ptap1_tie, ptap1_sub)\nconnect(ntap1_tie, ntap1_well)\n")
    table = "R ptap1 R=262.8 condition=(l<1u)\nR ntap1 R=262.8 Vds=1.2\n"
    assert normalize_cdl(CDL, tmp_path, table)[1] == table
