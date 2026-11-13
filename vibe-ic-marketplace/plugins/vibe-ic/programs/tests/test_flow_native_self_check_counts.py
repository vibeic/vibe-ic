import subprocess
from pathlib import Path

import pytest

import flow_native_adapters as adapters


@pytest.fixture
def simulate_transcripts(tmp_path, monkeypatch):
    import _container_exec
    import testbench_gen
    import verilator_coverage_measure as coverage

    monkeypatch.setattr(_container_exec, "no_container_route", lambda: True)
    rtl = tmp_path / "unit.v"
    rtl.write_text("module unit(input a, output z); assign z=~a; endmodule\n")
    monkeypatch.setattr(testbench_gen, "emit_unit_tbs", lambda *args, **kwargs: 0)
    monkeypatch.setattr(adapters, "simulation_sources",
                        lambda project, files, top, benches: (files, []))

    def simulate(transcripts, *, frontend="icarus", exit_code=0):
        benches = []
        for i in range(len(transcripts)):
            tb = tmp_path / f"tb_{i}.v"
            tb.write_text(f"module tb_{i}; endmodule\n")
            benches.append(tb)

        def run(self, argv, cwd=None):
            name = str(argv[0])
            code, text = 0, ""
            if name == "iverilog":
                code = 1 if frontend == "verilator" else 0
            elif name == "vvp":
                i = int(Path(argv[1]).parent.name.split("_")[-1]) - 1
                code, text = exit_code, transcripts[i]
            elif name == "coverage_transcript":
                code, text = exit_code, transcripts[int(argv[1])]
            log = self.directory / f"command_{len(self.records) + 1}.log"
            log.write_text(text)
            self.records.append({"command": list(map(str, argv)), "exit_code": code,
                                 "log": str(log), "seconds": 0})
            return subprocess.CompletedProcess(argv, code, text, "")

        def verilate(files, tb, build, run, *, exec_fn, build_jobs):
            i = benches.index(Path(tb))
            exec_fn(["coverage_transcript", str(i)], run)
            raise SystemExit(1)

        monkeypatch.setattr(adapters.Commands, "run", run)
        monkeypatch.setattr(coverage, "verilate_tb_and_run", verilate)
        return adapters.execute(tmp_path, tmp_path / "output", {
            "adapter": "simulation", "rtl": [str(rtl)], "top": "unit",
            "testbenches": list(map(str, benches))}, {})

    return simulate


@pytest.mark.parametrize("frontend", ["icarus", "verilator"])
@pytest.mark.parametrize("text,failures", [
    ("PASS arithmetic transactions=25 checked_bits=800 errors=0\n", 0),
    ("PASS arithmetic transactions=25 checked_bits=800 errors=3\n", 3),
    ("FAIL arithmetic transactions=25 checked_bits=800 errors=3\n", 3),
    ("FAIL reset checked_bits=1 errors=7 reset_checks=8\n", 7),
    ("CORPUS seed=123\nPASS arithmetic errors=0 checked_bits=800 transactions=25\n"
     "unit.v:20: $finish called at 1000 (1ps)\n", 0),
])
def test_native_numeric_self_check_counts(simulate_transcripts, frontend, text, failures):
    result = simulate_transcripts([text], frontend=frontend)
    assert result["metrics"]["assertion_failures"] == failures, result
    functional = result["native_steps"][0]
    assert functional["name"] == frontend.capitalize() + ".Functional"
    assert functional["status"] == ("FAIL" if failures else "PASS"), result


@pytest.mark.parametrize("text", [
    "", "PASS", "PASS arithmetic", "ordinary log errors=0 checked_bits=32",
    "PASS arithmetic errors=0", "PASS arithmetic checked_bits=32",
    "PASS arithmetic checked_bits=0 errors=0",
    "PASS arithmetic checked_bits=-1 errors=0",
    "PASS arithmetic checked_bits=32 errors=-1",
    "PASS arithmetic checked_bits=32 errors=0.0",
    "PASS arithmetic checked_bits=32x errors=0",
    "PASS arithmetic checked_bits=32 errors=oops",
    "PASS arithmetic checked_bits=32 errors=0 errors=0",
    "PASS arithmetic checked_bits=32 checked_bits=64 errors=0",
    "PASS arithmetic checked_bits=32 errors=0\nPASS arithmetic checked_bits=32 errors=0",
    "PASS first checked_bits=32 errors=0\nPASS second checked_bits=32 errors=0",
    "PASS arithmetic checked_bits=32 errors=0\nFAIL arithmetic checked_bits=32 errors=1",
    "FAIL arithmetic checked_bits=32 errors=0",
    "PASS arithmetic checked_bits=32 errors=0 trailing words",
])
def test_incomplete_or_ambiguous_native_counts_stay_unmeasured(simulate_transcripts, text):
    result = simulate_transcripts([text])
    assert "assertion_failures" not in result["metrics"], result
    assert result["native_steps"][0]["status"] == "NOT_MEASURED", result


@pytest.mark.parametrize("frontend", ["icarus", "verilator"])
@pytest.mark.parametrize("exit_code,text", [
    (3, "PASS arithmetic checked_bits=32 errors=0\n"),
    (0, "PASS arithmetic checked_bits=32 errors=0\nFATAL: native assertion failed\n"),
    (0, "ERROR: native assertion failed\nPASS arithmetic checked_bits=32 errors=0\n"),
])
def test_native_failure_cannot_gain_pass(simulate_transcripts, frontend, exit_code, text):
    result = simulate_transcripts([text], frontend=frontend, exit_code=exit_code)
    assert result["native_steps"][0]["status"] != "PASS", result
    if exit_code:
        assert result["exit_code"] == exit_code, result


@pytest.mark.parametrize("text,failures", [
    ("ORACLE_TB_DONE pass=3/3", 0), ("ORACLE_TB_DONE pass=1/3", 2),
    ("PROFESSIONAL_TB_PASS", 0), ("PROTOCOL_REFERENCE_TB_PASS", 0),
    ("REFERENCE_TB_PASS", 0), ("[TB arithmetic] PASS", 0),
    ("[TB arithmetic] FAIL", 1),
    ("GATE_SIM_RESULT PASS 3/3", 0), ("GATE_SIM_RESULT FAIL 1/3", 2),
])
def test_existing_native_markers_keep_their_counts(simulate_transcripts, text, failures):
    result = simulate_transcripts([text])
    assert result["metrics"]["assertion_failures"] == failures, result
    assert result["native_steps"][0]["status"] == ("FAIL" if failures else "PASS"), result


@pytest.mark.parametrize("missing", [False, True])
def test_complete_five_bench_population_is_required(simulate_transcripts, missing):
    transcripts = [
        "PASS case_3 transactions=128 transaction_attempts=128 checked_bits=4096 reset_checks=128 rising_edges=4352 errors=0\n",
        "PASS corner_operand transactions=25 transaction_attempts=25 checked_bits=800 reset_checks=25 rising_edges=850 errors=0\n",
        "PASS random_multiplication_functional_equivalence transactions=10000 transaction_attempts=10000 checked_bits=320000 reset_checks=10000 rising_edges=340000 errors=0 observed_product_ones=155460 observed_product_bit_transitions=157560\n",
        "PASS reset transactions=8 transaction_attempts=14 interrupted_transactions=6 checked_bits=350 reset_checks=22 between_edge_pulses=1 pulse_checks=2 rising_edges=386 errors=0\n",
        "PASS toggle_branch_coverage transactions=10000 transaction_attempts=10000 checked_bits=320000 reset_checks=10000 rising_edges=340000 errors=0 observed_product_ones=155460 observed_product_bit_transitions=157560\n",
    ]
    if missing:
        transcripts[3] = "PASS reset transactions=8 errors=0\n"
    result = simulate_transcripts(transcripts)
    functional = [row for row in result["native_steps"] if row["name"].endswith(".Functional")]
    assert len(functional) == 5
    if missing:
        assert "assertion_failures" not in result["metrics"], result
        assert [row["status"] for row in functional] == ["PASS", "PASS", "PASS", "NOT_MEASURED", "PASS"]
    else:
        assert result["metrics"]["assertion_failures"] == 0, result
        assert all(row["status"] == "PASS" for row in functional), result


@pytest.mark.parametrize("frontend", ["icarus", "verilator"])
@pytest.mark.parametrize("diagnostic", ["FATAL: native assertion failed", "ERROR: native assertion failed"])
def test_native_diagnostic_preserves_positive_error_count(simulate_transcripts, frontend, diagnostic):
    result = simulate_transcripts([
        "PASS arithmetic checked_bits=32 errors=2\n" + diagnostic + "\n"
    ], frontend=frontend)
    assert result["metrics"]["assertion_failures"] == 2, result
    assert result["native_steps"][0]["status"] == "FAIL", result


@pytest.mark.parametrize("frontend", ["icarus", "verilator"])
@pytest.mark.parametrize("text", [
    "PASS errors=7 checked_bits=4 errors=0\n",
    "PASS checked_bits=0 checked_bits=4 errors=0\n",
])
def test_numeric_field_cannot_replace_case_label(simulate_transcripts, frontend, text):
    result = simulate_transcripts([text], frontend=frontend)
    assert "assertion_failures" not in result["metrics"], result
    assert result["native_steps"][0]["status"] == "NOT_MEASURED", result
