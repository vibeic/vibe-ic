"""The A3 device-VDS rail cards must be cards ngspice can answer.

MEASURED (vibeic-eda 0.5.9, ngspice-47, jobs lp-ngspice-meas-repro-059-cl / -r2):
- a `.control` `meas tran X max v(a,b)` answers `no such vector as 'v(a,b)'` whether or not
  both nodes are saved; the A07 delta-sigma deck carried 469 such cards and none ever measured;
- the deck's `.save` is derived before these cards are written, so their nodes were not retained;
- one of those failures, on an 85-character name, overflowed ngspice's 100-byte error buffer and
  aborted the whole run after its transient (SIGABRT, "stack smashing detected").
The cards now measure a `let` difference of two single-node vectors, and the nodes they read are
added to the deck's `.save`. A node that still cannot be read is named NOT_MEASURED by
`tran_rail_report`, never dropped.
"""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import analog_a3_netlist_emit as a3                 # noqa: E402
import analog_a7_post_layout_emit as a7             # noqa: E402
import analog_resolution_stimulus as rs             # noqa: E402

NETLIST = ".subckt unit d s vdd\nXM1 d vdd s s sg13_lv_nmos\nXM2 vdd vdd d d sg13_lv_pmos\nXM3 s vdd 0 0 sg13_lv_nmos\n.ends unit\n"


def _devices(*rows):
    return {'devices': [{'metric': m, 'positive': p, 'negative': n} for m, p, n in rows]}


def test_two_node_form_is_never_emitted_and_every_card_reads_a_let_vector(monkeypatch):
    monkeypatch.setattr(a3, 'pdk_rail_screen', lambda sp, tb: _devices(
        ('vds_xm1', 'xdut.d', 'xdut.s'), ('vds_xm3', 'xdut.s', '0'), ('vds_xm2', 'vdd', 'xdut.d')))
    tb = "xdut a b vdd unit\n.save v(bit_out)\n.control\ntran 1n 10n\nquit\n.endc\n.end\n"
    deck = a3.pdk_rail_measurements(NETLIST, tb)
    assert not re.search(r"v\([^)]*,[^)]*\)", deck)
    assert 'let railx_vds_probe_1 = v(xdut.d)-v(xdut.s)' in deck
    assert 'let railx_vds_probe_2 = v(xdut.s)' in deck
    assert 'let railx_vds_probe_3 = v(vdd)-v(xdut.d)' in deck
    for index, metric in enumerate(('vds_xm1', 'vds_xm3', 'vds_xm2'), 1):
        vector = f'railx_vds_probe_{index}'
        let = deck.index(f'let {vector} =')
        meas = deck.index(f'meas tran railx_max_{metric} max {vector}')
        unlet = deck.index(f'unlet {vector}')
        assert let < meas < unlet < deck.index('quit')
    # the card population tran_rail_report grades is unchanged
    assert sorted(a3.rail_meas_nodes_requested(deck)) == ['vds_xm1', 'vds_xm2', 'vds_xm3']


def test_the_nodes_the_cards_read_are_added_to_the_decks_save(monkeypatch):
    monkeypatch.setattr(a3, 'pdk_rail_screen', lambda sp, tb: _devices(
        ('vds_xm1', 'xdut.d', 'xdut.s'), ('vds_xm2', 'vdd', 'xdut.d')))
    tb = "xdut a b vdd unit\n.save v(bit_out) v(xdut.d)\n.control\ntran 1n 10n\nquit\n.endc\n.end\n"
    deck = a3.pdk_rail_measurements(NETLIST, tb)
    saves = [ln for ln in deck.splitlines() if ln.startswith('.save')]
    assert saves == ['.save v(bit_out) v(xdut.d) v(xdut.s) v(vdd)']


def test_a_deck_without_save_keeps_everything_and_gets_no_save(monkeypatch):
    monkeypatch.setattr(a3, 'pdk_rail_screen', lambda sp, tb: _devices(('vds_xm1', 'xdut.d', 'xdut.s')))
    tb = "xdut a b vdd unit\n.control\ntran 1n 10n\nquit\n.endc\n.end\n"
    deck = a3.pdk_rail_measurements(NETLIST, tb)
    assert '.save' not in deck and 'let railx_vds_probe_1' in deck


def test_an_unanswered_vds_card_is_named_not_measured():
    report = a3.tran_rail_report('railx_max_vds_xm1 = 0.9\n', 1.2, ['vds_xm1', 'vds_xm2'],
                                 device_limits=[{'metric': 'vds_xm1'}, {'metric': 'vds_xm2'}])
    assert report['invariant'] == 'NOT_MEASURED_INCOMPLETE'
    assert report['nodes_not_measured'] == ['vds_xm2']


def test_the_graded_deck_drops_the_rail_lets_with_the_rail_cards():
    deck = (".save v(bit_out) v(xdut.d) v(xdut.s)\n.control\ntran 5n 1u\n"
            "let railx_vds_probe_1 = v(xdut.d)-v(xdut.s)\n"
            "meas tran railx_max_vds_xm1 max railx_vds_probe_1\n"
            "unlet railx_vds_probe_1\n"
            "let railx_user = v(bit_out) * 2\n"
            "meas tran level max railx_user\n"
            "wrdata out.wrdata v(bit_out)\n.endc\n.end\n")
    out, _ = rs.graded_deck(deck)
    assert 'railx_vds_probe_1' not in out and 'railx_max_vds_xm1' not in out
    assert '.save v(bit_out)' in out
    assert 'let railx_user = v(bit_out) * 2' in out
    assert 'meas tran level max railx_user' in out


@pytest.mark.skipif(not shutil.which('ngspice'), reason='native ngspice required')
def test_native_ngspice_answers_every_card_on_a_restricted_save(tmp_path, monkeypatch):
    """The emitted cards, on a deck whose `.save` names only the output, run in the real simulator:
    every VDS card is answered with the right value and no card fails."""
    long_a = 'n_conversion_feedback_transfer_bar'
    long_b = 'n_conversion_feedback_transfer_series'
    monkeypatch.setattr(a3, 'pdk_rail_screen', lambda sp, tb: _devices(
        ('vds_xmn_conversion_feedback_transfer_a', f'xdut.{long_a}', f'xdut.{long_b}'),
        ('vds_xmn_tail', f'xdut.{long_b}', '0'),
        ('vds_xmp_load', 'vdd', f'xdut.{long_a}')))
    circuit = ("* native vds rail cards\n"
               f".subckt blk a vdd\nr1 a {long_a} 1k\nr2 {long_a} {long_b} 1k\nr3 {long_b} 0 1k\n.ends\n"
               "vdd vdd 0 1.2\nvin in 0 dc 0.9\nxdut in vdd blk\n.save v(in)\n"
               ".control\ntran 10n 1u\nquit\n.endc\n.end\n")
    deck = a3.pdk_rail_measurements('', circuit)
    (tmp_path / 'tb.sp').write_text(deck)
    run = subprocess.run(['ngspice', '-b', 'tb.sp'], cwd=tmp_path, capture_output=True, text=True)
    out = run.stdout + run.stderr
    assert run.returncode == 0, out
    assert 'failed!' not in out and 'no such vector' not in out, out
    report = a3.tran_rail_report(out, 1.2, a3.rail_meas_nodes_requested(deck),
                                 device_limits=[{'metric': m} for m in (
                                     'vds_xmn_conversion_feedback_transfer_a', 'vds_xmn_tail', 'vds_xmp_load')])
    assert report['invariant'] == 'CHECKED', report
    obs = report['device_observations']
    assert obs['vds_xmn_conversion_feedback_transfer_a'] == pytest.approx(0.3, rel=1e-3)
    assert obs['vds_xmn_tail'] == pytest.approx(0.3, rel=1e-3)
    assert obs['vds_xmp_load'] == pytest.approx(0.6, rel=1e-3)


def test_post_layout_remaps_quoted_nodes_and_removes_measure_of_an_absent_vector():
    deck = ('xdut in out blk\n.save v(xdut.d[3]) v(xdut.in-)\n.control\n'
            'let railx_vds_probe_1 = v("xdut.d[3]")-v("xdut.in-")\n'
            'meas tran railx_max_vds_xm1 max railx_vds_probe_1\n'
            'unlet railx_vds_probe_1\n.endc\n')
    remapped, dropped = a7.remap_probes(deck, "blk", {"in", "out"}, {"d[3]", "in-"}, {})
    assert 'v("xdut.xrcx.d[3]")-v("xdut.xrcx.in-")' in remapped
    assert dropped == {}
    remapped, dropped = a7.remap_probes(deck, "blk", {"in", "out"}, {"d[3]"}, {})
    assert "xdut.in-" in dropped["railx_max_vds_xm1"]
    assert not any(line.startswith(("let ", "meas ", "unlet ")) for line in remapped.splitlines())


@pytest.mark.parametrize(("retained", "collision_is_measurement"), [
    ("let useful = max(v(railx_max_vds_m1))\n", False),
    ("meas tran railx_max_vds_m1 max v(out)\n"
     "let useful = railx_max_vds_m1 * 2\n", True),
])
def test_absent_post_layout_vds_group_preserves_same_name_consumers(
        retained, collision_is_measurement):
    deck = ("xamp in out stage\nVkeep railx_max_vds_m1 0 0.7\n"
            ".save v(railx_max_vds_m1)\n.control\n"
            "let railx_vds_probe_1 = v(xamp.absent)-v(out)\n"
            "meas tran railx_max_vds_m1 max railx_vds_probe_1\n"
            "unlet railx_vds_probe_1\n"
            + retained + "echo MEAS useful= $&useful\n.endc\n")
    remapped, dropped = a7.remap_probes(deck, "stage", {"in", "out"}, set(), {"out": "out"})
    assert "\n" + retained + "echo MEAS useful= $&useful\n" in remapped
    assert all(not line.startswith(("let railx_vds_probe_", "unlet railx_vds_probe_"))
               for line in remapped.splitlines())
    assert "\nmeas tran railx_max_vds_m1 max railx_vds_probe_1\n" not in remapped
    if collision_is_measurement:
        assert not dropped
        rows = a7.compare({"railx_max_vds_m1": 0.7}, {"railx_max_vds_m1": 0.7},
                          "rcx", dropped)
        assert [row["metric"] for row in rows] == ["railx_max_vds_m1"]
    else:
        assert set(dropped) == {"railx_max_vds_m1"}


@pytest.mark.skipif(not shutil.which('ngspice'), reason='native ngspice required')
def test_native_quoted_nodes_and_long_missing_card_preserve_later_measurement(tmp_path, monkeypatch):
    import analog_real_corner_sweep as sweep

    long_label = "vds_" + "long_instance_" * 10
    monkeypatch.setattr(a3, "pdk_rail_screen", lambda sp, tb: _devices(
        (long_label, "xdut.absent", "0"),
        ("vds_dollar", "xdut.n$x", "0"),
        ("vds_d", "xdut.d[3]", "0"),
        ("vds_tail", "xdut.in-", "0")))
    circuit = ("* native literal nodes and missing long label\n"
               ".subckt blk a\n"
               "vd d[3] 0 0.3\nvn in- 0 0.6\nvx n$x 0 0.9\n"
               "r1 a 0 1k\n.ends\nvin in 0 1\nxdut in blk\n"
               ".save v(in) $ retain input\n"
               ".control\ntran 10n 1u\nquit\n.endc\n.end\n")
    deck = a3.pdk_rail_measurements("", circuit)
    assert 'v("xdut.d[3]")' in deck and 'v("xdut.in-")' in deck
    assert 'v(xdut.d[3]) v(xdut.in-) $ retain input' in deck
    assert "* railx_max_vds_dollar: unsupported control probe xdut.n$x" in deck
    (tmp_path / "tb.sp").write_text(deck)
    run = subprocess.run(["ngspice", "-b", "tb.sp"], cwd=tmp_path, capture_output=True, text=True)
    log = run.stdout + run.stderr
    assert run.returncode == 0, log
    values = sweep.native_meas_rows(log)
    assert values["railx_max_vds_d"] == pytest.approx(0.3)
    assert values["railx_max_vds_tail"] == pytest.approx(0.6)
    assert f"railx_max_{long_label}" not in values
    assert "railx_max_vds_dollar" not in values



def test_graded_deck_preserves_authored_alias_used_by_retained_measurement():
    deck = (".save v(bit_out)\n.control\ntran 1n 1u\n"
            "let railx_vds_probe_1 = v(bit_out)\n"
            "meas tran railx_max_vds_manual max railx_vds_probe_1\n"
            "meas tran level max railx_vds_probe_1\n"
            "wrdata wave.dat v(bit_out)\n"
            "unlet railx_vds_probe_1\n.endc\n")
    graded, _ = rs.graded_deck(deck)
    assert graded == deck.replace("meas tran railx_max_vds_manual max railx_vds_probe_1\n", "")


def test_extracted_deck_preserves_measurement_of_redefined_alias():
    deck = ("xamp in out stage\n.control\ntran 1n 1u\n"
            "let railx_vds_probe_1 = v(xamp.absent)\n"
            "let railx_vds_probe_1 = v(out)\n"
            "meas tran railx_max_vds_manual max railx_vds_probe_1\n"
            "unlet railx_vds_probe_1\n.endc\n")
    extracted, dropped = a7.remap_probes(deck, "stage", {"in", "out"}, set(), {})
    assert extracted == deck.replace(
        "let railx_vds_probe_1 = v(xamp.absent)",
        "* A7: net absent after extraction: let railx_vds_probe_1 = v(xamp.absent)")
    assert set(dropped) == {"railx_vds_probe_1"}


@pytest.mark.parametrize("extra", [
    "meas tran level max RAILX_VDS_PROBE_1\n",
    "let railx_vds_probe_1 = v(out)\n",
    ".endc\n.control\n",
])
def test_span_preserves_full_stop_for_a_shared_redefined_or_unpaired_alias(extra):
    deck = ("xdut in out blk\n.control\ntran 1n 1u\n"
            "meas tran sample find v(out) at=10n\n"
            "let railx_vds_probe_1 = v(xdut.absent)-v(out)\n"
            "meas tran railx_max_vds_xm1 max railx_vds_probe_1\n"
            + extra + "unlet railx_vds_probe_1\n.endc\n")
    span = a7.measurement_span(deck)
    assert span["stop_s"] == span["declared_stop_s"]
    assert {hold["card"] for hold in span["holds_declared_record"]} == {"railx_vds_probe_1"}


def test_span_treats_an_isolated_pointwise_probe_like_the_original_measure():
    deck = ("xdut in out blk\n.control\ntran 1n 1u\n"
            "meas tran sample find v(out) at=10n\n"
            "let railx_vds_probe_1 = v(xdut.internal)-v(out)\n"
            "meas tran railx_max_vds_xm1 max railx_vds_probe_1\n"
            "unlet railx_vds_probe_1\n.endc\n")
    assert a7.measurement_span(deck) == a7.measurement_span(
        deck.replace("let railx_vds_probe_1 = v(xdut.internal)-v(out)\n", "")
        .replace("unlet railx_vds_probe_1\n", "")
        .replace("max railx_vds_probe_1", "max v(xdut.internal,out)"))
