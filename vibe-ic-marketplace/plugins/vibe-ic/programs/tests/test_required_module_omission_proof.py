"""An explicitly required public module omitted vs a test-invented name.
Native compile controls use neutral designs and the unchanged functional challenge.
"""
import json
from pathlib import Path
import pytest
import benchmark_dispatch as bd
from test_issue2210_required_interface_omission import _candidate, _NEEDS_SIMULATOR

PROMPT = "Modify the existing cell to a module named `fresh_link` with input a and output y.\n"
EXCERPT = PROMPT.strip()
OLD = "module old_link(input a, output y); assign y=a; endmodule\n"
NEW = OLD.replace("old_link", "fresh_link")

def challenge(module="fresh_link"):
    return f'''module vibeic_ai_challenge_tb;
reg a=0; wire y; {module} dut(.a(a),.y(y));
initial begin
#1; if (y !== 0) begin $display("VIBEIC_AI_CHALLENGE=FAIL"); $fatal(1); end
a=1; #1; if (y !== 1) begin $display("VIBEIC_AI_CHALLENGE=FAIL"); $fatal(1); end
$display("VIBEIC_AI_CHALLENGE=PASS"); $finish;
end
endmodule
'''

def fixture(tmp_path, *, rtl=OLD, prompt=PROMPT, excerpt=EXCERPT, source=None, **changes):
    c = _candidate(tmp_path, "neutral_module", rtl)
    source = challenge() if source is None else source
    p = tmp_path / "prompt.md"; p.write_text(prompt)
    tb = tmp_path / "challenge.sv"; tb.write_text(source)
    task={**c,"prompt_path":str(p),"prompt_sha256":bd._sha256_text(prompt),"public_original_input":None}
    proof={"schema":bd._INTERFACE_PROOF_SCHEMA,"kind":"module_omission","module":"fresh_link",
           "excerpt":excerpt,"supports":"The public input explicitly requires the renamed module.",
           "prompt_path":str(p),"prompt_sha256":task["prompt_sha256"],
           "candidate_rtl_sha256":c["rtl_sha256"],"challenge_sha256":bd._sha256_text(source)}
    proof.update(changes)
    bound={"path":str(tb),"sha256":bd._sha256_text(source),"prompt_sha256":task["prompt_sha256"],"interface_proof":proof}
    return c,task,source,bound

def test_freeze_positive(tmp_path):
    c,t,s,b=fixture(tmp_path)
    frozen,reasons=bd._interface_proof_from_review(b["interface_proof"],t,PROMPT,s)
    assert reasons==[] and frozen["kind"]=="module_omission"

@pytest.mark.parametrize("kwargs",[
    {"module":"invented"},
    {"module":"Fresh_Link", "source":challenge("Fresh_Link")},
    {"prompt":"Do not "+EXCERPT, "excerpt":EXCERPT},
    {"prompt":"Example: "+EXCERPT, "excerpt":EXCERPT},
    {"prompt":"Implement a module named fresh_link if requested.", "excerpt":"Implement a module named fresh_link if requested."},
    {"prompt":"Do not complete the fresh_link SystemVerilog module.", "excerpt":"Do not complete the fresh_link SystemVerilog module."},
    {"prompt":"Complete the fresh_link SystemVerilog module documentation.", "excerpt":"Complete the fresh_link SystemVerilog module documentation."},
    {"prompt":"Complete module fresh_link testbench.", "excerpt":"Complete module fresh_link testbench."},
    {"prompt":"Complete the optional fresh_link SystemVerilog module.", "excerpt":"Complete the optional fresh_link SystemVerilog module."},
    {"prompt":"Complete the fresh_link SystemVerilog module if needed.", "excerpt":"Complete the fresh_link SystemVerilog module if needed."},
    {"excerpt":"to a module named `fresh_link` with input a and output y."},
    {"rtl":NEW},
    {"source":challenge("other")},
    {"source":challenge()+"\nmodule fresh_link(input a, output y); assign y=a; endmodule"},
    {"candidate_rtl_sha256":"0"*64},
    {"prompt_sha256":"0"*64},
    {"challenge_sha256":"0"*64},
])
def test_freeze_refuses_invalid_binding(tmp_path,kwargs):
    c,t,s,b=fixture(tmp_path,**kwargs)
    frozen,reasons=bd._interface_proof_from_review(b["interface_proof"],t,Path(t["prompt_path"]).read_text(),s)
    assert frozen is None and reasons

@pytest.mark.parametrize("prompt",[
    "Implement module fresh_link with input a and output y.",
    "The enhanced RTL module `fresh_link` should retain the original signal behavior.",
    "Create a new module named fresh_link with the same interface.",
    "Complete the fresh_link SystemVerilog module retaining its public interface.",
    "Finish the partial Verilog module named fresh_link with input a and output y.",
    "Complete module fresh_link with input a and output y.",
])
def test_explicit_affirmative_forms(tmp_path,prompt):
    c,t,s,b=fixture(tmp_path,prompt=prompt,excerpt=prompt)
    assert bd._interface_proof_from_review(b["interface_proof"],t,prompt,s)[1]==[]

@_NEEDS_SIMULATOR
@pytest.mark.parametrize("prompt",[PROMPT.strip(), "Complete the fresh_link SystemVerilog module retaining its public interface."])
def test_native_omission_and_fixed_child(tmp_path,prompt):
    c,t,s,b=fixture(tmp_path/"parent",prompt=prompt,excerpt=prompt)
    result=bd._run_verification_challenge(c,b)
    assert result["status"]==bd._CHALLENGE_CANDIDATE_BROKEN,result
    assert "Unknown module type" in str(result["execution"])
    child=_candidate(tmp_path/"child","neutral_module",NEW)
    result=bd._run_verification_challenge(child,b)
    assert result["status"]=="PASS",result
    assert bd._sha256_text(Path(b["path"]).read_text())==b["sha256"]

@_NEEDS_SIMULATOR
@pytest.mark.parametrize("damage",["mixed","typo","stale","syntax","prompt"])
def test_native_negative_control(tmp_path,damage):
    kw={}
    if damage=="mixed": kw["source"]=challenge().replace("initial begin","unknown_cell wrong();\ninitial begin")
    if damage=="typo": kw["source"]=challenge("invented")
    if damage=="syntax": kw["source"]=challenge().replace("reg a=0;","reg a=0")
    if damage=="stale": kw["candidate_rtl_sha256"]="0"*64
    c,t,s,b=fixture(tmp_path,**kw)
    if damage=="prompt": Path(t["prompt_path"]).write_text("Changed prompt.")
    result=bd._run_verification_challenge(c,b)
    assert result["status"]=="INVALID",result


# The same ordinary semantic review already owns the source-required role.
# These neutral fixtures exercise that existing interface, not a new identity
# or source-role task. Actual independent role judgment is outside unit tests.
SEMANTIC_REQUIRED = [
    "Design a parameterized SystemVerilog module named `fresh_link` that forwards input a to output y.",
    "Create a new SystemVerilog module `fresh_link` that forwards input a to output y.",
]


def existing_review(tmp_path, clause, *, semantic_cites=True, test_cites=True,
                    verdict="FAIL", prompt=None):
    prompt = (clause + "\n") if prompt is None else prompt
    c, t, s, b = fixture(tmp_path, prompt=prompt, excerpt=clause)
    t["challenge_path"] = b["path"]
    evidence = {"excerpt": clause,
                "supports": "Original public source requires the named RTL delivery module."}
    review = {
        "semantic_review": {"verdict": verdict, "findings": ["Required top absent"],
                            "prompt_evidence": [evidence] if semantic_cites else []},
        "verification_test": {
            "schema": bd._CHALLENGE_SCHEMA, "path": b["path"], "sha256": b["sha256"],
            "top_module": "vibeic_ai_challenge_tb",
            "expected_behavior": "The input bit is forwarded to the output bit.",
            "rationale": ("Instantiate the named source-required RTL module and check actual "
                          "settled behavior on both input values against the original source."),
            "prompt_evidence": [evidence] if test_cites else [],
            "interface_proof": b["interface_proof"],
        },
    }
    return c, t, review, prompt


@pytest.mark.parametrize("clause", SEMANTIC_REQUIRED)
def test_existing_semantic_review_source_role_accepts_unlisted_affirmative_form(tmp_path, clause):
    c, t, review, prompt = existing_review(tmp_path, clause)
    # A legacy proof alone does not acquire a wider phrase grammar.
    assert bd._interface_proof_from_review(
        review["verification_test"]["interface_proof"], t, prompt,
        Path(t["challenge_path"]).read_text())[0] is None
    frozen, reasons = bd._challenge_from_review(t, review, prompt)
    assert frozen and reasons == []
    assert frozen["interface_proof"]["excerpt"] == clause


@pytest.mark.parametrize("kwargs", [
    {"semantic_cites": False},
    {"test_cites": False},
    {"verdict": "PASS"},
])
def test_unlisted_form_requires_matching_existing_semantic_and_challenge_citation(tmp_path, kwargs):
    _, t, review, prompt = existing_review(tmp_path, SEMANTIC_REQUIRED[0], **kwargs)
    frozen, reasons = bd._challenge_from_review(t, review, prompt)
    assert frozen is None and reasons


@pytest.mark.parametrize("clause", [
    "Do not create a new module named `fresh_link`.",
    "Implement a module named `fresh_link` if requested.",
    "Example: Design a parameterized SystemVerilog module named `fresh_link` that forwards input a to output y.",
    "Complete the fresh_link SystemVerilog module documentation.",
    "Complete module fresh_link testbench.",
    "Design a parameterized SystemVerilog module named `unfresh_link` that forwards input a to output y.",
])
def test_existing_negative_and_exact_identifier_guards_remain(tmp_path, clause):
    # Deliberately invalid synthetic claim: machine safeguards still refuse it.
    _, t, review, prompt = existing_review(tmp_path, clause)
    frozen, reasons = bd._challenge_from_review(t, review, prompt)
    assert frozen is None and reasons


def test_contextual_module_without_review_affirmation_not_admitted(tmp_path):
    # An external/helper mention is not source authority. An honest reviewer
    # does not claim the contextual module is a required delivery omission.
    clause = "The vendor library provides the module `fresh_link`."
    prompt = clause + " Develop old_link using its stated interface.\n"
    _, t, review, prompt = existing_review(
        tmp_path, clause, semantic_cites=False, prompt=prompt)
    frozen, reasons = bd._challenge_from_review(t, review, prompt)
    assert frozen is None and reasons


@_NEEDS_SIMULATOR
@pytest.mark.parametrize("clause", SEMANTIC_REQUIRED)
def test_existing_semantic_review_native_omission_and_same_challenge_child(tmp_path, clause):
    c, t, review, prompt = existing_review(tmp_path/"parent", clause)
    frozen, reasons = bd._challenge_from_review(t, review, prompt)
    assert frozen and reasons == []
    result = bd._run_verification_challenge(c, frozen)
    assert result["status"] == bd._CHALLENGE_CANDIDATE_BROKEN, result
    assert "Unknown module type" in str(result["execution"])
    child = _candidate(tmp_path/"child", "neutral_module", NEW)
    fixed = bd._run_verification_challenge(child, frozen)
    assert fixed["status"] == "PASS", fixed
    # Native revalidation does not infer authority after loss of source citation.
    frozen["prompt_evidence"] = []
    result = bd._run_verification_challenge(c, frozen)
    assert result["status"] == "INVALID", result
