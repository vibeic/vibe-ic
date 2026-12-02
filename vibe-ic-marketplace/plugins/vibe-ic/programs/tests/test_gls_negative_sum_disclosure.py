"""Steps 75/96 name the signed SDF windows that have no delayed-signal solution. When setup + hold (or recovery +
removal) of one signed check does not sum above the time precision, the simulator evaluates the negative limit as
0 and keeps the other limit (IEEE 1364-2005 15.5.1), with one warning per check. Disclosure only: no verdict,
check or limit changes here."""
import sdf_gate_sim as native
from flow_native_verification import gls_dynamic_timing

SS = "/work/run/chip__nom_ss_100C_1v60.sdf"
HOLD_ZERO = (f"SDF WARNING: {SS}:9670: signed SETUPHOLD in tb.dut._1115_ (SETUP 0.328, HOLD -0.478) does not sum "
             "above the time precision, so no delayed-signal solution exists; HOLD evaluated as 0 "
             "(IEEE 1364-2005 15.5.1)")
SETUP_ZERO = (f"SDF WARNING: {SS}:9701: signed SETUPHOLD in tb.dut.\\u(0) (SETUP -0.2, HOLD 0.15) does not sum "
              "above the time precision, so no delayed-signal solution exists; SETUP evaluated as 0 "
              "(IEEE 1364-2005 15.5.1)")
REMOVAL_ZERO = (f"SDF WARNING: {SS}:9800: signed RECREM in tb.dut._2001_ (RECOVERY 0.1, REMOVAL -0.3) does not sum "
                "above the time precision, so no delayed-signal solution exists; REMOVAL evaluated as 0 "
                "(IEEE 1364-2005 15.5.1)")
REFUSED = f"SDF ERROR: {SS}:9670: cannot annotate incomplete, ambiguous or invalid signed SETUPHOLD in tb.dut._1115_"


def test_each_warning_is_counted_by_the_limit_set_to_zero():
    transcript = "\n".join([
        "SDF WARNING: /work/tb.v:11: $sdf_annotate ignores the config_file and log_file arguments.",
        HOLD_ZERO, HOLD_ZERO.replace("_1115_", "_1116_"), SETUP_ZERO, REMOVAL_ZERO, REFUSED,
        "TCHK SUMMARY: built=4 executed=4 retained=0"])
    assert native.negative_sum_limits(transcript) == {"HOLD": 2, "REMOVAL": 1, "SETUP": 1}
    assert native.sdf_error_count(transcript) == 1


def test_no_warning_no_count():
    assert native.negative_sum_limits("") == {}
    assert native.negative_sum_limits(None) == {}
    assert native.negative_sum_limits(REFUSED + "\n") == {}
    # Only a whole warning line counts.
    assert native.negative_sum_limits(HOLD_ZERO.replace(" (IEEE 1364-2005 15.5.1)", "")) == {}


def test_the_warning_is_not_an_unmatched_or_refused_check():
    transcript = f"{HOLD_ZERO}\n{REMOVAL_ZERO}\nTCHK SUMMARY: built=2 executed=2 retained=0\n"
    coverage = gls_dynamic_timing(transcript, 0, required=True, compile_failed=False)
    assert coverage["unmatched_sdf_checks"] == 0 and coverage["status"] == "OBSERVED"


def _row(corner, bench, kinds):
    row = {"corner": corner, "testbench": bench, "status": "PASS", "sdf_errors": 0}
    if kinds:
        row["sdf_negative_sum_limits_evaluated_as_zero"] = kinds
    return row


def test_disclosure_is_per_corner_counted_once_per_corner():
    rows = [_row("nom_ss_100C_1v60", "a.v", {"HOLD": 161}), _row("nom_ss_100C_1v60", "b.v", {"HOLD": 161}),
            _row("nom_ff_100C_1v95", "a.v", {"HOLD": 160, "REMOVAL": 1}), _row("nom_tt_025C_1v80", "a.v", {})]
    metrics, detail = native.clamped_limit_disclosure(rows)
    assert metrics == {"gls_negative_sum_limits_evaluated_as_zero": 161 + 161}
    assert detail.endswith("nom_ff_100C_1v95 HOLD 160, REMOVAL 1; nom_ss_100C_1v60 HOLD 161.")
    assert "IEEE 1364-2005 15.5.1" in detail and "nom_tt" not in detail


def test_disclosure_joins_the_path_a_counts():
    path_a = {"corner": "nom_tt", "status": "PASS",
              "sdf_timing_reconciliation": {"zeroed_applied": 2, "zeroed_applied_by_kind": {"HOLD": 2}}}
    metrics, detail = native.clamped_limit_disclosure([path_a, _row("nom_ss", "a.v", {"HOLD": 3})])
    assert metrics == {"gls_hold_limits_evaluated_as_zero": 2, "gls_recovery_removal_limits_evaluated_as_zero": 0,
                       "gls_negative_sum_limits_evaluated_as_zero": 3}
    assert "nom_tt HOLD 2, RECOVERY/REMOVAL 0." in detail and detail.endswith("nom_ss HOLD 3.")


def test_no_disclosure_without_such_limits():
    assert native.clamped_limit_disclosure([_row("nom_ss", "a.v", {})]) == ({}, "")
