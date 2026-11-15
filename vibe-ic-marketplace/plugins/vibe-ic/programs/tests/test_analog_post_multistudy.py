from pathlib import Path

import pytest

import analog_bound_measurements as measurements
import analog_native_flow as flow
import analog_native_physical as physical
import analog_real_corner_sweep as sweep
from test_analog_native_physical import project, put, _op_study_state, _extraction_project
from test_analog_method_local_startup import psp_runtime


@pytest.mark.parametrize("case", ["complete", "missing", "failed", "a05_failed", "a05_missing"])
def test_a14_runs_each_pre_study_with_its_own_load_and_analysis(project, monkeypatch, case):
    state, _ = _op_study_state(project)
    bdir, work = physical._paths(project, "unit")
    template = put(project / "continuations/dc-study/template.sp",
        f'.include "{bdir / "unit.sp"}"\nv1 a 0 1.8\nX1 a b 0 unit\n'
        'i_load b 0 0.001\n.end\n')
    bindings = {"analysis": {"kind": "DC", "source": "v1", "start": 1.6,
                              "stop": 2.0, "step": 0.2},
                "measurements": {"vout": {"analysis": "DC", "expression": "v(b)",
                                            "unit": "V", "at": 1.8}}}
    binding_path = put(template.parent / "bindings.json", bindings)
    dest = template.parent / "native-pre"
    def run_pre(program, argv, **kwargs):
        log = put(dest / "native.log", "vout = 1.19\n")
        return {"returncode": 0, "log": str(log), "argv": ["ngspice", *argv]}
    record = measurements.run_measurements(project, bdir / "unit.sp", template,
                                            bindings, dest, run_pre)
    assert record["status"] == "PASS"
    assert record["measurements"]["vout"] == 1.19
    record["native_inputs"]["bindings"] = {"path": str(binding_path)}
    result_path = put(dest / "result.json", record)
    state["metrics"]["native_measurement_studies"].append({
        "status": "PASS", "result": str(result_path), "bindings_path": str(binding_path),
        "measurements": record["measurements"]})
    if case == "missing":
        state["metrics"]["native_measurement_studies"].append({"status": "NOT_MEASURED"})
    if case in ("a05_failed", "a05_missing"):
        state["metrics"]["native_measurement_studies"].insert(0, {
            "scope": "completed A05 operating point",
            "status": "FAIL" if case == "a05_failed" else "NOT_MEASURED"})
    if case == "failed":
        record["status"] = "FAIL"
        record["executions"][0]["returncode"] = 1
        put(result_path, record)
    _extraction_project(project, monkeypatch)
    extraction = physical._extract(project, "unit", "container", "image", "process", {})
    put(work / "A13.json", extraction)
    monkeypatch.setattr(sweep, "_run_ngspice", lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("A14 must not rerun the pre-layout testbench")))
    decks = []
    def runner(project, destination, container, image):
        def run(program, argv, **kwargs):
            deck = Path(argv[-1]).read_text()
            decks.append(deck)
            if "i_load b 0 0.001" in deck:
                log = put(destination / "native.log", "vout = 1.18\n")
            else:
                log = put(destination / "native.log", "MEAS vout=1.19\nMEAS iq=31.0\n")
            return {"returncode": 0, "log": str(log)}
        return run
    monkeypatch.setattr(flow, "NativeCommands", runner)
    result = physical._resim(project, "unit", "container", "image", "process", {"_pre_result": state})
    if case in ("failed", "a05_failed"):
        assert result["status"] == "FAIL"
        return
    if case in ("missing", "a05_missing"):
        assert result["status"] == "NOT_MEASURED"
    records = result["metrics"]["corners"]
    assert len(records) == 2
    assert len({row["post_testbench"] for row in records}) == 2
    assert [row["measurements"]["vout"] for row in records] == [1.19, 1.18]
    assert not any(row["lost_post"] for row in records)
    assert len(decks) == 2
    assert any("i_load b 0 0.0005" in deck and "op" in deck.lower() for deck in decks)
    assert any("i_load b 0 0.001" in deck and "dc v1" in deck.lower() for deck in decks)
    if case == "complete":
        import analog_mc_yield_run as mc
        put(work / "A14.json", result)
        locations = []
        def run_mc(study, name, container, pdk, samples):
            locations.append(study)
            return {"verdict": "PASS", "mc_runs": 2, "spec_yield": {}}
        monkeypatch.setattr(mc, "run_block", run_mc)
        monkeypatch.setattr(mc, "_source_yield_coverage", lambda *args: {"required": ["vout"], "missing": []})
        statistical = physical._statistics(project, "unit", "container", "image", "process", {"samples": 2})
        assert statistical["status"] == "NOT_MEASURED"
        assert "joint yield" in statistical["detail"]
        assert len(locations) == len(set(locations)) == 2


@pytest.mark.parametrize("regulated,upper,expected", [
    (1.2, 0.4, "PASS"),
    (1.2, 0.8, "NOT_MEASURED"),
    (0.9, 0.4, "NOT_MEASURED"),
])
def test_a14_keeps_dc_upper_bound_with_its_regulation_point(project, monkeypatch,
                                                          regulated, upper, expected):
    state, _ = _op_study_state(project)
    bdir, work = physical._paths(project, "unit")
    put(bdir / "spec.json", {"specs": [
        {"name": "vout", "min": 1.1, "max": 1.3, "unit": "V"},
        {"name": "dropout", "max": 0.5, "unit": "V"},
    ]})
    template = put(project / "continuations/bound-study/template.sp",
        f'.include "{bdir / "unit.sp"}"\nv1 a 0 1.8\nX1 a b 0 unit\n'
        'i_load b 0 0.001\n.end\n')
    bindings = {"analysis": {"kind": "DC", "source": "v1", "start": 1.6,
                              "stop": 2.0, "step": 0.2},
                "measurements": {
                    "regulated_vout": {"analysis": "DC", "expression": "v(b)",
                                       "unit": "V", "at": 1.6, "spec_key": "vout"},
                    "dropout": {"analysis": "DC", "expression": "v(a)-v(b)",
                                "unit": "V", "at": 1.6, "spec_key": "dropout",
                                "interpretation": "upper_bound_when_regulated",
                                "regulation_measurement": "regulated_vout"}}}
    binding_path = put(template.parent / "bindings.json", bindings)
    dest = template.parent / "native-pre"
    def run_pre(program, argv, **kwargs):
        log = put(dest / "native.log", "regulated_vout = 1.2\ndropout = 0.4\n")
        return {"returncode": 0, "log": str(log), "argv": ["ngspice", *argv]}
    record = measurements.run_measurements(project, bdir / "unit.sp", template,
                                            bindings, dest, run_pre)
    assert record["status"] == "PASS"
    record["native_inputs"]["bindings"] = {"path": str(binding_path)}
    result_path = put(dest / "result.json", record)
    state["metrics"]["native_measurement_studies"].append({
        "status": "PASS", "result": str(result_path), "bindings_path": str(binding_path),
        "measurements": record["measurements"]})
    _extraction_project(project, monkeypatch)
    put(work / "A13.json", physical._extract(project, "unit", "container", "image", "process", {}))
    def runner(project, destination, container, image):
        def run(program, argv, **kwargs):
            deck = Path(argv[-1]).read_text()
            text = (f"regulated_vout = {regulated}\ndropout = {upper}\n"
                    if "i_load b 0 0.001" in deck else
                    "MEAS vout=1.19\nMEAS iq=31.0\n")
            return {"returncode": 0, "log": str(put(destination / "native.log", text))}
        return run
    monkeypatch.setattr(flow, "NativeCommands", runner)
    result = physical._resim(project, "unit", "container", "image", "process", {"_pre_result": state})
    rows = [row for corner in result["metrics"]["corners"]
            for row in corner.get("attributed_measurements", []) if row["name"] == "dropout"]
    assert len(rows) == 1
    assert rows[0]["status"] == expected
    if expected != "PASS":
        assert not any("dropout" in corner["violations"]
                       for corner in result["metrics"]["corners"])


def test_real_ngspice_resimulates_op_and_dc_studies(project, psp_runtime):
    from declared_pdk_is_the_pdk_used_check import declared_target
    from _hostpaths import require_repo
    from test_analog_native_physical import _resim_extraction
    image, _, _ = psp_runtime
    declaration = require_repo("vibe-ic-marketplace", "plugins", "vibe-ic", "programs",
        "tests", "fixtures", "m4_native_top", "phase1", "generated_docs", "L19_CONSTRAINTS_PDK.json")
    put(project / "phase1/generated_docs/L19_CONSTRAINTS_PDK.json", declaration.read_text())
    family, _ = declared_target(project)
    bdir, _ = physical._paths(project, "unit")
    circuit = ".subckt unit a b vss\nR1 a b 1k\nR2 b vss 2k\n.ends unit\n"
    put(bdir / "unit.sp", circuit)
    put(bdir / "spec.json", {"specs": [{"name": "vout", "min": 1.0, "max": 1.3, "unit": "V"}]})
    _resim_extraction(project, "unit", circuit)
    studies = []
    for name, load, analysis in (
        ("op", 0.0001, {"kind": "OP"}),
        ("dc", 0.0002, {"kind": "DC", "source": "v1", "start": 1.6, "stop": 2.0, "step": 0.2}),
    ):
        root = project / "continuations" / name
        template = put(root / "template.sp", f'.include "{bdir / "unit.sp"}"\n'
                       f'v1 a 0 1.8\nX1 a b 0 unit\ni_load b 0 {load}\n.end\n')
        measurement = {"analysis": analysis["kind"], "expression": "v(b)", "unit": "V"}
        if name == "dc":
            measurement["at"] = 1.8
        bindings = {"analysis": analysis, "measurements": {"vout": measurement}}
        binding_path = put(root / "bindings.json", bindings)
        destination = root / "pre"
        runner = flow.NativeCommands(project, destination, "", image)
        state = measurements.run_measurements(project, bdir / "unit.sp", template,
                                              bindings, destination, runner)
        assert state["status"] == "PASS", state
        state["native_inputs"]["bindings"] = {"path": str(binding_path)}
        result_path = put(destination / "result.json", state)
        studies.append({"status": "PASS", "result": str(result_path),
                        "bindings_path": str(binding_path)})
    result = physical._resim(project, "unit", "", image, family,
                             {"_pre_result": {"metrics": {"native_measurement_studies": studies}}})
    corners = result["metrics"]["corners"]
    assert len(corners) == 2
    assert corners[0]["measurements"]["vout"] == pytest.approx(1.13333, abs=1e-4)
    assert corners[1]["measurements"]["vout"] == pytest.approx(1.06667, abs=1e-4)
    assert all(corner["native_measurement_study"] for corner in corners)


@pytest.mark.parametrize("attribution,regulated,limit,expected", [
    ("PASS", 1.2, 0.5, "PASS"),
    ("NOT_MEASURED", 1.2, 0.5, "NOT_MEASURED"),
    ("PASS", 0.9, 0.5, "NOT_MEASURED"),
    ("PASS", 1.2, 0.3, "NOT_MEASURED"),
    ("PASS", None, 0.5, "NOT_MEASURED"),
])
def test_public_post_layout_does_not_promote_unattributed_headroom(
        tmp_path, attribution, regulated, limit, expected):
    import flow_native_analog as analog
    from test_flow_native_analog import project_at
    project = project_at(tmp_path, [{"name": "Dropout", "max": limit, "unit": "V"},
                                    {"name": "Vout", "min": 1.1, "max": 1.3, "unit": "V"}])
    row = {"name": "dropout", "label": "headroom", "status": attribution,
           "value": 0.4 if attribution == "PASS" else None,
           "native_value": 0.4, "native_unit": "V", "unit": "V",
           "interpretation": "upper_bound_when_regulated",
           "regulation_measurement": "regulated_vout"}
    pair = {"name": "vout", "label": "regulated_vout", "status": "NOT_MEASURED",
            "native_value": regulated, "native_unit": "V"}
    metrics = {"unit": {"native_executed": True, "native_step": "A14", "corners": [
        {"style": "nominal", "measurements": {"headroom": 0.4},
         "attributed_measurements": [row, pair]}]}}
    checks = analog.declared_spec_checks(project, metrics=metrics)
    dropout = next(check for check in checks if check["name"] == "Dropout")
    assert dropout["status"] == expected


def test_public_post_layout_preserves_multiple_source_contexts(tmp_path):
    import flow_native_analog as analog
    from test_flow_native_analog import project_at
    project = project_at(tmp_path, [{"name": "Dropout", "max": 0.5, "unit": "V"},
                                    {"name": "Vout", "min": 1.1, "max": 1.3, "unit": "V"}])
    contexts = [
        {"name": "dropout", "label": "one", "status": "PASS", "native_value": 0.4,
         "native_unit": "V", "interpretation": "upper_bound_when_regulated",
         "regulation_measurement": "vout_one"},
        {"name": "vout", "label": "vout_one", "status": "NOT_MEASURED",
         "native_value": 1.2, "native_unit": "V"},
        {"name": "dropout", "label": "two", "status": "NOT_MEASURED", "native_value": 0.8,
         "native_unit": "V", "interpretation": "upper_bound_when_regulated",
         "regulation_measurement": "vout_two"},
        {"name": "vout", "label": "vout_two", "status": "NOT_MEASURED",
         "native_value": 1.2, "native_unit": "V"},
    ]
    metrics = {"unit": {"native_executed": True, "native_step": "A14", "corners": [
        {"style": "nominal", "measurements": {"one": 0.4, "two": 0.8},
         "attributed_measurements": contexts}]}}
    checks = [check for check in analog.declared_spec_checks(project, metrics=metrics)
              if check["name"] == "Dropout"]
    assert [check["status"] for check in checks] == ["PASS", "NOT_MEASURED"]
    assert [check["native_value"] for check in checks] == [0.4, 0.8]
    assert all(check["corner"] == "nominal" for check in checks)
