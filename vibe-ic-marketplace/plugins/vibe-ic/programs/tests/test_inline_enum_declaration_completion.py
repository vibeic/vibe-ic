"""Bounded inline declaration prefix completion, never discard executable source."""
import json
import hashlib
from pathlib import Path
import pytest
import rtl_repair_contract as rc
import benchmark_dispatch as bd

HEADER = "module sampler(input clk,input d,output reg q);"
DECLARE = "typedef enum logic [1:0] {WAITING=2'b00, ACTIVE=2'b01} phase_t;\nphase_t phase;"
PROMPT = "Complete the sampled register.\n\x60\x60\x60systemverilog\n"+HEADER+"\n"+DECLARE+"\n// Complete implementation.\n\x60\x60\x60\n"
CANDIDATE = HEADER+"\n"+DECLARE+"\nalways @(posedge clk) q<=d;\nendmodule\n"

def test_inline_only_supported_for_functional_completion():
    assert rc.prompt_rtl_source_facts(PROMPT)['kind']=='UNSUPPORTED'
    facts=rc.prompt_rtl_source_facts(PROMPT,allow_declarations=True)
    assert facts['kind']=='HEADER_ONLY' and facts['declarations']==DECLARE

def contract_for(path,prompt=PROMPT):
    facts=rc.prompt_rtl_source_facts(prompt,allow_declarations=True)
    return {'schema':rc.SCHEMA_HEADER_COMPLETION,'candidate_path':path.name,
            'candidate_file_sha256':hashlib.sha256(path.read_bytes()).hexdigest(),
            'prompt_sha256':rc.sha256_text(prompt),
            'prompt_header_preservation':rc.prompt_header_preservation(facts)}

def test_native_consumer_preserves_prefix(tmp_path):
    p=tmp_path/'sampler.sv';p.write_text(CANDIDATE)
    c=contract_for(p)
    assert rc.validate_normal_repair_contract({}, {p.name:CANDIDATE}, c,candidate_path=p,
               requirement_sources={'input/phase1_prompt.md':PROMPT})['verdict']=='PASS'

@pytest.mark.parametrize('mutation',[
    lambda s:s.replace("WAITING=2'b00", "WAITING=2'b10"),
    lambda s:s.replace('phase_t phase;', ''),
    lambda s:s.replace('phase_t phase;', 'phase_t other;'),
    lambda s:s.replace('input d','input [1:0] d'),
    lambda s:s.replace(DECLARE, 'reg dummy;\n'+DECLARE),
])
def test_changed_or_removed_declaration_is_refused(tmp_path,mutation):
    p=tmp_path/'sampler.sv';p.write_text(mutation(CANDIDATE))
    assert rc.validate_header_completion(p,contract_for(p),PROMPT)['verdict']=='REFUSED'

@pytest.mark.parametrize('body',[
    DECLARE+'\nassign q=d;',
    DECLARE+'\nalways @(posedge clk) q<=d;',
    DECLARE+'\nmodule helper;',
    DECLARE+'\n\x60define VAL 1',
    'wire existing;'
])
def test_executable_or_unbounded_body_still_unsupported(body):
    p=PROMPT.replace(DECLARE,body)
    assert rc.prompt_rtl_source_facts(p,allow_declarations=True)['kind']=='UNSUPPORTED'

def test_changed_declaration_is_named_in_the_refusal(tmp_path):
    p=tmp_path/'sampler.sv';p.write_text(CANDIDATE.replace('phase_t phase;',''))
    finding,=rc.validate_header_completion(p,contract_for(p),PROMPT)['findings']
    assert finding['code']=='STRUCTURAL_PROMPT_HEADER_CHANGED' and DECLARE in finding['message']

def test_layout_and_comments_are_free(tmp_path):
    p=tmp_path/'sampler.sv'
    p.write_text(CANDIDATE.replace('phase_t phase;','// state\n  phase_t   phase ;'))
    assert rc.validate_header_completion(p,contract_for(p),PROMPT)['verdict']=='PASS'

from test_header_functional_completion import (make_task, header_record,
    functional_result, RIGHT, WRONG, HEADER as WAVE_HEADER)
from test_prompt_structural_repair_contract import native
import benchmark_io_adapter as bio

def test_real_functional_repair_same_native_failure_and_consumer(tmp_path,native):
    declaration = DECLARE + "\n"
    before=WRONG.replace(WAVE_HEADER,WAVE_HEADER+"\n"+declaration)
    after=RIGHT.replace(WAVE_HEADER,WAVE_HEADER+"\n"+declaration)
    task,_=make_task(tmp_path,native,extra_source=declaration,candidate=before)
    failure=bd._validate_ai_review(task)
    assert failure['status']=='REPAIR_REQUIRED' and failure['challenge_result']['status']=='FAIL', failure
    assert functional_result(task,after,failure['verified_challenge'],native,'inline-corrected')['status']=='PASS'
    path,record=header_record(task,failure['verified_challenge'],after)
    expected=bd._repair_contract_requirements(task,failure)['repair_contract']
    assert expected['schema']==rc.SCHEMA_HEADER_COMPLETION
    record['repair_contract']['prompt_header_preservation']=expected['prompt_header_preservation']
    path.write_text(json.dumps(record))
    accepted,reasons=bd._validate_repair_record(path,task,record['repaired_rtl_sha256'],failure['verified_challenge'])
    assert accepted is not None and not reasons,reasons
    got=bio.collect('rtllm',task['id'],Path(task['project']),supplied_rtl=True,
        repair_contract=record['repair_contract'],require_repair_contract=True)
    assert got['ok'],got
