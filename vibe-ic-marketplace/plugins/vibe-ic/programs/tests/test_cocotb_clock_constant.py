"""Bind a real cocotb Clock period, without inventing settings for clockless suites."""
from pathlib import Path
import shutil
import pytest
from flow_native_adapters import Commands
from flow_native_verification import gls
import sdf_gate_sim as native
from test_flow_native_verification import gls_fixture


@pytest.mark.parametrize('unit', ['ns', 'us'])
@pytest.mark.parametrize('shadow', [False, True])
def test_actual_cocotb_clock_period_uses_native_sdc(tmp_path, unit, shadow):
    if not all(shutil.which(name) for name in ('iverilog', 'vvp', 'cocotb-config')):
        pytest.skip('Native Icarus and cocotb are required')
    project, directory = tmp_path / 'project', tmp_path / 'run'
    directory.mkdir()
    state, config = gls_fixture(project, cocotb=True)
    netlist = Path(state['nl'])
    netlist.write_text(netlist.read_text().replace('input a', 'input clk, input a'))
    sdc = project / 'clock.sdc'
    sdc.write_text('create_clock -period 25 [get_ports clk]\n')
    state['sdc'] = str(sdc)
    bench = project / 'phase2/stage1/sim/tb_unit.py'
    local = '    PERIOD=3\n' if shadow else ''
    expected_ps = (3000 if unit == 'ns' else 3000000) if shadow else 25000
    bench.write_text('import cocotb\nfrom cocotb.clock import Clock as DriverClock\n'
        'from cocotb.triggers import RisingEdge, Timer\n'
        'from cocotb.utils import get_sim_time\nPERIOD=3\n'
        '@cocotb.test()\nasync def check(dut):\n' + local +
        '    dut.a.value=0\n'
        f'    cocotb.start_soon(DriverClock(dut.clk, PERIOD, unit={unit!r}).start())\n'
        '    await RisingEdge(dut.clk)\n    first=get_sim_time(unit="ps")\n'
        '    await RisingEdge(dut.clk)\n    elapsed=get_sim_time(unit="ps")-first\n'
        '    print(f"CLOCK_PERIOD_PS={elapsed}",flush=True)\n'
        f'    assert elapsed=={expected_ps}\n'
        '    await Timer(1,unit="ns")\n    assert int(dut.y.value)==0\n')
    original = bench.read_bytes()
    result = gls(project, directory, {}, Commands(directory), state=state, config=config)
    logs = '\n'.join(Path(p).read_text(errors='replace') for p in result['reports'] if str(p).endswith('.log'))
    assert f'CLOCK_PERIOD_PS={expected_ps}.0' in logs
    assert result['native_steps'][0]['status'] == ('NOT_MEASURED' if shadow else 'PASS'), result
    assert bench.read_bytes() == original


def test_pwm4_documented_clock_driver_is_bindable(tmp_path):
    bench = tmp_path / 'reference.py'
    bench.write_text('from cocotb.clock import Clock\nCLOCK_NS=40\n'
        'async def start(dut):\n    Clock(dut.clk,CLOCK_NS,unit="ns").start()\n')
    assert native.cocotb_clock_settings(bench, {'clk': '40'}) == {
        'clk': {'constant': 'CLOCK_NS', 'unit_s': '1e-09'}}
