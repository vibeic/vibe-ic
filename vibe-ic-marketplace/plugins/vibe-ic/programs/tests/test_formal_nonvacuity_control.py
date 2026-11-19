"""A must-prove requirement is credited only when a design mutant falsifies its assertion."""
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import formal_nonvacuity as N  # noqa: E402
from formal_accounting import account  # noqa: E402
from l22_coverage_goal_emit import run as emit_l22  # noqa: E402
from test_formal_accounting import _project, _sby_task  # noqa: E402

BINDING = {"deck": "h.sby", "task": "prove", "name": "h.a_product"}


def _bound_project(tmp_path):
    project = _project(tmp_path, "Prove that out equals a times b for every legal input.")
    emit_l22(project)
    formal = project / "phase2/stage1/formal"
    formal.mkdir(parents=True)
    (formal / "formal_expert_review.json").write_text(json.dumps({"dispositions": [
        {"status": "AUTHORED", "property": "a_product", "source": "input/docs/plan.md", "line": 3,
         "native_assertion": BINDING}]}))
    task = _sby_task(tmp_path / "run/prove", "prove", 20, "smtbmc bitwuzla", [("a_product", "ASSERT", "PASS")])
    return project, task


def test_a_proven_requirement_needs_a_falsifying_design_mutant(tmp_path):
    project, task = _bound_project(tmp_path)
    key = tuple(BINDING.values())
    assert account(project, [task])["requirements"][0]["verdict"] == "PROVEN"
    falsified = account(project, [task], {key: {"falsified": True, "mutations": 3}})["requirements"][0]
    assert falsified["verdict"] == "PROVEN"
    assert falsified["mutation_control"]["h.a_product"]["falsified"] is True
    for controls in ({key: {"falsified": False, "mutations": 3}}, {}):
        row = account(project, [task], controls)["requirements"][0]
        assert (row["status"], row["verdict"]) == ("BOUNDED_OR_UNKNOWN", "NOT_MEASURED")
    assert account(project, [task], {})["must_prove_not_measured"] == ["L22:plan.md:3"]


def test_only_design_cells_are_mutated_and_only_the_bound_assertion_is_kept(tmp_path):
    selection = N.design_selection([tmp_path / "rtl/spm.v"])
    assert selection.startswith("a:src=spm.v:* a:src=*/spm.v:* %u a:src=*|spm.v:* %u")
    assert selection.endswith("t:$check %d t:$assert %d t:$assume %d t:$cover %d")
    assert N.design_selection([]) == ""
    config = "[options]\nmode prove\ndepth 40\ntimeout 900\n\n[engines]\nsmtbmc bitwuzla\n"
    deck = N.control_deck(tmp_path / "design.il", "h.svh:3.1-3.9",
                          ["mutate -mode inv -module \\h -cell c1 -port \\Y -portbit 0"] * 3, config)
    assert "mode bmc\ndepth 40\ntimeout 900\n" in deck
    assert "\nsmtbmc bitwuzla\n" in deck
    assert "-ctrl vibeic_mutsel 2 1\n" in deck and "-ctrl vibeic_mutsel 2 3\n" in deck
    assert "chformal -assert -remove a:src=h.svh:3.1-3.9 %n\nchformal -cover -remove\n" in deck
    # A prove task with an ABC engine gets the k-induction solver for its BMC.
    assert "\nsmtbmc yices\n" in N.control_deck(tmp_path / "d.il", "s", ["mutate x"],
                                                 "[options]\nmode prove\n[engines]\nabc pdr\n")


class _Commands:
    """Stands in for the adapter's runner: yosys lists, sby writes a native result."""

    def __init__(self, tmp_path, mutations, control_status):
        self.records, self.tmp, self.mutations, self.status = [], tmp_path, mutations, control_status

    def run(self, argv, cwd=None):
        self.records.append({"argv": argv, "exit_code": 0})
        if argv[0] == "yosys":
            listing = Path(argv[-1].split(" -o ")[1].split()[0])
            listing.write_text("".join(f"mutate -mode inv -cell c{i}\n" for i in range(self.mutations)))
        else:
            if self.status is not None:
                out = Path(argv[3])
                made = _sby_task(out, "bmc", 20, "smtbmc yices", [("a_product", "ASSERT", self.status)])
                assert made
        return subprocess.CompletedProcess(argv, 0, "", "")


def _run(tmp_path, project, task, mutations, status):
    (Path(task["output"]) / "model").mkdir(exist_ok=True)
    (Path(task["output"]) / "model/design.il").write_text("module \\h\nend\n")
    accounted = [{**task, "deck": "h.sby", "task_name": "prove"}]
    commands = _Commands(tmp_path, mutations, status)
    controls = N.run(commands, tmp_path / "controls", account(project, accounted), accounted,
                     [tmp_path / "rtl/h.v"])
    return controls[tuple(BINDING.values())], commands


def test_the_control_credits_only_a_native_fail_of_the_bound_assertion(tmp_path):
    project, task = _bound_project(tmp_path / "p")
    (tmp_path / "controls").mkdir()
    result, commands = _run(tmp_path, project, task, 4, "FAIL_BASECASE")
    assert result["falsified"] is True and result["mutations"] == 4 and result["native_status"] == "FAIL"
    assert result["records"] == [0, 1]
    deck = (tmp_path / "controls/nonvacuity_1/control.sby").read_text()
    assert "-ctrl vibeic_mutsel 3 4" in deck and "read_rtlil design.il" in deck


def test_an_assertion_no_mutant_falsifies_is_not_credited(tmp_path):
    for status, mutations in (("PASS", 4), (None, 4), ("FAIL_BASECASE", 0)):
        project, task = _bound_project(tmp_path / f"p{status}{mutations}")
        (tmp_path / "controls").mkdir(exist_ok=True)
        result, _ = _run(tmp_path / f"p{status}{mutations}", project, task, mutations, status)
        assert result["falsified"] is False, (status, mutations)
