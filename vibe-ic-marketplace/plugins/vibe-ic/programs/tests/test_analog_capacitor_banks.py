"""Physical capacitor banks enter through the ordinary block sizing file."""
import json

import pytest

import analog_a2_topology_emit as a2


BANK = dict(prefix="storage", count=2, nets=["vout", "vss"], w_um=4, l_um=5.5)
MINIMA = {"cap": {"min_width_um": 2, "min_length_um": 3}}


def emit(project, sizing=None, minima=MINIMA):
    path = project / "phase3/analog/reg/sizing_inputs.json"
    if sizing is not None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(sizing))
    return a2.build_ir("reg", "ldo", {}, a2.LIBRARY["ldo"], {}, None, project,
                       None, {}, role_minima=minima,
                       role_maxima={"cap": {"max_width_um": 12, "max_length_um": 12, "max_area_um2": 110}})


def test_build_ir_appends_physical_banks_only(tmp_path):
    base = emit(tmp_path)
    extra = dict(BANK, prefix="local", count=1, nets=["vg", "vss"])
    ir = emit(tmp_path, {"capacitor_banks": [BANK, extra]})
    assert ir["devices"][:-3] == base["devices"]
    for key in ("ports", "internal_nets", "device_param_exprs"):
        assert ir[key] == base[key]
    assert [(d["name"], d["role"], d["nets"], d["w"], d["l"])
            for d in ir["devices"][-3:]] == [
        ("storage00", "cap", BANK["nets"], 4, 5.5),
        ("storage01", "cap", BANK["nets"], 4, 5.5),
        ("local00", "cap", extra["nets"], 4, 5.5)]
    assert emit(tmp_path, {"capacitor_banks": []})["devices"] == base["devices"]


@pytest.mark.parametrize("banks", [
    None, {}, [None], [{}], [BANK, dict(BANK, prefix="STORAGE")],
    *[[dict(BANK, **change)] for change in (
        dict(prefix=""), dict(prefix="1bad"), dict(prefix="bad name"),
        dict(count=True), dict(count=0), dict(count=-1), dict(count=1.5),
        dict(w_um=False), dict(l_um=float("inf")), dict(w_um=0),
        dict(w_um=1), dict(l_um=2), dict(w_um=13), dict(l_um=13), dict(w_um=11, l_um=11),
        dict(nets=["vout"]), dict(nets=["vout", "vout"]),
        dict(nets=["vss", "new"]), dict(nets=[[], "vss"]),
        dict(nets=["vg", "vss", "vout"]), dict(role="res"))],
])
def test_invalid_bank(tmp_path, banks):
    with pytest.raises(a2.SizingInputsInvalid):
        emit(tmp_path, {"capacitor_banks": banks})


def test_bank_requires_cap_support_and_unambiguous_geometry(tmp_path):
    with pytest.raises(a2.SizingInputsInvalid):
        emit(tmp_path, {"capacitor_banks": [BANK]}, minima={"res": {}})
    with pytest.raises(a2.SizingInputsInvalid):
        emit(tmp_path, {"capacitor_banks": [BANK],
                        "device_parameters": {"storage00": {"w": 6}}})


def test_bank_must_not_alias_a_split_unit(tmp_path):
    import copy

    lib = copy.deepcopy(a2.LIBRARY["ldo"])
    next(d for d in lib["devices"] if d["name"] == "cc")["l"] = 3030
    def build():
        return a2.build_ir("reg", "ldo", {}, lib, {}, None, tmp_path,
                           None, {}, role_minima=MINIMA,
                           role_maxima={"cap": {"max_width_um": 30, "max_length_um": 30}},
                           measured_params={"cap_area_ff_per_um2": 1.5, "cap_perim_ff_per_um": 0.0})

    assert "cc_u100" in {d["name"] for d in build()["devices"]}
    path = tmp_path / "phase3/analog/reg/sizing_inputs.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"capacitor_banks": [dict(BANK, prefix="CC_u1", count=1)]}))
    with pytest.raises(a2.SizingInputsInvalid, match="duplicate"):
        build()
