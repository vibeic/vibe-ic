"""Steps 75/96 disclose, per corner, the HOLD and RECOVERY/REMOVAL limits the simulator evaluated as 0 because
the SDF value is negative (Path A). Disclosure only: no verdict, check or limit changes."""
from types import SimpleNamespace

import sdf_gate_sim as native

FAMILY = "gf180mcu_fd_sc_mcu7t5v0"
SETUP = "(SETUP (COND ENABLE === 1'b1 (posedge D)) (posedge CLK) (0.080:0.081:0.082))"
HOLD = "(HOLD (COND ENABLE === 1'b1 (posedge D)) (posedge CLK) (-1:-2:-3))"
WIDTH = "(WIDTH (posedge CLK) (0.040:0.041:0.042))"


def deck(records):
    return (f'(DELAYFILE (DESIGN "chip")\n (CELL (CELLTYPE "{FAMILY}__dffq_1") '
            f'(INSTANCE block/u\\(0\\))\n (TIMINGCHECK\n{records}\n)))\n')


def _annotated(tmp_path, records):
    raw = tmp_path / "chip__nom_tt.sdf"
    raw.write_text(deck(records))
    sdf, inventory = native.prepare_sdf_annotation(raw, tmp_path / "run" / raw.name, {}, top="chip",
        cells={FAMILY + "__dffq_1"}, corner="nom_tt", mtm="TYPICAL")
    return sdf, inventory


def test_reconciliation_counts_zeroed_limits_by_kind(tmp_path):
    sdf, inventory = _annotated(tmp_path, HOLD + "\n" + WIDTH)
    hold, width = [row["line"] for row in inventory["timing_checks"]]
    signed = sdf.with_suffix(".signed.sdf")
    probe = ("SDF WARNING: /work/annotated_tb.v:11: $sdf_annotate ignores the config_file and log_file arguments.\n"
             f"TCHK SUMMARY: built=3 executed=1 retained=0\nSDF INFO: {signed}:{hold}: HOLD D -> CLK limit 0\n"
             f"SDF INFO: {signed}:{width}: WIDTH CLK limit 40\nSDF INFO: {signed}:{width}: WIDTH CLK limit 40\n"
             f"SDF ERROR: {signed}:{hold}: negative HOLD limit on standalone HOLD in tb.dut.block.u(0); using zero.\n"
             "FLOW_SDF_ANNOTATION_COMPLETE\n")
    issue, binding = native.sdf_split_binding(lambda argv: SimpleNamespace(returncode=0, stdout=probe, stderr=""),
        sdf, "TYPICAL", inventory, vvp="vvp", binary=tmp_path / "sim.vvp", scope_root="tb.dut")
    assert not issue
    transcript = (f"TCHK SUMMARY: built=3 executed=1 retained=0\nSDF INFO: {sdf}:{hold}: HOLD D -> CLK limit 0\n"
                  f"SDF INFO: {sdf}:{width}: WIDTH CLK limit 40\nSDF INFO: {sdf}:{width}: WIDTH CLK limit 40\n")
    row = {}
    assert not native.sdf_split_annotation_issue(sdf, "TYPICAL", transcript, inventory, binding, row=row)
    counts = row["sdf_timing_reconciliation"]
    assert counts["zeroed_applied"] == 1
    assert counts["zeroed_applied_by_kind"] == {"HOLD": 1}


def test_positive_only_deck_reports_no_zeroed_kind(tmp_path):
    sdf, inventory = _annotated(tmp_path, SETUP)
    line = inventory["timing_checks"][0]["line"]
    row = {}
    transcript = f"SDF INFO: {sdf}:{line}: SETUP D -> CLK limit 30\nTCHK SUMMARY: built=1 executed=1 retained=0"
    assert not native.sdf_split_annotation_issue(sdf, "TYPICAL", transcript, inventory, None, row=row)
    assert row["sdf_timing_reconciliation"]["zeroed_applied_by_kind"] == {}


def _row(corner, bench, kinds):
    return {"corner": corner, "testbench": bench, "status": "PASS",
            "sdf_timing_reconciliation": {"zeroed_applied": sum(kinds.values()), "zeroed_applied_by_kind": kinds}}


def test_disclosure_is_per_corner_counted_once_per_corner():
    tt = {"HOLD": 4836, "RECOVERY": 1600}
    ff = {"HOLD": 4048, "RECOVERY": 1440, "REMOVAL": 2}
    rows = [_row("nom_tt", "a.v", tt), _row("nom_tt", "b.v", tt), _row("max_ff", "a.v", ff)]
    metrics, detail = native.clamped_limit_disclosure(rows)
    assert metrics == {"gls_hold_limits_evaluated_as_zero": 4836 + 4048,
                       "gls_recovery_removal_limits_evaluated_as_zero": 1600 + 1442}
    assert "max_ff HOLD 4048, RECOVERY/REMOVAL 1442; nom_tt HOLD 4836, RECOVERY/REMOVAL 1600." in detail
    assert "cannot fire" in detail


def test_no_disclosure_without_negative_limits():
    assert native.clamped_limit_disclosure([]) == ({}, "")
    assert native.clamped_limit_disclosure([{"corner": "nom_tt", "status": "PASS"}]) == ({}, "")
    assert native.clamped_limit_disclosure([_row("nom_tt", "a.v", {})]) == ({}, "")
    # SETUP only is not a hold/recovery disclosure
    assert native.clamped_limit_disclosure([_row("nom_tt", "a.v", {"SETUP": 3})]) == ({}, "")
