import gzip
from contextlib import contextmanager
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
pytest.importorskip("librelane")
from librelane.common import Path as NativePath
from librelane.config import Config
from librelane.state import DesignFormat, State
from librelane.steps import StepError, StepException
import flow_density_topup as density
import flow_engine as engine


def native_density_report(errors=0):
    layers = ("FOM", "POLY", "LI", "MET1", "MET2", "MET3", "MET4", "MET5")
    tiles = max(1, errors)
    rows = [f"XTILES: {tiles + 9}", "YTILES: 10",
            f"Stepped area density results (total tiles = {tiles}):",
            "Side adjustment = 1.000", "Top adjustment = 1.000"]
    for layer in layers:
        rows.append(f"{layer} Density:")
        for x in range(tiles):
            failed = layer == "FOM" and x < errors
            rows.append(f"Tile ({x}, 0):   " + ("0.300" if failed else "0.500"))
            if failed:
                rows.append("***Error:  FOM Density < 33%")
    rows.append("Whole-chip (global) density results:")
    rows.extend(f"{layer} Density: 0.500" for layer in layers)
    return "\n".join(rows) + "\n"


REPORT = native_density_report()


def density_report_id(value):
    # Preserve existing test IDs when the native fixture gains grid dimensions.
    if isinstance(value, str) and value.startswith("XTILES:"):
        return value.split("\n", 2)[2]
    return None


@pytest.fixture
def driver(tmp_path, monkeypatch):
    # The default fixture exercises the native distributed path on one visible CPU.
    monkeypatch.setattr(os, "cpu_count", lambda: 1)
    helpers = tmp_path / "sky130A/libs.tech/magic"
    helpers.mkdir(parents=True)
    (helpers / "generate_fill.py").write_text(
        "import gzip, pathlib, sys\n"
        "assert len(sys.argv) == 3 and sys.argv[2] == '-dist'\n"
        "source = pathlib.Path(sys.argv[1])\n"
        "assert source.name == 'unit.gds' and not source.is_absolute()\n"
        "assert source.is_symlink() and source.read_bytes() == b'layout'\n"
        "with gzip.open(source.stem + '_fill_pattern.gds.gz', 'wb') as stream:\n"
        "    stream.write(b'pattern')\n")
    source = tmp_path / "source.gds"
    source.write_bytes(b"layout")
    work = tmp_path / "step"
    work.mkdir()

    class Driver:
        config = {"MAGICRC": str(tmp_path / "pad-extraction.magicrc"), "DESIGN_NAME": "unit",
                  "PDK": "sky130A", "PDK_ROOT": str(tmp_path), "KLAYOUT_DENSITY_RUNSET": None}
        step_dir = str(work)
        calls = []

        def run_magic(self, *args, **kwargs):
            return density.DensityTopUp.run_magic(self, *args, **kwargs)

        def top_up_metals(self, *args, **kwargs):
            return density.DensityTopUp.top_up_metals(self, *args, **kwargs)

        def trim_overfull(self, *args, **kwargs):
            return density.DensityTopUp.trim_overfull(self, *args, **kwargs)

        def warn(self, message):
            self.warning = message

        def extract_env(self, kwargs):
            return kwargs, os.environ.copy()

        def run_subprocess(self, command, log_to, env, **kwargs):
            self.calls.append(command)
            assert env["PDK"] == self.config["PDK"] and env["PDK_ROOT"] == str(tmp_path)
            if command[0] == "klayout":
                assert Path(command[4]).name == "insert_cell.py"
                paths = dict(item.split("=", 1) for item in command if "=" in item)
                assert Path(paths["input"]).name == Path(paths["output"]).name == "unit.gds"
                if getattr(self, "simulate_missing_merge", False):
                    return {"returncode": 0}
                with gzip.open(paths["insert"], "rb") as stream:
                    Path(paths["output"]).write_bytes(Path(paths["input"]).read_bytes() + stream.read())
                Path(log_to).write_text("merge test double\n")
            else:
                result = subprocess.run(command, env=env, capture_output=True, text=True, **kwargs)
                Path(log_to).write_text(result.stdout + result.stderr)
                if kwargs.get("check", True):
                    result.check_returncode()
                return {"returncode": result.returncode}

    def check_report(report, exit_code=0, *, absolute_source=False):
        (helpers / "check_density.py").write_text(
            "import pathlib, sys\n"
            "assert len(sys.argv) == 3 and sys.argv[2] == '-report-total'\n"
            "source = pathlib.Path(sys.argv[1])\n"
            "assert source.name == 'unit.gds' and not source.is_absolute()\n"
            "assert source.read_bytes() == (b'layout' if source.is_symlink() else b'layoutpattern')\n"
            f"print('Running density checks on file', source.absolute() if {absolute_source!r} else source)\n"
            f"print({report!r})\n"
            f"sys.exit({exit_code})\n")

    check_report(REPORT + "Done!\n")
    state = State({DesignFormat.GDS: NativePath(str(source))}, metrics={density.METRIC: 0})
    return Driver(), state, check_report


@pytest.mark.parametrize("visible,grant,threads,distributed", [
    (32, 4, "4", False), (8, 8, "2", False), (4, 4, "4", True), (2, 4, "4", True),
])
def test_magic_fill_pool_respects_cpu_budget(driver, monkeypatch, visible, grant, threads, distributed):
    import flow_native_adapters

    step, state, _ = driver
    monkeypatch.setattr(os, "cpu_count", lambda: visible)
    monkeypatch.setattr(flow_native_adapters, "container_cpus", lambda: grant)
    monkeypatch.setenv("VIBEIC_EDA_THREADS", threads)
    helper = Path(step.config["PDK_ROOT"]) / step.config["PDK"] / "libs.tech/magic/generate_fill.py"
    if not distributed:
        helper.write_text(helper.read_text().replace(
            "assert len(sys.argv) == 3 and sys.argv[2] == '-dist'", "assert len(sys.argv) == 2"))
    views, metrics = density.DensityTopUp.run_magic(step, state)
    assert step.calls[0][2:] == (["unit.gds", "-dist"] if distributed else ["unit.gds"])
    assert metrics == {density.MAGIC_METRIC: 0}
    assert Path(str(views[DesignFormat.GDS])).read_bytes() == b"layoutpattern"


def test_magic_helpers_merge_current_layout_and_count_every_native_error(driver):
    step, state, report = driver
    report(native_density_report(2) + "Done!\n")
    views, metrics = density.DensityTopUp.run_magic(step, state)
    assert metrics == {"magic__density_error__count": 2}
    assert Path(str(views[DesignFormat.GDS])).read_bytes() == b"layoutpattern"
    assert len(step.calls) == 3
    assert (Path(str(views[DesignFormat.GDS])).parent.parent / "density.log").is_file()
    assert state[DesignFormat.GDS].endswith("source.gds")


def test_magic_adopted_layout_and_native_logs_outlive_run_scratch(driver):
    # The adopted GDS is the state handed to later rows and later runner
    # invocations; the run scratch is deleted when this process ends.
    step, state, report = driver
    report(native_density_report(2) + "Done!\n")
    views, _ = density.DensityTopUp.run_magic(step, state)
    adopted = Path(str(views[DesignFormat.GDS])).resolve()
    step_dir = Path(step.step_dir).resolve()
    assert adopted.is_relative_to(step_dir)
    assert not adopted.is_relative_to(Path(density.tempfile.current_run()).resolve())
    assert {"fill.log", "merge.log", "density.log"} <= {p.name for p in step_dir.iterdir()}


@pytest.mark.parametrize("report", ["", "Done!\n", REPORT, "FOM Density: 0.400\nDone!\n"],
                         ids=density_report_id)
def test_magic_requires_completed_measured_density_report(driver, report):
    step, state, write_report = driver
    write_report(report)
    with pytest.raises(StepException, match="incomplete or unmeasured"):
        density.DensityTopUp.run_magic(step, state)


def test_stale_combined_layout_cannot_supply_a_magic_pass(driver):
    step, state, _ = driver
    stale = Path(step.step_dir) / "checked" / "unit.gds"
    stale.parent.mkdir()
    stale.write_bytes(b"layoutpattern")
    step.simulate_missing_merge = True
    with pytest.raises(StepException, match="native fill merge left no combined GDS"):
        density.DensityTopUp.run_magic(step, state)


@pytest.mark.parametrize("damage", [
    lambda text: text.replace("Tile (0, 0):   0.500", "Tile (0, 0):   NaN", 1),
    lambda text: text.replace("Tile (1, 0):   0.300", "Tile (0, 0):   0.300", 1),
    lambda text: text.replace("Whole-chip (global) density results:", "Other project output:"),
])
def test_malformed_density_report_cannot_clear_native_findings(driver, damage):
    step, state, write_report = driver
    write_report(damage(native_density_report(2)) + "Done!\n")
    with pytest.raises(StepException, match="incomplete or unmeasured"):
        density.DensityTopUp.run_magic(step, state)


def test_magic_clean_report_produces_magic_zero(driver):
    step, state, _ = driver
    _, metrics = density.DensityTopUp.run_magic(step, state)
    assert metrics == {"magic__density_error__count": 0}


def test_sky130_reconciles_native_density_total(tmp_path):
    layout = tmp_path / "current" / "unit.gds"
    header = f"Running density checks on file {layout}\n"
    report = native_density_report(2)
    finding = "***Error:  FOM Density < 33%\n"
    footer = "Done! Density violations: 2\n"
    clean = "Done! Density violations: 0\n"
    assert density._magic_density_count(header + report + footer, "sky130A", source=layout) == 2
    assert density._magic_density_count(header + REPORT + clean, "sky130A", source=layout) == 0
    for omitted in (1, 2):
        damaged = header + report.replace(finding, "", omitted) + footer
        assert density._magic_density_count(damaged, "sky130A", source=layout) == 2
        with pytest.raises(ValueError, match="violation total disagrees"):
            density._magic_density_findings(damaged, "sky130A", source=layout)
    for bad_footer in ("", "Done!\n", "Done! Density violations: NaN\n", clean + clean):
        with pytest.raises(ValueError, match="missing or invalid native density total"):
            density._magic_density_count(header + REPORT + bad_footer, "sky130A", source=layout)
        assert density._magic_density_count(header + report + bad_footer, "sky130A", source=layout) == 2
    for duplicate in (clean + footer, footer + clean):
        assert density._magic_density_count(header + REPORT + duplicate, "sky130A", source=layout) == 2
    for bad_header in ("", header + header, header.replace("/current/", "/foreign/")):
        with pytest.raises(ValueError, match="does not name the current layout"):
            density._magic_density_count(bad_header + REPORT + clean, "sky130A", source=layout)


def test_magic_resolves_the_native_footer_before_publishing_zero(driver):
    step, state, write_report = driver
    write_report(REPORT + "Done!\n", absolute_source=True)
    with pytest.raises(StepException, match="incomplete or unmeasured"):
        density.DensityTopUp.run_magic(step, state)
    write_report(REPORT + "Done! Density violations: 0\n", absolute_source=True)
    _, metrics = density.DensityTopUp.run_magic(step, state)
    assert metrics == {density.MAGIC_METRIC: 0}


def test_mixed_layout_report_preserves_only_current_density_evidence(driver):
    step, state, write_report = driver
    foreign = Path(step.step_dir) / "foreign" / "unit.gds"
    suffix = f"Running density checks on file {foreign}\nDone! Density violations: 10\n"
    for current_footer in ("Done! Density violations: 0\n", ""):
        write_report(REPORT + current_footer + suffix, absolute_source=True)
        with pytest.raises(StepException, match="incomplete or unmeasured"):
            density.DensityTopUp.run_magic(step, state)

    write_report(REPORT + "Done! Density violations: 2\n" + suffix, absolute_source=True)
    _, metrics = density.DensityTopUp.run_magic(step, state)
    assert metrics == {density.MAGIC_METRIC: 2}


def test_foreign_density_banner_with_tab_cannot_supply_violations(driver):
    step, state, write_report = driver
    foreign = Path(step.step_dir) / "foreign" / "unit.gds"
    suffix = f"Running density checks on file\t{foreign}\nDone! Density violations: 99\n"
    write_report(REPORT + "Done! Density violations: 0\n" + suffix, absolute_source=True)
    with pytest.raises(StepException, match="incomplete or unmeasured"):
        density.DensityTopUp.run_magic(step, state)


@pytest.mark.parametrize("bad_line", ["XTILES", "stepped-header"])
def test_absolute_native_density_keeps_positive_total_with_damaged_metadata(driver, bad_line):
    step, state, write_report = driver
    if bad_line == "XTILES":
        report = REPORT.replace("XTILES: 10", "XTILES: ?", 1)
    else:
        report = REPORT.replace("total tiles = 1", "total tiles = ?", 1)
    assert report != REPORT
    foreign = Path(step.step_dir) / "foreign" / "unit.gds"
    suffix = f"Running density checks on file\t{foreign}\nDone! Density violations: 99\n"
    write_report(report + "Done! Density violations: 10\n" + suffix, absolute_source=True)
    _, metrics = density.DensityTopUp.run_magic(step, state)
    assert metrics == {density.MAGIC_METRIC: 10}


def test_truncated_density_report_preserves_only_current_observed_violations(driver):
    step, state, write_report = driver
    global_header = "Whole-chip (global) density results:"
    truncated = native_density_report(2).split(global_header)[0]
    write_report(truncated, absolute_source=True)
    views, metrics = density.DensityTopUp.run_magic(step, state)
    assert metrics == {density.MAGIC_METRIC: 2}
    layout = Path(str(views[DesignFormat.GDS]))
    assert layout == Path(step.step_dir) / "checked" / "unit.gds"
    with pytest.raises(ValueError, match="unexpected native density record"):
        density._magic_density_findings(
            (Path(step.step_dir) / "density.log").read_text(), "sky130A", source=layout)

    write_report(REPORT.split(global_header)[0], absolute_source=True)
    with pytest.raises(StepException, match="incomplete or unmeasured"):
        density.DensityTopUp.run_magic(step, state)

    foreign = layout.parent.parent / "other_project" / layout.name
    report = f"Running density checks on file {foreign}\n{truncated}"
    with pytest.raises(ValueError, match="does not name the current layout"):
        density._magic_density_count(report, "sky130A", source=layout)


@pytest.mark.parametrize("damage", [
    lambda text: text.replace("Tile (0, 0):   0.500", "Tile (0, 0):   NaN", 1),
    lambda text: text.replace("Tile (0, 0):   0.500\n", "", 1),
    lambda text: text.replace("Tile (0, 0):   0.500\n", "Tile (0, 0):   0.500\n" * 2, 1),
], ids=["nan", "short", "duplicate"])
def test_damaged_density_details_preserve_current_native_positive_total(driver, damage):
    step, state, write_report = driver
    for footer in (
        "Done! Density violations: 2\n",
        "Done! Density violations: 0\nDone! Density violations: 2\n",
        "Done! Density violations: 2\nDone! Density violations: 0\n",
    ):
        write_report(damage(REPORT) + footer, absolute_source=True)
        _, metrics = density.DensityTopUp.run_magic(step, state)
        assert metrics == {density.MAGIC_METRIC: 2}
    write_report(damage(REPORT) + "Done! Density violations: 0\n", absolute_source=True)
    with pytest.raises(StepException, match="incomplete or unmeasured"):
        density.DensityTopUp.run_magic(step, state)


@pytest.mark.parametrize("missing", ["PDK_ROOT", "check_density.py"])
def test_no_density_backend_remains_unmeasured(driver, missing):
    step, state, _ = driver
    if missing == "PDK_ROOT":
        step.config = {**step.config, "PDK_ROOT": None}
    else:
        (Path(step.config["PDK_ROOT"]) / step.config["PDK"] / "libs.tech/magic" / missing).unlink()
    with pytest.raises(StepException, match="no configured native density"):
        density.DensityTopUp.run_magic(step, state)


def test_native_step_retains_magicrc_and_runs_helper_backend(driver, monkeypatch):
    step, state, _ = driver
    state = State(state, metrics={density.METRIC: 1})
    config = Config({item.name: None for item in density.DensityTopUp.get_all_config_variables()},
                    overrides={**step.config, "UNRELATED": "filtered"})
    constructed = density.DensityTopUp(config, state, _no_revalidate_conf=True)
    assert constructed.config.get("MAGICRC") == step.config["MAGICRC"]
    assert "UNRELATED" not in constructed.config
    constructed.step_dir = step.step_dir
    monkeypatch.setattr(constructed, "run_subprocess", step.run_subprocess)
    views, metrics = constructed.run(state)
    assert metrics == {"magic__density_error__count": 0}
    assert Path(str(views[DesignFormat.GDS])).read_bytes() == b"layoutpattern"


@pytest.mark.parametrize("runset", [None, "native.drc"])
def test_native_zero_does_not_invoke_topup(driver, runset):
    step, state, _ = driver
    step.config = {**step.config, "KLAYOUT_DENSITY_RUNSET": runset, "MAGICRC": None}
    assert density.DensityTopUp.run(step, state) == ({}, {})
    assert step.calls == []
    assert state.metrics[density.METRIC] == 0


def test_native_missing_deck_and_count_skip_without_fabricating_zero(driver):
    step, state, _ = driver
    state = State(state, metrics={})
    step.config = {**step.config, "MAGICRC": None}
    assert density.DensityTopUp.run(step, state) == ({}, {})
    assert step.calls == []
    assert density.METRIC not in state.metrics


def test_configured_deck_missing_native_count_remains_unmeasured(driver):
    step, state, _ = driver
    state = State(state, metrics={})
    step.config = {**step.config, "KLAYOUT_DENSITY_RUNSET": "native.drc"}
    with pytest.raises(StepException, match="has not produced its native count"):
        density.DensityTopUp.run(step, state)


def test_native_positive_without_fill_engine_preserves_original_failure(driver, monkeypatch):
    step, state, _ = driver
    state = State(state, metrics={density.METRIC: 2})
    step.config = {**step.config, "KLAYOUT_DENSITY_RUNSET": "native.drc"}
    monkeypatch.setenv("VIBEIC_KLAYOUT_TOOLS", str(Path(step.step_dir) / "absent"))
    assert density.DensityTopUp.run(step, state) == ({}, {})
    row = next(row for row in engine.read_json(engine.TABLE)["steps"]
               if row["name"] == "metal_density_fill")
    measured = engine.measure(row["checks"], state.metrics, step.config, {"ic": True})
    assert measured[0]["status"] == "FAIL" and measured[0]["value"] == 2
    assert measured[0]["limit"] == 0


def test_native_positive_without_deck_or_helpers_remains_unmeasured(driver):
    step, state, _ = driver
    state = State(state, metrics={density.METRIC: 2})
    step.config = {**step.config, "PDK_ROOT": None}
    with pytest.raises(StepException, match="NOT_MEASURED: no configured native density"):
        density.DensityTopUp.run(step, state)
    assert state.metrics[density.METRIC] == 2


def test_positive_magic_result_keeps_filled_candidate_and_native_failure(driver):
    step, state, report = driver
    state = State(state, metrics={density.MAGIC_METRIC: 695})
    report(native_density_report(98) + "Done!\n")
    views, metrics = density.DensityTopUp.run(step, state)
    filled = State(state, overrides=views, metrics={**state.metrics, **metrics})
    assert Path(str(filled[DesignFormat.GDS])).read_bytes() == b"layoutpattern"
    assert filled[DesignFormat.GDS] != state[DesignFormat.GDS]
    row = next(row for row in engine.read_json(engine.TABLE)["steps"]
               if row["name"] == "metal_density_fill")
    observed = engine.measure(row["checks"], filled.metrics, step.config, {"ic": True})
    assert observed[0]["status"] == "FAIL"
    assert observed[0]["value"] == 98 and observed[0]["limit"] == 0


@pytest.mark.parametrize("report,exit_code", [("Done!\n", 0), (REPORT + "Done!\n", 1)],
                         ids=density_report_id)
def test_incomplete_or_failed_magic_repair_remains_unmeasured(driver, report, exit_code):
    step, state, write_report = driver
    state = State(state, metrics={density.METRIC: 2})
    write_report(report, exit_code=exit_code)
    with pytest.raises(StepException, match="NOT_MEASURED: native Magic density report"):
        density.DensityTopUp.run(step, state)
    assert state.metrics[density.METRIC] == 2


@pytest.mark.parametrize("backend,count,status", [
    ("magic", 0, "PASS"), ("magic", 2, "FAIL"),
    ("klayout", 0, "PASS"), ("klayout", 2, "FAIL"), (None, None, "NOT_MEASURED")])
def test_density_recipe_measures_actual_backend_and_dfm_observes_it(tmp_path, backend, count, status):
    features = {"ic": True, "physical": True, "analog_physical": False,
                "digital_physical": True, "assembly_only": False, "requires_advanced_dfm": False}
    metrics = {f"{backend}__density_error__count": count} if backend else {}
    table = engine.read_json(engine.TABLE)
    row = next(item for item in table["steps"] if item["name"] == "metal_density_fill")
    selected = engine.choose_tool(row["tool"], features)
    assert "Checker.KLayoutDensity" not in selected["steps"]
    config = {"KLAYOUT_DENSITY_RUNSET": "native.drc"}
    measured = engine.measure(row["checks"], metrics, config, features)
    assert len(measured) == 1 and measured[0]["status"] == status
    assert measured[0]["limit"] == 0
    dfm = next(item for item in table["steps"] if item["name"] == "design_for_manufacturability")
    observations, _ = engine.report_observations(
        dfm, tmp_path, SimpleNamespace(metrics=metrics.copy()), {}, features, None)
    assert observations[0]["values"] == metrics


def test_native_density_check_applies_to_ic_without_a_configured_deck():
    row = next(row for row in engine.read_json(engine.TABLE)["steps"]
               if row["name"] == "metal_density_fill")
    assert "enabled_by" not in row["checks"][0]
    assert "enabled_default" not in row["checks"][0]
    assert engine.measure(row["checks"], {}, {"KLAYOUT_DENSITY_RUNSET": None}, {"ic": True})[0]["status"] == "NOT_MEASURED"
    assert engine.measure(row["checks"], {}, {}, {"ic": True})[0]["status"] == "NOT_MEASURED"
    measured = engine.measure(row["checks"], {}, {"KLAYOUT_DENSITY_RUNSET": "native.drc"}, {"ic": True})
    assert measured[0]["status"] == "NOT_MEASURED"


def test_magic_measurement_checks_current_gds_despite_carried_klayout_zero(driver):
    step, state, report = driver
    report(native_density_report(1) + "Done!\n")
    views, metrics = density.MagicDensity.run(step, state)
    assert views == {} and metrics == {density.MAGIC_METRIC: 1}
    assert state.metrics[density.METRIC] == 0
    assert len(step.calls) == 1
    assert (Path(step.step_dir) / "density.log").is_file()


def test_magic_measurement_preserves_configured_klayout_producer(driver):
    step, state, _ = driver
    step.config = {**step.config, "KLAYOUT_DENSITY_RUNSET": "native.drc", "PDK_ROOT": None}
    assert density.MagicDensity.run(step, state) == ({}, {})
    assert step.calls == []


def test_magic_measurement_missing_native_helper_is_unmeasured(driver):
    step, state, _ = driver
    step.config = {**step.config, "PDK_ROOT": None}
    with pytest.raises(StepException, match="no configured native density"):
        density.MagicDensity.run(step, state)
    assert step.calls == []


def test_magic_measurement_failed_native_process_is_unmeasured(driver):
    step, state, report = driver
    report(REPORT + "Done!\n", exit_code=1)
    with pytest.raises(StepException, match="incomplete or unmeasured"):
        density.MagicDensity.run(step, state)


@pytest.mark.parametrize("count", [0, 2])
def test_topup_uses_fresh_magic_count_without_klayout_runset(driver, count):
    step, state, _ = driver
    state = State(state, metrics={density.METRIC: 9, density.MAGIC_METRIC: count})
    views, metrics = density.DensityTopUp.run(step, state)
    if count == 0:
        assert (views, metrics) == ({}, {})
        assert step.calls == []
    else:
        assert metrics == {density.MAGIC_METRIC: 0}
        assert len(step.calls) == 3


def test_configured_klayout_producer_missing_count_cannot_use_magic_count(driver):
    step, state, _ = driver
    state = State(state, metrics={density.MAGIC_METRIC: 0})
    step.config = {**step.config, "KLAYOUT_DENSITY_RUNSET": "native.drc"}
    with pytest.raises(StepException, match="has not produced its native count"):
        density.DensityTopUp.run(step, state)


@pytest.mark.parametrize("body", [
    "Stepped area density results (total tiles = 1):\nFOM Density: 0.400\n",
    REPORT.replace("LI Density: 0.500\n", ""),
    REPORT.replace("LI Density: 0.500\n", "LI Density: nan\n"),
    REPORT.replace("MET1 Density:\nTile (0, 0):   0.500\n", "MET1 Density:\n"),
    REPORT.replace("MET2 Density:\nTile (0, 0)", "MET2 Density:\nTile (48, 12)"),
    REPORT.replace("MET3 Density: 0.500\n", "MET3 Density: 0.300\n***Erro: MET3 Density < 35%\n"),
], ids=density_report_id)
def test_completed_but_incomplete_or_malformed_report_cannot_pass(driver, body):
    step, state, write_report = driver
    write_report(body + "Done!\n")
    with pytest.raises(StepException, match="incomplete or unmeasured"):
        density.MagicDensity.run(step, state)


def test_stale_density_report_cannot_pass_without_a_fresh_write(driver, monkeypatch):
    step, state, _ = driver
    (Path(step.step_dir) / "density.log").write_text(REPORT + "Done!\n")
    monkeypatch.setattr(step, "run_subprocess", lambda *args, **kwargs: {"returncode": 0})
    with pytest.raises(StepException, match="incomplete or unmeasured"):
        density.MagicDensity.run(step, state)


@pytest.mark.parametrize("pdk", ["ihp-sg13g2", "ihp-sg13cmos5l"])
def test_native_ihp_helper_keeps_stepped_and_global_findings(pdk):
    report = ["Stepped area density results (total tiles = 1):",
              "Side adjustment = 0.500", "Top adjustment = 0.500"]
    metals = ("MET1", "MET2", "MET3", "MET4", "MET5")
    for layer in ("Active (Diffusion)", *metals):
        report.extend((f"{layer} Density:", "Tile (0, 0):   0.200"))
        if layer == "Active (Diffusion)":
            report.append("***Error:  Active Density < 25% (AFil.g2)")
    report.append("Whole-chip (global) density results:")
    for layer in ("Active (Diffusion)", "POLY", *metals, "TOP1", "TOP2"):
        report.append(f"{layer} Density: 0.100")
        if layer == "POLY":
            report.append("***Error:  Poly Density < 15% (GFil.g)")
    report.append("Done!")
    assert density._magic_density_count("\n".join(report), pdk) == 2
    report.remove("TOP2 Density: 0.100")
    with pytest.raises(ValueError, match="unexpected native density record"):
        density._magic_density_count("\n".join(report), pdk)


@pytest.mark.parametrize("prefix", [
    pytest.param("***Error:  FOM Density < 33%\n", id="orphan-native-finding"),
    pytest.param("  \tStepped area density results (total tiles = 1):\n", id="indented-duplicate-header"),
])
def test_density_rejects_orphan_findings_and_indented_duplicate_headers(driver, prefix):
    step, state, write_report = driver
    write_report(prefix + REPORT + "Done!\n")
    with pytest.raises(StepException, match="incomplete or unmeasured"):
        density.MagicDensity.run(step, state)


SKY130_LIKE_TLEF = """
MANUFACTURINGGRID 0.005 ;
LAYER li1
  TYPE ROUTING ;
  WIDTH 0.17 ;
  SPACING 0.17 ;
  AREA 0.0561 ;
END li1
LAYER met1
  TYPE ROUTING ;
  WIDTH 0.14 ;
  SPACINGTABLE
     PARALLELRUNLENGTH 0
     WIDTH 0 0.14
     WIDTH 3 0.28 ;
  AREA 0.083 ;
  DENSITYCHECKWINDOW 700 700 ;
  DENSITYCHECKSTEP 70 ;
END met1
LAYER met2
  TYPE ROUTING ;
  WIDTH 0.14 ;
  SPACINGTABLE
     PARALLELRUNLENGTH 0
     WIDTH 0 0.14
     WIDTH 3 0.28 ;
  AREA 0.0676 ;
  DENSITYCHECKWINDOW 700 700 ;
  DENSITYCHECKSTEP 70 ;
END met2
LAYER met3
  TYPE ROUTING ;
  WIDTH 0.3 ;
  SPACING 0.3 ;
  AREA 0.24 ;
END met3
"""

SKY130_LIKE_MAP = """
met1    LEFPIN,NET,SPNET,PIN,VIA 68  20
met1    LEFPIN,PIN               68  16
met2    LEFPIN,NET,SPNET,PIN,VIA 69  20
met3    LEFPIN,NET,SPNET,PIN,VIA 70  20
"""


def metal_report(failures, whole=()):
    """Native report with MET<n> findings at the given tiles."""
    layers = ("FOM", "POLY", "LI", "MET1", "MET2", "MET3", "MET4", "MET5")
    tiles = [(x, 0) for x in range(3)]
    rows = [f"XTILES: {len(tiles) + 9}", "YTILES: 10",
            f"Stepped area density results (total tiles = {len(tiles)}):",
            "Side adjustment = 1.000", "Top adjustment = 1.000"]
    for layer in layers:
        rows.append(f"{layer} Density:")
        for tile in tiles:
            low = (layer, tile) in failures
            rows.append(f"Tile ({tile[0]}, {tile[1]}):   " + ("0.330" if low else "0.500"))
            if low:
                rows.append(f"***Error:  {layer} Density < 35%")
    rows.append("Whole-chip (global) density results:")
    for layer in layers:
        rows.append(f"{layer} Density: " + ("0.300" if layer in whole else "0.500"))
        if layer in whole:
            rows.append(f"***Error:  {layer} Density < 35%")
    return "\n".join(rows) + "\nDone!\n"


def test_native_findings_keep_section_floor_and_window():
    text = metal_report({("MET2", (1, 0)), ("MET2", (2, 0))}, whole=("MET1",))
    assert density._magic_density_findings(text, "sky130A") == [
        ("MET2", "<", 35, (1, 0)), ("MET2", "<", 35, (2, 0)), ("MET1", "<", 35, None)]
    assert density._magic_density_count(text, "sky130A") == 3


def test_density_rejects_the_same_missing_interior_tile_in_every_layer():
    text = metal_report({("MET2", (1, 0))})
    short = text.replace("total tiles = 3", "total tiles = 2").replace(
        "Tile (1, 0):   0.330\n***Error:  MET2 Density < 35%\n", "").replace(
        "Tile (1, 0):   0.500\n", "")

    assert density._magic_density_count(text, "sky130A") == 1
    with pytest.raises(ValueError, match="incomplete native density tile grid"):
        density._magic_density_count(short, "sky130A")


def test_density_rejects_a_missing_edge_with_a_smaller_summary_total():
    text = metal_report({("MET2", (2, 0))})
    short = text.replace("total tiles = 3", "total tiles = 2").replace(
        "Tile (2, 0):   0.330\n***Error:  MET2 Density < 35%\n", "").replace(
        "Tile (2, 0):   0.500\n", "")

    assert density._magic_density_count(text, "sky130A") == 1
    with pytest.raises(ValueError, match="incomplete native density tile grid"):
        density._magic_density_count(short, "sky130A")


@pytest.mark.parametrize("bad_width", ["", "XTILES: NaN\n", "XTILES: 0\n",
                                        "XTILES: 12\nXTILES: 12\n"])
def test_density_refuses_invalid_native_grid_dimensions(bad_width):
    text = metal_report(set()).replace("XTILES: 12\n", bad_width)
    with pytest.raises(ValueError, match="invalid native density tile dimensions"):
        density._magic_density_count(text, "sky130A")


def test_techlef_fill_rules_read_minimum_width_area_spacing_and_density_window():
    rules = density.techlef_fill_rules(SKY130_LIKE_TLEF)
    assert rules["met1"] == {"width_um": 0.14, "area_um2": 0.083, "space_um": 0.14,
                             "wide_spacing_um": [[3.0, 0.28]], "window_um": [700.0, 700.0],
                             "step_um": 70.0}
    assert rules["met2"]["area_um2"] == 0.0676
    # No declared density window: nothing is assumed for the layer.
    assert "met3" not in rules and "li1" not in rules


def gds_bytes(pairs):
    record = lambda kind, data_type, body=b"": struct.pack(">HBB", 4 + len(body), kind, data_type) + body
    out = record(0x00, 0x02, struct.pack(">h", 600))
    for layer, data_type in pairs:
        out += (record(0x08, 0x00) + record(0x0D, 0x02, struct.pack(">h", layer))
                + record(0x0E, 0x02, struct.pack(">h", data_type))
                + record(0x10, 0x03, struct.pack(">10i", *([0] * 10))) + record(0x11, 0x00))
    return out + record(0x04, 0x00)


@pytest.mark.parametrize("compressed", [False, True])
def test_gds_layer_datatypes_read_plain_and_gzip_streams(tmp_path, compressed):
    data = gds_bytes([(68, 99), (69, 99), (68, 99)])
    path = tmp_path / ("p.gds.gz" if compressed else "p.gds")
    path.write_bytes(gzip.compress(data) if compressed else data)
    assert density.gds_layer_datatypes(path) == {(68, 99), (69, 99)}


def test_metal_topup_layers_fill_reported_windows_on_generator_datatype():
    findings = [("MET2", "<", 35, (25, 3)), ("MET2", "<", 35, (24, 3)), ("MET1", "<", 35, None),
                ("FOM", "<", 33, (1, 1)), ("MET3", "<", 35, (0, 0))]
    layers = density.metal_topup_layers(findings, SKY130_LIKE_MAP, SKY130_LIKE_TLEF,
                                        {(68, 99), (69, 99), (65, 99)})
    assert [layer["name"] for layer in layers] == ["met1", "met2"]
    met1, met2 = layers
    assert met1["whole_die"] and "tiles" not in met1
    assert met2["tiles"] == [[24, 3], [25, 3]]
    assert met2["layer"] == [69, 20] and met2["fill_datatype"] == 99
    assert met2["space_um"] == 0.14 and met2["wide_spacing_um"] == [[3.0, 0.28]]
    # A generator that left no single fill datatype on the layer: no top-up.
    assert density.metal_topup_layers(findings, SKY130_LIKE_MAP, SKY130_LIKE_TLEF,
                                      {(69, 99), (69, 98)}) == []


@pytest.mark.parametrize("die_points", [
    [(100, 200), (81000, 78000)],
    [(100, 200), (81000, 200), (81000, 39000),
     (40500, 39000), (40500, 78000), (100, 78000)],
], ids=["rectangle", "L_shape"])
def test_magic_metal_shortfall_is_topped_up_and_rechecked_natively(driver, tmp_path, monkeypatch, die_points):
    monkeypatch.setattr(density, "sky130_density_extent", lambda *args, **kwargs: [5, 7, 905, 707])
    step, state, _ = driver
    tlef, layer_map = tmp_path / "tech.tlef", tmp_path / "layers.map"
    tlef.write_text(SKY130_LIKE_TLEF)
    layer_map.write_text(SKY130_LIKE_MAP)
    step.config = {**step.config, "TECH_LEFS": {"nom_*": str(tlef)}, "KLAYOUT_DEF_LAYER_MAP": str(layer_map)}
    odb_path = tmp_path / "unit.odb"
    odb_path.write_bytes(b"odb")
    def_path = tmp_path / "unit.def"
    def_path.write_text("DESIGN unit ;\nUNITS DISTANCE MICRONS 1000 ;\nDIEAREA "
                        + " ".join(f"( {x} {y} )" for x,y in die_points) + " ;\n")
    state = State({DesignFormat.GDS: state[DesignFormat.GDS], DesignFormat.ODB: NativePath(str(odb_path)),
                   DesignFormat.DEF: NativePath(str(def_path))},
                  metrics={density.MAGIC_METRIC: 2})
    helpers = Path(step.config["PDK_ROOT"]) / "sky130A/libs.tech/magic"
    (helpers / "check_density.py").write_text(
        "import pathlib, sys\n"
        "print('Running density checks on file', sys.argv[1])\n"
        "data = pathlib.Path(sys.argv[1]).read_bytes()\n"
        f"print({metal_report({('MET2', (1, 0))})!r} if data == b'layoutpattern' else {metal_report(set())!r})\n")
    monkeypatch.setattr(density, "gds_layer_datatypes", lambda path: {(69, 99)})
    block = SimpleNamespace(getName=lambda: "unit")
    def keepouts(config, path, spacing, *, streamed_def):
        assert Path(str(streamed_def)) == def_path
        return [[0, 0, 1, 1]], True, block

    monkeypatch.setattr(density, "placed_keepout_boxes", keepouts)
    seen = {}

    def run_pya_script(command, log_to, env, **kwargs):
        seen.update(json.loads(Path(env["TOPUP_CONFIG"]).read_text()))
        assert Path(command[-1]).name == "klayout_metal_topup.py"
        Path(env["TOPUP_OUT"]).write_bytes(Path(env["TOPUP_GDS"]).read_bytes() + b"topup")
        Path(env["TOPUP_REPORT"]).write_text("{}\n")
        Path(log_to).write_text("top-up test double\n")
        return {"returncode": 0}

    step.run_pya_script = run_pya_script
    views, metrics = density.DensityTopUp.run(step, state)
    adopted = Path(str(views[DesignFormat.GDS]))
    assert adopted.read_bytes() == b"layoutpatterntopup"
    assert adopted.parent == Path(step.step_dir) / "topup"
    assert metrics == {density.MAGIC_METRIC: 0}
    assert seen["mfg_grid_um"] == 0.005
    (layer,) = seen["layers"]
    assert layer["name"] == "met2" and layer["tiles"] == [[1, 0]]
    assert layer["die_um"] == [0.1, 0.2, 81, 78]
    assert layer["die_polygon"] == {"points": [list(p) for p in die_points], "units_per_um": 1000}
    assert layer["extent_um"] == [5, 7, 905, 707]
    assert layer["keepout_boxes_um"] == [[0, 0, 1, 1]]
    assert "MET2 Density < 35%" in (Path(step.step_dir) / "density.log").read_text()
    assert (Path(step.step_dir) / "topup/density.log").is_file()

    without_def = State({DesignFormat.GDS: state[DesignFormat.GDS],
                         DesignFormat.ODB: state[DesignFormat.ODB]}, metrics=state.metrics)
    views, metrics = density.DensityTopUp.run(step, without_def)
    assert Path(str(views[DesignFormat.GDS])).read_bytes() == b"layoutpattern"
    assert metrics == {density.MAGIC_METRIC: 1}
    assert "needs the stream-out DEF" in step.warning

    check = density.check_magic_density

    def incomplete_recheck(step, source, report, environment, **kwargs):
        if source.parent.name == "topup":
            raise StepException("NOT_MEASURED: incomplete recheck")
        return check(step, source, report, environment, **kwargs)

    monkeypatch.setattr(density, "check_magic_density", incomplete_recheck)
    views, metrics = density.DensityTopUp.run(step, state)
    assert Path(str(views[DesignFormat.GDS])).read_bytes() == b"layoutpattern"
    assert metrics == {density.MAGIC_METRIC: 1}


    monkeypatch.setattr(density, "check_magic_density", check)
    block.getName = lambda: "another_project"
    views, metrics = density.DensityTopUp.run(step, state)
    assert Path(str(views[DesignFormat.GDS])).read_bytes() == b"layoutpattern"
    assert metrics == {density.MAGIC_METRIC: 1}
    assert "does not name the current design" in step.warning


@pytest.mark.parametrize("replacement", ["missing", "moved", "foreign", "matching"])
def test_topup_uses_the_streamed_pad_placement(tmp_path, monkeypatch, replacement):
    import _pad_ring

    odb_path = tmp_path / "unit.odb"
    odb_path.write_bytes(b"odb")
    def_path = tmp_path / "unit.def"
    active_box = ("pad", True, (10.0, 10.0, 11.0, 11.0))
    replacements = {
        "missing": {},
        "moved": {"pad0": ("pad", True, (11.0, 10.0, 12.0, 11.0))},
        "foreign": {"pad1": active_box},
        "matching": {"pad0": active_box},
    }
    routed = SimpleNamespace(getName=lambda: "unit", placements=replacements[replacement])
    streamed = SimpleNamespace(getName=lambda: "unit", placements={"pad0": active_box})
    database = SimpleNamespace(getChip=lambda: SimpleNamespace(getBlock=lambda: routed))
    monkeypatch.setitem(sys.modules, "odb", SimpleNamespace(
        read_db=lambda database, path: None,
        dbDatabase=SimpleNamespace(create=lambda: database),
    ))
    monkeypatch.setattr(density, "protected_placements", lambda config, block: block.placements)

    @contextmanager
    def read_def(path, *, tech_lefs, lefs):
        assert path == def_path
        yield streamed

    monkeypatch.setattr(_pad_ring, "def_block", read_def)
    config = {"TECH_LEFS": {"*": "tech.lef"}}
    if replacement == "matching":
        boxes, pads, _ = density.placed_keepout_boxes(config, odb_path, 0.25, streamed_def=def_path)
        assert pads and boxes == [[9.75, 9.75, 11.25, 11.25]]
    else:
        with pytest.raises(StepException, match="placements disagree"):
            density.placed_keepout_boxes(config, odb_path, 0.25, streamed_def=def_path)


@pytest.mark.parametrize("error", [StepError("top-up tool failed"), OSError("missing technology LEF")])
def test_optional_topup_error_preserves_the_measured_native_failure(driver, monkeypatch, error):
    step, state, write_report = driver
    state = State(state, metrics={density.MAGIC_METRIC: 1})
    write_report(native_density_report(1) + "Done!\n")

    def unavailable(*args, **kwargs):
        raise error

    monkeypatch.setattr(step, "top_up_metals", unavailable)
    views, metrics = density.DensityTopUp.run(step, state)
    assert Path(str(views[DesignFormat.GDS])).read_bytes() == b"layoutpattern"
    assert metrics == {density.MAGIC_METRIC: 1}
    assert str(error) in step.warning


def test_magic_without_metal_rules_keeps_generator_result(driver, monkeypatch):
    step, state, report = driver
    report(native_density_report(2) + "Done!\n")
    views, metrics = density.DensityTopUp.run_magic(step, state)
    assert metrics == {density.MAGIC_METRIC: 2}
    assert Path(str(views[DesignFormat.GDS])).read_bytes() == b"layoutpattern"


def over_report(over, value="0.604"):
    """Native report whose MET2 windows in `over` read `value` above a 60% maximum."""
    layers = ("FOM", "POLY", "LI", "MET1", "MET2", "MET3", "MET4", "MET5")
    tiles = [(x, 0) for x in range(3)]
    rows = [f"XTILES: {len(tiles) + 9}", "YTILES: 10",
            f"Stepped area density results (total tiles = {len(tiles)}):",
            "Side adjustment = 1.000", "Top adjustment = 1.000"]
    for layer in layers:
        rows.append(f"{layer} Density:")
        for tile in tiles:
            high = layer == "MET2" and tile in over
            rows.append(f"Tile ({tile[0]}, {tile[1]}):   " + (value if high else "0.500"))
            if high:
                rows.append("***Error:  MET2 Density > 60%")
    rows.append("Whole-chip (global) density results:")
    rows.extend(f"{layer} Density: 0.500" for layer in layers)
    return "\n".join(rows) + "\nDone!\n"


def test_native_density_values_name_each_window_and_the_whole_chip():
    values = density._magic_density_values(over_report({(1, 0)}), "sky130A")
    assert values[("MET2", (1, 0))] == 0.604 and values[("MET2", (0, 0))] == 0.5
    assert values[("MET5", None)] == 0.5
    # An incomplete report is refused as it is for its findings.
    with pytest.raises(ValueError):
        density._magic_density_values(over_report({(1, 0)}).replace("Tile (2, 0):   0.500\n", "", 1),
                                      "sky130A")


def test_metal_trim_layers_take_only_metal_windows_above_the_printed_maximum():
    text = over_report({(1, 0), (2, 0)})
    findings = density._magic_density_findings(text, "sky130A") + [("MET1", "<", 35, (0, 0)),
                                                                   ("FOM", ">", 70, (1, 0))]
    values = density._magic_density_values(text, "sky130A")
    (layer,) = density.metal_trim_layers(findings, values, SKY130_LIKE_MAP, SKY130_LIKE_TLEF,
                                         {(69, 99), (68, 99)})
    assert layer["name"] == "met2" and layer["layer"] == [69, 20] and layer["fill_datatype"] == 99
    assert layer["window_um"] == [700.0, 700.0] and layer["step_um"] == 70.0
    assert layer["windows"] == [{"tile": [1, 0], "density": 0.604, "max_pct": 60},
                                {"tile": [2, 0], "density": 0.604, "max_pct": 60}]
    # SHORT: a finding without its measured value is not trimmed.
    assert density.metal_trim_layers(findings, {}, SKY130_LIKE_MAP, SKY130_LIKE_TLEF, {(69, 99)}) == []
    # ZERO: no fill datatype on the layer, nothing to give back.
    assert density.metal_trim_layers(findings, values, SKY130_LIKE_MAP, SKY130_LIKE_TLEF, set()) == []


def trim_driver(driver, tmp_path, monkeypatch, *, trimmed_report, script=None):
    step, state, _ = driver
    tlef, layer_map = tmp_path / "tech.tlef", tmp_path / "layers.map"
    tlef.write_text(SKY130_LIKE_TLEF)
    layer_map.write_text(SKY130_LIKE_MAP)
    step.config = {**step.config, "TECH_LEFS": {"nom_*": str(tlef)}, "KLAYOUT_DEF_LAYER_MAP": str(layer_map)}
    helpers = Path(step.config["PDK_ROOT"]) / "sky130A/libs.tech/magic"
    (helpers / "check_density.py").write_text(
        "import pathlib, sys\n"
        "print('Running density checks on file', sys.argv[1])\n"
        "data = pathlib.Path(sys.argv[1]).read_bytes()\n"
        f"print({over_report({(1, 0), (2, 0)})!r} if data == b'layoutpattern' else {trimmed_report!r})\n")
    monkeypatch.setattr(density, "gds_layer_datatypes", lambda path: {(69, 99)})
    monkeypatch.setattr(density, "sky130_density_extent", lambda *args, **kwargs: [5, 7, 905, 707])
    seen = {}

    def run_pya_script(command, log_to, env, **kwargs):
        assert Path(command[-1]).name == "klayout_fill_trim.py"
        seen.update(json.loads(Path(env["TRIM_CONFIG"]).read_text()))
        seen["cell"] = env["TRIM_CELL"]
        if script:
            script(env)
        else:
            Path(env["TRIM_OUT"]).write_bytes(Path(env["TRIM_GDS"]).read_bytes() + b"trim")
            Path(env["TRIM_REPORT"]).write_text('{"layers": []}\n')
        Path(log_to).write_text("trim test double\n")
        return {"returncode": 0}

    step.run_pya_script = run_pya_script
    state = State({DesignFormat.GDS: state[DesignFormat.GDS]}, metrics={density.MAGIC_METRIC: 0})
    return step, state, seen


def test_fill_pushed_over_the_maximum_is_trimmed_and_rechecked_natively(driver, tmp_path, monkeypatch):
    step, state, seen = trim_driver(driver, tmp_path, monkeypatch, trimmed_report=over_report(set()))
    views, metrics = density.DensityTopUp.run_magic(step, state)
    adopted = Path(str(views[DesignFormat.GDS]))
    assert adopted.read_bytes() == b"layoutpatterntrim"
    assert adopted.parent == Path(step.step_dir) / "trim1"
    assert metrics == {density.MAGIC_METRIC: 0}
    (layer,) = seen["layers"]
    assert layer["name"] == "met2" and [w["tile"] for w in layer["windows"]] == [[1, 0], [2, 0]]
    assert all(w["max_pct"] == 60 and w["density"] == 0.604 for w in layer["windows"])
    assert seen["cell"] == "unit"
    assert seen["extent_um"] == [5, 7, 905, 707]
    # The generator's own measured findings stay on record beside the trim.
    assert "MET2 Density > 60%" in (Path(step.step_dir) / "density.log").read_text()
    assert (Path(step.step_dir) / "trim1/density.log").is_file()


def test_trim_that_does_not_lower_the_native_count_is_not_adopted(driver, tmp_path, monkeypatch):
    step, state, _ = trim_driver(driver, tmp_path, monkeypatch,
                                 trimmed_report=over_report({(1, 0), (2, 0)}, value="0.601"))
    views, metrics = density.DensityTopUp.run_magic(step, state)
    assert Path(str(views[DesignFormat.GDS])).read_bytes() == b"layoutpattern"
    assert metrics == {density.MAGIC_METRIC: 2}


@pytest.mark.parametrize("case", ["missing", "refused", "stale", "damaged"])
def test_unmeasured_trim_keeps_the_measured_failure(driver, tmp_path, monkeypatch, case):
    def script(env):
        if case == "refused":
            Path(env["TRIM_REPORT"]).write_text('{"refused": "fill cell is also used by a circuit cell"}\n')
        elif case == "stale":
            # The tool wrote its report but no layout; an earlier output cannot stand in.
            Path(env["TRIM_REPORT"]).write_text('{"layers": []}\n')
        elif case == "damaged":
            Path(env["TRIM_OUT"]).write_bytes(b"layoutpatterntrim")
            Path(env["TRIM_REPORT"]).write_text('{"layers": []}\n')

    step, state, _ = trim_driver(driver, tmp_path, monkeypatch,
                                 trimmed_report=over_report(set()).replace("Done!\n", ""), script=script)
    stale = Path(step.step_dir) / "trim1" / "unit.gds"
    stale.parent.mkdir(parents=True)
    stale.write_bytes(b"earlier trimmed layout")
    views, metrics = density.DensityTopUp.run_magic(step, state)
    assert Path(str(views[DesignFormat.GDS])).read_bytes() == b"layoutpattern"
    assert metrics == {density.MAGIC_METRIC: 2}
    if case == "refused":
        assert "not trimmed" in step.warning
    if case == "damaged":
        assert "could not be trimmed and measured" in step.warning


def test_floor_findings_alone_never_start_a_trim(driver, tmp_path, monkeypatch):
    step, state, _ = trim_driver(driver, tmp_path, monkeypatch, trimmed_report=over_report(set()))
    helpers = Path(step.config["PDK_ROOT"]) / "sky130A/libs.tech/magic"
    (helpers / "check_density.py").write_text(
        "import sys\nprint('Running density checks on file', sys.argv[1])\n"
        f"print({metal_report({('MET1', (1, 0))})!r})\n")
    step.config = {**step.config, "KLAYOUT_DEF_LAYER_MAP": None}

    def never(*args, **kwargs):
        raise AssertionError("no trim without a window above a maximum")

    step.run_pya_script = never
    views, metrics = density.DensityTopUp.run_magic(step, state)
    assert metrics == {density.MAGIC_METRIC: 1}


@pytest.mark.parametrize("dense_errors, documented, adopted",
                         [(0, True, True), (1, True, False), (0, False, False)])
def test_short_default_fill_is_refilled_at_the_scripts_denser_pitch(
        tmp_path, monkeypatch, dense_errors, documented, adopted):
    """A PDK fill script's documented denser pitch is tried on the layout that
    was filled, and kept only when the density deck counts fewer errors."""
    script = tmp_path / "filler.py"
    script.write_text("# -rd act_gatpoly_dense=true: denser pitch\n" if documented else "# one pitch\n")
    folder = tmp_path / "klayout_filler"
    folder.mkdir()
    for path in (tmp_path / "bare.gds", folder / "unit.gds", tmp_path / "dense.gds"):
        path.write_bytes(b"layout")
    bare = State({DesignFormat.GDS: NativePath(str(tmp_path / "bare.gds"))}, metrics={})
    (folder / "state_in.json").write_text(bare.dumps())
    seen = []

    class Tool:
        def __init__(self, config, state):
            self.config, self.state = config, state

        def start(self, **_):
            seen.append((dict(self.config), str(self.state[DesignFormat.GDS])))
            if type(self) is Tool:
                return State(self.state, metrics={density.METRIC: dense_errors})
            return State({DesignFormat.GDS: NativePath(str(tmp_path / "dense.gds"))}, metrics={})

    monkeypatch.setattr(density, "Filler", type("Fill", (Tool,), {}))
    monkeypatch.setattr(density, "Density", Tool)
    step = SimpleNamespace(config=Config({"KLAYOUT_FILLER_SCRIPT": str(script),
                                          "KLAYOUT_FILLER_DEFINES": {"no_metal": "1"}}),
                           step_dir=str(tmp_path), toolbox=None)
    state = State({DesignFormat.GDS: NativePath(str(folder / "unit.gds"))}, metrics={density.METRIC: 1})
    views, metrics = density.DenserFill.run(step, state)
    if documented:
        assert seen[0][0]["KLAYOUT_FILLER_DEFINES"] == {"no_metal": "1", "act_gatpoly_dense": "true"}
        assert [path for _, path in seen] == [str(tmp_path / "bare.gds"), str(tmp_path / "dense.gds")]
    else:
        assert not seen
    assert metrics == ({density.METRIC: 0} if adopted else {})
    assert bool(views) is adopted
