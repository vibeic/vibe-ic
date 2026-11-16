"""A resistor taller than every other device is folded into series segments."""
import _plugin_tree  # noqa: F401
import analog_a5_layout_emit as a


class _Facts:
    def limits_for(self, model):
        return 0.5, 0.5, "gencell"


def _res(name, nets, l):
    return {"name": name, "model": "rppd", "class": "resistor",
            "nets": nets, "pars": {"w": 0.5, "l": l}}


def _cells(devs, head=290):
    """Cells with the gencell's measured head overhead (lambda = 0.01 um)."""
    cells = {}
    for d in devs:
        height = (round(d["pars"]["l"] * 100) + head if d["class"] == "resistor"
                  else 3118)
        cells[a.config_key(d)] = {"bbox": (0, 0, 254, height), "cell": d["name"]}
    return cells


def _mos(name):
    return {"name": name, "model": "nmos", "class": "mosfet",
            "nets": ["d", "g", "s", "b"], "pars": {"w": 1.0, "l": 0.5}}


def test_long_resistor_becomes_a_series_chain_of_the_same_total_length():
    devs = [_mos("m0"), _res("r", ["a", "b", "vss"], 1758.18), _mos("m1")]
    out, folds = a.resistor_folds(devs, _cells(devs), 100, _Facts())
    chain = [d for d in out if d.get("folded_from") == "r"]
    assert [d["name"] for d in out[:1] + out[-1:]] == ["m0", "m1"]
    assert len(chain) == folds[0]["segments_um"].__len__() == 63
    assert round(sum(d["pars"]["l"] for d in chain) * 100) == 175818
    assert all(round(d["pars"]["l"] * 100) % 2 == 0 for d in chain)
    assert max(round(d["pars"]["l"] * 100) for d in chain) + 290 <= 3118
    nets = [d["nets"] for d in chain]
    assert nets[0][0] == "a" and nets[-1][1] == "b"
    assert all(x[1] == y[0] for x, y in zip(nets, nets[1:]))
    assert all(n[2] == "vss" for n in nets)
    assert folds[0]["folded"] and folds[0]["row_height_budget_um"] == 31.18


def test_resistor_no_taller_than_the_other_devices_is_left_alone():
    devs = [_mos("m0"), _res("r", ["a", "b", "vss"], 28.0)]
    out, folds = a.resistor_folds(devs, _cells(devs), 100, _Facts())
    assert out == devs and folds == []


def test_a_block_of_only_resistors_is_left_alone():
    devs = [_res("r", ["a", "b", "vss"], 500.0)]
    assert a.resistor_folds(devs, _cells(devs), 100, _Facts()) == (devs, [])


def test_a_budget_below_the_pdk_minimum_keeps_the_straight_resistor():
    devs = [_mos("m0"), _res("r", ["a", "b", "vss"], 100.0)]
    cells = _cells(devs, head=3100)
    out, folds = a.resistor_folds(devs, cells, 100, _Facts())
    assert out == devs and folds[0]["folded"] is False


def test_pex_inventory_sums_a_folded_resistor_by_width():
    import analog_a7_post_layout_emit as a7
    tech = ("device rsubcircuit rppd pres *poly pwell error w=w l=l\n"
            "device resistor None rm1 *metal1\n"
            "device msubcircuit nmos nfet *ndiff *ndiff pwell error\n")
    series = a7.series_device_models(tech)
    assert series == {"rppd"}
    a3 = a7.device_instances(".subckt t a b\nX0 a b vss rppd w=0.5u l=100u\n"
                             "X1 a b vss rppd w=0.5u l=20u\n.ends\n", "t")
    folded = a7.device_instances(
        ".subckt t a b\nX0 a n0 vss rppd w=0.5u l=30u\n"
        "X1 n0 n1 vss rppd w=0.5u l=30u\nX2 n1 b vss rppd w=0.5u l=40u\n"
        "X3 a b vss rppd w=0.5u l=20u\n.ends\n", "t")
    assert a7.device_inventory(a3, folded, set())["result"] == "MISMATCH"
    got = a7.device_inventory(a3, folded, set(), series=series)
    assert got["result"] == "MATCH" and got["series_models"] == ["rppd"]
    short = folded[1:]
    assert a7.device_inventory(a3, short, set(), series=series)["result"] == "MISMATCH"
    wider = [dict(d, w=1e-6) for d in folded]
    assert a7.device_inventory(a3, wider, set(), series=series)["result"] == "MISMATCH"
