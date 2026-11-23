"""Every characterized library corner inside the declared operating range is timed, or NOT_MEASURED."""
from __future__ import annotations

import sys
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import flow_engine  # noqa: E402
import timing_corner_coverage as coverage  # noqa: E402

# The GF180 5 V standard-cell and IO corners shipped with the PDK (name, volts, degrees C).
CELLS = [("ff_125C_5v50", 5.5, 125), ("ff_n40C_5v50", 5.5, -40), ("ss_125C_4v50", 4.5, 125),
         ("ss_n40C_4v50", 4.5, -40), ("tt_025C_5v00", 5.0, 25), ("tt_025C_3v30", 3.3, 25)]
PADS = [("ff_125C_5v50", 5.5, 125), ("ff_n40C_5v50", 5.5, -40), ("ss_125C_4v50", 4.5, 125),
        ("tt_025C_5v00", 5.0, 25)]
TODAY = ["tt_025C_5v00", "ss_125C_4v50", "ff_n40C_5v50"]


def _liberty(path, volts, celsius, cell="inv"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'library ("{path.stem}") {{\n  voltage_unit : "1V";\n  nom_voltage : {volts:.6f};\n'
                    f'  nom_temperature : {celsius:.6f};\n  cell ("{cell}") {{\n  nom_voltage : 9.0;\n  }}\n}}\n')


def _pdk(tmp_path, timed=TODAY):
    cells, pads = tmp_path / "pdk/sc/lib", tmp_path / "pdk/io/lib"
    for name, volts, celsius in CELLS:
        _liberty(cells / f"sc__{name}.lib", volts, celsius)
    for name, volts, celsius in PADS:
        _liberty(pads / f"io__{name}.lib", volts, celsius, cell="pad")
    # Another cell family in the IO directory, characterized where the configured one is not.
    _liberty(pads / "io_clamp__ss_n40C_4v50.lib", 4.5, -40, cell="clamp")
    _liberty(tmp_path / "pdk/other/lib/other__ss_n40C_4v50.lib", 4.5, -40)
    return {"CELL_LIBS": {f"*_{name}": [str(cells / f"sc__{name}.lib")] for name in timed},
            "PAD_LIBS": {f"*_{name}": [str(pads / f"io__{name}.lib")] for name in timed
                         if (pads / f"io__{name}.lib").is_file()},
            "STA_CORNERS": [f"{rc}_{name}" for rc in ("nom", "min", "max") for name in timed]}


def _project(tmp_path, text):
    docs = tmp_path / "project/input/docs"
    docs.mkdir(parents=True)
    (docs / "signoff.md").write_text(text)
    return tmp_path / "project"


FULL = ("# Chip\n\n- Operating supply voltage range: minimum 4.50 V, typical 5.00 V and maximum 5.50 V.\n\n"
        "- Operating junction temperature range: -40 °C to 125 °C.\n")


def _observed(checks, config):
    return {check["metric"]: check for check in checks if check.get("applicable") is False}


def test_stock_corner_list_on_a_pad_ring_design(tmp_path):
    config = _pdk(tmp_path)
    checks = coverage.characterized_corner_checks(_project(tmp_path, FULL), config=config, metrics={})
    required = [check for check in checks if check.get("applicable") is not False]
    assert sorted(check["metric"] for check in required) == [
        "characterized_corner_timed:io__ff_125C_5v50",
        "characterized_corner_timed:sc__ff_125C_5v50"]
    observed = flow_engine.measure(required, {}, config, {"ic": True})
    assert {item["status"] for item in observed} == {"NOT_MEASURED"}
    assert all("inside the declared operating range" in item["missing"] for item in observed)
    # The IO library has no Liberty at ss_n40C_4v50: a named observation, not a NOT_MEASURED check.
    note = _observed(checks, config)["corner_not_timeable:sc__ss_n40C_4v50"]
    assert note["reason"].startswith("not timeable: io has no Liberty at 4.5 V, -40 C")
    assert not any("3v30" in check["metric"] or "other__" in check["metric"] or "clamp" in check["metric"]
                   for check in checks)


def test_a_hard_macro_without_pad_cells_requires_the_slow_cold_corner(tmp_path):
    config = _pdk(tmp_path)
    core = next(label for label in coverage.characterized(config) if label.startswith("sc__"))
    checks = coverage.characterized_corner_checks(_project(tmp_path, FULL), config=config,
                                                  metrics={coverage.INSTANTIATED: [core]})
    assert sorted(check["metric"] for check in checks) == [
        "characterized_corner_timed:sc__ff_125C_5v50",
        "characterized_corner_timed:sc__ss_n40C_4v50"]


def test_native_steps_time_only_corners_every_instantiated_library_has(tmp_path):
    config = _pdk(tmp_path, timed=TODAY + ["ss_n40C_4v50", "ff_125C_5v50"])
    chip, core = tmp_path / "chip.v", tmp_path / "core.v"
    chip.write_text("module top (a);\n  inv u1 (.A(a));\n  pad \\p0 (.PAD(a));\nendmodule\n")
    core.write_text("module top (a);\n  inv u1 (.A(a));\nendmodule\n")
    assert coverage.timeable_corners(config, chip) == [
        corner for corner in config["STA_CORNERS"] if not corner.endswith("ss_n40C_4v50")]
    assert coverage.timeable_corners(config, core) == config["STA_CORNERS"]
    assert coverage.timeable_corners(config, None) == config["STA_CORNERS"]
    report = coverage.corner_report(tmp_path, config)
    assert coverage.INSTANTIATED not in report["metrics"]
    (tmp_path / "state_in.json").write_text('{"nl": "%s"}' % chip)
    assert len(coverage.corner_report(tmp_path, config)["metrics"][coverage.INSTANTIATED]) == 2


def test_every_in_range_corner_timed_is_clean(tmp_path):
    config = _pdk(tmp_path, timed=TODAY + ["ss_n40C_4v50", "ff_125C_5v50"])
    project = _project(tmp_path, FULL)
    assert coverage.characterized_corner_checks(project, config=config, metrics={}) == []
    report = coverage.coverage(project, config)
    rows = {row["corner"]: row for rows in report["libraries"].values() for row in rows}
    assert rows["sc__tt_025C_3v30"]["in_declared_range"] is False
    assert rows["sc__ss_n40C_4v50"]["timed"] is True


def test_native_reported_corners_win_over_the_configured_list(tmp_path):
    config = _pdk(tmp_path, timed=TODAY + ["ss_n40C_4v50", "ff_125C_5v50"])
    metrics = {f"timing__setup__ws__corner:nom_{name}": 1.0 for name in TODAY}
    checks = coverage.characterized_corner_checks(_project(tmp_path, FULL), config=config, metrics=metrics)
    assert len(checks) == 3


def test_a_narrower_declared_range_selects_only_its_corners(tmp_path):
    config = _pdk(tmp_path)
    project = _project(tmp_path, "# Chip\n\nThe core operates from a 4.5 V to 5.5 V supply.\n\n"
                                 "Operating temperature range 0 to 85 °C.\n")
    # Only tt_025C_5v00 lies inside 0..85 C, and it is timed.
    assert coverage.characterized_corner_checks(project, config=config, metrics={}) == []
    report = coverage.coverage(project, config)
    assert report["declared"]["temperature"] == (0.0, 85.0)
    inside = sorted(row["corner"] for rows in report["libraries"].values() for row in rows
                    if row["in_declared_range"])
    assert inside == ["io__tt_025C_5v00", "sc__tt_025C_5v00"]


def test_no_declared_range_requires_nothing_here(tmp_path):
    project = _project(tmp_path, "# Adder\n\nA two-input adder.\n")
    assert coverage.characterized_corner_checks(project, config=_pdk(tmp_path), metrics={}) == []


def test_liberty_header_voltage_unit_is_applied(tmp_path):
    path = tmp_path / "x.lib"
    path.write_text('library (x) {\n voltage_unit : "1mV";\n nom_voltage : 1800;\n nom_temperature : 25;\n}\n')
    assert coverage.liberty_pvt(path) == (1.8, 25.0)


def test_rows_wire_the_reader_into_the_plan_and_the_final_timing_row():
    import json
    rows = {row["name"]: row for row in json.loads(flow_engine.TABLE.read_text())["steps"]}
    plan = rows["mode_corner_and_constraint_plan"]["tool"]
    final = next(profile["tool"] for profile in rows["final_electrical_analysis"]["tool"]["profiles"]
                 if profile["when"] == "otherwise")
    for tool in (plan, final):
        assert "timing_corner_coverage.characterized_corner_checks" in tool["check_readers"]


def test_ir_and_em_take_every_corner_but_the_slow_cold_one(tmp_path):
    today = _pdk(tmp_path)
    # Today's list has no corner at both the lowest voltage and the lowest temperature: unchanged.
    assert coverage.supply_analysis_corners(today) == today["STA_CORNERS"]
    full = _pdk(tmp_path, timed=TODAY + ["ss_n40C_4v50", "ff_125C_5v50"])
    kept = coverage.supply_analysis_corners(full)
    assert kept == [corner for corner in full["STA_CORNERS"] if not corner.endswith("ss_n40C_4v50")]
    assert "nom_ff_125C_5v50" in kept


def test_a_corner_where_opensta_black_boxed_pad_cells_is_not_timed(tmp_path):
    config = _pdk(tmp_path, timed=TODAY + ["ss_n40C_4v50", "ff_125C_5v50"])
    sta = tmp_path / "openroad_stapostpnr"
    for corner in config["STA_CORNERS"]:
        (sta / corner).mkdir(parents=True)
        text = "Clock core_clock_0\n"
        if corner.endswith("ss_n40C_4v50"):
            text += ("Warning 198: /work/x.nl.v line 12078, module io_in_c not found. Creating black box for u_pad_0.\n"
                     "Warning 198: /work/x.nl.v line 7478, module io_cor not found. Creating black box for c0.\n"
                     "Warning: There are 64 unclocked register/latch pins.\n")
        (sta / corner / "sta.log").write_text(text)
    report = coverage.corner_report(sta, config)
    assert report["metrics"].pop(coverage.PLANNED) == config["STA_CORNERS"]
    assert report["metrics"] == {coverage.BLACK_BOX + f"{rc}_ss_n40C_4v50": ["io_cor", "io_in_c"]
                                 for rc in ("nom", "min", "max")}
    metrics = {f"timing__setup__ws__corner:{corner}": 1.0 for corner in config["STA_CORNERS"]}
    metrics.update(report["metrics"])
    checks = coverage.characterized_corner_checks(_project(tmp_path, FULL), config=config, metrics=metrics)
    names = sorted(check["metric"] for check in checks)
    assert names == ["corner_not_timeable:sc__ss_n40C_4v50",
                     "timing_without_black_boxes:max_ss_n40C_4v50",
                     "timing_without_black_boxes:min_ss_n40C_4v50",
                     "timing_without_black_boxes:nom_ss_n40C_4v50"]
    box = next(check for check in checks if check["metric"].endswith("nom_ss_n40C_4v50"))
    assert box["libraries_without_corner"] == ["io"]
    guards = [check for check in checks if check.get("applicable") is not False]
    assert {item["status"] for item in flow_engine.measure(guards, metrics, config, {"ic": True})} == {"NOT_MEASURED"}


def test_black_boxed_io_ring_fillers_do_not_untime_a_corner(tmp_path):
    config = {**_pdk(tmp_path), "PAD_FILLERS": ["io_fill5", "io_fill1"]}
    sta = tmp_path / "openroad_stapostpnr"
    for corner in config["STA_CORNERS"]:
        (sta / corner).mkdir(parents=True)
        (sta / corner / "sta.log").write_text(
            "Warning 198: /work/x.nl.v line 1935, module io_fill5 not found. Creating black box for IO_FILL_0.\n"
            "Warning 198: /work/x.nl.v line 1941, module io_fill1 not found. Creating black box for IO_FILL_1.\n")
    (sta / config["STA_CORNERS"][0] / "sta.log").write_text(
        "Warning 198: /work/x.nl.v line 12, module io_in_c not found. Creating black box for u_pad_0.\n"
        "Warning 198: /work/x.nl.v line 13, module io_fill5 not found. Creating black box for IO_FILL_0.\n")
    metrics = coverage.corner_report(sta, config)["metrics"]
    first, *rest = config["STA_CORNERS"]
    assert metrics[coverage.BLACK_BOX + first] == ["io_in_c"]
    assert not any(coverage.BLACK_BOX + corner in metrics for corner in rest)
    assert metrics[coverage.FILLER_BLACK_BOX + rest[0]] == ["io_fill1", "io_fill5"]
    reported = {f"timing__setup__ws__corner:{corner}": 1.0 for corner in config["STA_CORNERS"]}
    assert coverage.timed_corners(config, {**reported, **metrics}) == rest


def test_only_supply_connected_core_fill_and_tap_warnings_are_inert(tmp_path, monkeypatch):
    import _pad_ring

    odb_path = tmp_path / "placed.odb"
    odb_path.touch()
    (tmp_path / "state_in.json").write_text(f'{{"odb": "{odb_path}"}}')
    inert = {"decap", "fill_1", "tap"}
    blocked = {"fill_logic", "missing_model", "unclassified"}
    masters = {name: ["POWER", "GROUND"] for name in inert | {"unclassified"}}
    masters["fill_logic"] = ["POWER", "SIGNAL"]
    instances = []
    for name, uses in masters.items():
        master = SimpleNamespace(getName=lambda name=name: name,
                                 getMTerms=lambda uses=uses: [SimpleNamespace(
                                     getSigType=lambda use=use: use) for use in uses])
        instances.append(SimpleNamespace(getMaster=lambda master=master: master))

    @contextmanager
    def placed_db(_, *, odb_path):
        yield SimpleNamespace(getInsts=lambda: instances)

    monkeypatch.setattr(_pad_ring, "def_block", placed_db)
    for corner, cells in (("good", inert), ("missing", inert | blocked)):
        out = tmp_path / corner
        out.mkdir()
        (out / "sta.log").write_text("".join(
            f"Warning 198: netlist line 1, module {cell} not found. Creating black box for u.\n"
            for cell in sorted(cells)))
    config = {"STA_CORNERS": ["good", "missing"], "FILL_CELLS": ["fill_*"],
              "DECAP_CELLS": ["decap", "missing_model"], "WELLTAP_CELL": "tap"}
    metrics = coverage.corner_report(tmp_path, config)["metrics"]
    assert coverage.BLACK_BOX + "good" not in metrics
    assert metrics[coverage.BLACK_BOX + "missing"] == sorted(blocked)
    assert coverage.timed_corners(config, metrics) == ["good"]
    odb_path.unlink()
    assert coverage.corner_report(tmp_path, config)["metrics"][coverage.BLACK_BOX + "good"] == sorted(inert)


def test_the_plan_step_reads_the_corners_its_native_step_was_given(tmp_path):
    config = _pdk(tmp_path, timed=TODAY + ["ss_n40C_4v50", "ff_125C_5v50"])
    chip = tmp_path / "chip.v"
    chip.write_text("module top (a);\n  inv u1 (.A(a));\n  pad p0 (.PAD(a));\nendmodule\n")
    given = {**config, "STA_CORNERS": coverage.timeable_corners(config, chip)}
    (tmp_path / "state_in.json").write_text('{"nl": "%s"}' % chip)
    metrics = coverage.corner_report(tmp_path, given)["metrics"]
    checks = coverage.characterized_corner_checks(_project(tmp_path, FULL), config=config, metrics=metrics)
    assert [check["metric"] for check in checks] == ["corner_not_timeable:sc__ss_n40C_4v50"]


def test_before_synthesis_the_rtl_json_header_names_the_instantiated_cells(tmp_path):
    config = _pdk(tmp_path, timed=TODAY + ["ss_n40C_4v50", "ff_125C_5v50"])
    header = tmp_path / "chip.h.json"
    header.write_text('{"modules": {"chip": {"cells": {"u0": {"type": "pad"}, "u1": {"type": "$add"}}}}}')
    assert coverage.timeable_corners(config, None, header) == [
        corner for corner in config["STA_CORNERS"] if not corner.endswith("ss_n40C_4v50")]
    (tmp_path / "state_in.json").write_text('{"json_h": "%s"}' % header)
    # The standard-cell library always counts; the IO library because the RTL instantiates a pad.
    assert len(coverage.corner_report(tmp_path, config)["metrics"][coverage.INSTANTIATED]) == 2


def test_a_mapped_but_unlisted_corner_is_opted_in_where_every_library_has_it(tmp_path):
    # The PDK maps ss_n40C_4v50 for the standard cells but lists only the other four corners.
    config = _pdk(tmp_path, timed=TODAY + ["ss_n40C_4v50", "ff_125C_5v50"])
    config["STA_CORNERS"] = [c for c in config["STA_CORNERS"] if not c.endswith("ss_n40C_4v50")]
    assert coverage.mapped_corners(config)[-3:] == [f"{rc}_ss_n40C_4v50" for rc in ("nom", "min", "max")]
    chip, core = tmp_path / "chip.v", tmp_path / "core.v"
    chip.write_text("module top (a);\n  inv u1 (.A(a));\n  pad p0 (.PAD(a));\nendmodule\n")
    core.write_text("module top (a);\n  inv u1 (.A(a));\nendmodule\n")
    # A hard macro opts in; a pad-ring chip cannot (its IO library has no Liberty there).
    assert coverage.timeable_corners(config, core) == coverage.mapped_corners(config)
    assert coverage.timeable_corners(config, chip) == config["STA_CORNERS"]
    assert coverage.timeable_corners(config, None) == config["STA_CORNERS"]


def test_only_the_voltage_extremes_of_the_range_are_signoff_corners(tmp_path):
    # SKY130-like: 1.60 to 1.95 V, -40 to 100 C; intermediate voltages are characterized too.
    cells = tmp_path / "pdk/hd/lib"
    points = {"tt_025C_1v80": (1.8, 25), "ss_100C_1v60": (1.6, 100), "ff_n40C_1v95": (1.95, -40),
              "ss_n40C_1v60": (1.6, -40), "ff_100C_1v95": (1.95, 100), "ff_n40C_1v65": (1.65, -40),
              "ff_100C_1v65": (1.65, 100), "ff_n40C_1v76": (1.76, -40), "tt_100C_1v80": (1.8, 100)}
    for name, (volts, celsius) in points.items():
        _liberty(cells / f"hd__{name}.lib", volts, celsius)
    timed = ["tt_025C_1v80", "ss_100C_1v60", "ff_n40C_1v95"]
    config = {"CELL_LIBS": {f"*_{name}": [str(cells / f"hd__{name}.lib")] for name in timed},
              "STA_CORNERS": [f"nom_{name}" for name in timed]}
    project = _project(tmp_path, "# Chip\n\nThe core operates from a 1.60 V to 1.95 V supply.\n\n"
                                 "Operating temperature range -40 to 100 °C.\n")
    checks = coverage.characterized_corner_checks(project, config=config, metrics={})
    assert sorted(check["metric"] for check in checks) == [
        "characterized_corner_timed:hd__ff_100C_1v95", "characterized_corner_timed:hd__ss_n40C_1v60"]


def test_a_library_whose_headers_do_not_name_their_corner_does_not_select_corners(tmp_path):
    config = _pdk(tmp_path)
    clamps = tmp_path / "pdk/io/lib"
    for name in ("clamp_tt_025C_5v00", "clamp_ss_125C_4v50", "clamp_ff_n40C_5v50"):
        _liberty(clamps / f"{name}.lib", 5.0, 125, cell="esd")   # every header says 5.0 V, 125 C
    config["PAD_LIBS"] = {key: [*paths, str(clamps / ("clamp_" + key[2:] + ".lib"))]
                          for key, paths in config["PAD_LIBS"].items()}
    checks = coverage.characterized_corner_checks(_project(tmp_path, FULL), config=config, metrics={})
    names = sorted(check["metric"] for check in checks)
    assert names == ["characterized_corner_timed:io__ff_125C_5v50",
                     "characterized_corner_timed:sc__ff_125C_5v50",
                     "corner_not_timeable:sc__ss_n40C_4v50",
                     "liberty_corner_unstated:clamp_ff_n40C_5v50.lib"]


def test_rc_rules_the_configuration_defines_must_be_timed(tmp_path):
    rules = tmp_path / "rcx"
    rules.mkdir()
    for rc in ("nom", "min", "max"):
        (rules / f"tech.{rc}.rules").write_text("")
    config = {"RCX_RULESETS": {f"{rc}_*": str(rules / f"tech.{rc}.rules") for rc in ("nom", "min", "max")},
              "STA_CORNERS": ["nom_typ", "nom_slow", "max_slow"]}
    checks = coverage.rc_corner_checks(config)
    assert [check["metric"] for check in checks] == ["rc_corner_timed:min"]
    assert flow_engine.measure(checks, {}, config, {"ic": True})[0]["status"] == "NOT_MEASURED"
    config["STA_CORNERS"].append("min_slow")
    assert coverage.rc_corner_checks(config) == []


def test_rule_files_the_configuration_leaves_unset_are_an_observation(tmp_path):
    rules = tmp_path / "openrcx"
    rules.mkdir()
    for name in ("vendor_patterns.rules", "tech.nom.magic.rules", "tech.min.magic.rules", "tech.max.magic.rules"):
        (rules / name).write_text("")
    config = {"RCX_RULESETS": {"nom_*": str(rules / "vendor_patterns.rules")},
              "STA_CORNERS": ["nom_fast", "nom_slow", "nom_typ"]}
    checks = coverage.rc_corner_checks(config)
    assert [check["metric"] for check in checks] == ["rc_corner_rules_not_configured:max,min"]
    assert checks[0]["applicable"] is False
    assert "timing covers the nom RC corner(s) only" in checks[0]["reason"]


def test_the_extremes_are_taken_inside_a_declared_range_narrower_than_the_library(tmp_path):
    # The library spans 1.40-2.00 V; the design declares 1.60-1.80 V. Its slowest (1.40 V) and
    # fastest (2.00 V) corners are outside: the extremes are 1.60 V and 1.80 V.
    cells = tmp_path / "pdk/lib/lib"
    points = {"a": (1.4, -40), "b": (1.6, -40), "c": (1.6, 100), "d": (1.7, 25), "e": (1.8, -40),
              "f": (1.8, 100), "g": (2.0, 100)}
    for name, (volts, celsius) in points.items():
        _liberty(cells / f"lib__{name}.lib", volts, celsius)
    config = {"CELL_LIBS": {"*_d": [str(cells / "lib__d.lib")]}, "STA_CORNERS": ["nom_d"]}
    project = _project(tmp_path, "# Chip\n\nThe core operates from a 1.60 V to 1.80 V supply.\n\n"
                                 "Operating temperature range -40 to 100 °C.\n")
    checks = coverage.characterized_corner_checks(project, config=config, metrics={})
    assert sorted(check["metric"] for check in checks) == [
        f"characterized_corner_timed:lib__{name}" for name in ("b", "c", "e", "f")]


@pytest.mark.parametrize("header", ["one_point", "no_point"])
def test_a_stub_library_mapped_for_every_corner_does_not_select_corners(tmp_path, header):
    config = _pdk(tmp_path)
    stub = tmp_path / "pdk/io/lib/stubs.lib"
    _liberty(stub, 1.8, 25, cell="stub")          # one file, mapped at every corner
    if header == "no_point":
        stub.write_text('library ("stubs") {\n  cell ("stub") {\n  }\n}\n')
    for paths in config["PAD_LIBS"].values():
        paths.append(str(stub))
    checks = coverage.characterized_corner_checks(_project(tmp_path, FULL), config=config, metrics={})
    names = sorted(check["metric"] for check in checks)
    assert names == ["characterized_corner_timed:io__ff_125C_5v50",
                     "characterized_corner_timed:sc__ff_125C_5v50",
                     "corner_not_timeable:sc__ss_n40C_4v50",
                     "liberty_corner_unstated:stubs.lib"]


def _io_liberty(path, core, io, celsius):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'library ("{path.stem}") {{\n  voltage_unit : "1V";\n  nom_voltage : {core};\n'
                    f'  nom_temperature : {celsius};\n  voltage_map (VCCD, {core});\n  voltage_map (VDDIO, {io});\n'
                    f'  voltage_map (VSSD, 0.0);\n  cell ("gpio") {{\n  }}\n}}\n')


def _two_supply_pdk(tmp_path, mapped_pads):
    cells, pads = tmp_path / "pdk/hd/lib", tmp_path / "pdk/io/lib"
    corners = {"tt_025C_1v80": (1.8, 25, 3.3), "ss_100C_1v60": (1.6, 100, 3.0), "ff_n40C_1v95": (1.95, -40, 5.5),
               "ss_n40C_1v60": (1.6, -40, None), "ff_100C_1v95": (1.95, 100, 5.5)}
    for name, (core, celsius, io) in corners.items():
        _liberty(cells / f"hd__{name}.lib", core, celsius)
        if io:
            _io_liberty(pads / f"io__{name}.lib", core, io, celsius)
    # At the slow-cold core corner the IO library ships only 1.65 V and 5.50 V IO supplies.
    _io_liberty(pads / "io__ss_n40C_1v60_1v65.lib", 1.6, 1.65, -40)
    _io_liberty(pads / "io__ss_n40C_1v60_5v50.lib", 1.6, 5.5, -40)
    listed = ["tt_025C_1v80", "ss_100C_1v60", "ff_n40C_1v95"]
    config = {"CELL_LIBS": {f"*_{name}": [str(cells / f"hd__{name}.lib")] for name in corners},
              "PAD_LIBS": {f"*_{name}": [str(pads / f"io__{name}.lib")] for name in mapped_pads},
              "STA_CORNERS": [f"nom_{name}" for name in listed]}
    project = _project(tmp_path, "# Chip\n\nThe core operates from a 1.60 V to 1.95 V supply.\n\n"
                                 "Operating temperature range -40 to 100 °C.\n")
    return project, config


def test_a_two_supply_library_shipped_at_an_unmapped_corner_is_required(tmp_path):
    # 1.95 V / 100 C ships the same 1.95 V / 5.5 V supply set the configuration maps at -40 C:
    # characterized, so the omitted corner is NOT_MEASURED, not "not timeable".
    project, config = _two_supply_pdk(tmp_path, ["tt_025C_1v80", "ss_100C_1v60", "ff_n40C_1v95"])
    checks = coverage.characterized_corner_checks(project, config=config, metrics={})
    required = sorted(check["metric"] for check in checks if check.get("applicable") is not False)
    assert required == ["characterized_corner_timed:hd__ff_100C_1v95", "characterized_corner_timed:io__ff_100C_1v95"]


def test_a_two_supply_library_without_the_reference_supplies_is_not_timeable(tmp_path):
    project, config = _two_supply_pdk(tmp_path, ["tt_025C_1v80", "ss_100C_1v60", "ff_n40C_1v95"])
    checks = coverage.characterized_corner_checks(project, config=config, metrics={})
    note = next(check for check in checks if check["metric"] == "corner_not_timeable:hd__ss_n40C_1v60")
    assert note["libraries_without_corner"] == ["io"]
    assert note["reason"].endswith("io ships it only with supplies 1.6 V/1.65 V, 1.6 V/5.5 V, "
                                   "not the configured 1.6 V/3 V")


def test_a_two_supply_library_without_a_mapped_reference_is_not_timeable(tmp_path):
    # Nothing of the IO library is mapped at 1.95 V core: no reference, so no inference.
    project, config = _two_supply_pdk(tmp_path, ["tt_025C_1v80", "ss_100C_1v60"])
    config["STA_CORNERS"] = ["nom_tt_025C_1v80", "nom_ss_100C_1v60"]
    checks = coverage.characterized_corner_checks(project, config=config, metrics={})
    note = next(check for check in checks if check["metric"] == "corner_not_timeable:hd__ff_100C_1v95")
    assert "io: no mapped reference for this core voltage" in note["reason"]
    # A single-supply library keeps the header reading (GF180 behaviour).
    assert coverage.liberty_supplies(tmp_path / "pdk/hd/lib/hd__tt_025C_1v80.lib") == ()
