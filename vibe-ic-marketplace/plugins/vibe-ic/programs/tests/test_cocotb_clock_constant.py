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


@pytest.mark.parametrize("launch", [0, 2])
def test_inline_clock_and_sdc_arrival_at_physical_boundary(tmp_path, launch):
    if not all(shutil.which(name) for name in ('iverilog', 'vvp', 'cocotb-config')):
        pytest.skip('Native Icarus and cocotb are required')
    project, directory = tmp_path / 'project', tmp_path / 'run'
    directory.mkdir()
    state, config = gls_fixture(project, cocotb=True)
    netlist = Path(state['nl'])
    netlist.write_text(netlist.read_text().replace('input a', 'input clk, input a'))
    sdc = project / 'clock.sdc'
    sdc.write_text('create_clock -period 28 [get_ports clk]\n'
                   'set_input_delay 5.6 -clock [get_clocks clk] [get_ports {a}]\n')
    state['sdc'] = str(sdc)
    bench = project / 'phase2/stage1/sim/tb_unit.py'
    bench.write_text('import cocotb\nfrom cocotb.clock import Clock as DriverClock\n'
        'from cocotb.triggers import RisingEdge, Timer\n'
        'from cocotb.utils import get_sim_time\n'
        '@cocotb.test()\nasync def check(dut):\n'
        '    dut.a.value=0\n'
        '    cocotb.start_soon(DriverClock(dut.clk, 10, unit="ns").start(start_high=False))\n'
        '    await RisingEdge(dut.clk)\n    first=get_sim_time(unit="ps")\n'
        + (f'    await Timer({launch},unit="ns")\n' if launch else '') +
        '    dut.a.value=1\n    await Timer(1,unit="ns")\n'
        '    assert int(dut.dut.a.value)==0\n'
        '    await RisingEdge(dut.dut.a)\n'
        '    assert get_sim_time(unit="ps")-first==5600\n'
        '    await RisingEdge(dut.clk)\n'
        '    assert get_sim_time(unit="ps")-first==28000\n'
        '    await RisingEdge(dut.clk)\n')
    original = bench.read_bytes()
    result = gls(project, directory, {}, Commands(directory), state=state, config=config)
    assert bench.read_bytes() == original
    assert result['native_steps'][0]['status'] == 'PASS', result


def test_literal_manual_edges_keep_observation_offsets_and_other_waits(tmp_path):
    bench = tmp_path / "tb.py"
    work = tmp_path / "work"
    work.mkdir()
    text = """from cocotb.triggers import Timer
async def cycle(dut):
    dut.clk.value = 0
    await Timer(5, unit="ns")
    dut.clk.value = 1
    await Timer(2, unit="ns")
    dut.a.value = 1
    await Timer(3, unit="ns")
    dut.clk.value = 0
async def unrelated():
    await Timer(5, unit="ns")
"""
    bench.write_text(text)
    native.bind_literal_cocotb_clock(bench, work, {"clk": "28"})
    assert (work / bench.name).read_text() == text.replace("Timer(5,", "Timer(14,", 1).replace("Timer(3,", "Timer(12,")
    assert bench.read_text() == text


@pytest.mark.parametrize("wait", ["other", "3", "5 + 1"])
def test_unproven_manual_period_is_left_for_waveform_measurement(tmp_path, wait):
    bench = tmp_path / "tb.py"
    work = tmp_path / "work"
    work.mkdir()
    bench.write_text(f"""from cocotb.triggers import Timer
async def cycle(dut):
    dut.clk.value = 0
    await Timer(5, unit="ns")
    dut.clk.value = 1
    await Timer({wait}, unit="ns")
    dut.clk.value = 0
""")
    native.bind_literal_cocotb_clock(bench, work, {"clk": "28"})
    assert not (work / bench.name).exists()


def test_manual_clock_repeating_branch_keeps_both_halves_and_start_phase(tmp_path):
    bench = tmp_path / "tb.py"
    work = tmp_path / "work"
    work.mkdir()
    text = """from cocotb.triggers import Timer
async def drive(dut, enabled):
    for i in range(30):
        if not i:
            await Timer(5, unit="ns")
        if enabled:
            dut.clk.value = 1
            await Timer(5, unit="ns")
            dut.clk.value = 0
            await Timer(5, unit="ns")
        else:
            dut.clk.value = 1
            await Timer(2, unit="ns")
            await Timer(3, unit="ns")
            dut.clk.value = 0
            await Timer(3, unit="ns")
            await observe()
            await Timer(2, unit="ns")
"""
    bench.write_text(text)
    native.bind_literal_cocotb_clock(bench, work, {"clk": "28"})
    expected = text.replace("Timer(5,", "Timer(14,").replace("Timer(3,", "Timer(12,", 1)
    assert (work / bench.name).read_text() == expected.rsplit("Timer(2,", 1)[0] + 'Timer(11, unit="ns")\n'
    assert bench.read_text() == text


def test_separate_reset_and_traffic_loops_bind_before_early_exit(tmp_path):
    bench = tmp_path / "tb.py"
    work = tmp_path / "work"
    work.mkdir()
    text = """from cocotb.triggers import Timer
async def drive(dut, enabled):
    for request in enabled:
        dut.clk.value = 0
        await Timer(5, unit="ns")
        for i in range(4):
            dut.clk.value = 1
            await Timer(5, unit="ns")
            dut.clk.value = 0
            await Timer(5, unit="ns")
        for i in range(25):
            dut.clk.value = 1
            await Timer(2, unit="ns")
            await Timer(3, unit="ns")
            dut.clk.value = 0
            await Timer(3, unit="ns")
            await observe()
            await Timer(2, unit="ns")
            if request:
                break
"""
    bench.write_text(text)
    native.bind_literal_cocotb_clock(bench, work, {"clk": "28"})
    expected = text.replace("Timer(5,", "Timer(14,").replace("Timer(3,", "Timer(12,", 1)
    prefix, suffix = expected.rsplit("Timer(2,", 1)
    assert (work / bench.name).read_text() == prefix + "Timer(11," + suffix
    assert bench.read_text() == text


@pytest.mark.parametrize("extra", ["    assert int(dut.a.value) == 1\n", "    dut.a.value = 0\n"])
def test_manual_binding_never_moves_a_check_or_drive(tmp_path, extra):
    bench, work = tmp_path / "tb.py", tmp_path / "work"
    work.mkdir()
    bench.write_text("from cocotb.triggers import Timer\nasync def cycle(dut):\n"
                     "    dut.clk.value = 0\n    await Timer(5, unit='ns')\n" + extra +
                     "    dut.clk.value = 1\n    await Timer(5, unit='ns')\n    dut.clk.value = 0\n")
    native.bind_literal_cocotb_clock(bench, work, {"clk": "28"})
    assert not (work / bench.name).exists()


def test_continuous_driver_has_no_extra_half_on_restart(tmp_path, monkeypatch):
    import asyncio
    import types
    import sys

    bench = tmp_path / "tb.py"
    work = tmp_path / "work"
    work.mkdir()
    bench.write_text("""from cocotb.triggers import Timer
async def drive(dut):
    dut.clk.value = 0
    for burst in range(3):
        await Timer(5, unit="ns")
        for i in range(4):
            dut.clk.value = 1
            await Timer(5, unit="ns")
            dut.clk.value = 0
            await Timer(5, unit="ns")
        for i in range(25):
            dut.clk.value = 1
            await Timer(2, unit="ns")
            await Timer(3, unit="ns")
            dut.clk.value = 0
            await Timer(3, unit="ns")
            await Timer(2, unit="ns")
            if i == 2:
                break
""")
    now = 0
    edges = []

    async def wait(value, *, unit):
        nonlocal now
        assert unit == 'ns'
        now += value

    class Pin:
        def __setattr__(self, name, value):
            if name == 'value' and value:
                edges.append(now)

    monkeypatch.setitem(sys.modules, 'cocotb.triggers', types.SimpleNamespace(Timer=wait))
    native.bind_literal_cocotb_clock(bench, work, {"clk": "28"})
    env = {}
    exec((work / bench.name).read_text(), env)
    asyncio.run(env['drive'](types.SimpleNamespace(clk=Pin())))
    assert edges == [14 + 28 * index for index in range(21)]


def test_shifted_wait_does_not_resample_a_response(tmp_path):
    bench, work = tmp_path / "tb.py", tmp_path / "work"
    work.mkdir()
    bench.write_text("""from cocotb.triggers import Timer
async def drive(dut):
    for i in range(4):
        dut.clk.value = 1
        await Timer(5, unit='ns')
        dut.clk.value = 0
        await Timer(5, unit='ns')
        if int(dut.done.value):
            break
""")
    native.bind_literal_cocotb_clock(bench, work, {"clk": "28"})
    assert not (work / bench.name).exists()


def test_bridge_rejects_a_write_after_the_sdc_arrival(tmp_path):
    import subprocess
    if not all(shutil.which(name) for name in ("iverilog", "vvp")):
        pytest.skip("Icarus required")
    netlist = "module unit(input a); endmodule"
    text = """`timescale 1ns/1ps
module tb;
  reg clk = 0, a = 0;
  unit dut (.a(a));
  initial begin #14 clk = 1; #7 a = 1; #1 $finish; end
endmodule
"""
    bound, _ = native.bridge_bench_inputs(text, "unit", "dut", {"a": 1}, netlist,
                                          {"a": "5.6"}, launch_clock="clk")
    (tmp_path / "bridge.v").write_text(bound + netlist)
    subprocess.run(["iverilog", "-g2012", "bridge.v"], check=True, cwd=tmp_path)
    result = subprocess.run(["vvp", "a.out"], cwd=tmp_path, text=True, capture_output=True)
    assert result.returncode != 0 and "Late input launch on a" in result.stdout


def test_loop_exit_decision_keeps_the_original_sample_time(tmp_path):
    bench, work = tmp_path / "tb.py", tmp_path / "work"
    work.mkdir()
    bench.write_text("""from cocotb.triggers import Timer
async def drive(dut, sample):
    for i in range(4):
        dut.clk.value = 1
        await Timer(5, unit='ns')
        dut.clk.value = 0
        await Timer(5, unit='ns')
        if sample():
            break
""")
    assert native.bind_literal_cocotb_clock(bench, work, {"clk": "28"})
    import asyncio
    import types
    events = []
    now = 0

    async def wait(value, *, unit):
        nonlocal now
        now += value

    def sample():
        events.append(now)
        return len(events) == 2

    scope = {}
    exec((work / bench.name).read_text(), scope)
    scope["Timer"] = wait
    asyncio.run(scope["drive"](types.SimpleNamespace(clk=types.SimpleNamespace()), sample))
    assert events == [19, 47] and now == 56


def test_next_test_initialization_is_not_a_late_previous_launch(tmp_path):
    if not all(shutil.which(name) for name in ("iverilog", "vvp", "cocotb-config")):
        pytest.skip("Icarus and cocotb required")
    project, directory = tmp_path / "project", tmp_path / "run"
    directory.mkdir()
    state, config = gls_fixture(project, cocotb=True)
    netlist = Path(state["nl"])
    netlist.write_text(netlist.read_text().replace("input a", "input clk, input a"))
    sdc = project / "clock.sdc"
    sdc.write_text("create_clock -period 28 [get_ports clk]\n"
                   "set_input_delay 5.6 -clock [get_clocks clk] [get_ports {a}]\n")
    state["sdc"] = str(sdc)
    bench = project / "phase2/stage1/sim/tb_unit.py"
    bench.write_text("""import cocotb
from cocotb.triggers import Timer
from cocotb.utils import get_sim_time

async def drive(dut):
    dut.clk.value = 0
    dut.a.value = 0
    await Timer(14, unit="ns")
    assert int(dut.dut.a.value) == 0
    for i in range(3):
        dut.clk.value = 1
        dut.a.value = 1
        await Timer(2, unit="ns")
        if not i:
            assert int(dut.dut.a.value) == 0
        await Timer(12, unit="ns")
        assert int(dut.dut.a.value) == 1
        dut.clk.value = 0
        await Timer(14, unit="ns")

@cocotb.test()
async def first(dut):
    await drive(dut)

@cocotb.test()
async def second(dut):
    await drive(dut)
""")
    original = bench.read_bytes()
    result = gls(project, directory, {}, Commands(directory), state=state, config=config)
    assert original == bench.read_bytes()
    assert result["native_steps"][0]["status"] == "PASS", result


@pytest.mark.parametrize("period", [28, 48])
@pytest.mark.parametrize("gap_ps", [0, 1])
def test_adjacent_driver_calls_continue_clock_within_one_case(tmp_path, period, gap_ps):
    if not all(shutil.which(name) for name in ("iverilog", "vvp", "cocotb-config")):
        pytest.skip("Icarus and cocotb required")
    project, directory = tmp_path / "project", tmp_path / "run"
    directory.mkdir()
    state, config = gls_fixture(project, cocotb=True)
    netlist = Path(state["nl"])
    netlist.write_text(netlist.read_text().replace("input a", "input clk, input a"))
    sdc = project / "clock.sdc"
    sdc.write_text(f"create_clock -period {period} [get_ports clk]\n"
                   f"set_input_delay {period / 5} -clock [get_clocks clk] [get_ports {{a}}]\n")
    state["sdc"] = str(sdc)
    bench = project / "phase2/stage1/sim/tb_unit.py"
    bench.write_text(f"""import cocotb
from cocotb.triggers import Timer
from cocotb.utils import get_sim_time

async def drive(dut):
    dut.clk.value = 0
    for burst in range(2):
        dut.a.value = 0
        await Timer(5, unit="ns")
        for i in range(2):
            dut.clk.value = 1
            await Timer(5, unit="ns")
            dut.clk.value = 0
            await Timer(5, unit="ns")
        for i in range(2):
            dut.clk.value = 1
            dut.a.value = 1
            await Timer(5, unit="ns")
            dut.clk.value = 0
            await Timer(5, unit="ns")

@cocotb.test()
async def first(dut):
    start = get_sim_time(unit="ps")
    await drive(dut)
    if {gap_ps}:
        await Timer({gap_ps}, unit="ps")
    await drive(dut)
    assert get_sim_time(unit="ps") - start == {period * 16500}

@cocotb.test()
async def second(dut):
    start = get_sim_time(unit="ps")
    await drive(dut)
    assert get_sim_time(unit="ps") - start == {period * 8500}
""")
    original = bench.read_bytes()
    result = gls(project, directory, {}, Commands(directory), state=state, config=config)
    assert original == bench.read_bytes()
    if gap_ps:
        assert result["native_steps"][0]["status"] != "PASS"
        assert any("Late input launch on a" in log.read_text(errors="replace")
                   for log in directory.rglob("command_*.log"))
    else:
        assert result["native_steps"][0]["status"] == "PASS", result


@pytest.mark.parametrize("period,settle,passes", [
    (28, 20, True), (28, 23, False), (28, 48, False),
    (10, 7, True), (48, 37, True), (48, 39, False),
])
@pytest.mark.parametrize("early_exit", [False, True])
def test_manual_receiver_at_sdc_deadline(tmp_path, period, settle, passes, early_exit):
    if not all(shutil.which(n) for n in ("iverilog", "vvp", "cocotb-config")):
        pytest.skip("Icarus and cocotb required")
    project, directory = tmp_path / "project", tmp_path / "run"
    directory.mkdir()
    delay = round(settle - period / 5 - .5, 3)
    state, config = gls_fixture(project, cocotb=True, iopath=f"({delay}:{delay}:{delay})")
    netlist = Path(state["nl"])
    netlist.write_text(netlist.read_text().replace("input a", "input clk, input a"))
    sdc = project / "clock.sdc"
    sdc.write_text(f"create_clock -name ref -period {period} [get_ports clk]\n"
                   f"set_input_delay {period/5} -clock [get_clocks ref] [get_ports {{a}}]\n"
                   f"set_output_delay {period/5} -clock [get_clocks ref] [get_ports {{y}}]\n")
    state["sdc"] = str(sdc)
    bench = project / "phase2/stage1/sim/tb_unit.py"
    tail = "        if bool(i):\n            break\n" if early_exit else ""
    bench.write_text(f"""import cocotb
from cocotb.triggers import Timer, ReadOnly
from cocotb.utils import get_sim_time

@cocotb.test()
async def receive(dut):
    dut.clk.value = 0
    dut.a.value = 0
    await Timer(80, unit="ns")
    for i in range(3):
        start = get_sim_time(unit="ps")
        dut.clk.value = 1
        dut.a.value = 1
        await Timer(5, unit="ns")
        dut.clk.value = 0
        await Timer(3, unit="ns")
        await ReadOnly()
        elapsed = get_sim_time(unit="ps") - start
        print("OUTPUT_SAMPLE_PS", elapsed)
        assert elapsed == {period * 800}
        assert int(dut.y.value) == 1, "receiver saw old output"
        await Timer(2, unit="ns")
{tail}""")
    original = bench.read_bytes()
    result = gls(project, directory, {}, Commands(directory), state=state, config=config)
    assert original == bench.read_bytes()
    logs = "\n".join(p.read_text(errors="replace") for p in directory.rglob("command_*.log"))
    assert f"OUTPUT_SAMPLE_PS {period * 800}" in logs, logs[-2500:]
    if passes:
        assert result["native_steps"][0]["status"] == "PASS", result
    else:
        assert result["native_steps"][0]["status"] != "PASS"
        assert "receiver saw old output" in logs


@pytest.mark.parametrize("level,delay,offset", [(0, 6, 22), (1, 18, 10)])
def test_shared_receiver_uses_earliest_maximum(tmp_path, level, delay, offset):
    sdc = tmp_path / "resolved.sdc"
    sdc.write_text("create_clock -name io -period 28 [get_ports clk]\n"
                   "set_output_delay 2 -clock [get_clocks io] [get_ports {y[0]}]\n"
                   "set_output_delay 24 -clock [get_clocks io] -min [get_ports {y[1]}]\n"
                   f"set_output_delay {delay} -clock [get_clocks io] -max [get_ports {{y[1]}}]\n")
    bench = tmp_path / "tb.py"
    work = tmp_path / "work"
    work.mkdir()
    bench.write_text(f"""from cocotb.triggers import Timer
async def run(dut):
    for i in range(3):
        dut.clk.value = {1-level}
        await Timer(5, unit="ns")
        dut.clk.value = {level}
        await Timer(3, unit="ns")
        seen = dut.y.value
        await Timer(2, unit="ns")
""")
    observed = {}
    assert native.bind_literal_cocotb_clock(bench, work, {"clk": "28"}, sdc=sdc, observation=observed)
    assert observed["sample_offset_ns"] == offset
    assert observed["sdc_line"] == 4
    assert observed["sdc_statement"] == sdc.read_text().splitlines()[3]
    assert f'Timer({offset - 14 * (1-level)}.0, unit="ns")' in (work / bench.name).read_text()


def test_clock_only_loop_does_not_require_supported_output_collection(tmp_path):
    sdc = tmp_path / "clock.sdc"
    sdc.write_text("create_clock -period 28 [get_ports clk]\n"
                   "set_output_delay 5 -clock clk [get_ports -filter {direction == out}]\n")
    bench = tmp_path / "tb.py"
    work = tmp_path / "work"
    work.mkdir()
    text = """from cocotb.triggers import Timer
async def drive(dut):
    for i in range(2):
        dut.clk.value = 1
        await Timer(5, unit="ns")
        dut.clk.value = 0
        await Timer(3, unit="ns")
        await Timer(2, unit="ns")
"""
    bench.write_text(text)
    assert native.bind_literal_cocotb_clock(bench, work, {"clk": "28"}, sdc=sdc)
    assert (work / bench.name).read_text() == text.replace("Timer(5,", "Timer(14,").replace("Timer(2,", "Timer(11,")
    bench.write_text(text.replace("        await Timer(2,", "        seen = dut.y.value\n        await Timer(2,"))
    with pytest.raises(ValueError, match="port collection"):
        native.bind_literal_cocotb_clock(bench, work, {"clk": "28"}, sdc=sdc)
