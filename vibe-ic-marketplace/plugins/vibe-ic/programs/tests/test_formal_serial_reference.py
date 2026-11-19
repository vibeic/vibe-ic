#!/usr/bin/env python3
"""The declared serial multiplication becomes a program-emitted formal reference.

The reference and the document property come from typed declaration fields
(function, bit order, latency, re-arm, operand hold). Anything outside that
closed world hands off to formal-verify. The native tests prove the emitted
property on a textbook carry-save serial-parallel multiplier (no benchmark
design) and refute it on a broken product and on a wrong declared latency.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

PROGRAMS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROGRAMS))
import formal_harness_gen as fhg  # noqa: E402
import formal_serial_reference as fsr  # noqa: E402

CLASS = "digital_arithmetic_primitive"

DUT = r"""
module serpar_mul #( parameter W = 4 ) (
    input  wire         clk,
    input  wire         rst,
    input  wire [W-1:0] a,
    input  wire         b,
    output wire         y
);
    reg  [W-1:0] s, c;
    reg          br, yr;
    wire [W-1:0] m  = a & {W{br}};
    wire [W-1:0] so = m ^ s ^ c;
    wire [W-1:0] co = (m & s) | (m & c) | (s & c);
    always @(posedge clk) begin
        if (rst) begin s<=0; c<=0; br<=0; yr<=0; end
        else begin
            br <= b;
            s  <= {1'b0, so[W-1:1]};
            c  <= co;
            yr <= so[0];
        end
    end
    assign y = yr;
endmodule
"""


def _project(tmp: Path, **overrides) -> Path:
    root = tmp / "serpar"
    docs = root / "phase1" / "generated_docs"
    docs.mkdir(parents=True)
    (docs / "L9_INTEGRATION_SPEC.json").write_text(json.dumps({
        "top_module": "serpar_mul",
        "top_ports": [
            {"name": "clk", "direction": "input", "width": 1},
            {"name": "rst", "direction": "input", "width": 1},
            {"name": "a", "direction": "input", "width": "W", "msb": "W-1", "lsb": "0"},
            {"name": "b", "direction": "input", "width": 1},
            {"name": "y", "direction": "output", "width": 1}],
        "reset_domains": [{"name": "rst", "sync": "sync", "polarity": "active_high"}]}))
    function = {"result": "y", "operands": ["a", "b"], "operator": "*", "modulus_bits": 4}
    declared = {"bit_order": "LSB_first", "latency_cycles": 2,
                "latency_cycles_origin": "pre_nba_sample_offset",
                "integer_encoding": "unsigned", "reset_polarity": "active_high",
                "size_param": 4, "transaction_rearm": "clocked_reset",
                "rearm_reset_cycles": 1, "parallel_hold": "through_final_product_bit",
                "function": function}
    declared.update(overrides)
    (root / "plugin_output").mkdir()
    (root / "plugin_output" / "declaration.json").write_text(json.dumps(declared))
    (root / "declaration.json").write_text(json.dumps({"function": declared["function"]}))
    return root


def test_declared_fields_emit_the_reference(tmp_path):
    offer = fsr.offer(_project(tmp_path), CLASS)
    assert offer["status"] == "EMITTED", offer
    assert offer["fields"]["latency"] == 1 and offer["fields"]["width"] == 4
    text = offer["text"]
    assert f"{fsr.PROPERTY}: assert (y == fref_ppx[fref_j]);" in text
    assert all(f"{name}: cover" in text for name in fsr.COVERS)
    assert "assume" not in text


@pytest.mark.parametrize("override,reason", [
    ({"bit_order": "MSB_first"}, "LSB-first"),
    ({"transaction_rearm": "continuous"}, "clocked_reset"),
    ({"parallel_hold": None}, "parallel_hold"),
    ({"rearm_reset_cycles": 0}, "rearm_reset_cycles"),
    ({"latency_cycles": 1}, "zero settled latency"),
    ({"function": {"result": "y", "operands": ["a", "b"], "operator": "+", "modulus_bits": 4}},
     "operator"),
])
def test_unrepresentable_declarations_hand_off(tmp_path, override, reason):
    offer = fsr.offer(_project(tmp_path, **override), CLASS)
    assert offer["status"] == "HANDED_OFF" and reason in offer["reason"], offer
    assert "text" not in offer


PORTS = [("clk", "input", ""), ("rst", "input", ""), ("a", "input", "[W-1:0]"),
         ("b", "input", ""), ("y", "output", "")]


def test_ports_missing_on_the_proven_module_hand_off(tmp_path):
    ports = PORTS[:-1] + [("p", "output", "")]
    offer = fsr.offer(_project(tmp_path), CLASS, module_ports=ports, module_params={"W": "4"})
    assert offer["status"] == "HANDED_OFF" and "y" in offer["reason"], offer


def test_matching_port_widths_on_the_proven_module_emit(tmp_path):
    offer = fsr.offer(_project(tmp_path), CLASS, module_ports=PORTS, module_params={"W": "4"})
    assert offer["status"] == "EMITTED", offer


@pytest.mark.parametrize("ports,params", [
    # declared N=4, the proven module's parallel operand elaborates wider: the
    # hold guard would only see inputs whose upper operand bits are zero
    pytest.param(PORTS[:2] + [("a", "input", "[7:0]")] + PORTS[3:], {}, id="wider-operand"),
    pytest.param(PORTS, {"W": "8"}, id="parameter-default-differs"),
    pytest.param(PORTS, {"W": "2*H"}, id="unresolvable-width"),
    pytest.param(PORTS[:3] + [("b", "input", "[1:0]")] + PORTS[4:], {"W": "4"}, id="wide-serial-input"),
])
def test_port_widths_that_differ_from_the_declaration_hand_off(tmp_path, ports, params):
    offer = fsr.offer(_project(tmp_path), CLASS, module_ports=ports, module_params=params)
    assert offer["status"] == "HANDED_OFF" and "text" not in offer, offer


def test_a_runtime_parameter_binding_on_the_proven_module_hands_off(tmp_path):
    # The formal run binds SYNTH_PARAMETERS at the harness top (chparam): with
    # the default W=4 matching the declaration but W bound to 8, the operand
    # elaborates wider than the reference and a broken design proved PASS.
    project = _project(tmp_path)
    (project / "reports").mkdir()
    (project / "reports/ic_class.json").write_text(json.dumps({"ic_class": CLASS}))
    iface = fhg.parse_module(DUT, "serpar_mul")
    assert fhg._program_reference(project, iface)["status"] == "EMITTED"
    (project / "work/flow").mkdir(parents=True)
    (project / "work/flow/native_overrides.json").write_text(json.dumps({"SYNTH_PARAMETERS": ["W=8"]}))
    assert fhg._program_reference(project, iface) is None


def test_interface_declaring_a_wider_operand_hands_off(tmp_path):
    project = _project(tmp_path)
    path = project / "phase1/generated_docs/L9_INTEGRATION_SPEC.json"
    doc = json.loads(path.read_text())
    doc["top_ports"][2] = {"name": "a", "direction": "input", "width": 8}
    path.write_text(json.dumps(doc))
    offer = fsr.offer(project, CLASS)
    assert offer["status"] == "HANDED_OFF" and "a" in offer["reason"], offer


def test_async_reset_hands_off(tmp_path):
    project = _project(tmp_path)
    path = project / "phase1/generated_docs/L9_INTEGRATION_SPEC.json"
    doc = json.loads(path.read_text())
    doc["reset_domains"][0]["sync"] = "async"
    path.write_text(json.dumps(doc))
    assert fsr.offer(project, CLASS)["status"] == "HANDED_OFF"


CONTRACT = {"unresolved_obligations": [{"id": "L22.x", "layer": "L22", "source": "s",
                                        "description": "d"}], "property_denominator": 1}


def _request(project, offer):
    fhg._write_property_contract(project, dict(CONTRACT), program_reference=offer)
    return json.loads((project / "formal" / fhg.AUTHORING_REQUEST).read_text())


def test_authoring_request_carries_the_offer_only_when_emitted(tmp_path, monkeypatch):
    project = _project(tmp_path)
    monkeypatch.setattr(fhg._pl, "formal_dir", lambda p: p / "formal")
    assert _request(project, fsr.offer(project, CLASS))["program_reference"]["property"] == fsr.PROPERTY
    shutil.rmtree(project / "formal")
    assert "program_reference" not in _request(project, None)


def test_kept_request_follows_the_programs_current_output(tmp_path, monkeypatch):
    monkeypatch.setattr(fhg._pl, "formal_dir", lambda p: p / "formal")
    project = _project(tmp_path)
    first = fsr.offer(project, CLASS)
    assert _request(project, first)["program_reference"] == first
    # the same offer keeps the request text, and with it the answered identity
    before = (project / "formal" / fhg.AUTHORING_REQUEST).read_text()
    _request(project, first)
    assert (project / "formal" / fhg.AUTHORING_REQUEST).read_text() == before
    # a changed declaration replaces the offer
    changed = fsr.offer(_project(tmp_path / "later", latency_cycles=3), CLASS)
    assert changed["fields"]["latency"] == 2
    assert _request(project, changed)["program_reference"] == changed
    # a hand-off withdraws it
    assert "program_reference" not in _request(project, None)


def test_request_written_without_an_offer_keeps_its_text(tmp_path, monkeypatch):
    monkeypatch.setattr(fhg._pl, "formal_dir", lambda p: p / "formal")
    project = _project(tmp_path)
    _request(project, None)
    before = (project / "formal" / fhg.AUTHORING_REQUEST).read_text()
    _request(project, fsr.offer(project, CLASS))
    assert (project / "formal" / fhg.AUTHORING_REQUEST).read_text() == before


def _prove(tmp: Path, dut: str, text: str, refute: bool = False) -> str:
    (tmp / "serpar_mul.v").write_text(dut)
    (tmp / "reference.svh").write_text(text)
    (tmp / "unit.sv").write_text(
        "module unit(input wire clk);\n"
        "(* anyseq *) wire rst; (* anyseq *) wire [3:0] a; (* anyseq *) wire b; wire y;\n"
        "serpar_mul #(.W(4)) dut(.clk(clk), .rst(rst), .a(a), .b(b), .y(y));\n"
        '`include "reference.svh"\nendmodule\n')
    (tmp / "unit.sby").write_text(
        # PDR proves without helpers at this width. A refutation is shown by the
        # BMC base case: on this image, `abc pdr` finds the counterexample but its
        # witness replay through yosys-smtbmc ends in ERROR.
        ("[options]\nmode bmc\ndepth 16\n\n[engines]\nsmtbmc bitwuzla\n\n" if refute
         else "[options]\nmode prove\n\n[engines]\nabc pdr\n\n")
        + "[script]\nread_verilog -formal -sv serpar_mul.v unit.sv\nprep -top unit\n\n"
        "[files]\nserpar_mul.v\nunit.sv\nreference.svh\n")
    run = subprocess.run(["sby", "-f", "unit.sby"], cwd=tmp, capture_output=True,
                         text=True, timeout=600)
    for verdict in ("PASS", "FAIL"):
        if f"DONE ({verdict}" in run.stdout:
            return verdict
    return run.stdout[-2000:] + run.stderr[-2000:]


@pytest.mark.parametrize("dut,overrides,expected", [
    pytest.param(DUT, {}, "PASS", id="correct-design-proved"),
    pytest.param(DUT.replace("a & {W{br}}", "a & {W{br}} & {W{1'b0}}"), {}, "FAIL", id="broken-product"),
    pytest.param(DUT, {"latency_cycles": 3}, "FAIL", id="wrong-declared-latency"),
])
def test_emitted_property_on_native_formal(tmp_path, dut, overrides, expected):
    if not (shutil.which("sby") and shutil.which("yosys")):
        pytest.skip("Native formal tools are required")
    offer = fsr.offer(_project(tmp_path / "project", **overrides), CLASS)
    assert offer["status"] == "EMITTED", offer
    work = tmp_path / "native"
    work.mkdir()
    assert _prove(work, dut, offer["text"], refute=expected == "FAIL") == expected
