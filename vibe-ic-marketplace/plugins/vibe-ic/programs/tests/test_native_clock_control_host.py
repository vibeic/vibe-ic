"""The native clock proof serves publication and receipt checks on the host."""
import importlib.util
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fault_scan_chain_insert as scan
from test_issue3444_l20_scan_reconciliation import _intent


@pytest.mark.parametrize("damaged", [False, True], ids=["valid", "wrong-boundary-clock"])
def test_host_clock_proof_uses_the_selected_native_reader(damaged):
    if importlib.util.find_spec("libparse") is not None:
        pytest.skip("host-only execution boundary: native reader is already installed")
    retained = Path(__file__).parent / "fixtures/d23_native_controls"
    text = (retained / "boundary_chained.v").read_text()
    library = retained / "semantic.lib"
    if damaged:
        text = text.replace(".CLK(tck)", ".CLK(clk)", 1)
        with pytest.raises(ValueError, match="boundary flop does not use direct authorized scan clock"):
            scan._native_clock_controls(text, library, _intent())
    else:
        proof = scan._native_clock_controls(text, library, _intent())
        assert proof["functional_clock"] == "clk"
        assert proof["scan_clock"] == "tck"
        assert proof["functional_value"] == 0 and proof["scan_value"] == 1
        assert [role["kind"] for role in proof["flop_roles"].values()] == ["input", "dff", "dff", "output"]


def test_host_clock_proof_stages_bytes_without_binding_the_source_namespace(tmp_path, monkeypatch):
    if importlib.util.find_spec("libparse") is not None:
        pytest.skip("host-only execution boundary: native reader is already installed")
    import hashlib
    import json
    import librelane_contract as native

    source = Path("/etc/hosts")
    if not source.is_file():
        pytest.skip("requires the host configuration namespace for capture-only control")
    retained = Path(__file__).parent / "fixtures/d23_native_controls"
    text = (retained / "boundary_chained.v").read_text()
    captured = []

    def capture_without_launch(argv, **kwargs):
        staged = Path(argv[-3])
        request = Path(argv[-4])
        mounts = [argv[i + 1] for i, value in enumerate(argv) if value == "-v"]
        captured.append({"input": str(staged), "request": str(request), "mounts": mounts,
                         "bytes_equal": staged.read_bytes() == source.read_bytes(),
                         "sha256": hashlib.sha256(staged.read_bytes()).hexdigest(),
                         "image": argv[argv.index("--entrypoint") + 2]})
        raise RuntimeError("capture-only native launch withheld")

    monkeypatch.setattr(native, "run_container", capture_without_launch)
    with pytest.raises(ValueError, match="capture-only native launch withheld"):
        scan._native_clock_controls(text, source, _intent())
    (tmp_path / "captured.json").write_text(json.dumps(captured, indent=2))
    assert len(captured) == 1
    row = captured[0]
    assert row["bytes_equal"]
    assert row["image"] == scan._fatpg.docker_image()
    assert not any(Path(mount.split(":")[1]) in (source.parent, Path("/"))
                   for mount in row["mounts"]), row
    assert Path(row["input"]).parent == Path(row["request"]).parent
    assert Path(row["input"]) != source
