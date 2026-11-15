"""Qualified pad spacing reaches the original native DRC checker."""
import os
from pathlib import Path
import shutil
from types import SimpleNamespace

import pytest

import flow_chip_inputs as chip
from test_flow_chip_inputs import inputs


@pytest.fixture
def pair(inputs):
    _, _, native, _, _ = inputs
    native.update(VDD_NETS=[native["VDD_PIN"]], GND_NETS=[native["GND_PIN"]])
    library = chip._library(native)
    native["PDK"] = "sky130A"
    library["prefix"] = "sky130_ef_io__"
    chosen = {name: {"master": "fixture_io__input"} for name in ("left", "right")}
    ordered = {"N": ["left", "right"], "E": [], "S": [], "W": []}
    return native, library, chosen, ordered


@pytest.mark.parametrize("declared,expected", [(None, 10), (0, 10), (4, 10), (12, 12)])
def test_qualified_floorplan_keeps_pad_clearance_and_larger_document_distance(pair, declared, expected):
    native, library, chosen, ordered = pair
    placement = None if declared is None else SimpleNamespace(min_pad_distance_um=declared)

    die, core, geometry = chip._floorplan(native, chosen, ordered, library, 40, placement)

    available = round((die[2] - die[0] - 2 * (geometry["corner_um"]
                                            + geometry["edge_spacing_um"])) * 1000)
    gap, _ = chip.pads.side_spacing(20000, 2, available, 1000, units=1000)
    assert gap >= expected * 1000
    assert (core[2] - core[0]) * (core[3] - core[1]) >= 40 / .4
    assert geometry["core_utilization_percent"] == 40


@pytest.mark.parametrize("pdk,prefix", [
    ("sky130B", "sky130_ef_io__"),
    ("gf180mcuD", "sky130_ef_io__"),
    ("sky130A", "fixture_io__"),
])
def test_other_pdk_or_library_keeps_its_existing_spacing(pair, pdk, prefix):
    native, library, chosen, ordered = pair
    native["PDK"], library["prefix"] = pdk, prefix
    native["DIE_AREA"] = [0, 0, 64, 64]

    die, _, _ = chip._floorplan(native, chosen, ordered, library, 40, None)

    assert die == native["DIE_AREA"] == [0, 0, 64, 64]


@pytest.mark.parametrize("extent", [64, 100])
def test_explicit_die_is_preserved_or_rejected_without_growth(pair, extent):
    native, library, chosen, ordered = pair
    native["DIE_AREA"] = [0, 0, extent, extent]

    if extent == 64:
        with pytest.raises(ValueError, match="Declared DIE_AREA cannot fit the pad ring"):
            chip._floorplan(native, chosen, ordered, library, 40, None)
    else:
        die, _, _ = chip._floorplan(native, chosen, ordered, library, 40, None)
        assert die == [0, 0, extent, extent]

    assert native["DIE_AREA"] == [0, 0, extent, extent]


@pytest.mark.parametrize("supply_seams", [False, True])
def test_native_source_derived_gpio_gap_passes_original_drc_and_checker(tmp_path, supply_seams):
    pytest.importorskip("librelane")
    from flow_config import create_native_flow, native_defaults
    from librelane.common import Path as NativePath, Toolbox
    from librelane.state import DesignFormat, State
    from librelane.steps import Step

    root = os.environ.get("PDK_ROOT")
    if not shutil.which("klayout") or not (Path(root or "/missing") / "sky130A").is_dir():
        pytest.skip("native KLayout and installed sky130A PDK required")
    rtl = tmp_path / "pad_seam.v"
    rtl.write_text("module pad_seam; endmodule\n")
    owner = create_native_flow("Chip", {"DESIGN_NAME": "pad_seam", "PDK": "sky130A",
        "VERILOG_FILES": [str(rtl)], "CLOCK_PORT": None, "CLOCK_PERIOD": 10},
        design_dir=str(tmp_path), pdk_root=root)
    config = native_defaults(owner.config)
    native = config.to_raw_dict()
    native.update(VDD_NETS=native.get("VDD_NETS") or [native["VDD_PIN"]],
                  GND_NETS=native.get("GND_NETS") or [native["GND_PIN"]])
    library = chip._library(native)
    pad, _, _ = chip.electrical._select_master("input", library["classes"],
        library["sizes"], library["prefix"], library["terminals"])
    masters = ([pad] + [library["prefix"] + name for name in (
        "vccd_lvc_clamped_pad", "vssd_lvc_clamped_pad",
        "vddio_hvc_clamped_pad", "vssio_hvc_clamped_pad")]
        if supply_seams else [pad, pad])
    chosen = {f"pad_{index}": {"master": master} for index, master in enumerate(masters)}
    ordered = {"N": list(chosen), "E": [], "S": [], "W": []}
    die, _, geometry = chip._floorplan(native, chosen, ordered, library, 1, None)
    widths = [library["sizes"][master][0] for master in masters]
    available = round((die[2] - die[0] - 2 * (geometry["corner_um"]
                                            + geometry["edge_spacing_um"])) * 1000)
    gap, _ = chip.pads.side_spacing(round(sum(widths) * 1000), len(masters), available, 1000, units=1000)
    gap /= 1000
    import klayout.db as db

    library_layout = db.Layout()
    options = db.LoadLayoutOptions()
    options.cell_conflict_resolution = getattr(
        db.LoadLayoutOptions.CellConflictResolution, native["KLAYOUT_CONFLICT_RESOLUTION"])
    for path in native["PAD_GDS"]:
        library_layout.read(str(path), options)
    layout = db.Layout()
    layout.dbu = library_layout.dbu
    top = layout.create_cell("pad_seam")

    def place(master, position):
        cell = layout.cell(master)
        if cell is None:
            cell = layout.create_cell(master)
            cell.copy_tree(library_layout.cell(master))
        top.insert(db.CellInstArray(cell.cell_index(), db.Trans(2, True, position, 0)))

    cursor = 0
    fillers = sorted(native["PAD_FILLERS"], key=lambda name: library["sizes"][name][0], reverse=True)
    for index, (master, width) in enumerate(zip(masters, widths)):
        if index:
            remaining = round(gap / layout.dbu)
            for filler in fillers:
                size = round(library["sizes"][filler][0] / layout.dbu)
                while remaining >= size:
                    cursor += size
                    place(filler, cursor)
                    remaining -= size
            assert remaining == 0
        cursor += round(width / layout.dbu)
        place(master, cursor)
    layout.write(str(tmp_path / "seam.gds"))
    state = State({DesignFormat.GDS: NativePath(str(tmp_path / "seam.gds"))})
    toolbox = Toolbox(str(tmp_path / "tools"))
    result = Step.factory.get("KLayout.DRC")(config, state_in=state).start(
        toolbox=toolbox, step_dir=str(tmp_path / "drc"))
    assert result.metrics["klayout__drc_error__count"] == 0
    assert all(str(config["KLAYOUT_DRC_DEFINES"][name]).lower() in {"1", "true"}
               for name in ("feol", "beol", "offgrid", "seal"))
    assert config["ERROR_ON_KLAYOUT_DRC"]
    Step.factory.get("Checker.KLayoutDRC")(config, state_in=result).start(
        toolbox=toolbox, step_dir=str(tmp_path / "check"))
