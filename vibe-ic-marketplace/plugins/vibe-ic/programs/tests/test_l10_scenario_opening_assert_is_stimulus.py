"""A scenario that opens with "Assert reset ..." keeps its L10 row.

PWM4 L7_TEST_DEBUG.md:3 "Reset and release" and :8 "Reset during traffic" start
with the stimulus verb "Assert" (drive reset). The stimulus/expected splitter
took that word as the expected-result keyword at offset 0, so the stimulus was
empty and both stated scenarios were refused (SCENARIO_STIMULUS_NOT_STATED).
The expected result is the next keyword ("expect ..."). Exact input text.
"""
import json

import phase1_doc_one_shot_runner as producer

PWM4_L7 = """# PWM4 verification plan

- **Reset and release**: Assert reset with the system clock stopped, wait 40 ns and expect all outputs low. Release reset under the timing above, run the system clock and expect outputs to remain low without writes.
- **Four independent channels**: Configure distinct period/duty pairs through complete SPI frames, enable all channels and check each output's high count and period over repeated complete cycles.
- **Boundary adoption**: While a channel is running, change duty and period through SPI. Expect the old pulse and period to finish and the new configuration to start at a period boundary. Change enable in a running period and expect boundary adoption.
- **Register isolation and malformed transfers**: Write each channel independently. Issue read-bit-clear commands, unmapped addresses, short frames and overlong frames. Expect existing waveforms to remain unchanged.
- **Numeric boundaries**: Exercise period 0, 1, 2 and 65535; duty 0, 1, period-1, period and 65535; all enable masks; and deterministic varied 16-bit period/duty payloads. Check all four outputs against the specified count rule.
- **Reset during traffic**: Assert reset while PWM is active and during a partial SPI frame. Expect settled outputs low, no retained configuration after release and correct acceptance of the next complete frame.
"""


def _emit(tmp_path, text):
    result = producer.gen_l10_test_cases(tmp_path, {"L7_TEST_DEBUG.md": text}, {})
    return json.loads(result.path.read_text())


def test_pwm4_reset_scenarios_reach_l10(tmp_path):
    doc = _emit(tmp_path, PWM4_L7)
    rows = {c["name"]: c for c in doc["test_cases"]}
    assert list(rows) == ["reset_and_release", "four_independent_channels",
                          "boundary_adoption",
                          "register_isolation_and_malformed_transfers",
                          "numeric_boundaries", "reset_during_traffic"]
    assert rows["reset_and_release"]["stimulus"] == (
        "Assert reset with the system clock stopped, wait 40 ns")
    assert rows["reset_and_release"]["expected"].startswith("all outputs low.")
    assert rows["reset_during_traffic"]["stimulus"] == (
        "Assert reset while PWM is active and during a partial SPI frame")
    assert rows["reset_during_traffic"]["expected"] == (
        "settled outputs low, no retained configuration after release and "
        "correct acceptance of the next complete frame.")
    assert not doc["verification_intent_refusals"]


def test_an_opening_keyword_with_no_later_one_stays_refused(tmp_path):
    doc = _emit(tmp_path, "# Plan\n\n- **probe**: Assert reset and hold it.\n")
    assert doc["test_cases"] == []
    assert [r["reason_code"] for r in doc["verification_intent_refusals"]] == [
        "SCENARIO_STIMULUS_NOT_STATED"]


def test_a_keyword_after_a_stimulus_is_unchanged(tmp_path):
    doc = _emit(tmp_path, "# Plan\n\n- **probe**: Write 1 to x and check y == 1. "
                          "Then expect z low.\n")
    (row,) = doc["test_cases"]
    assert row["stimulus"] == "Write 1 to x"
    assert row["expected"] == "y == 1. Then expect z low."
