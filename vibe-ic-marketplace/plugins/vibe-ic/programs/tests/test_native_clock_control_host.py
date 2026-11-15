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
