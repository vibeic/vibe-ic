#!/usr/bin/env python3
"""Check exact current host-orchestrated evidence. Never grants product acceptance.

The command host must itself observe the authenticated requester and actual
distinct author's/reviewer's tool events. Hashes are integrity, not identity.
"""
import argparse
import json
from pathlib import Path
import re
import simulation_model_delivery as native

def verify(task, result, *, image, expected_request, expected_review,
           expected_receipt, expected_invocation):
    task=native.deny_link_path(task).resolve()
    result=native.deny_link_path(result).resolve()
    request,review,files,source,raw,review_raw,payload=native.admit(task,image=image)
    if native.digest(raw)!=expected_request or native.digest(review_raw)!=expected_review:
        raise ValueError("host-observed request or actual reviewer response differs")
    receipt_raw=native.read_file(result/"model-behavior-receipt.json")
    receipt=native.load_json(receipt_raw)
    if native.digest(receipt_raw)!=expected_receipt:
        raise ValueError("host-observed current native result differs")
    expected={
        "schema":native.SCHEMA,"scope":"simulation_model_behavior",
        "status":"DIAGNOSTIC_PASS","product_acceptance":"NOT_QUALIFIED",
        "hardware_qualification":"NOT_MEASURED","unbounded_behavior_proven":False,
        "source_sha256":native.digest(source),"request_sha256":expected_request,
        "review_sha256":expected_review,"image":image,
        "semantic_payload_sha256":payload["semantic_payload_sha256"],
        "task_path_sha256":native.digest(str(task).encode()),
        "invocation_id":expected_invocation,"finite_horizon_ps":request["horizon_ps"],
    }
    if any(receipt.get(k)!=v for k,v in expected.items()):
        raise ValueError("native scope, current invocation or source mismatches")
    expected_files={"source.txt":source,"request.json":raw,"review.json":review_raw}
    expected_files.update({f"inputs/{g}/{n}":v for (g,n),v in files.items()})
    for name,data in expected_files.items():
        if native.read_file(result/name)!=data:
            raise ValueError("native archived source or reviewed inputs changed")
    observer = native.read_file(result/"inputs/vibeic_time_observer.sv")
    required_observer = ('`timescale 1ps/1ps\nmodule vibeic_time_observer;\n'
                'final $display("VIBEIC_MODEL_OBSERVED_PS=%0t",$time);\n'
                f'initial begin #{request["horizon_ps"]+1}; $fatal(1,"model proof exceeded declared horizon"); end\nendmodule\n').encode()
    if observer!=required_observer:
        raise ValueError("native time observer changed")
    expected_rc={"timed-lint":0,"model-compile":0,"model-run":0,"negative-compile":0,"negative-run":1}
    runs=receipt["native_runs"]
    if not isinstance(runs,list) or len(runs)!=len(expected_rc):
        raise ValueError("wrong native execution population")
    def sources(group):
        return [f"/inputs/{group}/{n}" for n in sorted(review["files"][group]) if n.endswith((".v",".sv"))]
    expected_argv={"timed-lint":["verilator","--lint-only","--timing","--Wall","-Wno-fatal",
        "--top-module",request["model_top"],"-I/inputs/model",*sources("model")]}
    for group in ("model","negative"):
        expected_argv[group+"-compile"]=["iverilog","-g2012","-I/inputs/"+group,"-I/inputs/challenge",
            "-s",request["challenge_top"],"-s","vibeic_time_observer","-o",group+".vvp",
            *sources(group),*sources("challenge"),"/inputs/vibeic_time_observer.sv"]
        expected_argv[group+"-run"]=["vvp",group+".vvp"]
    logs={}
    for row in runs:
        tool=row["tool"]
        if tool not in expected_rc or tool in logs or row["rc"]!=expected_rc[tool] or row["argv"]!=expected_argv[tool]:
            raise ValueError("native tool status mismatches")
        log=native.read_file(result/(tool+".log"))
        if native.digest(log)!=row["log_sha256"]:
            raise ValueError("native log changed")
        logs[tool]=log
    for group in ("model","negative"):
        elaborated=native.read_file(result/(group+"-elaboration.vvp"))
        if (native.digest(elaborated)!=receipt["native_elaboration_sha256"].get(group)
            or not native.active_dut(elaborated,request["challenge_top"],request["model_top"])):
            raise ValueError("native active DUT missing")
    permitted=set(expected_files)|{"inputs/vibeic_time_observer.sv","model-behavior-receipt.json",
       "model-elaboration.vvp","negative-elaboration.vvp"}|{k+".log" for k in logs}
    actual=set()
    for p in result.rglob("*"):
        native.deny_link_path(p)
        if p.is_file(): actual.add(str(p.relative_to(result)))
    if actual!=permitted:
        raise ValueError("foreign/missing model deliverable artifact")
    observed=re.findall(rb"(?m)^VIBEIC_MODEL_OBSERVED_PS=(\d+)\s*$",logs["model-run"])
    witnesses=re.findall(rb"(?m)^VIBEIC_MODEL_WITNESS=([A-Za-z_][A-Za-z0-9_$]*)\s*$",logs["model-run"])
    if (len(observed)!=1 or int(observed[0])!=request["horizon_ps"]
        or sorted(witnesses)!=sorted(o["witness"].encode() for o in review["obligations"])
        or b"FATAL:" not in logs["negative-run"] or b"exceeded declared horizon" in logs["negative-run"]):
        raise ValueError("current native observed horizon/witness/negative failure differs")
    return {"status":"INTEGRITY_MATCH_ONLY","product_acceptance":"NOT_QUALIFIED_BY_THIS_TOOL",
            "scope":"simulation_model_behavior","hardware_qualification":"NOT_MEASURED",
            "request_sha256":expected_request,"review_sha256":expected_review,
            "receipt_sha256":expected_receipt,"invocation_id":expected_invocation,
            "finite_horizon_ps":request["horizon_ps"]}

def benchmark_completion(task, result, *, source_path, image, expected_request,
                         expected_review, expected_receipt, expected_invocation):
    """Return exact single-file model bytes for a live host's format adapter.

    This is a transport operation, not benchmark acceptance. The command host
    must observe the author/reviewer events itself. No response file or
    hardware evidence is created; ordinary --score still validates its own
    evidence. Multi-file delivery requires the corresponding format adapter.
    """
    evidence = verify(task, result, image=image, expected_request=expected_request,
                      expected_review=expected_review, expected_receipt=expected_receipt,
                      expected_invocation=expected_invocation)
    result = native.deny_link_path(result).resolve()
    original = native.read_file(source_path)
    archive = native.read_file(result / "source.txt")
    review_bytes = native.read_file(result / "review.json")
    request_bytes = native.read_file(result / "request.json")
    if (original != archive or native.digest(review_bytes) != expected_review
            or native.digest(request_bytes) != expected_request):
        raise ValueError("staged original source or reviewed request differs")
    request = native.load_json(request_bytes)
    if native.digest(original) != request["source_sha256"]:
        raise ValueError("original source is not the reviewed source")
    manifest = native.load_json(review_bytes)["files"]["model"]
    if len(manifest) != 1:
        raise ValueError("model benchmark transport currently requires one HDL source file")
    name, expected_sha = next(iter(manifest.items()))
    if not native.NAME.fullmatch(name) or not name.endswith((".v", ".sv")):
        raise ValueError("model benchmark transport requires one .v or .sv source")
    model = native.read_file(result / "inputs" / "model" / name)
    if native.digest(model) != expected_sha:
        raise ValueError("native model bytes changed")
    return {**evidence, "completion": model.decode("utf-8")}


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("task",type=Path)
    p.add_argument("result",type=Path)
    for field in ("image","expected-request","expected-review","expected-receipt","expected-invocation"):
        p.add_argument("--"+field,required=True)
    p.add_argument("--benchmark-source",type=Path,
                   help="return exact reviewed single-file model text for an original staged prompt; diagnostic transport only")
    a=p.parse_args(argv)
    args = dict(image=a.image,expected_request=a.expected_request,
                expected_review=a.expected_review,expected_receipt=a.expected_receipt,
                expected_invocation=a.expected_invocation)
    try:
        evidence = (benchmark_completion(a.task,a.result,source_path=a.benchmark_source,**args)
                    if a.benchmark_source is not None else verify(a.task,a.result,**args))
        print(json.dumps(evidence,indent=2))
        return 0
    except (ValueError,TypeError,KeyError,OSError) as e:
        print("INTEGRITY_REJECTED:",e)
        return 1

if __name__=="__main__":
    raise SystemExit(main())
