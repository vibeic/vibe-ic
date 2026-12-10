"""Every consumer that stages an authored functional bench on a scan-inserted netlist binds the declared scan ports.

A functional bench written before scan insertion never names scan_enable / scan_in. Left unconnected on the
post-DFT netlist they float: the scan muxes read X (Step 77), the SDF INTERCONNECTs that start at them have no
net (Steps 75 and 96), and a shipped pattern is refused (Step 98). The consumers below are the ones that run an
authored bench on a post-DFT netlist; an RTL consumer needs none, because the RTL has no scan ports."""
import json
import re
from pathlib import Path

import pytest

PROGRAMS = Path(__file__).resolve().parents[1]


def _docs(project, values):
    docs = project / "phase1" / "generated_docs"
    docs.mkdir(parents=True)
    (docs / "L20_DFT_SCAN_TOPOLOGY.json").write_text(json.dumps(
        {"fields": {"test_mode": {"functional_values": values}}}))


def test_declared_functional_values_keeps_only_levels_a_bench_can_tie(tmp_path):
    from sdf_gate_sim import declared_functional_values
    _docs(tmp_path, {"scan_enable": 0, "test_mode": 1, "pad": "x", "wide": 2, "flag": True})
    assert declared_functional_values(tmp_path) == {"scan_enable": 0, "test_mode": 1}


def test_declared_functional_values_is_empty_without_the_declaration(tmp_path):
    from sdf_gate_sim import declared_functional_values
    assert declared_functional_values(tmp_path) == {}
    _docs(tmp_path / "other", {})
    assert declared_functional_values(tmp_path / "other") == {}


@pytest.mark.parametrize("program, binding", [
    ("flow_activity.py", "declared_functional_values"),
    ("flow_native_verification.py", "declared_functional_values"),
    ("flow_native_verification.py", "connect_undriven_inputs"),
    ("ate_pattern_replay.py", "undriven_input_levels"),
])
def test_post_dft_bench_consumers_bind_the_declared_ports(program, binding):
    assert re.search(r"\b" + binding + r"\b", (PROGRAMS / program).read_text()), (program, binding)
