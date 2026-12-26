"""Native parsed-source structural observations, not elaboration or logic scoring."""
import copy
import os
import subprocess
from pathlib import Path

import pytest

import benchmark_dispatch as dispatch
import librelane_contract as launch
import rtl_repair_contract as rc

QUOTE = "Implement the top module with exactly two always procedures."
PROMPT = "Module name: sample\nOutput y is a XOR b. " + QUOTE
BASE = """module sample(input wire a,b, output wire y);
assign y = a ^ b;
endmodule
"""
CORRECT = """module sample(input wire a,b, output reg y);
reg temp;
always @* temp = a;
always_comb y = temp ^ b;
endmodule
"""


def source_requirement(counts):
    if counts and all(type(n) is int and n >= 0 for n in counts.values()):
        quote = "The exact direct source procedure counts are " + ", ".join(
            f"{kind}: {n}" for kind, n in counts.items()) + "."
        return "Module name: sample\nOutput y is a XOR b. " + quote, quote
    return PROMPT, QUOTE


def declaration(text, counts=None):
    prompt, quote = source_requirement(counts)
    return {
        "schema": rc.SCHEMA_PROMPT_STRUCTURAL,
        "candidate_path": "sample.sv", "top": "sample",
        "abstraction": rc.SOURCE_PROCESS_ABSTRACTION,
        "scope": "top_module_source_processes",
        "candidate_sha256": rc.sha256_text(text),
        "requirement_source": {
            "path": "input/phase1_prompt.md", "sha256": rc.sha256_text(prompt),
            "quote": quote, "quote_sha256": rc.sha256_text(quote),
        },
        "expectations": {"exact_process_counts": counts if counts is not None
                         else {"always_family": 2}},
    }


@pytest.fixture
def native(monkeypatch):
    image = os.environ.get("VIBEIC_STRUCTURAL_TEST_IMAGE")
    if not image or "@sha256:" not in image:
        pytest.skip("select immutable native image for source process proof")
    monkeypatch.delenv("VIBEIC_EDA_CONTAINER", raising=False)
    monkeypatch.setenv("VIBEIC_EDA_IMAGE", image)
    # Test executor may opt into its already-reserved CPU lane.
    cpuset = os.environ.get("VIBEIC_STRUCTURAL_TEST_CPUSET")
    if cpuset:
        normal = launch._image_tool_argv
        def bounded(argv, **kw):
            args = normal(argv, **kw)
            memory = next((a.split("=", 1)[1] for a in args if a.startswith("--memory=")), "4g")
            return args[:2] + ["--cpuset-cpus", cpuset, f"--memory-swap={memory}"] + args[2:]
        monkeypatch.setattr(launch, "_image_tool_argv", bounded)
    return image


def run(tmp_path, source, counts=None, edit=None):
    candidate = tmp_path / "sample.sv"
    candidate.write_text(source)
    contract = declaration(source, counts)
    if edit:
        edit(contract)
    return rc.run_structural_contract(candidate, contract, original_source=None,
        requirement_sources={"input/phase1_prompt.md": source_requirement(counts)[0]})


def test_native_source_count_and_functionally_equivalent_wrong_shape(tmp_path, native):
    bad = run(tmp_path, BASE)
    assert bad["verdict"] == "FAIL", bad
    assert bad["observation"]["source_process_counts"]["always_family"] == 0
    good = run(tmp_path, CORRECT, {"always_family": 2, "always": 1, "always_comb": 1})
    assert good["verdict"] == "PASS", good
    assert good["execution"]["image"] == native
    assert good["execution"]["source_cst_json_sha256"]
    assert "slang" in good["execution"]["command"]
    assert "source_cst.json" in good["execution"]["script"]


def test_top_only_comments_and_strings_do_not_inflate_count(tmp_path, native):
    source = """// always_comb bogus, `include "not_a_file"
module helper(input a, output reg y);
always @* y=a;
endmodule
module sample(input a,b, output reg y);
localparam TEXT = "always_ff `include fake";
reg flag;
initial flag=0;
always @* y=a^b;
endmodule
"""
    result = run(tmp_path, source, {"always_family": 1, "always": 1,
                                   "always_ff": 0, "initial": 1})
    assert result["verdict"] == "PASS", result


def test_native_always_flavors_and_benign_directive(tmp_path, native):
    source = """`timescale 1ns/1ps
`default_nettype none
module sample(input a,b, clk, enable, output logic y,q,r);
always_comb y=a^b;
always_ff @(posedge clk) q<=a;
always_latch if(enable) r<=b;
endmodule
"""
    result = run(tmp_path, source, {"always_family": 3, "always": 0,
        "always_comb": 1, "always_ff": 1, "always_latch": 1, "initial": 0})
    assert result["verdict"] == "PASS", result


@pytest.mark.parametrize("source", [
    """module sample(input a,b, output wire [1:0] y);
for(genvar i=0;i<2;i++) begin: G
reg t;
always @* t=a^b;
assign y[i]=t;
end
endmodule
""",
    '`define BODY always @* y=a^b;\nmodule sample(input a,b, output reg y);\n`BODY\nendmodule\n',
    '`ifdef SELECT\n' + CORRECT + '`else\n' + BASE + '`endif\n',
    'module sample(input a,b, output reg y);\n`include "outside.svh"\nendmodule\n',
    'module sample(input a,b, output reg y); always_comb ??? endmodule',
    CORRECT.replace("module sample", "module different"),
    CORRECT + CORRECT,
])
def test_native_scope_does_not_guess_unmeasured_source(tmp_path, native, source):
    result = run(tmp_path, source)
    assert result["verdict"] == "NOT_MEASURED", result


@pytest.mark.parametrize("counts", [{}, {"always_family": True},
    {"always_family": -1}, {"unknown": 1}, {"always_family": "2"}])
def test_ambiguous_counts_refused_before_native_launch(tmp_path, monkeypatch, counts):
    monkeypatch.setattr(rc, "_structural_image", lambda *a: pytest.fail("native launch"))
    result = run(tmp_path, BASE, counts)
    assert result["verdict"] == "NOT_MEASURED"


def test_unavailable_tool_fails_closed(tmp_path, monkeypatch):
    monkeypatch.setattr(rc, "_structural_image", lambda *a: (None, "operator runtime unavailable"))
    assert run(tmp_path, BASE)["verdict"] == "NOT_MEASURED"


def test_wrong_binding_and_script_refused_before_native_launch(tmp_path, monkeypatch):
    monkeypatch.setattr(rc, "_structural_image", lambda *a: pytest.fail("native launch"))
    assert run(tmp_path, BASE, edit=lambda d: d.update(candidate_sha256="bad"))["verdict"] == "REFUSED"
    assert run(tmp_path, BASE, edit=lambda d: d.update(script="echo PASS"))["verdict"] == "REFUSED"
    assert run(tmp_path, BASE, edit=lambda d: d.update(abstraction=rc.STRUCTURAL_ABSTRACTION))["verdict"] == "NOT_MEASURED"


def test_existing_reviewer_proof_and_normal_repair_replay(tmp_path, native, monkeypatch):
    project = tmp_path / "project"
    working = project / "phase2/stage1/rtl/sample.sv"
    working.parent.mkdir(parents=True)
    working.write_text(BASE)
    frozen = tmp_path / "frozen.sv"
    frozen.write_text(BASE)
    task = {"project": str(project)}
    # These are the existing route-envelope predicates; no new authority.
    monkeypatch.setattr(dispatch, "_original_prompt_without_context", lambda task: PROMPT)
    monkeypatch.setattr(dispatch, "_task_rtl_input", lambda task: "original")
    old = declaration(BASE)
    result = dispatch._run_review_structural_proof(task, {
        "rtl_paths": [str(frozen)], "source_rtl_paths": [str(working)]}, old, PROMPT)
    assert result["verdict"] == "FAIL", result
    working.write_text(CORRECT)
    distinct = copy.deepcopy(old)
    distinct["candidate_sha256"] = rc.sha256_text(CORRECT)
    replay = rc.validate_normal_repair_contract({}, {"sample.sv": CORRECT},
        {"schema": rc.SCHEMA_PROMPT_COMPLETION, "structural": distinct},
        candidate_path=working, original_source=None,
        requirement_sources={"input/phase1_prompt.md": PROMPT})
    assert replay["verdict"] == "PASS", replay
    assert result["execution"]["script_sha256"] == replay["structural"]["execution"]["script_sha256"]


@pytest.mark.parametrize("counts", [{"always_family": 0, "always": 1},
    {"always_family": 3, "always": 1, "always_comb": 0, "always_ff": 0, "always_latch": 0}])
def test_conflicting_typed_counts_refused_before_native_launch(tmp_path, monkeypatch, counts):
    monkeypatch.setattr(rc, "_structural_image", lambda *a: pytest.fail("native launch"))
    assert run(tmp_path, BASE, counts)["verdict"] == "REFUSED"


@pytest.mark.parametrize("native_rc", [0, 127])
def test_missing_or_failed_native_output_never_counts_as_empty(tmp_path, monkeypatch, native_rc):
    monkeypatch.setattr(rc, "_structural_image", lambda *a: ("selected-image", None))
    monkeypatch.setattr(launch, "_image_tool_argv", lambda argv, **kw: argv)
    monkeypatch.setattr(rc._pr, "run", lambda argv, **kw: subprocess.CompletedProcess(
        argv, native_rc, stdout="", stderr="slang missing" if native_rc else ""))
    assert run(tmp_path, BASE)["verdict"] == "NOT_MEASURED"


def test_two_source_shapes_pass_same_neutral_functional_challenge(tmp_path, native):
    for idx, candidate in enumerate((BASE, CORRECT)):
        path = tmp_path / f"design{idx}.sv"
        path.write_text(candidate + '''
module check;
reg a,b; wire y;
sample uut(a,b,y);
integer i;
initial begin
 for(i=0;i<4;i=i+1) begin
  {a,b}=i; #1; if(y!==(a^b)) $fatal;
 end
 $display("CHECK_PASS"); $finish;
end
endmodule
''')
        cpu = os.environ.get("VIBEIC_STRUCTURAL_TEST_CPUSET")
        argv = ["docker", "run", "--rm", "--network", "none", "--cpus", "2",
                "--memory=2g", "--memory-swap=2g"]
        if cpu:
            argv += ["--cpuset-cpus", cpu]
        result = subprocess.run(argv + ["-v", f"{path}:/input/design.sv:ro",
            "--entrypoint", "/bin/sh", native, "-c",
            "iverilog -g2012 -s check -o /tmp/run /input/design.sv && vvp /tmp/run"],
            capture_output=True, text=True, timeout=30)
        assert result.returncode == 0 and "CHECK_PASS" in result.stdout, result.stderr


def test_existing_authorizer_admits_native_process_fail_with_independent_function_pass(
        tmp_path, native, monkeypatch):
    import json
    import test_prompt_structural_repair_contract as harness
    import test_issue3655_structural_repair_contract as shared
    container = os.environ.get("VIBEIC_STRUCTURAL_TEST_CONTAINER")
    if not container:
        pytest.skip("select actual configured container for full review control")
    info = json.loads(subprocess.run(["docker", "inspect", container],
        capture_output=True, text=True, check=True).stdout)[0]
    image_id = subprocess.run(["docker", "image", "inspect", native, "--format", "{{.Id}}"],
        capture_output=True, text=True, check=True).stdout.strip()
    assert info["Image"] == image_id
    phrase = "The implementation shall use exactly two always procedures."
    prompt = "Module name: neutral_select\nOutput y selects a when s is zero and b when s is one. " + phrase
    monkeypatch.setattr(harness, "PROMPT", prompt)
    monkeypatch.setattr(shared, "PROMPT", prompt)
    monkeypatch.setattr(shared, "IMAGE", native)
    monkeypatch.setattr(shared, "IMAGE_ID", image_id)
    monkeypatch.setattr(dispatch, "_task_rtl_input", lambda task: "original")
    task, review = harness.task_and_review(tmp_path, {
        "backend": "native", "selection": "explicit-neutral-test-runtime",
        "container": container, "container_id": info["Id"], "image_id": image_id,
        "image_digest": native.split("@", 1)[1],
    }, candidate=shared.RIGHT)
    structural = declaration(shared.RIGHT)
    structural.update(top="neutral_select", candidate_path="neutral_select.sv")
    structural["requirement_source"].update(sha256=rc.sha256_text(prompt),
        quote=phrase, quote_sha256=rc.sha256_text(phrase))
    review["structural_verification"] = structural
    review["semantic_review"].update(
        findings=[{"issue": "The declared two source procedural blocks are absent."}],
        rationale="The source explicitly requires two HDL always procedures; the candidate has only a continuous assignment.",
        prompt_evidence=[{"excerpt": phrase, "supports": "The top source procedure count is exactly two."}])
    Path(task["review_path"]).write_text(json.dumps(review))
    verdict = dispatch._validate_ai_review(task)
    assert verdict["challenge_result"]["status"] == "PASS", verdict
    assert verdict["structural_result"]["verdict"] == "FAIL", verdict
    assert verdict["status"] == "REPAIR_REQUIRED", verdict
    assert verdict["verified_structural_contract"] == structural


@pytest.mark.parametrize("correct_shape", [True, False])
def test_semantic_pass_native_source_count_controls(tmp_path, native, monkeypatch,
                                                    correct_shape):
    import json
    import test_prompt_structural_repair_contract as harness
    import test_issue3655_structural_repair_contract as shared
    container = os.environ.get("VIBEIC_STRUCTURAL_TEST_CONTAINER")
    if not container:
        pytest.skip("select actual configured container for full review control")
    info = json.loads(subprocess.run(["docker", "inspect", container],
        capture_output=True, text=True, check=True).stdout)[0]
    image_id = subprocess.run(["docker", "image", "inspect", native, "--format", "{{.Id}}"],
        capture_output=True, text=True, check=True).stdout.strip()
    assert info["Image"] == image_id
    phrase = "The implementation shall use exactly two always procedures."
    prompt = "Module name: neutral_select\nOutput y selects a when s is zero and b when s is one. " + phrase
    candidate = ("module neutral_select(input wire a,b,s, output reg y);\n"
                 "reg temp;\nalways @* temp=s ? b : a;\nalways @* y=temp;\nendmodule\n"
                 if correct_shape else shared.RIGHT)
    monkeypatch.setattr(harness, "PROMPT", prompt)
    monkeypatch.setattr(shared, "PROMPT", prompt)
    monkeypatch.setattr(shared, "IMAGE", native)
    monkeypatch.setattr(shared, "IMAGE_ID", image_id)
    monkeypatch.setattr(dispatch, "_task_rtl_input", lambda task: "original")
    task, review = harness.task_and_review(tmp_path, {
        "backend": "native", "selection": "explicit-neutral-test-runtime",
        "container": container, "container_id": info["Id"], "image_id": image_id,
        "image_digest": native.split("@", 1)[1],
    }, candidate=candidate)
    structural = declaration(candidate)
    structural.update(top="neutral_select", candidate_path="neutral_select.sv")
    structural["requirement_source"].update(sha256=rc.sha256_text(prompt),
        quote=phrase, quote_sha256=rc.sha256_text(phrase))
    review["structural_verification"] = structural
    review["semantic_review"].update(verdict="PASS", findings=[],
        rationale="The review claims source procedure shape and scalar function agree.",
        prompt_evidence=[{"excerpt": phrase, "supports": "The top source procedure count is exactly two."}])
    Path(task["review_path"]).write_text(json.dumps(review))
    verdict = dispatch._validate_ai_review(task)
    assert verdict["challenge_result"]["status"] == "PASS", verdict
    assert verdict["structural_result"]["verdict"] == ("PASS" if correct_shape else "FAIL"), verdict
    assert verdict["structural_result"]["observation"]["source_process_counts"]["always_family"] == (2 if correct_shape else 0)
    assert verdict["structural_result"]["execution"]["source_cst_json_sha256"]
    assert verdict["status"] == ("ACCEPTED" if correct_shape else "REJECTED"), verdict


def test_wrong_auxiliary_top_cannot_be_selected_by_reviewer(tmp_path, monkeypatch):
    source = CORRECT + """module auxiliary(input a, output reg y);
always @* y=a;
endmodule
"""
    monkeypatch.setattr(rc, "_structural_image", lambda *a: pytest.fail("native launch"))
    result = run(tmp_path, source, edit=lambda d: d.update(top="auxiliary"))
    assert result["verdict"] == "NOT_MEASURED"
    assert result["findings"][0]["code"] == "STRUCTURAL_SCOPE_AMBIGUOUS"


@pytest.mark.parametrize("ambiguous", [
    "Design a combinational function. " + QUOTE,
    "Module name: sample\nModule name: auxiliary\n" + QUOTE,
])
def test_missing_or_conflicting_source_top_cannot_authorize_process_proof(tmp_path, monkeypatch, ambiguous):
    monkeypatch.setattr(rc, "_structural_image", lambda *a: pytest.fail("native launch"))
    candidate = tmp_path / "sample.sv"
    candidate.write_text(CORRECT)
    declared = declaration(CORRECT)
    declared["requirement_source"]["sha256"] = rc.sha256_text(ambiguous)
    result = rc.run_structural_contract(candidate, declared, original_source=None,
        requirement_sources={"input/phase1_prompt.md": ambiguous})
    assert result["verdict"] == "NOT_MEASURED"
