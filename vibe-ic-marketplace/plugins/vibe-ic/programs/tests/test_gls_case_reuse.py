"""Step 96 takes a Step 75 SDF case only when what the simulator compiles and runs is identical (owner plan WP3)."""
import json
from pathlib import Path
import shutil

import pytest

import gls_case_reuse as reuse

STEP = "candidate_gate_level_simulation"
SDF = ('(DELAYFILE\n (SDFVERSION "3.0")\n (DESIGN "unit")\n (DATE "Sun Nov 29 10:13:28 2026")\n'
       ' (TIMESCALE 1ns)\n (CELL (CELLTYPE "delay_cell") (INSTANCE gate)\n'
       '  (DELAY (ABSOLUTE (IOPATH a y (1:1:1) (1:1:1))))))\n')
BENCH = ('`timescale 1ns/1ps\nmodule tb;\nreg [7:0] mem [0:3];\n'
         'initial begin : flow_sdf_annotation\n  string flow_sdf_file, flow_sdf_mtm;\n'
         '  $sdf_annotate(flow_sdf_file, dut,,,flow_sdf_mtm);\nend\n'
         'initial $readmemh("VECTORS", mem);\nendmodule\n')


@pytest.fixture
def tools(tmp_path, monkeypatch):
    folder = tmp_path / "toolchain/bin"
    folder.mkdir(parents=True)
    for name in ("iverilog", "vvp", "sv2v"):
        (folder / name).write_text(f"{name} build 1\n")
    monkeypatch.setattr(reuse.shutil, "which", lambda name: str(folder / name) if (folder / name).exists() else None)
    return folder


def case(tmp_path, name="step75", *, sdf=SDF, vector="00\n11\n", bench=BENCH, include="`define W 8\n",
         first_stages="flow_sdf_tb.dut._2183_ D\n", flags=("-g2012", "-gspecify"), extra=None,
         compiled_in="corner_1"):
    """One case as it sits in a step's own folder: the generated deck and every file it names."""
    directory = tmp_path / name
    work = directory / "corner_1"
    work.mkdir(parents=True)
    owner = directory / compiled_in  # corners sharing one compiled program use its first compiler's folder
    owner.mkdir(exist_ok=True)
    shared = tmp_path / "project"
    (shared / "tb/vectors").mkdir(parents=True, exist_ok=True)
    (shared / "tb/vectors/golden.hex").write_text(vector)
    (shared / "tb/defs.vh").write_text(include)
    (shared / "netlist.v").write_text("module unit(input a, output y); delay_cell gate(.a(a),.y(y)); endmodule\n")
    (shared / "cells.v").write_text("module delay_cell(input a, output y); assign y=a; endmodule\n")
    text = bench.replace("VECTORS", str(shared / "tb/vectors/golden.hex"))
    injected = owner / "annotated_tb.v"
    injected.write_text(text + "initial $dumpvars(0, tb);\n")  # the probe is observation only
    stub = directory / "physical_cells.v"
    stub.write_text("\n")
    (directory / "sdf/nom_tt").mkdir(parents=True)
    bound = directory / "sdf/nom_tt/unit__nom_tt.sdf"
    bound.write_text(sdf)
    listed = work / "synchroniser_first_stages.txt"
    listed.write_text(first_stages)
    deps = owner / "iverilog.deps"
    deps.write_text("\n".join(map(str, [injected, shared / "tb/defs.vh", shared / "netlist.v", shared / "cells.v",
                                        stub, *(extra or [])])) + "\n")
    binary = owner / "sim.vvp"
    return dict(directory=directory, cwd=work, injected=injected, bench_text=text, deps=deps,
                sources=[injected, shared / "netlist.v", shared / "cells.v", stub], flags=list(flags),
                invocation=["vvp", str(binary), "-sdf-info", f"+FLOW_SDF={bound}", "+FLOW_SDF_MTM=TYPICAL",
                            f"+vibeic_first_stage_list={listed}"],
                sdf=bound, lists=[listed], tools=("iverilog", "vvp"))


def digests(**kwargs):
    current, why = reuse.case_inputs(**kwargs)
    assert why == "" and current is not None, why
    return current


def test_the_same_case_in_another_steps_folder_compares_equal(tmp_path, tools):
    first = digests(**case(tmp_path, "step75"))
    later = digests(**case(tmp_path, "step96", sdf=SDF.replace("Sun Nov 29 10:13:28", "Mon Dec  1 21:00:00")))
    assert set(first) == set(reuse.CASE_INPUTS) and all(isinstance(value, str) for value in first.values())
    assert reuse.same_case_inputs(first, later) == []


def test_which_corner_compiled_the_shared_program_does_not_change_a_digest(tmp_path, tools):
    own = digests(**case(tmp_path, "step75", compiled_in="corner_1"))
    shared = digests(**case(tmp_path, "step96", compiled_in="corner_7"))
    assert reuse.same_case_inputs(own, shared) == []


@pytest.mark.parametrize("change,name", [
    (dict(sdf=SDF.replace("(1:1:1) (1:1:1)", "(1:1.001:1) (1:1:1)")), "runtime"),
    (dict(sdf=SDF.replace("(1:1:1))))))", '(1:1:1)))) (DATE "x")))')), "runtime"),
    (dict(vector="00\n12\n"), "runtime_files"),
    (dict(include="`define W 9\n"), "compiled_files"),
    (dict(bench=BENCH.replace("[0:3]", "[0:4]")), "bench"),
    (dict(first_stages="flow_sdf_tb.dut._2185_ D\n"), "runtime"),
    (dict(flags=("-g2012", "-gspecify", "-DSLOW")), "compile_flags"),
])
def test_any_change_in_what_the_simulator_compiles_or_reads_is_refused(tmp_path, tools, change, name):
    first = digests(**case(tmp_path, "step75"))
    later = digests(**case(tmp_path, "step96", **change))
    assert reuse.same_case_inputs(first, digests(**case(tmp_path, "step96b"))) == []
    assert name in reuse.same_case_inputs(first, later)


def test_a_rebuilt_simulator_or_changed_flow_program_is_refused(tmp_path, tools):
    first = digests(**case(tmp_path, "step75"))
    (tools / "vvp").write_text("vvp build 2\n")
    assert reuse.same_case_inputs(first, digests(**case(tmp_path, "step96"))) == ["tools"]
    root = tmp_path / "plugin"
    (root / "programs/tests").mkdir(parents=True)
    (root / "flow").mkdir()
    (root / "programs/deck.py").write_text("A = 1\n")
    (root / "programs/tests/test_deck.py").write_text("B = 1\n")
    (root / "flow/steps.json").write_text("{}\n")
    digest = reuse.flow_programs_digest(root)
    (root / "programs/tests/test_deck.py").write_text("B = 2\n")
    assert reuse.flow_programs_digest(root) == digest
    (root / "flow/steps.json").write_text('{"x": 1}\n')
    assert reuse.flow_programs_digest(root) != digest


@pytest.mark.parametrize("bench", [
    BENCH.replace('$readmemh("VECTORS", mem)', '$readmemh(name, mem)'),
    BENCH + "initial begin integer f; f = $fopen(\"x.txt\", \"r\"); end\n",
    BENCH + 'initial $system("cat x");\n',
])
def test_a_file_read_that_cannot_be_enumerated_is_never_reused(tmp_path, tools, bench):
    current, why = reuse.case_inputs(**case(tmp_path, bench=bench))
    assert current is None and "not a literal" in why


def test_a_missing_listed_or_runtime_file_is_never_reused(tmp_path, tools):
    for broken in ("deps", "vector", "list", "sdf", "tool"):
        kwargs = case(tmp_path / broken)
        if broken == "deps":
            kwargs["deps"].write_text("")
        elif broken == "vector":
            (tmp_path / broken / "project/tb/vectors/golden.hex").unlink()
        elif broken == "list":
            kwargs["lists"][0].unlink()
        elif broken == "sdf":
            kwargs["sdf"].unlink()
        else:
            kwargs["tools"] = ("iverilog", "absent-simulator")
        current, why = reuse.case_inputs(**kwargs)
        assert current is None and why, broken


def test_same_case_inputs_names_every_absent_or_differing_input():
    full = {name: "a" * 64 for name in reuse.CASE_INPUTS}
    assert reuse.same_case_inputs(full, dict(full)) == []
    assert reuse.same_case_inputs(None, full) == list(reuse.CASE_INPUTS)
    assert reuse.same_case_inputs({**full, "bench": "b"}, full) == ["bench"]
    assert reuse.same_case_inputs({**full, "bench": None}, {**full, "bench": None}) == ["bench"]
    assert reuse.same_case_inputs({k: v for k, v in full.items() if k != "tools"}, full) == ["tools"]


def published(tmp_path, rows):
    result = tmp_path / "project/steps" / STEP / "result.json"
    result.parent.mkdir(parents=True, exist_ok=True)
    result.write_text(json.dumps({"status": "PASS", "native_steps": rows}))
    return reuse.published_cases(tmp_path / "project", STEP)


def step75_row(corner, bench, current, **changes):
    return {"name": "Icarus.GLS", "corner": corner, "testbench": str(bench), "status": "PASS", "ran": True,
            "exit_code": 0, "compile_exit_code": 0, "tests": 1, "passed": 1, "failures": 0,
            "sdf_delays_applied": 3, "sdf_errors": 0, "unexcused_timing_violations": 0, "detail": "native",
            "activity": {"vcd": "x.vcd.gz"},
            "commands": [{"tool": "iverilog", "seconds": 2.5}, {"tool": "vvp", "seconds": 100.0}],
            "case_inputs": current, **changes}


FULL = {name: "a" * 64 for name in reuse.CASE_INPUTS}


def test_a_taken_case_says_it_did_not_run_here(tmp_path):
    bench = tmp_path / "tb/tb_unit.v"
    cases = published(tmp_path, [step75_row("nom_tt", bench, dict(FULL))])
    row, reason = reuse.reused_case(cases, "nom_tt", bench, dict(FULL), step=STEP)
    assert reason == "" and row["status"] == "PASS"
    assert row["ran"] is False and row["exit_code"] is None and row["native_no_change"] is True
    assert "commands" not in row and "activity" not in row and "compile_exit_code" not in row
    source = row["reused_from"]
    assert (source["step"], source["corner"], source["testbench"]) == (STEP, "nom_tt", str(bench))
    assert (source["ran"], source["exit_code"], source["compile_exit_code"]) == (True, 0, 0)
    assert source["simulated_seconds"] == 102.5 and source["case_inputs"] == FULL
    assert source["result"].endswith(f"steps/{STEP}/result.json")
    assert row["detail"].startswith(f"Compiled here, not simulated here: native result of {STEP}")


@pytest.mark.parametrize("changes", [
    {"status": "FAIL", "failures": 1}, {"status": "NOT_MEASURED"}, {"ran": False}, {"exit_code": 1},
    {"exit_code": None}, {"case_inputs": None}, {"case_inputs": {}}, {"case_inputs": {**FULL, "runtime": "b"}},
])
def test_only_a_published_pass_case_with_equal_inputs_is_taken(tmp_path, changes):
    bench = tmp_path / "tb/tb_unit.v"
    cases = published(tmp_path, [step75_row("nom_tt", bench, dict(FULL), **changes)])
    row, reason = reuse.reused_case(cases, "nom_tt", bench, dict(FULL), step=STEP)
    assert row is None and reason


def test_per_corner_and_per_bench_and_missing_results(tmp_path):
    bench = tmp_path / "tb/tb_unit.v"
    absent = reuse.published_cases(tmp_path / "project", STEP)
    assert reuse.reused_case(absent, "nom_tt", bench, dict(FULL), step=STEP)[0] is None
    cases = published(tmp_path, [step75_row("nom_tt", bench, dict(FULL)),
                                 step75_row("max_ss", bench, {**FULL, "runtime": "b"})])
    assert reuse.reused_case(cases, "nom_tt", bench, dict(FULL), step=STEP)[0] is not None
    assert "runtime" in reuse.reused_case(cases, "max_ss", bench, dict(FULL), step=STEP)[1]
    assert reuse.reused_case(cases, "min_ff", bench, dict(FULL), step=STEP)[0] is None
    assert reuse.reused_case(cases, "nom_tt", bench.with_name("other.v"), dict(FULL), step=STEP)[0] is None
    path = tmp_path / "project/steps" / STEP / "result.json"
    path.write_text('{"native_steps": [')
    damaged = reuse.published_cases(tmp_path / "project", STEP)
    assert reuse.reused_case(damaged, "nom_tt", bench, dict(FULL), step=STEP)[0] is None


def test_final_replay_declares_its_source_step():
    steps = json.loads((Path(reuse.__file__).resolve().parent.parent / "flow/steps.json").read_text())["steps"]
    tools = {row["name"]: row["tool"] for row in steps}
    assert tools["final_sdf_gate_level_replay"]["reuse_cases_from"] == STEP
    assert "reuse_cases_from" not in tools[STEP]


# ---- native (Icarus): the same case simulated vs taken from the earlier step ----

VERDICT = ("status", "tests", "passed", "failures", "sdf_delays_applied", "sdf_nonzero_delays_applied",
           "sdf_errors", "unexcused_timing_violations", "dynamic_timing_checks", "delay_and_functional_replay")


def _native_chip(project):
    if not all(shutil.which(name) for name in ("iverilog", "vvp")):
        pytest.skip("Native Icarus is required")
    from test_flow_native_verification import gls_fixture
    state, config = gls_fixture(project)
    bench = project / "phase2/stage1/sim/tb_unit.v"
    second = bench.with_name("tb_second.v")
    second.write_text(bench.read_text())
    corner = project / "timing_max.sdf"
    shutil.copyfile(state["sdf"]["nom_tt"], corner)
    state["sdf"]["max_ss"] = str(corner)
    return state, config, [bench, second]


def _run(project, name, benches, state, config, **tool):
    from flow_native_adapters import Commands
    from flow_native_verification import gls
    directory = project.parent / name
    directory.mkdir()
    tool = {"testbenches": [str(path) for path in benches], "corners": "all", **tool}
    return gls(project, directory, tool, Commands(directory), state=state, config=config)


def _publish(project, result):
    path = project / "steps" / STEP / "result.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"status": "PASS", "native_steps": result["native_steps"]}))
    return path


def test_native_taken_rows_equal_the_simulated_rows_and_do_not_claim_a_run(tmp_path):
    project = tmp_path / "project"
    state, config, benches = _native_chip(project)
    candidate = _run(project, "step75", benches, state, config, dump_activity=True)
    assert {row["status"] for row in candidate["native_steps"]} == {"PASS"}, candidate
    assert all(row["case_inputs"] for row in candidate["native_steps"]), candidate
    _publish(project, candidate)
    simulated = _run(project, "simulated", benches, state, config)
    final = _run(project, "final", benches, state, config, reuse_cases_from=STEP)
    assert len(final["native_steps"]) == len(simulated["native_steps"]) == 4
    for taken, run in zip(final["native_steps"], simulated["native_steps"]):
        assert taken["reused_from"]["step"] == STEP and taken["ran"] is False and taken["native_no_change"]
        assert [command["tool"] for command in taken["commands"]] in ([], ["iverilog"])  # compiled, not run
        assert run["ran"] is True and "reused_from" not in run
        assert {key: taken.get(key) for key in VERDICT} == {key: run.get(key) for key in VERDICT}
        assert taken["case_inputs"] == run["case_inputs"]
    assert final["metrics"] == simulated["metrics"]
    assert "4 case(s) not simulated here" in final["detail"]


def test_native_changed_sdf_number_vector_or_failed_case_is_simulated(tmp_path):
    project = tmp_path / "project"
    state, config, benches = _native_chip(project)
    candidate = _run(project, "step75", benches, state, config)
    path = _publish(project, candidate)
    rows = json.loads(path.read_text())
    first, second = benches
    failed = next(row for row in rows["native_steps"] if row["corner"] == "nom_tt" and row["testbench"] == str(first))
    failed.update(status="FAIL", failures=1)
    path.write_text(json.dumps(rows))
    sdf = Path(state["sdf"]["max_ss"])
    sdf.write_text(sdf.read_text().replace("(1:1:1)", "(1.25:1.25:1.25)", 1))
    final = _run(project, "final", benches, state, config, reuse_cases_from=STEP)
    by_case = {(row["corner"], row["testbench"]): row for row in final["native_steps"]}
    assert "only a PASS case" in by_case[("nom_tt", str(first))]["case_reuse"]["reason"]
    assert by_case[("nom_tt", str(first))]["ran"] is True
    for bench in benches:
        row = by_case[("max_ss", str(bench))]
        assert row["ran"] is True and "runtime" in row["case_reuse"]["reason"]
    # Unchanged bench, unchanged corner: taken, whichever corner's case compiled the shared program.
    assert by_case[("nom_tt", str(second))]["reused_from"]["step"] == STEP
    # A changed stimulus in the bench is simulated.
    assert "#5; a=1;" in second.read_text()
    second.write_text(second.read_text().replace("#5; a=1;", "#4; a=1;"))
    again = _run(project, "again", benches, state, config, reuse_cases_from=STEP)
    row = next(row for row in again["native_steps"] if row["corner"] == "nom_tt" and row["testbench"] == str(second))
    assert row["ran"] is True and "reused_from" not in row and "bench" in row["case_reuse"]["reason"]
