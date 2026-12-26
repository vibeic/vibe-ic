"""Neutral examples for direction and concrete port width clarification."""
import pytest

from _specrtl_common import explicit_signal_conflicts
from design_one_shot_runner import step_rtl_gen
from spec_review_lint import explicit_conflict_review, validate_spec_clarification


@pytest.mark.parametrize("other,field", [
    ("- input parcels (12 bits)", "width"),
    ("- output parcels (7 bits)", "direction"),
    ("- **Input**: `parcels` (13 bits)", "width"),
])
@pytest.mark.parametrize("reverse", [False, True])
def test_port_disagreement_routes_before_emission(tmp_path, other, field, reverse):
    lines = ["- input parcels (7 bits)", "- output grant (1 bit)", other]
    if reverse:
        lines.reverse()
    text = "Module named sorter.\nInterface:\n" + "\n".join(lines) + "\n"
    row, = explicit_signal_conflicts(text)
    assert row["signal"] == "parcels" and row["field"] == field
    assert {r["excerpt"] for r in row["readings"]} == {lines[0], lines[2]}
    path = tmp_path / "phase1/input_prompt/request.txt"
    path.parent.mkdir(parents=True)
    path.write_text(text)
    result = step_rtl_gen(tmp_path, "digital")
    review = result.extras["spec_clarification"]
    checked = validate_spec_clarification(review, {str(path.relative_to(tmp_path)): text})
    assert checked["status"] == "SPEC_CLARIFICATION_REQUIRED"
    assert not result.output_files
    assert not list(tmp_path.rglob("*.v")) and not list(tmp_path.rglob("*.sv"))


@pytest.mark.parametrize("extra", [
    "- input parcels (07 bits)", "- input parcels",
    "- input PARCELS (9 bits)", "- input: parcels (`PACK` bits)",
    "- output parcels (12 bits) only in diagnostic mode.",
    "### Another block\n- output parcels (9 bits)",
    "Module named collector.\n- output parcels (9 bits)",
    "> - output parcels (3 bits)", "\n- input parcels (12 bits)",
])
def test_unproven_port_conflict_not_inferred(extra):
    assert not explicit_signal_conflicts("- input parcels (7 bits)\n" + extra)


@pytest.mark.parametrize("intro", ["For example:", "# Alternatives", "If bypass is selected:"])
def test_port_label_cannot_revive_non_governing_context(intro):
    assert not explicit_signal_conflicts(
        intro + "\nInterface:\n- input parcels (7 bits)\n- output parcels (9 bits)")


def test_all_disagreeing_widths_survive_in_two_reading_questions():
    sources = {"request": "- input bin (7 bits)\n- input bin (9 bits)\n- input bin (5 bits)"}
    review = explicit_conflict_review(sources)
    checked = validate_spec_clarification(review, sources)
    assert checked["status"] == "SPEC_CLARIFICATION_REQUIRED"
    assert len(checked["requests"]) == 2
    assert {r["excerpt"] for q in checked["requests"] for r in q["readings"]} == set(
        sources["request"].splitlines())


@pytest.mark.parametrize("first,second", [
    ("- input data (8 bits)", "- output data (8 bits)"),
    ("- data (8 bits)", "- output data (8 bits)"),
    ("- input data (8 bits)", "- data (8 bits)"),
    ("- data (8 bits)", "- data (8 bits)"),
])
def test_same_named_module_conventional_port_groups_disagree(first,second):
    src="# Module bridge\n## Input Ports\n"+first+"\n\n## Output Ports\n"+second+"\n"
    row,=explicit_signal_conflicts(src)
    assert row["module"]=="bridge" and row["signal"]=="data" and row["field"]=="direction"
    assert {a["value"] for a in row["readings"]}=={"input","output"}
    assert validate_spec_clarification(explicit_conflict_review({"doc":src}),{"doc":src})["status"]=="SPEC_CLARIFICATION_REQUIRED"


@pytest.mark.parametrize("src", [
    "# Module alpha\n## Input Ports\n- data (8 bits)\n# Module beta\n## Output Ports\n- data (8 bits)",
    "# Module bridge\n## Serial interface\n### Input Ports\n- data (8 bits)\n## Parallel interface\n### Output Ports\n- data (8 bits)",
    "# Example\n## Module bridge\n### Input Ports\n- data (8 bits)\n### Output Ports\n- data (8 bits)",
    "# Module bridge\n## Input Ports\n- data (8 bits)\nDuring diagnostic mode.\n## Output Ports\n- data (8 bits)",
    "## Input Ports\n- data (8 bits)\n## Output Ports\n- data (8 bits)",
])
def test_port_group_scope_does_not_merge_unrelated_or_non_governing_sources(src):
    assert not explicit_signal_conflicts(src)


def test_named_plain_module_port_groups_route_before_authoring(tmp_path):
    src="Module named bridge.\nInput Ports:\n- data (8 bits)\n\nOutput Ports:\n- data (8 bits)\n"
    source=tmp_path/"phase1/input_prompt/request.txt"
    source.parent.mkdir(parents=True)
    source.write_text(src)
    result=step_rtl_gen(tmp_path,"digital")
    review=result.extras["spec_clarification"]
    assert validate_spec_clarification(review,{str(source.relative_to(tmp_path)):src})["status"]=="SPEC_CLARIFICATION_REQUIRED"
    assert result.status=="PASS_WITH_WAIVERS" and not result.output_files


def test_port_group_clarification_never_combines_documents():
    sources={"a":"# Module bridge\n## Input Ports\n- data (8 bits)",
             "b":"# Module bridge\n## Output Ports\n- data (8 bits)"}
    assert explicit_conflict_review(sources) is None
