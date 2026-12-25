#!/usr/bin/env python3
"""Separate finite behavioral model development diagnostic.

The current product has no trusted independent reviewer receipt producer.
Source/request/review integrity is validated, but never mistaken for authority.
No canonical or product acceptance may be inferred from this diagnostic.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import uuid

SCHEMA = "vibeic.simulation_model.delivery.v1"
IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*\Z")
IMAGE = re.compile(r"[^\s]+@sha256:[0-9a-f]{64}\Z")
NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]*\.(?:v|sv|vh|svh)\Z")


def digest(data):
    return hashlib.sha256(data).hexdigest()

def load_json(raw):
    def unique(pairs):
        d = {}
        for k, v in pairs:
            if k in d:
                raise ValueError("duplicate JSON field")
            d[k] = v
        return d
    return json.loads(raw, object_pairs_hook=unique)

def deny_link_path(path):
    path=Path(path).absolute()
    if ".." in path.parts or any(p.is_symlink() for p in (path,*path.parents)):
        raise ValueError("symlink or traversal in model task path")
    return path

def read_file(path):
    path=deny_link_path(path)
    if not path.is_file():
        raise ValueError(f"not a regular input: {path}")
    return path.read_bytes()

def positive_int(n):
    return type(n) is int and 0 < n <= 10**12

def validate_request(source, request, *, image, model_scope=None):
    """Validate one exact original model-only request, before any authoring."""
    if set(request) != {"schema", "target", "hardware_qualification", "source_sha256",
                        "scope_excerpt", "horizon_ps", "model_top", "challenge_top", "image"}:
        raise ValueError("invalid typed requester fields")
    if (request["schema"] != SCHEMA or request["target"] != "simulation_model"
            or request["hardware_qualification"] != "not_requested"
            or request["source_sha256"] != digest(source)
            or not positive_int(request["horizon_ps"])
            or not IMAGE.fullmatch(request["image"])):
        raise ValueError("invalid scope, source, finite horizon or image")
    for key in ("model_top", "challenge_top"):
        if not IDENT.fullmatch(request[key]) or request[key] == "vibeic_time_observer":
            raise ValueError("invalid top")
    if request["image"] != image:
        raise ValueError("native tool image not approved by operator")
    # Reuse the ordinary source-owned physical-delivery floor. A model-only
    # declaration cannot erase a hardware delivery the original source already
    # requests. The live reviewer still owns the full semantic scope judgment.
    from task_nature_route import prompt_delivery_requirements
    original_delivery = prompt_delivery_requirements(source.decode("utf-8"))
    if (original_delivery.get("minimum_target")
            or original_delivery.get("status") == "CONFLICT"):
        raise ValueError("original source requires physical delivery, not model-only scope")
    # The same explicit source contract forbids model-only downgrade of a
    # direct synthesis/FPGA obligation. Limit this textual refusal to clear
    # affirmative requests; unusual or ambiguous language stays subject to
    # the actual full-source coordinator and independent review.
    hardware_request = re.compile(
        r"(?i)\b(?:must|shall|required to|need to|has to)\s+(?:be\s+)?(?:synthesi[sz](?:e|able|ed)|run synthesis)\b|"
        r"\b(?:also\s+)?(?:run|perform)\s+synthesis\b|"
        r"^\s*(?:also\s+|then\s+)?synthesi[sz]e\b|"
        r"\b(?:write|generate|provide|deliver|implement|create)\s+(?:an?\s+)?synthesi[sz]able\s+(?:RTL|Verilog|SystemVerilog|implementation|design|circuit)\b|"
        r"\b(?:implement|deploy|program|map)\b[^,]{0,40}\bFPGA\b")
    # A negation belongs to its own obligation, not an entire sentence.
    # In particular "do not use FPGA, but generate synthesizable RTL"
    # still contains an affirmative hardware obligation.
    for clause in re.split(r"(?i)[.;,\n。；，]|\b(?:but|however|yet|nevertheless|instead)\b",
                           source.decode("utf-8")):
        for match in hardware_request.finditer(clause):
            prefix = clause[:match.start()]
            if re.search(r"(?i)\b(?:do not|don't|not|never|without|no need to)\s*(?:(?:ever|also)\s+)?$", prefix):
                continue
            raise ValueError("original source explicitly requests synthesis or FPGA delivery")
    if request["model_top"] == request["challenge_top"]:
        raise ValueError("distinct model and challenge required")
    excerpt = request["scope_excerpt"]
    if not isinstance(excerpt, str) or not excerpt.strip() or source.count(excerpt.encode()) != 1:
        raise ValueError("missing or ambiguous scope excerpt")
    # The exact excerpt must positively request simulation-only delivery,
    # not merely quote arbitrary hardware source text. This initial
    # text-only entry is conservative; unfamiliar or ambiguous phrasing
    # remains with the live coordinator for clarification, never hardware
    # downgrade. Full-source semantic review remains indispensable.
    model_phrase = re.compile(
        r"(?i)\bsimulation[ -]+only\b[^.;]{0,100}\b(model|testbench)\b|"
        r"\bonly\b[^.;]{0,100}\bsimulation\s+model\b|"
        r"\bsimulation\s+model\b[^.;]{0,40}\bonly\b|"
        r"\bnon[ -]+synthesizable\b[^.;]{0,100}\b(model|testbench)\b|"
        r"\b(model|testbench)\b[^.;]{0,100}\bnon[ -]+synthesizable\b|"
        r"(?:僅|只|純)(?:供|用於|提供|做)?(?:模擬|仿真)|(?:模擬|仿真)(?:專用|限定|僅用)|(?:不可|非)(?:綜合|合成)(?:之|的)?(?:模型|測試平台)")
    def negated_model(text, match):
        # The prefix belongs to this model phrase, not a separate
        # clause denying synthesis or hardware delivery.
        prefix = re.split(r"(?i)[.;,\n。；，]|\b(?:but|however|yet|nevertheless|instead)\b",
                          text[:match.start()])[-1]
        return re.search(
            r"(?i)\b(?:do not|don't|must not|shall not|should not|never)\s+"
            r"(?:(?:provide|deliver|generate|create|write|return|make|use|produce|offer)\s+)?"
            r"(?:(?:just|only|a|an|the)\s+)*$|"
            r"\b(?:not|no|without)\s+(?:(?:just|only|a|an|the|such)\s+)*$|"
            r"(?:不要|不得|並非|不是)(?:提供|製作|產生|交付|使用)?(?:一個|一份)?$",
            prefix)
    # Standalone admission keeps its explicit lexical scope requirement.
    # The canonical coordinator already validates a genuine source-only AI
    # route against exact original excerpts and seals that same admission.
    # It may establish explicit non-synthesizable timed behavior semantically,
    # not by guessing missing clock text or requiring one literal phrase.
    # This context is not a new identity or evidence token: the caller must
    # validate its existing route, and this native program remains diagnostic.
    canonical_model = (isinstance(model_scope,dict)
                       and model_scope.get("delivery_target")=="simulation_model"
                       and model_scope.get("requested_evidence")=="simulation_model_behavior"
                       and model_scope.get("model_request")==request)
    if ((not canonical_model and
         not any(not negated_model(excerpt, match) for match in model_phrase.finditer(excerpt)))
            or any(negated_model(source.decode("utf-8"), match)
                   for match in model_phrase.finditer(source.decode("utf-8")))):
        raise ValueError("original excerpt does not explicitly request simulation-only delivery")
    return request

def admit(task, *, image, model_scope=None):
    task = deny_link_path(task).resolve()
    raw = read_file(task/"request.json")
    request = load_json(raw)
    review_raw = read_file(task/"review.json")
    review = load_json(review_raw)
    source = read_file(task/"source.txt")
    validate_request(source, request, image=image, model_scope=model_scope)
    if set(review) != {"schema", "request_sha256", "scope_decision", "source_sha256",
                       "coverage_decision", "obligations", "negative_control_reason", "files"}:
        raise ValueError("invalid typed reviewer fields")
    if (review["schema"] != SCHEMA or review["request_sha256"] != digest(raw)
            or review["source_sha256"] != digest(source)
            or review["scope_decision"] != "explicit_simulation_model_only_no_hardware_obligations"
            or review["coverage_decision"] != "finite_horizon_challenges_cover_obligations"
            or not isinstance(review["negative_control_reason"], str)
            or not review["negative_control_reason"].strip()):
        raise ValueError("scope or challenge review not authorized")
    obligations = review["obligations"]
    if not isinstance(obligations, list) or not obligations:
        raise ValueError("require source-bound obligations")
    for o in obligations:
        if (set(o) != {"source_excerpt", "challenge_observation", "witness"}
                or not all(isinstance(o[k], str) and o[k].strip() for k in o)
                or source.count(o["source_excerpt"].encode()) != 1
                or not IDENT.fullmatch(o["witness"])):
            raise ValueError("unbound obligation")
    witnesses = [o["witness"] for o in obligations]
    if len(set(witnesses)) != len(witnesses):
        raise ValueError("duplicate observation witness")
    files = {}
    if set(review["files"]) != {"model", "negative", "challenge"}:
        raise ValueError("missing reviewed file group")
    for group, members in review["files"].items():
        if not isinstance(members, dict) or not members:
            raise ValueError("invalid reviewed file group")
        for name, sha in members.items():
            if not NAME.fullmatch(name) or name == "vibeic_time_observer.sv":
                raise ValueError("invalid manifest filename")
            data = read_file(task/group/name)
            if digest(data) != sha:
                raise ValueError("changed model or challenge")
            files[(group,name)] = data
    if review["files"]["model"] == review["files"]["negative"]:
        raise ValueError("negative control must differ")
    if set(review["files"]["model"]) != set(review["files"]["negative"]):
        raise ValueError("negative control must use the same file names")
    import route_decision
    payload = route_decision.build_semantic_payload(source.decode(),
        requested_evidence="simulation_model_behavior",delivery_target="simulation_model")
    return request, review, files, source, raw, review_raw, payload

def active_dut(compiled, challenge, model):
    """Require native elaborated model module under the chosen challenge root."""
    scopes = {}
    for line in compiled.splitlines():
        m = re.match(rb'^(S_\w+) \.scope (\w+), "[^"]*" "([^"]*)"[^;]*;', line)
        if not m:
            continue
        parent = re.search(rb', (S_\w+);$',line)
        scopes[m[1]] = (m[2],m[3],parent[1] if parent else None)
    for key,(kind,name,parent) in scopes.items():
        if kind != b"module" or name != model.encode():
            continue
        visited=set()
        while parent in scopes and parent not in visited:
            visited.add(parent)
            pk,pn,parent=scopes[parent]
            if pk==b"module" and pn==challenge.encode() and parent is None:
                return True
    return False

def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)

def _stage_inputs(stage, files, observer):
    """Prepare only fresh scratch copies for the capability-restricted bind.

    Container processes need not have the host owner's UID or DAC override.
    Their read-only mount needs searchable directories and readable files even
    when the caller uses umask 077. The enclosing TemporaryDirectory is private
    on the host; neither original inputs nor persisted receipts are changed.
    """
    stage.mkdir()
    stage.chmod(0o755)
    for group in ("model", "negative", "challenge"):
        directory = stage / group
        directory.mkdir()
        directory.chmod(0o755)
    for (group, name), data in files.items():
        path = stage / group / name
        path.write_bytes(data)
        path.chmod(0o644)
    path = stage / "vibeic_time_observer.sv"
    path.write_bytes(observer)
    path.chmod(0o644)


def run(task, result, *, image, cpus=None, memory=None, observe=None, model_scope=None):
    request, review, files, source, raw, review_raw, payload = admit(task, image=image, model_scope=model_scope)
    result = deny_link_path(result).resolve()
    # Separate namespace, no ordinary hardware phase or proof artifact.
    if result.name != "simulation-model-delivery" or result.exists():
        raise ValueError("new isolated simulation-model-delivery directory required")
    if set(result.parts) & {"phase2", "phase3", "reports", "rtl"}:
        raise ValueError("simulation-model outputs cannot enter hardware directories")
    result.mkdir(parents=True)
    for name,data in (("source.txt", source),("request.json", raw),("review.json",review_raw)):
        write(result/name,data)
    # Fresh per-invocation workspace; only signed manifest files enter simulator.
    for (group,name),data in files.items():
        write(result/"inputs"/group/name,data)
    horizon = request["horizon_ps"]
    observer = ('`timescale 1ps/1ps\nmodule vibeic_time_observer;\n'
                'final $display("VIBEIC_MODEL_OBSERVED_PS=%0t",$time);\n'
                f'initial begin #{horizon+1}; $fatal(1,"model proof exceeded declared horizon"); end\nendmodule\n')
    write(result/"inputs"/"vibeic_time_observer.sv",observer.encode())
    run_data = []
    elaborations = {}
    with tempfile.TemporaryDirectory() as t:
        stage = Path(t)/"inputs"; work = Path(t)/"work"; work.mkdir(); os.chmod(work,0o777)
        _stage_inputs(stage, files, observer.encode())
        docker = ["docker","run","--rm","--pull","never","--network","none","--read-only","--cap-drop","ALL",
                  "--security-opt","no-new-privileges","--pids-limit","128","--tmpfs","/tmp:rw,nosuid,nodev,size=128m",
                  "-v",f"{stage}:/inputs:ro","-v",f"{work}:/work:rw","-w","/work"]
        if cpus: docker += ["--cpuset-cpus",cpus]
        if memory: docker += ["--memory",memory,"--memory-swap",memory]
        docker += [request["image"]]
        def call(name, cmd, timeout=120):
            try:
                container_name = "vibeic-model-"+uuid.uuid4().hex
                p = subprocess.run([*docker[:3],"--name",container_name,*docker[3:],*cmd],
                                   capture_output=True,timeout=timeout)
                rc, log = p.returncode,p.stdout+p.stderr
            except subprocess.TimeoutExpired as e:
                subprocess.run(["docker","rm","-f",container_name],capture_output=True,timeout=20)
                rc, log = 124,(e.stdout or b"")+(e.stderr or b"")
            write(result/f"{name}.log",log)
            run_data.append({"tool":name,"argv":cmd,"rc":rc,"log_sha256":digest(log)})
            return rc,log
        def sources(group):
            return [f"/inputs/{group}/{n}" for n in sorted(review["files"][group])
                    if n.endswith((".v",".sv"))]
        top=request["model_top"]; bench=request["challenge_top"]
        lint,_=call("timed-lint",["verilator","--lint-only","--timing","--Wall",
                                "-Wno-fatal","--top-module",top,"-I/inputs/model",*sources("model")])
        def simulate(group):
            rc,_=call(group+"-compile",["iverilog","-g2012","-I/inputs/"+group,
                          "-I/inputs/challenge","-s",bench,"-s","vibeic_time_observer",
                          "-o",group+".vvp",*sources(group),*sources("challenge"),
                          "/inputs/vibeic_time_observer.sv"])
            if rc: return rc,None,b""
            elaborated = (work/(group+".vvp")).read_bytes()
            hierarchy = active_dut(elaborated,bench,top)
            write(result/(group+"-elaboration.vvp"),elaborated)
            elaborations[group]=digest(elaborated)
            if not hierarchy: return rc,None,b""
            sim,log=call(group+"-run",["vvp",group+".vvp"])
            return rc,sim,log
        pc,pr,pl=simulate("model")
        nc,nr,nl=simulate("negative")
    marker = re.findall(rb"(?m)^VIBEIC_MODEL_OBSERVED_PS=(\d+)\s*$",pl)
    observations = re.findall(rb"(?m)^VIBEIC_MODEL_WITNESS=([A-Za-z_][A-Za-z0-9_$]*)\s*$",pl)
    expected = [o["witness"].encode() for o in review["obligations"]]
    accepted = (sorted(observations)==sorted(expected) and lint==pc==pr==nc==0 and nr==1 and
                b"FATAL:" in nl and b"exceeded declared horizon" not in nl and
                len(marker)==1 and int(marker[0])==horizon)
    receipt = {"schema":SCHEMA,"scope":"simulation_model_behavior",
               "status":"DIAGNOSTIC_PASS" if accepted else "DIAGNOSTIC_FAIL",
               "product_acceptance":"NOT_QUALIFIED",
               "authority":"TRUSTED_INDEPENDENT_REVIEW_PRODUCER_UNAVAILABLE",
               "hardware_qualification":"NOT_MEASURED","unbounded_behavior_proven":False,
               "finite_horizon_ps":horizon,"source_sha256":digest(source),
               "request_sha256":digest(raw),"review_sha256":digest(review_raw),
               "native_runs":run_data,"native_elaboration_sha256":elaborations,"image":request["image"],"semantic_payload_sha256":payload["semantic_payload_sha256"],
               "task_path_sha256":digest(str(Path(task).resolve()).encode()),
               "invocation_id":uuid.uuid4().hex}
    receipt_bytes = (json.dumps(receipt,indent=2)+"\n").encode()
    write(result/"model-behavior-receipt.json",receipt_bytes)
    if observe is not None:
        observe(raw, review_raw, receipt_bytes, receipt)
    return 0 if accepted else 1

def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("request_directory",type=Path)
    p.add_argument("output_directory",type=Path)
    p.add_argument("--image",required=True,help="operator-selected own immutable EDA image")
    p.add_argument("--cpus")
    p.add_argument("--memory")
    a=p.parse_args(argv)
    try:
        return run(a.request_directory,a.output_directory,image=a.image,cpus=a.cpus,memory=a.memory)
    except (OSError,ValueError,TypeError,KeyError,subprocess.SubprocessError) as e:
        p.exit(2,f"simulation model not qualified: {e}\n")

if __name__=="__main__":
    raise SystemExit(main())
