"""A number behind "at least" followed by a physical unit is a duration or a
level, not a vector population (PWM4 IC Step 109: "for at least 80 ns" was read
as 80 vectors, so a 14/14 directed case was reported short)."""
import pytest

import arith_oracle_tb_gen as aog

PWM4_STIMULUS = ("Write period 4 and duty 2 to channel 0, enable it, then drive rst_n low 13 ns "
                 "after a rising clk edge for at least 80 ns and release it halfway between rising "
                 "clk edges")


def population(text):
    return aog.declared_vector_population({"stimulus": text})


def test_pwm4_directed_reset_stimulus_states_no_population():
    assert population(PWM4_STIMULUS) is None


@pytest.mark.parametrize("text", ["at least 80 ns", "at least 2 us", "at least 2.5 us",
                                  "at least 10 MHz", "at least 3 cycles", "at least 4 clock cycles",
                                  "at least 5 V", "at least 100,000 hours"])
def test_a_number_with_a_physical_unit_is_not_a_population(text):
    assert population(text) is None


@pytest.mark.parametrize("text, count", [("at least 100 vectors", 100), ("at least 64", 64),
                                         ("≥ 10000 組", 10000), ("At least 100 samples", 100),
                                         ("at least 1000 transactions at 10 MHz", 1000),
                                         ("at least 20 sets", 20)])
def test_a_stated_count_is_still_read(text, count):
    assert population(text) == count


def test_a_percentage_is_still_refused():
    assert population("at least 95 %") is None
