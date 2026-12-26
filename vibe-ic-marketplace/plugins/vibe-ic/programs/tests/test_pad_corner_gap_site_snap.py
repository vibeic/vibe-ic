"""The producer's pad spacing follows the unmodified native pad_cfg.tcl.

LibreLane 3.1 refuses a side whose corner gap is not a whole number of sites
and takes the gap between pads as a multiple of PAD_SPACING_MULTIPLE.
"""
import hashlib
import importlib.util
import json
import re
from pathlib import Path
import shutil
import subprocess

import pytest

import _pad_ring as pads
import test_pad_ring as ring
from _tool_probes import not_verified_reason


@pytest.mark.parametrize("count,available,expected", [
    (7, 929_000, None),               # 46 um between pads leaves 46.5 um ends
    (4, 929_000, (121_000, 123_000)),
    (6, 940_000, None),               # 65 um between pads leaves 67.5 um ends
    (6, 740_000, None),               # 37 um between pads leaves 37.5 um ends
    (5, 929_000, None),               # 88 um between pads leaves 88.5 um ends
    (8, 929_000, None),               # 32 um between pads leaves 32.5 um ends
])
def test_a_corner_gap_off_the_site_is_refused_as_native_does(count, available, expected):
    assert pads.side_spacing(80_000 * count, count, available, 1_000) == expected
    if expected is not None:
        between, start = expected
        assert available - 80_000 * count - between * (count - 1) - start == start


def test_a_coarser_spacing_multiple_closes_every_side():
    sides = [(480_000, 6, 740_000), (400_000, 5, 740_000)]
    assert pads.spacing_multiple(sides, 1_000) == 2_000
    assert [pads.side_spacing(*side, 1_000, multiple=2_000) for side in sides] == [
        (36_000, 40_000), (56_000, 58_000)]
    assert pads.spacing_multiple([(80_000, 1, 81_000)], 1_000) is None


def test_spacing_search_includes_the_first_multiple_that_abuts_pads():
    side = (20_000, 2, 24_000)
    assert pads.side_spacing(*side, 2_000) is None
    assert pads.side_spacing(*side, 2_000, multiple=2_000) == (0, 2_000)
    assert pads.spacing_multiple([side], 2_000) == 2_000


def _native_script():
    package = importlib.util.find_spec("librelane")
    if package is None or not shutil.which("openroad"):
        pytest.skip(not_verified_reason(
            "native LibreLane/OpenROAD not installed",
            "run in the pinned EDA image"))
    script = Path(package.origin).parent / "scripts/openroad/common/pad_cfg.tcl"
    assert script.is_file(), script
    return script


def _native_case(tmp_path, count, *, edge=0, die=1_300_000, multiple=1):
    counts = count if isinstance(count, dict) else dict.fromkeys(pads.SIDES, count)
    names = {s: [f"pad_{s}_{i}" for i in range(counts[s])] for s in pads.SIDES}
    signals = {name: name + "_signal" for side in names.values() for name in side}
    config = ring._config(
        PAD_EDGE_SPACING=edge, PAD_FILLERS=["pad_fill1"], SIGNAL_MAP=signals,
        PAD_SPACING_MULTIPLE=multiple, PAD_TRIM_ROWS=0,
        **{pads.SIDE_VAR[s]: names[s] for s in pads.SIDES})
    root = ring._project(
        tmp_path, config=config,
        floorplan=ring._floorplan(pins=list(signals.values()),
                                 instances=list(signals), die=die),
        site_w=1.0, pad_w=80.0, corner_w=180.0)
    # The native row requires the pad height and corner height to agree.
    # This new neutral fixture has the original test's exact along-row widths,
    # sites and die, with square corners and matching 180-unit-high IO rows.
    lef = root / "pdk/proc/libs.ref/proc_io/lef/io.lef"
    lef.write_text(lef.read_text().replace("350", "180").replace(
        "END LIBRARY", "MACRO CORE_MACRO\n CLASS BLOCK ;\n SIZE 1 BY 1 ;\n"
        "END CORE_MACRO\nEND LIBRARY"))
    return root, config, lef


def _run_native(root, config, lef, script):
    tech = root / "native-tech.lef"
    tech.write_text("""VERSION 5.8 ;
UNITS
 DATABASE MICRONS 1000 ;
END UNITS
MANUFACTURINGGRID 0.001 ;
LAYER met2
 TYPE ROUTING ;
 DIRECTION HORIZONTAL ;
 PITCH 1 ;
 WIDTH 0.1 ;
END met2
END LIBRARY
""")
    # Serialize the producer's exact declaration, with no spacing override or
    # geometry edits. Native pad_cfg.tcl alone computes and places the pads.
    assignment = json.loads((root / pads.ASSIGNMENT_REL).read_text())
    assert assignment == config
    declarations = []
    for key, value in assignment.items():
        if key == "SIGNAL_MAP":
            continue
        raw = " ".join(value) if isinstance(value, list) else str(value)
        declarations.append(f"set ::env({key}) {{{raw}}}")
    config_path = root / "native-config.tcl"
    config_path.write_text("\n".join(declarations) + "\n")
    wrapper = root / "native-run.tcl"
    wrapper.write_text(f"""read_lef {{{tech}}}
read_lef {{{lef}}}
read_def {{{root / pads.FLOORPLAN_DEF_REL}}}
set ::env(SCRIPTS_DIR) {{{script.parents[2]}}}
set ::env(PDN_CONNECT_MACROS_TO_GRID) 0
set native_block [ord::get_db_block]
set native_die [$native_block getDieArea]
set native_units [$native_block getDbUnitsPerMicron]
set ::env(DIE_AREA) [list [expr {{[$native_die xMin] / double($native_units)}}] \
    [expr {{[$native_die yMin] / double($native_units)}}] \
    [expr {{[$native_die xMax] / double($native_units)}}] \
    [expr {{[$native_die yMax] / double($native_units)}}]]
source {{{config_path}}}
source {{{script}}}
write_def {{{root / 'native.def'}}}
""")
    before = hashlib.sha256(script.read_bytes()).hexdigest()
    result = subprocess.run(["openroad", "-no_init", "-exit", str(wrapper)],
                            capture_output=True, text=True, timeout=90)
    (root / "native.log").write_text(result.stdout + result.stderr)
    (root / "native-result.json").write_text(json.dumps({
        "rc": result.returncode, "script": str(script), "sha256": before,
        "config": assignment,
    }, indent=2))
    assert hashlib.sha256(script.read_bytes()).hexdigest() == before
    return result


@pytest.mark.parametrize("multiple", [1, 2])
@pytest.mark.parametrize("edge", [0, 5.5, 100])
@pytest.mark.parametrize("count", range(1, 13))
def test_native_accepts_exactly_the_sides_the_producer_accepts(tmp_path, count, edge, multiple):
    available = round((1300 - 2 * (180 + edge)) * 1000)
    expected = pads.side_spacing(80_000 * count, count, available, 1_000, multiple=multiple * 1000)
    root, config, lef = _native_case(tmp_path, count, edge=edge, multiple=multiple)
    result = _run_native(root, config, lef, _native_script())
    assert result.returncode == (1 if expected is None else 0), result.stdout + result.stderr
    if expected is None:
        return
    placed = sorted(int(x) for x in re.findall(
        r"^\s*- pad_S_\d+ \S+.*?\( (\d+) \d+ \)", (root / "native.def").read_text(), re.M | re.S))
    start = round((180 + edge) * 1000) + expected[1]
    assert placed == [start + index * (80_000 + expected[0]) for index in range(count)]


@pytest.mark.parametrize("edge,multiple", [(5.5, 1), (0, 2)])
def test_original_four_side_population_matches_native_without_rebalance(tmp_path, edge, multiple):
    counts = {"S": 4, "E": 7, "N": 5, "W": 8}
    root, config, lef = _native_case(tmp_path, counts, edge=edge, multiple=multiple)
    assignment = root / pads.ASSIGNMENT_REL
    before = assignment.read_bytes()
    result = _run_native(root, config, lef, _native_script())
    assert assignment.read_bytes() == before
    log = result.stdout + result.stderr
    if edge == 5.5:
        # South closes, then seven east pads leave (929 - 560 - 6 * 46) / 2.
        assert result.returncode == 1, log
        assert "Placing pads for PAD_EAST" in log
        assert ("The remaining area for the pads on the side (46.5) "
                "is not divisible by the minimum site width" in log)
        assert not (root / "native.def").exists()
        return

    assert result.returncode == 0, log
    # With 940 um available and a 2 um multiple, check each named pad in order.
    placed = {name: (int(x), int(y)) for name, x, y in re.findall(
        r"^\s*- (pad_[SENW]_\d+) pad_bidir [^;]*?\( (\d+) (\d+) \)",
        (root / "native.def").read_text(), re.M)}
    expected = {}
    for side, (between, end) in {"S": (124, 124), "E": (46, 52),
                                 "N": (90, 90), "W": (32, 38)}.items():
        assert pads.side_spacing(80_000 * counts[side], counts[side], 940_000,
                                 1_000, multiple=2_000) == (between * 1000, end * 1000)
        for i in range(counts[side]):
            along = (180 + end + i * (80 + between)) * 1000
            across = 0 if side in "SW" else 1_120_000
            expected[f"pad_{side}_{i}"] = (along, across) if side in "SN" else (across, along)
    assert placed == expected
