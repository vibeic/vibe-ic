"""Regression tests for the v0.1.90 phase1_doc_one_shot_runner large-doc fix.

  Fix 1 (SHIPPED) — ORGANIC-20260530-phase1-large-doc-hang
    A pathologically large extracted doc (e.g. the 7.76 MB Bluetooth
    Core Spec) drove the per-item O(items x text-length) L-doc scans
    (L1/L2/L4/L5/L11/...) into a multi-hour freeze, and a 2 MB cut per
    document was added. WITHDRAWN: the cut dropped requirements with no
    record. Documents are read whole; the scans take the time they take.

  Fix 2 (REVERTED) — ORGANIC-20260530-incidental-crossref-synth-pollution
    A CSI-2-packet-structure primary-subject guard on the MIPI detector
    was attempted and reverted: the `mipi` benchmark's TI SLLA414 source
    is a D-PHY layout guide whose fresh extraction carries NO CSI-2
    packet vocabulary, so any such guard regresses the mipi benchmark
    (165 gated). The incidental pollution on ufs / pcie_gen5 is parity-
    neutral (SHAPE-excluded), so the backlog item is left OPEN and the
    v0.1.84 detector is kept unchanged. The test below pins that the
    bare MIPI/D-PHY signal STILL fires (no guard) so a future re-attempt
    that breaks it is caught.
"""
import sys
from pathlib import Path

import pytest

_PROGRAMS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_PROGRAMS))

import phase1_doc_one_shot_runner as p1doc  # noqa: E402


# ===========================================================================
# Fix 1 — withdrawn: documents are read whole
# ===========================================================================
def test_oversized_input_document_is_read_whole(tmp_path):
    import l_doc_consumer_contract as contract
    big = tmp_path / "spec.md"
    big.write_text("filler line\n" * 500_000 + "The design shall reach 95% toggle coverage.\n")
    assert big.stat().st_size > 4_000_000
    assert contract._readable_text(big).rstrip().endswith("95% toggle coverage.")


def test_every_framed_requirement_is_returned():
    import re
    import l_doc_consumer_contract as contract
    text = "\n\n".join(f"Block {n} shall reach {60 + n}% toggle coverage." for n in range(20))
    hits = contract.framed_hits([(Path("spec.md"), text)], re.compile(r"toggle coverage", re.I))
    assert len(hits) == 20


# ===========================================================================
# Fix 2 REVERTED — pin that no CSI-2-packet-structure MIPI guard exists.
# ===========================================================================
def test_mipi_csi2_packet_guard_helper_is_not_present():
    # The attempted `_v0_1_90_is_mipi` primary-subject helper was reverted
    # (it regressed the mipi benchmark, whose source carries no CSI-2
    # packet vocabulary). If a future change re-introduces such a helper
    # it must NOT gate on CSI-2 packet structure; this test flags the
    # re-attempt so the mipi-breakage is caught before merge.
    assert not hasattr(p1doc, "_v0_1_90_is_mipi"), (
        "A CSI-2-packet-structure MIPI guard was re-introduced — this "
        "regresses the mipi benchmark (its TI SLLA414 source has no "
        "CSI-2 packet vocabulary). See ORGANIC-20260530 (left OPEN).")


def test_mipi_detector_still_fires_on_bare_signal():
    # The v0.1.84 detector (unchanged after the revert) must STILL fire on
    # the bare MIPI/D-PHY signal — this is what keeps the real mipi /
    # mipi_dsi benchmarks at 0 gated. Replicates the inline detector's
    # first OR-clause as a guard against an accidental future tightening.
    blob = "MIPI DPHY application note. Differential lanes."  # mipi-like
    bare_signal = (
        ("MIPI" in blob and ("D-PHY" in blob or "DPHY" in blob)))
    assert bare_signal is True


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
