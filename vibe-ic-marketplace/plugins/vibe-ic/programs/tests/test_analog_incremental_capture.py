"""Native-instrument controls; synthetic arithmetic is never silicon evidence."""
import json
import gzip
import math
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import analog_incremental_capture as capture


def _timing():
    return {"kind": "source_derived_sc_transfer_gates_v1",
            "columns": ["v(xdut.transfer_n)", "v(xdut.transfer_p)"],
            "groups": [{"capacitor": "sample_unit", "n_gate": "v(xdut.transfer_n)",
                        "p_gate": "v(xdut.transfer_p)"}]}


def _declaration(*, delay=1):
    return {"window_clocks": 4, "order": 1, "coeff": .25,
            "feedback_delay_clocks": delay, "native_timing": _timing()}


def _dump(path, *, moving=False, truncated=False, assert_at=5.5):
    rows = []
    for tick in range(0, 61 if truncated else 81):
        t = tick / 10
        reset = 0 if 1.5 <= t < 2.5 or assert_at <= t < 6.5 else 1.2
        # Reset period4 has three actual transfer pulses; the final sampled
        # decision is reset-active and cannot add a fourth recurrence update.
        slot = math.floor(t - 1 + 1e-9)
        bit = 0 if slot in (2, 4) else 1.2
        transfer = (tick % 10) >= 6
        rows.append(f"{t:.17g} {bit} {reset} {0.7 + (t / 100 if moving else 0):.17g} "
                    f"{1.2 if transfer else 0} {0 if transfer else 1.2}")
    path.write_text("time output reset input v(xdut.transfer_n) v(xdut.transfer_p)\n" + "\n".join(rows))
    return path


def test_reset_alignment_discards_startup_and_decodes_complete_conversion(tmp_path):
    out = capture.decode_capture(_dump(tmp_path / "wave.dat"), (1, 1, 1.2),
        _declaration(), {})
    assert len(out["conversions"]) == 1
    assert out["conversions"][0]["decoded"] == 0  # +,-,unused; the old4-update kernel wrongly credited +1/4
    assert out["conversions"][0]["clock_slots"] == 3
    assert out["conversions"][0]["active_update_clocks"] == 3
    assert out["conversions"][0]["reset_period_clocks"] == 4
    assert out["conversions"][0]["ignored_zero_weight_decisions"] == 0
    assert out["conversions"][0]["excluded_reset_active_slots"] == 1
    # The bench exposes each conversion's sampled decisions for bit-exact calibration.
    assert out["conversions"][0]["decisions"] == [1.0, -1.0, 1.0]
    assert out["conversions"][0]["first_sample_s"] == pytest.approx(2.9)
    assert out["conversions"][0]["last_sample_s"] == pytest.approx(4.9)
    assert out["discarded_intervals"] == []


def test_low_phase_first_decision_after_release_is_not_skipped(tmp_path):
    # Native-style timing: reset releases just after clock fall; the first
    # registered decision follows that same falling edge, before the next rise.
    events = [(0, 1.2, 1.2), (1.5016e-6, 1.2, 1.2), (1.5017e-6, 1.2, 0),
              (2.5015e-6, 1.2, 0), (2.5016e-6, 1.2, 1.2),
              (2.5101e-6, 0, 1.2), (3.5101e-6, 1.2, 1.2), (4.5101e-6, 0, 1.2),
              (5.5016e-6, 0, 1.2), (5.5017e-6, 0, 0), (5.5101e-6, 1.2, 0),
              (6.5015e-6, 1.2, 0), (6.5016e-6, 1.2, 1.2), (7e-6, 1.2, 1.2)]
    path = tmp_path / "falling.dat"
    events += [(x * 1e-6, 0 if x < 3.51 else 1.2 if x < 4.51 else 0,
                1.2 if x < 5.5016 else 0) for x in (2.6, 2.99, 3.0, 3.6, 3.99, 4.0, 4.6, 4.99, 5.0)]
    events.sort()
    path.write_text("time output reset input v(xdut.transfer_n) v(xdut.transfer_p)\n" + "\n".join(
        f"{t:.17g} {bit} {reset} .7 {1.2 if .6 <= (t * 1e6 % 1) < .9999 else 0} "
        f"{0 if .6 <= (t * 1e6 % 1) < .9999 else 1.2}" for t, bit, reset in events))
    result = capture.decode_capture(path, (1e-6, 1e-6, 1.2),
        _declaration(), {"held_input_v": .7})
    conversion = result["conversions"][0]
    assert conversion["release_s"] == pytest.approx(2.50155e-6)
    assert conversion["first_sample_s"] == pytest.approx(2.9e-6)
    assert conversion["clock_slots"] == 3 and conversion["ignored_zero_weight_decisions"] == 0
    assert conversion["decoded"] == 0  # -,+,unused; no final feedback update during reset


@pytest.mark.parametrize("kwargs", [{"moving": True}, {"truncated": True}])
def test_moving_or_incomplete_conversion_is_not_credited(tmp_path, kwargs):
    out = capture.decode_capture(_dump(tmp_path / "wave.dat", **kwargs), (1, 1, 1.2),
        _declaration(), {})
    assert out["conversions"] == []


def test_reset_cannot_mask_a_decision_with_nonzero_decode_weight(tmp_path):
    result = capture.decode_capture(_dump(tmp_path / "wave.dat", assert_at=5.8), (1, 1, 1.2),
        _declaration(delay=0), {})
    assert not result["conversions"]
    assert result["discarded_intervals"][0]["reason"] == "transfer_pulse_overlaps_reset"


def test_native_input_must_match_the_executed_held_stimulus(tmp_path):
    result = capture.decode_capture(_dump(tmp_path / "wave.dat"), (1, 1, 1.2),
        _declaration(), {"held_input_v": .8})
    assert not result["conversions"]
    assert result["discarded_intervals"][0]["reason"] == "native_input_differs_from_executed_stimulus"


def test_lossless_gzip_preserves_every_capture_byte_and_decoded_value(tmp_path):
    path = _dump(tmp_path / "wave.dat")
    original = path.read_bytes()
    declaration = _declaration()
    decoded = capture.decode_capture(path, (1, 1, 1.2), declaration, {})
    receipt = capture.compress_capture(path)
    assert not path.exists()
    compressed = Path(receipt["path"])
    assert gzip.decompress(compressed.read_bytes()) == original
    assert capture.decode_capture(compressed, (1, 1, 1.2), declaration, {}) == decoded


def test_failed_compression_preserves_original_capture(tmp_path, monkeypatch):
    path = _dump(tmp_path / "wave.dat")
    before = path.read_bytes()
    def failed_copy(*args, **kwargs):
        raise OSError("capture write failed")
    monkeypatch.setattr(capture.shutil, "copyfileobj", failed_copy)
    with pytest.raises(OSError, match="capture write failed"):
        capture.compress_capture(path)
    assert path.read_bytes() == before
    assert not path.with_name(path.name + ".gz").exists()


def test_capture_missing_first_sample_is_refused(tmp_path):
    path = tmp_path / "late.dat"
    path.write_text("2 1.2 1.2 .7\n3 1.2 1.2 .7\n")
    with pytest.raises(ValueError, match="first sampling instant"):
        capture.sampled_capture(path, 1, 1, 1.2)


def test_delayed_recurrence_uses_observed_updates_not_reset_period(tmp_path):
    declaration = _declaration()
    declaration['order'] = 2
    result = capture.decode_capture(_dump(tmp_path / 'wave.dat'), (1, 1, 1.2), declaration, {})
    conversion, = result['conversions']
    assert conversion['clock_slots'] == 3 and conversion['reset_period_clocks'] == 4
    bits = [1., -1., 1.]
    x1 = x2 = previous_bit = 0.
    for bit in bits:
        x2 += .25 * (x1 - previous_bit)
        x1 += .25 * (.1 - previous_bit)
        previous_bit = bit
    normalizer = sum(capture.decimator.input_weights(3, 2, .25))
    assert conversion['decoded'] == pytest.approx(.1 - x2 / normalizer)
    assert conversion['decoded'] == pytest.approx(1 / 3)
    # The old period4 kernel gives the final active bit nonzero future credit.
    old, _ = capture.decimator.decimate([*bits, -1.], 4, 2, .25, 1)
    assert old[0] == pytest.approx(5 / 6)


def test_all_four_updates_are_retained_when_observed_before_reset(tmp_path):
    result = capture.decode_capture(_dump(tmp_path / 'wave.dat', assert_at=6.05),
                                    (1, 1, 1.2), _declaration(), {})
    conversion, = result['conversions']
    assert conversion['clock_slots'] == conversion['reset_period_clocks'] == 4
    assert conversion['excluded_reset_active_slots'] == 0


def test_propagated_transfer_closure_can_cross_ideal_clock_boundary(tmp_path):
    path = _dump(tmp_path / 'wave.dat')
    lines = path.read_text().splitlines()
    for index in range(1, len(lines)):
        fields = lines[index].split()
        phase = int(round(float(fields[0]) * 10)) % 10
        enabled = phase >= 6 or phase == 0  # falls0.05period after ideal boundary
        fields[4:] = ['1.2', '0'] if enabled else ['0', '1.2']
        lines[index] = ' '.join(fields)
    path.write_text('\n'.join(lines))
    result = capture.decode_capture(path, (1, 1, 1.2), _declaration(), {})
    conversion, = result['conversions']
    assert conversion['active_update_clocks'] == 3
    assert conversion['decoded'] == 0


@pytest.mark.parametrize('fault', ['missing_pulse', 'midwindow_reset', 'missing_reset'])
def test_inconsistent_transfer_or_reset_intervals_refuse(tmp_path, fault):
    path = _dump(tmp_path / 'wave.dat')
    lines = path.read_text().splitlines()
    for index in range(1, len(lines)):
        fields = lines[index].split(); when = float(fields[0])
        if fault == 'missing_pulse' and 3.5 <= when <= 4:
            fields[4:] = ['0', '1.2']
        if fault == 'midwindow_reset' and 3.2 <= when < 3.4:
            fields[2] = '0'
        if fault == 'missing_reset' and when >= 2.5:
            fields[2] = '1.2'
        lines[index] = ' '.join(fields)
    path.write_text('\n'.join(lines))
    assert not capture.decode_capture(path, (1, 1, 1.2), _declaration(), {})['conversions']


def test_phase_header_must_name_the_actual_derived_vectors(tmp_path):
    path = _dump(tmp_path / 'wave.dat')
    path.write_text(path.read_text().replace('v(xdut.transfer_n)', 'v(xdut.other_node)'))
    with pytest.raises(ValueError, match='phase header differs'):
        capture.decode_capture(path, (1, 1, 1.2), _declaration(), {})


def test_legacy_reset_only_capture_has_no_guessed_update_count(tmp_path):
    declaration = _declaration(); declaration.pop('native_timing')
    result = capture.decode_capture(_dump(tmp_path / 'wave.dat'), (1, 1, 1.2), declaration, {})
    assert not result['conversions']
    assert result['discarded_intervals'] == [{'reason': 'native_transfer_phase_attribution_absent'}]


def test_coherent_fit_counts_harmonics_as_distortion():
    values = [0.3 + 0.7 * math.sin(2 * math.pi * 9 * n / 64)
              + 0.007 * math.sin(2 * math.pi * 27 * n / 64) for n in range(64)]
    result = capture.fit_coherent_sndr(values, 9, 14)
    assert result["status"] == "FAIL"
    assert result["measurements"]["sndr_db"] == pytest.approx(40, abs=1e-10)
    assert result["measurements"]["enob"] == pytest.approx((40 - 1.76) / 6.02)


def test_constant_and_perfect_arithmetic_cannot_manufacture_enob():
    assert capture.fit_coherent_sndr([1.0] * 64, 9, 14)["status"] == "FAIL"
    ideal = [math.sin(2 * math.pi * 9 * n / 64) for n in range(64)]
    assert capture.fit_coherent_sndr(ideal, 9, 14)["status"] == "NOT_MEASURED"
    with pytest.raises(ValueError, match="three harmonics"):
        capture.fit_coherent_sndr(ideal[:54], 9, 14)


def test_pass_word_without_native_execution_is_not_evidence():
    result = capture.coherent_sndr([{"status": "PASS", "settings": {"phase_index": 0},
        "decoded": {"conversions": [{"decoded": 0.2}]}}], 64, 9, 14)
    assert result["status"] == "NOT_MEASURED"
    assert "executed include closure" in result["detail"]


@pytest.mark.parametrize("line", [";;RESIDUAL_FAIL x", "Error: transient analysis failed", "fatal error: model", "timestep too small"])
def test_native_failure_text_is_decisive(line):
    assert capture.native_failed(line)


def _template(tmp_path):
    from test_analog_resolution_stimulus import _deck, _spec, _topo
    source = tmp_path / "source.sp"
    source.write_text(_deck(stop_ns=560000))
    spec = _spec(enob=14, osr=8)
    topology = _topo()
    topology["conversion_mode"] = "incremental"
    topology["constants"] = {"window_clocks": 8, "feedback_delay_clocks": 1}
    topology["stage_expansion"] = {"count_from": "order", "stages": 2,
                                  "coefficients": [0.25, 0.25], "chain": ["ain", "n1", "n2"]}
    topology["loop_probe"] = {"coefficient_devices": {"sampling": "sample{i}",
        "feedback": "feedback{i}", "integrating": "store{i}"}}
    devices = []
    def pair(name, a, b, n="transfer_n", p="transfer_p"):
        devices.extend([{"name": "mn_" + name, "role": "nmos", "nets": [a, n, b, "vss"]},
                        {"name": "mp_" + name, "role": "pmos", "nets": [a, p, b, "vdd"]}])
    for stage in (1, 2):
        summing, out = f"sum{stage}", f"n{stage}"
        devices.extend([{"name": f"store{stage}", "role": "capacitor", "nets": [summing, out]},
                        {"name": f"mn_amplifier{stage}", "role": "nmos",
                         "nets": [f"drain{stage}", summing, "vss", "vss"]}])
        pair(f"reset{stage}", summing, out, "reset_on", "reset_b")
        for branch, source_net in (("sample", "ain" if stage == 1 else "n1"), ("feedback", "reference_state")):
            name = f"{branch}{stage}"
            bottom, top = name + "_bottom", name + "_top"
            devices.append({"name": name, "role": "capacitor", "nets": [bottom, top]})
            pair(name + "_transfer", top, summing)
            pair(name + "_reference", top, "vcm", "sample_on", "sample_off")
            pair(name + "_sample", bottom, source_net, "sample_on", "sample_off")
            pair(name + "_return", bottom, "vcm")
    topology["devices"] = devices
    cards = []
    for device in devices:
        if len(device['nets']) == 2:
            cards.append('c_' + device['name'] + ' ' + ' '.join(device['nets']) + ' 1p')
        else:
            cards.append('m_' + device['name'] + ' ' + ' '.join(device['nets'])
                         + (' NTEST' if device['role'] == 'nmos' else ' PTEST') + ' w=1u l=1u')
    source.write_text(source.read_text().replace('.ends conv', '\n'.join(cards) + '\n.ends conv'))
    return source, spec, topology


def test_held_deck_keeps_delivered_circuit_clock_and_numerical_settings(tmp_path):
    source, spec, topology = _template(tmp_path)
    text, clock, declaration = capture.prepare_deck(source, spec, topology,
        {"reset_node": "xdut.reset_b", "held_input_v": 0.8}, tmp_path)
    assert "r1 ain dout 1k" in text
    assert "v_clk clk 0 pulse(0 1.8 0n 1n 1n 499n 1000n)" in text
    assert "v_ain ain 0 0.80000000000000004" in text
    assert "sin(" not in text.casefold()
    assert declaration["window_clocks"] == 8
    assert clock == pytest.approx((0.0, 1e-6, 1.8))
    assert "v(xdut.reset_b)" in text and "set num_threads=4" in text
    assert source.read_text().count("meas tran vavg") == 1


def test_reset_and_held_level_must_be_explicit(tmp_path):
    source, spec, topology = _template(tmp_path)
    with pytest.raises(ValueError, match="reset node"):
        capture.prepare_deck(source, spec, topology, {"held_input_v": 0.8}, tmp_path)
    with pytest.raises(ValueError, match="held input"):
        capture.prepare_deck(source, spec, topology, {"reset_node": "xdut.reset_b"}, tmp_path)


def test_precision_settings_are_explicit_and_recordable(tmp_path):
    source, spec, topology = _template(tmp_path)
    settings = {"reset_node": "xdut.reset_b", "held_input_v": 0.8,
                "numerical_options": {"reltol": 1e-6, "vntol": 1e-8, "abstol": 1e-15, "method": "gear"}}
    text, _, _ = capture.prepare_deck(source, spec, topology, settings, tmp_path)
    assert "method=gear maxord=2" in text and "abstol=" in text
    settings["numerical_options"]["method"] = "gear; alter circuit"
    with pytest.raises(ValueError, match="integration method"):
        capture.prepare_deck(source, spec, topology, settings, tmp_path)


def test_declared_dut_must_be_in_the_actual_include_closure(tmp_path):
    source, spec, topology = _template(tmp_path)
    text = source.read_text()
    body = text[text.index(".subckt"):text.index(".ends conv") + len(".ends conv")]
    actual = tmp_path / "actual DUT.sp"; actual.write_text(body)
    unrelated = tmp_path / "declared.sp"; unrelated.write_text(body.replace("1k", "2k"))
    source.write_text(text.replace(body, '.include "actual DUT.sp"'))
    spec_path, topology_path = tmp_path / "spec.json", tmp_path / "topology.json"
    spec_path.write_text(json.dumps(spec)); topology_path.write_text(json.dumps(topology))
    def forbidden(*args):
        pytest.fail("native launched for a DUT absent from the actual include closure")
    result = capture.run_point(tmp_path, unrelated, source, spec_path, topology_path,
        {"reset_node": "xdut.reset_b", "held_input_v": .8}, tmp_path / "native", forbidden)
    assert result["status"] == "NOT_MEASURED" and "include closure" in result["detail"]
    assert result["executions"] == []
    assert not capture.declared_dut_consumed(result["native_inputs"])
    views = dict(result["native_inputs"])
    views["netlist"] = {"path": str(actual), "sha256": capture.bound.sha(actual)}
    assert capture.declared_dut_consumed(views)


def _series(tmp_path, monkeypatch):
    """Isolate series arithmetic; provenance itself is tested separately."""
    monkeypatch.setattr(capture, "validate_point", lambda point: (True, "component fixture"))
    monkeypatch.setattr(capture, "decoded_point", lambda point: point["decoded"])
    monkeypatch.setattr(capture, "write_decoder_replay", lambda point, path: {"decoded": point["decoded"],
        "receipt": {"path": str(path), "sha256": "synthetic instrument fixture"}})
    spec = tmp_path / "spec.json"
    spec.write_text(json.dumps({"specs": [{"name": "enob", "min": 14}]}))
    views = {role: {"path": str(spec), "sha256": "fixture"} for role in ("spec", "netlist", "topology", "testbench")}
    points = []
    for n in range(64):
        angle = 2 * math.pi * 9 * n / 64
        vin = 0.6 + 0.3 * math.sin(angle)
        points.append({"status": "PASS", "native_inputs": dict(views), "image": "fixture-image",
            "settings": {"phase_index": n, "series_length": 64, "tone_bin": 9, "dc_offset_v": 0.6, "amplitude_v": 0.3},
            "decoded": {"conversions": [{"input_v": vin, "decoded": vin + .003 * math.sin(3 * angle)}]}})
    return points


def test_series_binds_native_inputs_to_phase_and_source_target(tmp_path, monkeypatch):
    points = _series(tmp_path, monkeypatch)
    assert capture.coherent_sndr(points, 64, 9, 14)["measurements"]["sndr_db"] == pytest.approx(40)
    assert "source ENOB" in capture.coherent_sndr(points, 64, 9, 6)["detail"]
    points[1]["settings"]["phase_index"], points[2]["settings"]["phase_index"] = 2, 1
    result = capture.coherent_sndr(points, 64, 9, 14)
    assert result["status"] == "NOT_MEASURED" and "coherent phase" in result["detail"]


def test_series_rejects_mixed_model_context_and_missing_points(tmp_path, monkeypatch):
    points = _series(tmp_path, monkeypatch)
    assert capture.coherent_sndr(points[:-1], 64, 9, 14)["status"] == "NOT_MEASURED"
    points[-1]["native_inputs"]["include:model"] = {"path": "fixture", "sha256": "changed"}
    result = capture.coherent_sndr(points, 64, 9, 14)
    assert result["status"] == "NOT_MEASURED" and "DUT/model/stimulus" in result["detail"]


@pytest.mark.parametrize("change", [{"numerical_options": {"reltol": 1e-3}}, {"sample_fraction": .8}])
def test_score_refuses_mixed_common_numerical_or_sampling_settings(tmp_path, monkeypatch, change):
    points = _series(tmp_path, monkeypatch)
    points[-1]["settings"].update(change)
    result = capture.coherent_sndr(points, 64, 9, 14)
    assert result["status"] == "NOT_MEASURED" and "common measurement settings" in result["detail"]


@pytest.mark.parametrize("code,line,status", [(1, "", "FAIL"), (0, ";;RESIDUAL_FAIL native", "FAIL"),
                                             (143, "", "NOT_MEASURED"), (143, ";;RESIDUAL_FAIL native", "FAIL")])
def test_cached_pass_cannot_hide_native_failure_or_interruption(tmp_path, monkeypatch, code, line, status):
    points = _series(tmp_path, monkeypatch)
    log = tmp_path / "ngspice.log"; log.write_text(line)
    points[0]["executions"] = [{"returncode": code, "log": str(log), "log_sha256": capture.bound.sha(log)}]
    assert capture.coherent_sndr(points, 64, 9, 14)["status"] == status


@pytest.mark.parametrize('code,line,status', [(124, '', 'NOT_MEASURED'),
    (124, ';;RESIDUAL_FAIL actual numerical error', 'FAIL'),
    (124, 'fatal error: actual native analysis', 'FAIL'), (1, '', 'FAIL')])
def test_current_raw_value_does_not_turn_a_timeout_into_design_failure(tmp_path, code, line, status):
    project, _settings, directory, record = _method_record(tmp_path)
    assert record['decoded']['conversions']  # Real decoder output from this finite software-fixture capture.
    execution = record['executions'][0]
    log = Path(execution['log']); log.write_text(line)
    execution.update(returncode=code, log_sha256=capture.bound.sha(log))
    assert capture.native_execution_failure(record) is (status == 'FAIL')
    assert capture.coherent_sndr([record], 64, 9, 14)['status'] == status
    paths = record['native_inputs']
    def native(deck, target):
        transcript = target / 'native.log'; transcript.write_text(line)
        return {'returncode': code, 'log': str(transcript), 'log_sha256': capture.bound.sha(transcript)}
    measured = capture.run_point(project, Path(paths['netlist']['path']), Path(paths['testbench']['path']),
        Path(paths['spec']['path']), Path(paths['topology']['path']), record['settings'], tmp_path / 'interrupted', native)
    assert measured['status'] == status and measured['decoded'] == {}


def test_consumer_replays_native_score_instead_of_trusting_cached_pass(tmp_path, monkeypatch):
    points = _series(tmp_path, monkeypatch)
    entries = []
    for n, point in enumerate(points):
        path = tmp_path / f"point-{n}.json"
        path.write_text(json.dumps(point)); entries.append({"path": str(path), "sha256": capture.bound.sha(path)})
    score = tmp_path / "score.json"
    score.write_text(json.dumps({"status": "PASS", "measurements": {"enob": 99}, "points": entries}))
    actual = capture.replay_score(score)
    assert actual["status"] == "FAIL" and actual["measurements"]["enob"] < 7
    (tmp_path / "point-0.json").write_text("{}")
    result = capture.replay_score(score)
    assert result["status"] == "NOT_MEASURED" and "settings" in result["detail"]


def _series_arguments(tmp_path, *, threads=1, cpus=2, workers=2, limit=3):
    bdir = tmp_path / "phase3/analog/converter"
    bdir.mkdir(parents=True)
    for name in ("converter.sp", "spec.json", "topology.json", "tb_converter.sp"):
        (bdir / name).write_text("{}")
    settings = tmp_path / "common.json"
    settings.write_text(json.dumps({"series_length": 64, "tone_bin": 9, "dc_offset_v": .6,
        "amplitude_v": .3, "reset_node": "xdut.reset_b", "threads": threads}))
    return [str(tmp_path), "--block", "converter", "--settings", str(settings), "--out", str(tmp_path / "native"),
        "--container", "test-container", "--image", "test-image", "--workers", str(workers), "--cpus", str(cpus),
        "--limit-points", str(limit)]


def test_series_never_launches_later_phases_before_native_control_is_complete(tmp_path, monkeypatch):
    args = _series_arguments(tmp_path)
    called = []
    def incomplete(argv):
        called.append(argv)
        destination = Path(argv[argv.index("--out") + 1])
        (destination / "result.json").write_text(json.dumps({"status": "NOT_MEASURED"}))
    monkeypatch.setattr(capture, "validate_point", lambda record: (False, "incomplete native reset interval"))
    assert capture.series_main(args, incomplete) == 2
    assert len(called) == 1
    assert "point-000" in called[0][called[0].index("--out") + 1]
    assert not (tmp_path / "native/point-001").exists()


def test_exact_running_point_prevents_duplicate_launch(tmp_path, monkeypatch):
    args = _series_arguments(tmp_path)
    monkeypatch.setattr(capture, "active_point", lambda path: True)
    def forbidden(argv):
        pytest.fail("duplicate native conversion launched")
    assert capture.series_main(args, forbidden) == 2


def test_series_refuses_thread_budget_before_native_launch(tmp_path):
    args = _series_arguments(tmp_path, threads=4, cpus=2)
    with pytest.raises(ValueError, match="CPU budget"):
        capture.series_main(args)


def test_series_generates_recorded_held_inputs_and_scores_only_native_points(tmp_path, monkeypatch):
    args = _series_arguments(tmp_path)
    launched, scored = [], []
    def native_fixture(argv):
        destination = Path(argv[argv.index("--out") + 1])
        settings = json.loads(Path(argv[argv.index("--settings") + 1]).read_text())
        launched.append(settings)
        (destination / "result.json").write_text(json.dumps({"status": "PASS", "settings": settings}))
    monkeypatch.setattr(capture, "validate_point", lambda record: (True, "orchestration component fixture"))
    monkeypatch.setattr(capture, "score_main", lambda argv: scored.append(argv) or 2)
    assert capture.series_main(args, native_fixture) == 2
    assert sorted(setting["phase_index"] for setting in launched) == [0, 1, 2]
    assert all(setting["threads"] == 1 and setting["openmp_wait_policy"] == "PASSIVE" for setting in launched)
    assert next(s for s in launched if s["phase_index"] == 0)["held_input_v"] == .6
    assert scored[0].count("--point") == 3
    assert scored[0][scored[0].index("--length") + 1] == "64"  # partial execution cannot shrink the required record


def test_series_prints_one_progress_line_per_finished_point(tmp_path, monkeypatch, capsys):
    args = _series_arguments(tmp_path)
    def native_fixture(argv):
        destination = Path(argv[argv.index("--out") + 1])
        settings = json.loads(Path(argv[argv.index("--settings") + 1]).read_text())
        (destination / "result.json").write_text(json.dumps({"status": "PASS", "settings": settings}))
    monkeypatch.setattr(capture, "validate_point", lambda record: (True, "orchestration component fixture"))
    monkeypatch.setattr(capture, "score_main", lambda argv: 0)
    assert capture.series_main(args, native_fixture) == 0
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines() if '"series_point"' in line]
    assert sorted(line["series_point"] for line in lines) == [0, 1, 2]
    assert sorted(line["finished"] for line in lines) == [1, 2, 3]
    assert all(line["status"] == "PASS" and line["of"] == 3 for line in lines)


def _method_record(tmp_path):
    """A small synthetic protocol capture with actual consumed-file hashing."""
    project = tmp_path / "project"
    bdir = project / "phase3/analog/converter"
    bdir.mkdir(parents=True)
    source, spec, topology = _template(bdir)
    topology["constants"]["window_clocks"] = 4
    text = source.read_text()
    body = text[text.index(".subckt"):text.index(".ends conv") + len(".ends conv")]
    netlist = bdir / "converter.sp"; netlist.write_text(body)
    template = bdir / "tb_converter.sp"; template.write_text(text.replace(body, '.include "converter.sp"'))
    source.unlink()
    spec_path, topology_path = bdir / "spec.json", bdir / "topology.json"
    spec_path.write_text(json.dumps(spec)); topology_path.write_text(json.dumps(topology))
    common = {"series_length": 64, "tone_bin": 9, "dc_offset_v": .7, "amplitude_v": .2,
              "reset_node": "xdut.reset_b", "threads": 1, "openmp_wait_policy": "PASSIVE"}
    common_path = project / "common.json"; common_path.write_text(json.dumps(common))
    directory = project / "native/point-000"; directory.mkdir(parents=True)
    settings = capture.phase_settings(common, 0)
    setting_path = directory / "settings.json"; setting_path.write_text(json.dumps(settings))
    text, clock, declaration = capture.prepare_deck(template, spec, topology, settings, directory)
    deck = directory / "conversion.sp"; deck.write_text(text)
    dump = _dump(directory / "conversion.dat")
    dump.write_text("\n".join(" ".join([f"{float(line.split()[0]) * 1e-6:.17g}", *line.split()[1:]])
        if line and line[0].isdigit() else line for line in dump.read_text().splitlines()))
    log = directory / "ngspice.log"
    log.write_text(f"Circuit: {text.splitlines()[0]}\nNo. of Data Rows : 81\n"
                   "Note: Simulation executed from .control section\n")
    views = {role: {"path": str(path), "sha256": capture.bound.sha(path)} for role, path in
        (("deck", deck), ("netlist", netlist), ("testbench", template), ("spec", spec_path),
         ("topology", topology_path), ("settings", setting_path))}
    views.update(capture.bound.consumed_input_views(project, deck))
    record = {"status": "PASS", "project": str(project), "settings": settings, "native_inputs": views,
        "image": "test-image", "clock": list(clock), "incremental_decode": declaration,
        "decoded": capture.decode_capture(dump, clock, declaration, settings),
        "capture": {"path": str(dump), "encoding": "raw"},
        "executions": [{"returncode": 0, "log": str(log), "log_sha256": capture.bound.sha(log)}]}
    assert capture.validate_point(record)[0], record["decoded"]
    (directory / "result.json").write_text(json.dumps(record))
    return project, common_path, directory, record


def test_series_runs_one_retained_dut_and_selected_nested_models(tmp_path, monkeypatch):
    import shlex
    from analog_mc_yield_run import _statistical_closure

    project, common, example, _ = _method_record(tmp_path)
    block = project / "phase3/analog/converter"
    net = block / "converter.sp"
    net.write_text('.lib "../../../models/entry.lib" tt\n' + net.read_text().replace("1k", "{load}"))
    models = project / "models"
    (models / "parts").mkdir(parents=True)
    (models / "entry.lib").write_text('.lib tt\n.inc "parts/values.inc"\n.endl tt\n'
                                     '.lib ff\n  .include "parts/fast.inc"\n.lib "unused.lib" fast\n.endl ff\n')
    fast = models / "parts/fast.inc"
    fast.write_text('.inc "other.inc"\n', encoding="utf-8-sig")
    other = fast.with_name("other.inc")
    other.write_text(".param load=4k\n")
    (models / "parts/values.inc").write_text(".param load=2k\n")
    (block / "parts").mkdir()
    leaf = block / "parts/values.inc"
    leaf.write_text(".param load=3k\n")
    series = project / "series"
    consumed = []

    def execute(deck, directory):
        text, files = _statistical_closure(project, deck, None)
        # ngspice opens the includes in both sections before expanding tt.
        lib = Path(files[2]["path"])
        inactive = Path(next(shlex.split(s)[1] for s in lib.read_text().splitlines() if "fast.inc" in s))
        assert inactive.is_relative_to(series) and inactive.is_file()
        nested = Path(shlex.split(inactive.read_text())[1])
        assert nested.is_relative_to(series) and nested.read_bytes() == other.read_bytes()
        # The launch directory takes precedence over the library directory.
        assert ".param load=3k" in text and "r1 ain dout {load}" in text
        assert "load=2k" not in text and "load=4k" not in text
        assert [f["section"] for f in files if f["section"]] == ["tt"]
        consumed.append([Path(f["path"]) for f in files[1:]])
        assert all(path.is_relative_to(series) for path in consumed[-1])
        log = directory / "ngspice.log"
        log.write_bytes((example / log.name).read_bytes())
        if len(consumed) == 1:
            (directory / "conversion.dat").write_bytes((example / "conversion.dat").read_bytes())
        return {"returncode": 0, "log": str(log)}

    def point(index):
        directory = series / f"point-{index:03d}"
        result = capture.run_point(project, net, block / "tb_converter.sp", block / "spec.json",
            block / "topology.json", capture.phase_settings(json.loads(common.read_text()), index),
            directory, execute)
        (directory / "result.json").write_text(json.dumps(result))
        return result

    assert capture.validate_point(point(0))[0]
    args = [str(project), "--block", "converter", "--settings", str(common), "--out", str(series),
            "--container", "", "--image", "fixture", "--limit-points", "1"]
    assert capture.series_main(args, lambda _: pytest.fail("launched twice")) == 2
    before = (series / "score.json").read_bytes()
    assert json.loads(before)["present"] == 1
    leaf.write_text(".param load=1k\n")
    monkeypatch.setattr(capture, "score_main", lambda _: pytest.fail("rescored stale input"))
    assert capture.series_main(args, lambda _: pytest.fail("restarted stale input")) == 2
    assert (series / "score.json").read_bytes() == before
    net.write_text("* replaced\n")
    assert point(1)["status"] == "NOT_MEASURED"  # No second waveform.
    assert consumed[0] == consumed[1]


def test_source_change_does_not_mask_later_native_failure(tmp_path):
    project, common, example, _ = _method_record(tmp_path)
    block = project / "phase3/analog/converter"
    net = block / "converter.sp"
    library = project / "models.lib"
    library.write_text(".lib tt\n.param r=1k\n.endl tt\n.lib ff\n.param r=2k\n.endl ff\n")
    net.write_text(f'.lib "{library}" tt\n' + net.read_text())
    series = project / "series"

    def execute(deck, directory):
        log = directory / "ngspice.log"
        if directory.name == "point-000":
            log.write_bytes((example / log.name).read_bytes())
            (directory / "conversion.dat").write_bytes((example / "conversion.dat").read_bytes())
        else:
            log.write_text("fatal error: native analysis\n")
        return {"log": str(log), "returncode": 0}

    for i, status in enumerate(("PASS", "FAIL")):
        directory = series / f"point-{i:03d}"
        record = capture.run_point(project, net, block / "tb_converter.sp", block / "spec.json",
            block / "topology.json", capture.phase_settings(json.loads(common.read_text()), i),
            directory, execute)
        assert record["status"] == status
        (directory / "result.json").write_text(json.dumps(record))
    library.write_text(library.read_text().replace("2k", "3k"))
    args = [str(project), "--block", "converter", "--settings", str(common),
            "--out", str(series), "--container", "", "--image", "fixture"]
    assert capture.series_main(args, lambda _: pytest.fail("relaunched")) == 1


def test_raw_and_lossless_gzip_points_remain_valid_but_bad_crc_refuses(tmp_path):
    _project, _settings, directory, record = _method_record(tmp_path)
    record["capture"] = capture.compress_capture(directory / "conversion.dat")
    assert capture.validate_point(record)[0]
    path = Path(record["capture"]["path"])
    damaged = bytearray(path.read_bytes())
    damaged[-8] ^= 1
    path.write_bytes(damaged)
    current, why = capture.validate_point(record)
    assert not current and "CRC" in why


def test_derived_decoder_replay_preserves_original_receipt_and_ignores_old_decoded_values(tmp_path):
    _project, _settings, directory, record = _method_record(tmp_path)
    point = directory / "result.json"
    record["decoded"] = {"conversions": [{"decoded": 99, "clock_slots": 3}], "alignment": "old_rising_edge_rule"}
    point.write_text(json.dumps(record))
    original = point.read_bytes()
    replay = capture.write_decoder_replay(record, point)
    assert point.read_bytes() == original
    assert replay["decoded"]["conversions"][0]["clock_slots"] == 3
    assert replay["decoded"]["conversions"][0]["decoded"] != 99
    receipt = json.loads(Path(replay["receipt"]["path"]).read_text())
    assert receipt["original_point"]["path"] == str(point.resolve())
    assert receipt["decoder"]["revision"] == capture.DECODER_REVISION
    assert receipt["capture"] == record["capture"]
    assert receipt["native_inputs"] == record["native_inputs"]
    record["settings"]["held_input_v"] = .8
    assert capture.write_decoder_replay(record, point)["decoded"] == replay["decoded"]
    assert point.read_bytes() == original


def test_native_failure_cannot_be_repaired_by_replaying_cached_decoded_values(tmp_path):
    _project, _settings, directory, record = _method_record(tmp_path)
    log = directory / "ngspice.log"; log.write_text(";;RESIDUAL_FAIL native current\n")
    record["executions"][0]["log_sha256"] = capture.bound.sha(log)
    record["decoded"]["conversions"][0]["decoded"] = 99
    point = directory / "result.json"; point.write_text(json.dumps(record))
    before = point.read_bytes()
    with pytest.raises(ValueError, match="failure"):
        capture.write_decoder_replay(record, point)
    assert capture.native_execution_failure(record)
    assert point.read_bytes() == before


def test_native_method_pass_does_not_manufacture_enob(tmp_path):
    project, settings, directory, _record = _method_record(tmp_path)
    entry = {"kind": "incremental_capture", "settings": str(settings), "result": str(directory.parent / "score.json")}
    def forbidden(*args):
        pytest.fail("valid retained native control should be reused")
    row = capture.consume_study(project, "converter", entry,
        {"container": "test-container", "image": "test-image", "cpus": 2, "workers": 2}, forbidden, "A06")
    assert row["status"] == "PASS", row
    assert row["definitions"] == ["enob"] and row["analyses"] == [".tran"]
    assert row["measurements"] == {}
    assert row["native_inputs"]["netlist"]["path"].endswith("converter.sp")


@pytest.mark.parametrize("bad_log", ["missing", "", "No. of Data Rows :", "No. of Data Rows : NaN",
                                   "No. of Data Rows : 0", "No. of Data Rows : 82",
                                   "No. of Data Rows : 81\nNo. of Data Rows : 81",
                                   "foreign", "row-only", "missing-header", "missing-footer",
                                   "wrong-order", "other-circuit", "duplicate-footer",
                                   "footer-before-and-after"])
def test_native_method_requires_one_completed_transient_log(tmp_path, bad_log):
    project, settings, directory, record = _method_record(tmp_path / "current")
    log = directory / "ngspice.log"
    if bad_log == "foreign":
        _, _, other, _ = _method_record(tmp_path / "foreign")
        log.unlink()
        log.symlink_to(other / log.name)
    elif bad_log == "missing":
        log.unlink()
    else:
        header, rows, footer = log.read_text().splitlines(keepends=True)
        contents = {"row-only": rows, "missing-header": rows + footer,
                    "missing-footer": header + rows, "wrong-order": rows + header + footer,
                    "other-circuit": "Circuit: foreign circuit\n" + rows + footer,
                    "duplicate-footer": header + rows + footer + footer,
                    "footer-before-and-after": footer + header + rows + footer}
        if bad_log in contents:
            log.write_text(contents[bad_log])
        elif not bad_log:
            log.write_text("")
        else:
            log.write_text(header + bad_log + "\n" + footer)
    score = directory.parent / "score.json"
    entry = {"kind": "incremental_capture", "settings": str(settings), "result": str(score)}
    options = {"image": "test-image"}
    row = capture.consume_study(project, "converter", entry, options,
                                lambda *args: {"returncode": 2}, "A06")
    assert row["status"] == "NOT_MEASURED", row
    assert row["measurements"] == {}
    assert not capture.validate_point(record)[0]


@pytest.mark.parametrize("artifact", ["result.json", "conversion.sp", "conversion.dat", "phase-directory"])
@pytest.mark.parametrize("later_failure", [False, True])
def test_native_control_refuses_foreign_artifact_without_masking_failure(tmp_path, artifact, later_failure):
    project, settings, control, record = _method_record(tmp_path / "current")
    _, _, foreign, _ = _method_record(tmp_path / "foreign")
    # Keep the contents and embedded paths identical so only the file's origin differs.
    if artifact == "phase-directory":
        other = foreign.parent / "copied-control"
        control.rename(other)
        control.symlink_to(other, target_is_directory=True)
    else:
        local = control / artifact
        (foreign / artifact).write_bytes(local.read_bytes())
        local.unlink()
        local.symlink_to(foreign / artifact)
    if later_failure:
        failed = control.parent / "point-001"
        failed.mkdir()
        log = failed / "ngspice.log"
        log.write_text(";;RESIDUAL_FAIL native current\n")
        (failed / "result.json").write_text(json.dumps({
            **record, "settings": capture.phase_settings(json.loads(settings.read_text()), 1),
            "native_inputs": {**record["native_inputs"], "deck": {"path": str(failed / "conversion.sp")}},
            "executions": [{"returncode": 1, "log": str(log)}],
        }))
    entry = {"kind": "incremental_capture", "settings": str(settings),
             "result": str(control.parent / "score.json")}
    step = "A07" if later_failure else "A06"
    row = capture.consume_study(project, "converter", entry, {"image": "test-image"},
                                lambda *args: {"returncode": 2}, step)
    assert row["status"] == ("FAIL" if later_failure else "NOT_MEASURED"), row
    assert row["measurements"] == {}


@pytest.mark.parametrize("step", ["A06", "A07"])
@pytest.mark.parametrize("wrong_source", ["project", "netlist", "spec", "topology", "testbench", "deck", "log", "capture"])
def test_incremental_study_refuses_another_projects_point(tmp_path, step, wrong_source):
    project, settings, directory, record = _method_record(tmp_path / "current")
    _, _, _, foreign = _method_record(tmp_path / "foreign")
    if wrong_source == "project":
        record = foreign
    elif wrong_source == "log":
        record["executions"] = foreign["executions"]
    elif wrong_source == "capture":
        record["capture"] = foreign["capture"]
    else:
        record["native_inputs"][wrong_source] = foreign["native_inputs"][wrong_source]
        if wrong_source == "netlist":
            # A complete foreign readset can still include the declared file.
            record["native_inputs"].update({
                role: view for role, view in foreign["native_inputs"].items() if role.startswith("include:")
            })
    assert capture.validate_point(record)[0]
    (directory / "result.json").write_text(json.dumps(record))
    entry = {"kind": "incremental_capture", "settings": str(settings),
             "result": str(directory.parent / "score.json")}
    calls = []
    row = capture.consume_study(project, "converter", entry,
        {"container": "", "image": "test-image", "cpus": 2, "workers": 2},
        lambda *args: calls.append(args) or {"returncode": 2}, step)
    assert row["status"] == "NOT_MEASURED" and row["measurements"] == {}
    assert ("outside its declared phase directory" if wrong_source == "capture"
            else "differ from the current method") in row["detail"]
    assert len(calls) == 1 and calls[0][1][-2:] == ["--limit-points", "1"]


def test_incremental_study_preserves_current_native_control_failure(tmp_path):
    project, settings, directory, record = _method_record(tmp_path)
    Path(record["executions"][0]["log"]).write_text(";;RESIDUAL_FAIL native current\n")
    (directory / "result.json").write_text(json.dumps(record))
    row = capture.consume_study(project, "converter",
        {"kind": "incremental_capture", "settings": str(settings), "result": str(directory.parent / "score.json")},
        {"container": "", "image": "test-image", "cpus": 2, "workers": 2},
        lambda *args: {"returncode": 2}, "A07")
    assert row["status"] == "FAIL" and row["measurements"] == {}


def test_nominal_score_does_not_replay_points_from_another_series(tmp_path):
    project, settings, directory, _ = _method_record(tmp_path / "current")
    _, _, foreign_dir, _ = _method_record(tmp_path / "foreign")
    score = directory.parent / "score.json"
    score.write_text(json.dumps({"points": [{"path": str(foreign_dir / "result.json")}]}))
    row = capture.consume_study(project, "converter",
        {"kind": "incremental_capture", "settings": str(settings), "result": str(score)},
        {"container": "", "image": "test-image", "cpus": 2, "workers": 2},
        lambda *args: {"returncode": 2}, "A07")
    assert row["status"] == "NOT_MEASURED" and row["measurements"] == {}
    assert "outside the current native series" in row["detail"]
    assert not (foreign_dir / "decoder-replay.json").exists()


@pytest.mark.parametrize("invalid", [
    "missing", "empty", "nan", "truncated", "duplicate", "stale", "foreign",
    "missing-score", "empty-score", "truncated-score", "wrong-shape-score",
])
@pytest.mark.parametrize("reverse", [False, True])
def test_nominal_score_preserves_current_failure_beside_unusable_point(tmp_path, invalid, reverse):
    project, settings, control, record = _method_record(tmp_path / "current")
    series = control.parent
    common = json.loads(settings.read_text())
    failed = series / "point-001"
    failed.mkdir()
    log = failed / "ngspice.log"
    log.write_text(";;RESIDUAL_FAIL native current\n")
    deck = failed / "conversion.sp"
    deck.write_bytes((control / "conversion.sp").read_bytes())
    failure = {**record, "settings": capture.phase_settings(common, 1),
               "native_inputs": {**record["native_inputs"], "deck": {"path": str(deck)}},
               "executions": [{"returncode": 1, "log": str(log)}]}
    current_failure = failed / "result.json"
    current_failure.write_text(json.dumps(failure))
    sibling = series / "point-002"
    sibling.mkdir()
    bad = sibling / "result.json"
    if invalid == "empty":
        bad.write_text("")
    elif invalid == "nan":
        bad.write_text(json.dumps({**record, "settings": {"phase_index": float("nan")}}))
    elif invalid == "truncated":
        bad.write_text('{"settings":')
    elif invalid == "duplicate":
        bad = current_failure
    elif invalid == "stale":
        bad.write_text(json.dumps({**record, "settings": capture.phase_settings(common, 3)}))
    elif invalid == "foreign":
        _, _, foreign, _ = _method_record(tmp_path / "foreign")
        bad = foreign / "result.json"
    paths = [current_failure, bad]
    if reverse:
        paths.reverse()
    score = series / "score.json"
    if invalid == "empty-score":
        score.write_text("")
    elif invalid == "truncated-score":
        score.write_text('{"points":')
    elif invalid == "wrong-shape-score":
        score.write_text("[]")
    elif invalid != "missing-score":
        score.write_text(json.dumps({"points": [{"path": str(path)} for path in paths]}))
    entry = {"kind": "incremental_capture", "settings": str(settings), "result": str(score)}
    options = {"container": "", "image": "test-image", "cpus": 2, "workers": 2}
    result = capture.consume_study(project, "converter", entry, options,
                                   lambda *args: {"returncode": 2}, "A07")
    assert result["status"] == "FAIL", result
    assert result["measurements"] == {}

    if invalid == "missing-score":
        control_path = control / "result.json"
        for content in (None, "", '{"settings":', "[]", json.dumps({**record, "capture": None}),
                        json.dumps({**record, "project": str(tmp_path / "other-project")}),
                        json.dumps({**record, "settings": {**common, "phase_index": float("nan")}}),
                        json.dumps({**record, "settings": capture.phase_settings(common, 2)})):
            control_path.unlink()
            if content is not None:
                control_path.write_text(content)
            result = capture.consume_study(project, "converter", entry, options,
                                           lambda *args: {"returncode": 2}, "A07")
            assert result["status"] == "FAIL", result
            assert result["measurements"] == {} and str(current_failure) in result["outputs"]
            control_path.write_text(json.dumps(record))

        control_log = control / "ngspice.log"
        original_log = control_log.read_text()
        for content in ("", "No. of Data Rows : 81\n",
                        original_log + "Note: Simulation executed from .control section\n"):
            control_log.write_text(content)
            result = capture.consume_study(project, "converter", entry, options,
                                           lambda *args: {"returncode": 2}, "A07")
            assert result["status"] == "FAIL" and str(current_failure) in result["outputs"], result
        control_log.write_text(original_log)

        for mismatch in (
            {"project": str(tmp_path / "other-project")},
            {"settings": capture.phase_settings(common, 2)},
        ):
            current_failure.write_text(json.dumps({**failure, **mismatch}))
            result = capture.consume_study(project, "converter", entry, options,
                                           lambda *args: {"returncode": 2}, "A07")
            assert result["status"] == "NOT_MEASURED", result

        current_failure.rename(failed / "excluded-test-record.json")

        def failed_series(*args):
            current_failure.write_text(json.dumps(failure))
            return {"returncode": 1}

        result = capture.consume_study(project, "converter", entry, options, failed_series, "A07")
        assert result["status"] == "FAIL", result
        assert str(current_failure) in result["outputs"]

    if invalid == "duplicate":
        bad = control / "result.json"
    current_failure.rename(failed / "excluded-test-record.json")
    invalid_paths = [control / "result.json", bad]
    score.write_text(json.dumps({"points": [{"path": str(path)} for path in invalid_paths]}))
    result = capture.consume_study(project, "converter", entry, options,
                                   lambda *args: {"returncode": 2}, "A07")
    assert result["status"] == "NOT_MEASURED", result
    assert result["measurements"] == {}


@pytest.mark.parametrize("environment,expected", [("tool-image", "PASS"), (None, "NOT_MEASURED")])
def test_step_table_image_comes_from_the_running_tool_environment(tmp_path, monkeypatch, environment, expected):
    project, settings, directory, _record = _method_record(tmp_path)
    if environment is None:
        monkeypatch.delenv("VIBEIC_EDA_IMAGE", raising=False)
    else:
        monkeypatch.setenv("VIBEIC_EDA_IMAGE", environment)
    entry = {"kind": "incremental_capture", "settings": str(settings), "result": str(directory.parent / "score.json")}
    def forbidden(*args):
        pytest.fail("valid retained native control should be reused")
    row = capture.consume_study(project, "converter", entry,
        {"container": "", "image": "", "cpus": 2, "workers": 1}, forbidden, "A06")
    assert row["status"] == expected, row


def test_a07_requests_full_series_only_after_valid_control_and_keeps_missing_score_unmeasured(tmp_path):
    project, settings, directory, _record = _method_record(tmp_path)
    calls = []
    row = capture.consume_study(project, "converter",
        {"kind": "incremental_capture", "settings": str(settings), "result": str(directory.parent / "score.json")},
        {"container": "test-container", "image": "test-image", "cpus": 2, "workers": 2},
        lambda *args: calls.append(args) or {"returncode": 2}, "A07")
    assert row["status"] == "NOT_MEASURED" and row["measurements"] == {}
    assert len(calls) == 1 and "--limit-points" not in calls[0][1]


def test_typed_switch_endpoints_derive_every_branch_and_native_probes(tmp_path):
    source, spec, topology = _template(tmp_path)
    text, _clock, declaration = capture.prepare_deck(source, spec, topology,
        {'reset_node': 'xdut.reset_b', 'held_input_v': .8}, tmp_path)
    timing = declaration['native_timing']
    assert {g['capacitor'] for g in timing['groups']} == {'sample1', 'feedback1', 'sample2', 'feedback2'}
    assert len(timing['columns']) == 2
    assert all(column in text.split('wrdata ', 1)[1] for column in timing['columns'])
    assert {g['n_switch'] for g in timing['groups']} == {
        'mn_sample1_transfer', 'mn_feedback1_transfer', 'mn_sample2_transfer', 'mn_feedback2_transfer'}


def test_actual_mapped_gate_inventory_supports_extracted_hierarchy(tmp_path):
    _source, _spec, topology = _template(tmp_path)
    before = capture._transfer_timing(topology, 'xdut.reset_b')
    mapping = {g[polarity + '_switch']: 'xdut.physical.' + g[polarity + '_switch'] + '_gate#'
               for g in before['groups'] for polarity in ('n', 'p')}
    after = capture._transfer_timing(topology, 'xdut.physical.reset_fragment#', mapping)
    assert len(after['columns']) == 8
    assert all('xdut.physical.' in column for column in after['columns'])
    with pytest.raises(ValueError, match='actual native transfer gate node is absent'):
        capture._transfer_timing(topology, 'xdut.physical.reset_fragment#', dict(list(mapping.items())[1:]))
    with pytest.raises(ValueError, match='remapped reset requires'):
        capture._transfer_timing(topology, 'xdut.physical.reset_fragment#')


def test_wrong_source_switch_endpoint_cannot_vouch_for_a_phase_probe(tmp_path):
    _source, _spec, topology = _template(tmp_path)
    switch = next(d for d in topology['devices'] if d['name'] == 'mp_sample1_transfer')
    switch['nets'][2] = 'unrelated_summing_node'
    with pytest.raises(ValueError, match='actual nMOS/pMOS switch pair'):
        capture._transfer_timing(topology, 'xdut.reset_b')


def test_shared_dac_chopped_ota_observes_every_physical_transfer(tmp_path):
    import analog_a2_topology_emit as a2
    from _analog_producer_fixture import A2, bdir, read_json, run_prog
    from test_analog_ciff import _project

    project = _project(tmp_path, 2, designed_coefficients=1, feedback_delay=0,
        b1=.25, b2=0., c0=1., c1=1., c2=1., k0=0.,
        shared_input_dac=1, ciff_dac_ratio=1.4, cs1_ff=2100.,
        ota1_folded_cascode=1, ota1_chopper=1, ota1_chop_ratio=2,
        ota1_chop_sc_phase=1, ota1_chop_stages=3, ota1_folded_remove_cc=1,
        ota1_chop_nmos_w_um=2., ota1_chop_pmos_w_um=4., ota1_chop_l_um=.5)
    library = a2.LIBRARY['delta_sigma']
    rows = library['stage'][0]['folded_first_stage']['devices'] + library['folded_first_stage']['devices']
    parameters = {'ota1_' + row['name'].format(i=1): {'w': 2., 'l': .5} for row in rows}
    (bdir(project, 'mod_alpha') / 'sizing_inputs.json').write_text(
        json.dumps({'device_parameters': parameters}))
    run = run_prog(A2, project)
    assert run.returncode == 0, run.stdout + run.stderr
    topology = read_json(bdir(project, 'mod_alpha') / 'topology.json')
    assert topology['incremental_startup']['mode'] == 0
    assert topology['ota1_options']['chopper']['switch_locations']['CH1']
    timing = capture._transfer_timing(topology, 'xdut.nrstb')
    capacitors = {group['capacitor'] for group in timing['groups']}
    expected = {device['name'] for device in topology['devices']
                if device['role'] == 'cap' and device['name'].startswith(('cs1_u', 'cf1_u'))}
    assert expected and any(name.startswith('cs1_u') for name in expected)
    assert capacitors == expected | {'cs2'}
    assert timing['columns'] == ['v(xdut.ntransfer)', 'v(xdut.ntransferb)']
    assert {group['branch'] for group in timing['groups'] if group['stage'] == 1} == {
        'input', 'dac_shared', 'dac'}
    mapping = {group[polarity + '_switch']: 'xdut.physical.' + group[polarity + '_switch'] + '_gate#'
               for group in timing['groups'] for polarity in ('n', 'p')}
    mapped = capture._transfer_timing(topology, 'xdut.physical.reset#', mapping)
    assert set(mapped['columns']) == {'v(' + node + ')' for node in mapping.values()}
    with pytest.raises(ValueError, match='actual native transfer gate node is absent'):
        capture._transfer_timing(topology, 'xdut.physical.reset#', dict(list(mapping.items())[1:]))
    topology['devices'] = [device for device in topology['devices'] if device['name'] != 'mp_cstv1']
    with pytest.raises(ValueError, match='declared state path capacitor array is incomplete'):
        capture._transfer_timing(topology, 'xdut.nrstb')


def test_disagreeing_branch_pulses_cannot_supply_one_cascade_update(tmp_path):
    path = _dump(tmp_path / 'wave.dat')
    declaration = _declaration()
    declaration['native_timing']['columns'] += ['v(xdut.extra_n)', 'v(xdut.extra_p)']
    declaration['native_timing']['groups'].append({'capacitor': 'other_branch',
        'n_gate': 'v(xdut.extra_n)', 'p_gate': 'v(xdut.extra_p)'})
    lines = path.read_text().splitlines()
    lines[0] += ' v(xdut.extra_n) v(xdut.extra_p)'
    for index in range(1, len(lines)):
        fields = lines[index].split(); when = float(fields[0])
        extra = ['0', '1.2'] if 3.5 <= when <= 4 else fields[4:]
        lines[index] += ' ' + ' '.join(extra)
    path.write_text('\n'.join(lines))
    assert not capture.decode_capture(path, (1, 1, 1.2), declaration, {})['conversions']


def _zero_pipeline_capture(tmp_path, *, fault=None):
    """Source-declared delayed feedback; arithmetic control, never ADC evidence."""
    path = _dump(tmp_path / 'delayed.dat')
    declaration = _declaration()
    declaration['order'] = 2
    declaration['active_transfers'] = 3
    declaration['loop_model'] = {
        'transition': [[1., 0.], [.25, 1.]], 'input_vector': [.25, 0.],
        'feedback_vector': [-.25, -.25], 'feedback_delay_clocks': 1,
        'feedforward_weights': [0., 1.], 'input_feedforward': 0.,
        'feedback_compensation': 0., 'quantizer_levels': [-1., 1.],
        'decision_encoding': {'output_nodes': ['output'],
                              'codes': [[[0], -1.], [[1], 1.]],
                              'threshold_fractions': [.5]}}
    timing = declaration['native_timing']
    timing['initial_feedback'] = 'zero_pipeline'
    timing['groups'][0].update(branch='input', first_update_offset_clocks=0)
    timing['columns'] += ['v(xdut.feedback_n)', 'v(xdut.feedback_p)']
    timing['groups'].append({'capacitor': 'feedback', 'branch': 'dac',
        'n_gate': 'v(xdut.feedback_n)', 'p_gate': 'v(xdut.feedback_p)',
        'first_update_offset_clocks': 1})
    lines = path.read_text().splitlines()
    lines[0] = lines[0].replace('time output ', 'time v(output) ')
    lines[0] += ' v(xdut.feedback_n) v(xdut.feedback_p)'
    for number in range(1, len(lines)):
        fields = lines[number].split()
        when = float(fields[0])
        feedback = fields[4:]
        if 2.5 <= when < 3.1:
            feedback = ['0', '1.2']
        if fault == 'extra_first_feedback' and 2.5 <= when < 3.1:
            feedback = fields[4:]
        if fault == 'missing_last_feedback' and 4.5 <= when < 5.1:
            feedback = ['0', '1.2']
        if fault == 'missing_first_input' and 2.5 <= when < 3.1:
            fields[4:] = ['0', '1.2']
        if fault == 'disjoint_phase' and 3.1 <= when < 4.1:
            feedback = ['1.2', '0'] if when < 3.5 else ['0', '1.2']
        lines[number] = ' '.join([*fields, *feedback])
    path.write_text('\n'.join(lines))
    return path, declaration


def test_explicit_zero_pipeline_keeps_first_input_update_and_delayed_feedback(tmp_path):
    path, declaration = _zero_pipeline_capture(tmp_path)
    result = capture.decode_capture(path, (1, 1, 1.2), declaration, {})
    conversion, = result['conversions']
    assert conversion['active_update_clocks'] == conversion['clock_slots'] == 3
    # Independent declared recurrence: input .1, decisions +,-,+, previous bit0.
    x1 = x2 = previous = 0.
    for decision in (1., -1., 1.):
        x2 += .25 * (x1 - previous)
        x1 += .25 * (.1 - previous)
        previous = decision
    normalizer = .25 * .25 * 3
    assert conversion['decoded'] == pytest.approx(.1 - x2 / normalizer)
    assert conversion['decoded'] == pytest.approx(1 / 3)
    assert conversion['first_transfer_s'] == pytest.approx(2.55)
    assert conversion['last_transfer_s'] == pytest.approx(4.55)
    assert conversion['first_sample_s'] == pytest.approx(2.9)


@pytest.mark.parametrize('fault', ['extra_first_feedback', 'missing_last_feedback',
                                  'missing_first_input', 'disjoint_phase'])
def test_delayed_feedback_does_not_excuse_missing_or_out_of_phase_updates(tmp_path, fault):
    path, declaration = _zero_pipeline_capture(tmp_path, fault=fault)
    assert not capture.decode_capture(path, (1, 1, 1.2), declaration, {})['conversions']


@pytest.mark.parametrize('fault', ['no_policy', 'unknown_policy', 'no_offset',
    'bool_offset', 'string_offset', 'double_offset', 'no_model', 'delay_mismatch',
    'wrong_count', 'shared_dac', 'no_metadata'])
def test_missing_or_inconsistent_source_authority_never_grants_a_prefix(tmp_path, fault):
    path, declaration = _zero_pipeline_capture(tmp_path)
    timing = declaration['native_timing']
    if fault == 'no_policy':
        timing.pop('initial_feedback')
    elif fault == 'unknown_policy':
        timing['initial_feedback'] = 'guessed'
    elif fault == 'no_offset':
        timing['groups'][1].pop('first_update_offset_clocks')
    elif fault in ('bool_offset', 'string_offset', 'double_offset'):
        timing['groups'][1]['first_update_offset_clocks'] = {
            'bool_offset': True, 'string_offset': '1', 'double_offset': 2}[fault]
    elif fault == 'no_model':
        declaration.pop('loop_model')
    elif fault == 'delay_mismatch':
        declaration['feedback_delay_clocks'] = 0
    elif fault == 'wrong_count':
        declaration['active_transfers'] = 4
    elif fault == 'shared_dac':
        timing['groups'][1]['branch'] = 'dac_shared'
    elif fault == 'no_metadata':
        timing.pop('initial_feedback')
        for group in timing['groups']:
            group.pop('first_update_offset_clocks')
    result = capture.decode_capture(path, (1, 1, 1.2), declaration, {})
    assert not result['conversions']


@pytest.mark.parametrize('delay,shared', [(0, 1), (1, 0)])
def test_startup_offsets_bind_actual_switches_and_shared_capacitor_arrays(tmp_path, delay, shared):
    from _analog_producer_fixture import A2, bdir, read_json, run_prog
    from test_analog_ciff import _project

    project = _project(tmp_path, 2, designed_coefficients=1, feedback_delay=delay,
        b1=.25, b2=0., c0=1., c1=1., c2=1., k0=0.,
        shared_input_dac=shared, ciff_dac_ratio=1.4, cs1_ff=2100.)
    run = run_prog(A2, project)
    assert run.returncode == 0, run.stdout + run.stderr
    topology = read_json(bdir(project, 'mod_alpha') / 'topology.json')
    timing = capture._transfer_timing(topology, 'xdut.nrstb')
    assert timing['initial_feedback'] == ('zero_pipeline' if delay else 'fresh_current_decision')
    assert any(group['branch'] == 'dac_shared' for group in timing['groups']) == bool(shared)
    for group in timing['groups']:
        # Shared input/DAC arrays transfer on every input update, even for D1.
        assert group['first_update_offset_clocks'] == (delay if group['branch'] == 'dac' else 0)
    separate = next(path for path in topology['incremental_startup']['paths'] if path['kind'] == 'dac')
    separate['transfer_devices'][0] = 'unexecuted_switch'
    with pytest.raises(ValueError, match='startup path differs from the actual switches'):
        capture._transfer_timing(topology, 'xdut.nrstb')


@pytest.mark.parametrize("different", [None, "temperature", "supply", "reference",
                                       "process", "clock", "window", "missing_log",
                                       "extra_same_name", "substituted_same_name"])
def test_series_compares_declared_nominal_condition(tmp_path, monkeypatch, different):
    points = _series(tmp_path, monkeypatch)
    declaration = {
        "temperature_c": 27, "clock_hz": 1e6, "window_clocks": 512,
        "model_sections": {"mos.lib": "tt"},
        "voltages": {"supply_v": {"node": "vdd", "value": 1.2},
                     "reference_high_v": {"node": "hi", "value": 1.1},
                     "reference_low_v": {"node": "lo", "value": .1}},
    }
    deck = tmp_path / "conversion.sp"
    lib = tmp_path / "mos.lib"
    lib.write_text(".lib tt\n.model nominal nmos level=1 vto=.4\n.endl tt\n.lib ff\n.endl ff\n")
    other = tmp_path / "other" / lib.name
    other.parent.mkdir()
    other.write_text(".lib tt\n.model nominal nmos level=1 vto=.7\n.endl tt\n")
    selected = other if different == "substituted_same_name" else lib
    extra = f'.lib "{other}" tt\n' if different == "extra_same_name" else ""
    deck.write_text(f'* converter\n.lib "{selected}" {"ff" if different == "process" else "tt"}\n{extra}'
                    f'vdd vdd 0 pwl(0 0 1u {1.3 if different == "supply" else 1.2})\n'
                    f'vhi hi 0 {1.05 if different == "reference" else 1.1}\nvlo lo 0 .1\n'
                    f'vclk clk 0 pulse(0 1.2 0 1n 1n .4u {2 if different == "clock" else 1}u)\n.end\n')
    log = tmp_path / "ngspice.log"
    if different != "missing_log":
        log.write_text(f'Doing analysis at TEMP = {85 if different == "temperature" else 27} and TNOM = 27\n')
    for point in points:
        point["project"] = str(tmp_path)
        point["native_inputs"]["deck"] = {"path": str(deck)}
        point["executions"] = [{"returncode": 0, "log": str(log)}]
        point["settings"]["nominal_condition"] = declaration
        point["clock"] = [0, 2e-6 if different == "clock" else 1e-6, 1.2]
        window = 256 if different == "window" else 512
        point["incremental_decode"] = {"window_clocks": window}
        point["decoded"]["conversions"][0].update(
            release_s=3e-6, next_release_s=3e-6 + window * point["clock"][1],
            reset_period_clocks=window)
        angle = 2 * math.pi * 9 * point["settings"]["phase_index"] / 64
        point["decoded"]["conversions"][0]["decoded"] = .6 + .3 * math.sin(angle) + 1e-6 * math.sin(3 * angle)

    result = capture.coherent_sndr(points, 64, 9, 14)
    if different:
        assert result["status"] == "NOT_MEASURED", result
        assert not result.get("measurements")
        assert "nominal" in result["detail"]
        if different in ("extra_same_name", "substituted_same_name"):
            assert str(other.resolve()) in result["detail"]
    else:
        assert result["status"] == "PASS", result
        condition = result["operating_condition"]
        assert condition["model_sections"] == {str(lib.resolve()): "tt"}
        assert condition["temperature_c"] == 27
        assert condition["supply_v"] == 1.2
        assert condition["reference_span_v"] == pytest.approx(1)
        assert condition["amplitude_peak_v"] == .3
        assert condition["amplitude_dbfs"] == pytest.approx(20 * math.log10(.6))
        assert condition["window_clocks"] == 512
        assert condition["clock_hz"] == pytest.approx(1e6)
        assert condition["equivalent_tone_hz"] == pytest.approx(1e6 / 512 * 9 / 64)
