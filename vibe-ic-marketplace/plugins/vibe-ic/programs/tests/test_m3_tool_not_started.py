"""Reviewer negative test: a tool that never started must leave the M3 flow row NOT_MEASURED, not FAIL."""
import sys
from pathlib import Path
import pytest
P = Path(__file__).resolve().parents[1]; sys.path.insert(0, str(P))
import flow_native_mixed as mixed
import mixed_signal_m3_run as m3
import _mixed_signal_native as native
from flow_engine import ToolResult, evaluate


def test_never_started_tool_row_is_not_measured(tmp_path, monkeypatch):
    engine = native.Engine(tmp_path, "host")
    with pytest.raises(Exception) as exc:
        engine.run(["vibeic-no-such-tool-xyz", "-b"], tmp_path / "x.log", "measurement", cwd=tmp_path)
    assert getattr(exc.value, "rule", "") == "NATIVE_TOOL_NOT_MEASURED", exc.value
    record = {"verdict": "NOT_MEASURED", "execution": engine.execution, "full_design_verified": False}
    monkeypatch.setattr(m3, "produce", lambda *a, **k: record)
    result = mixed._m3(tmp_path, tmp_path / "work", "unit", "host")
    status = evaluate(ToolResult(**result), [])
    assert status == "NOT_MEASURED", (status, result["native_steps"])
