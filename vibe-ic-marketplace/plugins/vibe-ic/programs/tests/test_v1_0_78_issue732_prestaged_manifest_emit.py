"""ORGANIC #732 — auto-emit SOURCE_MANIFEST.json on the PRE-STAGED-vendor-RTL
catalog-glue path.

Historically the pre-staged vendor branch waived to catalog-glue without the
manifest read by L9 pin consistency. Today rtl_gen consumes supplied build
sources directly; the same keystone must be present on that path, never on a
non-reused project.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

_PROGRAMS = Path(__file__).resolve().parents[1]
if str(_PROGRAMS) not in sys.path:
    sys.path.insert(0, str(_PROGRAMS))

import design_one_shot_runner as R  # noqa: E402


_VENDOR_AES_SV = """\
module aes_core (
  input        clk_i,
  input        rst_ni,
  output       alert_n_o
);
endmodule
"""

_VENDOR_TLUL_V = """\
module tlul_adapter_reg (input clk_i, input rst_ni);
endmodule
"""


def _make_prestaged_project(root: Path) -> Path:
    """A reused-IP project with input/vendor_rtl/ populated (the pre-staged
    catalog-glue path) — no manifest yet."""
    vd = root / "input" / "vendor_rtl"
    (vd / "aes").mkdir(parents=True, exist_ok=True)
    (vd / "tlul").mkdir(parents=True, exist_ok=True)
    (vd / "aes" / "aes_core.sv").write_text(_VENDOR_AES_SV)
    (vd / "tlul" / "tlul_adapter_reg.v").write_text(_VENDOR_TLUL_V)
    return root


# ── (a) the RTL owner stages the vendor sources and emits the keystone ────


def test_a_step_rtl_gen_emits_on_prestaged_waive(tmp_path):
    proj = _make_prestaged_project(tmp_path)
    res = R.step_rtl_gen(proj, "digital_cmd_driven")
    assert res.status == "PASS", res
    rtl_dir = proj / "phase2/stage1/rtl"
    mf = json.loads((rtl_dir / "SOURCE_MANIFEST.json").read_text())
    assert mf["reused_ip"] is True
    assert mf["build_rtl_provided"] is True
    assert mf["generated_by"] == "phase2_runner_consume"
    assert mf["staged_from_input"] == [
        "input/vendor_rtl/aes/aes_core.sv", "input/vendor_rtl/tlul/tlul_adapter_reg.v",
    ]
    assert set(mf["ip_list"]) == {"aes_core", "tlul_adapter_reg"}
    for source in mf["staged_from_input"]:
        matching = [Path(p) for p in res.output_files if Path(p).name == Path(source).name]
        assert len(matching) == 1
        assert matching[0].is_relative_to(rtl_dir)
        assert matching[0].read_bytes() == (proj / source).read_bytes()


# ── (b) MERGE: a pre-existing hand-authored manifest survives ───────────────


# ── (c) §4.05 NO-LEAK: non-reused / no-vendor_rtl project gets NO manifest ──




def test_c_noleak_step_rtl_gen_non_reused_no_manifest(tmp_path):
    """§4.05 through the runner: step_rtl_gen on a non-reused project (no
    vendor_rtl) does NOT emit a manifest and does NOT report
    source_manifest_emitted."""
    res = R.step_rtl_gen(tmp_path, "digital_cmd_driven")
    # No vendor RTL → falls through past the pre-staged branch (here it WAIVES
    # to spec-to-rtl after the catalog query). Either way: no manifest.
    assert "source_manifest_emitted" not in res.extras
    assert not (tmp_path / "phase2" / "stage1" / "rtl"
                / "SOURCE_MANIFEST.json").exists()


# ── (d) the emitted manifest makes load_source_manifest() return non-None ──


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))


# ── ORGANIC (GAP-E2E-8) — EMPTY reconciliation scaffold in the auto-manifest ──
# The minimal auto-manifest carried no renamed_interfaces / flattened_buses, so a
# REUSED-IP whose genuine interface differs from the L9 doc abstraction (SERV's
# split SRAM ports) hit an l9_rtl_pin_consistency completion-audit FAIL with
# nothing to reconcile against. The auto-manifest now emits the two keys as EMPTY
# lists + a note. §4.05 NO-LEAK: an EMPTY scaffold reconciles ZERO ports, so the
# gate verdict is byte-for-byte UNCHANGED (a real mismatch still FAILs).
