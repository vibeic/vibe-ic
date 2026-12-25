"""Pure checks over neutral native CST projections; no native compiler executed.

Fixtures are direct compact projections of actual neutral Slang trees; the
reference tree is renamed only to exercise the parser-independent comparator.
Native tests must additionally parse the synthetic reference and real RTL.
"""
import copy
import json
from pathlib import Path

import pytest
import rtl_repair_contract as rc

DATA = json.loads((Path(__file__).parent / "fixtures" / "neutral_assignment_cst.json").read_text())
FRAGMENTS = ["word <= (a ^ b)", "word[0] <= override_bit"]
QUOTE = "The exact mandatory ordered source assignments are: " + FRAGMENTS[0] + "; followed by: " + FRAGMENTS[1] + ";"
PROMPT = "Module name: mask_capture\n" + QUOTE

def doc(name):return copy.deepcopy(DATA[name])
def expectation(fragments=FRAGMENTS):
    return {"exact_ordered_assignment_quotes":[{"quote":s,"quote_sha256":rc.sha256_text(s)} for s in fragments]}

def roots_and_expected():
    reference = doc("exact_form")
    reference["syntaxTrees"][0]["root"]["members"][0]["header"]["name"]["text"] = rc._ASSIGNMENT_REFERENCE_TOP
    reference["syntaxTrees"][0]["root"]["members"][0]["header"].pop("ports",None)
    expected = rc._direct_source_assignments(reference, rc._ASSIGNMENT_REFERENCE_TOP, reference=True)
    roots = {rc._assignment_lhs_root(x["left"]) for x in expected["assignments"]}
    return roots, expected["assignments"]

def test_native_projected_exact_assignments():
    roots, expected = roots_and_expected()
    result = rc._direct_source_assignments(doc("exact_form"), "mask_capture", roots=roots)
    assert result["assignments"] == expected

@pytest.mark.parametrize("name", ["equivalent_other_form","decoy_comment","wrong_select"])
def test_native_projected_nonmatching_forms(name):
    roots, expected = roots_and_expected()
    assert rc._direct_source_assignments(doc(name), "mask_capture", roots=roots)["assignments"] != expected

def test_unreachable_decoy_not_an_observation():
    roots, _ = roots_and_expected()
    with pytest.raises(ValueError, match="nested, conditional"):
        rc._direct_source_assignments(doc("decoy_unreachable"), "mask_capture", roots=roots)

def test_other_module_decoy_cannot_supply_top_assignments():
    roots, expected = roots_and_expected()
    wrong = doc("equivalent_other_form")
    other = doc("exact_form")["syntaxTrees"][0]["root"]["members"][0]
    other["header"]["name"]["text"] = "unrelated"
    wrong["syntaxTrees"][0]["root"]["members"].append(other)
    with pytest.raises(ValueError,match="one direct module"):
        rc._direct_source_assignments(wrong, "mask_capture", roots=roots)

def test_second_procedure_override_refused():
    roots, _ = roots_and_expected()
    d = doc("exact_form");members = d["syntaxTrees"][0]["root"]["members"][0]["members"]
    members.append(copy.deepcopy(members[0]))
    with pytest.raises(ValueError,match="one direct top-level procedure"):
        rc._direct_source_assignments(d, "mask_capture", roots=roots)

def test_reference_fragments_are_derived_only_from_exact_bound_quote():
    wrapper = rc._assignment_reference_source(expectation(), PROMPT, QUOTE)
    assert FRAGMENTS[0]+";" in wrapper and FRAGMENTS[1]+";" in wrapper
    assert wrapper.index(FRAGMENTS[0]) < wrapper.index(FRAGMENTS[1])
    with pytest.raises(ValueError):
        rc._assignment_reference_source(expectation(list(reversed(FRAGMENTS))), PROMPT, QUOTE)
    with pytest.raises(ValueError):
        rc._assignment_reference_source(expectation(), PROMPT + FRAGMENTS[0], QUOTE)
    with pytest.raises(ValueError):
        rc._assignment_reference_source(expectation(["word <= a; word <= b"]), PROMPT, QUOTE)

def test_exact_process_count_path_still_observes_native_process():
    assert rc._native_source_process_counts(doc("exact_form"), "mask_capture")["always_family"] == 1


# Native integration is deliberately opt-in and uses the existing selected
# immutable image / reviewed resource transport, not an invented fixture parser.
@pytest.fixture
def native_runtime(monkeypatch):
    import os
    import librelane_contract as launch
    image = os.environ.get("VIBEIC_STRUCTURAL_TEST_IMAGE")
    if not image or "@sha256:" not in image:
        pytest.skip("select immutable native image for source assignment proof")
    monkeypatch.delenv("VIBEIC_EDA_CONTAINER", raising=False)
    monkeypatch.setenv("VIBEIC_EDA_IMAGE", image)
    cpuset = os.environ.get("VIBEIC_STRUCTURAL_TEST_CPUSET")
    if cpuset:
        normal = launch._image_tool_argv
        def bounded(argv, **kw):
            args = normal(argv, **kw)
            memory = next((a.split("=",1)[1] for a in args if a.startswith("--memory=")), "4g")
            return args[:2]+["--cpuset-cpus",cpuset,f"--memory-swap={memory}"]+args[2:]
        monkeypatch.setattr(launch,"_image_tool_argv",bounded)
    return image

BASE = """module mask_capture(input logic clk, input logic [3:0] a,b, input logic override_bit, output logic [3:0] word);
BODY
endmodule
"""
BODIES = {
    "exact": "always @(posedge clk) begin word <= (a ^ b); word[0] <= override_bit; end",
    "equivalent": "always @(posedge clk) word <= {a[3:1]^b[3:1], override_bit};",
    "comment": "// word <= (a ^ b); word[0] <= override_bit;\nalways @(posedge clk) word <= {a[3:1]^b[3:1], override_bit};",
    "nested": "always @(posedge clk) begin if (1'b0) begin word <= (a ^ b); word[0] <= override_bit; end word <= {a[3:1]^b[3:1], override_bit}; end",
    "wrong_select": "always @(posedge clk) begin word <= (a ^ b); word[1] <= override_bit; end",
    "initial": "initial word=4'b0; always @(posedge clk) begin word <= (a ^ b); word[0] <= override_bit; end",
    "override": "always @(posedge clk) begin word <= (a ^ b); word[0] <= override_bit; word[2] <= override_bit; end",
}

@pytest.mark.parametrize(("case","verdict"),[
    ("exact","PASS"),("equivalent","FAIL"),("comment","FAIL"),("nested","NOT_MEASURED"),
    ("wrong_select","FAIL"),("initial","PASS"),("override","FAIL"),
])
def test_native_source_assignment_scope(tmp_path,native_runtime,case,verdict):
    text=BASE.replace("BODY",BODIES[case]);candidate=tmp_path/"sample.sv";candidate.write_text(text)
    declaration={
        "schema":rc.SCHEMA_PROMPT_STRUCTURAL,"candidate_path":"sample.sv","top":"mask_capture",
        "abstraction":rc.SOURCE_PROCESS_ABSTRACTION,"scope":"top_module_source_processes",
        "candidate_sha256":rc.sha256_text(text),
        "requirement_source":{"path":"input/phase1_prompt.md","sha256":rc.sha256_text(PROMPT),
                              "quote":QUOTE,"quote_sha256":rc.sha256_text(QUOTE)},
        "expectations":expectation(),
    }
    result=rc.run_structural_contract(candidate,declaration,original_source=None,
        requirement_sources={"input/phase1_prompt.md":PROMPT})
    assert result["verdict"]==verdict,result


def relevant_body(d):
    return d["syntaxTrees"][0]["root"]["members"][0]["members"][0]["statement"]["statement"]["items"]


@pytest.mark.parametrize("kind", ["HierarchyInstantiation","ContinuousAssign","BindDirective",
                                  "NetAlias","UnknownModuleItem","ForceStatement"])
def test_other_driver_or_unknown_member_is_not_ignored(kind):
    roots,_=roots_and_expected()
    d=doc("exact_form")
    d["syntaxTrees"][0]["root"]["members"][0]["members"].append({"kind":kind})
    with pytest.raises(ValueError,match="authority"):
        rc._direct_source_assignments(d,"mask_capture",roots=roots)


def test_compound_operator_and_unknown_rhs_hold():
    roots,_=roots_and_expected()
    d=doc("exact_form");relevant_body(d)[0]["expr"]["operatorToken"]["text"]="+="
    with pytest.raises(ValueError,match="compound"):
        rc._direct_source_assignments(d,"mask_capture",roots=roots)
    d=doc("exact_form");relevant_body(d)[0]["expr"]["right"]={"kind":"UnknownSideEffectExpression"}
    with pytest.raises(ValueError,match="side-effecting"):
        rc._direct_source_assignments(d,"mask_capture",roots=roots)


def test_ref_port_and_initializer_hold():
    roots,_=roots_and_expected()
    d=doc("exact_form");header=d["syntaxTrees"][0]["root"]["members"][0]["header"]
    header["ports"]["ports"][0]["header"]["direction"]={"kind":"RefKeyword","text":"ref"}
    with pytest.raises(ValueError,match="direction"):
        rc._direct_source_assignments(d,"mask_capture",roots=roots)
    d=doc("exact_form");header=d["syntaxTrees"][0]["root"]["members"][0]["header"]
    header["ports"]["ports"][0]["declarator"]["initializer"]={"kind":"EqualsValueClause"}
    with pytest.raises(ValueError,match="initializer"):
        rc._direct_source_assignments(d,"mask_capture",roots=roots)


def test_unrelated_pure_nba_only_before_after_contiguous_sequence():
    roots,expected=roots_and_expected()
    d=doc("exact_form");items=relevant_body(d)
    extra=copy.deepcopy(items[0]);extra["expr"]["left"]["identifier"]["text"]="other"
    items.append(extra)
    assert rc._direct_source_assignments(d,"mask_capture",roots=roots)["assignments"]==expected
    d=doc("exact_form");items=relevant_body(d);items.insert(1,extra)
    with pytest.raises(ValueError,match="not contiguous"):
        rc._direct_source_assignments(d,"mask_capture",roots=roots)


def test_partial_and_overlapping_source_quote_refused():
    full="Required: word <= a ^ b. Then: word[0] <= override_bit."
    with pytest.raises(ValueError,match="partial"):
        rc._assignment_reference_source(expectation(["word <= a","word[0] <= override_bit"]),full,full)
    with pytest.raises(ValueError):
        rc._assignment_reference_source(expectation(["word <= a ^ b","a ^ b"]),full,full)
    with pytest.raises(ValueError):
        rc._assignment_reference_source(expectation(["word <= a ^ b","word[0] <= override_bit"]),full, "word <= a ^ b. Then: word[0] <= override_bit. word <= a ^ b")


def test_native_macro_directive_not_admitted():
    roots,_=roots_and_expected()
    d=doc("exact_form");root=d["syntaxTrees"][0]["root"]
    root["trivia"]=[{"kind":"Directive","syntax":{"kind":"DefineDirective"}}]
    with pytest.raises(ValueError,match="directive"):
        rc._direct_source_assignments(d,"mask_capture",roots=roots)


def test_exact_public_hdl_event_control_only_when_bound():
    event="@(posedge clk)"
    prompt="Mandatory event control: "+event+"; "+PROMPT
    quote="Mandatory event control: "+event+"; "+QUOTE
    e=expectation();e["exact_event_control_quote"]={"quote":event,"quote_sha256":rc.sha256_text(event)}
    wrapper=rc._assignment_reference_source(e,prompt,quote)
    assert "always "+event+" begin" in wrapper
    with pytest.raises(ValueError):
        rc._assignment_reference_source(e,PROMPT,QUOTE)
    assert "__vibeic_parse_clock" in rc._assignment_reference_source(expectation(),PROMPT,QUOTE)


def test_native_shift_operator_and_explicit_timing(tmp_path,native_runtime):
    first="word <= (word >> 1)"
    second="word[0] <= override_bit"
    event="@(posedge clk)"
    quote=f"Mandatory event control: {event}; The exact ordered source assignments are: {first}; followed by: {second};"
    prompt="Module name: mask_capture\n"+quote
    text=BASE.replace("BODY","always "+event+" begin "+first+"; "+second+"; end")
    candidate=tmp_path/"sample.sv";candidate.write_text(text)
    e=expectation([first,second]);e["exact_event_control_quote"]={"quote":event,"quote_sha256":rc.sha256_text(event)}
    declaration={"schema":rc.SCHEMA_PROMPT_STRUCTURAL,"candidate_path":"sample.sv","top":"mask_capture",
                 "abstraction":rc.SOURCE_PROCESS_ABSTRACTION,"scope":"top_module_source_processes",
                 "candidate_sha256":rc.sha256_text(text),"requirement_source":{"path":"input/phase1_prompt.md",
                 "sha256":rc.sha256_text(prompt),"quote":quote,"quote_sha256":rc.sha256_text(quote)},"expectations":e}
    result=rc.run_structural_contract(candidate,declaration,original_source=None,
        requirement_sources={"input/phase1_prompt.md":prompt})
    assert result["verdict"]=="PASS",result
    wrong=text.replace("posedge clk","negedge clk");candidate.write_text(wrong);declaration["candidate_sha256"]=rc.sha256_text(wrong)
    result=rc.run_structural_contract(candidate,declaration,original_source=None,
        requirement_sources={"input/phase1_prompt.md":prompt})
    assert result["verdict"]=="FAIL",result


def test_partial_hierarchical_and_period_fragments_refused():
    for prompt in ("Required: word <= a . member;", "Required: word <= a. Then update."):
        with pytest.raises(ValueError, match="partial"):
            rc._assignment_reference_source(expectation(["word <= a"]),prompt,prompt)
    prompt='Required exact HDL: `word <= a`.'
    assert "word <= a;" in rc._assignment_reference_source(expectation(["word <= a"]),prompt,prompt)


@pytest.mark.parametrize("where",["module","always"])
def test_outer_attributes_are_not_ignored(where):
    roots,_=roots_and_expected()
    d=doc("exact_form");module=d["syntaxTrees"][0]["root"]["members"][0]
    node=module if where=="module" else module["members"][0]
    node["attributes"]=[{"kind":"AttributeInstance"}]
    with pytest.raises(ValueError,match="attributes"):
        rc._direct_source_assignments(d,"mask_capture",roots=roots)


@pytest.mark.parametrize("ending", [".\nThe next source statement follows.", ".\n\nGive me the complete code."])
def test_prose_period_boundary_only_after_complete_statement(ending):
    prompt="Required direct HDL statement: word <= (a ^ b)" + ending
    wrapper=rc._assignment_reference_source(expectation(["word <= (a ^ b)"]),prompt,prompt)
    assert "word <= (a ^ b);" in wrapper


@pytest.mark.parametrize("prompt,fragment", [
    ("Required: word <= a . member;", "word <= a"),
    ("Required: word <= a.\nmember;", "word <= a"),
    ("Required: word <= a.\nmember inside {1};", "word <= a"),
    ("Required: word <= a.\nmember matches pattern;", "word <= a"),
    ("Required: word <= a. Next statement.", "word <= a"),
    ("Required: word <= 1.0;", "word <= 1"),
    ("Required: word <= 1.\nThe next statement follows.", "word <= 1"),
    ("Required: word <= 8'hA.\nThe next statement follows.", "word <= 8'hA"),
    ("Required: word <= a..", "word <= a"),
    ("Required: word <= a.", "word <= a"),
    ("Required: word <= (a ^ b).\n", "word <= (a ^ b)"),
    ("Required: word <= a.\nmember + value;", "word <= a"),
    ("Required: word <= a.\nmember.other;","word <= a"),
])
def test_period_cannot_hide_a_continued_expression(prompt,fragment):
    with pytest.raises(ValueError,match="partial"):
        rc._assignment_reference_source(expectation([fragment]),prompt,prompt)


def test_native_prose_period_two_ordered_fragments(tmp_path,native_runtime):
    first,second=FRAGMENTS
    quote=f"Required register update: {first}.\nThe final selected bit assignment is: {second}.\n\nReturn the complete module."
    prompt="Module name: mask_capture\n"+quote
    text=BASE.replace("BODY",f"always @(posedge clk) begin {first}; {second}; end")
    candidate=tmp_path/"sample.sv";candidate.write_text(text)
    declaration={"schema":rc.SCHEMA_PROMPT_STRUCTURAL,"candidate_path":"sample.sv","top":"mask_capture",
                 "abstraction":rc.SOURCE_PROCESS_ABSTRACTION,"scope":"top_module_source_processes",
                 "candidate_sha256":rc.sha256_text(text),"requirement_source":{"path":"input/phase1_prompt.md",
                 "sha256":rc.sha256_text(prompt),"quote":quote,"quote_sha256":rc.sha256_text(quote)},
                 "expectations":expectation()}
    result=rc.run_structural_contract(candidate,declaration,original_source=None,
        requirement_sources={"input/phase1_prompt.md":prompt})
    assert result["verdict"]=="PASS", result
