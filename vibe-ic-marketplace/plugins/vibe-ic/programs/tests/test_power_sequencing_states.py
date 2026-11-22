"""Supply sequencing states: enumerated from the declared supplies, judged by cited cell rules."""
import json

import flow_engine as engine
import flow_native_adapters as adapters
import power_sequencing_states as seq

LIBRARY = {"library": "padlib", "cells": ["PAD*"], "forbidden_states": [],
           "source": {"statement": "no sequencing constraint stated"}}


def design(pad_master="PADIN", ldo=True):
    instances = [{"name": "mod", "master": "adc", "connections": {"vdd": "vldo" if ldo else "core", "vss": "vss"}}]
    if ldo:
        instances.append({"name": "reg", "master": "ldo", "connections": {"vin": "io", "vss": "vss", "vout": "vldo"},
                          "ports": [{"name": "vin", "direction": "inout"}, {"name": "vout", "direction": "output"}]})
    l9 = {"instances": instances,
          "pad_instances": [{"name": "p0", "master": pad_master, "connections": {"vdd": "core", "iovdd": "io"}}]}
    domains = [{"name": "c", "power_net": "core"}, {"name": "i", "power_net": "io"}]
    if ldo:
        domains.append({"name": "l", "power_net": "vldo"})
    return l9, {"power_domains": domains}


def test_two_external_supplies_and_a_regulated_one():
    l9, l21 = design()
    report = seq.analyse(l9, l21, [LIBRARY])
    assert report["status"] == "MEASURED"
    assert report["external"] == ["core", "io"]
    assert report["derived"] == {"vldo": ["io"]}
    assert report["states_analysed"] == 2
    assert [row["on"] for row in report["states"]] == [["core"], ["io", "vldo"]]
    assert report["illegal_power_states"] == 0
    assert report["rule_sources"]["PADIN"]["kind"] == "library"


def test_pad_ring_auxiliary_cells_from_l21_are_judged():
    l9, l21 = design()
    l21["hard_macro_supplies"] = [{"master": "CORNER", "pin": "vdd", "rail": "core"},
                                  {"master": "CORNER", "pin": "iovdd", "rail": "io"}]
    report = seq.analyse(l9, l21, [LIBRARY])
    assert report["status"] == "NOT_MEASURED" and "CORNER" in report["reason"]
    report = seq.analyse(l9, l21, [{**LIBRARY, "cells": ["PAD*", "CORNER"]}])
    assert report["rule_sources"]["CORNER"]["kind"] == "library"


def test_a_cited_forbidden_state_is_counted():
    l9, l21 = design()
    rule = {**LIBRARY, "forbidden_states": [{"on": ["iovdd"], "off": ["vdd"]}]}
    report = seq.analyse(l9, l21, [rule])
    assert report["illegal_power_states"] == 1
    assert [row["illegal"] for row in report["states"]] == [False, True]


def test_design_declared_rule_overrides_library():
    l9, l21 = design()
    l21["power_sequencing"] = [{"cell": "PADIN", "on": ["vdd"], "off": ["iovdd"]}]
    report = seq.analyse(l9, l21, [LIBRARY])
    assert report["illegal_power_states"] == 1
    assert report["rule_sources"]["PADIN"]["kind"] == "design"


def test_multi_supply_cell_without_a_cited_source_is_not_measured():
    l9, l21 = design(pad_master="OTHER")
    report = seq.analyse(l9, l21, [LIBRARY])
    assert report["status"] == "NOT_MEASURED"
    assert "OTHER" in report["reason"]


def test_no_intermediate_state_is_never_measured():
    l9 = {"instances": [{"name": "m", "master": "x", "connections": {"vdd": "core"}}]}
    report = seq.analyse(l9, {"power_domains": [{"name": "c", "power_net": "core"}]}, [LIBRARY])
    assert report["status"] == "NOT_MEASURED"
    l9, l21 = design()
    l9["pad_instances"] = []
    l9["instances"][1]["connections"]["vin"] = "core"
    l21["power_domains"] = l21["power_domains"][::2]  # core and vldo; vldo derived from core
    report = seq.analyse(l9, l21, [LIBRARY])
    assert report["status"] == "NOT_MEASURED"
    assert "no intermediate supply state" in report["reason"]


def test_shipped_ihp_io_table_cites_its_documents():
    table = next(row for row in seq.libraries() if row["library"] == "sg13g2_io")
    assert seq._library("sg13g2_IOPadIn", [table]) is table
    assert seq._library("sg13g2_Filler4000", [table]) is table
    assert table["source"]["commit"] and table["source"]["documents"]


def test_row_reports_the_measured_count(tmp_path, monkeypatch):
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    l9, l21 = design(pad_master="sg13g2_IOPadIn")
    (docs / "L9_INTEGRATION_SPEC.json").write_text(json.dumps({"top_module": "core_top", **l9}))
    (docs / "L21_POWER_INTENT.json").write_text(json.dumps({"fields": l21}))
    row = next(row for row in engine.read_json(engine.TABLE)["steps"]
               if row["name"] == "power_intent_and_domain_rules")
    directory = tmp_path / "step"
    directory.mkdir()
    native = engine.ToolResult(**adapters.execute(tmp_path, directory, row["tool"], {}))
    assert native.metrics["illegal_power_states"] == 0
    measured = engine.measure(row["checks"], native.metrics, {}, {"has_power_intent": True})
    assert engine.evaluate(native, measured) == "PASS"


def test_a_pass_through_wrapper_takes_the_wrapped_library_cell_rules(tmp_path):
    (tmp_path / "views").mkdir()
    (tmp_path / "views/wrap.spice").write_text(
        ".include \"vendor.cdl\"\n.subckt WRAP a b c d\nXbody a b c d PADFILL\n.ends WRAP\n")
    (tmp_path / "views/vendor.cdl").write_text(".SUBCKT PADFILL vdd vss iovdd iovss\nXR1 vss sub! ptap1 A=1p\n.ENDS\n")
    l9, l21 = design()
    l21["hard_macro_supplies"] = [{"master": "WRAP", "pin": "a", "rail": "core"},
                                  {"master": "WRAP", "pin": "c", "rail": "io"}]
    library = {**LIBRARY, "forbidden_states": [{"on": ["iovdd"], "off": ["vdd"]}]}
    assert seq.analyse(l9, l21, [library])["status"] == "NOT_MEASURED"
    report = seq.analyse(l9, l21, [library], project=tmp_path)
    assert report["rule_sources"]["WRAP"]["wrapped_cell"] == "PADFILL"
    assert report["rule_sources"]["WRAP"]["pin_map"] == {"a": "vdd", "b": "vss", "c": "iovdd", "d": "iovss"}
    # the wrapped rule (iovdd on, vdd off) reads WRAP's c on, a off: the io-only state, plus PADIN's own
    assert report["illegal_power_states"] == 1
    (tmp_path / "views/wrap.spice").write_text(".subckt WRAP a b c d\nXbody a b c d PADFILL\nR1 a b 1k\n.ends\n")
    assert seq.analyse(l9, l21, [library], project=tmp_path)["status"] == "NOT_MEASURED"
