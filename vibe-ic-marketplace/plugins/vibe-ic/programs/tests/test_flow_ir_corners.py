import json
from decimal import Decimal
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

pytest.importorskip("librelane")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import flow_ir_corners as ir


def test_step_table_runs_static_and_transient_ir_at_every_corner_on_every_route():
    root = Path(__file__).resolve().parents[2]
    table = json.loads((root / "flow/steps.json").read_text())
    row = next(row for row in table["steps"] if row["name"] == "candidate_ir_drop")
    profiles = {entry["when"]: entry["tool"] for entry in row["tool"]["profiles"]}
    assert "ic" not in profiles
    assert profiles["otherwise"]["steps"] == ["VibeIC.IRDropCorners", "VibeIC.TransientIRCorners"]
    assert profiles["otherwise"]["adapter"] == "ir_drop"
    assert profiles["otherwise"]["imports"] == ["flow_ir_corners"]
    check = next(check for check in row["checks"] if check["metric"] == "ir__drop__worst__pct")
    assert (check["operator"], check["limit"]) == ("<=", 5.0)


class Config(dict):
    def copy(self, **overrides):
        return Config(self, **overrides)


class Toolbox:
    def filter_views(self, config, libraries):
        return [libraries[config["DEFAULT_CORNER"]]]

    def get_lib_voltage(self, library):
        return {"slow.lib": Decimal("4.5"), "typical.lib": Decimal("5"),
                "fast.lib": Decimal("5.5")}[library]


@pytest.fixture
def setup(tmp_path, monkeypatch):
    calls = []

    class Native:
        def __init__(self, config, state):
            self.config, self.state = config, state

        def run(self, state, **kwargs):
            corner = self.config["DEFAULT_CORNER"]
            drop = {"max_ss": Decimal("0.225"), "max_tt": Decimal("0.24"),
                    "max_ff": Decimal("0.25"), "min_ss": Decimal("0.09"), "nom_tt": Decimal("0.1")}[corner]
            return {}, {"ir__drop__worst": drop, "ir__analysed_net__count": 2,
                        "vibeic__ir_dynamic__drop__worst": 2 * drop,
                        "vibeic__ir_dynamic__scaled_static_bound": 1}

        def start(self, toolbox, step_dir, **kwargs):
            calls.append((self.config, self.state, toolbox, step_dir, Path.cwd(), kwargs))
            self.run(self.state, **kwargs)

    # `calls` is a list of this process: a corner solved in a forked worker cannot add to it.
    monkeypatch.setattr("flow_native_adapters.container_cpus", lambda thread_budget=True: 1)
    monkeypatch.setattr(ir.IRDropCorners, "report_class", Native)
    step = object.__new__(ir.IRDropCorners)
    step.config = Config(STA_CORNERS=["min_ss", "max_ss", "max_tt", "max_ff", "nom_tt"],
                         DEFAULT_CORNER="nom_tt", LIB={"max_ss": "slow.lib", "max_tt": "typical.lib",
                                                       "max_ff": "fast.lib", "min_ss": "slow.lib",
                                                       "nom_tt": "typical.lib"})
    step.toolbox, step.step_dir = Toolbox(), str(tmp_path)
    return step, calls, Native


def test_runs_native_corners_on_same_state_and_uses_corner_voltages(setup, tmp_path):
    step, calls, _ = setup
    state = object()
    original_directory = Path.cwd()
    views, metrics = step.run(state)
    assert views == {}
    assert [call[0]["DEFAULT_CORNER"] for call in calls] == ["min_ss", "max_ss", "max_tt", "max_ff", "nom_tt"]
    assert all(call[1] is state and call[2] is step.toolbox for call in calls)
    assert all(Path(call[3]).is_absolute() and Path(call[3]) == call[4] for call in calls)
    assert Path.cwd() == original_directory
    assert step.config["DEFAULT_CORNER"] == "nom_tt"
    assert metrics["ir__drop__worst"] == Decimal("0.25")
    assert metrics["ir__drop__worst__pct"] == pytest.approx(5)
    assert metrics["ir__drop__worst__pct__corner:max_tt"] == pytest.approx(4.8)
    assert metrics["ir__drop__worst__pct__corner:max_ff"] == pytest.approx(100 * .25 / 5.5)
    assert metrics["ir__analysed_net__count__corner:max_ss"] == 2
    summary = json.loads((tmp_path / "ir_corners.json").read_text())
    assert list(summary) == ["min_ss", "max_ss", "max_tt", "max_ff", "nom_tt"]
    assert summary["max_ss"]["report"] == str(tmp_path / "max_ss/irdrop.rpt")
    assert metrics["ir__drop__worst__pct__corner:min_ss"] == pytest.approx(2)


def test_transient_ir_runs_at_every_corner_and_reports_the_worst_percentage(setup, monkeypatch):
    _, calls, native = setup
    monkeypatch.setattr(ir.TransientIRCorners, "report_class", native)
    step = object.__new__(ir.TransientIRCorners)
    step.config = Config(STA_CORNERS=["min_ss", "max_ff"], DEFAULT_CORNER="max_ff",
                         LIB={"max_ff": "fast.lib", "min_ss": "slow.lib"})
    step.toolbox, step.step_dir = Toolbox(), setup[0].step_dir
    _, metrics = step.run(object())
    assert [call[0]["DEFAULT_CORNER"] for call in calls] == ["min_ss", "max_ff"]
    assert metrics["vibeic__ir_dynamic__drop__worst__pct"] == pytest.approx(100 * .5 / 5.5)
    assert metrics["vibeic__ir_dynamic__scaled_static_bound"] == 1
    assert metrics["vibeic__ir_dynamic__drop__worst__corner:min_ss"] == Decimal("0.18")


@pytest.mark.parametrize("headroom, together", [(1 << 50, 3), (1, 1), (None, 1)])
def test_transient_corners_run_side_by_side_as_memory_allows(setup, monkeypatch, headroom, together):
    import multiprocessing
    import time
    import flow_atpg
    import flow_native_adapters

    _, _, native = setup
    fork = multiprocessing.get_context("fork")
    running, most = fork.Value("i", 0), fork.Value("i", 0)

    class Counted(native):
        def start(self, toolbox, step_dir, **kwargs):
            assert Path.cwd() == Path(step_dir)
            if self.config["DEFAULT_CORNER"] == "nom_tt" and self.config.get("BROKEN"):
                raise ir.StepException("NOT_MEASURED: no capacitance")
            with running.get_lock():
                running.value += 1
                most.value = max(most.value, running.value)
            deadline = time.monotonic() + 10
            while (self.config["DEFAULT_CORNER"] != "min_ss" and most.value < together
                   and time.monotonic() < deadline):
                time.sleep(0.01)
            super().start(toolbox, step_dir, **kwargs)
            with running.get_lock():
                running.value -= 1

    monkeypatch.setattr(ir.TransientIRCorners, "report_class", Counted)
    monkeypatch.setattr(flow_atpg, "_capture_memory_headroom", lambda: headroom)
    monkeypatch.setattr(flow_native_adapters, "container_cpus", lambda thread_budget=True: 3)
    step = object.__new__(ir.TransientIRCorners)
    step.config, step.toolbox, step.step_dir = setup[0].config, Toolbox(), setup[0].step_dir
    parallel = step.run(object())
    assert most.value == together
    monkeypatch.setattr(flow_native_adapters, "container_cpus", lambda thread_budget=True: 1)
    serial = step.run(object())
    assert parallel == serial and list(parallel[1]) == list(serial[1])
    monkeypatch.setattr(flow_native_adapters, "container_cpus", lambda thread_budget=True: 3)
    step.config = step.config.copy(BROKEN=True)
    with pytest.raises(ir.StepException, match="NOT_MEASURED: no capacitance"):
        step.run(object())


def test_configured_single_corner_is_sufficient(setup):
    step, calls, _ = setup
    step.config["STA_CORNERS"] = ["max_tt"]
    assert step.run(object())[1]["ir__drop__worst__pct"] == pytest.approx(4.8)
    assert len(calls) == 1


def test_no_declared_corner_is_not_measured(setup):
    step, calls, _ = setup
    step.config["STA_CORNERS"] = []
    with pytest.raises(ir.StepException, match="NOT_MEASURED.*no corner"):
        step.run(object())
    assert not calls


@pytest.mark.parametrize("voltage", [None, Decimal("0"), Decimal("-1"), Decimal("NaN")])
def test_missing_supply_voltage_is_not_measured(setup, monkeypatch, voltage):
    step, calls, _ = setup
    monkeypatch.setattr(step.toolbox, "get_lib_voltage", lambda library: voltage)
    with pytest.raises(ir.StepException, match="NOT_MEASURED.*voltage.*min_ss"):
        step.run(object())
    assert not calls


def test_native_failure_propagates_and_restores_directory(setup, monkeypatch):
    step, _, native = setup
    original_directory = Path.cwd()

    def fail(self, state, **kwargs):
        raise ir.StepException("native tool failure")

    monkeypatch.setattr(native, "run", fail)
    with pytest.raises(ir.StepException, match="native tool failure"):
        step.run(object())
    assert Path.cwd() == original_directory


def test_missing_native_drop_is_not_measured(setup, monkeypatch):
    step, _, native = setup
    monkeypatch.setattr(native, "run", lambda self, state, **kwargs: ({}, {}))
    with pytest.raises(ir.StepException, match="NOT_MEASURED.*worst drop.*min_ss"):
        step.run(object())


@pytest.fixture(scope="module")
def pad_database(tmp_path_factory):
    if not shutil.which("openroad"):
        pytest.skip("native OpenROAD is unavailable")
    directory = tmp_path_factory.mktemp("pad_database")
    (directory / "pins.lef").write_text('''VERSION 5.8 ;
BUSBITCHARS "[]" ;
DIVIDERCHAR "/" ;
UNITS
 DATABASE MICRONS 1000 ;
END UNITS
MANUFACTURINGGRID 0.001 ;
LAYER metal5
 TYPE ROUTING ;
 DIRECTION HORIZONTAL ;
 PITCH 1.0 ;
 WIDTH 0.2 ;
END metal5
END LIBRARY
''')
    (directory / "pins.def").write_text('''VERSION 5.8 ;
DIVIDERCHAR "/" ;
BUSBITCHARS "[]" ;
DESIGN pad_chip ;
UNITS DISTANCE MICRONS 1000 ;
DIEAREA ( 0 0 ) ( 100000 100000 ) ;
PINS 2 ;
- positive_bond + NET external_positive + DIRECTION INOUT + USE POWER
 + PORT + LAYER metal5 ( -1000 -2000 ) ( 1000 2000 )
 + FIXED ( 20000 95000 ) N ;
- negative_bond + NET external_negative + DIRECTION INOUT + USE GROUND
 + PORT + LAYER metal5 ( -1500 -1500 ) ( 1500 1500 )
 + FIXED ( 80000 95000 ) N ;
END PINS
NETS 2 ;
- external_positive ( PIN positive_bond ) ;
- external_negative ( PIN negative_bond ) ;
END NETS
END DESIGN
''')
    database = directory / "pins.odb"
    script = directory / "create.tcl"
    script.write_text(f"read_lef {directory / 'pins.lef'}\n"
                      f"read_def {directory / 'pins.def'}\nwrite_db {database}\n")
    completed = subprocess.run(["openroad", "-exit", str(script)],
                               capture_output=True, text=True)
    assert completed.returncode == 0, completed.stdout + completed.stderr
    return database


@pytest.fixture
def pad_step(setup, pad_database, tmp_path):
    step, native_calls, _ = setup
    chip = tmp_path / "project/work/flow/chip"
    chip.mkdir(parents=True)
    (chip / "config.json").write_text(json.dumps({"DESIGN_NAME": "pad_chip"}))
    (chip / "preparation.json").write_text(json.dumps({"pads": {
        "positive_supply": {"is_supply_pad": True, "kind": "power",
                            "grid_net": "core_power", "port": "positive_bond"},
        "negative_supply": {"is_supply_pad": True, "kind": "ground",
                            "grid_net": "core_ground", "port": "negative_bond"},
        "other_rail": {"is_supply_pad": True, "kind": "power",
                       "grid_net": "unanalysed_io_power", "port": "absent_io_bond"},
    }}))
    step.config.update(DESIGN_DIR=tmp_path / "project", DESIGN_NAME="pad_chip",
                       VDD_NETS=["core_power"], GND_NETS=["core_ground"],
                       VDD_PIN="fallback_power", GND_PIN="fallback_ground",
                       VSRC_LOC_FILES=None)
    queries = []

    def native_query(command, log_to, **kwargs):
        completed = subprocess.run(command, capture_output=True, text=True)
        Path(log_to).write_text(completed.stdout + completed.stderr)
        queries.append(completed)
        completed.check_returncode()

    step.run_subprocess = native_query
    return step, native_calls, {"odb": str(pad_database)}, queries


def source_rows(config, net):
    return [[float(value) for value in line.split(",")]
            for line in Path(config["VSRC_LOC_FILES"][net]).read_text().splitlines()]


def test_native_pad_bterms_supply_each_corner_at_its_liberty_voltage(pad_step):
    step, calls, state, queries = pad_step
    step.run(state)
    assert len(queries) == 1
    assert len(calls) == 2 * len(step.config["STA_CORNERS"])
    for config, *_ in calls:
        corner = config["DEFAULT_CORNER"]
        voltage = float(step.toolbox.get_lib_voltage(config["LIB"][corner]))
        net, = config["VDD_NETS"] + config["GND_NETS"]
        expected = {"core_power": [[20, 95, 2, voltage]], "core_ground": [[80, 95, 3, 0]]}[net]
        assert source_rows(config, net) == expected
        assert set(config["VSRC_LOC_FILES"]) == {net}
    assert step.config["VSRC_LOC_FILES"] is None


def test_explicit_owner_sources_stay_authoritative_while_missing_net_is_filled(pad_step, tmp_path):
    step, calls, state, queries = pad_step
    source = tmp_path / "owner.csv"
    source.write_text("1,2,3,4.25\n")
    step.config["VSRC_LOC_FILES"] = {"core_power": str(source)}
    step.run(state)
    assert len(queries) == 1
    for config, *_ in calls:
        if config["VDD_NETS"] == ["core_power"]:
            assert config["VSRC_LOC_FILES"] == {"core_power": str(source)}
        else:
            assert source_rows(config, "core_ground") == [[80, 95, 3, 0]]
    assert source.read_text() == "1,2,3,4.25\n"
    assert step.config["VSRC_LOC_FILES"] == {"core_power": str(source)}


def test_complete_owner_source_map_needs_no_pad_geometry_query(pad_step):
    step, calls, state, queries = pad_step
    owner = {"core_power": "owner-power.csv", "core_ground": "owner-ground.csv"}
    step.config["VSRC_LOC_FILES"] = owner
    step.run(state)
    assert not queries
    assert all(config["VSRC_LOC_FILES"] == {net: owner[net] for net in config["VDD_NETS"] + config["GND_NETS"]}
               for config, *_ in calls)


def test_empty_analysis_net_lists_are_not_expanded_to_fallback_pins(pad_step):
    step, calls, state, queries = pad_step
    step.config.update(VDD_NETS=[], GND_NETS=[], VDD_PIN="core_power", GND_PIN="core_ground")
    step.run(state)
    assert not queries
    assert all(config["VSRC_LOC_FILES"] is None for config, *_ in calls)


@pytest.mark.parametrize("change", ["no_chip", "different_top", "different_database"])
def test_non_chip_or_nonmatching_native_state_keeps_existing_source_behavior(pad_step, change):
    step, calls, state, queries = pad_step
    chip = Path(step.config["DESIGN_DIR"]) / "work/flow/chip"
    if change == "no_chip":
        (chip / "preparation.json").unlink()
    elif change == "different_top":
        (chip / "config.json").write_text(json.dumps({"DESIGN_NAME": "another_chip"}))
    else:
        step.config["DESIGN_NAME"] = "another_chip"
        (chip / "config.json").write_text(json.dumps({"DESIGN_NAME": "another_chip"}))
    step.run(state)
    assert all(config["VSRC_LOC_FILES"] is None for config, *_ in calls)
    assert len(queries) == (1 if change == "different_database" else 0)


@pytest.mark.parametrize("null_value", [False, True])
def test_missing_native_child_power_is_unmeasured_before_any_corner_runs(setup, tmp_path, null_value):
    from librelane.steps import StepException
    from flow_macro_views import native_macro_power_input

    step, calls, _ = setup
    metrics = {"power__total__corner:max_tt": 0.0019}
    if null_value:
        metrics["power__total__corner:min_ss"] = None
    hook = native_macro_power_input(tmp_path,
        {"tile": {"metrics": metrics}},
        {"tile": {"instances": {"u_tile": {}}}})
    step.config["OPENROAD_POST_READ_TCL_FILE"] = str(hook)
    with pytest.raises(StepException, match="NOT_MEASURED: Child tile.*min_ss"):
        step.run(object())
    assert calls == []


@pytest.mark.parametrize("adjacent", ["unrelated text", "[]", '{"other": 1}'])
def test_authored_hook_without_native_power_record_keeps_native_behavior(setup, tmp_path, adjacent):
    step, calls, _ = setup
    hook = tmp_path / "authored.tcl"
    hook.write_text("puts AUTHORED\n")
    hook.with_suffix(".json").write_text(adjacent)
    step.config["OPENROAD_POST_READ_TCL_FILE"] = str(hook)
    step.run(object())
    assert len(calls) == len(step.config["STA_CORNERS"])


@pytest.mark.parametrize("watts", [0.0, 0.0019])
def test_complete_native_child_power_keeps_every_corner_measurable(setup, tmp_path, watts):
    from flow_macro_views import native_macro_power_input

    step, calls, _ = setup
    metrics = {"power__total__corner:" + corner: watts for corner in step.config["STA_CORNERS"]}
    hook = native_macro_power_input(tmp_path, {"tile": {"metrics": metrics}},
                                    {"tile": {"instances": {"u_tile": {}}}})
    step.config["OPENROAD_POST_READ_TCL_FILE"] = str(hook)
    step.run(object())
    assert len(calls) == len(step.config["STA_CORNERS"])


def test_each_supply_net_is_solved_in_its_own_native_process(setup, tmp_path, monkeypatch):
    step, calls, native = setup
    step.config.update(VDD_NETS=["VPWR"], GND_NETS=["VGND"],
                       VSRC_LOC_FILES={"VPWR": "power.csv", "VGND": "ground.csv"})
    drops = {"VPWR": Decimal("0.01"), "VGND": Decimal("0.03")}

    def run(self, state, **kwargs):
        net, = self.config["VDD_NETS"] + self.config["GND_NETS"]
        corner = self.config["DEFAULT_CORNER"]
        Path("irdrop.rpt").write_text(f"{net} report\n")
        return {}, {"ir__voltage__worst": Decimal("1.79") if net == "VPWR" else drops[net],
                    "ir__drop__worst": drops[net], "ir__drop__avg": drops[net] / 10,
                    "ir__analysed_net__count": 1, "flow__warnings__count": 3,
                    f"design_powergrid__drop__worst__net:{net}__corner:{corner}": drops[net],
                    f"design_powergrid__drop__worst__corner:{corner}": drops[net]}

    monkeypatch.setattr(native, "run", run)
    step.config["STA_CORNERS"] = ["max_tt"]
    _, metrics = step.run(object())
    assert [(call[0]["VDD_NETS"], call[0]["GND_NETS"], call[0]["VSRC_LOC_FILES"]) for call in calls] == [
        (["VPWR"], [], {"VPWR": "power.csv"}), ([], ["VGND"], {"VGND": "ground.csv"})]
    assert [Path(call[3]) for call in calls] == [tmp_path / "max_tt/net_VPWR", tmp_path / "max_tt/net_VGND"]
    assert [call[5].get("env") for call in calls] == [None, {"VIBEIC_PSM_POWER_NETS": "VPWR"}]
    assert (tmp_path / "max_tt/irdrop.rpt").read_text() == "VPWR report\nVGND report\n"
    assert metrics["ir__drop__worst__corner:max_tt"] == Decimal("0.03")
    assert metrics["ir__voltage__worst__corner:max_tt"] == Decimal("1.79")
    assert metrics["ir__analysed_net__count__corner:max_tt"] == 2
    assert metrics["flow__warnings__count__corner:max_tt"] == 6
    assert metrics["design_powergrid__drop__worst__net:VPWR__corner:max_tt__corner:max_tt"] == Decimal("0.01")
    assert metrics["design_powergrid__drop__worst__corner:max_tt__corner:max_tt"] == Decimal("0.03")


def test_transient_ir_keeps_one_process_for_every_net(setup, monkeypatch):
    _, calls, native = setup
    monkeypatch.setattr(ir.TransientIRCorners, "report_class", native)
    step = object.__new__(ir.TransientIRCorners)
    step.config = Config(STA_CORNERS=["max_ff"], DEFAULT_CORNER="max_ff", LIB={"max_ff": "fast.lib"},
                         VDD_NETS=["VPWR"], GND_NETS=["VGND"])
    step.toolbox, step.step_dir = Toolbox(), setup[0].step_dir
    step.run(object())
    assert [(call[0]["VDD_NETS"], call[0]["GND_NETS"]) for call in calls] == [(["VPWR"], ["VGND"])]


def test_a_ground_net_alone_gets_the_power_net_voltages_before_it_is_solved(tmp_path):
    step = object.__new__(ir.NetIRDropReport)
    step.step_dir = str(tmp_path)
    script = Path(step.get_script_path())
    text = script.read_text()
    assert script == tmp_path / "irdrop_net.tcl"
    assert "set_pdnsim_net_voltage -net $net -voltage $::env(LIB_VOLTAGE)" in text
    assert text.rstrip().endswith(f"source {ir.IRDropReport.get_script_path(step)}")


def test_native_cell_library_map_supplies_each_corner_voltage(setup):
    step, calls, _ = setup
    step.config["CELL_LIBS"] = step.config.pop("LIB")
    _, metrics = step.run(object())
    assert len(calls) == 5
    assert metrics["ir__drop__worst__pct__corner:max_ss"] == pytest.approx(5)
    assert metrics["ir__drop__worst__pct__corner:max_ff"] == pytest.approx(100 * .25 / 5.5)


def test_conflicting_core_libraries_do_not_silently_select_a_voltage(setup):
    step, calls, _ = setup
    step.config["CELL_LIBS"] = dict(step.config["LIB"], min_ss="fast.lib")
    with pytest.raises(ir.StepException, match="CELL_LIBS and LIB disagree"):
        step.run(object())
    assert not calls


def test_reordered_library_maps_cannot_change_the_selected_voltage(setup):
    step, calls, _ = setup
    step.config["CELL_LIBS"] = {"min_ss": ["slow.lib", "fast.lib"]}
    step.config["LIB"] = {"min_ss": ["fast.lib", "slow.lib"]}
    step.toolbox.filter_views = lambda config, libraries: libraries[config["DEFAULT_CORNER"]]
    with pytest.raises(ir.StepException, match="CELL_LIBS and LIB disagree"):
        step.run(object())
    assert not calls
