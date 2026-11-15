"""Exercise the generated ABC strategy and its native counterexample replay."""
import json
import shutil
import subprocess

import pytest

import librelane_eqy
from _tool_probes import skip_not_verified


@pytest.mark.parametrize("wrong", [False, True], ids=["equivalent", "changed-function"])
def test_native_abc_witness_backend(tmp_path, wrong):
    missing = [tool for tool in ("eqy", "yosys", "sby", "bitwuzla") if shutil.which(tool) is None]
    if missing:
        skip_not_verified(
            f"native witness fixture lacks {', '.join(missing)}",
            "run with EQY, Yosys, SBY and Bitwuzla available")
    gold, gate, liberty = [tmp_path / name for name in ("gold.v", "gate.v", "cells.lib")]
    gold.write_text("""module unit(input clk, output reg state = 0);
    always @(posedge clk) state <= !state;
endmodule
""")
    gate.write_text("""module unit(input clk, output state);
    reg counter = 0;
    always @(posedge clk) counter <= !counter;
    assign state = %s;
endmodule
""" % ("1'b0" if wrong else "counter"))
    liberty.write_text("library(neutral) {}\n")
    full = librelane_eqy.eqy_script("unit", [gold], gate, str(liberty))
    (tmp_path / "full-source.eqy").write_text(full.replace(str(tmp_path), "CASE"))
    setup = full.split("[strategy sat]\n", 1)[0]
    strategy = full.split("[strategy pdr]\n", 1)[1].split("[strategy bitwuzla]\n", 1)[0]
    config = tmp_path / "proof.eqy"
    config.write_text(setup + "[strategy pdr]\n" + strategy)
    scratch = tmp_path / "scratch"
    subprocess.run(["eqy", "-j", "2", "-f", "-d", scratch, config],
                   cwd=tmp_path, capture_output=True, text=True)
    methods = librelane_eqy.partition_status(scratch)
    assert methods is not None
    statuses = [strategies["pdr"] for strategies in methods.values()]
    expected = "FAIL" if wrong else "PASS"
    assert expected in statuses
    assert not {"ERROR", "UNKNOWN", "TIMEOUT"}.intersection(statuses)
    outputs = [bit for path in (scratch / "partitions").glob("*.json")
               for bits in json.loads(path.read_text())["partition"]["outbits"].values()
               for bit in bits]
    assert len(outputs) == 1
    if wrong:
        logs = "\n".join(path.read_text(errors="replace")
                         for path in scratch.glob("strategies/*/pdr/*/logfile.txt"))
        assert "Solver: bitwuzla" in logs
        assert list(scratch.glob("strategies/*/pdr/*/engine_0/trace*.vcd"))
