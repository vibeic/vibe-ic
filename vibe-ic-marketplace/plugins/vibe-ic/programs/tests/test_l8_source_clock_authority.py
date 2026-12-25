"""Neutral complete source clock declarations and actual SDC consumer."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys

import pytest

PROGRAMS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROGRAMS))
import l8_doc_clock_freq_synth as producer
import sdc_gen


def project(tmp_path, source):
    docs=tmp_path/"input/docs"; docs.mkdir(parents=True)
    gd=tmp_path/"phase1/generated_docs"; gd.mkdir(parents=True)
    path=docs/"requirements.md"; path.write_text(source)
    l8={"clock_mhz":None,"clocks":[{"name":"sample_clk","source_pin":"sample_clk","direction":"input"}],
        "clock_domains":[{"name":"sample_clk","source_pin":"sample_clk","direction":"input","role":"master"}]}
    for name in ("L8_RTL_CONSTANTS","L8_TIMING_WAVEFORM"):
        (gd/f"{name}.json").write_text(json.dumps(l8))
    (gd/"L9_INTEGRATION_SPEC.json").write_text(json.dumps({"top_module":"dut","top_module_pins":[
        {"name":"sample_clk","mode":"input"},{"name":"data_i","mode":"input"},{"name":"data_o","mode":"output"}]}))
    return path,gd


def apply(tmp_path, source):
    path,gd=project(tmp_path,source)
    result=producer.derive(tmp_path)
    producer._apply(tmp_path,result)
    l8=json.loads((gd/"L8_TIMING_WAVEFORM.json").read_text())
    return path,result,l8


@pytest.mark.parametrize("source",[
    "sample_clk clock period is 32 ns.\n",
    "sample_clk: The clock period is 32 ns for physical implementation.\n",
    "# Clock specifications\n\n| Clock | Target | Unit | Note |\n|---|---|---|---|\n| sample_clk | 31.25 | MHz | sampling clock |\n",
])
def test_complete_target_reaches_actual_sdc(tmp_path,source):
    path,result,l8=apply(tmp_path,source)
    assert result["verdict"]=="DERIVED"
    assert l8["clock_mhz"]==pytest.approx(31.25)
    assert sdc_gen._clock_mhz_from_l8_domains(l8)==pytest.approx(31.25)
    rec=l8["clock_domains"][0]
    assert rec["freq_evidence"]["physical_target_status"]=="DECLARED"
    evidence=rec["freq_evidence"]["occurrences"][0]
    assert evidence["source_sha256"]==hashlib.sha256(path.read_bytes()).hexdigest()
    lo,hi=evidence["source_span"]
    assert source[lo:hi]==evidence["quote"]
    run=subprocess.run([sys.executable,str(PROGRAMS/"sdc_gen.py"),str(tmp_path),"--top","dut","--force"],capture_output=True,text=True)
    assert run.returncode==0,run.stdout+run.stderr
    assert "create_clock -name sample_clk -period 32 " in (tmp_path/"phase2/stage1/fpga/dut.sdc").read_text()


@pytest.mark.parametrize("source",[
    "When calibration is enabled, sample_clk clock period is 32 ns.\n",
    "Unlike the requirement, sample_clk clock period is 32 ns.\n",
    "In the obsolete revision, sample_clk clock period is 32 ns.\n",
    "sample_clk clock period is not 32 ns.\n",
    "sample_clk clock period is 32 ns only in diagnostic mode.\n",
    "sample_clk clock period is 32 ns until reset.\n",
    "During standby:\n\nsample_clk clock period is 32 ns.\n",
    "## Standby operation\n\nsample_clk clock period is 32 ns.\n",
    "During startup:\nsample_clk clock period is 32 ns.\n",
    "| Clock | Rate | Context |\n|---|---|---|\n| sample_clk | 31.25 MHz | only in diagnostic mode |\n",
    "| Clock | Rate | Note |\n|---|---|---|\n| sample_clk | 31.25 MHz | only in diagnostic mode |\n",
    "| Clock | Rate | Note |\n|---|---|---|\n| sample_clk | 31.25 MHz minimum | sampling clock |\n",
    "During startup:\n\n| Clock | Rate | Note |\n|---|---|---|\n| sample_clk | 31.25 MHz | sampling clock |\n",
    "## Standby operation\n\n| Clock | Rate | Note |\n|---|---|---|\n| sample_clk | 31.25 MHz | sampling clock |\n",
    "unknown_clk clock period is 32 ns.\n",
])
def test_non_authoritative_target_never_becomes_l8_physical_period(tmp_path,source):
    _,res,l8=apply(tmp_path,source)
    assert not res["bindings"]
    assert l8.get("clock_mhz") is None
    assert sdc_gen._clock_mhz_from_l8_domains(l8) is None
    assert "freq_evidence" not in l8["clock_domains"][0]


def test_repeated_independent_source_spans_retained(tmp_path):
    source="sample_clk clock period is 32 ns.\nsample_clk clock period is 32 ns.\n"
    path,res,l8=apply(tmp_path,source)
    occurrences=l8["clock_domains"][0]["freq_evidence"]["occurrences"]
    assert [x["line"] for x in occurrences]==[1,2]
    assert len({tuple(x["source_span"]) for x in occurrences})==2
    for occurrence in occurrences:
        lo,hi=occurrence["source_span"]
        assert source[lo:hi]==occurrence["quote"]
    assert len(l8["extraction_evidence"]["input/docs/requirements.md"])==2


def test_conflicting_complete_source_targets_stay_unbound(tmp_path):
    _,res,l8=apply(tmp_path,"sample_clk clock period is 32 ns.\nsample_clk clock period is 40 ns.\n")
    assert res["verdict"]=="AMBIGUOUS_NOT_BOUND"
    assert not res["bindings"] and sdc_gen._clock_mhz_from_l8_domains(l8) is None
    assert len(res["ambiguous_rows"][0]["occurrences"])==2


def test_distinct_same_stem_source_documents_not_silently_deduped(tmp_path):
    path,gd=project(tmp_path,"sample_clk clock period is 32 ns.\n")
    other=path.parent/"nested";other.mkdir()
    (other/path.name).write_text("sample_clk clock period is 40 ns.\n")
    result=producer.derive(tmp_path)
    assert result["verdict"]=="AMBIGUOUS_NOT_BOUND" and not result["bindings"]


@pytest.mark.parametrize("source",[
    "During startup:\n\n## Clock specifications\n\nsample_clk clock period is 32 ns.\n",
    "During startup:\n\n## Clock specifications\n\n| Clock | Rate | Note |\n|---|---|---|\n| sample_clk | 31.25 MHz | sampling clock |\n",
    "sample*\x60_clk clock period is 32 ns.\n",
    "| Clock | Rate | Note |\n|---|---|---|\n| sample_clk | 31.25 MHz | sampling clock (unknown_clk) |\n",
])
def test_context_and_identifier_authority_cannot_be_stripped(tmp_path,source):
    _,res,l8=apply(tmp_path,source)
    assert not res["bindings"]
    assert sdc_gen._clock_mhz_from_l8_domains(l8) is None


def test_staged_copy_cannot_override_available_original(tmp_path):
    path,gd=project(tmp_path,"sample_clk clock period is 32 ns.\n")
    staged=tmp_path/"phase1/input_doc";staged.mkdir()
    (staged/"requirements.txt").write_text("sample_clk clock period is 40 ns.\n")
    result=producer.derive(tmp_path)
    assert result["verdict"]=="DERIVED" and result["bindings"][0]["period_ns"]==32
    assert result["documents_scanned"]==1


def test_negated_table_note_cannot_authorize_target(tmp_path):
    _,res,l8=apply(tmp_path,"| Clock | Rate | Note |\n|---|---|---|\n| sample_clk | 31.25 MHz | not clock |\n")
    assert not res["bindings"] and sdc_gen._clock_mhz_from_l8_domains(l8) is None


def test_existing_default_disclosure_is_assumed_not_design_proof(tmp_path):
    import clock_target_provenance as provenance
    _,res,l8=apply(tmp_path,"When calibration is enabled, sample_clk clock period is 32 ns.\n")
    assert not res["bindings"] and l8["clock_mhz"] is None
    report=provenance.resolve(tmp_path,applied_period_ns=20.0)
    assert report["assumed"] and report["tier"]==provenance.PLUGIN_DEFAULT_TIER
    assert report["period_ns"]==20.0


@pytest.mark.parametrize("source",[
    "| Clock | Rate | Note |\n|---|---|---|\n| unknown_clk | 31.25 MHz | sampling clock (sample_clk) |\n",
    "| Signal | Rate | Note |\n|---|---|---|\n| _sample_clk_ | 31.25 MHz | sampling clock |\n",
])
def test_explicit_port_identity_cannot_be_replaced_or_trimmed(tmp_path,source):
    _,res,l8=apply(tmp_path,source)
    assert not res["bindings"] and sdc_gen._clock_mhz_from_l8_domains(l8) is None
