"""Step 67 producer-boundary controls without invoking EDA tools."""
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from flow_native_adapters import Commands, cdc
from test_cdc_mode_native_review import DOCS


def graph():
    ports = {name: {"direction": direction, "bits": [bit]}
             for name, direction, bit in (("clk", "input", 2), ("mode", "input", 3),
                                          ("raw_async", "input", 4), ("q", "output", 7))}
    return {"modules": {"unit": {
        "ports": ports,
        "netnames": {name: {"bits": port["bits"]} for name, port in ports.items()},
        "cells": {"first": {"type": "$_DFF_P_",
                            "port_directions": {"C": "input", "D": "input", "Q": "output"},
                            "connections": {"C": [2], "D": [4], "Q": [7]}}},
    }}}


@pytest.mark.parametrize("damage", [
    "missing", "empty", "truncated", "nan", "duplicate", "other_top",
    "missing_bit", "duplicate_bit", "tool_refusal", "exception",
])
def test_damaged_overlay_keeps_base(tmp_path, monkeypatch, damage):
    docs = tmp_path / "input/docs"
    docs.mkdir(parents=True)
    (docs / "requirements.md").write_text(DOCS)
    l9 = tmp_path / "phase1/generated_docs/L9_INTEGRATION_SPEC.json"
    l9.parent.mkdir(parents=True)
    l9.write_text(json.dumps({"top_module": "unit", "top_ports": [{
        "name": "raw_async", "direction": "input", "width": 1,
        "timing_class": "asynchronous", "timing_class_sources": [{"line": 1}],
    }]}))
    mapped = tmp_path / "mapped.v"
    mapped.write_text("module unit(input clk, mode, raw_async, output q); endmodule\n")
    liberty = tmp_path / "scan.lib"
    liberty.write_text("library(example) {}")
    parser = lambda stream: SimpleNamespace(ast=SimpleNamespace(id="library", children=[]))
    monkeypatch.setitem(sys.modules, "libparse", SimpleNamespace(LibertyParser=parser))

    payload = json.dumps(graph())
    broken = {
        "empty": "", "truncated": payload[:-1], "nan": payload.replace("[4]", "[NaN]"),
        "duplicate": payload.replace('"cells":', '"cells": {}, "cells":', 1),
        "other_top": payload.replace('"unit"', '"foreign_unit"'),
        "missing_bit": payload.replace("[4]", "[]"),
        "duplicate_bit": payload.replace("[4]", "[4, 4]"),
    }

    def produce(self, argv):
        script = Path(argv[-1])
        log = self.directory / f"command_{len(self.records) + 1}.log"
        log.write_text("Yosys test fixture")
        status = 0
        if script.name == "elaborate.ys":
            (self.directory / "graph_raw.json").write_text(payload)
        elif self.directory.name != "functional_mode":
            (self.directory / "graph.json").write_text(payload)
        elif damage == "exception":
            raise RuntimeError("producer stopped")
        elif damage == "tool_refusal":
            (self.directory / "graph.json").write_text(payload)
            status = 1
        elif damage != "missing":
            (self.directory / "graph.json").write_text(broken[damage])
        self.records.append({"exit_code": status, "log": str(log)})
        return SimpleNamespace(returncode=status)

    monkeypatch.setattr(Commands, "run", produce)
    work = tmp_path / "work"
    work.mkdir()
    result = cdc(tmp_path, work, {"adapter": "implemented_cdc"}, Commands(work),
                 state={"nl": str(mapped)}, config={"DESIGN_NAME": "unit", "LIB": [str(liberty)]})

    assert (work / "functional_mode").is_dir()
    assert result["metrics"] == {"unresolved_crossings": 1, "new_unexplained_crossings": 1}
    assert result["reports"] == [str(work / name) for name in
                                 ("command_1.log", "command_2.log", "graph.json", "cdc.json")]
    assert (work / "graph.json").read_text() == payload
    assert json.loads((work / "cdc.json").read_text())["findings"][0]["rule"] == "ASYNC_INPUT_NO_SYNC"


@pytest.mark.parametrize("damage", [
    "missing", "empty", "truncated", "nan", "conflicting_chains", "stale_l20", "foreign_pin",
    "aliased_input", "aliased_output", "driven", "bus",
])
def test_invalid_functional_mode_is_not_selected(tmp_path, damage):
    from _cdc_netlist import load
    from flow_native_adapters import _cdc_functional_scan_mode

    docs = tmp_path / "input/docs"
    docs.mkdir(parents=True)
    requirements = {
        "empty": "",
        "truncated": DOCS.rsplit("With", 1)[0] + "With `mode` at",
        "nan": DOCS.replace("at 0", "at NaN"),
        "conflicting_chains": DOCS + "Provide two serial scan chains.\n",
        "stale_l20": DOCS.rsplit("With", 1)[0],
        "foreign_pin": DOCS.replace("`mode`", "`other_mode`"),
    }
    if damage != "missing":
        (docs / "requirements.md").write_text(requirements.get(damage, DOCS))
    if damage == "stale_l20":
        generated = tmp_path / "phase1/generated_docs"
        generated.mkdir(parents=True)
        (generated / "L20_DFT_SCAN_TOPOLOGY.json").write_text(json.dumps({"fields": {
            "dft_intent_status": "REQUIRED", "scan_required": True,
            "scan_chains": [{"scan_enable": "mode"}], "test_mode": {"functional_values": {"mode": 0}},
        }}))
    data = graph()
    top = data["modules"]["unit"]
    if damage in {"aliased_input", "aliased_output"}:
        top["ports"]["other"] = {"direction": damage.split("_")[1], "bits": [3]}
    elif damage == "driven":
        top["cells"]["first"]["connections"]["Q"] = [3]
    elif damage == "bus":
        top["ports"]["mode"]["bits"] = [3, 5]
    raw = tmp_path / "raw.json"
    raw.write_text(json.dumps(data))
    assert _cdc_functional_scan_mode(tmp_path, load(raw, "unit")) is None
