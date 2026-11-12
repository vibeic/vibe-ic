"""The same caller budget reaches initial and refined native EQY dispatch."""
import subprocess
from pathlib import Path

import pytest
import flow_native_verification as native


@pytest.mark.parametrize("override,available,expected", [
    ("2", 8, 2), ("20", 4, 4), (None, 12, 8), ("0", 8, 1), ("12", 16, 12),
])
def test_eqy_honors_run_thread_override_through_refinement(
        tmp_path, monkeypatch, override, available, expected):
    if override is None:
        monkeypatch.delenv("VIBEIC_EDA_THREADS", raising=False)
    else:
        monkeypatch.setenv("VIBEIC_EDA_THREADS", override)
    monkeypatch.setattr(native, "container_cpus", lambda: available)
    import librelane_eqy
    monkeypatch.setattr(librelane_eqy, "failed_partition_merges", lambda _: "\n[collect *]\nmerge result\n")
    rtl, gate, liberty = [tmp_path / name for name in ("rtl.v", "gate.v", "cells.lib")]
    for path in (rtl, gate):
        path.write_text("module unit(input a, output y); assign y=a; endmodule\n")
    liberty.write_text("library(neutral) {}\n")
    calls = []

    class Dispatch:
        def run(self, argv):
            calls.append(list(map(str, argv)))
            scratch = Path(argv[argv.index("-d") + 1])
            (scratch / "partitions").mkdir(parents=True)
            names = ["result", "producer"] if len(calls) == 1 else ["combined"]
            (scratch / "partition.list").write_text("".join(f"unit {name}\n" for name in names))
            for name in names:
                (scratch / "partitions" / f"{name}.json").write_text('{}')
                status = scratch / "strategies" / name / "sat" / "status"
                status.parent.mkdir(parents=True)
                status.write_text("FAIL" if len(calls) == 1 else "PASS")
            # A changing process environment must not expand the next attempt.
            monkeypatch.setenv("VIBEIC_EDA_THREADS", "7")
            return subprocess.CompletedProcess(argv, 2 if len(calls) == 1 else 0)

        def result(self, metrics=None, reports=(), detail=""):
            return {"metrics": metrics, "reports": list(reports), "detail": detail}

    result = native.eqy(tmp_path, tmp_path, {}, Dispatch(), state={"nl": str(gate)}, config={
        "DESIGN_NAME": "unit", "VERILOG_FILES": [str(rtl)],
        "DEFAULT_CORNER": "typical", "LIB": {"typical": [str(liberty)]}})
    assert len(calls) == 2
    assert [argv[argv.index("-j") + 1] for argv in calls] == [str(expected)] * 2
    assert result["native_steps"][0]["status"] == "PASS"
