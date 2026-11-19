import pytest

import scan_mode_power as smp

VCD = """$timescale 1ps $end
$scope module tb $end
$scope module dut $end
$var wire 1 ! se $end
$var wire 1 " clk $end
$upscope $end
$upscope $end
$enddefinitions $end
#0
1!
0"
#1000
1"
#4000
0!
#5000
1!
#8000
0"
"""


def test_scan_enable_splits_the_replay_into_shift_and_capture(tmp_path):
    pytest.importorskip('librelane')
    vcd = tmp_path / 'replay.vcd'
    vcd.write_text(VCD)
    intervals = smp.mode_intervals(vcd, 'tb/dut', 'se', 1)
    assert intervals == [(0.0, pytest.approx(4e-9), 'shift'), (pytest.approx(4e-9), pytest.approx(5e-9), 'capture'),
                         (pytest.approx(5e-9), pytest.approx(8e-9), 'shift')]
    assert smp.mode_at(intervals, 4.5e-9) == 'capture'
    with pytest.raises(ValueError):
        smp.mode_intervals(vcd, 'tb/dut', 'scan_en', 1)


def test_window_currents_give_average_and_peak_power_per_mode(tmp_path):
    currents = tmp_path / 'instance-current.txt'
    currents.write_text("# instance begin end amperes\n"
                        "a 0 4e-9 0.001\n"
                        "a 4e-9 5e-9 0.004\n"
                        "b 0 8e-9 0.001\n")
    intervals = [(0.0, 4e-9, 'shift'), (4e-9, 5e-9, 'capture'), (5e-9, 8e-9, 'shift')]
    power = smp.mode_power(currents, intervals, 5.0)
    assert power['capture']['average_w'] == pytest.approx(0.025)
    assert power['capture']['peak_window_w'] == pytest.approx(0.025)
    # Shift: 0-4 ns at 2 mA, 5-8 ns at 1 mA.
    assert power['shift']['average_w'] == pytest.approx(5.0 * (4 * 0.002 + 3 * 0.001) / 7)
    assert power['shift']['peak_window_w'] == pytest.approx(0.010)


def test_the_analysed_capture_is_the_one_with_the_most_switching():
    intervals = [(0.0, 4e-9, 'shift'), (4e-9, 5e-9, 'capture'), (5e-9, 9e-9, 'shift'),
                 (9e-9, 10e-9, 'capture'), (10e-9, 12e-9, 'shift')]
    quiet_then_busy = [1e-9, 9.2e-9, 9.4e-9, 9.6e-9, 10.5e-9]
    assert smp.capture_span(intervals, 1e-9, quiet_then_busy, cycles=1) == (pytest.approx(8e-9), pytest.approx(11e-9))
    assert smp.capture_span(intervals, 1e-9, None, cycles=1) == (pytest.approx(3e-9), pytest.approx(6e-9))


def test_a_native_transient_ir_error_leaves_test_mode_ir_unmeasured(tmp_path, monkeypatch):
    """PSM-0183 from Vibeic.TransientIR is a StepError, not a StepException: report it, do not abort the run."""
    pytest.importorskip('librelane')
    from librelane.steps import StepError
    from librelane.state import State
    from librelane_plugins.librelane_plugin_vibeic import ir_drop

    def native_failure(self, *args, **kwargs):
        raise StepError("Vibeic.TransientIR failed with the following errors:\n[PSM-0183] Instance power "
                        "must be finite, non-negative, and within the float range: -5.22136099662686e-12.")

    import librelane.config
    # Only the native step's failure is under test: the step object itself is not configured.
    monkeypatch.setattr(librelane.config, 'Config', lambda settings: settings)
    monkeypatch.setattr(ir_drop.TransientIR, '__init__', lambda self, *args, **kwargs: None)
    monkeypatch.setattr(ir_drop.TransientIR, 'start', native_failure)
    vcd = tmp_path / 'replay.vcd'
    vcd.write_text(VCD)
    activity = {'vcd': str(vcd), 'scope': 'tb/dut', 'corner': 'nom_tt_025C_5v00',
                'scan_enable': {'pin': 'se', 'shift_level': 1}}
    found = smp.scan_mode_ir(tmp_path, tmp_path / 'scan', state=State({}), config={'CLOCK_PERIOD': 2},
                             activity=activity)
    assert found['status'] == 'NOT_MEASURED', found
    assert 'PSM-0183' in found['detail']
