import json
from pathlib import Path

import pytest
import _plugin_tree  # noqa: F401
import analog_em_wire_currents as producer
import analog_a8_hardmacro_emit as a8
import analog_native_em as em
import magic_extract_spice_emit as mx
from test_analog_native_em import TABLE, TECH, put

RAW = '.subckt unit__em a b\nR0 a n1 1.0\nR1 n1 b 2.0\n.ends unit__em\n'
HEADER = {'format': 'magic.resistor-segments.v1', 'scale_um': 0.004999999888241291,
          'scale_um_numerator': 1, 'scale_um_denominator': 200, 'resist_scale': 1000,
          'reader_resistance_offset_ohm': 0, 'zero_resistance': 'ideal-equivalence'}


def row(a, b, ohm, kind):
    return {'network': 'a', 'node_a': a, 'node_b': b, 'type': kind[0], 'type_long': kind[1],
            'resistance_ohm': ohm, 'ext_resistance_value': ohm, 'is_contact': False,
            'ideal_short': False, 'width_grid': 60, 'length_grid': 200,
            'width_um': 60 * HEADER['scale_um'], 'length_um': 200 * HEADER['scale_um']}


@pytest.fixture
def project(tmp_path):
    bdir = tmp_path / 'phase3/analog/unit'
    put(bdir / 'unit.sp', '.subckt unit a b\nRcore a b 3\n.ends unit\n')
    put(bdir / 'topology.json', {'rails': {'vdd': 'a', 'vss': 'b'}})
    put(bdir / 'unit.gds', 'layout')
    put(bdir / 'layout.mag', 'magic\ntech ihp-sg13g2\n')
    put(bdir / 'tb_unit.sp', '* tb\n.include unit.sp\nva a 0 1e-4\nxdut a 0 unit\n'
        '.options trtol=1\n.control\nop\nprint v(a)\n.endc\n.op\n.end\n')
    return tmp_path


def fake_tools(monkeypatch, voltages):
    calls = []

    def run(container, cmd, timeout=900, *, marker=None, log_path=None):
        calls.append(cmd)
        work = Path(cmd.split('cd ', 1)[1].split(' &&', 1)[0])
        if 'magic' in cmd:
            put(work / 'unit__em.spice', RAW)
            put(work / 'unit__em.res.geom.jsonl', ''.join(json.dumps(r) + '\n' for r in [
                HEADER, row('a', 'n1', 1.0, ('m2', 'metal2')), row('n1', 'b', 2.0, ('m1', 'metal1'))]))
            return 0, 'MAGIC_EXTRACT_RESIM_DONE', ''
        names = list(voltages)
        put(work / 'native.log', 'Doing analysis at TEMP = 105.000000\nNo. of Data Rows : 1\n')
        put(work / 'op.raw', 'Title: t\nPlotname: Operating Point\nFlags: real\n'
            f'No. Variables: {len(names)}\nNo. Points: 1\nVariables:\n'
            + ''.join(f'{i} v({n}) voltage\n' for i, n in enumerate(names)) + 'Values:\n'
            + ''.join(f'{"0" if i == 0 else ""} {voltages[n]}\n' for i, n in enumerate(names)))
        return 0, '', ''
    monkeypatch.setattr(a8, '_docker_exec', run)
    monkeypatch.setattr(a8, 'magicrc_for', lambda root, c, tech: f'{root}/{tech}/libs.tech/magic/{tech}.magicrc')
    monkeypatch.setattr(a8, '_selected_native_binary', lambda c, b=None: ({'path': '/bin/ngspice'}, ''))
    return calls


def test_extraction_asks_magic_for_unsimplified_segments():
    tcl = mx.build_extraction_tcl('cell', 'cell.spice', mx.MagicResimExtractOptions(extresist_segments=True))
    assert 'extresist segments' in tcl and 'extresist all' not in tcl
    assert 'extresist all' in mx.build_extraction_tcl('cell', 'cell.spice')


def test_op_deck_replaces_only_the_dut_include_and_its_analyses(project):
    deck = producer.op_deck(project, 'unit', project / 'phase3/analog/unit/tb_unit.sp',
                            Path('/w/post.sp'), 105)
    assert '.include "/w/post.sp"' in deck and 'unit.sp"' not in deck.replace('post.sp', '')
    assert '.control' not in deck and 'print' not in deck and deck.splitlines().count('.op') == 1
    assert '.temp 105' in deck and '.save all' in deck and 'xdut a 0 unit' in deck
    bad = put(project / 'tb2.sp', '* no dut include\nxdut a 0 unit\n')
    with pytest.raises(ValueError, match='exactly once'):
        producer.op_deck(project, 'unit', bad, Path('/w/post.sp'), 105)


def test_measured_case_is_graded_by_the_native_em_consumer(project, monkeypatch, tmp_path_factory):
    calls = fake_tools(monkeypatch, {'a': 3e-4, 'xdut.xrcx.xnative.n1': 2e-4})
    out = tmp_path_factory.mktemp('em')
    extraction = producer.extract(project, 'unit', container='c', pdk_root='/pdk', out_dir=out / 'x')
    assert extraction['status'] == 'PASS', extraction
    assert extraction['magic_tech'] == '/pdk/ihp-sg13g2/libs.tech/magic/ihp-sg13g2.tech'
    script = (out / 'x/em_extract.tcl').read_text()
    assert 'flatten -dotoplabels unit__em' in script and 'extresist segments' in script
    result = producer.measure(project, 'unit', extraction, testbench=project / 'phase3/analog/unit/tb_unit.sp',
                              temperature_c=105, container='c', out_dir=out / 'op', name='hot')
    assert result['status'] == 'PASS', result
    assert 'timeout' not in ' '.join(calls)
    currents = [json.loads(line) for line in (out / 'op/currents.jsonl').read_text().splitlines()]
    assert [(c['spice_resistor'], c['type'], c['width_um']) for c in currents] == [
        ('R0', 'm2', 60 * HEADER['scale_um']), ('R1', 'm1', 60 * HEADER['scale_um'])]
    assert currents[0]['current_a'] == (3e-4 - 2e-4) / 1.0 and currents[1]['current_a'] == 2e-4 / 2.0
    aliases, known = em.material_map(TECH)
    graded, _ = em.grade_case(project, result['case'], em.parse_process_limits(TABLE), aliases, known,
                              block='unit', rating_context=em.process_rating_context(TABLE))
    assert graded['status'] == 'PASS' and graded['graded_segments'] == 2, graded


def test_native_failure_is_fail_and_missing_extraction_is_not_measured(project, monkeypatch, tmp_path_factory):
    fake_tools(monkeypatch, {'a': 3e-4})
    out = tmp_path_factory.mktemp('em')
    extraction = producer.extract(project, 'unit', container='c', pdk_root='/pdk', out_dir=out / 'x')
    original = a8._docker_exec

    def failing(container, cmd, timeout=900, *, marker=None, log_path=None):
        rc = original(container, cmd, marker=marker)
        work = Path(cmd.split('cd ', 1)[1].split(' &&', 1)[0])
        (work / 'native.log').write_text('Error: no convergence in DC operating point\nsimulation(s) aborted\n')
        return rc
    monkeypatch.setattr(a8, '_docker_exec', failing)
    result = producer.measure(project, 'unit', extraction, testbench=project / 'phase3/analog/unit/tb_unit.sp',
                              temperature_c=105, container='c', out_dir=out / 'op')
    assert result['status'] == 'FAIL'
    absent = producer.measure(project, 'unit', {'status': 'NOT_MEASURED', 'detail': 'magic'},
                              testbench=project / 'phase3/analog/unit/tb_unit.sp',
                              temperature_c=105, container='c', out_dir=out / 'op2')
    assert absent['status'] == 'NOT_MEASURED'


CLOCKED_TB = ('* clocked tb\n.include unit.sp\nva a 0 pwl(0n 0 100n 1e-4 1m 1e-4)\nvref r 0 0.5\n'
              'vclk c 0 pulse(0 1 1u 1n 1n 499n 1u)\nxdut a 0 unit\n.options trtol=1\n'
              '.control\ntran 5n 30u\n.endc\n.end\n')


def test_op_refuses_a_clocked_deck_as_its_workload(project):
    tb = put(project / 'phase3/analog/unit/tb_clk.sp', CLOCKED_TB)
    with pytest.raises(ValueError, match='not its workload.*va, vclk'):
        producer.op_deck(project, 'unit', tb, Path('/w/post.sp'), 105)


def test_op_refuses_time_functions_inside_testbench_subcircuits_and_b_sources(project):
    for extra in ('.subckt gen o\nvg o 0 sin(0 1 1meg)\n.ends gen\nxg g gen\n',
                  'bsrc g 0 v=0.5*time\n'):
        tb = put(project / 'phase3/analog/unit/tb_hidden.sp',
                 '* tb\n.include unit.sp\nva a 0 1e-4\n' + extra + 'xdut a 0 unit\n.op\n.end\n')
        with pytest.raises(ValueError, match='not its workload'):
            producer.op_deck(project, 'unit', tb, Path('/w/post.sp'), 105)


def test_tran_deck_brings_sources_up_from_zero_with_the_decks_own_ramp(project):
    tb = put(project / 'phase3/analog/unit/tb_clk.sp', CLOCKED_TB)
    deck, analysis = producer.tran_deck(project, 'unit', tb, Path('/w/post.sp'), 105)
    assert 'vref r 0 pwl(0 0 1e-07 0.5)' in deck and 'pulse(0 1 1u' in deck
    assert deck.splitlines()[-2] == ".tran 5e-09 3e-05 0.0" and '.options klu' in deck
    rule = analysis['workload_rule']
    assert rule['stop_rule'] == "bench's own declared stop" and rule['reaches_bench_stop'] is True
    assert rule['convention']['table'] == 'flow/rtl_conventions.json#analog_em_workload_window'
    assert rule['periodic_sources'] == [{'source': 'vclk', 'period_s': 1e-6, 'start_s': 1e-6}]
    # after the ramp and the first clock edge, 29 whole clock periods to the bench's 30 us stop
    assert rule['window_common_periods'] == 29 and rule['covers_workload'] is True
    assert analysis['window_s'] == [1e-6, 30e-6]
    assert analysis['clock_period_s'] == 1e-6 and analysis['clock_start_s'] == 1e-6
    # a caller budget short of the bench's stop is an observation: it can FAIL, never PASS
    _, budget = producer.tran_deck(project, 'unit', tb, Path('/w/post.sp'), 105, 8)
    assert budget['stop_s'] == 9e-6 and budget['workload_rule']['covers_workload'] is False
    assert 'observation run' in budget['workload_rule']['stop_rule']
    # a declared conversion runs 2 x count + 1 periods; its window comes from the reset in the capture
    put(project / 'input/docs/spec.md', DOC)
    _, osr = producer.tran_deck(project, 'unit', tb, Path('/w/post.sp'), 105, workload=declared())
    assert osr['stop_s'] == 10e-6 and osr['workload_rule']['conversion']['applies'] is True
    assert osr['workload_rule']['covers_workload'] is False  # no capture yet: no reset slots
    with pytest.raises(ValueError, match='declared reset'):
        producer.tran_deck(project, 'unit', tb, Path('/w/post.sp'), 105,
                           workload={'periods': 4, 'source': 'input/docs/spec.md:1'})
    slow = put(project / 'phase3/analog/unit/tb_slow.sp', CLOCKED_TB.replace(
        'xdut a 0 unit', 'vin i 0 pulse(0 0.5 0 1n 1n 1.5u 3u)\nxdut a 0 unit'))
    _, both = producer.tran_deck(project, 'unit', slow, Path('/w/post.sp'), 105, 8, clock_source='vclk')
    assert both['workload_rule']['common_period_s'] == 3e-6 and both['window_s'] == [1e-6, 7e-6]
    _, short = producer.tran_deck(project, 'unit', slow, Path('/w/post.sp'), 105, 2, clock_source='vclk')
    assert short['workload_rule']['covers_workload'] is False and short['window_s'] == [1e-6, 3e-6]
    assert 'shorter than one common period' in short['workload_rule']['not_covered_because'][0]
    undeclared = put(project / 'phase3/analog/unit/tb_nostop.sp', CLOCKED_TB.replace('tran 5n 30u', 'tran 5n'))
    with pytest.raises(ValueError, match='workload length not declared'):
        producer.tran_deck(project, 'unit', undeclared, Path('/w/post.sp'), 105)
    assert producer.tran_deck(project, 'unit', undeclared, Path('/w/post.sp'), 105, 8)[1][
        'workload_rule']['covers_workload'] is False
    frozen = put(project / 'phase3/analog/unit/tb_frozen.sp', CLOCKED_TB.replace('pulse(0 1 ', 'pulse(0 0 '))
    with pytest.raises(ValueError, match='needs exactly one running PULSE clock'):
        producer.tran_deck(project, 'unit', frozen, Path('/w/post.sp'), 105, 8)
    # a deck that declares its own stop needs no single clock (two-phase benches)
    two = put(project / 'phase3/analog/unit/tb_two.sp', CLOCKED_TB.replace(
        'xdut a 0 unit', 'vclk2 d 0 pulse(0 1 1u 1n 1n 499n 2u)\nxdut a 0 unit'))
    _, phases = producer.tran_deck(project, 'unit', two, Path('/w/post.sp'), 105)
    assert phases['workload_rule']['covers_workload'] is True and phases['window_s'] == [1e-6, 29e-6]


def write_tran_raw(path, names, times, rows):
    import struct as st
    head = ('Title: t\nDate: x\nPlotname: Transient Analysis\nFlags: real\n'
            f'No. Variables: {len(names)}\nNo. Points: {len(times)}\nVariables:\n'
            + ''.join(f'\t{i}\t{n}\t{"time" if i == 0 else "voltage"}\n' for i, n in enumerate(names))
            + 'Binary:\n')
    with open(path, 'wb') as out:
        out.write(head.encode())
        for t, row in zip(times, rows):
            out.write(st.pack('<' + 'd' * len(names), t, *row))


def _fake_transient(monkeypatch, stop, reset=None, *, wire_scale=1):
    """Magic/ngspice/netgen stand-ins: v(a) carries a non-repeating bitstream
    current; `reset` = (first start, period, active width) gives a reset-bar
    node `rst` (netgen matches it), low for `width` from each start."""
    magic = a8._docker_exec

    def tools(container, cmd, timeout=900, *, marker=None, log_path=None):
        if 'magic' in cmd:
            return magic(container, cmd, marker=marker)
        work = Path(cmd.split('cd ', 1)[1].split(' &&', 1)[0])
        if 'netgen' in cmd:
            put(work / 'netgen_reset.out', 'Final result: Circuits match uniquely.\n')
            return 0, 'VIBEIC_MATCH rst rst#\n', ''  # Magic's generated-name '#'
        put(work / 'native.log', 'Doing analysis at TEMP = 105.000000\n')
        step = 0.125e-6
        times = [i * step for i in range(round(stop / step))] + [stop]
        bits = [1, 0, 1, 1, 0, 1, 0, 0]
        va = [(3e-4 if bits[int(x / 1e-6) % 8] else 1e-4) if (x % 1e-6) < 0.5e-6 else 1e-5 for x in times]
        def rst(x):
            if reset is None:
                return 1.0
            first, period, width = reset
            return 0.0 if x >= first and ((x - first) % period) < width else 1.0
        write_tran_raw(work / 'tran.raw', ['time', 'v(a)', 'v(xdut.xrcx.xnative.n1)', 'v(xdut.xrcx.xnative.rst)'],
                       times, [[v * wire_scale, v * wire_scale * 2 / 3, rst(x)] for v, x in zip(va, times)])
        return 0, '', ''
    monkeypatch.setattr(a8, '_docker_exec', tools)


def _grade(project, case):
    aliases, known = em.material_map(TECH)
    return em.grade_case(project, case, em.parse_process_limits(TABLE), aliases, known,
                         block='unit', rating_context=em.process_rating_context(TABLE))[0]


def test_tran_case_to_the_benchs_own_stop_is_graded_by_the_native_em_consumer(project, monkeypatch, tmp_path_factory):
    fake_tools(monkeypatch, {})
    tb = put(project / 'phase3/analog/unit/tb_clk.sp', CLOCKED_TB)
    out = tmp_path_factory.mktemp('em')
    extraction = producer.extract(project, 'unit', container='c', pdk_root='/pdk', out_dir=out / 'x')
    _fake_transient(monkeypatch, 30e-6)
    result = producer.measure_tran(project, 'unit', extraction, testbench=tb, temperature_c=105,
                                   container='c', out_dir=out / 'tran', name='clk')
    assert result['status'] == 'PASS', result
    receipt = json.loads(Path(result['case']['receipt']).read_text())
    assert receipt['analysis']['window_s'] == [1e-6, 30e-6]
    rows = [json.loads(l) for l in (out / 'tran/currents.jsonl').read_text().splitlines()]
    assert rows[0]['current_statistics_a']['peak_abs'] == pytest.approx(1e-4)
    assert len(rows[0]['current_statistics_halves_a']) == 2
    graded = _grade(project, result['case'])
    assert graded['status'] == 'PASS' and graded['graded_segments'] == 2, graded
    held = {h['source']: h for h in graded['workload_rule']['input_condition']}
    assert held['vref']['held'] and held['vref']['value'] == 0.5  # the input the PASS holds for


DOC = '| Effective conversion window | 4 clock periods |\n| Reset observation | `xdut.rst` |\n'


def declared(**change):
    reset = {'node': 'xdut.rst', 'active': 'low', 'source': 'input/docs/spec.md:2'}
    return {'periods': 4, 'source': 'input/docs/spec.md:1', 'reset': reset, **change}


@pytest.mark.parametrize('reset,expected', [((3e-6, 4e-6, 0.5e-6), 'PASS'), (None, 'NOT_MEASURED')])
def test_declared_conversion_window_is_reset_to_reset_in_the_capture(project, monkeypatch, tmp_path_factory,
                                                                     reset, expected):
    fake_tools(monkeypatch, {})
    put(project / 'input/docs/spec.md', DOC)
    tb = put(project / 'phase3/analog/unit/tb_clk.sp', CLOCKED_TB)
    out = tmp_path_factory.mktemp('em')
    extraction = producer.extract(project, 'unit', container='c', pdk_root='/pdk', out_dir=out / 'x')
    _fake_transient(monkeypatch, 10e-6, reset)
    result = producer.measure_tran(project, 'unit', extraction, testbench=tb, temperature_c=105,
                                   workload=declared(), container='c', out_dir=out / 'tran')
    receipt = json.loads(Path(result['case']['receipt']).read_text())
    assert receipt['analysis']['stop_s'] == 10e-6  # 2 x 4 + 1 periods after the first edge
    graded = _grade(project, result['case'])
    assert graded['status'] == expected, graded
    if reset:
        start, end = receipt['analysis']['window_s']
        assert start == pytest.approx(3e-6, abs=0.13e-6) and end - start == pytest.approx(4e-6, abs=1e-12)
        assert graded['workload_rule']['conversion']['measured_conversion_periods'] == pytest.approx(4)
    else:
        assert 'no complete conversion' in graded['detail']


@pytest.mark.parametrize('change,why', [
    ({'source': 'input/docs/spec.md:2'}, 'does not state 4'),
    ({'source': 'input/docs/missing.md:1'}, 'does not exist'),
    ({'reset': {'node': 'xdut.rst', 'active': 'low', 'source': 'input/docs/spec.md:1'}}, 'does not state xdut.rst'),
])
def test_declared_sources_are_resolved_in_the_project(project, change, why):
    put(project / 'input/docs/spec.md', DOC)
    tb = put(project / 'phase3/analog/unit/tb_clk.sp', CLOCKED_TB)
    with pytest.raises(ValueError, match=why):
        producer.tran_deck(project, 'unit', tb, Path('/w/post.sp'), 105, workload=declared(**change))


def test_conversion_rule_needs_a_held_input_else_the_benchs_stop(project):
    put(project / 'input/docs/spec.md', DOC)
    moving = put(project / 'phase3/analog/unit/tb_moving.sp', CLOCKED_TB.replace(
        'vref r 0 0.5', 'vref r 0 pwl(0 0 100n 0.5 5u 0.7)'))
    _, a = producer.tran_deck(project, 'unit', moving, Path('/w/post.sp'), 105, workload=declared())
    rule = a['workload_rule']
    assert rule['conversion']['applies'] is False and rule['covers_workload'] is False


# --- reviewer rev-adc-em adversarial probes (expected to FAIL on 4c3da80fc5 where marked) ---

def test_rev_caller_budget_shorter_than_declared_stop_is_not_covered(project):
    """Leader's rule: window runs up to the bench's own stop. A caller budget
    that truncates a declared stop must not be graded as the whole workload."""
    tb = put(project / 'phase3/analog/unit/tb_clk.sp', CLOCKED_TB)  # declares tran 5n 30u
    _, one = producer.tran_deck(project, 'unit', tb, Path('/w/post.sp'), 105, 1)
    assert one['window_s'] == [1e-6, 2e-6]
    assert one['workload_rule']['covers_workload'] is False, one['workload_rule']  # key renamed in r2


def test_rev_slow_pwl_stimulus_beyond_window_is_not_covered(project):
    """A PWL input still moving after the window end (slow input ramp) is
    stimulus the window never saw."""
    tb = put(project / 'phase3/analog/unit/tb_slow_pwl.sp', CLOCKED_TB.replace(
        'xdut a 0 unit', 'vin i 0 pwl(0 0 100n 0.7 25u 0.9)\nxdut a 0 unit'))
    _, a = producer.tran_deck(project, 'unit', tb, Path('/w/post.sp'), 105, 8)
    assert a['window_s'][1] < 25e-6
    assert a['workload_rule']['covers_workload'] is False, a['workload_rule']  # key renamed in r2


def test_rev_op_refuses_dc_prefixed_time_function(project):
    """`dc 0 pulse(...)` / `dc 0.7 sin(...)` are time-varying sources too."""
    tb = put(project / 'phase3/analog/unit/tb_dcpulse.sp', CLOCKED_TB.replace(
        'vclk c 0 pulse(0 1 1u', 'vclk c 0 dc 0 pulse(0 1 1u').replace(
        'va a 0 pwl(0n 0 100n 1e-4 1m 1e-4)', 'va a 0 1e-4'))
    with pytest.raises(ValueError, match='not its workload'):
        producer.op_deck(project, 'unit', tb, Path('/w/post.sp'), 105)


# --- reviewer rev-adc-em r3 probes (expected to FAIL on 783e6b4371) ---

def test_rev3_reset_interval_must_be_the_declared_conversion_length(project, monkeypatch, tmp_path_factory):
    """Declared conversion 4 clock periods; the captured reset repeats every 2
    (a glitch, the wrong net, or a different counter): the window between two
    reset starts is not the declared conversion and must not PASS."""
    fake_tools(monkeypatch, {})
    put(project / 'input/docs/spec.md', DOC)
    tb = put(project / 'phase3/analog/unit/tb_clk.sp', CLOCKED_TB)
    out = tmp_path_factory.mktemp('em')
    extraction = producer.extract(project, 'unit', container='c', pdk_root='/pdk', out_dir=out / 'x')
    _fake_transient(monkeypatch, 10e-6, (3e-6, 2e-6, 0.5e-6))
    result = producer.measure_tran(project, 'unit', extraction, testbench=tb, temperature_c=105,
                                   workload=declared(), container='c', out_dir=out / 'tran')
    graded = _grade(project, result['case'])
    assert graded['workload_rule']['conversion']['measured_conversion_periods'] == pytest.approx(2, abs=.2)
    assert graded['status'] != 'PASS', graded


def test_rev3_netgen_unique_match_must_be_the_final_verdict(project, monkeypatch, tmp_path_factory):
    """A subcircuit line 'Circuits match uniquely.' followed by a top-level
    mismatch is not a unique match of the reset net."""
    fake_tools(monkeypatch, {})
    put(project / 'input/docs/spec.md', DOC)
    tb = put(project / 'phase3/analog/unit/tb_clk.sp', CLOCKED_TB)
    out = tmp_path_factory.mktemp('em')
    extraction = producer.extract(project, 'unit', container='c', pdk_root='/pdk', out_dir=out / 'x')
    _fake_transient(monkeypatch, 10e-6, (3e-6, 4e-6, 0.5e-6))
    inner = a8._docker_exec

    def tools(container, cmd, timeout=900, *, marker=None, log_path=None):
        rc, o, e = inner(container, cmd, marker=marker)
        if 'netgen' in cmd:
            work = Path(cmd.split('cd ', 1)[1].split(' &&', 1)[0])
            put(work / 'netgen_reset.out', 'Subcircuit summary:\nCircuits match uniquely.\n'
                'Final result: Netlists do not match.\n')
        return rc, o, e
    monkeypatch.setattr(a8, '_docker_exec', tools)
    result = producer.measure_tran(project, 'unit', extraction, testbench=tb, temperature_c=105,
                                   workload=declared(), container='c', out_dir=out / 'tran')
    assert _grade(project, result['case'])['status'] != 'PASS'


@pytest.mark.parametrize('match,netgen_rc,final,wire_scale,expected', [
    ('', 0, 'Circuits match uniquely.', 1, 'NOT_MEASURED'),
    ('VIBEIC_MATCH unrelated rst#\n', 0, 'Circuits match uniquely.', 1, 'NOT_MEASURED'),
    ('VIBEIC_MATCH rst other#\nVIBEIC_MATCH rst rst#\n', 0, 'Circuits match uniquely.', 1, 'NOT_MEASURED'),
    ('VIBEIC_MATCH rst other#\nVIBEIC_MATCH rst rst#\n', 0, 'Circuits match uniquely.', 20, 'FAIL'),
    ('VIBEIC_MATCH rst rst#\n', 1, 'Circuits match uniquely.', 1, 'NOT_MEASURED'),
    ('VIBEIC_MATCH rst rst#\n', 0, 'Circuits do not match uniquely.', 1, 'NOT_MEASURED'),
])
def test_reset_correspondence_requires_a_single_successful_native_match(
    project, monkeypatch, tmp_path_factory, match, netgen_rc, final, wire_scale, expected
):
    fake_tools(monkeypatch, {})
    put(project / 'input/docs/spec.md', DOC)
    tb = put(project / 'phase3/analog/unit/tb_clk.sp', CLOCKED_TB)
    out = tmp_path_factory.mktemp('em')
    extraction = producer.extract(project, 'unit', container='c', pdk_root='/pdk', out_dir=out / 'x')
    _fake_transient(monkeypatch, 10e-6, (3e-6, 4e-6, 0.5e-6), wire_scale=wire_scale)
    inner = a8._docker_exec

    def tools(container, cmd, timeout=900, *, marker=None, log_path=None):
        if 'netgen' in cmd:
            work = Path(cmd.split('cd ', 1)[1].split(' && ', 1)[0])
            put(work / 'netgen_reset.out', f'Final result: {final}\n')
            return netgen_rc, match, ''
        return inner(container, cmd, marker=marker)

    monkeypatch.setattr(a8, '_docker_exec', tools)
    result = producer.measure_tran(project, 'unit', extraction, testbench=tb, temperature_c=105,
                                   workload=declared(), container='c', out_dir=out / 'tran')
    graded = _grade(project, result['case'])
    assert not graded['workload_rule']['covers_declared_conversion'], graded
    assert graded['status'] == expected, graded


@pytest.mark.parametrize('damage', ['missing', 'empty', 'truncated', 'duplicate', 'stale', 'foreign'])
@pytest.mark.parametrize('wire_scale,expected', [(1, 'NOT_MEASURED'), (20, 'FAIL')])
@pytest.mark.parametrize('matched_during_measurement', [False, True])
def test_unusable_reset_log_does_not_erase_observed_wire_failure(
    project, monkeypatch, tmp_path_factory, damage, wire_scale, expected, matched_during_measurement
):
    fake_tools(monkeypatch, {})
    put(project / 'input/docs/spec.md', DOC)
    tb = put(project / 'phase3/analog/unit/tb_clk.sp', CLOCKED_TB)
    out = tmp_path_factory.mktemp('em')
    extraction = producer.extract(project, 'unit', container='c', pdk_root='/pdk', out_dir=out / 'x')
    _fake_transient(monkeypatch, 10e-6, (3e-6, 4e-6, 0.5e-6), wire_scale=wire_scale)
    inner = a8._docker_exec

    def tools(container, cmd, timeout=900, *, marker=None, log_path=None):
        if 'netgen' in cmd and not matched_during_measurement:
            return 1, '', ''
        return inner(container, cmd, marker=marker)

    monkeypatch.setattr(a8, '_docker_exec', tools)
    result = producer.measure_tran(project, 'unit', extraction, testbench=tb, temperature_c=105,
                                   workload=declared(), container='c', out_dir=out / 'tran')
    receipt = Path(result['case']['receipt'])
    record = json.loads(receipt.read_text())
    assert record['analysis']['workload_rule']['covers_declared_conversion'] is matched_during_measurement
    log = next(Path(path) for path in record['outputs'] if Path(path).name == 'netgen_reset.log')
    if damage == 'missing':
        log.unlink()
    elif damage == 'empty':
        put(log, '')
    elif damage == 'truncated':
        put(log, 'VIBEIC_MATCH rst rst#\nFinal result: Circuits match uniquely.\nnetgen rc=')
    elif damage == 'duplicate':
        put(log, 'VIBEIC_MATCH rst rst#\nVIBEIC_MATCH rst other#\n'
                 'netgen rc=0\nFinal result: Circuits match uniquely.\n')
    elif damage == 'stale':
        put(log, 'VIBEIC_MATCH rst old_reset#\nnetgen rc=0\n'
                 'Final result: Circuits match uniquely.\n')
    else:
        foreign = put(out / 'other-project' / log.name,
                      'VIBEIC_MATCH rst rst#\nnetgen rc=0\nFinal result: Circuits match uniquely.\n')
        record['outputs'] = [str(foreign) if path == str(log) else path for path in record['outputs']]
        put(receipt, json.dumps(record))
    graded = _grade(project, result['case'])
    assert graded['workload_rule']['covers_declared_conversion'] is False, graded
    assert graded['status'] == expected, graded


@pytest.mark.parametrize('damage', ['missing-source', 'empty-source', 'short-source', 'missing-declaration',
                                   'nonfinite-count', 'foreign-declaration', 'other-instance',
                                   'missing-bench', 'empty-bench', 'short-bench', 'duplicate-bench',
                                   'stale-bench', 'other-bench-instance', 'nonfinite-bench',
                                   'truncated-tran', 'foreign-bench'])
@pytest.mark.parametrize('wire_scale,expected', [(1, 'NOT_MEASURED'), (20, 'FAIL')])
def test_lost_workload_declaration_does_not_erase_observed_wire_failure(
    project, monkeypatch, tmp_path_factory, damage, wire_scale, expected
):
    fake_tools(monkeypatch, {})
    source = put(project / 'input/docs/spec.md', DOC)
    tb = put(project / 'phase3/analog/unit/tb_clk.sp', CLOCKED_TB)
    out = tmp_path_factory.mktemp('em')
    extraction = producer.extract(project, 'unit', container='c', pdk_root='/pdk', out_dir=out / 'x')
    _fake_transient(monkeypatch, 10e-6, (3e-6, 4e-6, 0.5e-6), wire_scale=wire_scale)
    result = producer.measure_tran(project, 'unit', extraction, testbench=tb, temperature_c=105,
                                   workload=declared(), container='c', out_dir=out / 'tran')
    case = result['case']
    baseline = _grade(project, case)
    assert baseline['status'] == ('FAIL' if wire_scale > 1 else 'PASS'), baseline
    assert baseline['workload_rule']['covers_declared_conversion'], baseline
    if damage == 'missing-source':
        source.unlink()
    elif damage == 'empty-source':
        put(source, '')
    elif damage == 'short-source':
        put(source, DOC.splitlines()[0] + '\n')
    elif damage == 'missing-declaration':
        case.pop('workload')
    elif damage == 'nonfinite-count':
        case['workload']['periods'] = float('nan')
    elif damage == 'foreign-declaration':
        put(source.with_name('older.md'), DOC)
        case['workload']['source'] = 'input/docs/older.md:1'
    elif damage == 'missing-bench':
        tb.unlink()
    elif damage == 'empty-bench':
        put(tb, '')
    elif damage == 'short-bench':
        put(tb, CLOCKED_TB.replace('vref r 0 0.5\n', ''))
    elif damage == 'duplicate-bench':
        put(tb, CLOCKED_TB.replace('xdut a 0 unit', 'xdut a 0 unit\nxdut a 0 unit'))
    elif damage == 'stale-bench':
        put(tb, CLOCKED_TB.replace('30u', '5u'))
    elif damage == 'other-bench-instance':
        put(tb, CLOCKED_TB.replace('xdut a 0 unit', 'xother a 0 unit'))
    elif damage == 'nonfinite-bench':
        put(tb, CLOCKED_TB.replace('vref r 0 0.5', 'vref r 0 NaN'))
    elif damage == 'truncated-tran':
        put(tb, CLOCKED_TB.replace('tran 5n 30u', 'tran 5n 3e-'))
    elif damage == 'foreign-bench':
        case['testbench'] = str(put(out / 'other-project' / tb.name, CLOCKED_TB))
    else:
        case['workload']['reset'] = {**case['workload']['reset'], 'node': 'some_other_instance.rst'}
    graded = _grade(project, case)
    assert graded['status'] == expected, graded
    assert not graded['workload_covered'], graded
    if expected == 'FAIL':
        assert graded['violations'] == baseline['violations'], graded


def test_the_deck_saves_each_pdk_resistor_body_current(tmp_path):
    """One .save card per extracted instance whose PDK subcircuit has one
    body-current element (rppd -> NR1, r3_cmc `ibody`), after `.save all`."""
    models = tmp_path / "models"; models.mkdir()
    (models / "cornerRES.lib").write_text(".lib res_typ\n.include resistors_mod.lib\n.endl\n")
    (models / "resistors_mod.lib").write_text(".subckt rppd 1 2 bn\nNR1 1 bn 2 dt rmod_rppd L=1u W=1u\n"
                                              ".model rmod_rppd r3_cmc\n.ends rppd\n")
    work = tmp_path / "work"; work.mkdir()
    post = work / "post.sp"; post.write_text(".lib ../models/cornerRES.lib res_typ\n")
    raw = work / "blk.spice"
    raw.write_text(".subckt blk__em a b vss\nX7 a n1 vss rppd w=0.5u l=2u\nR0 n1 b 1\n.ends blk__em\n")
    deck = "* tb\nv1 a 0 1\nxdut a 0 0 blk\n.save all\n.op\n.end\n"
    out = producer._with_body_saves(deck, "blk", {"post": post, "raw": raw})
    assert out == deck.replace(".save all\n", ".save all\n.save @n.xdut.xrcx.xnative.x7.nr1[ibody]\n")


@pytest.mark.parametrize("final,port_errors", [("Circuits match uniquely.", False),
                                                ("Netlists match uniquely with port errors.", True)])
def test_the_reset_trace_records_netgens_final_verdict(project, monkeypatch, tmp_path_factory, final, port_errors):
    """Review r5 T1: "match uniquely with port errors" passes R10 (port errors
    do not change the internal net pairing) and is recorded in the grade."""
    fake_tools(monkeypatch, {})
    put(project / 'input/docs/spec.md', DOC)
    tb = put(project / 'phase3/analog/unit/tb_clk.sp', CLOCKED_TB)
    out = tmp_path_factory.mktemp('em')
    extraction = producer.extract(project, 'unit', container='c', pdk_root='/pdk', out_dir=out / 'x')
    _fake_transient(monkeypatch, 10e-6, (3e-6, 4e-6, 0.5e-6))
    inner = a8._docker_exec

    def tools(container, cmd, timeout=900, *, marker=None, log_path=None):
        rc, o, e = inner(container, cmd, marker=marker)
        if 'netgen' in cmd:
            work = Path(cmd.split('cd ', 1)[1].split(' &&', 1)[0])
            put(work / 'netgen_reset.out', f'Final result: {final}\n')
        return rc, o, e
    monkeypatch.setattr(a8, '_docker_exec', tools)
    result = producer.measure_tran(project, 'unit', extraction, testbench=tb, temperature_c=105,
                                   workload=declared(), container='c', out_dir=out / 'tran')
    match = _grade(project, result['case'])['reset_match']
    assert match['port_errors'] is port_errors and match['final_results'] == [final]
    assert match['source_node'] == 'rst' and match['layout_net'] == 'rst#'
