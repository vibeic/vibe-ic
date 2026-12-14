"""Phase 1 produces L9 `timing_class` from a port table's Timing class column,
from unconditional SDC input delays, or from the IC Expert's quoted answer."""
import json
from pathlib import Path
import shutil

import pytest

import phase1_doc_one_shot_runner as phase1
from flow_native_adapters import execute
from phase1_port_extract import TIMING_CLASS_INPUT

PROSE = "The datum pin is an asynchronous input from another board."


def project(root, column=True, sdc=None, timing="asynchronous"):
    docs = root / "input/docs"
    docs.mkdir(parents=True)
    head, rule = ("| Port | Dir | Width | Timing class | Description |", "|---|---|---|---|---|") if column else \
        ("| Port | Dir | Width | Description |", "|---|---|---|---|")
    cells = {"clk": "clock", "rst_n": "reset", "datum": timing, "sel": "synchronous to `clk`", "quiet": ""}
    notes = {"rst_n": "Active-low asynchronous reset."}
    rows = [f"| `{name}` | in | 1 |" + (f" {cells[name]} |" if column else "") + f" {notes.get(name, 'Input')} |"
            for name in ("clk", "rst_n", "datum", "sel", "quiet")]
    text = ("# unit external interface\n\n"
            "```verilog\nmodule unit(input clk, rst_n, datum, sel, quiet, output q); endmodule\n```\n\n"
            + "\n".join([head, rule, *rows]) + "\n\n" + PROSE + "\n")
    (docs / "interface.md").write_text(text)
    if sdc is not None:
        path = root / "input/constraints/unit.sdc"
        path.parent.mkdir(parents=True)
        path.write_text(sdc)
    phase1.gen_l1_datasheet(root, {"interface.md": text})
    result = phase1.gen_l9_integration_spec(root, {"interface.md": text}, {})
    body = json.loads(Path(result.path).read_text())
    return body, {p["name"]: p for p in body["top_ports"]}


def refresh(root):
    import l9_l19_contract_carrythrough as carry
    gd = root / "phase1/generated_docs"
    (gd / "L19_CONSTRAINTS_PDK.json").write_text(json.dumps({"fields": {}}))
    carry.run(root)
    body = json.loads((gd / "L9_INTEGRATION_SPEC.json").read_text())
    return body, {p["name"]: p for p in body["top_ports"]}


def test_timing_class_column_is_recorded_with_its_row_as_source(tmp_path):
    body, ports = project(tmp_path)
    assert ports["datum"]["timing_class"] == "asynchronous"
    assert (ports["clk"]["timing_class"], ports["rst_n"]["timing_class"]) == ("clock", "reset")
    assert (ports["sel"]["timing_class"], ports["sel"]["timing_class_clock"]) == ("synchronous", "clk")
    for name in ("datum", "sel"):
        [source] = ports[name]["timing_class_sources"]
        line = (tmp_path / source["file"]).read_text().splitlines()[source["line"] - 1]
        assert f"`{name}`" in line
    assert "timing_class" not in ports["quiet"]
    assert body["timing_class_authoring"]["undeclared_inputs"] == ["quiet"]


@pytest.mark.parametrize("cell", ["asynchronous?", "maybe asynchronous", "async", "synchronous"])
def test_a_cell_outside_the_vocabulary_declares_nothing(tmp_path, cell):
    body, ports = project(tmp_path, timing=cell)
    assert "timing_class" not in ports["datum"]
    assert "datum" in body["timing_class_authoring"]["undeclared_inputs"]


def test_unconditional_sdc_input_delay_declares_synchronous_to_its_clock(tmp_path):
    _, ports = project(tmp_path, column=False, sdc=(
        "create_clock -name core -period 10 [get_ports clk]\n"
        "set_input_delay 2 -clock [get_clocks core] [get_ports {sel datum}]\n"
        "if { $::env(X) } {\n  set_input_delay 2 -clock core [get_ports quiet]\n}\n"))
    for name in ("sel", "datum"):
        assert (ports[name]["timing_class"], ports[name]["timing_class_clock"]) == ("synchronous", "core")
        assert ports[name]["timing_class_sources"] == [{"file": "input/constraints/unit.sdc", "line": 2}]
    assert "timing_class" not in ports["quiet"]


def test_column_and_constraint_that_disagree_declare_nothing(tmp_path):
    _, ports = project(tmp_path, sdc="set_input_delay 2 -clock clk [get_ports datum]\n")
    assert "timing_class" not in ports["datum"]
    assert ports["sel"]["timing_class"] == "synchronous"


def test_without_a_column_prose_routes_the_ports_to_the_expert_input(tmp_path):
    body, ports = project(tmp_path, column=False)
    assert not any("timing_class" in p for p in ports.values())
    assert body["timing_class_authoring"] == {
        "input": TIMING_CLASS_INPUT, "undeclared_inputs": ["clk", "rst_n", "datum", "sel", "quiet"]}


def answer(root, rows):
    path = root / TIMING_CLASS_INPUT
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"ports": rows}))


def test_expert_answer_with_a_verbatim_quote_is_recorded_with_that_quote(tmp_path):
    project(tmp_path, column=False)
    line = (tmp_path / "input/docs/interface.md").read_text().splitlines().index(PROSE) + 1
    basis = [{"file": "input/docs/interface.md", "line": line, "quote": "datum pin is an asynchronous input"}]
    answer(tmp_path, [{"name": "datum", "timing_class": "asynchronous", "basis": basis},
                      {"name": "sel", "timing_class": "asynchronous",
                       "basis": [dict(basis[0], line=line - 1)]}])
    body, ports = refresh(tmp_path)
    assert ports["datum"]["timing_class"] == "asynchronous"
    assert ports["datum"]["timing_class_sources"] == [dict(basis[0], via=TIMING_CLASS_INPUT)]
    assert "timing_class" not in ports["sel"]
    assert [r["port"] for r in body["timing_class_authoring"]["refused"]] == ["sel"]
    assert "datum" not in body["timing_class_authoring"]["undeclared_inputs"]


def test_expert_answer_never_overrides_a_document_declaration(tmp_path):
    project(tmp_path)
    line = (tmp_path / "input/docs/interface.md").read_text().splitlines().index(PROSE) + 1
    answer(tmp_path, [{"name": "sel", "timing_class": "asynchronous", "basis": [
        {"file": "input/docs/interface.md", "line": line, "quote": "datum pin is an asynchronous input"}]}])
    _, ports = refresh(tmp_path)
    assert ports["sel"]["timing_class"] == "synchronous"


@pytest.mark.parametrize("declared", [True, False])
def test_cdc_row_fails_a_declared_asynchronous_input_without_a_synchroniser(tmp_path, declared):
    if not shutil.which("yosys"):
        pytest.skip("Native Yosys is required")
    project(tmp_path, column=declared)
    rtl = tmp_path / "unit.v"
    rtl.write_text("module unit(input clk, rst_n, datum, sel, quiet, output reg q); "
                   "always @(posedge clk or negedge rst_n) if(!rst_n) q<=0; else q<=(datum^sel)&quiet; "
                   "endmodule\n")
    result = execute(tmp_path, tmp_path / "output", {"adapter": "cdc", "rtl": [str(rtl)], "top": "unit"}, {})
    report = json.loads(next(Path(p) for p in result["reports"] if p.endswith("cdc.json")).read_text())
    unsynchronised = {f["evidence"]["port"] for f in report["findings"] if f["rule"] == "ASYNC_INPUT_NO_SYNC"}
    assert ("datum" in unsynchronised) is declared
    assert result["metrics"]["unresolved_crossings"] >= int(declared)
    undeclared = report["async_input_synchronisers"]["undeclared_timing_class"]
    assert undeclared == (["quiet"] if declared else ["datum", "sel", "quiet"])
    assert f"{len(undeclared)} input(s) with undeclared timing class: {', '.join(undeclared)}." in result["detail"]


# Review rev-eqy-keys (R1, R2): a column never silently overrules an affirmative description,
# and an expert quote must name the port it classifies.
def _with_note(root, cell, note):
    project(root, timing=cell)
    path = root / "input/docs/interface.md"
    path.write_text(path.read_text().replace(f"| `datum` | in | 1 | {cell} | Input |",
                                             f"| `datum` | in | 1 | {cell} | {note} |"))
    return refresh(root)


@pytest.mark.parametrize("cell", ["synchronous to `clk`", "unused", "clock"])
def test_column_contradicting_an_affirmative_asynchronous_description_declares_nothing(tmp_path, cell):
    body, ports = _with_note(tmp_path, cell, "Asynchronous input; from another board.")
    assert "timing_class" not in ports["datum"]
    assert "datum" in body["timing_class_authoring"]["undeclared_inputs"]


def test_same_description_without_a_valid_column_stays_asynchronous(tmp_path):
    _, ports = _with_note(tmp_path, "-", "Asynchronous input; from another board.")
    assert ports["datum"]["timing_class"] == "asynchronous"


def test_expert_quote_must_name_the_port_it_classifies(tmp_path):
    project(tmp_path, column=False)
    line = (tmp_path / "input/docs/interface.md").read_text().splitlines().index(PROSE) + 1
    answer(tmp_path, [{"name": "quiet", "timing_class": "unused",
                       "basis": [{"file": "input/docs/interface.md", "line": line, "quote": PROSE}]}])
    body, ports = refresh(tmp_path)
    assert "timing_class" not in ports["quiet"]
    assert [r["port"] for r in body["timing_class_authoring"]["refused"]] == ["quiet"]


def test_only_matching_design_config_declares_clock(tmp_path):
    from phase1_port_extract import annotate_timing_ports

    for top, pin in (("unit", "tick"), ("other", "clk")):
        config = tmp_path / "input/design_src/openlane" / top / "config.json"
        config.parent.mkdir(parents=True)
        config.write_text(json.dumps({"DESIGN_NAME": top, "CLOCK_PORT": pin}, indent=2))
    tick, clk = [{"name": n, "direction": "input"} for n in ("tick", "clk")]
    body = {"top_module": "unit", "top_ports": [tick, clk]}
    annotate_timing_ports(tmp_path, body)
    assert tick["timing_class"] == "clock"
    assert tick["timing_class_sources"] == [
        {"file": "input/design_src/openlane/unit/config.json", "line": 3}]
    assert body["timing_class_authoring"]["undeclared_inputs"] == ["clk"]
