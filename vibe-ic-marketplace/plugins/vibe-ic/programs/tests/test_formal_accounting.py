import json
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from formal_accounting import account, metrics, proof_kind, sby_options  # noqa: E402
from l22_coverage_goal_emit import proof_obligations, run as emit_l22  # noqa: E402


def _sby_task(output: Path, mode: str, depth: int, engine: str, properties):
    output.mkdir(parents=True)
    (output / "config.sby").write_text(
        f"[options]\nmode {mode}\ndepth {depth}\n\n[engines]\n{engine}\n\n[script]\nprep\n")
    db = sqlite3.connect(output / "status.sqlite")
    db.executescript(
        "CREATE TABLE task_property (id INTEGER PRIMARY KEY, task INTEGER, src TEXT, name TEXT,"
        " hdlname TEXT, kind TEXT, created REAL);"
        "CREATE TABLE task_property_status (id INTEGER PRIMARY KEY, task_property INTEGER,"
        " task_trace INTEGER, status TEXT, data TEXT, created REAL);"
        "CREATE TABLE task_trace (id INTEGER PRIMARY KEY, task INTEGER, trace TEXT, path TEXT, kind TEXT,"
        " engine_case TEXT, created REAL);"
        "INSERT INTO task_trace VALUES (1,1,'trace_induct','engine_0/trace_induct.vcd','vcd','induction',0);"
        "INSERT INTO task_trace VALUES (2,1,'trace','engine_0/trace.vcd','vcd','basecase',0);")
    for index, (name, kind, status) in enumerate(properties, 1):
        db.execute("INSERT INTO task_property VALUES (?,1,'h.sv:1',?,?,?,0)",
                   (index, json.dumps(["h", name]), "h." + name, kind))
        trace = {"FAIL_INDUCTION": 1, "FAIL_BASECASE": 2}.get(status)
        db.execute("INSERT INTO task_property_status VALUES (?,?,?,?,?,0)",
                   (index, index, trace, "FAIL" if trace else status, '{"step": 11}' if trace == 2 else "{}"))
    db.commit()
    db.close()
    (output / "status").write_text(("FAIL" if any(status in {"FAIL", "FAIL_BASECASE"} for _, _, status in properties) else "PASS") + " 0 0\n")
    return {"task": f"h.sby:{mode}", "deck": "h.sby", "task_name": mode, "output": output, "model": output / "model/cover_inputs.json",
            "config": (output / "config.sby").read_text()}


def _project(tmp_path, doc_line):
    docs = tmp_path / "input/docs"
    docs.mkdir(parents=True)
    (docs / "plan.md").write_text("# Plan\n\n" + doc_line + "\n"
                                  "Formal equivalence check (optional but recommended).\n")
    generated = tmp_path / "phase1/generated_docs"
    generated.mkdir(parents=True)
    (generated / "L22_VERIFICATION_PLAN.json").write_text(json.dumps(
        {"fields": {"coverage_goals": [], "formal_properties": []}}))
    return tmp_path


def test_proof_kind_separates_unbounded_from_bounded():
    assert proof_kind(sby_options("[options]\nmode prove\n[engines]\nabc pdr\n")) == "unbounded (PDR)"
    assert proof_kind(sby_options("[options]\nmode bmc\ndepth 25\n[engines]\nabc bmc3\n")) == "bounded to depth 25"


def test_only_stated_proof_obligations_are_lifted(tmp_path):
    project = _project(tmp_path, "Prove that out equals a times b for every legal input.")
    rows = proof_obligations(project)
    assert [(row["line"], row["must_prove"]) for row in rows] == [(3, True)]
    emit_l22(project)
    l22 = json.loads((project / "phase1/generated_docs/L22_VERIFICATION_PLAN.json").read_text())
    assert l22["fields"]["formal_properties"][0]["source"] == "input/docs/plan.md"
    emit_l22(project)
    l22 = json.loads((project / "phase1/generated_docs/L22_VERIFICATION_PLAN.json").read_text())
    assert len(l22["fields"]["formal_properties"]) == 1


def test_must_prove_requirement_without_property_is_not_measured(tmp_path):
    project = _project(tmp_path, "Prove that out equals a times b for every legal input.")
    emit_l22(project)
    task = _sby_task(tmp_path / "run/prove", "prove", 20, "abc pdr", [("a_reset", "ASSERT", "PASS")])
    result = account(project, [task])
    assert result["assertions"]["proven_unbounded"] == 1
    assert result["must_prove_not_measured"] == ["L22:plan.md:3"]
    assert "must_prove_requirement_coverage" not in metrics(result)


def test_traced_property_decides_the_requirement_only_when_unbounded(tmp_path):
    project = _project(tmp_path, "Prove that out equals a times b for every legal input.")
    emit_l22(project)
    formal = project / "phase2/stage1/formal"
    formal.mkdir(parents=True)
    (formal / "formal_expert_review.json").write_text(json.dumps({"dispositions": [
        {"status": "AUTHORED", "property": "a_product", "source": "input/docs/plan.md", "line": 3,
         "native_assertion": {"deck": "h.sby", "task": "prove", "name": "h.a_product"}}]}))
    bounded = _sby_task(tmp_path / "run/bmc", "bmc", 25, "abc bmc3",
                        [("a_product", "ASSERT", "PASS"), ("c_product", "COVER", "PASS")])
    result = account(project, [bounded])
    assert result["assertions"]["per_property"]["a_product"] == "BOUNDED_25"
    assert result["requirements"][0]["verdict"] == "NOT_MEASURED"
    assert result["covers"]["reached"] == 1
    proved = _sby_task(tmp_path / "run/prove", "prove", 20, "abc pdr", [("a_product", "ASSERT", "PASS")])
    result = account(project, [proved, bounded])
    assert metrics(result)["must_prove_requirement_coverage"] == {
        "required": ["L22:plan.md:3"], "observed": ["L22:plan.md:3"]}
    refuted = _sby_task(tmp_path / "run/refuted", "prove", 20, "abc pdr", [("a_product", "ASSERT", "FAIL")])
    result = account(project, [refuted])
    assert result["requirements"][0]["verdict"] == "REFUTED"
    assert metrics(result)["must_prove_requirement_coverage"]["observed"] == []


def test_a_binding_to_another_proven_assertion_does_not_prove_the_traced_property(tmp_path):
    project = _project(tmp_path, "Prove that out equals a times b for every legal input.")
    emit_l22(project)
    formal = project / "phase2/stage1/formal"
    formal.mkdir(parents=True)
    task = _sby_task(tmp_path / "run/prove", "prove", 20, "abc pdr",
                     [("a_product", "ASSERT", "UNKNOWN"), ("a_reset_safety_1", "ASSERT", "PASS")])
    row = {"status": "AUTHORED", "property": "a_product", "source": "input/docs/plan.md", "line": 3,
           "native_assertion": {"deck": "h.sby", "task": "prove", "name": "h.a_reset_safety_1"}}
    (formal / "formal_expert_review.json").write_text(json.dumps({"dispositions": [row]}))
    requirement = account(project, [task])["requirements"][0]
    assert (requirement["status"], requirement["verdict"]) == ("BOUNDED_OR_UNKNOWN", "NOT_MEASURED")
    row["property"] = "a_reset_safety_1"
    (formal / "formal_expert_review.json").write_text(json.dumps({"dispositions": [row]}))
    assert account(project, [task])["requirements"][0]["verdict"] == "PROVEN"

def test_document_proof_obligation_reaches_the_expert_request(tmp_path):
    from formal_harness_gen import declaration_obligations
    project = _project(tmp_path, "Prove that out equals a times b for every legal input.")
    emit_l22(project)
    rows = [row for row in declaration_obligations(project)["obligations"] if row["layer"] == "L22"]
    assert [(row["id"], row["source"], row["line"]) for row in rows] == [
        ("L22.proof_obligation_plan_3", "input/docs/plan.md", 3)]


def test_abc_failing_output_is_mapped_to_its_assertion(tmp_path):
    project = _project(tmp_path, "Prove that out equals a times b for every legal input.")
    task = _sby_task(tmp_path / "run/bmc", "bmc", 48, "abc bmc3",
                     [("a_reset", "ASSERT", "UNKNOWN"), ("a_product", "ASSERT", "UNKNOWN")])
    (task["output"] / "model").mkdir()
    (task["output"] / "model/design_aiger.ywa").write_text(json.dumps({"asserts": [["\\a_reset"], ["\\a_product"]]}))
    (task["output"] / "logfile.txt").write_text(
        'SBY 1:00:00 [x] engine_0: Output 1 of miter "model/design_aiger" was asserted in frame 11.\n')
    result = account(project, [task])
    assert result["assertions"]["per_property"]["a_product"] == "REFUTED"
    assert result["assertions"]["counterexample_frames"] == {"a_product": 11}
    assert result["assertions"]["per_property"]["a_reset"] == "UNKNOWN"


def test_assertion_whose_enable_is_never_reached_is_vacuous(tmp_path):
    project = _project(tmp_path, "Prove that out equals a times b for every legal input.")
    emit_l22(project)
    formal = project / "phase2/stage1/formal"
    formal.mkdir(parents=True)
    (formal / "formal_expert_review.json").write_text(json.dumps({"dispositions": [
        {"status": "AUTHORED", "property": "a_product", "source": "input/docs/plan.md", "line": 3,
         "native_assertion": {"deck": "h.sby", "task": "prove", "name": "h.a_product"}}]}))
    task = _sby_task(tmp_path / "run/prove", "prove", 20, "abc pdr", [("a_product", "ASSERT", "PASS")])
    cover = tmp_path / "run/prove/cover"
    _sby_task(cover, "cover", 20, "smtbmc yices", [("enable_cover", "COVER", "FAIL")])
    _enable_links(cover, ("a_product", "enable_cover", "1"))
    result = account(project, [task])
    assert result["assertions"]["enable_not_reached"] == ["a_product"]
    assert result["requirements"][0]["status"] == "ENABLE_NOT_REACHED"
    assert result["requirements"][0]["verdict"] == "NOT_MEASURED"
    assert "must_prove_requirement_coverage" not in metrics(result)


def test_run_budget_statuses_are_not_verdicts():
    from flow_native_adapters import sby_budget_detail
    assert sby_budget_detail("TIMEOUT", "[options]\nmode prove\ntimeout 900\n") == (
        "run budget exhausted (900 s): not a verdict")
    assert "not a verdict" in sby_budget_detail("UNKNOWN", "[options]\nmode prove\ndepth 16\n")
    assert sby_budget_detail("FAIL", "[options]\nmode cover\ndepth 48\n") == (
        "covers not reached within depth 48 (run budget): not a verdict")
    assert sby_budget_detail("FAIL", "[options]\nmode prove\n") is None
    assert sby_budget_detail("PASS", "[options]\nmode prove\n") is None


def test_a_proof_whose_enable_cover_is_not_reached_never_reads_pass():
    """A proved assertion beside an unreached enable cover is NOT_MEASURED at best."""
    import flow_engine
    from flow_native_adapters import sby_budget_detail
    table = json.loads((Path(__file__).resolve().parents[2] / "flow/steps.json").read_text())
    row = next(row for row in table["steps"] if row["name"] == "formal_verification")
    cover = {"name": "deck.sby:prove.Cover", "ran": True, "exit_code": 2, "status": "NOT_MEASURED",
             "unqualified_native_status": "FAIL",
             "detail": sby_budget_detail("FAIL", "[options]\nmode cover\ndepth 40\n")}
    prove = {"name": "SymbiYosys.prove", "ran": True, "exit_code": 0, "status": "PASS"}
    for metrics in ({"unproved_required_properties": 0, "cover_tasks_not_reached_within_depth": 1},
                    {"unproved_required_properties": 0, "cover_tasks_not_reached_within_depth": 1,
                     "proof_partition_coverage": {"required": ["deck.sby:prove"], "observed": ["deck.sby:prove"]},
                     "must_prove_requirement_coverage": {"required": [], "observed": []}}):
        tool = flow_engine.ToolResult(ran=True, exit_code=2, metrics=metrics, native_steps=[prove, cover])
        measured = flow_engine.measure(row["checks"], metrics, {}, {"always": True, "has_digital": True})
        assert flow_engine.evaluate(tool, measured) == "NOT_MEASURED"


def test_an_induction_step_failure_is_not_a_refutation(tmp_path):
    """k-induction's induction trace may start unreachable: only a base-case trace refutes."""
    project = _project(tmp_path, "Prove that out equals a times b for every legal input.")
    task = _sby_task(tmp_path / "run/prove", "prove", 40, "smtbmc bitwuzla",
                     [("a_reset", "ASSERT", "FAIL_INDUCTION"), ("h_state", "ASSERT", "FAIL_BASECASE")])
    result = account(project, [task])
    assert result["assertions"]["per_property"] == {"a_reset": "UNKNOWN", "h_state": "REFUTED"}
    assert result["assertions"]["counterexample_frames"] == {"h_state": 11}


def test_native_safety_pass_does_not_claim_nonvacuity_without_an_antecedent_target(tmp_path):
    from formal_accounting import summary
    project = _project(tmp_path, "Prove that the guarded output is correct.")
    task = _sby_task(tmp_path / "run/prove", "prove", 8, "abc pdr",
                     [("a_guard", "ASSERT", "PASS")])
    result = account(project, [task])
    assert result["assertions"]["per_property"]["a_guard"] == "PROVEN"
    qualification = result["assertions"]["non_vacuity"]["a_guard"]
    assert qualification["status"] == "NOT_MEASURED"
    assert qualification["enable_covers"] == []
    assert "antecedent" in qualification["reason"]
    assert "Non-vacuity NOT_MEASURED" in summary(result)


def _enable_links(cover, *links):
    model = cover / "model"
    model.mkdir()
    cells = [{"name": name, "parameters": {"FLAVOR": flavor},
              "attributes": {"vibeic_enable_parent": tag}}
             for parent, target, tag in links
             for name, flavor in ((parent, "assert"), (target, "cover"))]
    (model / "design.json").write_text(json.dumps({"modules": [
        {"name": "h", "cell_sorts": [{"type": "$check", "cells": cells}]}]}))


def test_same_source_guards_only_credit_their_own_native_covers(tmp_path):
    project = _project(tmp_path, "Prove that the guarded output is correct.")
    task = _sby_task(tmp_path / "run/prove", "prove", 8, "abc pdr",
                     [("a_early", "ASSERT", "PASS"), ("a_late_", "ASSERT", "PASS")])
    cover = task["output"] / "cover"
    _sby_task(cover, "cover", 8, "smtbmc yices",
              [("target17", "COVER", "PASS"), ("target18", "COVER", "FAIL")])
    _enable_links(cover, ("a_early", "target17", "1"), ("a_late_", "target18", "2"))
    nv = account(project, [task])["assertions"]["non_vacuity"]
    assert [(c["cover"], c["status"]) for c in nv["a_early"]["enable_covers"]] == [("h.target17", "PASS")]
    assert [(c["cover"], c["status"]) for c in nv["a_late_"]["enable_covers"]] == [("h.target18", "FAIL")]
    model = cover / "model/design.json"
    model.write_text(model.read_text().replace('"vibeic_enable_parent": "2"', '"vibeic_enable_parent": "1"'))
    nv = account(project, [task])["assertions"]["non_vacuity"]
    for name in ("a_early", "a_late_"):
        assert nv[name]["enable_covers"] == []
        assert "uniquely linked" in nv[name]["reason"]


def test_enable_coverage_keeps_its_engine_and_bound_without_becoming_antecedent_coverage(tmp_path):
    project = _project(tmp_path, "Prove that the guarded output is correct.")
    task = _sby_task(tmp_path / "run/prove", "prove", 8, "abc pdr",
                     [("a_guard", "ASSERT", "PASS")])
    cover = tmp_path / "run/prove/cover"
    _sby_task(cover, "cover", 8, "smtbmc yices", [("enable_cover", "COVER", "FAIL")])
    _enable_links(cover, ("a_guard", "enable_cover", "1"))
    result = account(project, [task])
    qualification = result["assertions"]["non_vacuity"]["a_guard"]
    assert qualification["status"] == "NOT_MEASURED"
    assert qualification["enable_covers"] == [{
        "task": "h.sby:prove", "cover": "h.enable_cover", "status": "FAIL",
        "depth": 8, "engines": ["smtbmc yices"]}]
    assert "bounded" in qualification["reason"]
    later = _sby_task(tmp_path / "second/prove", "prove", 32, "abc pdr", [("a_guard", "ASSERT", "PASS")])
    _sby_task(tmp_path / "second/prove/cover", "cover", 32, "smtbmc yices",
                      [("enable_cover", "COVER", "PASS")])
    _enable_links(later["output"] / "cover", ("a_guard", "enable_cover", "1"))
    result = account(project, [task, later])
    qualification = result["assertions"]["non_vacuity"]["a_guard"]
    assert qualification["status"] == "NOT_MEASURED"
    assert {row["depth"] for row in qualification["enable_covers"]} == {8, 32}
    assert {row["status"] for row in qualification["enable_covers"]} == {"FAIL", "PASS"}


def test_native_sby_proof_does_not_transfer_between_decks_with_the_same_label(tmp_path):
    import os
    import shutil
    import subprocess

    import pytest

    if not shutil.which("sby"):
        pytest.skip("SymbiYosys not installed")
    original = os.environ.get("SPM_IP_PROOF_INPUT")
    if original:
        project = tmp_path
        docs = project / "input/docs"
        docs.mkdir(parents=True)
        shutil.copy2(original, docs / "L7_verification_plan.md")
        source, line = "input/docs/L7_verification_plan.md", 33
        generated = project / "phase1/generated_docs"
        generated.mkdir(parents=True)
        (generated / "L22_VERIFICATION_PLAN.json").write_text('{"fields": {}}')
    else:
        project = _project(tmp_path, "Prove that out equals a times b for every legal input.")
        source, line = "input/docs/plan.md", 3
    emit_l22(project)
    assert (source, line) in [(r["source"], r["line"]) for r in proof_obligations(project)]
    formal = project / "phase2/stage1/formal"
    formal.mkdir(parents=True)
    (formal / "formal_expert_review.json").write_text(json.dumps({"dispositions": [
        {"status": "AUTHORED", "property": "a_product", "source": source, "line": line}]}))

    def deck(name, top, mode, engine):
        config = formal / f"{name}.sby"
        config.write_text(f"[options]\nmode {mode}\ndepth 5\n[engines]\n{engine}\n"
                          f"[script]\nread -formal {top}.sv\nprep -top {top}\n"
                          f"[file {top}.sv]\nmodule {top}(input clk);\n"
                          "reg [1:0] q = 0;\nreg [1:0] r = 0;\n"
                          "always @(posedge clk) begin\n q <= q + 1; r <= r - 1;\n"
                          "a_product: assert(q == -r);\nend\nendmodule\n")
        output = formal / name
        proc = subprocess.run(["sby", "-d", str(output), str(config)], cwd=formal,
                              capture_output=True, text=True, timeout=60)
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert (output / "status").read_text().split()[0] == "PASS"
        return {"task": f"{config.name}:{mode}", "deck": config.name, "task_name": mode,
                "output": output, "config": config.read_text(),
                "model": output / "model/cover_inputs.json"}

    prove = deck("other_subject", "check_top", "prove", "smtbmc yices")
    bmc = deck("bounded_subject", "check_top", "bmc", "smtbmc yices")
    req = lambda result: next(r for r in result["requirements"] if r["line"] == line)
    assert req(account(project, [prove, bmc]))["verdict"] == "NOT_MEASURED"  # unqualified trace

    def bind(task):
        receipt = formal / "formal_expert_review.json"
        data = json.loads(receipt.read_text())
        data["dispositions"][0]["native_assertion"] = {
            "deck": task["deck"], "task": task["task_name"], "name": "check_top.a_product"}
        receipt.write_text(json.dumps(data))

    bind(prove)
    assert req(account(project, [prove, bmc]))["status"] == "PROVEN"
    bind(bmc)
    assert req(account(project, [prove, bmc]))["verdict"] == "NOT_MEASURED"
    # Exactly the same deck / HDL name / span, but disjoint task results.
    replay = tmp_path / "review_replay"
    shutil.copytree(bmc["output"], replay)
    companion = {**bmc, "output": replay, "deck": prove["deck"], "task": f"{prove['deck']}:bmc"}
    bind(companion)
    assert req(account(project, [prove, companion]))["verdict"] == "NOT_MEASURED"
    bind(prove)
    with sqlite3.connect(companion["output"] / "status.sqlite") as db:
        db.execute("UPDATE task_property SET src='moved.sv:8'")
    assert req(account(project, [prove, companion]))["status"] == "PROVEN"
    bind(companion)
    with sqlite3.connect(companion["output"] / "status.sqlite") as db:
        db.execute("UPDATE task_property SET kind='COVER'")
    assert req(account(project, [prove, companion]))["verdict"] == "NOT_MEASURED"
    (companion["output"] / "status.sqlite").unlink()
    assert req(account(project, [prove, companion]))["verdict"] == "NOT_MEASURED"
    bind(prove)
    incomplete = tmp_path / "incomplete"
    shutil.copytree(prove["output"], incomplete)
    (incomplete / "status").unlink()
    assert req(account(project, [{**prove, "output": incomplete}]))["verdict"] == "NOT_MEASURED"


def test_abc_maps_full_native_witness_hierarchy(tmp_path):
    from formal_accounting import native_properties

    task = _sby_task(tmp_path / "fail", "bmc", 25, "abc bmc3",
                     [("left.a_product", "ASSERT", "UNKNOWN"), ("right.a_product", "ASSERT", "UNKNOWN")])
    output = task["output"]
    (output / "model").mkdir()
    (output / "model/design_aiger.ywa").write_text(json.dumps({"asserts": [["\\left", "\\a_product"]]}))
    (output / "logfile.txt").write_text('Output 0 of miter "test" was asserted in frame 4\n')
    rows = native_properties(output)
    assert [(r["name"], r["status"]) for r in rows] == [
        ("h.left.a_product", "FAIL"), ("h.right.a_product", "UNKNOWN")]
    assert rows[0]["counterexample_frame"] == 4
