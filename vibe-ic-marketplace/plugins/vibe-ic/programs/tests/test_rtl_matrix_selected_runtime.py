"""Neutral source-only controls for explicitly selected existing elaboration runtimes."""
import json
import subprocess
from pathlib import Path

import pytest
import rtl_repair_contract as contract
import _eda_pin as pin
import _container_exec as ce

CID = "a" * 64
IMAGE_ID = "sha256:" + "b" * 64
IMAGE = "example.invalid/eda@sha256:" + "c" * 64
SOURCE = """module unit(input wire a, output wire y);
`ifdef INVERT
assign y = ~a;
`else
assign y = a;
`endif
endmodule
"""

def declaration():
    digest = contract.sha256_text(SOURCE)
    return {
        "schema": contract.SCHEMA_MATRIX, "source_sha256": digest,
        "candidate_sha256": digest, "source_quotes": ["`ifdef INVERT assign y = ~a;"],
        "top": "unit", "supported_macros": ["INVERT"], "supported_parameters": [],
        "configurations": [{"name": "default", "defines": []},
                           {"name": "inverted", "defines": ["INVERT"]}],
    }

@pytest.fixture
def candidate(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBEIC_TMP", str(tmp_path / "scratch"))
    monkeypatch.delenv("VIBEIC_EXEC_TMP", raising=False)
    monkeypatch.delenv("VIBEIC_A4_FRESH_PROBES", raising=False)
    path = tmp_path / "unit.sv"
    path.write_text(SOURCE)
    return path

def test_inspect_selected_runtime_binds_id_pin_and_paths(candidate, monkeypatch):
    parent = candidate.parent
    out = parent / "out"
    out.mkdir()
    item = {"Id": CID, "Image": IMAGE_ID, "State": {"Running": True},
            "Mounts": [{"Type": "bind", "Source": str(parent),
                        "Destination": str(parent), "RW": True}]}
    monkeypatch.setattr(contract.shutil, "which", lambda _: "/bin/docker")
    monkeypatch.setattr(pin, "image_reference", lambda: IMAGE)
    def inspect(argv, **kwargs):
        assert argv[0] == "/bin/docker" and kwargs["check"]
        if argv[1:3] == ["container", "inspect"]:
            assert argv[-1] == "named-runtime"
            data = item
        else:
            assert argv[1:3] == ["image", "inspect"] and argv[-1] == IMAGE
            data = {"Id": IMAGE_ID}
        return subprocess.CompletedProcess(argv, 0, json.dumps([data]), "")
    monkeypatch.setattr(contract.subprocess, "run", inspect)
    assert contract._existing_matrix_runtime("named-runtime", candidate, out, 10) == (CID, IMAGE)
    item["Image"] = "wrong"
    with pytest.raises(ValueError, match="pinned image"):
        contract._existing_matrix_runtime("named-runtime", candidate, out, 10)
    item["Image"] = IMAGE_ID
    item["Mounts"].append({"Type": "volume", "Source": str(parent),
                           "Destination": str(out), "RW": True})
    with pytest.raises(ValueError, match="invariant"):
        contract._existing_matrix_runtime("named-runtime", candidate, out, 10)

@pytest.mark.parametrize(("rc", "ack", "output", "expected"), [
    (0, True, True, "PASS"), (1, True, False, "FAIL"),
    (1, False, False, "NOT_MEASURED"), (0, False, True, "NOT_MEASURED"),
    (0, True, False, "NOT_MEASURED"), (124, False, False, "NOT_MEASURED"),
])
def test_matrix_receipt_and_exact_native_argv(candidate, monkeypatch, rc, ack, output, expected):
    monkeypatch.setenv("VIBEIC_EDA_CONTAINER", "selected")
    def forbidden(*args, **kwargs):
        pytest.fail("selected existing runtime must not fall back to host or child")
    monkeypatch.setattr(contract, "_matrix_compiler", forbidden)
    monkeypatch.setattr(contract, "_container_compiler", forbidden)
    monkeypatch.setattr(contract, "_existing_matrix_runtime", lambda *a: (CID, IMAGE))
    calls = []
    def guarded(container, *rest, opts=()):
        assert container == CID and rest[:5] == ("timeout", "-k", "5", "30", "bash")
        assert "--workdir" in opts and "--user" in opts
        return ["docker", "exec", *opts, container, *rest]
    monkeypatch.setattr(ce, "docker_exec_argv", guarded)
    def execute(argv, **kwargs):
        assert argv[:2] == ["docker", "exec"] and kwargs["timeout"] > 30
        import re
        script = argv[-1]
        assert "iverilog -g2012" in script and "sha256sum" in script
        assert ("-DINVERT" in script) == bool(calls)
        assert "-s unit -o " in script and str(candidate) in script
        target = Path(re.search(r"-o ([^ ]+)", script).group(1))
        if output:
            target.write_text("test placeholder, not native evidence")
        calls.append(argv)
        receipt = re.search(r"VIBEIC_ELABORATION_END_[a-f0-9]+=", script).group(0)
        stdout = receipt + str(rc) + "\n" if ack else ""
        return subprocess.CompletedProcess(argv, rc, stdout, "native or transport diagnostic")
    monkeypatch.setattr(contract.subprocess, "run", execute)
    result = contract.run_elaboration_matrix(candidate, "unit", declaration(), original_source=SOURCE)
    assert result["verdict"] == expected, result
    assert len(calls) == 2
    assert all(row["verdict"] == expected for row in result["configurations"])
    assert any(f["code"] == "CANDIDATE_ELABORATION_FAILED" for f in result["findings"]) == (expected == "FAIL")

def test_selected_unavailable_never_falls_back(candidate, monkeypatch):
    monkeypatch.setenv("VIBEIC_EDA_CONTAINER", "selected")
    def unavailable(*args):
        raise ValueError("selected native runtime does not match the pinned image")
    def forbidden(*args, **kwargs):
        pytest.fail("unexpected fallback")
    monkeypatch.setattr(contract, "_existing_matrix_runtime", unavailable)
    monkeypatch.setattr(contract, "_matrix_compiler", forbidden)
    monkeypatch.setattr(contract, "_container_compiler", forbidden)
    result = contract.run_elaboration_matrix(candidate, "unit", declaration(), original_source=SOURCE)
    assert result["verdict"] == "NOT_MEASURED"
    assert result["findings"][0]["code"] == "TOOL_UNAVAILABLE"

@pytest.mark.parametrize("route", ["host", "isolated"])
def test_unselected_routes_preserve_native_argv(candidate, monkeypatch, route):
    monkeypatch.delenv("VIBEIC_EDA_CONTAINER", raising=False)
    monkeypatch.setattr(contract, "_selected_container", lambda _: None)
    protected = candidate.parent / "compiler"
    protected.write_text("placeholder")
    monkeypatch.setattr(contract, "_matrix_compiler",
                        lambda *a: str(protected) if route == "host" else None)
    prefix = [str(protected)] if route == "host" else ["docker", "run", IMAGE, "iverilog"]
    def isolated(*args):
        assert route == "isolated"
        return prefix, IMAGE, ""
    monkeypatch.setattr(contract, "_container_compiler", isolated)
    commands = []
    def fake(argv, **kwargs):
        assert argv[:len(prefix)] == prefix
        assert argv[len(prefix)] == "-g2012"
        commands.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")
    monkeypatch.setattr(contract._pr, "run", fake)
    report = contract.run_elaboration_matrix(candidate, "unit", declaration(), original_source=SOURCE)
    assert report["verdict"] == "PASS" and len(commands) == 2
    assert "-DINVERT" not in commands[0] and "-DINVERT" in commands[1]
    assert all(cmd[-1] == str(candidate) for cmd in commands)

def test_runtime_configuration_selects_container(candidate, monkeypatch):
    monkeypatch.delenv("VIBEIC_EDA_CONTAINER", raising=False)
    (candidate.parent / ".bench_config.json").write_text(json.dumps({"tool_container": "recorded"}))
    assert contract._selected_container(candidate) == "recorded"
    monkeypatch.setenv("VIBEIC_EDA_CONTAINER", "explicit")
    assert contract._selected_container(candidate) == "explicit"

def test_fresh_probe_policy_refused_in_existing_route(candidate, monkeypatch):
    monkeypatch.setenv("VIBEIC_A4_FRESH_PROBES", "1")
    with pytest.raises(ValueError, match="fresh-probe"):
        contract._existing_matrix_runtime("existing", candidate, candidate.parent, 10)

@pytest.mark.parametrize(("partial_out", "partial_err", "want_out", "want_err"), [
    (b"partial transcript", b"partial diagnostic", "partial transcript", "partial diagnostic"),
    (b"partial\xff", None, "partial\ufffd", ""),
    (None, "text diagnostic", "", "text diagnostic"),
])
def test_selected_runtime_timeout_report_serializes(candidate, monkeypatch,
        partial_out, partial_err, want_out, want_err):
    monkeypatch.setenv("VIBEIC_EDA_CONTAINER", "selected")
    monkeypatch.setattr(contract, "_existing_matrix_runtime", lambda *a: (CID, IMAGE))
    monkeypatch.setattr(ce, "docker_exec_argv",
                        lambda cid, *args, opts=(): ["docker", "exec", *opts, cid, *args])
    def timeout(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"],
                                        output=partial_out, stderr=partial_err)
    monkeypatch.setattr(contract.subprocess, "run", timeout)
    report = contract.run_elaboration_matrix(candidate, "unit", declaration(), original_source=SOURCE)
    restored = json.loads(json.dumps(report))
    assert restored["verdict"] == "NOT_MEASURED"
    assert len(restored["configurations"]) == 2
    for row in restored["configurations"]:
        assert row["stdout"] == want_out and row["stderr"] == want_err
        assert row["verdict"] == "NOT_MEASURED"
        assert row["returncode"] == 124
        assert row["image"] == IMAGE and row["container_id"] == CID
        assert row["native_command"][:2] == ["iverilog", "-g2012"]
        assert row["native_command"][-1] == str(candidate)
    assert all(f["code"] == "TIMEOUT" for f in restored["findings"])
