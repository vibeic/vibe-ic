"""A must-prove requirement is credited only when a design mutant falsifies its assertion."""
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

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
    falsified = account(project, [task], {key: {"falsified": True, "mutations": 3,
                                                "antecedent": {"reached": True}}})["requirements"][0]
    assert falsified["verdict"] == "PROVEN"
    # Falsified, but its antecedent is never reached (or not measured): not credited.
    for antecedent in ({"reached": False}, None):
        row = account(project, [task], {key: {"falsified": True, "antecedent": antecedent}})["requirements"][0]
        assert (row["status"], row["verdict"]) == ("BOUNDED_OR_UNKNOWN", "NOT_MEASURED")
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


def _model(argv, model=None):
    """A yosys stand-in writes the model connectivity the script asks for."""
    match = re.search(r"write_json (\S+?);", argv[-1])
    if match:
        Path(match[1]).write_text(json.dumps(model or {"modules": {}}))


class _Commands:
    """Stands in for the adapter's runner: yosys lists, sby writes a native result."""

    def __init__(self, tmp_path, mutations, control_status):
        self.records, self.tmp, self.mutations, self.status = [], tmp_path, mutations, control_status

    def run(self, argv, cwd=None):
        self.records.append({"argv": argv, "exit_code": 0})
        if argv[0] == "yosys":
            _model(argv)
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


IL = """module \\h
  cell $dff $flatten\\dut.$procdff$194
    parameter \\WIDTH 1
    connect \\CLK \\clk
    connect \\D \\d
    connect \\Q \\q
  end
  cell $_DFF_P_ \\g
    connect \\C \\clk
  end
  cell $_AOI3_ $aoi
    connect \\C \\c
  end
  cell $dff $priv@12186  # $sva$3158
    connect \\CLK $pub@1055  # \\CLK \\clk_i
  end
  cell $sdff $pub@7  # \\top.r
    connect \\CLK $pub@1055  # \\CLK \\clk_i
  end
  connect \\y \\q
end
"""


def test_a_clock_pin_mutation_is_dropped_before_the_control(tmp_path):
    pins = N.clock_pins(IL)
    assert pins == {("$flatten\\dut.$procdff$194", "CLK"), ("g", "C"), ("$sva$3158", "CLK"), ("top.r", "CLK")}
    listed = ["mutate -mode const0 -module formal_spm -cell $flatten\\dut.$procdff$194 -port CLK -portbit 0",
              "mutate -mode inv -module formal_spm -cell $flatten\\dut.$procdff$194 -port D -portbit 0",
              "mutate -mode inv -module formal_spm -cell $aoi -port C -portbit 0"]
    assert N.drop_clock_mutations(listed, pins) == listed[1:]
    project, task = _bound_project(tmp_path / "p")
    (tmp_path / "controls").mkdir()
    (Path(task["output"]) / "model").mkdir(exist_ok=True)
    (Path(task["output"]) / "model/design.il").write_text(IL)

    class Listing(_Commands):
        def run(self, argv, cwd=None):
            if argv[0] == "yosys":
                self.records.append({"argv": argv, "exit_code": 0})
                _model(argv)
                Path(argv[-1].split(" -o ")[1].split()[0]).write_text("\n".join(listed) + "\n")
                return subprocess.CompletedProcess(argv, 0, "", "")
            return super().run(argv, cwd)

    accounted = [{**task, "deck": "h.sby", "task_name": "prove"}]
    controls = N.run(Listing(tmp_path, 0, "FAIL_BASECASE"), tmp_path / "controls",
                     account(project, accounted), accounted, [tmp_path / "rtl/h.v"])
    result = controls[tuple(BINDING.values())]
    assert result["mutations"] == 2 and result["falsified"] is True
    assert result["clock_pin_mutations_dropped"] == 1 and result["clock_pin_mutations"] == listed[:1]
    deck = (tmp_path / "controls/nonvacuity_1/control.sby").read_text()
    assert "-port CLK" not in deck and "-ctrl vibeic_mutsel 2 2" in deck


def test_a_control_whose_mutants_are_all_clock_pins_says_so_and_credits_nothing(tmp_path):
    project, task = _bound_project(tmp_path / "p")
    (tmp_path / "controls").mkdir()
    (Path(task["output"]) / "model").mkdir(exist_ok=True)
    (Path(task["output"]) / "model/design.il").write_text(IL)
    only = ["mutate -mode const0 -module h -cell $flatten\\dut.$procdff$194 -port CLK -portbit 0"]

    class Listing(_Commands):
        def run(self, argv, cwd=None):
            self.records.append({"argv": argv, "exit_code": 0})
            _model(argv)
            Path(argv[-1].split(" -o ")[1].split()[0]).write_text(only[0] + "\n")
            return subprocess.CompletedProcess(argv, 0, "", "")

    accounted = [{**task, "deck": "h.sby", "task_name": "prove"}]
    result = N.run(Listing(tmp_path, 0, None), tmp_path / "controls",
                   account(project, accounted), accounted, [tmp_path / "rtl/h.v"])[tuple(BINDING.values())]
    assert result["falsified"] is False and result["mutations"] == 0
    assert result["clock_pin_mutations_dropped"] == 1 and result["clock_pin_mutations"] == only
    assert "clock pin" in result["detail"]


def test_mutants_are_listed_from_the_assertion_cone_nearest_first(tmp_path):
    listings = [tmp_path / f"t{i}.txt" for i in range(len(N.CONE_TIERS) + 1)]
    script = N.listing_script(tmp_path / "design.il", "SEL", "h.sv:3.1-3.9", listings, tmp_path / "m.json")
    steps = script.split("; ")
    assert steps[:2] == [f"read_rtlil {tmp_path / 'design.il'}", f"write_json {tmp_path / 'm.json'}"]
    assert steps[2] == f"mutate -list 64 -seed 1 -o {listings[0]} SEL a:src=h.sv:3.1-3.9 %ci2 %i"
    assert steps[len(N.CONE_TIERS) + 1].endswith("SEL a:src=h.sv:3.1-3.9 %ci* %i")
    # The last listing is the whole design, as before the cone tiers.
    assert steps[-1] == f"mutate -list 64 -seed 1 -o {listings[-1]} SEL"
    listings[0].write_text("")                       # nearest cone: harness only
    listings[1].write_text("mutate a\nmutate b\n")
    listings[2].write_text("mutate b\nmutate c\n")   # b again: listed once
    listings[-1].write_text("mutate z\nmutate a\n")
    merged, cone = N.merge_listings(listings)
    assert merged == ["mutate a", "mutate b", "mutate c", "mutate z"] and cone == {"mutate a", "mutate b", "mutate c"}


def test_a_failed_tiered_listing_falls_back_to_the_whole_design_listing(tmp_path):
    project, task = _bound_project(tmp_path / "p")
    (tmp_path / "controls").mkdir()

    class Tiered(_Commands):
        def run(self, argv, cwd=None):
            if argv[0] == "yosys" and "%ci" in argv[-1]:
                self.records.append({"argv": argv, "exit_code": 1})
                return subprocess.CompletedProcess(argv, 1, "", "")
            return super().run(argv, cwd)

    (Path(task["output"]) / "model").mkdir(exist_ok=True)
    (Path(task["output"]) / "model/design.il").write_text("module \\h\nend\n")
    accounted = [{**task, "deck": "h.sby", "task_name": "prove"}]
    commands = Tiered(tmp_path, 3, "FAIL_BASECASE")
    result = N.run(commands, tmp_path / "controls", account(project, accounted), accounted,
                   [tmp_path / "rtl/h.v"])[tuple(BINDING.values())]
    assert [r["argv"][0] for r in commands.records] == ["yosys", "yosys", "sby"]
    assert "%ci" not in commands.records[1]["argv"][-1] and "mutations_design.txt" in commands.records[1]["argv"][-1]
    assert "whole design only" in result["detail"]
    assert result["mutations"] == 3 and result["mutations_in_assertion_cone"] == 0 and result["falsified"] is True


def test_cone_mutants_come_first_and_the_control_keeps_its_budget(tmp_path):
    project, task = _bound_project(tmp_path / "p")
    (tmp_path / "controls").mkdir()

    class Tiered(_Commands):
        def run(self, argv, cwd=None):
            if argv[0] == "yosys":
                self.records.append({"argv": argv, "exit_code": 0})
                _model(argv)
                paths = [Path(part.split()[0]) for part in argv[-1].split(" -o ")[1:]]
                paths[3].write_text("".join(f"mutate -mode inv -cell near{i}\n" for i in range(5)))
                paths[-1].write_text("".join(f"mutate -mode inv -cell far{i}\n" for i in range(100)))
                return subprocess.CompletedProcess(argv, 0, "", "")
            return super().run(argv, cwd)

    (Path(task["output"]) / "model").mkdir(exist_ok=True)
    (Path(task["output"]) / "model/design.il").write_text("module \\h\nend\n")
    accounted = [{**task, "deck": "h.sby", "task_name": "prove"}]
    result = N.run(Tiered(tmp_path, 0, "FAIL_BASECASE"), tmp_path / "controls",
                   account(project, accounted), accounted, [tmp_path / "rtl/h.v"])[tuple(BINDING.values())]
    assert result["mutations"] == N.MUTATIONS and result["mutations_in_assertion_cone"] == 5
    listed = (tmp_path / "controls/nonvacuity_1/mutations.txt").read_text().splitlines()
    assert listed[:6] == [f"mutate -mode inv -cell near{i}" for i in range(5)] + ["mutate -mode inv -cell far0"]
    deck = (tmp_path / "controls/nonvacuity_1/control.sby").read_text()
    assert "-cell near0 -ctrl vibeic_mutsel 7 1\n" in deck


def test_property_logic_is_never_a_mutant_wherever_it_is_written():
    """Cells whose outputs feed only formal cells (helper wires, an assertion's own expression,
    sampled copies) are property logic; a cell any design logic or an output reads is design logic."""
    def cell(kind, inputs, outputs):
        return {"type": kind, "port_directions": {**{p: "input" for p in inputs}, **{p: "output" for p in outputs}},
                "connections": {**inputs, **outputs}}
    model = {"modules": {"big": {
        "ports": {"out_o": {"direction": "output", "bits": [20]}},
        "cells": {
            "r5": cell("$dff", {"D": [1]}, {"Q": [5]}), "r6": cell("$dff", {"D": [2]}, {"Q": [6]}),
            "$design_xor": cell("$xor", {"A": [5], "B": [6]}, {"Y": [20]}),           # drives an output
            "$not5": cell("$not", {"A": [5]}, {"Y": [11]}), "$not6": cell("$not", {"A": [6]}, {"Y": [12]}),
            "$or": cell("$or", {"A": [11], "B": [12]}, {"Y": [13]}),
            "$rhs": cell("$not", {"A": [13]}, {"Y": [14]}),
            "$lhs": cell("$and", {"A": [5], "B": [6]}, {"Y": [15]}),
            "$eq": cell("$eq", {"A": [15], "B": [14]}, {"Y": [16]}),
            "$past": cell("$dff", {"D": [16]}, {"Q": [17]}),                          # a sampled copy
            "\\a_demorgan": cell("$check", {"A": [16], "EN": [17]}, {}),
            "$dangling": cell("$not", {"A": [5]}, {"Y": [30]}),                         # read by nothing
            # ~r5 shared by the optimiser: read by the design and by the property, written on the property's line
            "$shared": {**cell("$not", {"A": [5]}, {"Y": [40]}), "attributes": {"src": "big.v:1208.20-1208.25"}},
            "$use": cell("$xor", {"A": [40], "B": [6]}, {"Y": [20]}),
        }}}}
    model["modules"]["big"]["cells"]["$or"]["attributes"] = {"src": "big.v:1208.12-1208.40"}
    assert N.formal_only_cells(model) == {("big", c) for c in
                                          ("$not5", "$not6", "$or", "$rhs", "$lhs", "$eq", "$past", "$shared")}
    assert N.mutation_cell("mutate -mode inv -module \\big -cell $eq -port Y -portbit 0") == ("big", "$eq")


ANTE_IL = """module \\chk
  wire input 1 \\clk
  wire \\en_o
  wire width 8 \\out_o
  wire $not_en
  wire $eq
  wire $or
  wire \\guard
  cell $logic_not $n1
    parameter \\A_SIGNED 0
    parameter \\A_WIDTH 1
    parameter \\Y_WIDTH 1
    connect \\A \\en_o
    connect \\Y $not_en
  end
  cell $eq $e1
    connect \\A \\out_o
    connect \\B 8'10101010
    connect \\Y $eq
  end
  cell $logic_or $o1
    connect \\A $not_en
    connect \\B $eq
    connect \\Y $or
  end
  attribute \\src "chk.v:5.3-5.60"
  cell $check \\a_guard
    parameter \\FLAVOR "assert"
    connect \\A $or
    connect \\EN \\guard
  end
end
"""


def test_antecedent_covers_one_per_disjunct_in_the_same_model():
    text, record = N.antecedent_covers(ANTE_IL, "chk.v:5.3-5.60")
    assert record["disjuncts"] == ["$not_en", "$eq"]
    assert [c["cover"] for c in record["covers"]] == ["vibeic_ante_cover0", "vibeic_ante_cover1"]
    # cover0: every other disjunct ($eq) false, so `!en_o` alone decides; cover1: `!en_o` false (en_o raised).
    assert "connect \\A { \\vibeic_ante_not1 }" in text and "connect \\A { \\vibeic_ante_not0 }" in text
    assert text.count("cell $cover") == 2 and text.count("connect \\EN \\guard") == 3
    assert text.rstrip().endswith("end") and text.index("cell $cover") < text.rindex("end")
    assert N.antecedent_covers(ANTE_IL, "other.v:1.1-1.2")[0] is None
    deck = N.antecedent_deck(Path("/w/antecedent.il"), "[options]\nmode prove\ndepth 30\n[engines]\nabc pdr\n")
    assert "mode cover\ndepth 30\n" in deck and "\nsmtbmc yices\n" in deck
    assert "chformal -assert -remove" in deck and "c:vibeic_ante_cover* %d" in deck


def test_the_mutant_selector_is_held_for_the_whole_trace():
    assert N.top_module("module \\big\nend\nattribute \\top 1\nmodule \\chk\nend\n") == "\\chk"
    deck = N.control_deck(Path("/w/design.il"), "s", ["mutate a", "mutate b"], "[options]\nmode prove\n", "\\chk")
    assert "delete -port chk/vibeic_mutsel\nsetundef -undriven -anyconst chk/vibeic_mutsel\n" in deck
    assert deck.index("mutate b -ctrl") < deck.index("setundef -undriven -anyconst")


COMPACT_IL = """module $pub@1067  # \\chk
  wire $priv@1077  # $chk.sv:5$logic_or$7_Y
  wire $pub@1078  # \\a_pair_EN
  wire $pub@1080  # \\q
  wire $pub@1081  # \\p
  wire $priv@1090  # $not_q
  attribute \\src "chk.sv:5.23-5.46"
  cell $check $pub@1073  # \\a_pair
    parameter \\FLAVOR "assert"
    connect \\EN $pub@1078  # \\EN \\a_pair_EN
    connect \\A $priv@1077  # \\A $chk.sv:5$logic_or$7_Y
  end
  cell $logic_or $priv@1076  # $chk.sv:5$logic_or$7
    connect \\A $priv@1090  # \\A $not_q
    connect \\B $pub@1081  # \\B \\p
    connect \\Y $priv@1077  # \\Y $chk.sv:5$logic_or$7_Y
  end
end
"""


def test_antecedent_covers_read_a_compact_aliased_dump():
    text, record = N.antecedent_covers(COMPACT_IL, "chk.sv:5.23-5.46")
    assert record["disjuncts"] == ["$priv@1090", "$pub@1081"]
    assert "connect \\EN $pub@1078" in text and text.count("cell $cover") == 2


def _shape_il(cells: str, expression: str) -> str:
    return f"""module \\chk
  wire input 1 \\clk
  wire \\req
  wire \\ack
  wire \\alt
  wire \\en
  wire width 8 \\cnt
  wire $nack
  wire $and
  wire $y
{cells}  attribute \\src "chk.v:9.3-9.40"
  cell $check \\a_shape
    parameter \\FLAVOR "assert"
    connect \\A {expression}
    connect \\EN \\en
  end
end
"""


NEGATED_CONJUNCTION = _shape_il("""  cell $logic_not $n1
    connect \\A \\ack
    connect \\Y $nack
  end
  cell $logic_and $a1
    connect \\A \\req
    connect \\B $nack
    connect \\Y $and
  end
  cell $logic_not $n2
    connect \\A $and
    connect \\Y $y
  end
""", "$y")

CONSTANT_ARM_MUX = _shape_il("""  cell $mux $m1
    parameter \\WIDTH 1
    connect \\A 1'1
    connect \\B \\ack
    connect \\S \\req
    connect \\Y $y
  end
""", "$y")


@pytest.mark.parametrize("model", [NEGATED_CONJUNCTION, CONSTANT_ARM_MUX], ids=["not_and", "mux_true_arm"])
def test_an_implication_not_written_as_an_or_still_covers_its_antecedent(model):
    # `!(req && !ack)` and `req ? ack : 1` are `!req || ack`: a proof that never
    # raises req says nothing. One enable cover alone would credit it.
    text, record = N.antecedent_covers(model, "chk.v:9.3-9.40")
    assert text is not None and len(record["covers"]) == 2
    assert "!\\req" in record["literals"]
    # The literal !req gets its own wire; the cover in which it is false is the
    # cover that raises req (the antecedent).
    assert "connect \\A \\req\n    connect \\Y \\vibeic_ante_lit0" in text
    assert text.count("cell $cover") == 2 and text.count("connect \\EN \\en") == 3


@pytest.mark.parametrize("cells,expression,shape", [
    ("""  cell $mux $m1
    parameter \\WIDTH 1
    connect \\A \\alt
    connect \\B \\ack
    connect \\S \\req
    connect \\Y $y
  end
""", "$y", "$mux"),
    ("""  cell $le $l1
    connect \\A \\req
    connect \\B \\ack
    connect \\Y $y
  end
""", "$y", "$le"),
    ("""  cell $reduce_or $r1
    connect \\A { $nack \\ack }
    connect \\Y $y
  end
""", "$y", "$reduce_or"),
], ids=["mux", "le", "reduce_or"])
def test_a_conditional_shape_this_control_does_not_split_is_not_credited(cells, expression, shape):
    text, record = N.antecedent_covers(_shape_il(cells, expression), "chk.v:9.3-9.40")
    assert text is None and record["shape"] == shape and shape in record["reason"]


def test_the_antecedent_record_of_an_unsplit_shape_is_not_reached(tmp_path):
    model = tmp_path / "design.il"
    model.write_text(_shape_il("""  cell $mux $m1
    parameter \\WIDTH 1
    connect \\A \\alt
    connect \\B \\ack
    connect \\S \\req
    connect \\Y $y
  end
""", "$y"))
    record = N.antecedent(None, tmp_path, model, "chk.v:9.3-9.40", "")
    assert record["reached"] is False and "$mux" in record["detail"]


def test_an_invariant_keeps_its_single_enable_cover():
    text, record = N.antecedent_covers(_shape_il("""  cell $eq $e1
    connect \\A \\cnt
    connect \\B 8'00000000
    connect \\Y $y
  end
""", "$y"), "chk.v:9.3-9.40")
    assert [c["disjunct"] for c in record["covers"]] == ["enable"]


@pytest.mark.skipif(not (__import__("shutil").which("yosys") and __import__("shutil").which("sby")),
                    reason="native Yosys and SymbiYosys are required")
@pytest.mark.parametrize("expression,reached", [
    ("!(req && !ack)", True), ("req ? ack : 1'b1", True), ("!(never && !ack)", False)],
    ids=["not_and", "mux_true_arm", "antecedent_never_raised"])
def test_native_covers_of_an_implication_shape_find_its_antecedent(tmp_path, expression, reached):
    # The split model is read by the native tools: a reachable antecedent is
    # reached; one the design never raises (tied to 0) is not, so no credit.
    from flow_native_adapters import Commands
    (tmp_path / "chk.sv").write_text(
        "module chk(input clk, input req, input ack, input en);\n"
        "  reg never;\n  initial never = 1'b0;\n  always @(posedge clk) never <= never;\n"
        f"  always @* if (en) a_shape: assert ({expression});\n"
        "endmodule\n")
    model = tmp_path / "design.il"
    subprocess.run(["yosys", "-q", "-p", f"read_verilog -formal {tmp_path / 'chk.sv'}; prep -top chk; "
                    f"write_rtlil {model}"], check=True, cwd=tmp_path)
    src = next(cell["attrs"]["\\src"] for body in N._rtlil_modules(model.read_text()).values()
               for cell in body["cells"] if cell["type"] in ("$check", "$assert"))
    record = N.antecedent(Commands(tmp_path), tmp_path, model, src, "[options]\nmode prove\ndepth 4\n")
    assert len(record.get("covers") or []) == 2, record
    assert record["reached"] is reached, record


def test_cycle_replacement_keeps_the_requested_population(monkeypatch, tmp_path):
    import formal_nonvacuity as formal

    address = " -module dut -cell cell -port A -portbit 0"
    inv = "mutate -mode inv" + address
    cnot = "mutate -mode cnot0" + address + " -ctrlbit 1"
    const0 = "mutate -mode const0" + address

    def native_scc(commands, work, design, config, top, groups, label):
        assert groups == ([[], [inv], [cnot]] if label == "original_scc" else [[inv, const0]])
        return [int(cnot in group) for group in groups]

    monkeypatch.setattr(formal, "cycle_counts", native_scc)
    report = {}
    assert formal.repair_cycles(None, tmp_path, None, "", "dut", [inv, cnot], report) == [inv, const0]
    assert report["requested_mutations"] == report["legal_unique_mutations"] == 2
    assert report["unique_mutation_addresses"] == 1
    assert report["mutation_invalid_reasons"]["conditional_inversion_cycle"] == 1


def test_antecedent_covers_read_interned_source_locations():
    src = "chk.sv:5.23-5.46"
    model = ('metadata\n  twines\n    root 2100 "chk.sv"\n'
             '    suffix 2101 2100 ":5.23-5.46"\n  end\nend\n'
             + COMPACT_IL.replace(f'"{src}"', f'"@2101"  # {src}'))
    text, record = N.antecedent_covers(model, src)
    assert text and text.count("cell $cover") == 2
    assert record["disjuncts"] == ["$priv@1090", "$pub@1081"]
    assert N.antecedent_covers(model.replace('"@2101"', '"@9999"'), src)[0] is None
    assert N.antecedent_covers(model.replace('root 2100 "chk.sv"', 'root 2100 "alt.sv"'), src)[0] is None
    assert N.antecedent_covers(model.replace(f'  # {src}', ''), src)[0]
    duplicate = model.replace('  twines\n', '  twines\n    root 2100 "alt.sv"\n')
    assert N.antecedent_covers(duplicate, src)[0] is None


def test_interned_source_duplicate_after_resolved_descendant_is_refused():
    src = "chk.sv:5.23-5.46"
    compact = COMPACT_IL.replace(f'"{src}"', '"@2102"')
    metadata = ('metadata\n  twines\n    root 2100 "chk"\n'
                '    suffix 2101 2100 ".sv"\n'
                '    suffix 2102 2101 ":5.23-5.46"\n')
    valid = metadata + '  end\nend\n'
    assert N.antecedent_covers(valid + compact, src)[0]
    for duplicate in ('    root 2100 "other"\n',
                      '    suffix 2101 2100 ".other"\n',
                      '    root 2100 "bad\\\"quoted"\n'):
        ambiguous = metadata + duplicate + '  end\nend\n'
        assert N.antecedent_covers(ambiguous + compact, src)[0] is None
        # Literal src stays a direct native binding, not a twine lookup.
        assert N.antecedent_covers(ambiguous + COMPACT_IL, src)[0]


def test_interned_source_late_or_second_table_cannot_bind_preceding_modules():
    src = "chk.sv:5.23-5.46"
    metadata = ('metadata\n  twines\n    root 2100 "chk.sv"\n'
                '    suffix 2101 2100 ":5.23-5.46"\n  end\nend\n')
    compact = COMPACT_IL.replace(f'"{src}"', '"@2101"')
    assert N.antecedent_covers(metadata + compact, src)[0]
    for second in ('metadata\n  twines\n    root 2100 "other.sv"\n  end\nend\n',
                   'metadata\n  twines\n    root 3100 "unrelated.sv"\n  end\nend\n'):
        # Both after an already-bound module and before it are noncanonical
        # duplicate metadata tables. Literal src is not tied to that table.
        for prefix, suffix in ((metadata, second), (metadata + second, '')):
            assert N.antecedent_covers(prefix + compact + suffix, src)[0] is None
            assert N.antecedent_covers(prefix + COMPACT_IL + suffix, src)[0]
