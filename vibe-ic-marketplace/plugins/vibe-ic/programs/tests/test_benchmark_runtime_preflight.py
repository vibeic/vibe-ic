"""Neutral preflight tests; no benchmark design or scoring data."""
import json
from pathlib import Path
import subprocess
import sys
import pytest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import benchmark_setup as setup

@pytest.mark.parametrize("fault", [None, "absent", "stopped", "wrong_image", "unmounted", "no_output"])
def test_preflight_rejects_infrastructure_errors_before_workers(tmp_path, monkeypatch, fault):
    run = tmp_path / "run"
    run.mkdir()
    image = "example.invalid/eda@sha256:" + "a"*64
    monkeypatch.setattr(setup._pin, "image_reference", lambda: image)
    calls = []
    def docker(argv, **kwargs):
        calls.append(argv)
        if argv[1:3] == ["image", "inspect"]:
            return json.dumps([{"Id": "image-id"}])
        if argv[1] == "inspect":
            if fault == "absent":
                raise subprocess.CalledProcessError(1, argv)
            return json.dumps([{"Image": "wrong" if fault == "wrong_image" else "image-id",
                "State": {"Running": fault != "stopped"},
                "Mounts": [] if fault == "unmounted" else
                    [{"Type": "bind", "RW": True, "Source": str(run), "Destination": "/work"}]}])
        if argv[1] == "exec" and fault != "no_output":
            path = run / Path(argv[3]).name
            assert (path / "neutral.v").is_file()
            (path / ("neutral.json" if "yosys" in argv else "neutral.vvp")).write_text("native output")
        return ""
    monkeypatch.setattr(setup.subprocess, "check_output", docker)
    if fault:
        with pytest.raises(ValueError, match="BENCHMARK_RUNTIME_UNAVAILABLE"):
            setup.preflight_selected_runtime("selected", run)
    else:
        assert setup.preflight_selected_runtime("selected", run)["status"] == "PASS"
    assert not list(run.iterdir())
    if fault in {"absent", "stopped", "wrong_image", "unmounted"}:
        assert not any(call[1] == "exec" for call in calls)
