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
