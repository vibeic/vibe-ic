from pathlib import Path

import pytest

from _pad_ring import lef_database
from flow_chip_pad_geometry import routing_grid


def technology(tmp_path, layers):
    path = tmp_path / "technology.lef"
    path.write_text('VERSION 5.8 ;\nBUSBITCHARS "[]" ;\nDIVIDERCHAR "/" ;\n'
                    'UNITS\n DATABASE MICRONS 1000 ;\nEND UNITS\n'
                    'MANUFACTURINGGRID 0.005 ;\n' + layers + '\nEND LIBRARY\n')
    tracks = tmp_path / "tracks.info"
    tracks.write_text("M1 X 0 0.35\nM1 Y 0 0.2\n"
                      "M2 X 0 0.4\nM2 Y 0 0.55\n"
                      "M3 X 0 0.75\nM3 Y 0 0.6\n"
                      "M4 X 0 0.8\nM4 Y 0 0.95\n")
    return {"TECH_LEFS": [str(path)], "FP_TRACKS_INFO": str(tracks),
            "RT_MIN_LAYER": "M1", "RT_MAX_LAYER": "M1"}


@pytest.mark.parametrize("layer", [
    "LAYER M1 TYPE ROUTING ; DIRECTION HORIZONTAL ; PITCH 0.2 ; WIDTH 0.1 ; END M1",
    "LAYER M1\n TYPE ROUTING ;\n DIRECTION HORIZONTAL ;\n"
    " # BACKSIDE is mentioned only in this comment.\n PITCH 0.2 ;\n WIDTH 0.1 ;\nEND M1",
], ids=["compact_layer", "backside_comment"])
def test_grid_uses_native_layer_facts_instead_of_source_layout(tmp_path, layer):
    native = technology(tmp_path, layer)
    with lef_database(native["TECH_LEFS"]) as database:
        tech = database.getTech()
        master = tech.findLayer("M1")
        assert tech.getDbUnitsPerMicron() == 1000
        assert master.getType() == "ROUTING"
        assert master.getDirection() == "HORIZONTAL"
        assert not master.isBackside()

    assert routing_grid(native) == (1000, 3000, ["M1"])


def test_grid_keeps_layer_order_below_the_minimum_and_the_native_pitch_rule(tmp_path):
    layers = "\n".join(
        f"LAYER M{index}\n TYPE ROUTING ;\n DIRECTION {direction} ;\n"
        f" PITCH {pitch} ;\n WIDTH 0.1 ;\nEND M{index}"
        for index, direction, pitch in (
            (1, "HORIZONTAL", 0.2), (2, "VERTICAL", 0.4),
            (3, "HORIZONTAL", 0.6), (4, "VERTICAL", 0.8)))
    native = technology(tmp_path, layers)
    native.update(RT_MIN_LAYER="M2", RT_MAX_LAYER="M4")
    assert routing_grid(native) == (1000, 9000, ["M1", "M2", "M3", "M4"])


def test_grid_keeps_even_database_pitch(tmp_path):
    native = technology(tmp_path, "LAYER M1\n TYPE ROUTING ;\n DIRECTION HORIZONTAL ;\n"
                        " PITCH 0.2 ;\n WIDTH 0.1 ;\nEND M1")
    Path(native["FP_TRACKS_INFO"]).write_text("M1 Y 0 0.201\n")
    assert routing_grid(native) == (1000, 3000, ["M1"])


@pytest.mark.parametrize("missing", ["tracks", "axis", "maximum"])
def test_grid_remains_unavailable_without_required_track_data(tmp_path, missing):
    native = technology(tmp_path, "LAYER M1\n TYPE ROUTING ;\n DIRECTION HORIZONTAL ;\n"
                        " PITCH 0.2 ;\n WIDTH 0.1 ;\nEND M1")
    if missing == "tracks":
        native["FP_TRACKS_INFO"] = None
    elif missing == "axis":
        Path(native["FP_TRACKS_INFO"]).write_text("M1 X 0 0.35\n")
    else:
        native["RT_MAX_LAYER"] = "M2"
    assert routing_grid(native) is None


def test_missing_lef_is_not_hidden_by_missing_tracks(tmp_path):
    with pytest.raises(FileNotFoundError):
        routing_grid({"TECH_LEFS": [str(tmp_path / "missing.lef")]})


def test_grid_uses_native_database_units_when_lef_units_are_undeclared(tmp_path):
    native = technology(tmp_path, "LAYER M1\n TYPE ROUTING ;\n DIRECTION HORIZONTAL ;\n"
                        " PITCH 0.2 ;\n WIDTH 0.1 ;\nEND M1")
    path = Path(native["TECH_LEFS"][0])
    path.write_text(path.read_text().replace("UNITS\n DATABASE MICRONS 1000 ;\nEND UNITS\n", ""))
    with lef_database(native["TECH_LEFS"]) as database:
        assert database.getTech().getLefUnits() == 0
        assert database.getTech().getDbUnitsPerMicron() == 1000
    assert routing_grid(native) == (1000, 3000, ["M1"])


def test_native_read_error_is_catchable_and_does_not_poison_next_grid(tmp_path):
    import json
    import subprocess
    import sys

    valid = technology(tmp_path, "LAYER M1\n TYPE ROUTING ;\n DIRECTION HORIZONTAL ;\n"
                       " PITCH 0.2 ;\n WIDTH 0.1 ;\nEND M1")
    path = Path(valid["TECH_LEFS"][0])
    malformed = path.with_name("invalid.lef")
    malformed.write_text(path.read_text().replace("LAYER M1", "NOT_LEF ;\nLAYER M1", 1))
    invalid = {**valid, "TECH_LEFS": [str(malformed)]}
    code = '''import json, resource, sys
resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
sys.path.insert(0, sys.argv[1])
from flow_chip_pad_geometry import routing_grid
try:
    routing_grid(json.loads(sys.argv[2]))
except RuntimeError as error:
    assert "ODB-0289" in str(error), str(error)
    print("CAUGHT_NATIVE_LEF_ERROR", flush=True)
else:
    raise AssertionError("malformed LEF was accepted")
assert routing_grid(json.loads(sys.argv[3])) == (1000, 3000, ["M1"])
print("NEXT_GRID_VALID", flush=True)
'''
    process = subprocess.run(
        [sys.executable, "-c", code, str(Path(__file__).resolve().parents[1]),
         json.dumps(invalid), json.dumps(valid)], capture_output=True, text=True)
    assert process.returncode == 0, process.stdout + process.stderr
    assert "CAUGHT_NATIVE_LEF_ERROR" in process.stdout
    assert "NEXT_GRID_VALID" in process.stdout
