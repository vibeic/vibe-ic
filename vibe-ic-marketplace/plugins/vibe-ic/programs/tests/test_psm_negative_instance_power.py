"""An older PSM fork refuses OpenSTA's negative instance power: that solve is NOT_MEASURED.

OpenSTA reports a negative instance_power when a cell's Liberty internal energy
is negative. Upstream PSM uses that value unchanged (getInstancePower) and
vibeic/OpenROAD e470397cb8 accepts it as an override; the earlier fork in image
0.5.3 stops with PSM-0183. That is a tool limit, not a measured IR violation.
"""
from subprocess import CalledProcessError
from types import SimpleNamespace

import pytest
from librelane.steps import StepException

from psm_activity_current import run_psm_subprocess

REFUSAL = ("[ERROR PSM-0183] Instance power must be finite, non-negative, and within "
           "the float range: {}.\nPSM-0183\n    while executing\n"
           "\"psm::set_inst_power $inst $corner $power\"\n    invoked from within\n"
           "\"set_pdnsim_inst_power -inst _0689_ -power {}\"\n")


def outcome_of(tmp_path, log_text, *, raises=False):
    log = tmp_path / "vibeic-windowedtransientir.log"
    log.write_text("Annotated 4085 pin activities.\n" + log_text)
    step = SimpleNamespace(get_log_path=lambda: str(log))

    def run(cmd, *args, **kwargs):
        if raises:
            raise CalledProcessError(1, cmd)
        return {"returncode": 1, "log_path": str(log)}

    return run_psm_subprocess(step, run, ["openroad", "-exit", "transient_ir.tcl"], log_to=str(log))


@pytest.mark.parametrize("raises", [False, True])
def test_negative_finite_power_refusal_is_not_measured_and_names_the_instance(tmp_path, raises):
    value = "-5.644363795798135e-11"
    with pytest.raises(StepException, match=r"^NOT_MEASURED: \[ERROR PSM-0183\].*for _0689_.*e470397cb8"):
        outcome_of(tmp_path, REFUSAL.format(value, value), raises=raises)


@pytest.mark.parametrize("value", ["nan", "inf", "3.4e+39", "abc"])
def test_other_power_refusals_stay_tool_failures(tmp_path, value):
    outcome = outcome_of(tmp_path, REFUSAL.format(value, value))
    assert outcome["returncode"] == 1


def test_negative_refusal_must_be_the_final_error(tmp_path):
    value = "-1e-12"
    outcome = outcome_of(tmp_path, REFUSAL.format(value, value) + "[ERROR PSM-0069] Other failure.\n")
    assert outcome["returncode"] == 1
