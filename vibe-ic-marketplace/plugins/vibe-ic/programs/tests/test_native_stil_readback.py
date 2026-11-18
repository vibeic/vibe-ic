"""Native export/readback controls plus the source-comparison contract."""
import copy
import importlib
import importlib.util
import json
import re
import subprocess

import pytest

from _atpg_declared_fixture import atpg_features


@pytest.fixture
def subject():
    assert importlib.util.find_spec("native_stil_readback") is not None, "Native STIL readback is not implemented"
    return importlib.import_module("native_stil_readback")


def _integer(value):
    words = []
    while value:
        words.append(value & (2**64 - 1))
        value >>= 64
    return ["+", *(list(reversed(words)) or [0])]


def _port(name, left=0, right=0, output=False):
    return {"name": name, "from": left, "to": right, "ordinal": 0,
            "polarity": "output" if output else "input"}


def _document(inputs=None, outputs=None, values=None, golden=1):
    return {"inputs": inputs if inputs is not None else [_port("a")],
            "outputs": outputs if outputs is not None else [_port("y", output=True)],
            "coverageList": [{"vector": [_integer(value) for value in (values if values is not None else [1])],
                              "goldenOutput": format(golden, "x"), "coverage": {"sa0": [], "sa1": []}}]}


def _export(tmp_path, document):
    source, stil = tmp_path / "tv.json", tmp_path / "patterns.stil"
    source.write_text(json.dumps(document))
    result = subprocess.run(["fault", "export", str(source), "--output-stil", str(stil),
                             "--period-ns", "40", "--sample-offset-ns", "30"],
                            cwd=tmp_path, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert stil.is_file()
    return source, stil


def _measure(subject, tmp_path, source, stil):
    report = subject.measure(source, stil, tmp_path / "readback", period_ns=40, sample_ns=30)
    assert (tmp_path / "readback/stil_roundtrip.json").is_file()
    return report


@pytest.mark.parametrize("shape", ["scalar", "wide65", "wide129", "ascending", "negative", "singleton"])
def test_native_export_readback_preserves_the_source_population(subject, tmp_path, shape):
    if shape.startswith("wide"):
        width = int(shape[4:])
        value = (1 << (width - 1)) | (1 << 53) | 3
        document = _document([_port("a", width - 1)], [_port("y", width - 1, output=True)], [value], value)
    elif shape == "ascending":
        document = _document([_port("a", 0, 2)], [_port("y", 0, 2, output=True)], [4], 1)
    elif shape == "negative":
        document = _document([_port("a", -1, -3)], values=[4])
    elif shape == "singleton":
        document = _document([_port("a", 7, 7)], [_port("y", -2, -2, output=True)])
    else:
        document = _document()
    source, stil = _export(tmp_path, document)
    original = source.read_bytes()
    report = _measure(subject, tmp_path, source, stil)
    assert report["measured"] is True, report
    assert report["errors"] == 0
    assert report["vectors"] == report["readback_vectors"] == 1
    assert report["model"] == "stuck_at"
    assert "other fault models are not exported" in report["scope"].lower()
    assert source.read_bytes() == original


def _change_group_vector(text, group, transform):
    expression = r"(" + re.escape(group) + r"\s*=\s*)([01LH\s]+)(;)"
    changed, count = re.subn(expression, lambda match: match[1] + transform(re.sub(r"\s+", "", match[2])) + match[3], text)
    assert count == 1
    return changed


@pytest.mark.parametrize("role", ["inputs", "outputs"])
def test_native_readback_detects_corrupted_stimulus_and_response(subject, tmp_path, role):
    source, stil = _export(tmp_path, _document())
    original = source.read_bytes()
    def flip(value):
        return value.translate(str.maketrans("01LH", "10HL"))
    stil.write_text(_change_group_vector(stil.read_text(), "__openstil_" + role, flip))
    report = _measure(subject, tmp_path, source, stil)
    assert report["measured"] is True, report
    assert report["errors"] > 0
    assert source.read_bytes() == original


def test_native_readback_matches_signal_identity_when_groups_are_reordered(subject, tmp_path):
    source, stil = _export(tmp_path, _document([_port("a", 2)], values=[4]))
    text = stil.read_text()
    reordered = r'"a[2]" + "a[1]" + "a[0]"'
    pattern = r"(__openstil_inputs\s*=\s*')\s*" + r"\s*\+\s*".join(re.escape(json.dumps(f"a[{i}]")) for i in range(3)) + r"\s*(';)"
    text, count = re.subn(pattern, lambda match: match[1] + reordered + match[2], text)
    assert count == 1, text
    text = _change_group_vector(text, "__openstil_inputs", lambda value: value[::-1])
    stil.write_text(text)
    report = _measure(subject, tmp_path, source, stil)
    assert report["measured"] is True, report
    assert report["errors"] == 0


def test_native_readback_counts_a_valid_truncated_vector_population(subject, tmp_path):
    document = _document()
    document["coverageList"].append({"vector": [_integer(0)], "goldenOutput": "0", "coverage": {"sa0": [], "sa1": []}})
    source, stil = _export(tmp_path, document)
    text, count = re.subn(r"\bV\s*\{[^{}]*\}", "", stil.read_text(), count=1)
    assert count == 1
    stil.write_text(text)
    report = _measure(subject, tmp_path, source, stil)
    assert report["measured"] is True, report
    assert report["errors"] > 0
    assert report["vectors"] == 2 and report["readback_vectors"] == 1


def test_native_parser_refusal_is_unmeasured(subject, tmp_path):
    source, stil = _export(tmp_path, _document())
    stil.write_text("STIL 1.0; Signals {")
    report = _measure(subject, tmp_path, source, stil)
    assert report["measured"] is False
    assert "errors" not in report
    assert "parse/evaluation" in report["reason"]


def test_missing_native_reader_dependencies_are_unmeasured(subject, tmp_path, monkeypatch):
    source = tmp_path / "tv.json"
    source.write_text(json.dumps(_document()))
    monkeypatch.setattr(subject.shutil, "which", lambda name: None)
    report = _measure(subject, tmp_path, source, tmp_path / "patterns.stil")
    assert report["measured"] is False
    assert "errors" not in report
    assert "unavailable" in report["reason"]


def test_native_readback_needs_only_the_reader(subject, tmp_path, monkeypatch):
    source, stil = _export(tmp_path, _document())
    reader = subject.shutil.which("openstil-read")
    assert reader is not None
    monkeypatch.setattr(subject.shutil, "which", lambda name: reader if name == "openstil-read" else None)
    report = _measure(subject, tmp_path, source, stil)
    assert report["measured"] is True, report
    assert report["errors"] == 0


def test_missing_reader_has_no_compilation_fallback(subject, tmp_path, monkeypatch):
    from flow_native_adapters import Commands

    source, stil = _export(tmp_path, _document())
    which = subject.shutil.which
    monkeypatch.setattr(subject.shutil, "which", lambda name: None if name == "openstil-read" else which(name))

    def unexpected_command(*args, **kwargs):
        pytest.fail("Missing native reader must not launch a compilation fallback")

    monkeypatch.setattr(Commands, "run", unexpected_command)
    report = _measure(subject, tmp_path, source, stil)
    assert report["measured"] is False
    assert "errors" not in report
    assert "unavailable" in report["reason"]


def test_native_timing_corruption_is_a_measured_difference(subject, tmp_path):
    source, stil = _export(tmp_path, _document())
    text, count = re.subn(r"30\s*ns", "29ns", stil.read_text())
    assert count
    stil.write_text(text)
    report = _measure(subject, tmp_path, source, stil)
    assert report["measured"] is True, report
    assert report["errors"] > 0


def _view():
    return {"signals": [{"name": '"a"', "role": "In"}, {"name": '"y"', "role": "Out"}],
            "cycles": [{"period": "'40ns'", "pins": [
                {"name": '"a"', "wfc": "1", "events": [{"event": "U", "time": "'0ns'"}]},
                {"name": '"y"', "wfc": "H", "events": [{"event": "H", "time": "'30ns'"}]}]}]}


@pytest.mark.parametrize("problem", ["missing_cycles", "missing_wfc", "duplicate_pin", "missing_events", "bad_biguint"])
def test_missing_or_ambiguous_native_data_never_becomes_zero(subject, problem):
    source, native = _document(), _view()
    if problem == "missing_cycles":
        native.pop("cycles")
    elif problem == "missing_wfc":
        native["cycles"][0]["pins"][0]["wfc"] = ""
    elif problem == "duplicate_pin":
        native["cycles"][0]["pins"].append(copy.deepcopy(native["cycles"][0]["pins"][0]))
    elif problem == "missing_events":
        native["cycles"][0]["pins"][0]["events"] = []
    else:
        source["coverageList"][0]["vector"] = [["+", 2**64]]
    with pytest.raises(ValueError):
        subject.compare(source, native, period_ns=40, sample_ns=30)


def test_native_numeric_units_are_compared_without_rounding(subject):
    native = _view()
    native["cycles"][0]["period"] = "'4e-8s'"
    native["cycles"][0]["pins"][1]["events"][0]["time"] = "'30000ps'"
    assert subject.compare(_document(), native, period_ns=40, sample_ns=30)["errors"] == 0


@pytest.mark.parametrize("bound,status", [(None, None), (0, "FAIL"), (3, "PASS"),
                                           ({"max": 0}, "FAIL"), ({"max": 3}, "PASS")])
def test_only_a_real_document_bound_grades_roundtrip_errors(subject, tmp_path, bound, status):
    from types import SimpleNamespace
    import flow_engine as engine
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    if bound is not None:
        (docs / "L20_DFT_SCAN_TOPOLOGY.json").write_text(json.dumps({"fields": {
            "export_roundtrip_errors": bound}}))
    table = engine.read_json(engine.TABLE)
    row = next(row for row in table["steps"] if row["name"] == "final_test_pattern_replay")
    native = SimpleNamespace(metrics={"export_roundtrip_errors": 2})
    features = atpg_features(tmp_path, table, "requires_dft")
    observations, checks = engine.report_observations(row, tmp_path, native, {}, features, tmp_path)
    observation = next(item for item in observations if item["metric"] == "export_roundtrip_errors")
    assert observation["status"] == "OBSERVED"
    assert observation["values"] == {"export_roundtrip_errors": 2}
    if bound is None:
        assert checks == []
        assert observation["limit"] is None
    else:
        assert len(checks) == 1
        result = engine.measure(checks, native.metrics, {}, features, tmp_path)
        assert result[0]["status"] == status
        assert result[0]["limit"] == bound


def test_an_extra_empty_native_vector_is_not_a_zero_error_roundtrip(subject):
    native = _view()
    native["cycles"].append({"period": "'40ns'", "pins": []})
    result = subject.compare(_document(), native, period_ns=40, sample_ns=30)
    assert result["errors"] > 0
    assert result["vectors"] == 1 and result["readback_vectors"] == 2


def test_native_reader_counts_an_extra_empty_vector(subject, tmp_path):
    source, stil = _export(tmp_path, _document())
    text = stil.read_text()
    end = text.rfind("}")
    assert end >= 0
    stil.write_text(text[:end] + "V {}\n" + text[end:])
    report = _measure(subject, tmp_path, source, stil)
    assert report["measured"] is True, report
    assert report["errors"] > 0
    assert report["vectors"] == 1 and report["readback_vectors"] == 2


def test_native_waveform_aliases_preserve_resolved_boolean_values(subject, tmp_path):
    source, stil = _export(tmp_path, _document())
    text, zeros = re.subn(r"\b0(?=\s*\{)", "A", stil.read_text())
    text, ones = re.subn(r"\b1(?=\s*\{)", "B", text)
    assert zeros and ones
    text = _change_group_vector(text, "__openstil_inputs", lambda value: value.translate(str.maketrans("01", "AB")))
    stil.write_text(text)
    report = _measure(subject, tmp_path, source, stil)
    assert report["measured"] is True, report
    assert report["errors"] == 0


def test_resolved_event_changes_are_errors_even_with_the_same_waveform_label(subject):
    native = _view()
    native["cycles"][0]["pins"][0]["events"][0]["event"] = "D"
    assert subject.compare(_document(), native, period_ns=40, sample_ns=30)["errors"] > 0
