"""Preserve exact public source paths while mapping staged RTL once."""
import hashlib,json,pathlib,shutil,sys
import pytest
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
import benchmark_io_adapter as bio

ORIGINAL="module neutral(input a,output y);assign y=~a;endmodule\n"
CANDIDATE=ORIGINAL.replace("~a","a")
def sha(s):return hashlib.sha256(s.encode()).hexdigest()
def fixture(tmp_path,path,extra=None):
    p=tmp_path/'project'; rtl=p/'phase2/stage1/rtl';rtl.mkdir(parents=True)
    (rtl/'neutral.sv').write_text(CANDIDATE)
    report=p/'reports/orchestrator';report.mkdir(parents=True)
    (report/'phase2_one_shot.json').write_text(json.dumps({'steps':[{'name':'rtl_gen','status':'PASS','detail':'fixture'}]}))
    root=p/'input/public_original/files'; root.mkdir(parents=True)
    (root/path).parent.mkdir(parents=True,exist_ok=True);(root/path).write_text(ORIGINAL)
    if extra:
        (root/extra).parent.mkdir(parents=True,exist_ok=True);(root/extra).write_text(ORIGINAL)
    r={'schema':'vibeic.source_bounded_completion.v1',
       'preservation':{'schema':'vibeic.rtl_preservation_declaration.v1','sources':[{'path':path,'source_sha256':sha(ORIGINAL),'candidate_sha256':sha(CANDIDATE),'authorized_edit_regions':[],'preserved_executable_fragments':[{'quote':'module neutral(input a,output y)'}]}]},
       'elaboration_matrix':{'schema':'vibeic.public_elaboration_matrix.v1','source_path':path,'source_sha256':sha(ORIGINAL),'candidate_sha256':sha(CANDIDATE),'top':'neutral','supported_macros':[],'supported_parameters':[],'source_quotes':[],'configurations':[{'name':'default'}]}}
    return p,r

@pytest.mark.skipif(not shutil.which('iverilog'),reason='native compiler required')
@pytest.mark.parametrize('path',['neutral.sv','rtl/neutral.sv'])
def test_exact_public_path_reaches_native_matrix(tmp_path,path):
    p,c=fixture(tmp_path,path)
    r=bio.collect('rtllm','neutral',p,repair_contract=c,require_repair_contract=True)
    assert r['ok'],r.get('reason')
    assert r['repair_contract']['elaboration_matrix']['verdict']=='PASS'

def test_public_path_alias_collision_refused(tmp_path):
    p,c=fixture(tmp_path,'neutral.sv','rtl/neutral.sv')
    r=bio.collect('rtllm','neutral',p,repair_contract=c,require_repair_contract=True)
    assert not r['ok']
    assert any(x['code']=='SOURCE_PATH_COLLISION' for x in r['repair_contract']['findings'])

def test_no_basename_fallback(tmp_path):
    p,c=fixture(tmp_path,'subdir/neutral.sv')
    r=bio.collect('rtllm','neutral',p,repair_contract=c,require_repair_contract=True)
    assert not r['ok']
    assert any(x['code']=='SOURCE_PATH_INVALID' for x in r['repair_contract']['findings'])

def test_wrong_hash_refused(tmp_path):
    p,c=fixture(tmp_path,'rtl/neutral.sv')
    c['preservation']['sources'][0]['candidate_sha256']='0'*64
    r=bio.collect('rtllm','neutral',p,repair_contract=c,require_repair_contract=True)
    assert not r['ok']
    assert any(x['code']=='CANDIDATE_HASH_MISMATCH' for x in r['repair_contract']['findings'])
