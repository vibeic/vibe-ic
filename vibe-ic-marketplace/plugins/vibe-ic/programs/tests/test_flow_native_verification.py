from __future__ import annotations

from pathlib import Path
import json
import shutil
import subprocess
from threading import Barrier
from types import SimpleNamespace

import pytest

from flow_native_adapters import Commands, formal
from flow_native_verification import GLS_ARMS, eqy, eqy_partitions, gls, reset_boundary, xor


def _fresh_formal_include_project(project, fragment):
    from formal_harness_gen import EXPERT_PROPERTIES_SVH

    rtl = project / "phase2/stage1/rtl/unit.sv"
    rtl.parent.mkdir(parents=True)
    rtl.write_text("module unit(input clk, rst_n, output reg q);\n"
                   "always @(posedge clk) if (!rst_n) q <= 0; else q <= ~q;\n"
                   "endmodule\n")
    formal_dir = project / "phase2/stage1/formal"
    formal_dir.mkdir(parents=True)
    header = formal_dir / EXPERT_PROPERTIES_SVH
    if fragment is not None:
        header.write_text(fragment)
    output = project / "native"
    output.mkdir()
    return header, output


@pytest.mark.parametrize("fragment", [None, "always @* a_authored: assert(1'b1);\n",
                                     "always @* a_authored: assert(1'b0);\n"])
def test_fresh_formal_deck_stages_the_existing_author_fragment(tmp_path, monkeypatch, fragment):
    header, output = _fresh_formal_include_project(tmp_path, fragment)
    captured = []

    def stop_at_native_listing(self, argv, cwd=None, **kwargs):
        assert argv[:2] == ["sby", "--dumptasks"]
        captured.append(Path(argv[-1]).read_text())
        return None

    monkeypatch.setattr(Commands, "run", stop_at_native_listing)
    formal(tmp_path, output, {"top": "unit"}, Commands(output))
    assert len(captured) == 1
    script, files = captured[0].split("[files]\n")
    staged = [Path(line.strip()).name for line in files.splitlines() if line.strip()]
    assert staged.count(header.name) == int(fragment is not None)
    assert header.name not in "\n".join(line for line in script.splitlines()
                                       if "read_verilog" in line)
    if fragment is not None:
        assert header.read_text() == fragment


def test_rerun_after_the_expert_answers_reads_the_fragment_and_its_task(tmp_path, monkeypatch):
    header, output = _fresh_formal_include_project(tmp_path, None)
    captured = []

    def stop_at_native_listing(self, argv, cwd=None, **kwargs):
        captured.append(Path(argv[-1]).read_text())
        return None

    monkeypatch.setattr(Commands, "run", stop_at_native_listing)
    formal(tmp_path, output, {"top": "unit"}, Commands(output))
    harness = tmp_path / "phase2/stage1/formal/formal_unit.sv"
    assert "include" not in harness.read_text()
    fragment = ("// @task spec_prove prove depth=3 engine=smtbmc:bitwuzla -- -DSPEC_TASK\n"
                "`ifdef SPEC_TASK\nalways @* a_authored: assert(1'b1);\n`endif\n")
    header.write_text(fragment)
    for _ in range(2):
        formal(tmp_path, output, {"top": "unit"}, Commands(output))
    assert len(captured) == 3
    for deck in captured[1:]:
        assert "spec_prove" in deck.split("[options]")[0]
        assert header.name in deck.split("[files]")[1].split()
    assert f'`include "{header.name}"' in harness.read_text()
    assert header.read_text() == fragment


def test_rerun_without_a_fragment_reuses_the_deck_unchanged(tmp_path, monkeypatch):
    _, output = _fresh_formal_include_project(tmp_path, None)
    monkeypatch.setattr(Commands, "run", lambda self, argv, cwd=None, **kwargs: None)
    formal(tmp_path, output, {"top": "unit"}, Commands(output))
    deck = tmp_path / "phase2/stage1/formal/formal_unit.sby"
    deck.write_text(deck.read_text() + "# kept\n")
    formal(tmp_path, output, {"top": "unit"}, Commands(output))
    assert deck.read_text().endswith("# kept\n")


@pytest.mark.parametrize("bad", [False, True])
def test_native_fresh_formal_author_fragment_keeps_false_properties_failing(tmp_path, bad):
    if not all(shutil.which(name) for name in ("sby", "yosys", "yices-smt2")):
        pytest.skip("Native formal tools are required")
    _, output = _fresh_formal_include_project(
        tmp_path, f"always @* a_authored: assert(1'b{int(not bad)});\n")
    result = formal(tmp_path, output, {"top": "unit"}, Commands(output))
    proofs = [row for row in result["native_steps"]
              if row["name"] in {"SymbiYosys.prove", "SymbiYosys.bmc"}]
    assert len(proofs) == 2
    assert {row["status"] for row in proofs} == {"FAIL" if bad else "PASS"}, result
    if bad:
        assert result["metrics"]["unproved_required_properties"] > 0
    else:
        assert result["metrics"]["unproved_required_properties"] == 0


@pytest.mark.parametrize("assertion, expected", [
    ("", "NOT_MEASURED"), ("assert (y == a);", "PASS"), ("assert (y != a);", "FAIL"),
])
def test_formal_requires_a_native_assertion_in_the_prove_task(tmp_path, assertion, expected):
    if not all(shutil.which(tool) for tool in ("sby", "yosys", "yices-smt2")):
        pytest.skip("Native SymbiYosys, Yosys and Yices are required")
    import flow_engine

    source = tmp_path / "unit.sv"
    source.write_text("module unit(input a, output y); assign y = a; "
                      f"always @* begin {assertion} end endmodule\n")
    deck = tmp_path / "unit.sby"
    deck.write_text("[tasks]\nprove\n[options]\nmode prove\n[engines]\nsmtbmc yices\n"
                    "[script]\nread_verilog -formal -sv unit.sv\nprep -top unit\n"
                    "[files]\nunit.sv\n")
    output = tmp_path / "native"
    output.mkdir()
    result = formal(tmp_path, output, {
        "top": "unit", "properties": [deck], "x_after_reset": False,
    }, Commands(output))
    native = flow_engine.ToolResult(**result)
    row = flow_engine.read_json(flow_engine.TABLE)["steps"][21]
    measured = flow_engine.measure(row["checks"], native.metrics, {}, {"has_digital": True}, tmp_path)
    assert flow_engine.evaluate(native, measured) == expected, (result, measured)
    if not assertion:
        assert (output / "proof_1_1/status").read_text().split()[0] == "PASS"
        assert "unproved_required_properties" not in native.metrics


@pytest.mark.parametrize("assertion, expected", [
    ("", "NOT_MEASURED"), ("assert (y == a);", "PASS"), ("assert (y != a);", "FAIL"),
])
def test_formal_prove_sibling_cannot_supply_a_bmc_assertion(tmp_path, assertion, expected):
    if not all(shutil.which(tool) for tool in ("sby", "yosys", "yices-smt2")):
        pytest.skip("Native SymbiYosys, Yosys and Yices are required")
    import flow_engine

    (tmp_path / "unit.sv").write_text(
        "module unit(input a, output y); assign y = a;\nalways @* begin\n"
        "`ifdef PROOF\nassert (y == a);\n`else\n" + assertion + "\n`endif\nend endmodule\n")
    deck = tmp_path / "unit.sby"
    deck.write_text("[tasks]\nprove\nbmc\n[options]\nprove: mode prove\nbmc: mode bmc\ndepth 3\n"
                    "[engines]\nsmtbmc yices\n[script]\nprove: read_verilog -formal -sv -DPROOF unit.sv\n"
                    "bmc: read_verilog -formal -sv unit.sv\nprep -top unit\n[files]\nunit.sv\n")
    output = tmp_path / "native"
    output.mkdir()
    native = flow_engine.ToolResult(**formal(tmp_path, output, {
        "top": "unit", "properties": [deck], "x_after_reset": False,
    }, Commands(output)))
    row = flow_engine.read_json(flow_engine.TABLE)["steps"][21]
    measured = flow_engine.measure(row["checks"], native.metrics, {}, {"has_digital": True}, tmp_path)
    assert native.metrics["unproved_required_properties"] == 0
    assert flow_engine.evaluate(native, measured) == expected, (native, measured)
    if not assertion:
        bounded = next(step for step in native.native_steps if step.get("mode") == "bmc")
        assert Path(bounded["status_file"]).read_text().split()[0] == "PASS"
        assert bounded["status"] == "NOT_MEASURED"
        assert "proof_partition_coverage" not in native.metrics


@pytest.mark.parametrize("assertion, target, expected", [
    ("y == a", "", "NOT_MEASURED"), ("y == a", "cover (a);", "PASS"),
    ("y != a", "", "FAIL"),
])
def test_formal_prove_sibling_cannot_supply_a_cover_target(tmp_path, assertion, target, expected):
    if not all(shutil.which(tool) for tool in ("sby", "yosys", "yices-smt2")):
        pytest.skip("Native SymbiYosys, Yosys and Yices are required")
    import flow_engine

    (tmp_path / "unit.sv").write_text(
        "module unit(input a, output y); assign y = a;\nalways @* begin\n"
        f"assert ({assertion});\n`ifdef REACH\n{target}\n`endif\nend endmodule\n")
    deck = tmp_path / "unit.sby"
    deck.write_text("[tasks]\nprove\nreach\n[options]\nprove: mode prove\nreach: mode cover\ndepth 3\n"
                    "[engines]\nsmtbmc yices\n[script]\nprove: read_verilog -formal -sv unit.sv\n"
                    "reach: read_verilog -formal -sv -DREACH unit.sv\nprep -top unit\n[files]\nunit.sv\n")
    output = tmp_path / "native"
    output.mkdir()
    native = flow_engine.ToolResult(**formal(tmp_path, output, {
        "top": "unit", "properties": [deck], "x_after_reset": False,
    }, Commands(output)))
    row = flow_engine.read_json(flow_engine.TABLE)["steps"][21]
    measured = flow_engine.measure(row["checks"], native.metrics, {}, {"has_digital": True}, tmp_path)
    assert flow_engine.evaluate(native, measured) == expected, (native, measured)
    if expected == "NOT_MEASURED":
        reach = next(step for step in native.native_steps if step["name"] == "SymbiYosys.reach")
        assert Path(reach["status_file"]).read_text().split()[0] == "PASS"
        assert reach["status"] == "NOT_MEASURED"
        assert "proof_partition_coverage" not in native.metrics


@pytest.mark.parametrize("fault, first_status, expected", [
    pytest.param("unreadable-deck", "FAIL", "FAIL", id="FAIL-FAIL"),
    pytest.param("unreadable-deck", "PASS", "NOT_MEASURED", id="PASS-NOT_MEASURED"),
    ("missing-task-config", "PASS", "NOT_MEASURED"),
    ("missing-task-config", "FAIL", "FAIL"),
    ("truncated-task-mode", "PASS", "NOT_MEASURED"),
    ("truncated-task-mode", "FAIL", "FAIL"),
    ("complete", "PASS", "PASS"),
])
def test_formal_keeps_completed_failure_when_a_later_deck_cannot_be_read(
        tmp_path, monkeypatch, fault, first_status, expected):
    import flow_engine

    first, later = [tmp_path / name for name in ("first.sby", "later.sby")]
    config = "[options]\nmode prove\n[engines]\nabc pdr\n"
    first.write_text(config)
    later.write_text("[unrecognised section]\n" if fault == "unreadable-deck" else config)
    directory = tmp_path / "native"
    directory.mkdir()

    def run(self, argv, cwd=None):
        rc, stdout = 0, ""
        if argv[1] == "--dumptasks":
            rc = int(argv[-1] == later and fault == "unreadable-deck")
        elif argv[1] == "--dumpcfg":
            stdout = config
        elif argv[0] == "yosys":
            model = {"modules": {"unit": {"cells": {
                "checked": {"type": "$assert", "connections": {"EN": ["1"]}},
            }}}}
            Path(argv[-1].rsplit('"', 2)[1]).write_text(json.dumps(model))
        else:
            work = argv[3]
            (work / "model").mkdir(parents=True)
            (work / "model/design.il").touch()
            first_task = work.name == "proof_1_1"
            if not first_task and fault == "truncated-task-mode":
                (work / "config.sby").write_text("[options]\nmode pr")
            elif first_task or fault != "missing-task-config":
                (work / "config.sby").write_text(config)
            status = first_status if first_task else "PASS"
            rc = 2 if status == "FAIL" else 0
            (work / "status").write_text(f"{status} {rc} 0\n")
        log = self.directory / f"command_{len(self.records)}.log"
        log.touch()
        self.records.append({"exit_code": rc, "log": str(log)})
        return subprocess.CompletedProcess(argv, rc, stdout, "")

    monkeypatch.setattr(Commands, "run", run)
    result = formal(tmp_path, directory, {"properties": [first, later], "x_after_reset": False},
                    Commands(directory))
    native = flow_engine.ToolResult(**result)
    row = flow_engine.read_json(flow_engine.TABLE)["steps"][21]
    measured = flow_engine.measure(row["checks"], native.metrics, {}, {"has_digital": True}, tmp_path)
    assert flow_engine.evaluate(native, measured) == expected, (result, measured)


def test_independent_formal_decks_share_slots_and_keep_native_failure(tmp_path, monkeypatch):
    decks = [tmp_path / "first.sby", tmp_path / "second.sby"]
    config = "[options]\nmode prove\ndepth 8\n[engines]\nabc pdr\n"
    for deck in decks:
        deck.write_text(config)
    output = tmp_path / "native"
    output.mkdir()
    together = Barrier(2, timeout=5)
    monkeypatch.setattr("flow_native_adapters.container_cpus", lambda: 2)

    def run(self, argv, cwd=None):
        if argv[1] in {"--dumptasks", "--dumpcfg"}:
            stdout = "" if argv[1] == "--dumptasks" else config
            return subprocess.CompletedProcess(argv, 0, stdout, "")
        if argv[0] == "yosys":
            model = {"modules": {"unit": {"cells": {
                "checked": {"type": "$assert", "connections": {"EN": ["1"]}},
            }}}}
            Path(argv[-1].rsplit('"', 2)[1]).write_text(json.dumps(model))
            return subprocess.CompletedProcess(argv, 0, "", "")
        assert self.sby_jobs == 1
        together.wait()
        work = argv[3]
        (work / "model").mkdir(parents=True)
        (work / "model/design.il").touch()
        (work / "config.sby").write_text(config)
        failed = argv[-1] == decks[0]
        (work / "status").write_text("FAIL 2 0" if failed else "PASS 0 0")
        rc = 2 if failed else 0
        log = self.directory / "command_1.log"
        log.touch()
        self.records.append({"exit_code": rc, "log": str(log)})
        return subprocess.CompletedProcess(argv, rc, "", "")

    monkeypatch.setattr(Commands, "run", run)
    result = formal(tmp_path, output, {"properties": decks, "x_after_reset": False}, Commands(output))
    assert result["exit_code"] == 2
    assert [(row["deck"], row["status"]) for row in result["native_steps"]] == [
        ("first.sby", "FAIL"), ("second.sby", "PASS")]
    assert result["metrics"]["unproved_required_properties"] == 1


@pytest.mark.parametrize("clock,set_level,reset_level", [
    (c,s,r) for c in (0,1) for s in (0,1) for r in (0,1)])
def test_mapped_cdc_refuses_unmodeled_native_set_reset_state(tmp_path, clock, set_level, reset_level):
    if not shutil.which("yosys"):
        pytest.skip("Native Yosys is required")
    from flow_native_adapters import cdc

    cells = tmp_path / "cells.lib"
    cells.write_text('library(neutral) { cell(MAILBOX) { ff(IQ,IQN) {'
        f'clocked_on:"{"" if clock else "!"}C"; next_state:"D"; '
        f'preset:"{"" if set_level else "!"}S"; clear:"{"" if reset_level else "!"}R"; '
        'clear_preset_var1:L; clear_preset_var2:H; } '
        'pin(C){direction:input;} pin(S){direction:input;} pin(R){direction:input;} '
        'pin(D){direction:input;} pin(Q){direction:output; function:"IQ";} }}\n')
    mapped = tmp_path / "mapped.v"
    mapped.write_text("module unit(input source_clk,destination_clk,set_state,reset_state,data,output reg q);\n"
        "reg source_state; wire captured; reg stage1;\n"
        "always @(posedge source_clk) source_state<=data;\n"
        "MAILBOX mailbox(.C(source_clk),.S(set_state),.R(reset_state),.D(source_state),.Q(captured));\n"
        "always @(posedge destination_clk) begin stage1<=captured; q<=stage1; end\nendmodule\n")
    result = cdc(tmp_path,tmp_path,{"adapter":"implemented_cdc"},Commands(tmp_path),
        state={"nl":str(mapped)},config={"DESIGN_NAME":"unit","DEFAULT_CORNER":"typical",
                                      "LIB":{"typical":[str(cells)]}})
    assert "new_unexplained_crossings" not in result["metrics"],result
    assert "unresolved_crossings" not in result["metrics"],result
    assert "CDC_NETLIST_UNSUPPORTED_ASYNC_CONTROL" in result["detail"],result
    assert "$_DFFSR_" in result["detail"],result
    graph = json.loads((tmp_path/"graph.json").read_text())["modules"]["unit"]
    assert any(c["type"].startswith("$_DFFSR_") for c in graph["cells"].values())


@pytest.mark.parametrize("event", ["posedge clk", "negedge clk", "posedge clk or posedge reset"])
@pytest.mark.parametrize("legacy", [False, True])
def test_native_formal_preserves_global_clock_state_checks(tmp_path, event, legacy):
    if not all(shutil.which(name) for name in ("sby", "yosys", "yices-smt2")):
        pytest.skip("Native formal tools are required")
    from formal_property_run import emit_invariant_sby

    rtl = tmp_path / "phase2/stage1/rtl/unit.v"
    rtl.parent.mkdir(parents=True)
    rtl.write_text("module unit(input clk,reset,data,output reg q);\n"
        f"always @({event}) "
        + ("if(reset) q<=0; else " if "reset" in event else "")
        + "q<=data; endmodule\n")
    harness = tmp_path / "phase2/stage1/formal/formal_unit.sv"
    harness.parent.mkdir(parents=True)
    harness.write_text("module formal_unit(input clk);\n"
        "(* anyseq *) wire data,reset; wire q; unit dut(clk,reset,data,q);\n"
        "reg past_valid=0; always @($global_clock) past_valid<=1;\n"
        "always @($global_clock) if(past_valid && !(!$past(clk) && clk))\n"
        "  state_sync: assert(q==$past(q));\nendmodule\n")
    deck = harness.with_suffix(".sby")
    deck.write_text(emit_invariant_sby([str(rtl)], str(harness), "formal_unit", [], []))
    if legacy:
        deck.write_text(deck.read_text().replace("multiclock on\n", ""))
    originals = {p: p.read_bytes() for p in (rtl, harness, deck)}
    directory = tmp_path / "run"
    directory.mkdir()
    result = formal(tmp_path, directory, {"top": "unit", "properties": [str(deck)]}, Commands(directory))
    proofs = [row for row in result["native_steps"] if row["name"] in {"SymbiYosys.prove", "SymbiYosys.bmc"}]
    assert len(proofs) == 2, result
    assert all(row["status"] == ("PASS" if event == "posedge clk" else "FAIL") for row in proofs), result
    assert (result["metrics"].get("unproved_required_properties") == 0) is (event == "posedge clk"), result
    assert {p: p.read_bytes() for p in originals} == originals


@pytest.mark.parametrize("bad", [False, True])
@pytest.mark.parametrize("relative", [False, True])
def test_native_formal_retries_an_unsupported_sv_read_without_changing_properties(
        tmp_path, bad, relative):
    if not all(shutil.which(name) for name in ("sby", "yosys", "yices-smt2")):
        pytest.skip("Native formal tools are required")
    from formal_property_run import emit_invariant_sby

    source = tmp_path / "phase2/stage1/formal"
    source.mkdir(parents=True)
    package = source / "unit_pkg.sv"
    package.write_text("package unit_pkg; parameter SET=1'b1; endpackage\n")
    header = tmp_path / "input/settings.vh"
    header.parent.mkdir()
    header.write_text("`define RESET_VALUE 0\n")
    rtl = source / "unit.sv"
    rtl.write_text("module unit import unit_pkg::*; (input clk, rst_n, output reg [1:0] q);\n"
        "`ifdef FORMAL\n`ifdef YOSYS\n`ifndef SYNTHESIS\n"
        f"always @(posedge clk) if(!rst_n) q<=2'd{int(bad)}; else q<=q+1;\n"
        "`else\nalways @(posedge clk) q<=1;\n`endif\n"
        "`else\nalways @(posedge clk) q<=1;\n`endif\n"
        "`else\nalways @(posedge clk) q<=1;\n`endif\nendmodule\n")
    harness = source / "proof.sv"
    harness.write_text("`include \"settings.vh\"\nmodule proof import unit_pkg::*; (input clk);\n"
        "(* anyseq *) reg rst_n; reg valid=0; wire [1:0] q; unit dut(clk,rst_n,q);\n"
        "always @(posedge clk) begin valid<=1; if(valid && !$past(rst_n)) assert(q==`RESET_VALUE); end endmodule\n")
    deck = source / "proof.sby"
    body = emit_invariant_sby([str(package), str(rtl)], str(harness),
        "proof", [], [], prove_depth=8, bmc_depth=8, include_files=[str(header)])
    if not relative:
        script, files = body.split("[files]\n")
        body = script + "[files]\n" + "\n".join(
            str((source / entry).resolve()) for entry in files.splitlines() if entry) + "\n"
    deck.write_text(body)
    original = deck.read_bytes(), harness.read_bytes(), rtl.read_bytes()
    output = tmp_path / "output"
    output.mkdir()
    result = formal(tmp_path, output, {"top": "system"}, Commands(output))
    assert result["metrics"]["unproved_required_properties"] == int(bad), result
    assert {row["status"] for row in result["native_steps"]
            if row["name"] in {"SymbiYosys.prove", "SymbiYosys.bmc"}} == {"FAIL" if bad else "PASS"}
    assert result["exit_code"] == (2 if bad else 0), result
    scope = json.loads((output / "formal_scope.json").read_text())
    assert scope["proves_declared_top"] is False
    assert (deck.read_bytes(), harness.read_bytes(), rtl.read_bytes()) == original
    retry = list(output.rglob("sv_frontend.sby"))
    assert len(retry) == 2
    for entry in retry:
        text = entry.read_text()
        assert "read_verilog -formal -sv" in text and "sv_frontend.v" in text
        assert "depth 8" in text and "abc " in text
        lowered = entry.with_suffix(".v").read_text()
        assert "(* anyseq *)" in lowered and "assert (q == 0)" in lowered


@pytest.mark.parametrize("case", [
    "missing_formal", "missing_formal_bad", "formal_good", "formal_bad", "missing_both", "temporal",
    "collision_formal_good", "collision_formal_bad", "collision_missing_formal",
    "comment_missing_formal", "inactive_missing_formal",
])
def test_native_formal_preserves_supplied_formal_include_branch(tmp_path, case):
    if not all(shutil.which(name) for name in ("sby", "yosys", "sv2v", "yices-smt2")):
        pytest.skip("Native formal tools are required")
    from formal_property_run import emit_invariant_sby

    root = tmp_path / "phase2/stage1/formal"
    root.mkdir(parents=True)
    vendor = tmp_path / "input/vendor_rtl/includes"
    vendor.mkdir(parents=True)
    headers = {
        "checks.svh": '`ifdef SYNTHESIS\n`include "synthesis_checks.svh"\n'
                      '`else\n`include "formal_checks.svh"\n`endif\n',
        "synthesis_checks.svh": "`define LOCAL_CHECK\n",
    }
    # An inactive header with the same basename cannot supply a missing
    # check, even if the source mentions it in a comment or a disabled arm.
    extra = ""
    if case.startswith(("collision_", "comment_", "inactive_")):
        variant, case = case.split("_", 1)
        shadow = "synthesis/formal_checks.svh"
        (vendor / "synthesis").mkdir()
        headers["checks.svh"] = headers["checks.svh"].replace("synthesis_checks.svh", shadow)
        headers[shadow] = headers.pop("synthesis_checks.svh")
        if variant == "comment":
            extra = '// `include "formal_checks.svh"\n'
        elif variant == "inactive":
            extra = '`ifdef SYNTHESIS\n`include "formal_checks.svh"\n`endif\n'
    if case == "formal_bad":
        headers["formal_checks.svh"] = "`define LOCAL_CHECK assert(1'b0);\n"
    elif case == "formal_good":
        headers["formal_checks.svh"] = "`define LOCAL_CHECK assert(q==q);\n"
    elif case == "temporal":
        headers["formal_checks.svh"] = "`define LOCAL_CHECK assert(q |-> q);\n"
    elif case == "missing_both":
        del headers["synthesis_checks.svh"]
    for name, text in headers.items():
        (vendor / name).write_text(text)
    package = root / "unit_pkg.sv"
    package.write_text("package unit_pkg; parameter RESET=0; endpackage\n")
    rtl = root / "unit.sv"
    rtl.write_text('`include "checks.svh"\n'
        "module unit import unit_pkg::*; (input clk,rst_n,output reg q);\n"
        f"always @(posedge clk) begin if(!rst_n) q<={int(case == 'missing_formal_bad')}; else q<=!q;\n"
        "`LOCAL_CHECK\nend endmodule\n" + extra)
    harness = root / "proof.sv"
    harness.write_text("module proof import unit_pkg::*; (input clk);\n"
        "(* anyseq *) reg rst_n; reg valid=0; wire q; unit dut(clk,rst_n,q);\n"
        "always @(posedge clk) begin valid<=1; if(valid && !$past(rst_n)) assert(q==RESET); end endmodule\n")
    deck = root / "proof.sby"
    deck.write_text(emit_invariant_sby([str(package), str(rtl)], str(harness),
        "proof", [], [], prove_depth=8, bmc_depth=8))
    originals = {p: p.read_bytes() for p in [package, rtl, harness, deck, *vendor.rglob("*")] if p.is_file()}
    output = tmp_path / "output"
    output.mkdir()
    commands = Commands(output)
    result = formal(tmp_path, output, {"top": "system"}, commands)
    rows = [r for r in result["native_steps"] if r["name"] in {"SymbiYosys.prove", "SymbiYosys.bmc"}]
    expected = "PASS" if case == "formal_good" else "FAIL" if case == "formal_bad" else "NOT_MEASURED"
    assert len(rows) == 2 and {r["status"] for r in rows} == {expected}, result
    assert {p: p.read_bytes() for p in originals} == originals
    scope = json.loads((output / "formal_scope.json").read_text())
    assert scope["proves_declared_top"] is False
    assert "frontend" not in scope and "frontend_notes" not in scope
    assert not any("-DSYNTHESIS" in r["command"] for r in commands.records), commands.records
    if case == "formal_good":
        assert result["metrics"]["formal_assertions_proven_unbounded"] == 2
        assert result["metrics"]["formal_assertions_bounded_only"] == 2
    if case.startswith("missing_"):
        assert "unproved_required_properties" not in result["metrics"]
        assert "formal_checks.svh" in result["detail"], result
    for path in output.rglob("sv_frontend.v"):
        assert "assert (q ==" in path.read_text()


@pytest.mark.parametrize("supplied, unused, declared, expected", [
    ("both", "neither", "", "NOT_MEASURED"),
    ("both", "formal", "", "NOT_MEASURED"),
    ("both", "synthesis", "", "NOT_MEASURED"),
    ("both", "both", "", "NOT_MEASURED"),
    ("formal", "neither", "", "FAIL"),
    ("synthesis", "neither", "", "PASS"),
    ("both", "neither", "formal synthesis", "FAIL"),
    ("both", "neither", "synthesis formal", "PASS"),
])
def test_native_formal_matches_complete_include_path(tmp_path, supplied, unused, declared, expected):
    if not all(shutil.which(name) for name in ("sby", "yosys", "sv2v", "yices-smt2")):
        pytest.skip("Native formal tools are required")
    vendor = tmp_path / "input/vendor_rtl"
    for name, op in (("formal", "!="), ("synthesis", "==")):
        if supplied in ("both", name):
            folder = vendor / name / "includes"
            folder.mkdir(parents=True)
            (folder / "checks.svh").write_text(f"always @* assert (y {op} a);\n")
            if unused in ("both", name):
                (vendor / name / "unused.svh").write_text("// unused\n")
    (tmp_path / "wire_check.sv").write_text(
        'module wire_check(input a, output y);\nassign y = a;\n`include "includes/checks.svh"\nendmodule\n')
    roots = "".join(f" -I{vendor / name}" for name in declared.split())
    deck = tmp_path / "wire_check.sby"
    deck.write_text("[tasks]\nprove\n[options]\nmode prove\n[engines]\nsmtbmc yices\n"
                    f"[script]\nread_verilog -formal -sv{roots} wire_check.sv\nprep -top wire_check\n"
                    "[files]\nwire_check.sv\n")
    output = tmp_path / "native"
    output.mkdir()
    commands = Commands(output)
    result = formal(tmp_path, output, {"top": "wire_check", "properties": [deck], "x_after_reset": False}, commands)
    assert [r["status"] for r in result["native_steps"] if r["name"] == "SymbiYosys.prove"] == [expected], result
    if expected == "NOT_MEASURED":
        assert "includes/checks.svh" in result["detail"]
        assert "unproved_required_properties" not in result["metrics"]
        assert not any(str(vendor) in arg for r in commands.records for arg in r["command"] if arg.startswith("-I"))


@pytest.mark.parametrize("case", ["good", "bad", "next", "temporal"])
def test_native_formal_retries_enum_methods_with_original_assertions(tmp_path, case):
    if not all(shutil.which(name) for name in ("sby", "yosys", "sv2v", "yices-smt2")):
        pytest.skip("Native formal tools are required")
    from formal_property_run import emit_invariant_sby

    root = tmp_path / "phase2/stage1/formal"
    root.mkdir(parents=True)
    package = root / "table_pkg.sv"
    package.write_text("package table_pkg; typedef enum logic[1:0] {S0,S1,S2} state_t;\n"
        "localparam state_t VALUES[3]='{S0,S1,S2}; endpackage\n")
    harness = root / "proof.sv"
    condition = "state[0] |=> $past(state[0])" if case == "temporal" else "invalid == (state!=S0)"
    function = ("bit found=0; int i=0;\n"
        "for(state_t value=value.first();i<value.num();i++,value=value.next()) found|=(sig===value);\n"
        "return !found;" if case=="next" else "state_t value; return sig!=value.first();")
    harness.write_text("module proof import table_pkg::*; (input clk,input state_t state);\n"
        "function automatic bit outside_table(state_t sig);\n"
        + function + "\nendfunction\n"
        f"wire invalid=outside_table(state) ^ 1'b{int(case == 'bad')};\n"
        f"`ifdef YOSYS\nalways @(posedge clk) assert({condition});\n"
        f"`else\nassert property(@(posedge clk) {condition});\n`endif\nendmodule\n")
    deck = root / "proof.sby"
    deck.write_text(emit_invariant_sby([str(package)], str(harness), "proof", [], [], prove_depth=8, bmc_depth=8))
    originals = {p:p.read_bytes() for p in (package,harness,deck)}
    output = tmp_path / "output"
    output.mkdir()
    commands = Commands(output)
    result = formal(tmp_path, output, {"top":"system"}, commands)
    rows = [r for r in result["native_steps"] if r["name"] in {"SymbiYosys.prove", "SymbiYosys.bmc"}]
    assert len(rows)==2,result
    assert {p:p.read_bytes() for p in originals}==originals
    retries = list(output.rglob("slang_frontend.sby"))
    assert len(retries)==2,result
    models = [(retry.parent / "slang_frontend/model/design.il").is_file() for retry in retries]
    if not any(models):
        assert case in {"next", "temporal"},result
        assert {r["status"] for r in rows}=={"NOT_MEASURED"},result
        assert "unproved_required_properties" not in result["metrics"],result
        diagnostic = result["detail"].lower()
        assert "unsupported" in diagnostic or "unimplemented" in diagnostic,result
        assert ("next" in diagnostic if case == "next" else
                "sva" in diagnostic or "sequence" in diagnostic),result
    else:
        assert all(models),result
        # The next() fixture searches the entire enum: its comparison with
        # state!=S0 is false at S1/S2. The temporal property checks the prior
        # antecedent on the following edge and must hold for every input.
        expected = "FAIL" if case in {"bad", "next"} else "PASS"
        assert {r["status"] for r in rows}=={expected},result
        assert result["metrics"]["unproved_required_properties"]==int(expected == "FAIL"),result
    for retry in retries:
        text=retry.read_text()
        assert "--no-synthesis-define" in text and "--ignore-assertions" not in text
        assert "depth 8" in text
        staged = retry.parent / "slang_frontend/src" / harness.name
        assert staged.read_bytes()==originals[harness]
    assert not any("-DSYNTHESIS" in r["command"] for r in commands.records)
    assert not list(output.rglob("slang_frontend_standard.sby")),result


def test_native_sby_uses_the_selected_yosys(tmp_path, monkeypatch):
    tools = tmp_path / "tools"
    tools.mkdir()
    for name in ("sby", "yosys"):
        path = tools / name
        path.write_text("#!/bin/sh\nprintf '%s\\n' \"$@\"\n")
        path.chmod(0o755)
    monkeypatch.setenv("PATH", str(tools))
    commands = Commands(tmp_path)
    result = commands.run(["sby", "--dumptasks", "proof.sby"])
    from flow_native_adapters import container_cpus
    jobs = ["-j", str(container_cpus())]
    assert result.stdout.splitlines() == jobs + ["--yosys", str(tools / "yosys"), "--dumptasks", "proof.sby"]
    result = commands.run(["sby", "--yosys", "/chosen/yosys", "--dumptasks", "proof.sby"])
    assert result.stdout.splitlines() == jobs + ["--yosys", "/chosen/yosys", "--dumptasks", "proof.sby"]
    result = commands.run(["sby", "-j", "1", "--dumptasks", "proof.sby"])
    assert result.stdout.splitlines() == ["--yosys", str(tools / "yosys"), "-j", "1", "--dumptasks", "proof.sby"]


def test_slang_retry_drops_only_the_yosys_define():
    from flow_native_adapters import _without_yosys_define

    assert _without_yosys_define("-DYOSYS a.sv b.sv") == "a.sv b.sv"
    assert _without_yosys_define("-DFORMAL -D YOSYS a.sv") == "-DFORMAL a.sv"
    assert _without_yosys_define("-DYOSYS=1 -DYOSYS_X -DNOT_YOSYS a.sv -DYOSYS") == "-DYOSYS_X -DNOT_YOSYS a.sv"
    assert _without_yosys_define("-DFORMAL top_YOSYS.sv") == "-DFORMAL top_YOSYS.sv"


@pytest.mark.parametrize("case", ["good", "bad"])
def test_native_formal_slang_retry_reads_standard_macro_bodies(tmp_path, case):
    if not all(shutil.which(name) for name in ("sby", "yosys", "sv2v", "yices-smt2")):
        pytest.skip("Native formal tools are required")
    from formal_property_run import emit_invariant_sby

    # Vendor headers choose macro bodies with YOSYS (OpenTitan prim_assert):
    # the read_verilog body is an immediate assert slang cannot parse once the
    # property is temporal; the standard body is a concurrent assertion.
    root = tmp_path / "phase2/stage1/formal"
    root.mkdir(parents=True)
    header = root / "checks.svh"
    header.write_text("`ifdef YOSYS\n"
        "`define CHECK(name, prop) always @(posedge clk) name: assert (1'b1 |=> (prop));\n"
        "`else\n"
        "`define CHECK(name, prop) name: assert property (@(posedge clk) (prop));\n"
        "`endif\n")
    package = root / "table_pkg.sv"
    package.write_text("package table_pkg; typedef enum logic[1:0] {S0,S1,S2} state_t; endpackage\n")
    harness = root / "proof.sv"
    harness.write_text('`include "checks.svh"\n'
        "module proof import table_pkg::*; (input clk,input state_t state);\n"
        "function automatic bit outside_table(state_t sig);\n"
        "state_t value; return sig!=value.first(); endfunction\n"
        f"wire invalid=outside_table(state) ^ 1'b{int(case == 'bad')};\n"
        "initial begin #1ps; end\n"
        "`CHECK(TableCheck_A, invalid == (state!=S0))\nendmodule\n")
    deck = root / "proof.sby"
    deck.write_text(emit_invariant_sby([str(package)], str(harness), "proof", [], [], prove_depth=8,
        bmc_depth=8, include_files=[str(header)]).replace("read_verilog -formal -sv ",
        "read_verilog -formal -sv -DYOSYS "))
    originals = {p:p.read_bytes() for p in (header,package,harness,deck)}
    output = tmp_path / "output"
    output.mkdir()
    result = formal(tmp_path, output, {"top":"system"}, Commands(output))
    rows = [r for r in result["native_steps"] if r["name"] in {"SymbiYosys.prove", "SymbiYosys.bmc"}]
    expected = "FAIL" if case == "bad" else "PASS"
    assert len(rows)==2 and {r["status"] for r in rows}=={expected},result
    assert result["metrics"].get("unproved_required_properties")==int(case == "bad"),result
    assert {p:p.read_bytes() for p in originals}==originals
    first = sorted(output.rglob("slang_frontend.sby"))
    standard = sorted(output.rglob("slang_frontend_standard.sby"))
    assert len(first)==len(standard)==2,result
    for retry in first:
        assert "-DYOSYS" in retry.read_text() and "--ignore-timing" in retry.read_text()
        assert not (retry.parent / "slang_frontend/model/design.il").is_file()
    for retry in standard:
        text = retry.read_text()
        assert "YOSYS" not in text and "--ignore-timing" in text and "--no-synthesis-define" in text
        assert "depth 8" in text and (retry.parent / "slang_frontend_standard/model/design.il").is_file()


@pytest.mark.parametrize("kind", ["anyseq", "anyconst"])
@pytest.mark.parametrize("different", [False, True])
@pytest.mark.parametrize("declaration", ["wire", "variable", "fixed", "partial"])
def test_slang_formal_preserves_declared_free_inputs(tmp_path, kind, different, declaration):
    if not all(shutil.which(name) for name in ("sby", "yosys", "sv2v", "yices-smt2")):
        pytest.skip("Native formal tools are required")
    from formal_property_run import emit_invariant_sby

    package = tmp_path / "types.sv"
    package.write_text("package types; typedef enum logic[1:0] {S0,S1,S2} state_t; endpackage\n")
    harness = tmp_path / "proof.sv"
    harness.write_text("module proof import types::*; (input clk);\n"
        f"(* {kind} *) {'wire ' if declaration == 'wire' else ''}state_t state;\n"
        + ("assign state=S0;\n" if declaration == "fixed" else "")
        + ("assign state=state_t'(2'b0x);\n" if declaration == "partial" else "")
        + "(* keep *) wire unrelated_x=1'bx;\n"
        + "function automatic bit outside_table(state_t sig);\n"
        "state_t value; return sig!=value.first(); endfunction\n"
        "reg valid=0; always @(posedge clk) begin valid<=1;\n"
        f"assert(outside_table(state) {'!=' if different else '=='} (state!=S0));\n"
        + ("if(valid) assert(state==$past(state));\n" if kind == "anyconst" else "")
        + "cover(state==S1); end endmodule\n")
    deck = tmp_path / "proof.sby"
    deck.write_text(emit_invariant_sby([str(package)],str(harness),"proof",[],[],prove_depth=8,bmc_depth=8))
    originals = {p:p.read_bytes() for p in (package,harness,deck)}
    output = tmp_path / "native"
    output.mkdir()
    result = formal(tmp_path,output,{"top":"proof","properties":[str(deck)]},Commands(output))
    rows = [r for r in result["native_steps"] if r["name"] in {"SymbiYosys.prove","SymbiYosys.bmc"}]
    expected = "NOT_MEASURED" if declaration in {"fixed","partial"} else "FAIL" if different else "PASS"
    assert len(rows)==2 and {r["status"] for r in rows}=={expected},result
    models = list(output.rglob("model/cover_inputs.json"))
    assert len(models)==2
    for model in models:
        modules = json.loads(model.read_text())["modules"]
        assert any(m["netnames"].get("unrelated_x",{}).get("bits")==["x"] for m in modules.values())
    if declaration in {"fixed","partial"}:
        assert kind in result["detail"] and "free" in result["detail"],result
        if declaration == "partial":
            assert "1/2" in result["detail"],result
        assert "unproved_required_properties" not in result["metrics"],result
        assert {p:p.read_bytes() for p in originals}==originals
        return
    for model in models:
        modules = json.loads(model.read_text())["modules"]
        drivers = [cell for module in modules.values() for cell in module["cells"].values()
                   if cell["type"] == "$"+kind]
        assert drivers and sum(len(c["connections"]["Y"]) for c in drivers)==2
    assert {p:p.read_bytes() for p in originals}==originals


def test_slang_formal_preserves_generated_harness_free_inputs(tmp_path):
    if not all(shutil.which(name) for name in ("sby", "yosys", "sv2v", "yices-smt2")):
        pytest.skip("Native formal tools are required")
    import formal_harness_gen
    from formal_property_run import emit_invariant_sby

    rtl = tmp_path / "unit.sv"
    rtl.write_text("package types; typedef enum logic[1:0] {S0,S1} state_t; endpackage\n"
        "module unit(input clk,rst,input [2:0] data,output reg [2:0] q); import types::*;\n"
        "function automatic bit outside_table(state_t sig);\n"
        "state_t value; return sig!=value.first(); endfunction\n"
        "always @(posedge clk) if(rst) q<=0; else q<=data ^ {3{outside_table(S0)}}; endmodule\n")
    harness = tmp_path / "formal_unit.sv"
    generated = formal_harness_gen.generate(rtl=[rtl],top="unit",out=harness,assertion_form="immediate")
    assert generated["verdict"]=="EMITTED",generated
    original = harness.read_bytes()
    assert b"(* anyseq *)" in original
    deck = harness.with_suffix(".sby")
    deck.write_text(emit_invariant_sby([str(rtl)],str(harness),"formal_unit",[],[],prove_depth=8,bmc_depth=8))
    output = tmp_path / "native"
    output.mkdir()
    result = formal(tmp_path,output,{"top":"unit","properties":[str(deck)]},Commands(output))
    rows = [r for r in result["native_steps"] if r["name"] in {"SymbiYosys.prove","SymbiYosys.bmc"}]
    assert len(rows)==2 and {r["status"] for r in rows}=={"PASS"},result
    assert len(list(output.rglob("slang_frontend.sby")))==2
    for model in output.rglob("model/cover_inputs.json"):
        modules = json.loads(model.read_text())["modules"]
        assert sum(len(c["connections"]["Y"]) for m in modules.values() for c in m["cells"].values()
                   if c["type"]=="$anyseq")==4
    assert harness.read_bytes()==original


def test_native_formal_keeps_an_uncompilable_sv_model_unmeasured(tmp_path):
    if not all(shutil.which(name) for name in ("sby", "yosys", "sv2v")):
        pytest.skip("Native formal tools are required")
    from formal_property_run import emit_invariant_sby

    source = tmp_path / "phase2/stage1/formal"
    source.mkdir(parents=True)
    harness = source / "proof.sv"
    harness.write_text("module proof(input clk); always @(posedge clk) assert( ; endmodule\n")
    deck = source / "proof.sby"
    deck.write_text(emit_invariant_sby([], str(harness), "proof", [], []))
    original = deck.read_bytes(), harness.read_bytes()
    output = tmp_path / "output"
    output.mkdir()
    result = formal(tmp_path, output, {}, Commands(output))
    assert "unproved_required_properties" not in result["metrics"], result
    assert all(row["status"] == "NOT_MEASURED" for row in result["native_steps"]), result
    assert (deck.read_bytes(), harness.read_bytes()) == original


@pytest.mark.parametrize("reset_value", [0, 1])
def test_native_formal_binds_retained_internal_state(tmp_path, reset_value):
    if not shutil.which("sby"):
        pytest.skip("Native SymbiYosys is required")
    from formal_property_run import emit_invariant_sby

    root = tmp_path / "phase2/stage1/formal"
    root.mkdir(parents=True)
    rtl = root / "unit.v"
    rtl.write_text("module unit(input clk, rst, a, output wire q); reg state; "
                   f"always @(posedge clk) if(rst) state <= 1'b{reset_value}; "
                   "else state <= a; assign q = state; endmodule\n")
    harness = root / "proof.sv"
    harness.write_text("module proof(input clk);\n"
                       "(* anyseq *) reg rst, a; wire q; unit dut(clk,rst,a,q);\n"
                       "// @observe observed = dut.state\n"
                       "(* keep *) wire observed;\n"
                       "reg valid=0; reg reset_q=0;\n"
                       "always @(posedge clk) begin valid<=1; reset_q<=rst;\n"
                       "if(valid && reset_q) assert(observed == 0); end\n"
                       "endmodule\n")
    task = root / "proof.sby"
    task.write_text(emit_invariant_sby([str(rtl)], str(harness), "proof", [], []))
    output = tmp_path / "output"
    output.mkdir()
    result = formal(tmp_path, output, {}, Commands(output))
    assert result["metrics"].get("unproved_required_properties") == reset_value, result
    assert [row["status"] for row in result["native_steps"] if not row["name"].endswith(".Cover")] == [
        "FAIL" if reset_value else "PASS"] * 2, result


@pytest.mark.parametrize("case", ["guard_reached", "guard_unreached", "cover_reached", "cover_unreached", "plain"])
def test_formal_runs_native_cover_targets_without_inventing_absent_counts(tmp_path, case):
    if not all(shutil.which(name) for name in ("sby", "yosys", "yices-smt2")):
        pytest.skip("Native SymbiYosys and Yosys cover tools are required")
    import flow_engine
    from formal_property_run import emit_invariant_sby

    source = tmp_path / "phase2/stage1/formal"
    source.mkdir(parents=True)
    harness = source / "proof.sv"
    unreachable = case.endswith("unreached")
    statements = "assume(!req);\n" if unreachable else ""
    statements += "if(req) assert(req);\n" if case.startswith("guard") else "assume(ack); assert(ack);\n"
    if case.startswith("cover"):
        statements += "cover(req);\n"
    harness.write_text("module proof(input clk); (* anyseq *) reg req, ack;\n"
                       "always @(posedge clk) begin\n" + statements + "end endmodule\n")
    deck = source / "proof.sby"
    deck.write_text(emit_invariant_sby([], str(harness), "proof", [], [], prove_depth=8, bmc_depth=8))
    original = harness.read_bytes(), deck.read_bytes()
    output = tmp_path / "output"
    output.mkdir()
    result = formal(tmp_path, output, {}, Commands(output))
    cover_rows = [row for row in result["native_steps"] if row["name"].endswith(".Cover")]
    assert result["metrics"]["unproved_required_properties"] == 0, result
    table = json.loads((Path(__file__).resolve().parents[2] / "flow/steps.json").read_text())
    row = next(row for row in table["steps"] if row["name"] == "formal_verification")
    measured = flow_engine.measure(row["checks"], result["metrics"], {}, {"always": True, "has_digital": True}, tmp_path)
    # A cover not reached within the task depth is bounded: not a verdict.
    assert flow_engine.evaluate(flow_engine.ToolResult(**result), measured) == (
        "NOT_MEASURED" if unreachable else "PASS"), result
    if case == "plain":
        assert cover_rows == []
        assert "cover_tasks_not_reached_within_depth" not in result["metrics"]
        assert "No native cover targets were present" in result["detail"]
    else:
        assert len(cover_rows) == 2, result
        assert {row["status"] for row in cover_rows} == ({"NOT_MEASURED"} if unreachable else {"PASS"}), result
        assert result["metrics"]["cover_tasks_not_reached_within_depth"] == (2 if unreachable else 0)
    assert (harness.read_bytes(), deck.read_bytes()) == original


@pytest.mark.parametrize("unreachable", [False, True])
def test_formal_preserves_existing_native_cover_task(tmp_path, unreachable):
    if not all(shutil.which(name) for name in ("sby", "yosys", "yices-smt2")):
        pytest.skip("Native SymbiYosys and Yosys cover tools are required")
    source = tmp_path / "phase2/stage1/formal"
    source.mkdir(parents=True)
    harness = source / "proof.sv"
    harness.write_text("module proof(input clk); (* anyseq *) reg req, ack;\n"
        "always @(posedge clk) begin assume(ack); assert(ack);\n"
        + ("assume(!req);\n" if unreachable else "") + "cover(req); end endmodule\n")
    deck = source / "proof.sby"
    deck.write_text("[tasks]\nsafety\nreach\n[options]\nsafety: mode prove\nreach: mode cover\n"
        "depth 8\n[engines]\nsafety: abc pdr\nreach: smtbmc yices\n"
        "[script]\nread_verilog -formal -sv proof.sv\nprep -top proof\n[files]\nproof.sv\n")
    output = tmp_path / "output"
    output.mkdir()
    result = formal(tmp_path, output, {}, Commands(output))
    native = next(row for row in result["native_steps"] if row["name"] == "SymbiYosys.reach")
    assert native["status"] == ("NOT_MEASURED" if unreachable else "PASS"), result
    assert result["metrics"]["unproved_required_properties"] == 0
    assert result["metrics"]["cover_tasks_not_reached_within_depth"] == (2 if unreachable else 0)


@pytest.mark.parametrize("declared_top,proves_top", [("system", False), ("leaf", True)])
def test_formal_scope_does_not_block_native_property_results(tmp_path, declared_top, proves_top):
    if not all(shutil.which(name) for name in ("sby", "yosys", "yices-smt2")):
        pytest.skip("Native SymbiYosys and Yosys cover tools are required")
    import flow_engine

    rtl = tmp_path / "phase2/stage1/rtl"
    rtl.mkdir(parents=True)
    source = rtl / "unit.v"
    source.write_text("module system(input clk, rst_n, output q);\n"
        "leaf component(.clk(clk),.rst_n(rst_n),.q(q)); endmodule\n"
        "module leaf(input clk, rst_n, output reg q);\n"
        "always @(posedge clk) if(!rst_n) q<=0; else q<=~q; endmodule\n")
    output = tmp_path / "output"
    output.mkdir()
    result = formal(tmp_path, output, {"rtl": [str(source)], "top": declared_top}, Commands(output))
    scope = json.loads((output / "formal_scope.json").read_text())
    assert scope["declared_top"] == declared_top
    assert scope["proves_declared_top"] is proves_top
    assert scope["authoring"]["descended_to_leaf"] is not proves_top
    assert scope["authoring"]["proves_declared_top"] is proves_top
    assert {subject for task in scope["tasks"] for subject in task["subjects"]} == {"leaf"}
    assert f"proves_declared_top={str(proves_top).lower()}" in result["detail"]
    assert result["metrics"]["unproved_required_properties"] == 0, result
    assert flow_engine.evaluate(flow_engine.ToolResult(**result), [{"status": "PASS"}]) == "PASS", result


def partition(tmp_path, name, word, flags=""):
    listing = tmp_path / "partition.list"
    with listing.open("a") as stream:
        stream.write(f"unit {name} {flags} : y\n")
    status = tmp_path / "strategies" / name / "sat/status"
    status.parent.mkdir(parents=True)
    status.write_text(word + "\n")


@pytest.mark.parametrize("word,flags,expected,count", [
    ("PASS", "", "PASS", 0),
    ("FAIL", "", "FAIL", 1),
    pytest.param("UNKNOWN", "", "FAIL", 1, id="UNKNOWN--NOT_MEASURED-None"),
    ("TIMEOUT", "", "NOT_MEASURED", None),
    ("PASS", "xbits", "PASS", 0),
    pytest.param("UNKNOWN", "xbits", "FAIL", 1, id="UNKNOWN-xbits-NOT_MEASURED-None"),
    ("FAIL", "xbits", "FAIL", 1),
])
def test_native_partition_verdicts(tmp_path, word, flags, expected, count):
    partition(tmp_path, "output", word, flags)
    status, value, _, reports = eqy_partitions(tmp_path)
    assert (status, value) == (expected, count)
    assert all(path.is_file() for path in reports)


def test_missing_partition_status_never_becomes_zero(tmp_path):
    partition(tmp_path, "first", "PASS")
    with (tmp_path / "partition.list").open("a") as stream:
        stream.write("unit second : q\n")
    assert eqy_partitions(tmp_path)[:2] == ("NOT_MEASURED", None)
    assert eqy_partitions(tmp_path / "absent")[:2] == ("NOT_MEASURED", None)


def test_missing_proof_inputs_do_not_launch(tmp_path):
    result = eqy(tmp_path, tmp_path, {}, Commands(tmp_path), state={}, config={})
    assert result["ran"] is False
    assert result["metrics"] == {}


def test_eqy_default_strategies_have_no_runtime_cutoff(tmp_path, monkeypatch):
    gold, gate, liberty = [tmp_path / name for name in ("gold.v", "gate.v", "cells.lib")]
    gold.write_text("module unit(input a, output y); assign y=a; endmodule\n")
    gate.write_text(gold.read_text())
    liberty.write_text("library(neutral) {}\n")
    config = {"DESIGN_NAME": "unit", "VERILOG_FILES": [str(gold)],
              "DEFAULT_CORNER": "typical", "LIB": {"typical": [str(liberty)]}}
    commands = Commands(tmp_path)
    monkeypatch.setattr(commands, "run", lambda argv: None)
    eqy(tmp_path, tmp_path, {}, commands, state={"nl": str(gate)}, config=config)
    script = (tmp_path / "equivalence.eqy").read_text()
    assert "timeout" not in script
    assert "[strategy sat]\nuse sat\ndepth 5\n" in script
    assert "[strategy pdr]\nuse sby\nengine abc pdr -rfi\n" in script


def reset_docs(project):
    docs = project / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L8_TIMING_WAVEFORM.json").write_text(json.dumps({"clock_and_reset_waveform": {
        "clocks": [{"name": "clk", "edge": "posedge"}],
        "resets": [{"name": "rst_n", "polarity": "active_low", "sync": "synchronous"}]}}))


@pytest.mark.parametrize("shared_output", [False, True])
@pytest.mark.parametrize("change", ["none", "serial", "logic"])
def test_actual_eqy_compares_scan_implementation_in_functional_mode(tmp_path, shared_output, change):
    if not shutil.which("eqy"):
        pytest.skip("Native EQY is required")
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    output = "y" if shared_output else "serial_out"
    (docs / "L20_DFT_SCAN_TOPOLOGY.json").write_text(json.dumps({"fields": {
        "scan_chains": [{"scan_enable": "shift", "scan_in": "serial", "scan_out": output}],
        "test_mode": {"functional_values": {"shift": 0}}}}))
    gold, gate, liberty = [tmp_path / name for name in ("gold.v", "gate.v", "cells.lib")]
    gold.write_text("module unit(input a,output y);assign y=a;endmodule\n")
    functional = {"none": "a", "serial": "a ^ serial", "logic": "~a"}[change]
    gate.write_text("module unit(input a,shift,serial,output y"
        + ("" if shared_output else ",serial_out") + ");\n"
        + f"assign y=shift ? serial : ({functional});\n"
        + ("" if shared_output else "assign serial_out=a;\n") + "endmodule\n")
    liberty.write_text("library(neutral) {}\n")
    original = gold.read_bytes(), gate.read_bytes()
    config = {"DESIGN_NAME": "unit", "VERILOG_FILES": [str(gold)],
              "DEFAULT_CORNER": "typical", "LIB": {"typical": [str(liberty)]}}
    result = eqy(tmp_path, tmp_path, {}, Commands(tmp_path), state={"nl": str(gate)}, config=config)
    assert "native_steps" in result, result
    assert result["native_steps"][0]["status"] == ("PASS" if change == "none" else "FAIL"), result
    assert result["metrics"]["unproved_equivalence"] == int(change != "none"), result
    assert "serial" in (tmp_path / "scratch/gold.ids").read_text()
    assert (gold.read_bytes(), gate.read_bytes()) == original


@pytest.mark.parametrize("values", [{}, {"shift": None}, {"shift": True}])
def test_eqy_does_not_guess_the_functional_scan_level(tmp_path, values):
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L20_DFT_SCAN_TOPOLOGY.json").write_text(json.dumps({"fields": {
        "scan_chains": [{"scan_enable": "shift", "scan_in": "serial", "scan_out": "serial_out"}],
        "test_mode": {"functional_values": values}}}))
    gold, gate, liberty = [tmp_path / name for name in ("gold.v", "gate.v", "cells.lib")]
    gold.write_text("module unit(input a,output y);assign y=a;endmodule\n")
    gate.write_text("module unit(input a,shift,serial,output y,serial_out);"
                    "assign y=shift?serial:a;assign serial_out=a;endmodule\n")
    liberty.write_text("library(neutral) {}\n")
    config = {"DESIGN_NAME": "unit", "VERILOG_FILES": [str(gold)],
              "DEFAULT_CORNER": "typical", "LIB": {"typical": [str(liberty)]}}
    result = eqy(tmp_path, tmp_path, {}, Commands(tmp_path), state={"nl": str(gate)}, config=config)
    assert result["metrics"] == {}, result
    assert "functional scan-enable level" in result["detail"], result


@pytest.mark.parametrize("mode", [{"functional_values": ["shift"]}, "shift=0"],
                         ids=["map-list", "mode-string"])
def test_eqy_rejects_nonobject_test_mode(tmp_path, mode):
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L20_DFT_SCAN_TOPOLOGY.json").write_text(json.dumps({"fields": {
        "scan_chains": [{"scan_enable": "shift", "scan_in": "serial", "scan_out": "serial_out"}],
        "test_mode": mode}}))
    gold, gate, liberty = [tmp_path / name for name in ("gold.v", "gate.v", "cells.lib")]
    gold.write_text("module unit(input a,output y);assign y=a;endmodule\n")
    gate.write_text("module unit(input a,shift,serial,output y,serial_out);"
                    "assign y=shift?serial:a;assign serial_out=a;endmodule\n")
    liberty.write_text("library(neutral) {}\n")
    config = {"DESIGN_NAME": "unit", "VERILOG_FILES": [str(gold)],
              "DEFAULT_CORNER": "typical", "LIB": {"typical": [str(liberty)]}}
    result = eqy(tmp_path, tmp_path, {}, Commands(tmp_path), state={"nl": str(gate)}, config=config)
    assert result["metrics"] == {}, result
    assert not any(row["status"] == "PASS" for row in result.get("native_steps", [])), result


@pytest.mark.parametrize("chains", [
    pytest.param([None], id="null-chain"),
    pytest.param(["scan"], id="string-chain"),
    pytest.param({"scan_enable": "shift"}, id="object-collection"),
    pytest.param({}, id="empty-object-collection"),
    pytest.param("scan", id="string-collection"),
    pytest.param("", id="empty-string-collection"),
    pytest.param(False, id="boolean-collection"),
    pytest.param(1, id="numeric-collection"),
    pytest.param([[]], id="list-chain"),
    *[pytest.param([{**{"scan_enable": "shift", "scan_in": "serial", "scan_out": "serial_out"},
                    role: value}], id=role + "-" + label)
      for role in ("scan_enable", "scan_in", "scan_out")
      for value, label in ((["shift"], "list"), ({"port": "shift"}, "object"),
                           (False, "boolean"), (1, "numeric"), (None, "null"), (" ", "blank"))],
])
def test_actual_eqy_adapter_rejects_malformed_scan_interfaces(tmp_path, chains):
    from flow_native_adapters import execute

    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L20_DFT_SCAN_TOPOLOGY.json").write_text(json.dumps({"fields": {
        "scan_chains": chains, "test_mode": {"functional_values": {"shift": 0}}}}))
    rtl = tmp_path / "unit.v"
    rtl.write_text("module unit(input a, output y); assign y=a; endmodule\n")
    result = execute(tmp_path, tmp_path / "work", {"adapter": "eqy"}, {},
                     state={"nl": str(rtl)}, config={"DESIGN_NAME": "unit",
                     "VERILOG_FILES": [str(rtl)], "LIB": {}})
    assert result["ran"] is False, result
    assert result["exit_code"] is None, result
    assert result["metrics"] == {}, result
    assert "EQY_SCAN_INTERFACE_INVALID" in result["detail"], result


@pytest.mark.parametrize("change", ["none", "serial", "logic"])
def test_actual_chip_eqy_conditions_the_core_facing_scan_pad(tmp_path, change):
    if not shutil.which("eqy"):
        pytest.skip("Native EQY is required")
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L20_DFT_SCAN_TOPOLOGY.json").write_text(json.dumps({"fields": {
        "scan_chains": [{"scan_enable": "shift", "scan_in": "serial", "scan_out": "serial_out"}],
        "test_mode": {"functional_values": {"shift": 0}}}}))
    preparation = tmp_path / "work/flow/chip/preparation.json"
    preparation.parent.mkdir(parents=True)
    preparation.write_text(json.dumps({"pads": {
        "pe": {"port": "shift", "core_pin": "Y"},
        "pi": {"port": "serial", "core_pin": "Y"},
        "po": {"port": "serial_out", "core_pin": "A"}}}))
    gold, gate, liberty, pads = [tmp_path / name for name in ("gold.v", "gate.v", "cells.lib", "pads.v")]
    pads.write_text("(* blackbox *) module INPAD(input PAD,output Y);endmodule\n"
                   "(* blackbox *) module OUTPAD(input A,output PAD);endmodule\n")
    wrapper = ("module unit(input a,shift,serial,output y,serial_out);wire ia,ie,ii,iy;\n"
        "INPAD pa(.PAD(a),.Y(ia)); OUTPAD py(.A(iy),.PAD(y));\n")
    gold.write_text(wrapper + "INPAD pe(.PAD(shift),.Y()); INPAD pi(.PAD(serial),.Y());\n"
        "OUTPAD po(.A(),.PAD(serial_out));assign iy=ia;endmodule\n")
    functional = {"none": "ia", "serial": "ia ^ ii", "logic": "~ia"}[change]
    gate.write_text(wrapper + "INPAD pe(.PAD(shift),.Y(ie)); INPAD pi(.PAD(serial),.Y(ii));\n"
        + f"OUTPAD po(.A(ia),.PAD(serial_out));assign iy=ie?ii:({functional});endmodule\n")
    liberty.write_text("library(neutral) {}\n")
    config = {"DESIGN_NAME": "unit", "VERILOG_FILES": [str(gold)], "DEFAULT_CORNER": "typical",
              "LIB": {"typical": [str(liberty)]}, "PAD_VERILOG_MODELS": [str(pads)]}
    result = eqy(tmp_path, tmp_path, {}, Commands(tmp_path), state={"nl": str(gate)}, config=config)
    assert "native_steps" in result, result
    rows = {row["name"]: row["status"] for row in result["native_steps"]}
    assert rows["Yosys.EQY.Core"] == ("PASS" if change == "none" else "FAIL"), result
    assert rows["Yosys.Wrapper"] == "PASS", result
    assert (result["metrics"].get("unproved_equivalence") == 0) is (change == "none"), result


@pytest.mark.parametrize("declared,change", [(0, "none"), (1, "none"), (0, "logic")])
def test_actual_chip_eqy_tie_never_hides_a_difference(tmp_path, declared, change):
    """The functional scan-enable tie (L20 test_mode.functional_values) is applied on both sides at the
    core-facing scan pad. Tied at the right level an equal chip proves; tied at the WRONG level, or with
    the functional logic changed, it must not."""
    if not shutil.which("eqy"):
        pytest.skip("Native EQY is required")
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L20_DFT_SCAN_TOPOLOGY.json").write_text(json.dumps({"fields": {
        "scan_chains": [{"scan_enable": "shift", "scan_in": "serial", "scan_out": "serial_out"}],
        "test_mode": {"functional_values": {"shift": declared}}}}))
    preparation = tmp_path / "work/flow/chip/preparation.json"
    preparation.parent.mkdir(parents=True)
    preparation.write_text(json.dumps({"pads": {
        "pe": {"port": "shift", "core_pin": "Y"},
        "pi": {"port": "serial", "core_pin": "Y"},
        "po": {"port": "serial_out", "core_pin": "A"}}}))
    gold, gate, liberty, pads = [tmp_path / name for name in ("gold.v", "gate.v", "cells.lib", "pads.v")]
    pads.write_text("(* blackbox *) module INPAD(input PAD,output Y);endmodule\n"
                   "(* blackbox *) module OUTPAD(input A,output PAD);endmodule\n")
    wrapper = ("module unit(input a,shift,serial,output y,serial_out);wire ia,ie,ii,iy;\n"
        "INPAD pa(.PAD(a),.Y(ia)); OUTPAD py(.A(iy),.PAD(y));\n")
    gold.write_text(wrapper + "INPAD pe(.PAD(shift),.Y()); INPAD pi(.PAD(serial),.Y());\n"
        "OUTPAD po(.A(),.PAD(serial_out));assign iy=ia;endmodule\n")
    functional = {"none": "ia", "logic": "~ia"}[change]
    # scan inserted the usual way: functional when the enable is 0
    gate.write_text(wrapper + "INPAD pe(.PAD(shift),.Y(ie)); INPAD pi(.PAD(serial),.Y(ii));\n"
        + f"OUTPAD po(.A(ia),.PAD(serial_out));assign iy=ie?ii:({functional});endmodule\n")
    liberty.write_text("library(neutral) {}\n")
    config = {"DESIGN_NAME": "unit", "VERILOG_FILES": [str(gold)], "DEFAULT_CORNER": "typical",
              "LIB": {"typical": [str(liberty)]}, "PAD_VERILOG_MODELS": [str(pads)]}
    result = eqy(tmp_path, tmp_path, {}, Commands(tmp_path), state={"nl": str(gate)}, config=config)
    rows = {row["name"]: row["status"] for row in result["native_steps"]}
    proven = declared == 0 and change == "none"
    assert rows["Yosys.EQY.Core"] == ("PASS" if proven else "FAIL"), result
    assert (result["metrics"].get("unproved_equivalence") == 0) is proven, result


def scan_eqy_subject(project, *, padded=False, mode=0, shared=False, change="none"):
    docs = project / "phase1/generated_docs"
    docs.mkdir(parents=True)
    output = "y" if shared else "serial_out"
    (docs / "L20_DFT_SCAN_TOPOLOGY.json").write_text(json.dumps({"fields": {
        "scan_chains": [{"scan_enable": "shift", "scan_in": "serial", "scan_out": output}],
        "test_mode": {"functional_values": {"shift": mode}}}}))
    gold, gate, liberty, pads = [project / name for name in ("gold.v", "gate.v", "cells.lib", "pads.v")]
    pads.write_text("(* blackbox *) module INPAD(input PAD,output Y);parameter DRIVE=1;endmodule\n"
                   "(* blackbox *) module OUTPAD(input A,output PAD);endmodule\n")
    source = "ia" if padded else "a"
    serial = "ii" if padded else "serial"
    enable = "ie" if padded else "shift"
    y = {"none": source, "serial": f"{source} ^ {serial}", "y": f"~{source}", "z": source}[change]
    z = source if change == "z" else f"~{source}"
    functional = f"({enable} == 1'b{mode}) ? ({y}) : {serial}"
    if padded:
        header = ("module unit(input a,shift,serial,output y,z"
            + ("" if shared else ",serial_out") + ");wire ia,ie,ii,iy,iz;\n"
            "INPAD pa(.PAD(a),.Y(ia));\nOUTPAD py(.A(iy),.PAD(y));\nOUTPAD pz(.A(iz),.PAD(z));\n")
        gold.write_text(header + "INPAD pe(.PAD(shift),.Y());\nINPAD pi(.PAD(serial),.Y());\n"
            + ("" if shared else "OUTPAD po(.A(),.PAD(serial_out));\n")
            + "assign iy=ia;assign iz=~ia;endmodule\n")
        gate.write_text(header + "INPAD pe(.PAD(shift),.Y(ie));\nINPAD pi(.PAD(serial),.Y(ii));\n"
            + ("" if shared else "OUTPAD po(.A(ia),.PAD(serial_out));\n")
            + f"assign iy={functional};assign iz={z};endmodule\n")
    else:
        unused = "module unused(input a);endmodule\n"
        gold.write_text("module unit(input a,output y,z);assign y=a;assign z=~a;endmodule\n" + unused)
        gate.write_text("module unit(input a,shift,serial,output y,z"
            + ("" if shared else ",serial_out") + ");\n"
            + f"assign y={functional};assign z={z};\n"
            + ("" if shared else "assign serial_out=a;\n") + "endmodule\n" + unused)
    liberty.write_text("library(neutral) {}\n")
    config = {"DESIGN_NAME": "unit", "VERILOG_FILES": [str(gold)], "DEFAULT_CORNER": "typical",
              "LIB": {"typical": [str(liberty)]}, "PAD_VERILOG_MODELS": [str(pads)]}
    preparation = {"pads": {"pe": {"port": "shift", "core_pin": "Y"},
                            "pi": {"port": "serial", "core_pin": "Y"},
                            "py" if shared else "po": {"port": output, "core_pin": "A"}}}
    return config, {"nl": str(gate)}, preparation


def write_scan_preparation(project, text):
    path = project / "work/flow/chip/preparation.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def run_scan_eqy(project, config, state, entry):
    directory = project / "proof"
    if entry == "direct":
        directory.mkdir()
        return eqy(project, directory, {}, Commands(directory), state=state, config=config)
    from flow_native_adapters import execute
    return execute(project, directory, {"adapter": "eqy"}, {"delivery_target": entry},
                   state=state, config=config)


@pytest.mark.parametrize("entry", ["direct", "ip_hardmacro", "shippable_gds"])
@pytest.mark.parametrize("retained", ["absent", "valid", "null", "null-pads", "null-entry", "invalid-json"])
def test_actual_eqy_current_core_ignores_retained_chip_preparation(tmp_path, entry, retained):
    if not shutil.which("eqy"):
        pytest.skip("Native EQY is required")
    config, state, preparation = scan_eqy_subject(tmp_path)
    if retained != "absent":
        text = {"valid": json.dumps(preparation), "null": "null", "null-pads": '{"pads":null}',
                "null-entry": '{"pads":{"pe":null}}', "invalid-json": "{"}[retained]
        write_scan_preparation(tmp_path, text)
    result = run_scan_eqy(tmp_path, config, state, entry)
    assert result["metrics"].get("unproved_equivalence") == 0, result
    assert all(row["status"] == "PASS" for row in result["native_steps"]), result


@pytest.mark.parametrize("entry", ["direct", "shippable_gds"])
@pytest.mark.parametrize("retained", ["valid", "null"])
def test_actual_core_with_an_unused_pad_instance_keeps_its_clean_result(tmp_path, entry, retained):
    if not shutil.which("eqy"):
        pytest.skip("Native EQY is required")
    results = []
    for arm in ("control", "retained"):
        project = tmp_path / arm
        project.mkdir()
        config, state, preparation = scan_eqy_subject(project)
        for path in (project / "gold.v", project / "gate.v"):
            path.write_text(path.read_text().replace("module unused(input a);",
                "module unused(input a);\nINPAD never_used(.PAD(a),.Y());"))
        if arm == "retained":
            write_scan_preparation(project, "null" if retained == "null" else json.dumps(preparation))
        result = run_scan_eqy(project, config, state, entry)
        assert result.get("native_steps", [{}])[0].get("status") == "PASS", result
        for step in result["native_steps"]:
            if step["name"].startswith("Yosys.EQY"):
                assert step.pop("logical_netlist") == str(project / "gate.v")
        results.append(result)
    assert results[0]["metrics"] == results[1]["metrics"]
    assert results[0]["native_steps"] == results[1]["native_steps"]


@pytest.mark.parametrize("entry", ["direct", "shippable_gds"])
@pytest.mark.parametrize("case", ["absent", "invalid-json", "null", "list", "no-pads", "null-pads",
    "list-pads", "null-entry", "string-entry", "wrong-instance", "wrong-pin", "wrong-direction", "wide-pin",
    "reused-terminal",
    *[role + "-" + issue for role in ("pe", "pi", "po")
      for issue in ("missing", "duplicate", "blank", "nonstring", "other-pad")]])
def test_actual_scan_wrapper_refuses_unusable_preparation(tmp_path, entry, case):
    if not shutil.which("eqy"):
        pytest.skip("Native EQY is required")
    config, state, preparation = scan_eqy_subject(tmp_path, padded=True)
    text = {"invalid-json": "{", "null": "null", "list": "[]", "no-pads": "{}",
            "null-pads": '{"pads":null}', "list-pads": '{"pads":[]}',
            "null-entry": '{"pads":{"pe":null}}', "string-entry": '{"pads":{"pe":"shift"}}'}.get(case)
    if case == "wrong-instance":
        preparation["pads"]["absent"] = preparation["pads"].pop("pe")
    elif case == "wrong-pin":
        preparation["pads"]["pe"]["core_pin"] = "absent"
    elif case == "wrong-direction":
        preparation["pads"]["pe"]["core_pin"] = "PAD"
    elif case == "wide-pin":
        pads = tmp_path / "pads.v"
        pads.write_text(pads.read_text().replace("output Y", "output [1:0] Y"))
    elif case == "reused-terminal":
        path = tmp_path / "phase1/generated_docs/L20_DFT_SCAN_TOPOLOGY.json"
        document = json.loads(path.read_text())
        document["fields"]["scan_chains"][0]["scan_in"] = "shift"
        path.write_text(json.dumps(document))
    elif case.startswith(("pe-", "pi-", "po-")):
        instance, issue = case.split("-", 1)
        pad = preparation["pads"][instance]
        if issue == "missing":
            del preparation["pads"][instance]
        elif issue == "duplicate":
            preparation["pads"]["duplicate"] = dict(pad)
        elif issue in {"blank", "nonstring"}:
            pad["core_pin"] = " " if issue == "blank" else 1
        else:
            preparation["pads"]["pa" if instance != "po" else "py"] = preparation["pads"].pop(instance)
    if case != "absent":
        write_scan_preparation(tmp_path, text if text is not None else json.dumps(preparation))
    result = run_scan_eqy(tmp_path, config, state, entry)
    assert "EQY_SCAN_PREPARATION_INVALID" in result["detail"], result
    assert result["metrics"] == {}, result
    assert not result.get("native_steps"), result
    assert not any(Path(path).name == "equivalence.eqy" for path in result["reports"])
    from flow_engine import ToolResult, evaluate, measure
    measured = measure([{"metric": "unproved_equivalence", "operator": "==", "limit": 0}],
                       result["metrics"], {}, {"always": True}, tmp_path)
    assert evaluate(ToolResult(**result), measured) == "NOT_MEASURED", result


def test_actual_functional_pad_wrapper_requires_scan_pad_mappings(tmp_path):
    if not shutil.which("eqy"):
        pytest.skip("Native EQY is required")
    config, state, _ = scan_eqy_subject(tmp_path)
    for path in (tmp_path / "gold.v", tmp_path / "gate.v"):
        text = path.read_text().replace("output y,z", "output fy,z").replace("assign y=", "assign fy=")
        path.write_text(text.replace("endmodule\n", "OUTPAD py(.A(fy),.PAD(y));endmodule\n", 1)
                        .replace("output fy,z", "output y,z"))
    write_scan_preparation(tmp_path, json.dumps({"pads": {"py": {"port": "y", "core_pin": "A"}}}))
    result = run_scan_eqy(tmp_path, config, state, "shippable_gds")
    assert "EQY_SCAN_PREPARATION_INVALID" in result["detail"], result
    assert result["metrics"] == {}, result
    assert not result.get("native_steps"), result


@pytest.mark.parametrize("entry", ["direct", "shippable_gds"])
@pytest.mark.parametrize("retained", ["absent", "unmapped", "null"])
@pytest.mark.parametrize("use", ["SIGNAL", ""], ids=["signal", "unstated-use"])
def test_actual_inout_signal_wrapper_requires_scan_preparation(tmp_path, entry, retained, use):
    if not shutil.which("eqy"):
        pytest.skip("Native EQY is required")
    config, state, preparation = scan_eqy_subject(tmp_path)
    for path in (tmp_path / "gold.v", tmp_path / "gate.v"):
        text = path.read_text().replace(",output", ",inout pad,output", 1)
        path.write_text(text.replace("endmodule\n", "\nINOUTPAD io(.P(pad));\nendmodule\n", 1))
    models = tmp_path / "pads.v"
    models.write_text(models.read_text() + "(* blackbox *) module INOUTPAD(inout P);endmodule\n")
    lef = tmp_path / "pads.lef"
    lef.write_text("MACRO INOUTPAD\n CLASS PAD INOUT ;\n PIN P\n DIRECTION INOUT ;\n"
                   + (" USE SIGNAL ;\n" if use else "") + " END P\nEND INOUTPAD\n")
    config["PAD_LEFS"] = [str(lef)]
    if retained != "absent":
        write_scan_preparation(tmp_path, "null" if retained == "null" else json.dumps(preparation))
    result = run_scan_eqy(tmp_path, config, state, entry)
    assert "EQY_SCAN_PREPARATION_INVALID" in result["detail"], result
    assert result["metrics"] == {}, result
    assert not result.get("native_steps"), result


@pytest.mark.parametrize("entry,padded", [("direct", False), ("ip_hardmacro", False),
                                          ("direct", True), ("shippable_gds", True)])
@pytest.mark.parametrize("mode", [0, 1])
@pytest.mark.parametrize("shared", [False, True])
@pytest.mark.parametrize("change", ["none", "serial", "y", "z"])
def test_actual_scan_eqy_preserves_both_functional_outputs(tmp_path, entry, padded, mode, shared, change):
    if not shutil.which("eqy"):
        pytest.skip("Native EQY is required")
    config, state, preparation = scan_eqy_subject(tmp_path, padded=padded, mode=mode, shared=shared, change=change)
    if padded:
        write_scan_preparation(tmp_path, json.dumps(preparation))
    result = run_scan_eqy(tmp_path, config, state, entry)
    rows = {row["name"]: row["status"] for row in result.get("native_steps", [])}
    assert rows["Yosys.EQY.Core" if padded else "Yosys.EQY"] == ("PASS" if change == "none" else "FAIL"), result
    assert (result["metrics"].get("unproved_equivalence") == 0) is (change == "none"), result
    script = next(Path(path) for path in result["reports"] if Path(path).name == "equivalence.eqy")
    assert "serial" in (script.parent / "scratch/gold.ids").read_text()
    if padded:
        assert rows["Yosys.Wrapper"] == "PASS", result


@pytest.mark.parametrize("entry", ["direct", "shippable_gds"])
@pytest.mark.parametrize("change", ["gold-connection", "gate-connection", "parameter", "instance"])
def test_actual_scan_eqy_retains_independent_wrapper_failures(tmp_path, entry, change):
    if not shutil.which("eqy"):
        pytest.skip("Native EQY is required")
    config, state, preparation = scan_eqy_subject(tmp_path, padded=True)
    write_scan_preparation(tmp_path, json.dumps(preparation))
    path = tmp_path / ("gold.v" if change == "gold-connection" else "gate.v")
    text = path.read_text()
    if change.endswith("connection"):
        text = text.replace("pe(.PAD(shift)", "pe(.PAD(a)")
    elif change == "parameter":
        text = text.replace("INPAD pe(", "INPAD #(.DRIVE(2)) pe(")
    else:
        text = text.replace("endmodule", "INPAD extra(.PAD(a),.Y());endmodule", 1)
    path.write_text(text)
    result = run_scan_eqy(tmp_path, config, state, entry)
    rows = {row["name"]: row["status"] for row in result.get("native_steps", [])}
    assert "Yosys.EQY.Core" in rows, result
    if change == "parameter":
        assert rows["Yosys.EQY.Core"] == "PASS", result
    assert rows["Yosys.Wrapper"] == ("PASS" if change.endswith("connection") else "FAIL"), result
    if change.endswith("connection"):
        assert rows["Yosys.EQY.Core"] == "FAIL", result
    assert result["metrics"]["unproved_equivalence"] > 0, result


def test_actual_eqy_rejects_a_signal_wrapper_on_an_explicit_hard_macro_route(tmp_path):
    if not shutil.which("eqy"):
        pytest.skip("Native EQY is required")
    config, state, preparation = scan_eqy_subject(tmp_path, padded=True)
    write_scan_preparation(tmp_path, json.dumps(preparation))
    result = run_scan_eqy(tmp_path, config, state, "ip_hardmacro")
    assert "EQY_SCAN_PREPARATION_INVALID" in result["detail"], result
    assert result["metrics"] == {}, result
    assert not result.get("native_steps"), result


@pytest.mark.parametrize("retained", ["absent", "valid", "null", "invalid-json"])
def test_actual_scan_eqy_keeps_unconnected_power_ports_as_arbitrary_inputs(tmp_path, retained):
    if not shutil.which("eqy"):
        pytest.skip("Native EQY is required")
    docs = tmp_path / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L20_DFT_SCAN_TOPOLOGY.json").write_text(json.dumps({"fields": {
        "scan_chains": [{"scan_enable": "shift", "scan_in": "serial", "scan_out": "serial_out"}],
        "test_mode": {"functional_values": {"shift": 0}}}}))
    if retained != "absent":
        write_scan_preparation(tmp_path, {"valid": '{"pads":{"pe":{"port":"shift","core_pin":"Y"}}}',
                                         "null": "null", "invalid-json": "{"}[retained])
    gold, gate, liberty, pads, lef = [tmp_path / name for name in
                                     ("gold.v", "gate.v", "cells.lib", "pads.v", "pads.lef")]
    gold.write_text("module unit(input a,inout power,output y);\n"
                    "POWERPAD supply(.P(power));\nassign y=a;endmodule\n")
    gate.write_text("module unit(input a,shift,serial,inout power,output y,serial_out);"
                    "assign y=shift?serial:a;assign serial_out=a;endmodule\n")
    liberty.write_text("library(neutral) {}\n")
    pads.write_text("(* blackbox *) module POWERPAD(inout P);endmodule\n")
    lef.write_text("MACRO POWERPAD\n CLASS PAD POWER ;\n PIN P\n"
                   " DIRECTION INOUT ;\n USE POWER ;\n END P\nEND POWERPAD\n")
    config = {"DESIGN_NAME": "unit", "VERILOG_FILES": [str(gold)], "DEFAULT_CORNER": "typical",
              "LIB": {"typical": [str(liberty)]}, "PAD_VERILOG_MODELS": [str(pads)],
              "PAD_LEFS": [str(lef)]}
    result = eqy(tmp_path, tmp_path, {}, Commands(tmp_path), state={"nl": str(gate)}, config=config)
    assert "native_steps" in result, result
    rows = {row["name"]: row["status"] for row in result["native_steps"]}
    assert rows["Yosys.EQY.Core"] == "PASS", result
    assert rows["Yosys.Wrapper"] == "FAIL", result
    assert result["metrics"]["unproved_equivalence"] > 0, result


def test_ambiguous_reset_declarations_do_not_invent_a_boundary(tmp_path):
    reset_docs(tmp_path)
    assert reset_boundary(tmp_path) == (("clk", "posedge"), ("rst_n", "active_low"))
    (tmp_path / "phase1/generated_docs/L9_INTEGRATION_SPEC.json").write_text(json.dumps({
        "resets": [{"name": "rst_n", "polarity": "active_high"}]}))
    assert reset_boundary(tmp_path) is None


def test_reset_domain_alias_does_not_merge_distinct_source_pins(tmp_path):
    reset_docs(tmp_path)
    docs = tmp_path / "phase1/generated_docs"
    path = docs / "L8_TIMING_WAVEFORM.json"
    document = json.loads(path.read_text())
    document["clock_and_reset_waveform"]["resets"][0].update(name="reset_domain", source_pin="rst_n")
    path.write_text(json.dumps(document))
    (docs / "L9_INTEGRATION_SPEC.json").write_text(json.dumps({"reset_domains": [
        {"name": "reset_domain", "source_pin": "other_reset", "polarity": "active_low"}]}))
    assert reset_boundary(tmp_path) is None


@pytest.mark.parametrize("different", [False, True])
@pytest.mark.parametrize("domain_alias", [False, True])
def test_actual_eqy_uses_documented_reset_state(tmp_path, different, domain_alias):
    if not shutil.which("eqy"):
        pytest.skip("Native EQY is required")
    reset_docs(tmp_path)
    if domain_alias:
        docs = tmp_path / "phase1/generated_docs"
        path = docs / "L8_TIMING_WAVEFORM.json"
        document = json.loads(path.read_text())
        document["clock_and_reset_waveform"]["resets"][0].update(name="reset_domain", source_pin="rst_n")
        path.write_text(json.dumps(document))
        (docs / "L9_INTEGRATION_SPEC.json").write_text(json.dumps({"reset_domains": [
            {"name": "rst_n", "source_pin": "rst_n", "polarity": "active_low"}]}))
    gold, gate, liberty = [tmp_path / name for name in ("gold.v", "gate.v", "cells.lib")]
    gold.write_text("module unit(input clk, rst_n, a, output reg q);\n"
                   "always @(posedge clk) if(!rst_n) q<=1; else q<=a; endmodule\n")
    value = "~a" if different else "a"
    gate.write_text("module unit(input clk, rst_n, a, output wire q);\n"
                   "reg inverted; assign q=~inverted;\n"
                   f"always @(posedge clk) if(!rst_n) inverted<=0; else inverted<=~({value}); endmodule\n")
    liberty.write_text("library(neutral) {}\n")
    config = {"DESIGN_NAME": "unit", "VERILOG_FILES": [str(gold)],
              "DEFAULT_CORNER": "typical", "LIB": {"typical": [str(liberty)]}}
    result = eqy(tmp_path, tmp_path, {}, Commands(tmp_path), state={"nl": str(gate)}, config=config)
    assert result["metrics"].get("unproved_equivalence") == int(different), result
    assert result["native_steps"][0]["status"] == ("FAIL" if different else "PASS"), result


@pytest.mark.parametrize("different", [False, True])
@pytest.mark.parametrize("physical", [None, "CORE SPACER", "CORE WELLTAP"])
def test_actual_eqy_detects_unequal_logic(tmp_path, different, physical):
    if not shutil.which("eqy"):
        pytest.skip("Native EQY is required")
    gold, gate, liberty = [tmp_path / name for name in ("gold.v", "gate.v", "cells.lib")]
    gold.write_text("module unit(input a, b, output y); assign y = a ^ b; endmodule\n")
    operation = "&" if different else "^"
    gate.write_text(f"module unit(input a, b, output y); assign y = a {operation} b; endmodule\n")
    liberty.write_text("library(neutral) {}\n")
    config = {"DESIGN_NAME": "unit", "VERILOG_FILES": [str(gold)],
              "DEFAULT_CORNER": "typical", "LIB": {"typical": [str(liberty)]}}
    if physical:
        gate.write_text(gate.read_text().replace("endmodule", "\nFRAME frame();\nendmodule"))
        lef = tmp_path / "cells.lef"
        lef.write_text(f"MACRO FRAME\n CLASS {physical} ;\nEND FRAME\n")
        config["CELL_LEFS"] = {"typical": [str(lef)]}
    result = eqy(tmp_path, tmp_path, {"metric": "final_lec_unproved"}, Commands(tmp_path),
                 state={"nl": str(gate)}, config=config)
    assert result["ran"], result
    assert result["metrics"]["unproved_equivalence"] == int(different), result
    assert result["metrics"]["final_lec_unproved"] == int(different), result
    assert result["native_steps"][0]["status"] == ("FAIL" if different else "PASS"), result
    assert not (tmp_path / "result.json").exists()


@pytest.mark.parametrize("master", ["tie_high", "my_filler_ctrl_logic"])
@pytest.mark.parametrize("different", [False, True])
def test_actual_eqy_preserves_functional_cells_in_the_native_netlist(tmp_path, master, different):
    if not shutil.which("eqy"):
        pytest.skip("Native EQY is required")
    gold, gate, liberty, model, lef = [
        tmp_path / name for name in ("gold.v", "gate.v", "cells.lib", "model.v", "cells.lef")]
    gold.write_text("module unit(input a, output y); assign y = a | 1'b1; endmodule\n")
    gate.write_text(f"module unit(input a, output y);\n"
                    f"  wire constant;\n  {master} u_logic (.Y(constant));\n"
                    "  assign y = a | constant;\nendmodule\n")
    level = int(not different)
    model.write_text(f"module {master}(output Y); assign Y = 1'b{level}; endmodule\n")
    liberty.write_text("library(neutral) {}\n")
    lef.write_text(f"MACRO {master}\n CLASS CORE ;\nEND {master}\n")
    config = {"DESIGN_NAME": "unit", "VERILOG_FILES": [str(gold)],
              "DEFAULT_CORNER": "typical", "LIB": {"typical": [str(liberty)]},
              "CELL_LEFS": {"typical": [str(lef)]},
              "EXTRA_VERILOG_MODELS": [str(model)]}
    commands = Commands(tmp_path)
    result = eqy(tmp_path, tmp_path, {"metric": "final_lec_unproved"}, commands,
                 state={"nl": str(gate)}, config=config)
    reports = [Path(item["log"]) for item in commands.records]
    reports.extend(tmp_path.glob("scratch/*.log"))
    diagnostic = "\n".join(f"{path.name}:\n{path.read_text()[-4000:]}"
                           for path in reports if path.is_file())
    assert result["native_steps"][0]["status"] == ("FAIL" if different else "PASS"), diagnostic
    assert result["metrics"]["final_lec_unproved"] == int(different), result


def test_actual_eqy_undecided_strategy_is_not_a_design_failure(tmp_path):
    if not shutil.which("eqy"):
        pytest.skip("Native EQY is required")
    reset_docs(tmp_path)
    gold, gate, liberty = [tmp_path / name for name in ("gold.v", "gate.v", "cells.lib")]
    for path, state, tap in ((gold, "gold_delay", 4), (gate, "gate_delay", 5)):
        path.write_text("module unit(input clk,rst_n,a,output q);\n"
            f"reg [5:0] {state}; always @(posedge clk) if(!rst_n) {state}<=0; "
            f"else {state} <= {{{state}[4:0],a}}; assign q={state}[{tap}];\nendmodule\n")
    liberty.write_text("library(neutral) {}\n")

    class OneFrame(Commands):
        def run(self, argv, cwd=None):
            if argv[0] == "eqy":
                script = Path(argv[-1])
                script.write_text(script.read_text().split("[strategy pdr]", 1)[0].replace("depth 5", "depth 1"))
            return super().run(argv, cwd)

    config = {"DESIGN_NAME": "unit", "VERILOG_FILES": [str(gold)],
              "DEFAULT_CORNER": "typical", "LIB": {"typical": [str(liberty)]}}
    result = eqy(tmp_path, tmp_path, {}, OneFrame(tmp_path), state={"nl": str(gate)}, config=config)
    assert result["native_steps"][0]["status"] == "FAIL", result
    assert result["metrics"]["unproved_equivalence"] > 0, result
    assert "UNKNOWN" in result["detail"], result


def test_actual_eqy_native_strategy_timeout_is_unmeasured(tmp_path, monkeypatch):
    if not shutil.which("eqy"):
        pytest.skip("Native EQY is required")
    import librelane_eqy

    original_script = librelane_eqy.eqy_script

    def timed_script(*args, **kwargs):
        kwargs["timeout"] = 1
        return original_script(*args, **kwargs)

    monkeypatch.setattr(librelane_eqy, "eqy_script", timed_script)
    gold, gate, liberty = [tmp_path / name for name in ("gold.v", "gate.v", "cells.lib")]
    gold.write_text("module unit(input [19:0] a,b,output [39:0] y); assign y=a*b; endmodule\n")
    gate.write_text("module unit(input [19:0] a,b,output reg [39:0] y); integer i; "
                   "always @* begin y=0; for(i=0;i<20;i=i+1) "
                   "if(b[i]) y=y+({20'b0,a}<<i); end endmodule\n")
    liberty.write_text("library(neutral) {}\n")
    config = {"DESIGN_NAME": "unit", "VERILOG_FILES": [str(gold)],
              "DEFAULT_CORNER": "typical", "LIB": {"typical": [str(liberty)]}}
    result = eqy(tmp_path, tmp_path, {}, Commands(tmp_path), state={"nl": str(gate)}, config=config)
    assert result["native_steps"][0]["status"] == "NOT_MEASURED", result
    assert not result["metrics"], result
    assert (tmp_path / "equivalence.eqy").read_text().count("timeout 1\n") == 3
    statuses = list((tmp_path / "scratch/strategies").glob("*/*/status"))
    assert any(path.read_text().strip() == "TIMEOUT" for path in statuses)



@pytest.mark.parametrize("model_key", ["PAD_LIBS", "EXTRA_LIBS", "PAD_VERILOG_MODELS", "EXTRA_VERILOG_MODELS", "LIBERTY_SIBLING", "SIMULATION_DIRECTIVES"])
@pytest.mark.parametrize("different", [False, True])
def test_eqy_preserves_chip_ports_and_declared_external_logic(tmp_path, model_key, different):
    if not shutil.which("eqy"):
        pytest.skip("Native EQY is required")
    gold, gate, core = [tmp_path / name for name in ("gold.v", "gate.v", "core.lib")]
    gold.write_text("module unit(input a, output y, output vss);\nwire x;\n"
        "PADIN input_cell(.PAD(a),.Y(x));\nPADGND supply_cell(.GND(vss));\nassign y=x; endmodule\n")
    gate.write_text(gold.read_text().replace("assign y=x", "assign y=~x" if different else "assign y=x"))
    core.write_text("library(neutral) {}\n")
    config = {"DESIGN_NAME": "unit", "VERILOG_FILES": [str(gold)],
              "DEFAULT_CORNER": "typical", "LIB": {"typical": [str(core)]}}
    if model_key.endswith("LIBS") or model_key == "LIBERTY_SIBLING":
        model = tmp_path / "external.lib"
        model.write_text('library(external) {cell(PADIN) {pin(PAD) {direction:input;}'
            'pin(Y) {direction:output; function:"PAD";}} '
            'cell(PADGND) {pin(GND) {direction:output; function:"0";}}}\n')
        if model_key == "LIBERTY_SIBLING":
            directory = tmp_path / "pdk/lib"
            directory.mkdir(parents=True)
            moved = directory / model.name
            moved.write_text(model.read_text())
            model.unlink()
            model = moved
            models = tmp_path / "pdk/verilog"
            models.mkdir()
            (models / "models.v").write_text("module PADIN(input PAD,output Y); assign Y=PAD; endmodule\n"
                                            "module PADGND(output GND); assign GND=0; endmodule\n")
        config["PAD_LIBS" if model_key == "LIBERTY_SIBLING" else model_key] = (
            {"typical": [str(model)]} if model_key == "PAD_LIBS" else [str(model)])
    else:
        declared, model = tmp_path / "blackbox.v", tmp_path / "external_models.v"
        declared.write_text("(* blackbox *) module PADIN(input PAD, output Y); endmodule\n"
                           "(* blackbox *) module PADGND(output GND); endmodule\n")
        model.write_text("module PADIN(input PAD,output Y); assign Y=PAD; endmodule\n"
                         "module PADGND(output GND); assign GND=0; endmodule\n")
        if model_key == "SIMULATION_DIRECTIVES":
            model.write_text("`suppress_faults\n`enable_portfaults\n`delay_mode_path\n" + model.read_text())
        config["PAD_VERILOG_MODELS" if model_key == "SIMULATION_DIRECTIVES" else model_key] = [str(declared)]
    result = eqy(tmp_path, tmp_path, {}, Commands(tmp_path), state={"nl": str(gate)}, config=config)
    assert result["metrics"].get("unproved_equivalence") == int(different), result
    assert result["native_steps"][0]["status"] == ("FAIL" if different else "PASS"), result
    for side in ("gold", "gate"):
        ports = json.loads((tmp_path / f"{side}.before-normalization.json").read_text())["modules"]["unit"]["ports"]
        assert set(ports) == {"a", "y", "vss"}


def test_eqy_missing_external_model_stays_unmeasured(tmp_path):
    if not shutil.which("eqy"):
        pytest.skip("Native EQY is required")
    gold, gate, core = [tmp_path / name for name in ("gold.v", "gate.v", "core.lib")]
    gold.write_text("module unit(input a, output y); PADIN input_cell(.PAD(a),.Y(y)); endmodule\n")
    gate.write_text(gold.read_text())
    core.write_text("library(neutral) {}\n")
    config = {"DESIGN_NAME": "unit", "VERILOG_FILES": [str(gold)],
              "DEFAULT_CORNER": "typical", "LIB": {"typical": [str(core)]}}
    result = eqy(tmp_path, tmp_path, {}, Commands(tmp_path), state={"nl": str(gate)}, config=config)
    assert result["native_steps"][0]["status"] == "NOT_MEASURED", result
    assert not result["metrics"]


def test_eqy_core_uses_real_pdk_defaults_without_unused_io_models(tmp_path):
    if not shutil.which("eqy"):
        pytest.skip("Native EQY is required")
    pytest.importorskip("librelane")
    from librelane.flows import Flow
    gold = tmp_path / "gold.v"
    gold.write_text("module unit(input a, output y); assign y=a; endmodule\n")
    flow = Flow.factory.get("Classic")({"DESIGN_NAME": "unit", "PDK": "sky130A",
        "VERILOG_FILES": [str(gold)]}, design_dir=str(tmp_path))
    config = flow.config.to_raw_dict()
    assert config["PAD_LIBS"], "The real optional PDK IO defaults must be present in this control"
    result = eqy(tmp_path, tmp_path, {}, Commands(tmp_path), state={"nl": str(gold)}, config=config)
    assert result["native_steps"][0]["status"] == "PASS", result
    assert result["metrics"]["unproved_equivalence"] == 0
    script = (tmp_path / "equivalence.eqy").read_text()
    for paths in config["PAD_LIBS"].values():
        for path in paths:
            assert str(path) not in script


def test_eqy_reports_native_witness_interpreter_failure(tmp_path, monkeypatch):
    gold, core, witness = [tmp_path / name for name in ("gold.v", "core.lib", "yosys-witness")]
    gold.write_text("module unit(input a,output y);assign y=a;endmodule\n")
    core.write_text("library(neutral) {}\n")
    witness.write_text("#!/usr/bin/env python3\n")
    monkeypatch.setattr(shutil, "which", lambda name: str(witness))
    exists = Path.exists
    monkeypatch.setattr(Path, "exists", lambda path: False if str(path) == "/usr/bin/env" else exists(path))

    class NativeFailure(Commands):
        def run(self, argv, cwd=None):
            if str(argv[0]) == "yosys":
                return None  # the clock-structure probe is not under test here
            scratch = tmp_path / "scratch"
            scratch.mkdir()
            partition(scratch, "unit", "UNKNOWN")
            log = scratch / "strategies/unit/pdr/unit/logfile.txt"
            log.parent.mkdir(parents=True)
            log.write_text("yosys-witness: /usr/bin/env: bad interpreter: No such file or directory\n")
            self.records.append({"command": list(map(str, argv)), "exit_code": 1, "log": str(log)})
            return subprocess.CompletedProcess(argv, 1, "", "")

    config = {"DESIGN_NAME": "unit", "VERILOG_FILES": [str(gold)],
              "DEFAULT_CORNER": "typical", "LIB": {"typical": [str(core)]}}
    result = eqy(tmp_path, tmp_path, {}, NativeFailure(tmp_path), state={"nl": str(gold)}, config=config)
    assert not result["metrics"] and result["exit_code"] == 1
    assert "yosys-witness cannot execute" in result["detail"] and "/usr/bin/env" in result["detail"]


@pytest.mark.parametrize("change", ["none", "unused_models", "renamed_core_ports", "open_pad_pins", "unknown_core",
    "inline_unknown_core", "inline_z_core", "inline_undriven_core", "core", "core_pin", "terminal", "instance", "type",
    "direct_output", "direct_bad_output", "direct_unknown_output", "physical_corner", "physical_spacer",
    "physical_core_spacer", "physical_welltap", "welltap_with_rewire", "welltap_with_core",
    "unclassified_physical", "functional_filler_name", "physical_with_rewire"])
@pytest.mark.parametrize("package_output", [False, True])
@pytest.mark.parametrize("logical_pad_ports", [False, True])
def test_chip_eqy_separates_pad_wrapper_from_resettable_core(tmp_path, change, package_output, logical_pad_ports):
    if not shutil.which("eqy"):
        pytest.skip("Native EQY is required")
    reset_docs(tmp_path)
    core, gold, gate, cells = [tmp_path / name for name in
                              ("core.v", "wrapper.v", "gate.v", "cells.lib")]
    models = tmp_path / "models"
    models.mkdir()
    pads = models / "pads.v"
    core.write_text("module core(input clk,rst_n,a,output reg q);\n"
                    "always @(posedge clk) if(!rst_n) q<=1; else q<=a;\nendmodule\n")
    wrapper = ("module unit(inout clk,rst_n,a,q);\nwire ic,ir,ia,oq;\n"
               "INPAD pclk(.PAD(clk),.Y(ic));\nINPAD prst(.PAD(rst_n),.Y(ir));\n"
               "INPAD pa(.PAD(a),.Y(ia));\nOUTPAD pq(.A(oq),.PAD(q));\n")
    if package_output:
        wrapper = wrapper.replace("inout clk,rst_n,a,q", "input clk,rst_n,a,output q")
    if change in {"direct_output", "direct_bad_output", "direct_unknown_output"}:
        wrapper = wrapper.replace(");", ",output monitor);", 1)
    gold.write_text(wrapper + "core u_core(.clk(ic),.rst_n(ir),.a(ia),.q(oq));\nendmodule\n")
    if change == "renamed_core_ports":
        core.write_text(core.read_text().replace("clk", "core_clk").replace("rst_n", "core_rst_n"))
        gold.write_text(gold.read_text().replace(".clk(", ".core_clk(").replace(".rst_n(", ".core_rst_n("))
    behavior = "~ia" if change in {"core", "welltap_with_core"} else "ir" if change == "core_pin" else "ia"
    implemented = (wrapper + "reg state;\nassign oq=state;\n"
                   f"always @(posedge ic) if(!ir)state<=1;else state<={behavior};\nendmodule\n")
    if change == "terminal":
        implemented = implemented.replace(".PAD(a)", ".PAD(rst_n)")
    elif change == "instance":
        implemented = implemented.replace("INPAD pa(", "INPAD renamed(")
    elif change == "type":
        implemented = implemented.replace("INPAD pa(", "INPAD_ALT pa(")
    gate.write_text(implemented)
    if change in {"direct_output", "direct_bad_output", "direct_unknown_output"}:
        gold_value = "1'bx" if change == "direct_unknown_output" else "oq"
        gate_value = "~oq" if change == "direct_bad_output" else gold_value
        gold.write_text(gold.read_text().replace("endmodule", f"assign monitor={gold_value};\nendmodule"))
        gate.write_text(gate.read_text().replace("endmodule", f"assign monitor={gate_value};\nendmodule"))
    if change == "unknown_core":
        core.write_text("module core(input clk,rst_n,a,output q); assign q=1'bx; endmodule\n")
        gate.write_text(wrapper + "assign oq=1'bx;\nendmodule\n")
    elif change in {"inline_unknown_core", "inline_z_core", "inline_undriven_core"}:
        assignment = {"inline_unknown_core": "assign oq=1'bx;\n", "inline_z_core": "assign oq=1'bz;\n"}.get(change, "")
        gold.write_text(wrapper + assignment + "endmodule\n")
        gate.write_text(gold.read_text())
    cells.write_text("library(neutral) {}\n")
    pads.write_text("(* blackbox *)\nmodule INPAD(inout PAD,output Y); endmodule\n"
                    "(* blackbox *)\nmodule INPAD_ALT(inout PAD,output Y); endmodule\n"
                    "(* blackbox *)\nmodule OUTPAD(input A,inout PAD); endmodule\n")
    if change == "open_pad_pins":
        pads.write_text(pads.read_text().replace("inout PAD", "inout UNUSED,inout PAD"))
    if change == "unused_models":
        (models / "functional.v").write_text(
            "module INPAD(inout PAD,output Y); assign Y=PAD; endmodule\n"
            "module INPAD_ALT(inout PAD,output Y); assign Y=PAD; endmodule\n"
            "module OUTPAD(input A,inout PAD); assign PAD=A; endmodule\n"
            "module UNUSED(inout A,Y); rnmos (Y,A,1'b1); endmodule\n")
    if logical_pad_ports:
        pads.write_text(pads.read_text().replace("INPAD(inout PAD", "INPAD(input PAD")
            .replace("INPAD_ALT(inout PAD", "INPAD_ALT(input PAD")
            .replace("OUTPAD(input A,inout PAD", "OUTPAD(input A,output PAD"))
    physical = {"physical_corner": "ENDCAP TOPRIGHT", "physical_spacer": "PAD SPACER",
                "physical_core_spacer": "CORE SPACER", "physical_welltap": "CORE WELLTAP",
                "welltap_with_rewire": "CORE WELLTAP", "welltap_with_core": "CORE WELLTAP",
                "unclassified_physical": "PAD INOUT",
                "functional_filler_name": "PAD INPUT", "physical_with_rewire": "PAD SPACER"}
    if change in physical:
        lef = models / "cells.lef"
        lef.write_text(f"MACRO FRAME\n CLASS {physical[change]} ;\nEND FRAME\n")
        if change == "functional_filler_name":
            pads.write_text(pads.read_text() + "module FRAME(input D,output Y); assign Y=~D; endmodule\n")
            instance = "FRAME filler_corner(.D(a),.Y(unused_signal));"
        else:
            pads.write_text(pads.read_text() + "module FRAME(inout VDD,VSS); endmodule\n")
            instance = "FRAME inserted(.VDD(clk),.VSS(rst_n));"
        gate.write_text(gate.read_text().replace("endmodule", instance + "\nendmodule"))
        if change in {"physical_with_rewire", "welltap_with_rewire"}:
            gate.write_text(gate.read_text().replace(".PAD(a)", ".PAD(rst_n)"))
    config = {"DESIGN_NAME": "unit", "VERILOG_FILES": [str(core), str(gold)],
              "DEFAULT_CORNER": "typical", "LIB": {"typical": [str(cells)]},
              "PAD_VERILOG_MODELS": [str(pads)]}
    if change in physical:
        config["PAD_LEFS"] = [str(lef)]
    result = eqy(tmp_path, tmp_path, {}, Commands(tmp_path), state={"nl": str(gate)}, config=config)
    rows = {row["name"]: row["status"] for row in result.get("native_steps", [])}
    wrapper_failures = {"terminal", "instance", "type", "direct_bad_output", "unclassified_physical",
                        "functional_filler_name", "physical_with_rewire", "welltap_with_rewire"}
    if logical_pad_ports and package_output:
        wrapper_failures -= {"terminal", "physical_with_rewire", "welltap_with_rewire"}
    assert rows.get("Yosys.Wrapper") == ("FAIL" if change in wrapper_failures else "PASS"), result
    if logical_pad_ports and package_output and change in {"terminal", "physical_with_rewire", "welltap_with_rewire"}:
        assert rows.get("Yosys.EQY.Core") == "FAIL", result
    if change in {"none", "unused_models", "renamed_core_ports", "open_pad_pins", "core", "core_pin", "direct_output",
                  "direct_bad_output", "physical_welltap", "welltap_with_core"}:
        assert rows.get("Yosys.EQY.Core") == ("FAIL" if change in {"core", "core_pin", "direct_bad_output", "welltap_with_core"} else "PASS"), result
    if change in {"unknown_core", "inline_unknown_core", "inline_z_core", "inline_undriven_core", "direct_unknown_output"}:
        assert rows.get("Yosys.EQY.Core") == "PASS" and result["exit_code"] == 0, result
        assert result["metrics"]["unproved_equivalence"] == 0, result
    elif change in {"none", "unused_models", "renamed_core_ports", "open_pad_pins", "direct_output",
                    "physical_corner", "physical_spacer", "physical_core_spacer", "physical_welltap"}:
        assert result["metrics"]["unproved_equivalence"] == 0, result
    else:
        assert result["metrics"].get("unproved_equivalence", 0) > 0, result
    for side in ("gold", "gate"):
        module = json.loads((tmp_path / "core" / (side + ".json")).read_text())["modules"]["unit"]
        assert not any(cell["type"] in {"INPAD", "INPAD_ALT", "OUTPAD"} for cell in module["cells"].values())



@pytest.mark.parametrize("change", ["none", "core", "signal", "rail", "missing_pad", "no_power_view", "rail_logic",
                                    "rail_state", "paired_rail_state", "power_view_welltap"])
@pytest.mark.parametrize("slang", [False, True])
def test_chip_eqy_uses_native_power_view_and_keeps_supply_checks(tmp_path, change, slang):
    if not shutil.which("eqy"):
        pytest.skip("Native EQY is required")
    if slang and not shutil.which("slang"):
        pytest.skip("Native Slang is required")
    models, gold, gate, power, liberty, lef = [tmp_path / name for name in
        ("pads.v", "gold.v", "gate.v", "power.v", "cells.lib", "pads.lef")]
    models.write_text("(* blackbox *) module INPAD(input PAD,PD,PU,output Y,inout VP,VN); endmodule\n"
        "(* blackbox *) module OUTPAD(input A,output PAD,inout VP,VN); endmodule\n"
        "(* blackbox *) module SUPPLY(inout VP,VN); endmodule\n")
    liberty.write_text('library(neutral) {\ncell(TIELOW) {pin(Y) {direction: output; function: "0";}}\n'
        'cell(TIEHIGH) {pin(Y) {direction: output; function: "1";}}\n'
        'cell(BUF) {pin(A) {direction: input;} pin(Y) {direction: output; function: "A";}}\n}\n')
    lef.write_text("\n".join(f"MACRO {master}\n CLASS {'PAD INOUT' if master in {'INPAD', 'OUTPAD', 'SUPPLY'} else 'CORE'} ;\n"
        " PIN VP\n  DIRECTION INOUT ;\n  USE POWER ;\n END VP\n"
        " PIN VN\n  DIRECTION INOUT ;\n  USE GROUND ;\n END VN\n"
        f"END {master}\n" for master in ("INPAD", "OUTPAD", "SUPPLY", "TIELOW", "TIEHIGH", "BUF"))
        + "MACRO TAP\n CLASS CORE WELLTAP ;\n PIN VP\n  DIRECTION INOUT ;\n  USE POWER ;\n END VP\n"
        " PIN VN\n  DIRECTION INOUT ;\n  USE GROUND ;\n END VN\nEND TAP\n")
    gold.write_text("module unit(input a,b,output y,inout supply_high,supply_low); wire internal,core_out,high,low;\n"
        "TIELOW t0(.Y(low));\nTIEHIGH t1(.Y(high));\nBUF core_gate(.A(internal),.Y(core_out));\n"
        "INPAD pi(.PAD(a),.PD(low),.PU(high),.Y(internal),.VP(supply_high),.VN(supply_low));\n"
        + ("OUTPAD po(.A(core_out & supply_high)," if change == "rail_logic" else "OUTPAD po(.A(core_out),")
        + ".PAD(y),.VP(supply_high),.VN(supply_low));\n"
        "SUPPLY pv(.VP(supply_high),.VN(supply_low)); endmodule\n")
    operation = "~internal" if change == "core" else "internal"
    gate.write_text("module unit(input a,b,output y); wire internal,core_out,high,low;\n"
        f"TIELOW t0(.Y(low));\nTIEHIGH t1(.Y(high));\nBUF core_gate(.A({operation}),.Y(core_out));\n"
        "INPAD pi(.PAD(a),.PD(low),.PU(high),.Y(internal)); OUTPAD po(.A(core_out),.PAD(y));\n"
        "SUPPLY pv(); endmodule\n")
    high, low = ("supply_low", "supply_high") if change == "rail" else ("supply_high", "supply_low")
    power.write_text("module unit(input a,b,output y,inout supply_high,supply_low); wire internal,core_out,high,low;\n"
        "TIELOW t0(.Y(low),.VP(supply_high),.VN(supply_low));\n"
        "TIEHIGH t1(.Y(high),.VP(supply_high),.VN(supply_low));\n"
        f"BUF core_gate(.A({operation}),.Y(core_out),.VP(supply_high),.VN(supply_low));\n"
        f"INPAD pi(.PAD({'b' if change == 'signal' else 'a'}),.PD(low),.PU(high),.Y(internal),.VP({high}),.VN({low}));\n"
        "OUTPAD po(.A(core_out),.PAD(y),.VP(supply_high),.VN(supply_low));\n"
        + ("" if change == "missing_pad" else "SUPPLY pv(.VP(supply_high),.VN(supply_low)); ")
        # A well tap exists only in the power view: no Liberty, no model, absent from the logical netlist.
        + ("\nTAP tap0(.VP(supply_high),.VN(supply_low));\n" if change == "power_view_welltap" else "")
        + "endmodule\n")
    if change in {"rail_state", "paired_rail_state"}:
        for path in (gold, gate, power):
            expression = "internal & supply_high" if path == gold or (
                path == power and change == "paired_rail_state") else "internal"
            path.write_text(path.read_text().replace("input a,b,", "input a,b,c,")
                .replace("wire internal,core_out,high,low;", "wire internal,core_out,high,low;\n"
                         f"reg sampled; always @(posedge c) sampled <= {expression};\n")
                .replace("BUF core_gate(.A(internal)", "BUF core_gate(.A(sampled)"))
    state = {"nl": str(gate)}
    if change != "no_power_view":
        state["pnl"] = str(power)
    config = {"DESIGN_NAME": "unit", "VERILOG_FILES": [str(gold)],
              "DEFAULT_CORNER": "typical", "LIB": {"typical": [str(liberty)]},
              "PAD_VERILOG_MODELS": [str(models)], "PAD_LEFS": [str(lef)], "USE_SLANG": slang}
    result = eqy(tmp_path, tmp_path, {}, Commands(tmp_path), state=state, config=config)
    rows = {row["name"]: row["status"] for row in result.get("native_steps", [])}
    assert rows.get("Yosys.Wrapper") == ("PASS" if change in {"none", "signal", "rail_state", "paired_rail_state",
                                                              "power_view_welltap"} else "FAIL"), result
    if change in {"none", "core", "no_power_view", "power_view_welltap"}:
        assert rows.get("Yosys.EQY.Core") == ("FAIL" if change == "core" else "PASS"), result
    assert (result["metrics"].get("unproved_equivalence") == 0) is (
        change in {"none", "paired_rail_state", "power_view_welltap"}), result
    if change in {"rail_state", "paired_rail_state"}:
        assert (rows.get("Yosys.EQY.Core") == "PASS") is (change == "paired_rail_state"), result
    if change in {"none", "power_view_welltap"}:
        for side in ("gold", "gate"):
            ports = json.loads((tmp_path / "core" / (side + ".json")).read_text())["modules"]["unit"]["ports"]
            assert not any(name in {"supply_high", "supply_low"} or name.endswith((".VP", ".VN")) for name in ports)


@pytest.mark.parametrize("different", [False, True])
def test_chip_eqy_preserves_mapped_state_alias_matchpoints(tmp_path, different):
    if not shutil.which("eqy"):
        pytest.skip("Native EQY is required")
    reset_docs(tmp_path)
    gold, gate, cells, pads, lef = [tmp_path / name for name in
        ("gold.v", "gate.v", "cells.lib", "pads.v", "pads.lef")]
    wrapper = ("module unit(input clk,rst_n,a,output q); wire ic,ir,ia,oq;\n"
        "INPAD pclk(.PAD(clk),.Y(ic));\nINPAD prst(.PAD(rst_n),.Y(ir));\n"
        "INPAD pa(.PAD(a),.Y(ia));\nOUTPAD pq(.A(oq),.PAD(q));\n")
    gold.write_text(wrapper + "core u_core(ic,ir,ia,oq); endmodule\n"
        "module core(input clk,rst_n,a,output q); reg [8:0] stored;\n"
        "always @(posedge clk) if(!rst_n) stored<=0; else stored<={stored[7:0],a};\n"
        "assign q=stored[8]^stored[0]; endmodule\n")
    data = "~ia" if different else "ia"
    gate.write_text(wrapper + "reg [8:0] implemented; wire [8:0] \\u_core.stored ;\n"
        "assign \\u_core.stored = implemented; assign oq=implemented[8]^implemented[0];\n"
        "always @(posedge ic) if(!ir) implemented<=0; "
        f"else implemented<={{implemented[7:0],{data}}}; endmodule\n")
    cells.write_text("library(neutral) {}\n")
    pads.write_text("(* blackbox *) module INPAD(input PAD,output Y); endmodule\n"
        "(* blackbox *) module OUTPAD(input A,output PAD); endmodule\n")
    lef.write_text("MACRO INPAD\n CLASS PAD INPUT ;\nEND INPAD\n"
        "MACRO OUTPAD\n CLASS PAD OUTPUT ;\nEND OUTPAD\n")
    config = {"DESIGN_NAME": "unit", "VERILOG_FILES": [str(gold)],
        "DEFAULT_CORNER": "typical", "LIB": {"typical": [str(cells)]},
        "PAD_VERILOG_MODELS": [str(pads)], "PAD_LEFS": [str(lef)]}
    result = eqy(tmp_path, tmp_path, {}, Commands(tmp_path), state={"nl": str(gate)}, config=config)
    rows = {row["name"]: row["status"] for row in result["native_steps"]}
    assert rows["Yosys.Wrapper"] == "PASS", result
    assert rows["Yosys.EQY.Core"] == ("FAIL" if different else "PASS"), result
    for side in ("gold", "gate"):
        module = json.loads((tmp_path / "core" / (side + ".json")).read_text())["modules"]["unit"]
        assert "u_core.stored" in module["netnames"], side
    matched = (tmp_path / "scratch/matched.ids").read_text()
    assert "u_core.stored[0]" in matched


@pytest.mark.parametrize("different", [False, True])
def test_eqy_refines_only_failed_cut_input_cones(tmp_path, different):
    if not shutil.which("eqy"):
        pytest.skip("Native EQY is required")
    reset_docs(tmp_path)
    gold, gate, cells = [tmp_path / name for name in ("gold.v", "gate.v", "cells.lib")]
    header = ("module unit(input clk,rst_n,data,other_data,output result,independent);\n"
        "wire qualifier=rst_n & data;reg q;reg [2:0] other;\n"
        "always @(posedge clk) if(!rst_n) other<=0;else other<={other[1:0],other_data};\n"
        "assign result=q ^ qualifier;assign independent=other[2];\n")
    gold.write_text(header + "always @(posedge clk) if(!rst_n) q<=0;else q<=qualifier;endmodule\n")
    gate.write_text(header + f"always @(posedge clk) q<={'~' if different else ''}qualifier;endmodule\n")
    cells.write_text("library(neutral) {}\n")
    config = {"DESIGN_NAME": "unit", "VERILOG_FILES": [str(gold)],
              "DEFAULT_CORNER": "typical", "LIB": {"typical": [str(cells)]}}
    result = eqy(tmp_path, tmp_path, {}, Commands(tmp_path), state={"nl": str(gate)}, config=config)
    assert result["native_steps"][0]["status"] == ("FAIL" if different else "PASS"), result
    assert isinstance(result["exit_code"], int), result
    assert bool(result["exit_code"]) is different, result
    final = [json.loads(path.read_text())["partition"]
             for path in (tmp_path / "scratch/partitions").glob("*.json")]
    assert len(final) > 1
    assert not any("q" in part["outbits"] and any(name.startswith("other[")
                   for name in part["outbits"]) for part in final)
    if not different:
        # A retry cut at registers has its own outputs and is not the start of this refinement.
        initial = next(path for path in tmp_path.glob("scratch*")
                       if path.is_dir() and path.name not in ("scratch", "scratch-register-cuts")
                       and eqy_partitions(path)[0] == "FAIL")
        before = [json.loads(path.read_text())["partition"]
                  for path in (initial / "partitions").glob("*.json")]
        output_bits = lambda parts: {(wire, bit) for part in parts
                                    for wire, bits in part["outbits"].items() for bit in bits}
        assert output_bits(before) == output_bits(final)
        assert list((initial / "strategies").glob("*/sat/trace.vcd"))


@pytest.mark.parametrize("different", [False, True])
@pytest.mark.parametrize("pad_free", [False, True])
def test_chip_eqy_partitions_independent_matched_state_cones(tmp_path, different, pad_free):
    if not shutil.which("eqy"):
        pytest.skip("Native EQY is required")
    reset_docs(tmp_path)
    gold,gate,cells,pads = [tmp_path/n for n in ("gold.v","gate.v","cells.lib","pads.v")]
    wrapper = ("module unit(input clk,rst_n,a,b,output qa,qb); wire ic,ir,ia,ib,oa,ob;\n"
        "INPAD pc(.PAD(clk),.Y(ic));\nINPAD pr(.PAD(rst_n),.Y(ir));\n"
        "INPAD pa(.PAD(a),.Y(ia));\nINPAD pb(.PAD(b),.Y(ib));\n"
        "OUTPAD pqa(.A(oa),.PAD(qa));\nOUTPAD pqb(.A(ob),.PAD(qb));\n")
    if pad_free:
        wrapper = ("module unit(input clk,rst_n,a,b,output qa,qb); "
            "wire ic=clk,ir=rst_n,ia=a,ib=b,oa,ob; assign qa=oa;assign qb=ob;\n")
    gold.write_text(wrapper+"core u_core(ic,ir,ia,ib,oa,ob); endmodule\n"
        "module core(input clk,rst_n,a,b,output qa,qb); reg [7:0] left,right;\n"
        "always @(posedge clk) if(!rst_n) begin left<=0;right<=0;end\n"
        "else begin left<={left[6:0],a};right<={right[6:0],b};end\n"
        "assign qa=left[7];assign qb=right[7];endmodule\n")
    gate.write_text(wrapper+"reg [7:0] left_g,right_g;\n"
        "wire [7:0] \\u_core.left , \\u_core.right ;\n"
        "assign \\u_core.left =left_g;assign \\u_core.right =right_g;\n"
        "always @(posedge ic) if(!ir) begin left_g<=0;right_g<=0;end\n"
        f"else begin left_g<={{left_g[6:0],{'~ia' if different else 'ia'}}};right_g<={{right_g[6:0],ib}};end\n"
        "assign oa=left_g[7];assign ob=right_g[7];endmodule\n")
    cells.write_text("library(neutral) {}\n")
    pads.write_text("(* blackbox *) module INPAD(inout PAD,output Y); endmodule\n"
                   "(* blackbox *) module OUTPAD(input A,inout PAD); endmodule\n")
    config={"DESIGN_NAME":"unit","VERILOG_FILES":[str(gold)],"DEFAULT_CORNER":"typical",
            "LIB":{"typical":[str(cells)]},"PAD_VERILOG_MODELS":[str(pads)]}
    if pad_free:
        config.pop("PAD_VERILOG_MODELS")
    result=eqy(tmp_path,tmp_path,{},Commands(tmp_path),state={"nl":str(gate)},config=config)
    rows={r["name"]:r["status"] for r in result["native_steps"]}
    if not pad_free:
        assert rows["Yosys.Wrapper"]=="PASS",result
    assert rows["Yosys.EQY" if pad_free else "Yosys.EQY.Core"]==("FAIL" if different else "PASS"),result
    assert len(list((tmp_path/"scratch/partitions").glob("*.json")))>1
    matched=(tmp_path/"scratch/matched.ids").read_text()
    assert "u_core.left[0]" in matched and "u_core.right[0]" in matched


@pytest.mark.parametrize("different", [False, True])
def test_eqy_keeps_independent_outputs_separate_through_packed_inversion(tmp_path, different):
    if not shutil.which("eqy"):
        pytest.skip("Native EQY is required")
    reset_docs(tmp_path)
    gold, gate, cells = [tmp_path / name for name in ("gold.v", "gate.v", "cells.lib")]
    header = ("module unit(input clk,rst_n,a,b,output [8:0] qa,qb);\n"
        "reg [8:0] left,right;\n"
        "always @(posedge clk) if(!rst_n) right<=0;else right<={right[7:0],b};\n")
    left_shift = "always @(posedge clk) if(!rst_n) left<=0;else left<={left[7:0],%s};\n"
    gold.write_text(header + (left_shift % "a") + "assign {qa,qb}=~{left,right};endmodule\n")
    gate.write_text(header + (left_shift % ("~a" if different else "a"))
        + "assign qa=~left;assign qb=~right;endmodule\n")
    cells.write_text("library(neutral) {}\n")
    config = {"DESIGN_NAME": "unit", "VERILOG_FILES": [str(gold)],
              "DEFAULT_CORNER": "typical", "LIB": {"typical": [str(cells)]}}
    result = eqy(tmp_path, tmp_path, {}, Commands(tmp_path), state={"nl": str(gate)}, config=config)
    assert result["native_steps"][0]["status"] == ("FAIL" if different else "PASS"), result
    assert (result["metrics"].get("unproved_equivalence") == 0) is not different, result

    outputs = {"qa", "qb"}
    compared_bits = set()
    for path in (tmp_path / "scratch/partitions").glob("*.json"):
        outbits = json.loads(path.read_text())["partition"]["outbits"]
        assert len(outputs.intersection(outbits)) <= 1, outbits
        compared_bits.update((name, bit) for name in outputs.intersection(outbits) for bit in outbits[name])
    assert compared_bits == {(name, bit) for name in outputs for bit in range(9)}


@pytest.mark.parametrize("different", [False, True])
@pytest.mark.parametrize("slash_names", [False, True])
def test_chip_eqy_keeps_packed_and_scalar_output_aliases_together(tmp_path, different, slash_names):
    if not shutil.which("eqy"):
        pytest.skip("Native EQY is required")
    gold, gate, cells, pads = [tmp_path/n for n in ("gold.v", "gate.v", "cells.lib", "pads.v")]
    wrapper = ("module unit(input select,input [1:0] data,output [1:0] result); "
               "wire sel;wire [1:0] din;\nINPAD ps(.PAD(select),.Y(sel));\n"
               "INPAD pd0(.PAD(data[0]),.Y(din[0]));\n"
               "INPAD pd1(.PAD(data[1]),.Y(din[1]));\n")
    gold.write_text(wrapper + "wire [1:0] _bus; core u_core(sel,din,_bus);\n"
        "OUTPAD po0(.A(_bus[0]),.PAD(result[0]));\n"
        "OUTPAD po1(.A(_bus[1]),.PAD(result[1]));endmodule\n"
        "module core(input sel,input [1:0] din,output [1:0] read_data);\n"
        "assign read_data=sel?din:2'b00;endmodule\n")
    gate.write_text(wrapper + "wire \\_bus[0] , \\_bus[1] ;\n"
        f"assign \\_bus[0] =sel & {'~din[0]' if different else 'din[0]'};\n"
        "assign \\_bus[1] =sel & din[1];\n"
        "OUTPAD po0(.A(\\_bus[0] ),.PAD(result[0]));\n"
        "OUTPAD po1(.A(\\_bus[1] ),.PAD(result[1]));endmodule\n")
    if slash_names:
        for source in (gold, gate):
            source.write_text(source.read_text().replace("ps(", "\\ps/0 (")
                              .replace("po0(", "\\po/0 ("))
    cells.write_text("library(neutral) {}\n")
    pads.write_text("(* blackbox *) module INPAD(inout PAD,output Y);endmodule\n"
                   "(* blackbox *) module OUTPAD(input A,inout PAD);endmodule\n")
    config = {"DESIGN_NAME":"unit", "VERILOG_FILES":[str(gold)], "DEFAULT_CORNER":"typical",
              "LIB":{"typical":[str(cells)]}, "PAD_VERILOG_MODELS":[str(pads)]}
    result = eqy(tmp_path, tmp_path, {}, Commands(tmp_path), state={"nl":str(gate)}, config=config)
    rows = {row["name"]:row["status"] for row in result["native_steps"]}
    assert rows["Yosys.Wrapper"] == "PASS", result
    assert rows["Yosys.EQY.Core"] == ("FAIL" if different else "PASS"), result
    for side in ("gold", "gate"):
        module = json.loads((tmp_path/"core"/(side+".json")).read_text())["modules"]["unit"]
        bus = module["netnames"].get("_bus[0]") or module["netnames"]["_bus"]
        assert bus["bits"][0] == module["ports"]["po/0.A" if slash_names else "po0.A"]["bits"][0]


@pytest.mark.parametrize("encoding", ["binary", "one-hot"])
@pytest.mark.parametrize("different", [False, True])
def test_chip_eqy_proves_fsm_behavior_across_native_state_encodings(tmp_path, encoding, different):
    if not all(shutil.which(name) for name in ("yosys", "eqy")):
        pytest.skip("Native Yosys and EQY are required")
    reset_docs(tmp_path)
    gold, gate, source, cells, pads = [tmp_path/n for n in
        ("gold.v", "gate.v", "gate_source.v", "cells.lib", "pads.v")]
    rtl = ("module unit(input clk,rst_n,start,output done);wire ic,ir,is,od;\n"
        "INPAD pc(.PAD(clk),.Y(ic));INPAD pr(.PAD(rst_n),.Y(ir));\n"
        "INPAD ps(.PAD(start),.Y(is));OUTPAD po(.A(od),.PAD(done));\n"
        "core u_core(ic,ir,is,od);endmodule\n"
        "module core(input clk,rst_n,start,output done);reg [1:0] state;\n"
        "always @(posedge clk) if(!rst_n) state<=0;else case(state)\n"
        "0:if(start)state<=1;1:state<=2;2:state<=3;3:state<=0;endcase\n"
        "assign done=(state==3);endmodule\n")
    gold.write_text(rtl)
    source.write_text(rtl.replace("done=(state==3)", "done=(state!=3)") if different else rtl)
    pads.write_text("(* blackbox *) module INPAD(inout PAD,output Y);endmodule\n"
                   "(* blackbox *) module OUTPAD(input A,inout PAD);endmodule\n")
    cells.write_text("library(neutral) {}\n")
    script = tmp_path / "synthesis.ys"
    script.write_text(f"read_verilog -lib {pads}\nread_verilog {source}\nhierarchy -top unit\n"
        f"proc\nopt -nosdff -nodffe\nfsm -encoding {encoding}\nsynth -top unit -flatten -nofsm\n"
        f"write_verilog -noattr -noexpr {gate}\n")
    built = subprocess.run(["yosys", "-s", str(script)], capture_output=True, text=True)
    (tmp_path / "synthesis.log").write_text(built.stdout + built.stderr)
    assert built.returncode == 0, built.stdout + built.stderr
    assert "Recoding FSM" in built.stdout
    config = {"DESIGN_NAME":"unit", "VERILOG_FILES":[str(gold)], "DEFAULT_CORNER":"typical",
              "LIB":{"typical":[str(cells)]}, "PAD_VERILOG_MODELS":[str(pads)]}
    result = eqy(tmp_path, tmp_path, {}, Commands(tmp_path), state={"nl":str(gate)}, config=config)
    rows = {row["name"]:row["status"] for row in result["native_steps"]}
    assert rows["Yosys.Wrapper"] == "PASS", result
    assert rows["Yosys.EQY.Core"] == ("FAIL" if different else "PASS"), result
    assert "u_core.state[" not in (tmp_path/"scratch/matched.ids").read_text()


def test_eqy_indexed_scope_keeps_fsm_words_and_splits_other_wires(tmp_path):
    from lec_run import fsm_signal_names
    from librelane_eqy import eqy_script

    report = tmp_path / "fsm_encoding.enc"
    report.write_text(".fsm unit lane[0].ctrl.state_q\n.map 00 --1\n"
                      ".fsm unit lane[1].ctrl.state_q\n.map 00 --1\n"
                      ".fsm unit top_state\n.map 01 -1-\n")
    assert fsm_signal_names(str(report)) is None  # legacy whole-word translation
    script = eqy_script("unit", [tmp_path / "unit.v"], tmp_path / "unit.nl.v", "cells.lib")
    split = next(line for line in script.splitlines() if line.startswith("splitnets "))
    assert split == ("splitnets w:* a:fsm_encoding=auto %d w:ctrl.state_q %d "
                     "w:*.ctrl.state_q %d w:top_state %d w:*.top_state %d")
    assert "\nfsm\n" not in script
    for unsafe in ("lane[0]", "lane[*].state", "lane[0].ctrl.*"):
        report.write_text(f".fsm unit {unsafe}\n.map 00 --1\n")
        assert "splitnets" not in eqy_script("unit", [], tmp_path / "unit.nl.v", "cells.lib")


@pytest.mark.parametrize("different", [False, True])
def test_eqy_matches_data_beside_indexed_recoded_state(tmp_path, different):
    if not all(shutil.which(name) for name in ("yosys", "eqy")):
        pytest.skip("Native Yosys and EQY are required")
    reset_docs(tmp_path)
    rtl = """module unit(input clk,rst_n,input [1:0] start,input [7:0] d,
                        output [1:0] done,output [7:0] y);
    for (genvar i=0; i<2; i=i+1) begin : lane
      reg [1:0] state;
      always @(posedge clk) if (!rst_n) state<=0; else case (state)
        0: if (start[i]) state<=1;
        1: state<=2;
        2: state<=3;
        3: state<=0;
      endcase
      assign done[i] = (state==3);
    end
    reg [7:0] data_q;
    always @(posedge clk) if (!rst_n) data_q<=0; else data_q<=d;
    assign y = data_q ^ d;
    endmodule
    """
    gold, source, gate, cells = [tmp_path / n for n in ("unit.v", "mapped.v", "unit.nl.v", "cells.lib")]
    gold.write_text(rtl)
    source.write_text(rtl.replace("state==3", "state==2") if different else rtl)
    cells.write_text("library(neutral) {}\n")
    report = tmp_path / "fsm_encoding.enc"
    subprocess.run(["yosys", "-p", f"read_verilog -sv {source}; synth -top unit -flatten -encfile {report}; "
                    f"splitnets; write_verilog -noattr -noexpr {gate}"], check=True)
    assert ".fsm unit lane[0].state" in report.read_text()
    config = {"DESIGN_NAME": "unit", "VERILOG_FILES": [str(gold)], "DEFAULT_CORNER": "typical",
              "LIB": {"typical": [str(cells)]}}
    result = eqy(tmp_path, tmp_path, {}, Commands(tmp_path), state={"nl": str(gate)}, config=config)
    rows = {row["name"]: row["status"] for row in result["native_steps"]}
    assert rows["Yosys.EQY"] == ("FAIL" if different else "PASS"), result
    matched = (tmp_path / "scratch/matched.ids").read_text()
    assert all(f"data_q[{bit}]" in matched for bit in range(8))
    assert ".state[" not in matched
    # Follow the detected state wires through rename -hide into the actual proof.
    module = json.loads((tmp_path / "gold.before-normalization.json").read_text())["modules"]["unit"]
    states = {name for name, wire in module["netnames"].items()
              if wire["attributes"].get("fsm_encoding") == "auto"}
    assert len(states) == 2
    parts = [json.loads(path.read_text()) for path in (tmp_path / "scratch/partitions").glob("*.json")]
    internal = [(name, bits) for part in parts for name, bits in part["gold_module"]["internal"].items()
                if name in states]
    assert sorted(internal) == [(name, [0, 1]) for name in sorted(states)]
    compared = [(name, bit) for part in parts for name, bits in part["partition"]["outbits"].items()
                for bit in bits]
    outputs = [("done", 0), ("done", 1)] + [("y", bit) for bit in range(8)]
    assert sorted(compared) == sorted(outputs + [(f"data_q[{bit}]", 0) for bit in range(8)])


@pytest.mark.parametrize("different", [False, True])
def test_eqy_compares_the_state_words_synthesis_did_not_recode(tmp_path, different):
    """A state register that kept its codes stays a match point beside recoded ones."""
    if not all(shutil.which(name) for name in ("yosys", "eqy")):
        pytest.skip("Native Yosys and EQY are required")
    reset_docs(tmp_path)
    rtl = """module unit(input clk,rst_n,input [1:0] start,output [1:0] done,safe);
    for (genvar i=0; i<2; i=i+1) begin : lane
      reg [1:0] state_q;
      always @(posedge clk) if (!rst_n) state_q<=0; else case (state_q)
        0: if (start[i]) state_q<=1;
        1: state_q<=2;
        2: state_q<=3;
        3: state_q<=0;
      endcase
      assign done[i] = (state_q==3);
      reg [4:0] guard_cs;
      always @(posedge clk) if (!rst_n) guard_cs<=5'b01110; else case (guard_cs)
        5'b01110: if (start[i]) guard_cs<=5'b11000;
        5'b11000: guard_cs<=5'b00001;
        5'b00001: guard_cs<=5'b01110;
        default: guard_cs<=5'b01110;
      endcase
      assign safe[i] = (guard_cs==5'b00001);
    end
    endmodule
    """
    gold, source, gate, cells = [tmp_path / n for n in ("unit.v", "mapped.v", "unit.nl.v", "cells.lib")]
    gold.write_text(rtl)
    source.write_text((rtl.replace("5'b11000: guard_cs<=5'b00001", "5'b11000: guard_cs<=5'b01110")
                       if different else rtl).replace("reg [4:0]", '(* fsm_encoding="none" *) reg [4:0]'))
    cells.write_text("library(neutral) {}\n")
    report = tmp_path / "fsm_encoding.enc"
    subprocess.run(["yosys", "-p", f"read_verilog -sv {source}; synth -top unit -flatten -encfile {report}; "
                    f"splitnets; write_verilog -noattr -noexpr {gate}"], check=True)
    assert ".state_q" in report.read_text() and "guard_cs" not in report.read_text()
    config = {"DESIGN_NAME": "unit", "VERILOG_FILES": [str(gold)], "DEFAULT_CORNER": "typical",
              "LIB": {"typical": [str(cells)]}}
    result = eqy(tmp_path, tmp_path, {}, Commands(tmp_path), state={"nl": str(gate)}, config=config)
    rows = {row["name"]: row["status"] for row in result["native_steps"]}
    assert rows["Yosys.EQY"] == ("FAIL" if different else "PASS"), result
    matched = (tmp_path / "scratch/matched.ids").read_text()
    assert ".state_q[" not in matched
    # Synthesis may drop state bits of the changed machine, which never reaches its last code.
    assert different or all(f"lane[{lane}].guard_cs[{bit}]" in matched for lane in range(2) for bit in range(5))


def test_later_netlist_uses_the_synthesis_fsm_encoding_report(tmp_path):
    from flow_native_verification import synthesis_fsm_encoding
    synthesis = tmp_path / "steps/synthesis/yosys_synthesis"
    later = tmp_path / "steps/routing_and_cell_filler/openroad_fillinsertion"
    for folder in (synthesis, later):
        folder.mkdir(parents=True)
    report = synthesis / "fsm_encoding.enc"
    assert synthesis_fsm_encoding(tmp_path, later / "unit.nl.v") is None
    report.write_text("")
    assert synthesis_fsm_encoding(tmp_path, later / "unit.nl.v") is None
    report.write_text(".fsm core \\state\n.map 00 01\n")
    assert synthesis_fsm_encoding(tmp_path, later / "unit.nl.v") == str(report)
    assert synthesis_fsm_encoding(tmp_path, synthesis / "unit.nl.v") is None
    assert synthesis_fsm_encoding(tmp_path, tmp_path / "elsewhere/unit.nl.v") is None
    (later / "fsm_encoding.enc").write_text("")
    assert synthesis_fsm_encoding(tmp_path, later / "unit.nl.v") is None
    (later / "fsm_encoding.enc").unlink()
    second = tmp_path / "steps/synthesis/other"
    second.mkdir()
    (second / "fsm_encoding.enc").write_text(report.read_text())
    assert synthesis_fsm_encoding(tmp_path, later / "unit.nl.v") is None


@pytest.mark.parametrize("different", [False, True])
def test_eqy_normalizes_gold_fsm_for_a_netlist_after_synthesis(tmp_path, different):
    if not all(shutil.which(name) for name in ("yosys", "eqy")):
        pytest.skip("Native Yosys and EQY are required")
    reset_docs(tmp_path)
    synthesis = tmp_path / "steps/synthesis/yosys_synthesis"
    later = tmp_path / "steps/routing_and_cell_filler/openroad_fillinsertion"
    for folder in (synthesis, later):
        folder.mkdir(parents=True)
    gold, source, cells = [tmp_path / n for n in ("gold.v", "gate_source.v", "cells.lib")]
    rtl = ("module unit(input clk,rst_n,start,output done);reg [1:0] state;\n"
        "always @(posedge clk) if(!rst_n) state<=0;else case(state)\n"
        "0:if(start)state<=1;1:state<=2;2:state<=3;3:state<=0;endcase\n"
        "assign done=(state==3);endmodule\n")
    gold.write_text(rtl)
    source.write_text(rtl.replace("done=(state==3)", "done=(state!=3)") if different else rtl)
    cells.write_text("library(neutral) {}\n")
    report = synthesis / "fsm_encoding.enc"
    built = subprocess.run(["yosys", "-p", f"read_verilog {source}\nhierarchy -top unit\n"
        f"proc\nopt -nosdff -nodffe\nfsm -encoding one-hot -encfile {report}\n"
        f"synth -top unit -flatten -nofsm\nwrite_verilog -noattr -noexpr {synthesis / 'unit.nl.v'}\n"],
        capture_output=True, text=True)
    assert built.returncode == 0 and "Recoding FSM" in built.stdout, built.stdout + built.stderr
    assert report.stat().st_size
    gate = later / "unit.nl.v"
    shutil.copyfile(synthesis / "unit.nl.v", gate)
    config = {"DESIGN_NAME": "unit", "VERILOG_FILES": [str(gold)], "DEFAULT_CORNER": "typical",
              "LIB": {"typical": [str(cells)]}}
    results = {}
    for name, netlist in (("synthesis", synthesis / "unit.nl.v"), ("later", gate)):
        directory = tmp_path / name
        directory.mkdir()
        result = eqy(tmp_path, directory, {}, Commands(directory), state={"nl": str(netlist)}, config=config)
        rows = {row["name"]: row["status"] for row in result["native_steps"]}
        assert rows["Yosys.EQY"] == ("FAIL" if different else "PASS"), result
        results[name] = ((directory / "equivalence.eqy").read_text().replace(str(netlist), "NETLIST")
                         .replace(str(directory), "VIEWS"),
                         sorted(tuple(sorted(line.split())) for line in
                                (directory / "scratch/partition.list").read_text().splitlines()))
    assert "\nfsm\n" in results["later"][0]
    assert results["later"] == results["synthesis"]


@pytest.mark.parametrize("different", [False, True])
@pytest.mark.parametrize("gated_clock", [False, True])
@pytest.mark.parametrize("qualifier", ["and", "mux"])
@pytest.mark.parametrize("slang", [False, True], ids=["verilog", "slang"])
def test_chip_eqy_keeps_gold_constraints_on_internal_cut_inputs(tmp_path, different, gated_clock, qualifier, slang):
    if not shutil.which("eqy"):
        pytest.skip("Native EQY is required")
    reset_docs(tmp_path)
    gold, gate, cells, pads = [tmp_path/n for n in ("gold.v", "gate.v", "cells.lib", "pads.v")]
    wrapper = ("module unit(input clk,rst_n,data,output result);wire ic,ir,id,oq;\n"
        "INPAD pc(.PAD(clk),.Y(ic));INPAD pr(.PAD(rst_n),.Y(ir));\n"
        "INPAD pd(.PAD(data),.Y(id));\nOUTPAD po(.A(oq),.PAD(result));\n")
    expression = "rst_n & data" if qualifier == "and" else "rst_n ? data : 1'b0"
    gold.write_text(wrapper + "core u_core(ic,ir,id,oq);endmodule\n"
        f"module core(input clk,rst_n,data,output result);reg q,tail;wire qualifier={expression};\n"
        + ("wire gclk=clk & (rst_n | data);\n" if gated_clock else "")
        + f"always @(posedge {'gclk' if gated_clock else 'clk'}) if(!rst_n) q<=0;else q<=qualifier;\n"
        + f"always @(posedge {'gclk' if gated_clock else 'clk'}) tail<=q;\n"
        + "assign result=tail^qualifier;endmodule\n")
    clock = "\\u_core.gclk " if gated_clock else "ic"
    gate.write_text(wrapper + "wire \\u_core.qualifier ;reg \\u_core.q ,\\u_core.tail ;\n"
        "assign \\u_core.qualifier =ir & id;assign oq=\\u_core.tail ^\\u_core.qualifier ;\n"
        + ("wire \\u_core.gclk ;assign \\u_core.gclk =ic & (ir | id);\n" if gated_clock else "")
        + f"always @(posedge {clock}) \\u_core.q <={'~' if different else ''}\\u_core.qualifier ;\n"
        + f"always @(posedge {clock}) \\u_core.tail <=\\u_core.q ;endmodule\n")
    cells.write_text("library(neutral) {}\n")
    pads.write_text("(* blackbox *) module INPAD(inout PAD,output Y);endmodule\n"
                   "(* blackbox *) module OUTPAD(input A,inout PAD);endmodule\n")
    config = {"DESIGN_NAME":"unit", "VERILOG_FILES":[str(gold)], "DEFAULT_CORNER":"typical",
              "LIB":{"typical":[str(cells)]}, "PAD_VERILOG_MODELS":[str(pads)], "USE_SLANG":slang}
    result = eqy(tmp_path, tmp_path, {}, Commands(tmp_path), state={"nl":str(gate)}, config=config)
    rows = {row["name"]:row["status"] for row in result["native_steps"]}
    assert rows["Yosys.Wrapper"] == "PASS", result
    assert rows["Yosys.EQY.Core"] == ("FAIL" if different else "PASS"), result
    assert "u_core.qualifier" in (tmp_path/"scratch/matched.ids").read_text()
    partitions = [json.loads(path.read_text())["partition"]
                  for path in (tmp_path/"scratch/partitions").glob("*.json")]
    tail = next(part for part in partitions if "u_core.tail" in part["outbits"])
    assert "u_core.q" in tail["inbits"], tail
    assert "u_core.q" not in tail["crossbits"], tail
    if gated_clock:
        assert "u_core.gclk" in tail["inbits"], tail
        assert "u_core.gclk" not in tail["crossbits"], tail


@pytest.mark.parametrize("direct_output", [False, True])
@pytest.mark.parametrize("pad_direction", ["output", "inout"])
def test_pad_boundary_removes_logical_package_outputs_and_keeps_core_outputs(tmp_path, direct_output, pad_direction):
    if not shutil.which("yosys"):
        pytest.skip("Native Yosys is required")
    from flow_native_verification import eqy_pad_views

    models, source = tmp_path / "pads.v", tmp_path / "unit.v"
    models.write_text("(* blackbox *) module INPAD(input PAD,output Y); endmodule\n"
                      f"(* blackbox *) module OUTPAD(input A,{pad_direction} PAD); endmodule\n")
    ports = "input [6:0] a,output [6:0] y,inout vdd,vss"
    if direct_output:
        ports += ",output monitor"
    source.write_text(f"module unit({ports});\nwire [6:0] internal;\n"
        + "\n".join(f"INPAD pi{i}(.PAD(a[{i}]),.Y(internal[{i}])); "
                      f"OUTPAD po{i}(.A(~internal[{i}]),.PAD(y[{i}]));" for i in range(7))
        + ("\nassign monitor=internal[0];" if direct_output else "") + "\nendmodule\n")
    script = (f"[gold]\nread_verilog -sv {source}\n[gate]\nread_verilog -sv {source}\n"
              "[script]\nproc\n")
    result, count, _, _ = eqy_pad_views(tmp_path, "unit", script,
        {"liberty": [], "types": {"INPAD", "OUTPAD"}, "defines": [], "include_dirs": []},
        [models], Commands(tmp_path), None)
    assert result is not None and count == 0
    for side in ("gold", "gate"):
        module = json.loads((tmp_path / "core" / (side + ".json")).read_text())["modules"]["unit"]
        if pad_direction == "output":
            assert module["ports"]["y"]["direction"] == "output"
            assert len(module["ports"]["y"]["bits"]) == 7
        else:
            assert "y" not in module["ports"] or module["ports"]["y"]["direction"] != "output"
        assert (module["ports"].get("monitor", {}).get("direction") == "output") == direct_output
        assert not any(cell["type"] in {"INPAD", "OUTPAD"} for cell in module["cells"].values())


@pytest.mark.parametrize("different", [False, True])
def test_chip_eqy_keeps_packed_boolean_bits_separate_from_state_cuts(tmp_path, different):
    if not shutil.which("eqy"):
        pytest.skip("Native EQY is required")
    reset_docs(tmp_path)
    gold, gate, pads, cells = [tmp_path / name for name in ("gold.v", "gate.v", "pads.v", "cells.lib")]
    pads.write_text("(* blackbox *) module INPAD(inout PAD,output Y);endmodule\n"
        "(* blackbox *) module OUTPAD(input A,inout PAD);endmodule\n")
    cells.write_text("library(neutral) {}\n")
    wrapper = ("module unit(input clk,rst_n,data,output [1:0] result);wire ic,ir,id;wire [1:0] oq;\n"
        "INPAD pc(.PAD(clk),.Y(ic));INPAD pr(.PAD(rst_n),.Y(ir));\n"
        "INPAD pd(.PAD(data),.Y(id));\nOUTPAD po0(.A(oq[0]),.PAD(result[0]));\n"
        "OUTPAD po1(.A(oq[1]),.PAD(result[1]));\n")
    gold.write_text(wrapper + "core u_core(ic,ir,id,oq);endmodule\n"
        "module core(input clk,rst_n,data,output [1:0] result);reg state;\n"
        "assign result={state,rst_n & data};\n"
        "always @(posedge clk)if(!rst_n)state<=0;else state<=result[0];endmodule\n")
    gate.write_text(wrapper + "reg \\u_core.state ;wire [1:0] \\u_core.result ;\n"
        "assign \\u_core.result =oq;assign oq={\\u_core.state ,ir & id};\n"
        f"always @(posedge ic)\\u_core.state <={'~' if different else ''}oq[0];endmodule\n")
    config = {"DESIGN_NAME": "unit", "VERILOG_FILES": [str(gold)], "DEFAULT_CORNER": "typical",
              "LIB": {"typical": [str(cells)]}, "PAD_VERILOG_MODELS": [str(pads)], "USE_SLANG": True}
    result = eqy(tmp_path, tmp_path, {}, Commands(tmp_path), state={"nl": str(gate)}, config=config)
    rows = {row["name"]: row["status"] for row in result["native_steps"]}
    assert rows["Yosys.EQY.Core"] == ("FAIL" if different else "PASS"), result
    assert (result["metrics"].get("unproved_equivalence") == 0) is not different, result


@pytest.mark.parametrize("operator", ["and", "not", "mux"])
@pytest.mark.parametrize("different", [False, True])
def test_chip_eqy_keeps_vector_boolean_reset_qualifiers(tmp_path, operator, different):
    if not shutil.which("eqy"):
        pytest.skip("Native EQY is required")
    reset_docs(tmp_path)
    gold, gate, pads, cells = [tmp_path / name for name in
                             ("gold.v", "gate.v", "pads.v", "cells.lib")]
    pads.write_text("(* blackbox *) module INPAD(inout PAD,output Y);endmodule\n"
                    "(* blackbox *) module OUTPAD(input A,inout PAD);endmodule\n")
    cells.write_text("library(neutral) {}\n")
    wrapper = ("module unit(input clk,rst_n,input [1:0] data,output [1:0] result);\n"
               "wire ic,ir;wire [1:0] id,oq;\n"
               "INPAD pc(.PAD(clk),.Y(ic));INPAD pr(.PAD(rst_n),.Y(ir));\n"
               "INPAD pd0(.PAD(data[0]),.Y(id[0]));INPAD pd1(.PAD(data[1]),.Y(id[1]));\n"
               "OUTPAD po0(.A(oq[0]),.PAD(result[0]));OUTPAD po1(.A(oq[1]),.PAD(result[1]));\n")
    expression = {"and": "{2{rst_n}} & data",
                  "not": "~({2{~rst_n}} | ~data)",
                  "mux": "rst_n ? data : 2'b00"}[operator]
    gold.write_text(wrapper + "core u_core(ic,ir,id,oq);endmodule\n"
        "module core(input clk,rst_n,input [1:0] data,output [1:0] result);\n"
        f"wire [1:0] qualifier={expression};reg [1:0] state;\n"
        "always @(posedge clk)if(!rst_n)state<=0;else state<=qualifier;\n"
        "assign result=state^qualifier;endmodule\n")
    gate.write_text(wrapper + "wire [1:0] \\u_core.qualifier ;reg [1:0] \\u_core.state ;\n"
        "assign \\u_core.qualifier ={2{ir}}&id;assign oq=\\u_core.state ^\\u_core.qualifier ;\n"
        f"always @(posedge ic)\\u_core.state <={'~' if different else ''}\\u_core.qualifier ;endmodule\n")
    config = {"DESIGN_NAME": "unit", "VERILOG_FILES": [str(gold)], "DEFAULT_CORNER": "typical",
              "LIB": {"typical": [str(cells)]}, "PAD_VERILOG_MODELS": [str(pads)], "USE_SLANG": True}
    from librelane_eqy import eqy_script
    from flow_native_verification import eqy_pad_views

    commands = Commands(tmp_path)
    source = eqy_script("unit", [gold], gate, cells, synthesis=config,
                        views=tmp_path, model_verilog=[pads])
    prepared, wrapper_count, _, detail = eqy_pad_views(
        tmp_path, "unit", source,
        {"liberty": [], "types": {"INPAD", "OUTPAD"}, "defines": [], "include_dirs": []},
        [pads], commands, reset_boundary(tmp_path), project=tmp_path)
    assert prepared is not None and wrapper_count == 0, detail
    module = json.loads((tmp_path / "core/gold.json").read_text())["modules"]["unit"]
    assert any(cell["type"] == "$" + operator and len(cell["connections"].get("Y", [])) == 2
               for cell in module["cells"].values())
    script = tmp_path / "projected.eqy"
    script.write_text(prepared)
    completed = commands.run(["eqy", "-j", "1", "-f", "-d", tmp_path / "scratch", script])
    assert completed is not None
    status, count, detail, _ = eqy_partitions(tmp_path / "scratch")
    assert status == ("FAIL" if different else "PASS"), detail
    assert (count == 0) is not different, detail


@pytest.mark.parametrize("change", ["none", "core", "package", "control"])
def test_chip_eqy_proves_optimized_core_outputs_at_every_pad_terminal(tmp_path, change):
    if not shutil.which("eqy"):
        pytest.skip("Native EQY is required")
    reset_docs(tmp_path)
    gold, gate, cells, pads = [tmp_path / name for name in ("gold.v", "gate.v", "cells.lib", "pads.v")]
    pads.write_text("(* blackbox *) module INPAD(inout PAD,input PULL,output Y);endmodule\n"
                   "(* blackbox *) module OUTPAD(input A,inout PAD);endmodule\n")
    cells.write_text("library(neutral) {}\n")
    wrapper = ("module unit(input clk,rst_n,data,output [2:0] result);wire ic,ir,id;wire [2:0] oq;\n"
        "INPAD pc(.PAD(clk),.PULL(1'b0),.Y(ic));INPAD pr(.PAD(rst_n),.PULL(1'b0),.Y(ir));\n"
        "INPAD pd(.PAD(data),.PULL(1'b0),.Y(id));\n"
        "OUTPAD p0(.A(oq[0]),.PAD(result[0]));OUTPAD p1(.A(oq[1]),.PAD(result[1]));\n"
        "OUTPAD p2(.A(oq[2]),.PAD(result[2]));\n")
    gold.write_text(wrapper + "core u_core(ic,ir,id,oq);endmodule\n"
        "module core(input clk,rst_n,data,output reg [2:0] result);\n"
        "always @(posedge clk) if(!rst_n)result<=0;else result<={1'b0,data,data};endmodule\n")
    gate.write_text(wrapper + "reg q;always @(posedge ic)if(!ir)q<=0;else q<=id;\n"
        + ("assign oq={1'b0,q,~q};" if change == "core" else "assign oq={1'b0,q,q};") + "endmodule\n")
    if change == "package":
        gate.write_text(gate.read_text().replace(".PAD(result[0])", ".PAD(result[1])"))
    if change == "control":
        gate.write_text(gate.read_text().replace(".PULL(1'b0)", ".PULL(1'b1)"))
    config = {"DESIGN_NAME": "unit", "VERILOG_FILES": [str(gold)], "DEFAULT_CORNER": "typical",
              "LIB": {"typical": [str(cells)]}, "PAD_VERILOG_MODELS": [str(pads)], "USE_SLANG": True}
    result = eqy(tmp_path, tmp_path, {}, Commands(tmp_path), state={"nl": str(gate)}, config=config)
    rows = {row["name"]: row["status"] for row in result["native_steps"]}
    assert rows["Yosys.Wrapper"] == ("FAIL" if change in {"package", "control"} else "PASS"), result
    assert (result["metrics"].get("unproved_equivalence") == 0) is (change == "none"), result
    if change != "package":
        assert rows["Yosys.EQY.Core"] == ("FAIL" if change in {"core", "control"} else "PASS"), result
    for side in ("gold", "gate"):
        module = json.loads((tmp_path / "core" / (side + ".json")).read_text())["modules"]["unit"]
        assert all(module["ports"][f"p{i}.A"]["direction"] == "output" for i in range(3))


def test_pad_free_eqy_reads_native_internal_cells_on_both_sides(tmp_path):
    if not shutil.which("yosys"):
        pytest.skip("Native Yosys is required")
    from flow_native_verification import eqy_pad_views
    from librelane_eqy import eqy_script

    model = tmp_path / "pads.v"
    model.write_text("(* blackbox *) module INPAD(input [1:0] PAD,output [1:0] Y); endmodule\n"
                     "(* blackbox *) module OUTPAD(input [1:0] A,output [1:0] PAD); endmodule\n")
    body = ("module unit(input [1:0] a,b,s,output [1:0] y);\nwire [1:0] ia,ib,isel,oy;\n"
            "INPAD pa(a,ia); INPAD pb(b,ib); INPAD ps(s,isel); OUTPAD po(oy,y);\n"
            r"\$bwmux #(.WIDTH(2)) choose (.A(ia),.B(ib),.S(isel),.Y(oy));" "\nendmodule\n")
    gold, gate = tmp_path / "gold.v", tmp_path / "gate.v"
    gold.write_text(body)
    gate.write_text(body)
    original = gold.read_bytes(), gate.read_bytes()
    script = eqy_script("unit", [gold], gate, "", liberty_files=[]).replace(
        "read_verilog -formal -sv ", "read_verilog -formal -sv -icells ", 1)
    commands = Commands(tmp_path)
    prepared, count, _, detail = eqy_pad_views(tmp_path, "unit", script,
        {"liberty": [], "types": {"INPAD", "OUTPAD"}, "defines": [], "include_dirs": []},
        [model], commands, None)
    assert prepared is not None and count == 0, detail
    assert "$bwmux" in (tmp_path / "core/gold.v").read_text()
    for side in ("gold", "gate"):
        read = prepared.split(f"[{side}]", 1)[1].split("[", 1)[0]
        output = tmp_path / (side + ".json")
        completed = commands.run(["yosys", "-Q", "-T", "-p",
            read + f"\nhierarchy -check -top unit\nwrite_json {output}\n"])
        assert completed.returncode == 0, completed.stdout
        cell = json.loads(output.read_text())["modules"]["unit"]["cells"]["choose"]
        assert cell["type"] == "$bwmux"
        assert cell["port_directions"] == {"A": "input", "B": "input", "S": "input", "Y": "output"}
    assert (gold.read_bytes(), gate.read_bytes()) == original



@pytest.mark.parametrize("different", [False, True])
def test_power_pad_boundary_keeps_paired_interfaces_consistent(tmp_path, different):
    if not shutil.which("eqy"):
        pytest.skip("Native EQY is required")
    gold, gate, liberty, model = [tmp_path / name for name in ("gold.v", "gate.v", "cells.lib", "pads.v")]
    interface = "module unit(input a,output y,output \\VDD! );\nPADGND supply(.GND(\\VDD! ));\n"
    gold.write_text(interface + "assign y=a; endmodule\n")
    gate.write_text(interface + "reg unused; always @(posedge a) unused <= \\VDD! ; "
        + "assign y=" + ("~a" if different else "a") + "; endmodule\n")
    liberty.write_text("library(neutral) {}\n")
    model.write_text("(* blackbox *) module PADGND(inout GND); endmodule\n")
    config = {"DESIGN_NAME": "unit", "VERILOG_FILES": [str(gold)], "DEFAULT_CORNER": "typical",
              "LIB": {"typical": [str(liberty)]}, "PAD_VERILOG_MODELS": [str(model)]}
    result = eqy(tmp_path, tmp_path, {}, Commands(tmp_path), state={"nl": str(gate)}, config=config)
    assert result["metrics"]["unproved_equivalence"] == int(different), result
    assert result["native_steps"][0]["status"] == ("FAIL" if different else "PASS"), result
    interfaces = []
    for side in ("gold", "gate"):
        ports = json.loads((tmp_path / "core" / (side + ".json")).read_text())["modules"]["unit"]["ports"]
        interfaces.append({name: port["direction"] for name, port in ports.items()})
    assert interfaces[0] == interfaces[1]
    assert interfaces[0]["VDD!"] == "output"


@pytest.mark.parametrize("modeled", [False, True])
@pytest.mark.parametrize("change", ["none", "core", "connection"])
def test_native_lef_completes_pad_ports_without_losing_supplied_ports(tmp_path, modeled, change):
    if not all(shutil.which(name) for name in ("yosys", "eqy")):
        pytest.skip("Native Yosys and EQY are required")
    gold, gate, liberty, model, lef = [tmp_path / name for name in
        ("gold.v", "gate.v", "cells.lib", "pads.v", "pads.lef")]
    model.write_text("(* blackbox *) module PADLINK #(parameter MODE=7)(inout PWR,output SENSE); endmodule\n")
    pins = [("PWR", "INOUT", "POWER"), ("GND_Q", "INOUT", "GROUND"),
            ("ANALOG_BUS", "INOUT", "SIGNAL"), ("BUS[4]", "INOUT", "SIGNAL"),
            ("BUS[5]", "INOUT", "SIGNAL")]
    if not modeled:
        pins.append(("SENSE", "OUTPUT", "SIGNAL"))
    lef.write_text('VERSION 5.8 ;\nBUSBITCHARS "[]" ;\nMACRO PADLINK\n CLASS PAD ;\n'
        + ''.join(f' PIN {pin}\n  DIRECTION {direction} ;\n  USE {use} ;\n END {pin}\n'
                  for pin, direction, use in pins) + 'END PADLINK\n')
    body = ("module unit(input a,output y,inout pwr,gnd,analog,b0,b1); wire sense;\n"
            "PADLINK link(.PWR(pwr),.GND_Q(gnd),.ANALOG_BUS(analog),.BUS({b1,b0}),.SENSE(sense));\n"
            "assign y=a^sense; endmodule\n")
    gold.write_text(body)
    gate.write_text(body.replace("a^sense", "~a^sense") if change == "core" else
                    body.replace("{b1,b0}", "{b0,b1}") if change == "connection" else body)
    liberty.write_text("library(neutral) {}\n")
    config = {"DESIGN_NAME": "unit", "VERILOG_FILES": [str(gold)], "DEFAULT_CORNER": "typical",
              "LIB": {"typical": [str(liberty)]}, "PAD_LEFS": [str(lef)],
              "PAD_VERILOG_MODELS": [str(model)] if modeled else []}
    result = eqy(tmp_path, tmp_path, {}, Commands(tmp_path), state={"nl": str(gate)}, config=config)
    rows = {row["name"]: row["status"] for row in result.get("native_steps", [])}
    assert rows["Yosys.EQY.Core"] == ("FAIL" if change != "none" else "PASS"), result
    assert rows["Yosys.Wrapper"] == ("FAIL" if change == "connection" else "PASS"), result
    module = json.loads((tmp_path / "pad_interfaces.json").read_text())["modules"]["PADLINK"]
    assert module["ports"]["BUS"]["offset"] == 4
    assert len(module["ports"]["BUS"]["bits"]) == 2
    assert module["ports"]["GND_Q"]["direction"] == "inout"
    assert module["ports"]["ANALOG_BUS"]["direction"] == "inout"
    assert module["ports"]["SENSE"]["direction"] == "output"
    if modeled:
        assert "MODE" in module["parameter_default_values"]


@pytest.mark.parametrize("change", ["none", "top", "core", "signal", "constant", "input", "output", "declared"])
def test_chip_eqy_allows_only_isolated_undeclared_pad_inout_networks(tmp_path, change):
    if not all(shutil.which(name) for name in ("yosys", "eqy")):
        pytest.skip("Native Yosys and EQY are required")
    gold, gate, model, liberty = [tmp_path / name for name in ("gold.v", "gate.v", "pads.v", "cells.lib")]
    model.write_text("(* blackbox *) module PADLINK(input A,output Y,inout PWR,"
                     "inout [1:0] BUS,input CTRL,output OBS); endmodule\n")
    liberty.write_text("library(neutral) {}\n")
    body = ("module unit(input a,output y,monitor); wire z,rail,other; wire [1:0] bus;\n"
            "PADLINK one(.A(a),.Y(z){one});\nPADLINK two(.A(z),.Y(y){two});\n"
            "assign monitor=z^a{logic}; endmodule\n")
    gold.write_text(body.format(one=",.PWR(rail)" if change == "declared" else "",
                               two=",.PWR(other)" if change == "declared" else "", logic=""))
    rail = {"top": "a", "signal": "z", "constant": "1'b0"}.get(change, "rail")
    extra = {"input": ",.CTRL(rail)", "output": ",.OBS(rail)"}.get(change, "")
    gate.write_text(body.format(one=f",.PWR({rail}),.BUS(bus){extra}",
                               two=f",.PWR({rail}),.BUS(bus)",
                               logic="^rail" if change == "core" else ""))
    config = {"DESIGN_NAME": "unit", "VERILOG_FILES": [str(gold)], "DEFAULT_CORNER": "typical",
              "LIB": {"typical": [str(liberty)]}, "PAD_VERILOG_MODELS": [str(model)]}
    result = eqy(tmp_path, tmp_path, {}, Commands(tmp_path), state={"nl": str(gate)}, config=config)
    rows = {row["name"]: row["status"] for row in result.get("native_steps", [])}
    assert rows["Yosys.Wrapper"] == ("PASS" if change == "none" else "FAIL"), result
    if change == "none":
        assert rows["Yosys.EQY.Core"] == "PASS", result
        assert result["metrics"]["final_lec_unproved"] == 0, result


@pytest.mark.parametrize("native_exit", [17, -11])
def test_eqy_pad_preparation_preserves_the_native_process_exit(tmp_path, monkeypatch, native_exit):
    import sys

    gold, gate, liberty, model = [tmp_path / name for name in ("gold.v", "gate.v", "cells.lib", "pads.v")]
    gold.write_text("module unit(input a,output y); PADLINK link(a,y); endmodule\n")
    gate.write_text(gold.read_text())
    model.write_text("(* blackbox *) module PADLINK(input A,output Y); endmodule\n")
    liberty.write_text("library(neutral) {}\n")
    config = {"DESIGN_NAME": "unit", "VERILOG_FILES": [str(gold)], "DEFAULT_CORNER": "typical",
              "LIB": {"typical": [str(liberty)]}, "PAD_VERILOG_MODELS": [str(model)]}
    commands = Commands(tmp_path)
    run = commands.run
    code = ("import os,signal; os.kill(os.getpid(),signal.SIGSEGV)" if native_exit < 0
            else f"raise SystemExit({native_exit})")
    monkeypatch.setattr(commands, "run", lambda argv: run([sys.executable, "-c", code]))
    result = eqy(tmp_path, tmp_path, {}, commands, state={"nl": str(gate)}, config=config)
    assert result["exit_code"] == native_exit
    assert result["metrics"] == {}
    assert not (tmp_path / "scratch").exists()


def test_xor_reuses_native_state_number(tmp_path):
    state = SimpleNamespace(metrics={"design__xor_difference__count": 3})
    commands = Commands(tmp_path)
    result = xor(tmp_path, tmp_path, {}, commands,
                 state=state, config={})
    assert result["ran"] and result["metrics"]["design__xor_difference__count"] == 3
    assert not commands.records and result["tool_seconds"] == 0


def test_absent_xor_views_are_not_a_zero_count(tmp_path):
    class EmptyState(dict):
        metrics = {}
    result = xor(tmp_path, tmp_path, {}, Commands(tmp_path), state=EmptyState(), config={})
    assert not result["ran"] and not result["metrics"]


def test_stream_xor_does_not_satisfy_finished_geometry(tmp_path):
    class FinishedState(dict):
        metrics = {"design__xor_difference__count": 0}
    state = FinishedState({"gds": "finished.gds", "mag_gds": "before.gds"})
    result = xor(tmp_path, tmp_path, {"metric": "unexplained_stream_xor"}, Commands(tmp_path),
                 state=state, config={"PRIMARY_GDSII_STREAMOUT_TOOL": "magic"})
    assert not result["ran"] and not result["metrics"]
    assert "core rectangle" in result["detail"]


@pytest.mark.parametrize("different", [False, True])
@pytest.mark.parametrize("sealed", [False, True])
def test_finished_geometry_uses_current_gds(tmp_path, different, sealed):
    pytest.importorskip("librelane")
    pya = pytest.importorskip("klayout.db")
    from librelane.common import Path as NativePath
    from librelane.config import Config
    from librelane.state import State
    from librelane_plugins.librelane_plugin_vibeic.signoff import FinishingXOR
    paths = []
    for side, edge in (("before", 100), ("finished", 99 if different else 100)):
        layout = pya.Layout()
        cell = layout.create_cell("unit")
        cell.shapes(layout.layer(1, 0)).insert(pya.Box(0, 0, edge, 100))
        path = tmp_path / f"{side}.gds"
        layout.write(str(path))
        paths.append(NativePath(str(path)))
    metrics = {"design__xor_difference__count": 0, "design__core__bbox": "0 0 1 1"}
    if sealed:
        metrics["design__seal_ring__verified"] = 1
        seal_step = tmp_path / "steps/seal_ring_and_die_identification"
        seal_step.mkdir(parents=True)
        (seal_step / "state_out.json").write_text(State({"gds": paths[0]}).dumps())
    state = State({"mag_gds": paths[0], "gds": paths[1]}, metrics=metrics)
    config, _ = Config.load({"DESIGN_NAME": "unit", "PDK": "sky130A",
        "VIBEIC_FINISHING_PRE_GDS": str(paths[0])},
        FinishingXOR.get_all_config_variables(), design_dir=str(tmp_path))
    config = config.copy(PRIMARY_GDSII_STREAMOUT_TOOL="magic")
    result = xor(tmp_path, tmp_path / "native", {"metric": "unexplained_stream_xor"}, Commands(tmp_path),
                 state=state, config=config)
    assert result["metrics"].get("unexplained_stream_xor") == int(different), result
    assert result["native_steps"][0]["status"] == ("FAIL" if different else "PASS"), result


@pytest.mark.parametrize("different", [False, True])
def test_original_klayout_xor_invocation(tmp_path, different):
    pytest.importorskip("librelane")
    pya = pytest.importorskip("klayout.db")
    from librelane.config import Config
    from librelane.common import Path as NativePath
    from librelane.state import State
    from librelane.steps.klayout import XOR
    if not shutil.which("klayout"):
        pytest.skip("Native KLayout is required")
    paths = []
    for side, edge in (("a", 100), ("b", 101 if different else 100)):
        layout = pya.Layout()
        cell = layout.create_cell("unit")
        cell.shapes(layout.layer(1, 0)).insert(pya.Box(0, 0, edge, 100))
        path = tmp_path / f"{side}.gds"
        layout.write(str(path))
        paths.append(NativePath(str(path)))
    config, _ = Config.load({"DESIGN_NAME": "unit", "PDK": "sky130A"},
                            XOR.get_all_config_variables(), design_dir=str(tmp_path))
    state = State({"mag_gds": paths[0], "klayout_gds": paths[1]})
    result = xor(tmp_path, tmp_path / "native", {}, Commands(tmp_path),
                 state=state, config=config)
    assert result["ran"], result
    assert result["metrics"]["design__xor_difference__count"] == int(different), result
    assert result["native_steps"][0]["status"] == ("FAIL" if different else "PASS"), result


def gls_fixture(project, *, different=False, annotated=True, cocotb=False, iopath="(1:1:1)", wire="(0.5:0.5:0.5)"):
    project.mkdir(parents=True, exist_ok=True)
    netlist, model, sdf = [project / name for name in ("netlist.v", "model.v", "timing.sdf")]
    operation = "~a" if different else "a"
    model.write_text("`timescale 1ns/1ps\nmodule delay_cell(input a, output y);\n"
                     f"assign y={operation}; specify (a=>y)=(1,1); endspecify endmodule\n")
    netlist.write_text("module unit(input a, output y);\ndelay_cell gate(.a(a),.y(y));\nendmodule\n")
    delays = f"(DELAY (ABSOLUTE (IOPATH a y {iopath} {iopath})))" if annotated else ""
    connection = ('(CELL (CELLTYPE "unit") (INSTANCE) (DELAY (ABSOLUTE '
                  f'(INTERCONNECT a gate/a {wire}))))\n') if annotated else ""
    sdf.write_text('(DELAYFILE (SDFVERSION "3.0") (DESIGN "unit") (DIVIDER /) (TIMESCALE 1ns)\n'
                   + connection + f'(CELL (CELLTYPE "delay_cell") (INSTANCE gate) {delays}))\n')
    benches = project / "phase2/stage1/sim"
    benches.mkdir(parents=True)
    if cocotb:
        tb = benches / "tb_unit.py"
        tb.write_text("import cocotb\nfrom cocotb.triggers import Timer\n"
            "@cocotb.test()\nasync def function(dut):\n"
            "    dut.a.value=0\n    await Timer(3,unit='ns')\n"
            "    dut.a.value=1\n    await Timer(3,unit='ns')\n    assert int(dut.y.value)==1\n")
    else:
        tb = benches / "tb_unit.v"
        tb.write_text("`timescale 1ns/1ps\nmodule tb_unit;\nreg a=0; wire y;\nunit dut(a,y);\n"
            "initial begin #5; a=1; #5;\n"
            "if(y!==1) begin $display(\"ORACLE_TB_DONE pass=0/1\"); $fatal(1,\"functional mismatch\"); end\n"
            "$display(\"ORACLE_TB_DONE pass=1/1\"); $finish; end\nendmodule\n")
    class NativeState(dict):
        metrics = {}
    state = NativeState(nl=str(netlist), sdf={"nom_tt": str(sdf)})
    config = {"DESIGN_NAME": "unit", "CELL_VERILOG_MODELS": [str(model)]}
    return state, config


def fixed_parameter_gls(project, *, binding=".MODE(0)", different=False):
    state, config = gls_fixture(project, different=different)
    rtl = project / "phase2/stage1/rtl/unit.v"
    rtl.parent.mkdir(parents=True)
    rtl.write_text("module unit #(parameter MODE=0)(input a,output y);\n"
                   "assign y=MODE ? ~a : a; endmodule\n")
    config.update(VERILOG_FILES=[str(rtl)], SYNTH_PARAMETERS=["MODE=0"])
    bench = project / "phase2/stage1/sim/tb_unit.v"
    bench.write_text(bench.read_text().replace("unit dut", f"unit #({binding}) dut"))
    return state, config


@pytest.mark.parametrize("arm", GLS_ARMS)
@pytest.mark.parametrize("binding", [".MODE(0)", ".MODE(1-1)", "0"])
def test_gls_replays_realized_parameterized_hdl_case(tmp_path, arm, binding):
    if not all(shutil.which(name) for name in ("yosys", *GLS_ARMS[arm].executables)):
        pytest.skip("Native elaboration and simulation tools are required")
    project, directory = tmp_path / "project", tmp_path / "run"
    directory.mkdir()
    state, config = fixed_parameter_gls(project, binding=binding)
    result = gls(project, directory, {"simulator": arm}, Commands(directory), state=state, config=config)
    assert result["native_steps"][0]["status"] == "PASS", result
    assert result["metrics"]["gls_failures"] == 0, result
    if GLS_ARMS[arm].owns_timing:
        assert result["metrics"]["sdf_delays_applied"] > 0
        assert result["metrics"]["sdf_annotation_errors"] == 0


@pytest.mark.parametrize("arm", GLS_ARMS)
def test_gls_prepared_parameter_case_keeps_local_include(tmp_path, arm):
    if not all(shutil.which(name) for name in ("yosys", *GLS_ARMS[arm].executables)):
        pytest.skip("Native elaboration and simulation tools are required")
    project, directory = tmp_path / "project", tmp_path / "run"
    directory.mkdir()
    state, config = fixed_parameter_gls(project)
    bench = project / "phase2/stage1/sim/tb_unit.v"
    (bench.parent / "values.vh").write_text("`define EXPECTED_OUTPUT 1\n")
    bench.write_text('`include "values.vh"\n' + bench.read_text()
                     .replace("if(y!==1)", "if(y!==`EXPECTED_OUTPUT)"))
    result = gls(project, directory, {"simulator": arm}, Commands(directory), state=state, config=config)
    assert result["native_steps"][0]["status"] == "PASS", result["detail"]
    assert result["metrics"]["gls_failures"] == 0


@pytest.mark.parametrize("arm", GLS_ARMS)
def test_gls_realized_parameters_keep_actual_gate_failure(tmp_path, arm):
    if not all(shutil.which(name) for name in ("yosys", *GLS_ARMS[arm].executables)):
        pytest.skip("Native elaboration and simulation tools are required")
    project, directory = tmp_path / "project", tmp_path / "run"
    directory.mkdir()
    state, config = fixed_parameter_gls(project, different=True)
    result = gls(project, directory, {"simulator": arm}, Commands(directory), state=state, config=config)
    assert result["native_steps"][0]["status"] == "FAIL", result
    assert result["metrics"]["gls_failures"] == 1, result


@pytest.mark.parametrize("arm", GLS_ARMS)
def test_gls_different_same_width_parameter_is_unmeasured(tmp_path, arm):
    if not all(shutil.which(name) for name in ("yosys", *GLS_ARMS[arm].executables)):
        pytest.skip("Native elaboration and simulation tools are required")
    project, directory = tmp_path / "project", tmp_path / "run"
    directory.mkdir()
    state, config = fixed_parameter_gls(project, binding=".MODE(1)")
    result = gls(project, directory, {"simulator": arm}, Commands(directory), state=state, config=config)
    assert result["native_steps"][0]["status"] == "NOT_MEASURED", result
    assert "gls_failures" not in result["metrics"], result


def test_gls_root_localparam_cannot_force_a_matching_gate_binding(tmp_path):
    if not all(shutil.which(name) for name in ("yosys", "verilator")):
        pytest.skip("Native elaboration and simulation tools are required")
    project, directory = tmp_path / "project", tmp_path / "run"
    directory.mkdir()
    state, config = fixed_parameter_gls(project, binding=".MODE(MODE)", different=True)
    config["SYNTH_PARAMETERS"] = ["MODE=1"]
    bench = project / "phase2/stage1/sim/tb_unit.v"
    bench.write_text(bench.read_text().replace("module tb_unit;", "module tb_unit; localparam MODE=0;"))
    result = gls(project, directory, {"simulator": "verilator"}, Commands(directory), state=state, config=config)
    assert result["native_steps"][0]["status"] == "NOT_MEASURED", result
    assert "gls_failures" not in result["metrics"], result


def test_gls_compares_the_native_physical_default_not_the_simulation_default(tmp_path):
    if not all(shutil.which(name) for name in ("yosys", "iverilog", "vvp")):
        pytest.skip("Native elaboration and simulation tools are required")
    project, directory = tmp_path / "project", tmp_path / "run"
    directory.mkdir()
    state, config = fixed_parameter_gls(project, different=True)
    config["SYNTH_PARAMETERS"] = []
    Path(config["VERILOG_FILES"][0]).write_text(
        "`ifdef SYNTHESIS\n`define UNIT_MODE 1\n`else\n`define UNIT_MODE 0\n`endif\n"
        "module unit #(parameter MODE=`UNIT_MODE)(input a,output y);\n"
        "assign y=MODE ? ~a : a; endmodule\n")
    result = gls(project, directory, {"simulator": "icarus"}, Commands(directory), state=state, config=config)
    assert result["native_steps"][0]["status"] == "NOT_MEASURED", result
    assert "gls_failures" not in result["metrics"], result


@pytest.mark.parametrize("arm", GLS_ARMS)
def test_gls_keeps_forwarded_root_binding_for_selected_valid_gate_case(tmp_path, arm):
    if not all(shutil.which(name) for name in ("yosys", *GLS_ARMS[arm].executables)):
        pytest.skip("Native elaboration and simulation tools are required")
    project, directory = tmp_path / "project", tmp_path / "run"
    directory.mkdir()
    state, config = fixed_parameter_gls(project, binding=".MODE(MODE)")
    bench = project / "phase2/stage1/sim/tb_unit.v"
    bench.write_text(bench.read_text().replace("module tb_unit;", "module tb_unit #(parameter MODE=1);")
        .replace("unit #(.MODE(MODE)) dut(a,y);", "generate if (MODE != 0) begin\n"
                 "missing_default unavailable();\nend endgenerate\n"
                 "unit #(.MODE(MODE)) dut(a,y);"))
    original = bench.read_bytes()
    result = gls(project, directory, {"simulator": arm}, Commands(directory), state=state, config=config)
    assert result["native_steps"][0]["status"] == "PASS", result
    assert result["metrics"]["gls_failures"] == 0, result
    assert bench.read_bytes() == original


@pytest.mark.parametrize("simulator", ["icarus", "verilator"])
@pytest.mark.parametrize("different", [False, True])
def test_gls_reads_bench_packages_and_helpers_without_replacing_native_dut(tmp_path, simulator, different):
    needed = ("iverilog", "vvp", "sv2v") if simulator == "icarus" else ("verilator",)
    if not all(shutil.which(name) for name in needed):
        pytest.skip("Native GLS compilers and SystemVerilog converter are required")
    project, directory = tmp_path / "project", tmp_path / "run"
    directory.mkdir()
    state, config = gls_fixture(project, different=different)
    rtl = project / "phase2/stage1/rtl"
    rtl.mkdir()
    package = rtl / "control_pkg.sv"
    package.write_text("package control_pkg;\n"
        "typedef enum logic {CLEAR, SET} state_t;\n"
        "typedef struct packed {state_t state;} packet_t;\n"
        "function automatic logic enabled(packet_t packet);\n"
        "return packet.state inside {SET}; endfunction\nendpackage\n")
    conflicting = rtl / "unit.v"
    conflicting.write_text("module unit(input a,output y);assign y="
                           + ("a" if different else "~a") + ";endmodule\n")
    supplied = project / "input/vendor_rtl/auxiliary"
    supplied.mkdir(parents=True)
    helper = supplied / "bench_driver.sv"
    helper.write_text("module bench_driver(input control_pkg::packet_t packet,output a);\n"
                      "assign a=control_pkg::enabled(packet); endmodule\n")
    bench = project / "phase2/stage1/sim/tb_unit.v"
    bench.write_text("`timescale 1ns/1ps\nmodule tb_unit;\n"
        "control_pkg::packet_t packet; wire a,y;\n"
        "bench_driver source(.packet(packet),.a(a));\n"
        "unit dut(.a(a),.y(y));\n"
        "initial begin packet.state=control_pkg::CLEAR; #5;\n"
        "packet.state=control_pkg::SET; #5;\n"
        "if(y!==1) begin $display(\"ORACLE_TB_DONE pass=0/1\"); $fatal(1,\"functional mismatch\"); end\n"
        "$display(\"ORACLE_TB_DONE pass=1/1\"); $finish; end\nendmodule\n")
    originals = {path: path.read_bytes() for path in (package, conflicting, helper, bench, Path(state["nl"]))}
    result = gls(project, directory, {"simulator": simulator}, Commands(directory), state=state, config=config)
    diagnostic = json.dumps({"detail": result["detail"], "native_steps": result["native_steps"]}, indent=2)
    assert [row["status"] for row in result["native_steps"]] == ["FAIL" if different else "PASS"], diagnostic
    assert result["native_steps"][0]["tests"] == 1, result
    assert result["native_steps"][0]["failures"] == int(different), result
    assert result["metrics"]["gls_failures"] == int(different), result
    if simulator == "icarus":
        assert result["metrics"]["sdf_delays_applied"] > 0, result
        assert result["metrics"]["sdf_annotation_errors"] == 0, result
    assert all(path.read_bytes() == body for path, body in originals.items())


@pytest.mark.parametrize("severity", ["fatal", "error", "lowered_fatal", "none"])
def test_gls_preserves_authored_severity_after_an_earlier_pass(tmp_path, severity):
    if not all(shutil.which(name) for name in ("iverilog", "vvp", "sv2v")):
        pytest.skip("Native Icarus and sv2v are required")
    project, directory = tmp_path / "project", tmp_path / "run"
    directory.mkdir()
    state, config = gls_fixture(project)
    support = project / "phase2/stage1/rtl/control_pkg.sv"
    support.parent.mkdir()
    support.write_text("package control_pkg; typedef logic bit_t; endpackage\n")
    bench = project / "phase2/stage1/sim/tb_unit.v"
    terminal = {
        "fatal": '$fatal(1,"later authored check failed");',
        "error": '$error("later authored check failed"); $finish;',
        "lowered_fatal": '$display("Fatal [1] authored check failed"); $finish(1);',
        "none": '$finish;',
    }[severity]
    bench.write_text("`timescale 1ns/1ps\nmodule tb_unit;\n"
        "control_pkg::bit_t a=0; wire y;\nunit dut(.a(a),.y(y));\n"
        "initial begin #5; a=1; #5;\n"
        'if(y!==1) $fatal(1,"native timing fixture failed");\n'
        '$display("ORACLE_TB_DONE pass=1/1"); #1;\n'
        + terminal + "\nend\nendmodule\n")
    original = bench.read_bytes()
    result = gls(project, directory, {}, Commands(directory), state=state, config=config)
    logs = {str(path): path.read_text() for path in directory.rglob("command_*.log")}
    diagnostic = json.dumps({"result": result, "native_logs": logs}, indent=2)
    row, = result["native_steps"]
    assert row["status"] == ("PASS" if severity == "none" else "FAIL"), diagnostic
    assert row["exit_code"] == int(severity == "fatal"), diagnostic
    assert row["sdf_delays_applied"] > 0 and row["sdf_errors"] == 0, diagnostic
    assert result["metrics"]["gls_failures"] == int(severity != "none"), diagnostic
    assert any('ORACLE_TB_DONE pass=1/1' in text for text in logs.values()), diagnostic
    if severity == "fatal":
        assert any("ORACLE_TB_DONE pass=1/1\nFATAL:" in text
                   for text in logs.values()), diagnostic
    assert bench.read_bytes() == original


def test_gls_lowered_bench_preserves_declared_time_unit_and_native_path_delay(tmp_path):
    if not all(shutil.which(name) for name in ("iverilog", "vvp", "sv2v")):
        pytest.skip("Native Icarus and SystemVerilog converter are required")
    project, directory = tmp_path / "project", tmp_path / "run"
    directory.mkdir()
    state, config = gls_fixture(project)
    supplied = project / "input/vendor_rtl/auxiliary"
    supplied.mkdir(parents=True)
    support = supplied / "support.sv"
    support.write_text("package payload_pkg;\n"
        "typedef struct packed {logic value;} word_t; endpackage\n"
        "module bench_driver(input payload_pkg::word_t word,output a);\n"
        "assign a=word.value; endmodule\n")
    bench = project / "phase2/stage1/sim/tb_unit.v"
    bench.write_text("`timescale 1ns/1ps\nmodule tb_unit;\n"
        "payload_pkg::word_t word; wire a,y; realtime start;\n"
        "bench_driver source(.word(word),.a(a));\n"
        "unit dut(.a(a),.y(y));\n"
        "initial begin word.value=0; #10; start=$realtime; word.value=1; @(posedge y);\n"
        "$display(\"NATIVE_PATH_DELAY_NS %.3f\",$realtime-start);\n"
        "if ($realtime-start != 1.5) begin $display(\"ORACLE_TB_DONE pass=0/1\"); $fatal; end\n"
        "$display(\"ORACLE_TB_DONE pass=1/1\"); $finish; end\nendmodule\n")
    originals = {path: path.read_bytes() for path in (support, bench, Path(state["nl"]))}
    result = gls(project, directory, {}, Commands(directory), state=state, config=config)
    diagnostic = json.dumps({"detail": result["detail"], "native_steps": result["native_steps"]}, indent=2)
    assert result["native_steps"][0]["status"] == "PASS", diagnostic
    assert result["native_steps"][0]["tests"] == 1, diagnostic
    assert result["metrics"]["gls_failures"] == 0, result
    assert result["metrics"]["sdf_delays_applied"] > 0, result
    assert result["metrics"]["sdf_annotation_errors"] == 0, result
    assert all(path.read_bytes() == body for path, body in originals.items())


def test_gls_verilator_selects_functional_library_flop_model(tmp_path):
    if not shutil.which("verilator"):
        pytest.skip("Native Verilator is required")
    project, directory = tmp_path / "project", tmp_path / "run"
    project.mkdir()
    directory.mkdir()
    model = project / "library.v"
    model.write_text('''`timescale 1ns/1ps
module library_ff(input CLK,D,RESET_B,output reg Q);
`ifdef FUNCTIONAL
always @(posedge CLK or negedge RESET_B)
  if(!RESET_B) Q<=0; else Q<=D;
`else
wire CLK_delayed,D_delayed,RESET_B_delayed;
reg notifier;
always @(posedge CLK_delayed or negedge RESET_B_delayed)
  if(!RESET_B_delayed) Q<=0; else Q<=D_delayed;
specify
$recrem(posedge RESET_B,posedge CLK,0,0,notifier,,,RESET_B_delayed,CLK_delayed);
$setuphold(posedge CLK,posedge D,0,0,notifier,,,CLK_delayed,D_delayed);
$setuphold(posedge CLK,negedge D,0,0,notifier,,,CLK_delayed,D_delayed);
endspecify
`endif
endmodule
''')
    netlist = project / "netlist.v"
    netlist.write_text('''module unit(input clk,reset_n,d,output q);
library_ff storage(.CLK(clk),.D(d),.RESET_B(reset_n),.Q(q));
endmodule
''')
    sdf = project / "timing.sdf"
    sdf.write_text('(DELAYFILE (SDFVERSION "3.0") (DESIGN "unit") (TIMESCALE 1ns))\n')
    bench = project / "phase2/stage1/sim/tb_unit.v"
    bench.parent.mkdir(parents=True)
    bench.write_text('''`timescale 1ns/1ps
module tb_unit;
reg clk=0; always #5 clk=~clk;
reg reset_n=0,d=1; wire q;
unit dut(.clk(clk),.reset_n(reset_n),.d(d),.q(q));
initial begin
  #2 reset_n=1; #4;
  $display("NATIVE_FF_Q_AFTER_CLOCK %b",q);
  if(q!==1) begin $display("ORACLE_TB_DONE pass=0/1"); $fatal(1,"flop did not capture high"); end
  d=0; #1;
  if(q!==1) begin $display("ORACLE_TB_DONE pass=0/1"); $fatal(1,"flop changed before a clock edge"); end
  #9;
  if(q!==0) begin $display("ORACLE_TB_DONE pass=0/1"); $fatal(1,"flop did not capture low"); end
  $display("ORACLE_TB_DONE pass=1/1"); $finish;
end
endmodule
''')
    originals = {path: path.read_bytes() for path in (model, netlist, sdf, bench)}
    result = gls(project, directory, {"simulator": "verilator"}, Commands(directory),
                 state={"nl": str(netlist), "sdf": {"nom_tt": str(sdf)}},
                 config={"DESIGN_NAME": "unit", "DEFAULT_CORNER": "nom_tt",
                         "CELL_VERILOG_MODELS": [str(model)]})
    diagnostic = json.dumps({"result": result, "native_logs": {
        str(path): path.read_text() for path in directory.rglob("command_*.log")}}, indent=2)
    assert [row["status"] for row in result["native_steps"]] == ["PASS"], diagnostic
    assert result["native_steps"][0]["tests"] == 1, diagnostic
    assert result["native_steps"][0]["passed"] == 1, diagnostic
    assert result["metrics"]["gls_failures"] == 0, diagnostic
    assert "sdf_delays_applied" not in result["metrics"], diagnostic
    assert all(path.read_bytes() == body for path, body in originals.items())


@pytest.mark.parametrize("failure", ["functional", "sdf"])
def test_gls_known_native_failure_does_not_launch_bulk_functional_replay(tmp_path, failure):
    if not all(shutil.which(name) for name in ("iverilog", "vvp", "cocotb-config")):
        pytest.skip("Native Icarus and cocotb are required")
    project, directory = tmp_path / "project", tmp_path / "run"
    directory.mkdir()
    state, config = gls_fixture(project, different=failure == "functional")
    if failure == "sdf":
        sdf = Path(state["sdf"]["nom_tt"])
        sdf.write_text(sdf.read_text().replace("IOPATH a y", "IOPATH missing y"))
    sentinel = tmp_path / "bulk_was_executed"
    bench = project / "phase2/stage1/sim/tb_bulk.py"
    bench.write_text("import cocotb\nfrom pathlib import Path\nfrom cocotb.triggers import Timer\n"
        "@cocotb.test()\nasync def bulk(dut):\n"
        f"    Path({str(sentinel)!r}).write_text('executed')\n"
        "    dut.a.value=0\n    await Timer(5,unit='ns')\n    assert int(dut.y.value)==1\n")
    result = gls(project, directory, {"stop_on_failure": True, "functional_simulator": "verilator"},
                 Commands(directory), state=state, config=config)
    assert any(row["status"] == "FAIL" for row in result["native_steps"]), result
    assert not sentinel.exists(), "Bulk replay ran after a complete native failing check"
    assert any(not row["ran"] and row["status"] == "NOT_MEASURED"
               for row in result["native_steps"]), result
    assert result["metrics"]["gls_failures"] > 0
    from flow_engine import ToolResult, evaluate
    assert evaluate(ToolResult(**result), []) == "FAIL"


@pytest.mark.parametrize("annotated", [True, False])
def test_gls_probe_pass_or_unmeasured_keeps_full_suite_and_corners(tmp_path, annotated):
    if not all(shutil.which(name) for name in ("iverilog", "vvp", "cocotb-config")):
        pytest.skip("Native Icarus and cocotb are required")
    project, directory = tmp_path / "project", tmp_path / "run"
    directory.mkdir()
    state, config = gls_fixture(project, annotated=annotated)
    sdf = state["sdf"]["nom_tt"]
    state["sdf"] = {corner: sdf for corner in ("nom_tt", "min_ff", "max_ss")}
    bench = project / "phase2/stage1/sim/tb_python.py"
    bench.write_text("import cocotb\nfrom cocotb.triggers import Timer\n"
        "@cocotb.test()\nasync def original_check(dut):\n"
        "    dut.a.value=0\n    await Timer(5,unit='ns')\n"
        "    dut.a.value=1\n    await Timer(5,unit='ns')\n    assert int(dut.y.value)==1\n")
    result = gls(project, directory, {"corners": "all", "stop_on_failure": True},
                 Commands(directory), state=state, config=config)
    assert len(result["native_steps"]) == 6, result
    assert all(row["ran"] for row in result["native_steps"]), result
    assert {row["status"] for row in result["native_steps"]} == (
        {"PASS"} if annotated else {"NOT_MEASURED"}), result
    if annotated:
        assert result["metrics"]["gls_failures"] == 0
    else:
        assert "gls_failures" not in result["metrics"]


@pytest.mark.parametrize("different,annotated,expected", [
    (False, True, "PASS"), (True, True, "FAIL"), (False, False, "NOT_MEASURED"),
])
@pytest.mark.parametrize("cocotb", [False, True])
@pytest.mark.parametrize("arm", GLS_ARMS)
def test_native_gls_annotations_and_function(tmp_path, different, annotated, expected, cocotb, arm):
    role = GLS_ARMS[arm]
    if not all(shutil.which(name) for name in role.executables):
        pytest.skip(f"Native {arm} is required")
    if not role.owns_timing and not annotated:
        expected = "PASS"
    if cocotb and not shutil.which("cocotb-config"):
        pytest.skip("Native cocotb is required")
    project, directory = tmp_path / "project", tmp_path / "run"
    directory.mkdir()
    state, config = gls_fixture(project, different=different, annotated=annotated, cocotb=cocotb)
    result = gls(project, directory, {"simulator": arm}, Commands(directory), state=state, config=config)
    assert result["native_steps"][0]["status"] == expected, result
    if expected == "NOT_MEASURED":
        assert "gls_failures" not in result["metrics"]
    else:
        assert result["metrics"]["gls_failures"] == int(different), result
        assert result["metrics"]["final_gls_function_timing_errors"] == int(different), result
        if role.owns_timing:
            assert result["metrics"]["sdf_delays_applied"] > 0, result
    if not role.owns_timing:
        assert "sdf_delays_applied" not in result["metrics"]
        assert "sdf_annotation_errors" not in result["metrics"]
    assert not (directory / "result.json").exists()


@pytest.mark.parametrize("different", [False, True])
def test_gls_reuses_existing_bench_through_native_chip_preparation(tmp_path, different):
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Native Icarus is required")
    project, directory = tmp_path / "project", tmp_path / "run"
    directory.mkdir()
    state, config = gls_fixture(project, different=different)
    netlist = Path(state["nl"])
    netlist.write_text(netlist.read_text().replace(
        "module unit(input a, output y);", "module unit(a,y);\ninout a; output y;"))
    bench = project / "phase2/stage1/sim/tb_unit.v"
    bench.write_text(bench.read_text().replace("unit dut(a,y)", "core_unit dut(.a(a),.y(y))"))
    original = bench.read_bytes()
    rtl = project / "phase2/stage1/rtl/core.v"
    rtl.parent.mkdir()
    rtl.write_text("module core_unit(input a,output y); assign y=a; endmodule\n")
    docs = project / "phase1/generated_docs"
    docs.mkdir(parents=True)
    (docs / "L9_INTEGRATION_SPEC.json").write_text(json.dumps({"top_module": "core_unit"}))
    chip = project / "work/flow/chip"
    chip.mkdir(parents=True)
    (chip / "config.json").write_text(json.dumps({"DESIGN_NAME": "unit", "VERILOG_FILES": [str(rtl)]}))
    (chip / "preparation.json").write_text(json.dumps({"pads": {}, "ports": [
        {"name": "a", "direction": "input", "width": 1},
        {"name": "y", "direction": "output", "width": 1}]}))
    (chip / "wrapper.v").write_text(
        "module unit(input a,output y);\ncore_unit u_core(.a(a),.y(y)); endmodule\n")
    result = gls(project, directory, {}, Commands(directory), state=state, config=config)
    row, = result["native_steps"]
    assert row["status"] == ("FAIL" if different else "PASS"), result
    assert result["metrics"]["gls_failures"] == int(different), result
    assert row["dut_binding"]["from"] == "core_unit"
    assert row["sdf_delays_applied"] > 0 and row["sdf_errors"] == 0
    assert row["failures"] == int(different)
    assert bench.read_bytes() == original
    emitted = (directory / "corner_1/annotated_tb.v").read_text()
    assert "unit dut(.a(flow_input_0),.y(y))" in emitted
    assert "assign flow_input_0 = a;" in emitted
    assert "if(y!==1)" in emitted


@pytest.mark.parametrize("wrong_image", [False, True])
def test_gls_resolves_memory_images_beside_the_original_bench(tmp_path, wrong_image):
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Native Icarus is required")
    project, directory = tmp_path / "project", tmp_path / "run"
    directory.mkdir()
    state, config = gls_fixture(project)
    bench = project / "phase2/stage1/sim/tb_unit.v"
    image = bench.parent / "data/firmware.mem"
    image.parent.mkdir()
    image.write_text("00\n" if wrong_image else "01\n")
    bench.write_text('`timescale 1ns/1ps\nmodule tb_unit;\nreg a; wire y; reg [7:0] memory[0:0];\n'
        'unit dut(a,y);\ninitial begin $readmemh("data/firmware.mem",memory);\n'
        'a=memory[0][0]; #5;\n'
        'if(y!==1) begin $display("ORACLE_TB_DONE pass=0/1"); $fatal(1,"wrong image"); end\n'
        '$display("ORACLE_TB_DONE pass=1/1"); $finish; end\nendmodule\n')
    originals = {path: path.read_bytes() for path in [bench, image]}
    result = gls(project, directory, {}, Commands(directory), state=state, config=config)
    log = (directory / "corner_1/command_2.log").read_text()
    assert "Unable to open" not in log, log
    row, = result["native_steps"]
    assert row["status"] == ("FAIL" if wrong_image else "PASS"), result
    assert row["memory_files"] == {"data/firmware.mem": str(image.resolve())}
    assert result["metrics"]["gls_failures"] == int(wrong_image), result
    assert {path: path.read_bytes() for path in originals} == originals


def test_gls_names_missing_native_inputs(tmp_path):
    result = gls(tmp_path, tmp_path, {}, Commands(tmp_path), state={}, config={})
    assert not result["ran"] and "State netlist" in result["detail"]


@pytest.mark.parametrize("corner", ["unknown_tt_025C_1v80", "typical", "default"])
def test_gls_refuses_unknown_sdf_corner_prefix(tmp_path, corner):
    if not all(shutil.which(tool) for tool in ("iverilog", "vvp")):
        pytest.skip("Native Icarus is required")
    project, directory = tmp_path / "project", tmp_path / "run"
    directory.mkdir()
    state, config = gls_fixture(project)
    state["sdf"] = {corner: next(iter(state["sdf"].values()))}
    result = gls(project, directory, {"corners": "all"}, Commands(directory), state=state, config=config)
    row = result["native_steps"][0]
    assert row["status"] == "NOT_MEASURED", result
    assert not row["ran"] and corner in row["detail"], row
    assert "gls_failures" not in result["metrics"], result


@pytest.mark.parametrize("corner,delay", [("min_ff_025C_1v80", 1),
                                        ("nom_tt_025C_1v80", 2),
                                        ("max_ss_025C_1v80", 3)])
@pytest.mark.parametrize("cocotb", [False, True])
def test_gls_annotates_the_native_delay_field_for_each_rc_corner(tmp_path, corner, delay, cocotb):
    if not all(shutil.which(tool) for tool in ("iverilog", "vvp")):
        pytest.skip("Native Icarus is required")
    if cocotb and not shutil.which("cocotb-config"):
        pytest.skip("Native cocotb is required")
    project, directory = tmp_path / "project", tmp_path / "run"
    directory.mkdir()
    state, config = gls_fixture(project, cocotb=cocotb)
    sdf = Path(state["sdf"]["nom_tt"])
    sdf.write_text(sdf.read_text().replace("(1:1:1)", "(1:2:3)"))
    state["sdf"] = {corner: str(sdf)}
    config["DEFAULT_CORNER"] = corner
    bench = next((project / "phase2/stage1/sim").iterdir())
    if cocotb:
        bench.write_text("import cocotb\nfrom cocotb.triggers import Timer,RisingEdge\n"
            "from cocotb.utils import get_sim_time\n@cocotb.test()\nasync def delay_field(dut):\n"
            "    dut.a.value=0\n    await Timer(10,unit='ns')\n"
            "    start=get_sim_time(unit='ns')\n    dut.a.value=1\n"
            "    await RisingEdge(dut.y)\n"
            f"    assert abs(float(get_sim_time(unit='ns')-start)-{delay + .5}) < .001\n")
    else:
        bench.write_text("`timescale 1ns/1ps\nmodule tb_unit;\nreg a=0;wire y;realtime start;\n"
            "unit dut(a,y);initial begin #10;start=$realtime;a=1;@(posedge y);\n"
            f"if ($realtime-start != {delay + .5}) begin $display(\"ORACLE_TB_DONE pass=0/1\");$fatal;end\n"
            "$display(\"ORACLE_TB_DONE pass=1/1\");$finish;end\nendmodule\n")
    result = gls(project, directory, {}, Commands(directory), state=state, config=config)
    assert result["native_steps"][0]["status"] == "PASS", result


@pytest.mark.parametrize("physical", [False, True])
def test_gls_compiles_one_cocotb_model_for_all_45_independent_replays(tmp_path, physical):
    if not all(shutil.which(tool) for tool in ("iverilog", "vvp", "cocotb-config")):
        pytest.skip("Native Icarus and cocotb are required")
    import re
    import xml.etree.ElementTree as ET
    project, directory = tmp_path / "project", tmp_path / "run"
    directory.mkdir()
    state, config = gls_fixture(project, cocotb=True)
    if physical:
        model = Path(config["CELL_VERILOG_MODELS"][0])
        model.write_text(model.read_text() + "module utility(inout rail); endmodule\n")
        lef = project / "utility.lef"
        lef.write_text("MACRO utility\n CLASS CORE SPACER ;\n PIN rail\n"
                       " DIRECTION INOUT ;\n USE POWER ;\n END rail\nEND utility\n")
        config["CELL_LEFS"] = [str(lef)]
        netlist = Path(state["nl"])
        netlist.write_text(netlist.read_text().replace("endmodule", "wire rail;\n"
            "utility physical_cell(.rail(rail));\nendmodule"))
    originals = {path: path.read_bytes() for path in (Path(state["nl"]), Path(state["sdf"]["nom_tt"]))}
    benches = []
    for index in range(5):
        bench = project / f"phase2/stage1/sim/tb_case_{index}.py"
        bench.write_text("import cocotb\nfrom cocotb.triggers import Timer\n"
            f"@cocotb.test()\nasync def case_{index}(dut):\n"
            f"    dut.a.value=0\n    await Timer({5 + index},unit='ns')\n"
            "    assert int(dut.y.value)==0\n    dut.a.value=1\n"
            "    await Timer(5,unit='ns')\n    assert int(dut.y.value)==1\n")
        benches.append(str(bench))
    sdf = state["sdf"]["nom_tt"]
    state["sdf"] = {f"{rc}_{pvt}": sdf for rc in ("min", "nom", "max") for pvt in ("ff", "tt", "ss")}
    commands = Commands(directory)
    result = gls(project, directory, {"corners": "all", "testbenches": benches}, commands,
                 state=state, config=config)
    assert len(result["native_steps"]) == 45 and all(
        row["status"] == "PASS" for row in result["native_steps"]), result
    assert result["metrics"]["sdf_annotation_errors"] == result["metrics"]["gls_failures"] == 0
    for index in range(45):
        names = [row.attrib["name"] for row in ET.parse(directory / f"corner_{index + 1}/results.xml").iter("testcase")]
        assert names == [f"case_{index % 5}"], names
    compiles = sum(len(re.findall(r"(?m)^(?:\S*/)?iverilog -o ", Path(record["log"]).read_text()))
                   for record in commands.records)
    assert compiles == 1, f"Native Icarus compiled {compiles} times for 45 replays"
    assert json.loads((directory / "gls.json").read_text())["physical_only_types_omitted"] == []
    assert {path: path.read_bytes() for path in originals} == originals


@pytest.mark.parametrize("different", [False, True])
def test_gls_reuses_each_hdl_binary_and_keeps_all_corner_failures(tmp_path, different):
    if not all(shutil.which(tool) for tool in ("iverilog", "vvp")):
        pytest.skip("Native Icarus is required")
    project, directory = tmp_path / "project", tmp_path / "run"
    directory.mkdir()
    state, config = gls_fixture(project)
    original = project / "phase2/stage1/sim/tb_unit.v"
    second = original.with_name("tb_second.v")
    second.write_text(original.read_text().replace("module tb_unit", "module tb_second").replace(
        "if(y!==1)", "if(y!==0)" if different else "if(y!==1)"))
    sdf = state["sdf"]["nom_tt"]
    state["sdf"] = {rc: sdf for rc in ("min_ff", "nom_tt", "max_ss")}
    commands = Commands(directory)
    result = gls(project, directory, {"corners": "all", "testbenches": [str(original), str(second)]},
                 commands, state=state, config=config)
    assert [row["status"] for row in result["native_steps"]] == ["PASS", "FAIL" if different else "PASS"] * 3
    assert result["metrics"]["gls_failures"] == 3 * different
    assert sum(record["command"][0] == "vvp" for record in commands.records) == 6
    assert sum(record["command"][0] == "iverilog" for record in commands.records) == 2


def declared_vector_chip_fixture(project, *, different=False):
    from testbench_gen import emit_unit_tbs

    state, config = gls_fixture(project, different=different)
    rtl = project / "phase2/stage1/rtl"
    rtl.mkdir(parents=True)
    (rtl / "core_unit.v").write_text(
        "module core_unit(input clk,rst_n,input [7:0] message,output [7:0] digest); "
        "assign digest=message; endmodule\n")
    docs = project / "phase1/generated_docs"
    docs.mkdir(parents=True)
    cases = [{"name": f"vector_{index}", "kind": "known_answer_vector",
              "inputs": {"message": value}, "expected_outputs": {"digest": value},
              "citation": "Input vector table", "source": "input_document",
              "evidence": "input/docs/spec.md"}
             for index, value in enumerate(("00", "a5", "5a", "ff"))]
    (docs / "L10_TEST_CASES.json").write_text(json.dumps({"test_cases": cases}))
    assert emit_unit_tbs(project, top="core_unit", scaffold=False, case_stated=True) == 4
    benches = sorted((project / "phase2/stage1/sim/tb").glob("*.v"))
    model = Path(config["CELL_VERILOG_MODELS"][0])
    model.write_text(model.read_text() + "module clock_cell(input a,output y); "
        "assign y=a; specify (a=>y)=(1,1); endspecify endmodule\n")
    Path(state["nl"]).write_text(
        "module chip_unit(input clk,rst_n,input [7:0] message,output [7:0] digest);\n"
        "wire delayed_clk; reg [7:0] stored; clock_cell clock_input(.a(clk),.y(delayed_clk));\n"
        "always @(posedge delayed_clk) stored<=message;\n"
        + "\n".join(f"delay_cell gate{bit}(.a(stored[{bit}]),.y(digest[{bit}]));" for bit in range(8))
        + "\nendmodule\n")
    Path(state["sdf"]["nom_tt"]).write_text(
        '(DELAYFILE (SDFVERSION "3.0") (DESIGN "chip_unit") (DIVIDER /) (TIMESCALE 1ns)\n'
        '(CELL (CELLTYPE "chip_unit") (INSTANCE) (DELAY (ABSOLUTE '
        '(INTERCONNECT clk clock_input/a (0.5:0.5:0.5)))))\n'
        '(CELL (CELLTYPE "clock_cell") (INSTANCE clock_input) '
        '(DELAY (ABSOLUTE (IOPATH a y (1:1:1) (1:1:1)))))\n'
        + "\n".join(f'(CELL (CELLTYPE "delay_cell") (INSTANCE gate{bit}) '
                       '(DELAY (ABSOLUTE (IOPATH a y (1:1:1) (1:1:1)))))' for bit in range(8)) + ")\n")
    sdc = project / "timing.sdc"
    sdc.write_text("set_units -time ns\ncreate_clock -period 24 [get_ports clk]\n")
    state["sdc"] = str(sdc)
    config["DESIGN_NAME"] = "chip_unit"
    return state, config, benches


@pytest.mark.parametrize("different", [False, True])
def test_gls_regenerates_declared_vectors_on_native_chip_ports(tmp_path, different):
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Native Icarus is required")
    project, directory = tmp_path / "project", tmp_path / "run"
    directory.mkdir()
    state, config, benches = declared_vector_chip_fixture(project, different=different)
    original = {path: path.read_bytes() for path in benches}
    result = gls(project, directory, {"testbenches": [str(path) for path in benches]},
                 Commands(directory), state=state, config=config)
    assert len(result["native_steps"]) == 4, result
    assert {row["status"] for row in result["native_steps"]} == ({"FAIL"} if different else {"PASS"}), result
    assert all(row["sdf_delays_applied"] > 0 and row["sdf_errors"] == 0 for row in result["native_steps"]), result
    assert (result["metrics"]["gls_failures"] > 0) is different, result
    assert {path: path.read_bytes() for path in benches} == original
    assert all("chip_unit dut" in Path(row["generated_testbench"]).read_text()
               for row in result["native_steps"]), result
    assert all("always #12 clk = ~clk;" in path.read_text()
               for path in directory.glob("corner_*/annotated_tb.v"))


def test_gls_keeps_typed_vector_refusal_instead_of_boot_fallback(tmp_path):
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Native Icarus is required")
    from testbench_gen import emit_unit_tbs

    project, directory = tmp_path / "project", tmp_path / "run"
    directory.mkdir()
    state, config, benches = declared_vector_chip_fixture(project)
    rtl = project / "phase2/stage1/rtl/core_unit.v"
    rtl.write_text("module core_unit(input clk,rst_n,input [7:0] message,"
                   "output [7:0] digest,ciphertext,output req_o); "
                   "assign digest=message; assign ciphertext=1; assign req_o=1; endmodule\n")
    l10 = project / "phase1/generated_docs/L10_TEST_CASES.json"
    document = json.loads(l10.read_text())
    document["test_cases"][0].update(
        stimulus="reset release, first bus access within 2 cycles",
        expected="first bus access within 2 cycles")
    document["test_cases"][0]["expected_outputs"]["ciphertext"] = "01"
    l10.write_text(json.dumps(document))
    assert emit_unit_tbs(project, top="core_unit", scaffold=False, case_stated=True) == 4
    bench = benches[0]
    original = {path: path.read_bytes() for path in benches}
    assert "EXPECTED_DIGEST" in bench.read_text() and "EXPECTED_CIPHERTEXT" in bench.read_text()
    for different in (False, True):
        source, executable = directory / f"core_{different}.v", directory / f"core_{different}.vvp"
        source.write_text(rtl.read_text().replace("assign digest=message", "assign digest=8'hff")
                          if different else rtl.read_text())
        compiled = subprocess.run(["iverilog", "-g2012", "-s", bench.stem, "-o", str(executable),
                                   str(bench), str(source)], capture_output=True, text=True)
        assert compiled.returncode == 0, compiled.stderr
        completed = subprocess.run(["vvp", str(executable)], capture_output=True, text=True)
        assert bool(completed.returncode) is different, (completed.stdout, completed.stderr)
    netlist = Path(state["nl"])
    netlist.write_text("module chip_unit(input clk,rst_n,input [7:0] message,"
        "output [7:0] digest,output req_o);\nwire delayed_clk; wire [7:0] raw=8'hff; "
        "clock_cell clock_input(.a(clk),.y(delayed_clk)); assign req_o=1;\n"
        + "\n".join(f"delay_cell gate{bit}(.a(raw[{bit}]),.y(digest[{bit}]));" for bit in range(8))
        + "\nendmodule\n")
    result = gls(project, directory, {"testbenches": [str(bench)]},
                 Commands(directory), state=state, config=config)
    row = result["native_steps"][0]
    assert row["status"] == "NOT_MEASURED" and not row["ran"], result
    assert "ciphertext" in row["detail"], result
    assert "gls_failures" not in result["metrics"], result
    assert {path: path.read_bytes() for path in benches} == original


@pytest.mark.parametrize("source", ["authored", "delivered", "input_delivered", "unbound", "unknown_case"])
def test_gls_does_not_replace_unavailable_core_checks(tmp_path, source):
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Native Icarus is required")
    project, directory = tmp_path / "project", tmp_path / "run"
    directory.mkdir()
    state, config, benches = declared_vector_chip_fixture(project)
    bench = benches[0]
    if source == "authored":
        bench.write_text("".join(bench.read_text().splitlines(keepends=True)[1:]))
    elif source == "delivered":
        bench.write_text("// DELIVERED: input/sim/tb/vector_0.v\n" + bench.read_text())
    elif source == "input_delivered":
        delivered = project / "input/sim/tb/vector_0.v"
        delivered.parent.mkdir(parents=True)
        delivered.write_bytes(bench.read_bytes())
    else:
        path = project / "phase1/generated_docs/L10_TEST_CASES.json"
        document = json.loads(path.read_text())
        if source == "unbound":
            document["test_cases"][0]["expected_outputs"] = {"unavailable_result": "00"}
        else:
            document["test_cases"] = document["test_cases"][1:]
        path.write_text(json.dumps(document))
    original = bench.read_bytes()
    result = gls(project, directory, {"testbenches": [str(bench)]},
                 Commands(directory), state=state, config=config)
    assert result["native_steps"][0]["status"] == "NOT_MEASURED", result
    assert not result["native_steps"][0]["ran"]
    assert "gls_failures" not in result["metrics"]
    assert bench.read_bytes() == original


@pytest.mark.parametrize("different", [False, True])
def test_gls_regenerates_declared_register_bus_vectors(tmp_path, different):
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Native Icarus is required")
    from testbench_gen import emit_unit_tbs

    project, directory = tmp_path / "project", tmp_path / "run"
    directory.mkdir()
    state, config = gls_fixture(project, different=different)
    rtl = project / "phase2/stage1/rtl"
    rtl.mkdir(parents=True)
    header = ("(input clk,reset_n,cs,we,input [7:0] address,input [31:0] write_data,"
              "output [31:0] read_data,output error)")
    (rtl / "core_unit.v").write_text("module core_unit" + header + "; endmodule\n")
    docs = project / "phase1/generated_docs"
    docs.mkdir(parents=True)
    registers = [{"name": "CTRL", "address": "0x08", "access": "R/W", "fields": [
        {"field_name": "INIT", "lsb": 0, "bits": "0"},
        {"field_name": "NEXT", "lsb": 1, "bits": "1"}]},
        {"name": "STATUS", "address": "0x09", "access": "R", "fields": [
        {"field_name": "READY", "lsb": 0, "bits": "0"},
        {"field_name": "VALID", "lsb": 1, "bits": "1"}]}]
    registers.extend({"name": f"BLOCK{index}", "address": hex(16 + index), "access": "W"}
                     for index in range(16))
    registers.extend({"name": f"DIGEST{index}", "address": hex(32 + index), "access": "R"}
                     for index in range(8))
    (docs / "L4_REGMAP.json").write_text(json.dumps({"registers": registers}))
    case = {"name": "bus_vector", "kind": "known_answer_vector",
            "inputs": {"message": "01"}, "expected_outputs": {"digest": "a5" * 32},
            "citation": "Input vector table", "source": "input_document",
            "evidence": "input/docs/spec.md"}
    (docs / "L10_TEST_CASES.json").write_text(json.dumps({"test_cases": [case]}))
    assert emit_unit_tbs(project, top="core_unit", scaffold=False, case_stated=True) == 1
    bench = project / "phase2/stage1/sim/tb/bus_vector.v"
    original = bench.read_bytes()
    model = Path(config["CELL_VERILOG_MODELS"][0])
    model.write_text(model.read_text() + "module clock_cell(input a,output y); "
        "assign y=a; specify (a=>y)=(1,1); endspecify endmodule\n")
    Path(state["nl"]).write_text("module chip_unit" + header + ";\n"
        "wire delayed_clk; reg [31:0] first_word,raw; reg valid;\n"
        "clock_cell clock_input(.a(clk),.y(delayed_clk)); assign error=0;\n"
        "always @(posedge delayed_clk or negedge reset_n)\n"
        "if(!reset_n) begin first_word<=0;valid<=0;end else if(cs&&we) begin\n"
        "if(address==16) first_word<=write_data;\n"
        "if(address==8&&write_data[0]) valid<=first_word==32'h01800000; end\n"
        "always @* begin raw=0; if(address==9) raw={30'b0,valid,1'b1};\n"
        "else if(address>=32&&address<40) raw=32'ha5a5a5a5;end\n"
        + "\n".join(f"delay_cell gate{bit}(.a(raw[{bit}]),.y(read_data[{bit}]));" for bit in range(32))
        + "\nendmodule\n")
    Path(state["sdf"]["nom_tt"]).write_text(
        '(DELAYFILE (SDFVERSION "3.0") (DESIGN "chip_unit") (DIVIDER /) (TIMESCALE 1ns)\n'
        '(CELL (CELLTYPE "chip_unit") (INSTANCE) (DELAY (ABSOLUTE '
        '(INTERCONNECT clk clock_input/a (0.5:0.5:0.5)))))\n'
        '(CELL (CELLTYPE "clock_cell") (INSTANCE clock_input) '
        '(DELAY (ABSOLUTE (IOPATH a y (1:1:1) (1:1:1)))))\n'
        + "\n".join(f'(CELL (CELLTYPE "delay_cell") (INSTANCE gate{bit}) '
                       '(DELAY (ABSOLUTE (IOPATH a y (1:1:1) (1:1:1)))))' for bit in range(32)) + ")\n")
    sdc = project / "timing.sdc"
    sdc.write_text("set_units -time ns\ncreate_clock -period 24 [get_ports clk]\n")
    state["sdc"] = str(sdc)
    config["DESIGN_NAME"] = "chip_unit"
    result = gls(project, directory, {"testbenches": [str(bench)]},
                 Commands(directory), state=state, config=config)
    native = result["native_steps"][0]
    assert native["status"] == ("FAIL" if different else "PASS"), result
    assert native["sdf_delays_applied"] > 0 and native["sdf_errors"] == 0, result
    assert (result["metrics"]["gls_failures"] > 0) is different
    assert bench.read_bytes() == original
    assert "always #12 clk = ~clk;" in (directory / "corner_1/annotated_tb.v").read_text()


def test_gls_replays_every_state_corner(tmp_path):
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Native Icarus is required")
    project, directory = tmp_path / "project", tmp_path / "run"
    directory.mkdir()
    state, config = gls_fixture(project)
    state["sdf"]["max_tt"] = state["sdf"]["nom_tt"]
    result = gls(project, directory, {"corners": "all"}, Commands(directory), state=state, config=config)
    assert [row["corner"] for row in result["native_steps"]] == ["nom_tt", "max_tt"]
    assert all(row["status"] == "PASS" and row["tests"] == 1 for row in result["native_steps"])
    assert result["metrics"]["gls_failures"] == 0


def test_gls_default_matches_configured_single_corner(tmp_path):
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Native Icarus is required")
    project, directory = tmp_path / "project", tmp_path / "run"
    directory.mkdir()
    state, config = gls_fixture(project)
    state["sdf"]["unselected_corner"] = str(project / "absent.sdf")
    config["DEFAULT_CORNER"] = "nom_tt"
    result = gls(project, directory, {}, Commands(directory), state=state, config=config)
    assert [row["corner"] for row in result["native_steps"]] == ["nom_tt"]
    assert result["metrics"]["gls_failures"] == 0
    report = json.loads((directory / "gls.json").read_text())
    assert report["unmeasured_corners"] == ["unselected_corner"]


def test_gls_requires_functional_evidence_even_with_annotation(tmp_path):
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Native Icarus is required")
    project, directory = tmp_path / "project", tmp_path / "run"
    directory.mkdir()
    state, config = gls_fixture(project)
    bench = project / "phase2/stage1/sim/tb_unit.v"
    bench.write_text(bench.read_text().replace('$display("ORACLE_TB_DONE pass=1/1");', ""))
    result = gls(project, directory, {}, Commands(directory), state=state, config=config)
    assert result["metrics"]["sdf_delays_applied"] > 0
    assert "gls_failures" not in result["metrics"]
    assert result["native_steps"][0]["status"] == "NOT_MEASURED"


@pytest.mark.parametrize("connected", [False, True])
def test_gls_accepts_native_physical_cell_models(tmp_path, connected):
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Native Icarus is required")
    project, directory = tmp_path / "project", tmp_path / "run"
    directory.mkdir()
    state, config = gls_fixture(project)
    model = Path(config["CELL_VERILOG_MODELS"][0])
    port, connection = ("inout node", ".node(a)") if connected else ("", "")
    model.write_text(model.read_text() + f"module physical_cell({port}); endmodule\n")
    netlist = Path(state["nl"])
    netlist.write_text(netlist.read_text().replace("endmodule", f"physical_cell fill({connection});\nendmodule"))
    result = gls(project, directory, {}, Commands(directory), state=state, config=config)
    assert result["native_steps"][0]["status"] == "PASS", result


@pytest.mark.parametrize("kind,different", [
    ("spacer", False), ("tap", False), ("spacer", True),
    ("logic", False), ("signal", False), ("directed", False), ("unknown", False),
    ("supply", False), ("ansi_supply", False), ("comb", False),
    ("power_only", False), ("power_only", True), ("power_only_active", False),
])
def test_gls_retains_empty_physical_library_cells(tmp_path, kind, different):
    if not all(shutil.which(name) for name in ("yosys", "iverilog", "vvp")):
        pytest.skip("Native Yosys and Icarus are required")
    project, directory = tmp_path / "project", tmp_path / "run"
    directory.mkdir()
    state, config = gls_fixture(project, different=different)
    active = kind in {"supply", "ansi_supply", "comb", "power_only_active"}
    model = Path(config["CELL_VERILOG_MODELS"][0])
    behavior = {"logic": "assign rail=1'b0;\n", "supply": "supply0 rail;\n",
                "comb": "always_comb begin if(rail===1'b0) $fatal(1,\"power model failed\"); end\n",
                "power_only_active": "always_comb begin if(rail===1'b0) $fatal(1,\"power model failed\"); end\n"}.get(kind, "")
    header = "module utility(inout supply0 rail);\n" if kind == "ansi_supply" else "module utility(rail); inout rail;\n"
    if kind.startswith("power_only"):
        header = "module utility(rail); input rail;\n"
    model.write_text(model.read_text() + header + behavior + "endmodule\n")
    lef = project / "physical.lef"
    klass = "CORE WELLTAP" if kind == "tap" else "CORE" if kind == "unknown" else "CORE SPACER"
    direction, use = ("OUTPUT" if kind == "directed" else "INOUT"), ("SIGNAL" if kind == "signal" else "POWER")
    pin_direction = "" if kind.startswith("power_only") else f"  DIRECTION {direction} ;\n"
    lef.write_text(f"MACRO utility\n CLASS {klass} ;\n PIN rail\n"
                   f"{pin_direction}  USE {use} ;\n END rail\nEND utility\n")
    config["CELL_LEFS"] = [str(lef)]
    netlist = Path(state["nl"])
    netlist.write_text(netlist.read_text().replace("endmodule", "wire supply;\n"
        + "\n".join(f"utility physical_{index}(.rail({'y' if active else 'supply'}));"
                      for index in range(1000))
        + "\nendmodule\n"))
    sdf = Path(state["sdf"]["nom_tt"])
    originals = {path: path.read_bytes() for path in [netlist, sdf]}
    result = gls(project, directory, {}, Commands(directory), state=state, config=config)
    assert result["native_steps"][0]["status"] == ("FAIL" if different or active else "PASS"), result
    assert result["metrics"]["sdf_annotation_errors"] == 0
    assert result["metrics"]["sdf_delays_applied"] > 0
    omitted = json.loads((directory / "gls.json").read_text())["physical_only_types_omitted"]
    assert omitted == []
    assert {path: path.read_bytes() for path in originals} == originals


@pytest.mark.parametrize("kind,different,expected", [
    ("passive", False, "FAIL"), ("passive", True, "FAIL"),
    ("logic", False, "FAIL"), ("state", False, "FAIL"),
    ("signal", False, "FAIL"), ("constant", False, "FAIL"),
    ("init", False, "FAIL"), ("io", False, "FAIL"),
    ("macro", False, "FAIL"), ("conditional", False, "FAIL"),
    ("unused_signal", False, "FAIL"), ("ansi", False, "FAIL"),
    ("header_macro", False, "FAIL"), ("delayed", False, "FAIL"),
])
def test_gls_retains_supply_connectors_with_unmodeled_pins(tmp_path, kind, different, expected):
    if not all(shutil.which(name) for name in ("yosys", "iverilog", "vvp")):
        pytest.skip("Native Yosys and Icarus are required")
    project, directory = tmp_path / "project", tmp_path / "run"
    directory.mkdir()
    state, config = gls_fixture(project, different=different)
    model = project / "connector.v"
    config["PAD_VERILOG_MODELS"] = [str(model)]
    behavior = {
        "passive": "assign p1=p0; assign g1=g0;",
        "signal": "assign p1=p0; assign g1=g0;",
        "logic": "assign p1=~p0; assign g1=g0;",
        "state": "reg q; always @(posedge p0) q<=p1; assign g1=q;",
        "constant": "assign p1=1'b1; assign g1=g0;",
        "init": "reg q=1'b0; assign p1=q; assign g1=g0;",
        "io": "assign p1=p0; assign g1=g0;",
        "macro": "`ifdef ACTIVE\nreg q; always @(posedge p0) q<=p1; assign g1=q;\n"
                 "`else\nassign p1=p0; assign g1=g0;\n`endif",
        "conditional": "reg q; always @(posedge p0) q<=p1; assign g1=q;",
        "unused_signal": "assign p1=p0; assign g1=g0;",
        "ansi": "assign p1=p0; assign g1=g0;",
        "header_macro": "assign p1=p0; assign g1=g0;",
        "delayed": "assign #5 p1=p0; assign g1=g0;",
    }[kind]
    names = "p0,p1,g0,g1" + (",unused" if kind == "unused_signal" else "")
    declarations = ("input p0; output p1; inout g0,g1;" if kind == "io" else f"inout {names};")
    header = f"module connector({names});\n{declarations}\n"
    source = header + behavior + "\nendmodule\n"
    if kind == "ansi":
        source = "module connector(inout p0,p1,g0,g1);\n" + behavior + "\nendmodule\n"
    elif kind == "macro":
        source = "`define ACTIVE\n" + source
    elif kind == "conditional":
        source = "`define ACTIVE\n`ifdef ACTIVE\n" + source + "`else\n" + header + \
                 "assign p1=p0; assign g1=g0;\nendmodule\n`endif\n"
    elif kind == "header_macro":
        library = Path(config["CELL_VERILOG_MODELS"][0])
        library.write_text(library.read_text() + "\n`define CONNECTOR_PORTS p0,p1,g0,g1\n")
        source = "module connector(`CONNECTOR_PORTS);\n" + declarations + "\n" + behavior + "\nendmodule\n"
    model.write_text(source)
    lef = project / "physical.lef"
    lef.write_text("MACRO connector\n" + "".join(
        f" PIN {pin}\n  DIRECTION INOUT ;\n  USE {use} ;\n END {pin}\n"
        for pin, use in [("p0", "POWER"), ("p1", "SIGNAL" if kind == "signal" else "POWER"),
                         ("g0", "GROUND"), ("g1", "GROUND")]
        + ([("unused", "SIGNAL")] if kind == "unused_signal" else [])) + "END connector\n")
    config["PAD_LEFS"] = [str(lef)]
    netlist = Path(state["nl"])
    netlist.write_text(netlist.read_text().replace("endmodule", "wire v0,v1,g0,g1,aux0,aux1;\n"
        "connector rail(.p0(v0),.p1(v1),.g0(g0),.g1(g1),.aux0(aux0),.aux1(aux1));\nendmodule"))
    original = netlist.read_bytes()
    original_sdf = Path(state["sdf"]["nom_tt"]).read_bytes()
    result = gls(project, directory, {}, Commands(directory), state=state, config=config)
    assert result["native_steps"][0]["status"] == expected, result
    assert netlist.read_bytes() == original
    assert Path(state["sdf"]["nom_tt"]).read_bytes() == original_sdf
    assert json.loads((directory / "gls.json").read_text())["physical_only_types_omitted"] == []


@pytest.mark.parametrize("agree", [True, False])
def test_gls_passive_connector_uses_the_actual_bench_include_context(tmp_path, agree):
    project, directory = tmp_path / "project", tmp_path / "run"
    directory.mkdir()
    state, config = gls_fixture(project)
    bench_directory = project / "phase2/stage1/sim"
    (bench_directory / "rail_context.vh").write_text("`define BENCH_RAIL_ALIAS\n")
    model = project / "connector.v"
    model.write_text('`include "rail_context.vh"\n'
        'module connector(inout p0,p1,g0,g1);\n'
        '`ifdef BENCH_RAIL_ALIAS\nassign p1=p0; assign g1=g0;\n'
        '`else\nassign p1=~p0; assign g1=g0;\n`endif\nendmodule\n')
    config["PAD_VERILOG_MODELS"] = [str(model)]
    lef = project / "physical.lef"
    lef.write_text("MACRO connector\n" + "".join(
        f" PIN {pin}\n  DIRECTION INOUT ;\n  USE {use} ;\n END {pin}\n"
        for pin, use in [("p0", "POWER"), ("p1", "POWER"),
                         ("g0", "GROUND"), ("g1", "GROUND")]) + "END connector\n")
    config["PAD_LEFS"] = [str(lef)]
    netlist = Path(state["nl"])
    netlist.write_text(netlist.read_text().replace("endmodule", "wire v0,v1,g0,g1,aux;\n"
        "connector rail(.p0(v0),.p1(v1),.g0(g0),.g1(g1),.aux(aux));\nendmodule"))
    originals = {path: path.read_bytes() for path in (model, netlist, Path(state["sdf"]["nom_tt"]))}
    tool = {}
    if not agree:
        other = project / "other_bench"
        other.mkdir()
        (other / "rail_context.vh").write_text("")
        (other / "tb_unit.v").write_bytes((bench_directory / "tb_unit.v").read_bytes())
        tool["testbenches"] = [str(bench_directory / "tb_unit.v"), str(other / "tb_unit.v")]
    result = gls(project, directory, tool, Commands(directory), state=state, config=config)
    assert all(row["status"] == "FAIL" for row in result["native_steps"]), result
    assert json.loads((directory / "gls.json").read_text())["physical_only_types_omitted"] == []
    assert {path: path.read_bytes() for path in originals} == originals


@pytest.mark.parametrize("lowered", [False, True])
def test_gls_retains_unknown_connector_in_bench_macro_context(tmp_path, lowered):
    project, directory = tmp_path / "project", tmp_path / "run"
    directory.mkdir()
    state, config = gls_fixture(project)
    bench = project / "phase2/stage1/sim/tb_unit.v"
    if lowered:
        rtl = project / "phase2/stage1/rtl"
        rtl.mkdir()
        (rtl / "rail_package.sv").write_text("package rail_package; parameter FLAG=1; endpackage\n")
        bench.write_text("`define SUPPORT_ALIAS\nimport rail_package::*;\n" + bench.read_text())
        selector = "`ifdef SUPPORT_ALIAS\nassign p1=p0;\n`else\nassign p1=~p0;\n`endif\n"
    else:
        bench.write_text("`define BENCH_ACTIVE\n" + bench.read_text())
        selector = "`ifdef BENCH_ACTIVE\nassign p1=~p0;\n`else\nassign p1=p0;\n`endif\n"
    model = project / "connector.v"
    model.write_text("module connector(inout p0,p1,g0,g1);\n" + selector
                     + "assign g1=g0; endmodule\n")
    config["PAD_VERILOG_MODELS"] = [str(model)]
    lef = project / "physical.lef"
    lef.write_text("MACRO connector\n" + "".join(
        f" PIN {pin}\n  DIRECTION INOUT ;\n  USE {use} ;\n END {pin}\n"
        for pin, use in [("p0", "POWER"), ("p1", "POWER"),
                         ("g0", "GROUND"), ("g1", "GROUND")]) + "END connector\n")
    config["PAD_LEFS"] = [str(lef)]
    netlist = Path(state["nl"])
    netlist.write_text(netlist.read_text().replace("endmodule", "wire v0,v1,g0,g1,aux;\n"
        "connector rail(.p0(v0),.p1(v1),.g0(g0),.g1(g1),.aux(aux));\nendmodule"))
    originals = {path: path.read_bytes() for path in (model, bench, netlist, Path(state["sdf"]["nom_tt"]))}
    result = gls(project, directory, {}, Commands(directory), state=state, config=config)
    assert result["native_steps"][0]["status"] == "FAIL", result
    assert json.loads((directory / "gls.json").read_text())["physical_only_types_omitted"] == []
    if lowered:
        lowered_bench = directory / "corner_1/bench_support.v"
        assert lowered_bench.is_file()
        assert "SUPPORT_ALIAS" not in lowered_bench.read_text()
        assert result["native_steps"][0]["testbench_support"]
    assert {path: path.read_bytes() for path in originals} == originals


def test_gls_uses_the_native_sdc_clock(tmp_path):
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Native Icarus is required")
    project, directory = tmp_path / "project", tmp_path / "run"
    directory.mkdir()
    state, config = gls_fixture(project)
    netlist = Path(state["nl"])
    netlist.write_text(netlist.read_text().replace("input a", "input clk, input a"))
    sdc = project / "timing.sdc"
    sdc.write_text("create_clock -name clock -period 24 [get_ports clk]\n")
    state["sdc"] = str(sdc)
    bench = project / "phase2/stage1/sim/tb_unit.v"
    bench.write_text('`timescale 1ns/1ps\nmodule tb_unit;\nreg clk=0,a=0; wire y;\n'
        'unit dut(.clk(clk),.a(a),.y(y));\nalways #5 clk=~clk;\n'
        'time first_edge; initial begin @(posedge clk); first_edge=$time; '
        '@(posedge clk); $display("ORACLE_TB_DONE pass=%0d/1",($time-first_edge)==24); '
        '$finish; end endmodule\n')
    result = gls(project, directory, {}, Commands(directory), state=state, config=config)
    assert result["metrics"]["gls_failures"] == 0, result
    assert result["native_steps"][0]["clock"]["clocks"][0]["bench_half_period"] == "12"


def timed_arithmetic_fixture(project, *, physical=False, different=False, scenario=False, delay=17):
    from test_serial_parallel_declared_function_oracle import _declared_scenario_project
    import arith_oracle_tb_gen as arithmetic
    import testbench_gen

    cases = _declared_scenario_project(project, mode="wrong_product" if different else "good")
    docs = project / "phase1/generated_docs/L9_INTEGRATION_SPEC.json"
    interface = json.loads(docs.read_text())
    interface["clocks"][0]["period_ns"] = 24
    docs.write_text(json.dumps(interface))
    if scenario:
        case = cases[1]
        assert testbench_gen.emit_unit_tbs(project, top="neutral_serial", scaffold=False,
                                          case_stated=True, case_ids=[case["name"]]) == 1
        bench = project / "phase2/stage1/sim/tb" / (case["name"] + ".v")
    else:
        report, code = arithmetic.generate(project, "digital_arithmetic_primitive")
        assert code == 0, report
        bench = project / report["tb"]
    source = project / "phase2/stage1/rtl/neutral_serial.v"
    core = source.read_text()
    native = project / "native"
    corner = native / "nom_tt"
    corner.mkdir(parents=True)
    netlist, model, sdc, sdf = [native / name for name in ("netlist.v", "models.v", "timing.sdc", "nom_tt/timing.sdf")]
    model.write_text('`timescale 1ns/1ps\n'
        'module timing_cell(input a,output y); assign y=a; specify (a=>y)=(1,1); endspecify endmodule\n'
        'module input_cell(inout PAD,output Y); assign Y=PAD; specify (PAD=>Y)=(0,0); endspecify endmodule\n'
        'module output_cell(input A,inout PAD); assign PAD=A; specify (A=>PAD)=(1,1); endspecify endmodule\n')
    if physical:
        top, cell, arc, instance = "neutral_chip", "output_cell", "A PAD", "output_pad"
        netlist.write_text(core + 'module neutral_chip(inout clk,rst,inout [7:0] x,inout y,p);\n'
            'wire inner_clk, result; input_cell input_pad(.PAD(clk),.Y(inner_clk));\n'
            'neutral_serial logical(.clk(inner_clk),.rst(rst),.x(x),.y(y),.p(result));\n'
            'output_cell output_pad(.A(result),.PAD(p)); endmodule\n')
        interconnect = '(INTERCONNECT clk input_pad/PAD (0.1:0.1:0.1))\n(INTERCONNECT output_pad/PAD p (0.1:0.1:0.1))'
    else:
        top, cell, arc, instance = "neutral_serial", "timing_cell", "a y", "gate"
        netlist.write_text(core.replace("output reg p", "output wire p")
            .replace("integer idx=0;", "integer idx=0; reg core_p;\ntiming_cell gate(.a(core_p),.y(p));")
            .replace("p<=", "core_p<="))
        interconnect = '(INTERCONNECT gate/y p (0.1:0.1:0.1))'
    sdc.write_text("create_clock -name clock -period 24 [get_ports clk]\n"
                   "set_output_delay 5 -clock clock [get_ports p]\n")
    sdf.write_text(f'(DELAYFILE (SDFVERSION "3.0") (DESIGN "{top}") (DIVIDER /) (TIMESCALE 1ns)\n'
        f'(CELL (CELLTYPE "{top}") (INSTANCE) (DELAY (ABSOLUTE\n{interconnect})))\n'
        f'(CELL (CELLTYPE "{cell}") (INSTANCE {instance}) '
        f'(DELAY (ABSOLUTE (IOPATH {arc} ({delay}:{delay}:{delay}) ({delay}:{delay}:{delay}))))))\n')
    state = {"nl": str(netlist), "sdc": str(sdc), "sdf": {"nom_tt": str(sdf)}}
    (native / "state_out.json").write_text(json.dumps(state))
    (corner / "max.rpt").write_text('Startpoint: state (rising edge-triggered flip-flop clocked by clock)\n'
        'Endpoint: p (output port clocked by clock)\nPath Group: clock\nPath Type: max\n'
        ' 19.000000 data required time\n 17.000000 data arrival time\n 2.000000 slack (MET)\n')
    config = {"DESIGN_NAME": top, "CELL_VERILOG_MODELS": [str(model)], "VERILOG_FILES": [str(source)]}
    return state, config, bench


@pytest.mark.parametrize("arm,physical", [
    (arm, physical) for arm, role in GLS_ARMS.items()
    for physical in ([False, True] if role.owns_timing else [False])
])
@pytest.mark.parametrize("scenario", [False, True])
@pytest.mark.parametrize("different", [False, True])
def test_gls_regenerates_arithmetic_at_native_output_deadline(tmp_path, monkeypatch, physical, scenario, different, arm):
    role = GLS_ARMS[arm]
    if not all(shutil.which(name) for name in role.executables):
        pytest.skip(f"Native {arm} is required")
    project, directory = tmp_path / "project", tmp_path / "run"
    directory.mkdir()
    state, config, bench = timed_arithmetic_fixture(project, physical=physical,
                                                   scenario=scenario, different=different)
    if not role.owns_timing:
        import sdf_gate_sim as native

        def forbidden(*args, **kwargs):
            pytest.fail("Functional GLS must not consume STA observation views")

        monkeypatch.setattr(native, "_postlayout_output_deadline", forbidden)
        monkeypatch.setattr(native, "_bound_arithmetic_case", forbidden)
    original = bench.read_bytes()
    result = gls(project, directory, {"simulator": arm, "testbenches": [str(bench)]}, Commands(directory), state=state, config=config)
    row = result["native_steps"][0]
    assert row["status"] == ("FAIL" if different else "PASS"), result
    if role.owns_timing:
        assert row["observation"]["sample_offset_ns"] == 19
        assert row["sdf_errors"] == 0, result
        assert row["sdf_delays_applied"] > 0
    else:
        assert "observation" not in row
        assert "sdf_delays_applied" not in result["metrics"]
        assert "sdf_annotation_errors" not in result["metrics"]
    assert (result["metrics"]["gls_failures"] > 0) == different
    assert bench.read_bytes() == original
    if scenario and role.owns_timing:
        import arith_oracle_tb_gen as arithmetic
        original_plan = arithmetic._scenario_header(bench)
        replay = arithmetic._scenario_header(directory / "corner_1/annotated_tb.v")
        assert replay["pairs"] == original_plan["pairs"]
        assert replay["framing"] == original_plan["framing"]


@pytest.mark.parametrize("failure", ["late_output", "sdf_error"])
def test_gls_arithmetic_preserves_native_failures(tmp_path, failure):
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Native Icarus is required")
    project, directory = tmp_path / "project", tmp_path / "run"
    directory.mkdir()
    state, config, bench = timed_arithmetic_fixture(project, scenario=True,
                                                   delay=22 if failure == "late_output" else 17)
    if failure == "sdf_error":
        sdf = Path(state["sdf"]["nom_tt"])
        sdf.write_text(sdf.read_text().replace("IOPATH a y", "IOPATH missing y"))
    result = gls(project, directory, {"testbenches": [str(bench)]}, Commands(directory), state=state, config=config)
    assert result["native_steps"][0]["status"] == "FAIL", result
    assert result["metrics"]["gls_failures"] > 0
    assert (result["native_steps"][0]["sdf_errors"] > 0) == (failure == "sdf_error")


def test_late_arithmetic_observers_preserve_every_drive_edge(tmp_path):
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Native Icarus is required")
    from test_serial_parallel_declared_function_oracle import _declared_scenario_project
    import arith_oracle_tb_gen as arithmetic

    _declared_scenario_project(tmp_path)
    spec, why = arithmetic.extract_serial_arith_spec(tmp_path, "digital_arithmetic_primitive")
    assert spec, why
    traces = []
    for sample in (1, 19):
        bench, executable = tmp_path / f"observe_{sample}.v", tmp_path / f"observe_{sample}.vvp"
        bench.write_text(arithmetic.emit_serial_oracle_module("tb_stream", spec,
            clock_period_ns=24, sample_offset_ns=sample)
            + '\nmodule monitor; always @(negedge tb_stream.clk) #0 '
            '$strobe("DRIVE %0t %b %b %b",$time,tb_stream.rst,tb_stream.x,tb_stream.y); endmodule\n')
        built = subprocess.run(["iverilog", "-g2012", "-s", "tb_stream", "-s", "monitor",
            "-o", str(executable), str(bench), str(tmp_path / "phase2/stage1/rtl/neutral_serial.v")],
            capture_output=True, text=True)
        assert built.returncode == 0, built.stderr
        run = subprocess.run(["vvp", str(executable)], capture_output=True, text=True)
        assert "ORACLE_TB_DONE pass=28/28" in run.stdout, run.stdout
        traces.append([line for line in run.stdout.splitlines() if line.startswith("DRIVE ")])
    assert traces[0] == traces[1]


@pytest.mark.parametrize("period,sample,literal", [
    (2000.002, 1000.001, "1000.001"),
    (2000000000.002, 1000000000.001, "1000000000.001"),
])
@pytest.mark.parametrize("scenario", [False, True])
def test_generated_serial_clock_preserves_picosecond_precision(tmp_path, period, sample, literal, scenario):
    if not shutil.which("iverilog") or not shutil.which("vvp"):
        pytest.skip("Native Icarus is required")
    from test_serial_parallel_declared_function_oracle import _declared_scenario_project
    import arith_oracle_tb_gen as arithmetic

    cases = _declared_scenario_project(tmp_path)
    spec, why = arithmetic.extract_serial_arith_spec(tmp_path, "digital_arithmetic_primitive")
    assert spec, why
    bench, executable = tmp_path / "precision.v", tmp_path / "precision.vvp"
    if scenario:
        plan = arithmetic.arithmetic_scenario_plan(tmp_path, "digital_arithmetic_primitive", cases[1])
        assert plan
        plan["observation"].update(clock_period_ns=period, sample_offset_ns=sample)
        text = arithmetic.emit_arithmetic_scenario_module("tb_precision", plan)
    else:
        text = arithmetic.emit_serial_oracle_module("tb_precision", spec,
            clock_period_ns=period, sample_offset_ns=sample)
    period_ps = round(period * 1000)
    bench.write_text(text + '\n`timescale 1ps/1ps\nmodule monitor; time first_edge; initial begin '
        '@(posedge tb_precision.clk); first_edge=$time; @(posedge tb_precision.clk); '
        f'if (($time-first_edge)!=64\'d{period_ps}) '
        '$fatal(1,"Declared clock period changed: %0d",$time-first_edge); '
        '$display("PERIOD_PS=%0d",$time-first_edge); $finish; end endmodule\n')
    built = subprocess.run(["iverilog", "-g2012", "-s", "tb_precision", "-s", "monitor",
        "-o", str(executable), str(bench), str(tmp_path / "phase2/stage1/rtl/neutral_serial.v")],
        capture_output=True, text=True)
    assert built.returncode == 0, built.stderr
    run = subprocess.run(["vvp", str(executable)], capture_output=True, text=True)
    assert run.returncode == 0, run.stdout + run.stderr
    assert f"#{literal};" in text
    assert f"PERIOD_PS={period_ps}" in run.stdout


@pytest.mark.parametrize("outcome,expected", [("skip", "NOT_MEASURED"), ("fail", "FAIL"), ("pass", "PASS")])
@pytest.mark.parametrize("virtual_clock", [False, True])
def test_native_cocotb_gls_distinguishes_skipped_reference(tmp_path, outcome, expected, virtual_clock):
    if not all(shutil.which(name) for name in ("iverilog", "vvp", "cocotb-config")):
        pytest.skip("Native Icarus and cocotb are required")
    project, directory = tmp_path / "project", tmp_path / "run"
    directory.mkdir()
    state, config = gls_fixture(project, cocotb=True)
    if virtual_clock:
        sdc = project / "virtual.sdc"
        sdc.write_text("create_clock -name virtual -period 20\n")
        state["sdc"] = str(sdc)
    bench = project / "phase2/stage1/sim/tb_unit.py"
    action = {"skip": 'pytest.skip("reference model unfilled")',
              "fail": 'assert int(dut.y.value)==1, "functional mismatch"',
              "pass": "assert int(dut.y.value)==0"}[outcome]
    bench.write_text("import cocotb\nimport pytest\nfrom cocotb.triggers import Timer\n"
        "@cocotb.test()\nasync def reference(dut):\n"
        "    dut.a.value=0\n    await Timer(3,unit='ns')\n"
        f"    {action}\n")
    result = gls(project, directory, {}, Commands(directory), state=state, config=config)
    assert result["native_steps"][0]["status"] == expected, result
    if outcome == "skip":
        assert "gls_failures" not in result["metrics"], result
    else:
        assert result["metrics"]["gls_failures"] == int(outcome == "fail"), result


@pytest.mark.parametrize("outcome,expected", [("skip", "NOT_MEASURED"), ("fail", "FAIL"), ("pass", "PASS")])
@pytest.mark.parametrize("period", [20, 24, 2000.002, 1000000000.002])
def test_generated_cocotb_chip_clock_uses_native_sdc(tmp_path, outcome, expected, period):
    if not all(shutil.which(name) for name in ("iverilog", "vvp", "cocotb-config")):
        pytest.skip("Native Icarus and cocotb are required")
    from professional_tb_gen import _emit_common_header

    project, directory = tmp_path / "project", tmp_path / "run"
    directory.mkdir()
    state, config = gls_fixture(project, cocotb=True)
    netlist = Path(state["nl"])
    netlist.write_text(netlist.read_text().replace("module unit(input a", "module neutral_chip(inout clk, input a"))
    sdf = Path(state["sdf"]["nom_tt"])
    sdf.write_text(sdf.read_text().replace('"unit"', '"neutral_chip"'))
    config["DESIGN_NAME"] = "neutral_chip"
    sdc = project / "clock.sdc"
    sdc.write_text(f"create_clock -name clock -period {period} [get_ports clk]\n")
    state["sdc"] = str(sdc)
    bench = project / "phase2/stage1/sim/tb_unit.py"
    header = _emit_common_header({"top": "logical_unit", "cr": {
        "clk": "clk", "rst": None, "period_ns": 10, "active_high": False},
        "ports": [{"name": "clk", "dir": "input"}, {"name": "a", "dir": "input"}]})
    action = {"skip": 'pytest.skip("reference model unfilled")',
              "fail": 'assert int(dut.y.value)==1, "functional mismatch"',
              "pass": "assert int(dut.y.value)==0"}[outcome]
    bench.write_text(header + "\nimport pytest\nfrom cocotb.utils import get_sim_time\n"
        "@cocotb.test()\nasync def reference(dut):\n"
        "    dut.a.value=0\n    _start_clock(dut)\n    await RisingEdge(dut.clk)\n"
        "    first=get_sim_time(unit='ps')\n    await RisingEdge(dut.clk)\n"
        "    measured=get_sim_time(unit='ps')-first\n"
        "    print(f'ACTUAL_CLOCK_NS={measured/1000}',flush=True)\n"
        f"    assert measured == {round(period * 1000)}\n"
        f"    {action}\n")
    original = bench.read_bytes()
    result = gls(project, directory, {}, Commands(directory), state=state, config=config)
    assert result["native_steps"][0]["status"] == expected, result
    assert bench.read_bytes() == original
    logs = "\n".join(Path(path).read_text(errors="replace") for path in result["reports"]
                     if str(path).endswith(".log"))
    assert f"ACTUAL_CLOCK_NS={period}" in logs
    if outcome == "skip":
        assert "gls_failures" not in result["metrics"], result


def test_python_suite_without_clock_setting_is_not_native_clock_replay(tmp_path):
    if not all(shutil.which(name) for name in ("iverilog", "vvp", "cocotb-config")):
        pytest.skip("Native Icarus and cocotb are required")
    project, directory = tmp_path / "project", tmp_path / "run"
    directory.mkdir()
    state, config = gls_fixture(project, cocotb=True)
    netlist = Path(state["nl"])
    netlist.write_text(netlist.read_text().replace("input a", "input clk, input a"))
    sdc = project / "clock.sdc"
    sdc.write_text("create_clock -name clock -period 20 [get_ports clk]\n")
    state["sdc"] = str(sdc)
    result = gls(project, directory, {}, Commands(directory), state=state, config=config)
    assert result["native_steps"][0]["status"] == "NOT_MEASURED", result
    assert "no supported setting" in result["native_steps"][0]["detail"]
    assert "gls_failures" not in result["metrics"], result


@pytest.mark.parametrize("style,period,outcome,expected", [
    ("manual", 25, "pass", "PASS"),
    ("manual", 24.002, "pass", "PASS"),
    ("manual", 2000000000.002, "pass", "PASS"),
    ("manual", 25, "fail", "FAIL"),
    ("manual", 25, "skip", "NOT_MEASURED"),
    ("decoy", 25, "pass", "NOT_MEASURED"),
    ("split_class", 25, "pass", "NOT_MEASURED"),
    ("second_clock", 25, "pass", "NOT_MEASURED"),
    ("shadow", 25, "pass", "NOT_MEASURED"),
])
def test_manual_cocotb_driver_uses_its_declared_sdc_clock(tmp_path, style, period, outcome, expected):
    if not all(shutil.which(name) for name in ("iverilog", "vvp", "cocotb-config")):
        pytest.skip("Native Icarus and cocotb are required")
    project, directory = tmp_path / "project", tmp_path / "run"
    directory.mkdir()
    state, config = gls_fixture(project, different=outcome == "fail", cocotb=True)
    netlist = Path(state["nl"])
    clocks = "input clk, input spare_clk, " if style == "second_clock" else "input clk, "
    netlist.write_text(netlist.read_text().replace("input a", clocks + "input a"))
    sdc = project / "clock.sdc"
    sdc.write_text(f"create_clock -period {period} [get_ports clk]\n"
                  + (f"create_clock -period {period * 2} [get_ports spare_clk]\n"
                     if style == "second_clock" else ""))
    state["sdc"] = str(sdc)
    delay = "3" if style in {"decoy", "split_class"} else "HALF_NS"
    unrelated = ("class Unrelated:\n    async def wait(self):\n"
                 "        await Timer(HALF_NS, unit='ns')\n") if style == "split_class" else ""
    local = "        HALF_NS=3\n" if style == "shadow" else ""
    expected_ps = round((period if style == "manual" else 6) * 1000)
    action = 'pytest.skip("unfilled reference")' if outcome == "skip" else "assert int(dut.y.value)==0"
    bench = project / "phase2/stage1/sim/tb_unit.py"
    bench.write_text("import cocotb\nimport pytest\nfrom cocotb.triggers import Timer\n"
        "from cocotb.utils import get_sim_time\nHALF_NS=3\n" + unrelated
        + "class PinDriver:\n    def __init__(self, dut):\n        self.dut=dut\n"
        "    async def cycle(self):\n" + local + "        self.dut.clk.value=0\n"
        f"        await Timer({delay}, unit='ns')\n        self.dut.clk.value=1\n"
        f"        await Timer({delay}-0.5, unit='ns')\n        await Timer(0.5, unit='ns')\n"
        "        self.dut.clk.value=0\n"
        "@cocotb.test()\nasync def reference(dut):\n    dut.a.value=0\n"
        "    driver=PinDriver(dut)\n    first=get_sim_time(unit='ps')\n"
        "    await driver.cycle()\n    measured=get_sim_time(unit='ps')-first\n"
        "    print(f'MANUAL_CLOCK_PS={measured}', flush=True)\n"
        f"    assert measured=={expected_ps}\n    {action}\n")
    original = bench.read_bytes()
    result = gls(project, directory, {}, Commands(directory), state=state, config=config)
    logs = "\n".join(Path(path).read_text(errors="replace") for path in result["reports"]
                     if str(path).endswith(".log"))
    assert f"MANUAL_CLOCK_PS={expected_ps}.0" in logs, logs
    assert result["native_steps"][0]["status"] == expected, result
    assert bench.read_bytes() == original
    if style == "manual":
        assert "COCOTB_CLOCK_UNBOUND:" not in logs
    else:
        assert "COCOTB_CLOCK_UNBOUND:" in logs


def test_gls_simulates_each_macro_instance_from_its_own_netlist(tmp_path):
    from flow_native_verification import hierarchy_netlist

    child = tmp_path / "child.nl.v"
    child.write_text("module child(input a, output y);\n  sky130_fd_sc_hd__buf_1 _1_ (.A(a), .X(y));\nendmodule\n")
    parent = "module top(input a, output y);\n  child mprj (.a(a), .y(y));\nendmodule\n"
    netlist = tmp_path / "top.nl.v"
    netlist.write_text(parent)

    assert hierarchy_netlist(tmp_path, netlist, parent, {}) == (netlist, [])
    assert hierarchy_netlist(tmp_path, netlist, parent, {"MACROS": {"child": {"nl": []}}}) == (netlist, [])
    simulated, instances = hierarchy_netlist(tmp_path, netlist, parent,
                                             {"MACROS": {"child": {"nl": [str(child)]}}})
    assert instances == ["mprj"] and simulated != netlist
    assert "module top" in simulated.read_text() and "module child" in simulated.read_text()
    assert netlist.read_text() == parent


@pytest.mark.parametrize("annotation,expected", [
    ("applied", "PASS"), ("missing", "NOT_MEASURED"), ("zero", "NOT_MEASURED"), ("error", "FAIL")])
def test_hierarchical_gls_reads_the_simulator_annotation_result(tmp_path, monkeypatch, annotation, expected):
    project, directory = tmp_path / "project", tmp_path / "run"
    directory.mkdir()
    state, config = gls_fixture(project)
    netlist = Path(state["nl"])
    child = project / "hardened/child.nl.v"
    child.parent.mkdir()
    child.write_text(netlist.read_text().replace("module unit", "module child"))
    netlist.write_text("module unit(input a, output y);\nchild mprj(.a(a),.y(y));\nendmodule\n")
    config["MACROS"] = {"child": {"nl": [str(child)]}}
    originals = {path: path.read_bytes() for path in (netlist, child, Path(state["sdf"]["nom_tt"]))}
    invocations = []

    class SimulatorResult(Commands):
        def run(self, argv, cwd=None, *, input_text=None):
            argv = list(map(str, argv))
            invocations.append(argv)
            output = ""
            if argv[0] == "vvp":
                output = "ORACLE_TB_DONE pass=1/1\n"
                if annotation == "zero":
                    output += "SDF INFO: x.sdf:1: Putting delay: 0.000000 for index 0\n"
                elif annotation != "missing":
                    output += "SDF INFO: x.sdf:1: Putting delay: 0.054000 for index 0\n"
                if annotation == "error":
                    output += "SDF ERROR: annotation could not bind gate.a\n"
            log = self.directory / f"command_{len(self.records) + 1}.log"
            log.write_text(output)
            self.records.append({"command": argv, "exit_code": 0, "log": str(log), "seconds": 0.0})
            return subprocess.CompletedProcess(argv, 0, output, "")

    monkeypatch.setattr(shutil, "which", lambda name: name)
    result = gls(project, directory, {}, SimulatorResult(directory), state=state, config=config)
    assert [row["status"] for row in result["native_steps"]] == [expected], result
    assert [Path(argv[0]).name for argv in invocations] == ["iverilog", "vvp"]
    sources = [Path(arg) for arg in invocations[0] if arg.endswith(".v") and Path(arg).is_file()]
    assert any("module child" in path.read_text() and "module unit" in path.read_text() for path in sources)
    assert all(path.read_bytes() == body for path, body in originals.items())


@pytest.mark.parametrize("change", ["none", "swap", "disconnect", "pg", "master", "package_swap", "directional_outputs_join", "undefined_control"])
def test_native_eqy_blackbox_boundary_proves_pad_connections(tmp_path, change):
    if not shutil.which("eqy"):
        pytest.skip("Native EQY is required")
    gold, gate, cells, models, lef = [tmp_path/n for n in
        ("gold.v", "gate.v", "cells.lib", "pads.v", "pads.lef")]
    models.write_text("(* blackbox *) module INPUT_PAD #(parameter VARIANT=0)(input PAD,output Y,inout VP,VN);endmodule\n"
                      "(* blackbox *) module OTHER_PAD(input PAD,output Y,inout VP,VN);endmodule\n"
                      "(* blackbox *) module OUTPUT_PAD(input A,output PAD,inout VP,VN);endmodule\n")
    cells.write_text("library(neutral) {}\n")
    lef.write_text("\n".join(f"MACRO {master}\n CLASS PAD ;\n"
        " PIN VP\n  DIRECTION INOUT ;\n  USE POWER ;\n END VP\n"
        " PIN VN\n  DIRECTION INOUT ;\n  USE GROUND ;\n END VN\n"
        f"END {master}\n" for master in ("INPUT_PAD", "OUTPUT_PAD", "OTHER_PAD")))
    source = ("module unit(input a,b,output y,z,inout high,low);wire ai,bi,unused_a,unused_b;\n"
        "INPUT_PAD first(.PAD(a),.Y(ai),.VP(high),.VN(low));\n"
        "INPUT_PAD second(.PAD(b),.Y(bi),.VP(high),.VN(low));\n"
        "INPUT_PAD dormant_a(.PAD(a),.Y(unused_a),.VP(high),.VN(low));\n"
        "INPUT_PAD dormant_b(.PAD(b),.Y(unused_b),.VP(high),.VN(low));\n"
        "OUTPUT_PAD result(.A(ai^bi),.PAD(y),.VP(high),.VN(low));\n"
        "OUTPUT_PAD result2(.A(ai&bi),.PAD(z),.VP(high),.VN(low));endmodule\n")
    if change == "undefined_control":
        models.write_text(models.read_text().replace("input PAD,output Y", "input PAD,CTRL,output Y"))
        source = source.replace("first(.PAD(a)", "first(.CTRL(1'bx),.PAD(a)")
    gold.write_text(source)
    if change == "swap":
        source = source.replace("first(.PAD(a)", "first(.PAD(b)").replace("second(.PAD(b)", "second(.PAD(a)")
    elif change == "disconnect":
        source = source.replace(".Y(ai)", ".Y()")
    elif change == "pg":
        source = source.replace("first(.PAD(a),.Y(ai),.VP(high)", "first(.PAD(a),.Y(ai),.VP()")
    elif change == "master":
        source = source.replace("INPUT_PAD first", "OTHER_PAD first")
    elif change == "package_swap":
        source = source.replace("result(.A(ai^bi),.PAD(y)", "result(.A(ai^bi),.PAD(z)")
        source = source.replace("result2(.A(ai&bi),.PAD(z)", "result2(.A(ai&bi),.PAD(y)")
    elif change == "directional_outputs_join":
        source = source.replace("dormant_b(.PAD(b),.Y(unused_b)", "dormant_b(.PAD(b),.Y(unused_a)")
    elif change == "undefined_control":
        source = source.replace(".CTRL(1'bx)", ".CTRL(1'b0)")
    gate.write_text(source)
    config = {"DESIGN_NAME":"unit", "VERILOG_FILES":[str(gold)], "DEFAULT_CORNER":"typical",
              "LIB":{"typical":[str(cells)]}, "PAD_VERILOG_MODELS":[str(models)], "PAD_LEFS":[str(lef)]}
    result = eqy(tmp_path, tmp_path, {}, Commands(tmp_path), state={"nl":str(gate), "pnl":str(gate)}, config=config)
    core = next(step for step in result["native_steps"] if step["name"] == "Yosys.EQY.Core")
    assert core["status"] == ("FAIL" if change in {"swap", "disconnect", "package_swap"} else "PASS"), result
    if change in {"package_swap", "directional_outputs_join", "undefined_control"}:
        assert result["metrics"]["unproved_equivalence"] > 0, result
        assert result["metrics"]["final_lec_unproved"] > 0, result
    remainder = next(step for step in result["native_steps"] if step["name"] == "Yosys.Wrapper")
    assert remainder["status"] == ("FAIL" if change in {"disconnect", "pg", "master", "directional_outputs_join", "undefined_control"} else "PASS"), result
    assert (result["metrics"].get("unproved_equivalence") == 0) is (change == "none"), result


def test_gls_keeps_a_type_with_an_active_parameter_override(tmp_path):
    project, directory = tmp_path / 'project', tmp_path / 'run'
    directory.mkdir()
    state, config = gls_fixture(project)
    model = Path(config['CELL_VERILOG_MODELS'][0])
    model.write_text(model.read_text() + '''
module utility #(parameter DRIVE=0)(rail);
  inout rail;
  generate if (DRIVE) assign rail=1'b0; endgenerate
endmodule
''')
    lef = project / 'physical.lef'
    lef.write_text('MACRO utility\n CLASS CORE SPACER ;\n PIN rail\n'
                   ' DIRECTION INOUT ;\n USE POWER ;\n END rail\nEND utility\n')
    config['CELL_LEFS'] = [str(lef)]
    netlist = Path(state['nl'])
    netlist.write_text(netlist.read_text().replace('endmodule', '''
wire dummy;
utility passive(.rail(dummy));
utility #(.DRIVE(1)) active(.rail(y));
endmodule'''))
    result = gls(project, directory, {}, Commands(directory), state=state, config=config)
    assert result['native_steps'][0]['status'] == 'FAIL', result
    assert 'utility' not in json.loads((directory / 'gls.json').read_text())['physical_only_types_omitted']


@pytest.mark.parametrize('kind', ['passive', 'ansi', 'header_macro'])
def test_gls_keeps_a_connector_with_an_unknown_pin_on_live_logic(tmp_path, kind):
    project, directory = tmp_path / 'project', tmp_path / 'run'
    directory.mkdir()
    state, config = gls_fixture(project)
    model = project / 'connector.v'
    if kind == 'ansi':
        header = 'module connector(inout p0,p1,g0,g1);\n'
    elif kind == 'passive':
        header = 'module connector(p0,p1,g0,g1); inout p0,p1,g0,g1;\n'
    else:
        library = Path(config['CELL_VERILOG_MODELS'][0])
        library.write_text(library.read_text() + '\n`define CONNECTOR_PORTS p0,p1,g0,g1\n')
        header = 'module connector(`CONNECTOR_PORTS); inout p0,p1,g0,g1;\n'
    model.write_text(header + 'assign p1=p0; assign g1=g0;\nendmodule\n')
    config['PAD_VERILOG_MODELS'] = [str(model)]
    lef = project / 'physical.lef'
    lef.write_text('MACRO connector\n' + ''.join(
        f' PIN {pin}\n DIRECTION INOUT ;\n USE {use} ;\n END {pin}\n'
        for pin, use in [('p0', 'POWER'), ('p1', 'POWER'), ('g0', 'GROUND'), ('g1', 'GROUND')])
        + 'END connector\n')
    config['PAD_LEFS'] = [str(lef)]
    netlist = Path(state['nl'])
    netlist.write_text(netlist.read_text().replace('endmodule', '''
wire v0,v1,g0,g1;
connector rail(.p0(v0),.p1(v1),.g0(g0),.g1(g1),.aux0(y),.aux1(a));
endmodule'''))
    result = gls(project, directory, {}, Commands(directory), state=state, config=config)
    assert result['native_steps'][0]['status'] == 'FAIL', result
    assert 'connector' not in json.loads((directory / 'gls.json').read_text())['physical_only_types_omitted']


def test_gls_keeps_connector_when_testbench_observes_unknown_pin(tmp_path):
    project, directory = tmp_path / 'project', tmp_path / 'run'
    directory.mkdir()
    state, config = gls_fixture(project)
    model = project / 'connector.v'
    model.write_text('module connector(inout p0,p1,g0,g1);\nassign p1=p0; assign g1=g0;\nendmodule\n')
    config['PAD_VERILOG_MODELS'] = [str(model)]
    lef = project / 'physical.lef'
    lef.write_text('MACRO connector\n' + ''.join(
        f' PIN {pin}\n DIRECTION INOUT ;\n USE {use} ;\n END {pin}\n'
        for pin, use in [('p0', 'POWER'), ('p1', 'POWER'), ('g0', 'GROUND'), ('g1', 'GROUND')])
        + 'END connector\n')
    config['PAD_LEFS'] = [str(lef)]
    netlist = Path(state['nl'])
    netlist.write_text(netlist.read_text().replace('endmodule', '''
wire v0,v1,g0,g1,aux0,aux1;
connector rail(.p0(v0),.p1(v1),.g0(g0),.g1(g1),.aux0(aux0),.aux1(aux1));
endmodule'''))
    bench = project / 'phase2/stage1/sim/tb_unit.v'
    bench.write_text(bench.read_text().replace('endmodule', '''
initial begin
  #1; force dut.aux0 = 1'b1;
  #1; if (dut.aux0 !== 1'b1) $fatal(1, "hierarchical net failed");
  release dut.aux0;
end
endmodule'''))
    result = gls(project, directory, {}, Commands(directory), state=state, config=config)
    assert result['native_steps'][0]['status'] == 'FAIL', result
    assert 'connector' not in json.loads((directory / 'gls.json').read_text())['physical_only_types_omitted']


@pytest.mark.parametrize("iopath,wire,expected", [
    # OpenSTA's single-corner form leaves the typical slot empty. Read at TYPICAL as written,
    # Icarus applies no delay; the 6 ns cell delay must reach the bench and fail its 5 ns check.
    ("(6::6)", "(0.5::0.5)", "FAIL"),
    ("(1::1)", "(0.5::0.5)", "PASS"),
    # Every delay zero: a zero-delay simulation is not SDF-annotated evidence.
    ("(0:0:0)", "(0:0:0)", "NOT_MEASURED"),
    # Disagreeing min/max with no typical value: no delay is invented for a nom corner.
    ("(1::2)", "(0.5::0.5)", "NOT_MEASURED"),
])
def test_gls_nom_corner_simulates_the_sdf_delays_not_zero(tmp_path, iopath, wire, expected):
    if not all(shutil.which(name) for name in ("iverilog", "vvp")):
        pytest.skip("Native Icarus is required")
    project, directory = tmp_path / "project", tmp_path / "run"
    directory.mkdir()
    state, config = gls_fixture(project, iopath=iopath, wire=wire)
    result = gls(project, directory, {"simulator": "icarus"}, Commands(directory), state=state, config=config)
    row = result["native_steps"][0]
    assert row["status"] == expected, result
    if expected == "PASS":
        assert row["sdf_nonzero_delays_applied"] > 0, row
    if iopath == "(0:0:0)":
        assert row["ran"] and "zero-delay" in row["detail"], row
    if iopath == "(1::2)":
        assert not row["ran"] and "cannot be read at TYPICAL" in row["detail"], row


@pytest.mark.parametrize("split", [False, True])
def test_gls_fails_on_reported_timing_violation_with_clean_function(tmp_path, split):
    if not all(shutil.which(name) for name in ("iverilog", "vvp")):
        pytest.skip("Native Icarus is required")
    project, directory = tmp_path / "project", tmp_path / "run"
    directory.mkdir()
    state, config = gls_fixture(project, wire="(0:0:0)")
    path = Path(config["CELL_VERILOG_MODELS"][0])
    path.write_text(path.read_text().replace("endspecify", "$setup(posedge a, negedge a, 3); endspecify"))
    sdf = Path(state["sdf"]["nom_tt"])
    sdf.write_text(sdf.read_text().rstrip()[:-2]
                   + " (TIMINGCHECK (SETUP (posedge a) (negedge a) (3:3:3)))))\n")
    bench = project / "phase2/stage1/sim/tb_unit.v"
    bench.write_text(bench.read_text().replace("#5; a=1;", "#1; a=1; #2; a=0; #2; a=1;"))
    tool = {"functional_simulator": "verilator", "stop_on_failure": True} if split else {}
    result = gls(project, directory, tool, Commands(directory), state=state, config=config)
    row, = [row for row in result["native_steps"] if row["name"] == "Icarus.GLS"]
    assert row["status"] == "FAIL" and row["exit_code"] == 0, result
    assert row["sdf_errors"] == 0 and row["failures"] == 0, result
    assert row["unexcused_timing_violations"] == 1, result
    assert result["metrics"]["gls_failures"] == 1, result
