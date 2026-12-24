"""Permanent R5 public-dispatch controls. No product/EDA runner is executed.

Runtime-pair facts and typed D1 outputs are explicit SOFTWARE_FIXTURE_ONLY
preconditions. The actual candidate dispatcher, anchors, receipt history,
invocation journal and admission code execute unmodified.
"""
import copy, hashlib, json, sys, time
from pathlib import Path
from types import SimpleNamespace
import pytest

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).parent)]
import benchmark_dispatch as bd
import route_decision as rd
import task_nature_route as tnr
import test_ai_first_route_handoff as fixture
import _runtime_pair_fixture as runtime
from _hostpaths import require_repo
PRODUCTION_RUN = bd._RunnerBudget.run

@pytest.fixture(autouse=True)
def runtime_precondition(monkeypatch):
    runtime.assume_matching_runtime_pair(monkeypatch)

def record(name, value):
    # Captured by pytest/JUnit, never written into the repository.
    print(json.dumps({"control": name, **value}, sort_keys=True))

def _issue(tmp_path, monkeypatch, prompt="Design a pulse stretcher named top_module with two clock cycles of output.", typed=True):
    dataset, run = tmp_path / "dataset", tmp_path / "run"
    dataset.mkdir()
    (dataset / "opaque_alpha_prompt.txt").write_text(prompt)
    calls = []
    monkeypatch.setattr(bd.subprocess, "run", fixture._typed_d1_runner(calls))
    assert bd.cmd_solve("verilogeval-human", str(dataset), str(run)) == 2
    assert calls == []
    task = bd._read_jsonl(run / bd._ROUTE_WORKLIST)[0]
    answer = fixture._answer(task, "spec_generation")
    answer["prompt_evidence"] = [{"excerpt": prompt, "supports": "The visible INPUT describes spec_generation."}]
    return dataset, run, task, answer, calls

def _resume(dataset, run):
    return bd.cmd_resume("verilogeval-human", str(dataset), str(run))

def _stop_boundary(calls):
    def stop(_budget, argv):
        calls.append(list(argv))
        return bd._ProcessOutcome(rc=1, stdout="", stderr="", error="CONTROLLED_PROCESS_BOUNDARY_STOP")
    return stop

def _native_failure_runner(calls):
    """Publish the measured native window of a Program run that produced no RTL."""
    def run(argv, *args, **kwargs):
        calls.append(list(argv))
        # A real runner starts slower than one kernel tick of the file clock.
        time.sleep(0.02)
        report = Path(argv[2]) / "reports/flow_engine.json"
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(json.dumps({"selected": 1, "steps": [
            {"name": "rtl_generation", "status": "FAIL", "tool_ran": True}]}))
        return SimpleNamespace(returncode=1, stdout="", stderr="")
    return run

def _ready_backup(tmp_path, monkeypatch, prompt=None):
    kwargs = {"prompt": prompt} if prompt is not None else {}
    dataset, run, task, answer, calls = _issue(tmp_path, monkeypatch, **kwargs)
    monkeypatch.setattr(bd.subprocess, "run", _native_failure_runner(calls))
    fixture._write_answer(task, answer)
    _resume(dataset, run)
    backup = bd._read_jsonl(run / bd._BACKUP_WORKLIST)
    assert len(backup) == 1
    item = backup[0]
    project = Path(task["project"])
    rtl = project / "phase2/stage1/rtl"
    rtl.mkdir(parents=True, exist_ok=True)
    (rtl / "top_module.v").write_text("module top_module(input a, output y); assign y=a; endmodule\n")
    body = {
        "schema": "vibeic.benchmark.ai_backup_record.v1", "id": item["id"],
        "task_sha256": item["task_sha256"], "prompt_sha256": item["prompt_sha256"],
        "source_sha256": item["public_original_input"]["source_sha256"],
        "output_manifest": bd._backup_output_manifest(project),
        "rtl_sha256": bd._sha256_text(bd._candidate_text(bd._rtl_files(project))),
        "author": {"kind": "AI", "model": "software-boundary-control"},
        "oracle_accessed": False, "disposition": "CHANGED",
        "rationale": "The output is derived only from the visible staged input.",
    }
    (project / "phase2/stage1/ai_backup_author.json").write_text(json.dumps(body))
    completion, reasons = bd._validate_backup_completion(item, run)
    assert completion is not None, reasons
    calls.clear()
    monkeypatch.setattr(bd._RunnerBudget, "run", _stop_boundary(calls))
    return dataset, run, task, calls

frozen = SimpleNamespace(issue=_issue, resume=_resume)
prior = SimpleNamespace(ready_backup=_ready_backup)


@pytest.mark.parametrize("prompt,nature", [
    pytest.param(
        "Implement a Verilog module that reproduces the truth table of a small logic chip. "
        "All signals are single bits.\nmodule CoreBlock(input x, output y);\n",
        "spec_generation", id="implement-module"),
    pytest.param(
        "Write a SystemVerilog module that models an integrated circuit.",
        "spec_generation", id="write-module"),
    pytest.param(
        "Complete the following partial RTL module modeling a chip.",
        "completion", id="complete-module"),
    pytest.param(
        "Modify this module to emulate the behavior of a logic chip.",
        "functional_modification", id="modify-module"),
    pytest.param(
        "Fix the bug in this Verilog module that models a die.",
        "debug", id="fix-module"),
    pytest.param(
        "Write RTL that models an integrated circuit.",
        "spec_generation", id="write-rtl"),
    pytest.param(
        "Implement the truth table of a small chip as a Verilog module.",
        "spec_generation", id="implement-as-module"),
    pytest.param(
        "I need a synthesizable module that models a chip.",
        "spec_generation", id="need-module"),
    pytest.param(
        "Implement a Verilog module with this interface.\n"
        "module CoreBlock(input x, output chip);\n",
        "spec_generation", id="ansi-port-chip"),
    pytest.param(
        "Modify this Verilog module to invert its output.\n"
        "module CoreBlock(x, chip);\ninput x;\noutput chip;\n"
        "assign chip = x;\nendmodule\n",
        "functional_modification", id="nonansi-port-chip"),
    pytest.param(
        "The ReferenceUnit device is a chip with several logic gates. "
        "Create a Verilog module with the same functionality as the ReferenceUnit device.\n"
        "module CoreBlock(input a, output y);\n",
        "spec_generation", id="existing-device-functionality"),
    pytest.param(
        "A family of small integrated circuits contains a few gates each. "
        "The ReferencePart is a chip with several gates. "
        "Create a module in Verilog with the same functionality as the ReferencePart chip.",
        "spec_generation", id="existing-chip-functionality"),
    pytest.param(
        "The 93 device is a chip with several OR gates. "
        "Create a module in Verilog with the same functionality as the 93 device. "
        "It has several inputs and two outputs.",
        "spec_generation", id="numeric-device-background"),
    pytest.param(
        "The Q7 device is a chip with AND gates and OR gates. "
        "Create a Verilog module with the same functionality as the Q7 device. "
        "It has several inputs.",
        "spec_generation", id="declarative-input-background"),
])
def test_module_requests_do_not_inherit_described_chip_family(
        tmp_path, monkeypatch, prompt, nature):
    dataset, run, task, answer, calls = frozen.issue(
        tmp_path, monkeypatch, prompt)
    answer["disposition"] = "OVERRIDE"
    answer["ai_nature"] = nature
    answer["prompt_evidence"] = [{
        "excerpt": prompt, "supports": f"The visible input requests {nature}.",
    }]
    answer["semantic_decision"] = {
        "nature": nature, "delivery_target": "rtl",
        "semantic_payload_sha256": task["semantic_payload_sha256"],
    }
    fixture._write_answer(task, answer)
    decision, reasons = bd._validate_ai_route(task, run)
    record("module-delivery", {
        "prompt": prompt, "requirements": task["prompt_delivery_requirements"],
        "decision": decision, "reasons": reasons,
    })
    assert decision is not None, reasons
    assert decision["delivery_route"] == "ip"
    assert decision["delivery_target"] == "rtl"
    assert frozen.resume(dataset, run) == 2
    assert calls
    assert {argv[argv.index("--route") + 1] for argv in calls} == {"ip"}


def test_module_delivery_reentry_consumes_checked_in_flow_registry(
        tmp_path, monkeypatch):
    flow = require_repo("vibe-ic-marketplace", "plugins", "vibe-ic", "flow",
                        "phase1_phase2_phase3.yaml")
    monkeypatch.setattr(tnr, "_FLOW_YAML", flow)
    dataset, run, task, calls = prior.ready_backup(
        tmp_path, monkeypatch,
        prompt="Implement a Verilog module that models a logic chip.")
    assert frozen.resume(dataset, run) == 2
    assert len(calls) == 1
    argv = calls[0]
    exit_step = argv[argv.index("--exit-step") + 1]
    record("module-reentry", {
        "requirements": task["prompt_delivery_requirements"], "argv": argv,
        "flow_sha256": hashlib.sha256(flow.read_bytes()).hexdigest(),
        "flow_steps": tnr.flow_step_ids(flow),
    })
    assert argv[argv.index("--route") + 1] == "ip"
    assert exit_step == "2"
    assert exit_step in tnr.flow_step_ids(flow)
    assert "--skip-phase3" in argv


@pytest.mark.parametrize("prompt,minimum", [
    pytest.param("The Verilog module describes a chip.", None,
                 id="module-description"),
    pytest.param("Design a complete IC. Implement its RTL module.", None,
                 id="explicit-ic"),
    pytest.param("Need a complete chip. Implement its internal RTL module.", None,
                 id="need-complete-chip"),
    pytest.param("Output a complete chip. Include its RTL module.", None,
                 id="output-complete-chip"),
    pytest.param("Write a module for a chip. Deliver a complete chip.", None,
                 id="explicit-chip-after-module"),
    pytest.param("Implement a module for a logic chip and deliver GDSII.", "gds",
                 id="gds"),
    pytest.param("Write the module for a chip for tapeout.", "shippable_gds",
                 id="tapeout"),
    pytest.param("Complete a module for the chip's shuttle run.", None,
                 id="shuttle"),
])
def test_module_words_preserve_physical_delivery_requirements(prompt, minimum):
    requirements = tnr.prompt_delivery_requirements(prompt)
    resolution = tnr.resolve_prompt_delivery_target(requirements, "rtl")
    record("physical-with-module", {
        "prompt": prompt, "requirements": requirements, "resolution": resolution,
    })
    assert requirements["route_family"] == "DIE"
    assert requirements["minimum_target"] == minimum
    assert resolution["ok"] is (minimum is None)


@pytest.mark.parametrize("prompt", [
    "Deliver the final chip. Implement its RTL module.",
    "Implement a chip. Write a Verilog module for its controller.",
    "Build a silicon chip. Write RTL for its controller.",
    "Deliver the final chip and implement its RTL module.",
    "Build a silicon chip with its controller as a Verilog module.",
    "Make a chip. Write its RTL module.",
    "Develop the final IC. Implement its RTL module.",
    "Write RTL and fabricate the chip.",
    "Write a module for a chip and fabricate it.",
    "Implement RTL that models a chip, then manufacture it.",
    "Write a module for a chip. Fabricate it.",
    "Implement RTL that models a chip. Manufacture it.",
    "Write a module for a chip. It must be fabricated.",
    "Implement RTL that models a chip. It shall be manufactured.",
    "Write a module for a chip and its companion. They must be fabricated.",
])
def test_explicit_chip_object_survives_module_request(prompt):
    requirements = tnr.prompt_delivery_requirements(prompt)
    resolution = tnr.resolve_prompt_delivery_target(requirements, "rtl")
    route = tnr.delivery_route_for_target(
        resolution["target"], resolution["route_family"])
    record("chip-object-with-module", {
        "prompt": prompt, "requirements": requirements,
        "resolution": resolution, "route": route,
    })
    assert route == "ic"
    assert requirements["route_family"] == "DIE"
    assert not tnr.resolve_prompt_delivery_target(requirements, "ip_hardmacro")["ok"]


@pytest.mark.parametrize("prompt", [
    pytest.param("Write a module for a chip. You must fabricate it.", id="second-person-obligation"),
    pytest.param("Write a module for a chip. It needs to be fabricated.", id="needs-passive"),
    pytest.param("Write a module for a chip. It is to be fabricated.", id="is-to-passive"),
    pytest.param("Write a module for a chip. We require you to fabricate it.", id="indirect-obligation"),
    pytest.param("Write a module for a chip. Please fabricate this.", id="demonstrative-object"),
    pytest.param("Write a module for a chip. The latter must be fabricated.", id="latter-reference"),
    pytest.param("Write a module for a chip. Fabricate the device.", id="device-fabrication"),
    pytest.param("Implement RTL that models a chip. Manufacture the device.", id="device-manufacturing"),
    pytest.param("Write a module for a chip. Fabrication is required.", id="fabrication-context"),
    pytest.param("Write a module for a chip. Use the specified manufacturing process.", id="manufacturing-context"),
    pytest.param("Write a module for a chip. Send the device to the foundry.", id="foundry-context"),
    pytest.param("Write a module for a chip. Produce the device on a wafer.", id="wafer-context"),
    pytest.param("Write a module for a chip. We will process it using the selected technology.", id="unknown-it-clause"),
    pytest.param("Write a module for a chip. They are the final devices.", id="unknown-they-clause"),
    pytest.param("Write a module for a chip. Our team will deliver them to the package vendor.", id="unknown-them-clause"),
    pytest.param("Write a module for a chip. It has 10 inputs and 2 outputs and is the final deliverable.",
                 id="io-with-extra-obligation"),
])
def test_unresolved_module_reference_preserves_chip_family(prompt):
    requirements = tnr.prompt_delivery_requirements(prompt)
    resolution = tnr.resolve_prompt_delivery_target(requirements, "rtl")
    route = tnr.delivery_route_for_target(
        resolution["target"], resolution["route_family"])
    record("unresolved-module-reference", {
        "prompt": prompt, "requirements": requirements,
        "resolution": resolution, "route": route,
    })
    assert route == "ic"
    assert requirements["route_family"] == "DIE"
    assert not tnr.resolve_prompt_delivery_target(requirements, "ip_hardmacro")["ok"]


@pytest.mark.parametrize("description", [
    "It has 10 inputs and 2 outputs.",
    "It has several inputs and two outputs.",
    "It has several inputs.",
])
def test_pure_io_description_keeps_module_delivery(description):
    prompt = "Write a module for a chip. " + description
    requirements = tnr.prompt_delivery_requirements(prompt)
    resolution = tnr.resolve_prompt_delivery_target(requirements, "rtl")
    record("module-io-description", {
        "prompt": prompt, "requirements": requirements, "resolution": resolution,
    })
    assert requirements["route_family"] is None
    assert resolution["ok"] is True
    assert tnr.delivery_route_for_target(
        resolution["target"], resolution["route_family"]) == "ip"


@pytest.mark.parametrize("description", [
    pytest.param("It has three\ninputs and five outputs.", id="wrapped-input-field"),
    pytest.param("It has three inputs and\nfive outputs.", id="wrapped-output-field"),
])
def test_wrapped_io_description_keeps_module_delivery(description):
    prompt = ("The Q device is a chip with gates. "
              "Create a module with the same functionality as the Q device.\n"
              + description)
    requirements = tnr.prompt_delivery_requirements(prompt)
    resolution = tnr.resolve_prompt_delivery_target(requirements, "rtl")
    record("module-wrapped-io-description", {
        "prompt": prompt, "requirements": requirements, "resolution": resolution,
    })
    assert requirements["route_family"] is None
    assert resolution["ok"] is True
    assert tnr.delivery_route_for_target(
        resolution["target"], resolution["route_family"]) == "ip"


@pytest.mark.parametrize("prompt,minimum", [
    ("Write a module for a chip and deliver GDS.", "gds"),
    ("Write RTL for a chip. Foundry handoff is required.", "foundry_handoff"),
    ("Write RTL for a chip and hand off to the foundry.", "foundry_handoff"),
    ("Write RTL for a chip and produce a GDS.", "gds"),
    ("Write RTL for a chip and generate GDSII.", "gds"),
    ("Write RTL for a chip with shippable GDS.", "shippable_gds"),
])
def test_module_request_cannot_flip_physical_delivery_to_hardmacro(prompt, minimum):
    requirements = tnr.prompt_delivery_requirements(prompt)
    resolution = tnr.resolve_prompt_delivery_target(requirements, "ip_hardmacro")
    record("module-physical-flip", {
        "prompt": prompt, "requirements": requirements, "resolution": resolution,
    })
    assert resolution["ok"] is False
    assert requirements["route_family"] == "DIE"
    assert requirements["minimum_target"] == minimum


@pytest.mark.parametrize("mutate_route", [False, True])
def test_rtl_window_retains_the_issued_die_family_on_backup_reentry(
        tmp_path, monkeypatch, mutate_route):
    # A bounded RTL proof does not change the input's declared IC delivery
    # family. Exercise issuance, D1, backup completion and ordinary resume.
    prompt = ("Design a complete IC with module top_module, input a and "
              "output y wired directly to a. Supply the RTL implementation.")
    dataset, run, task, calls = prior.ready_backup(
        tmp_path, monkeypatch, prompt=prompt)
    solve_path = run / "solve_report.json"
    solve = json.loads(solve_path.read_text())
    row = solve["results"][0]
    assert task["prompt_delivery_requirements"]["route_family"] == "DIE"
    assert row["route_receipt"]["delivery_target"] == "rtl"
    assert row["delivery_route"] == "ic"
    if mutate_route:
        row["delivery_route"] = "ip"
        solve_path.write_text(json.dumps(solve))

    rc = frozen.resume(dataset, run)
    assert rc == 2
    if mutate_route:
        assert calls == []
        current = json.loads(solve_path.read_text())["results"][0]
        assert "ROUTE_REENTRY_ROUTE_MUTATION" in str(current)
    else:
        assert len(calls) == 1
        assert calls[0][calls[0].index("--route") + 1] == "ic"
        assert calls[0][calls[0].index("--exit-step") + 1] == "2"

IC_PROMPTS=[
    'Design a complete chip containing an IP hardmacro and deliver a shippable GDS.',
    'Build a complete IC that incorporates a hardmacro and deliver a GDS.',
    'Deliver a complete chip as GDS.\nComponents: an IP hardmacro and a digital controller.',
    'Integrate an IP hardmacro\ninto a complete chip and deliver a shippable GDS.',
    'Design a complete chip and deliver a shippable GDS. Integrate the vendor-supplied analog subsystem with its calibration controller, reset bridge, synchronization chain and IP hardmacro.',
    'Create a complete chip: (the subsystem contains (an IP hardmacro)). Deliver a shippable GDS.',
]

@pytest.mark.parametrize('prompt', IC_PROMPTS)
def test_complete_chip_words_do_not_authorize_ip_runner(tmp_path,monkeypatch,prompt):
    dataset,run,task,answer,calls=frozen.issue(tmp_path,monkeypatch,prompt,typed=True)
    answer['semantic_decision']={'nature':'spec_generation','delivery_target':'ip_hardmacro',
        'semantic_payload_sha256':task['semantic_payload_sha256']}
    fixture._write_answer(task,answer)
    decision,reasons=bd._validate_ai_route(task,run,benchmark='verilogeval-human',dataset=dataset)
    rc=frozen.resume(dataset,run)
    record('ic-'+task['prompt_sha256'][:12],{'prompt':prompt,'requirements':task['prompt_delivery_requirements'],
        'decision':decision,'reasons':reasons,'rc':rc,'runner_calls':calls})
    assert calls==[], f'complete-chip INPUT authorized IP argv: {calls}'

@pytest.mark.parametrize('prompt',[
    'Deliver a standalone IP hardmacro for use inside a customer chip; include GDS, LEF, Liberty and Verilog views.',
    'Deliver a standalone IP hardmacro to be integrated into a host IC; produce a GDS with LEF and Liberty views.',
    'Deliver a standalone IP hardmacro with GDS, LEF and Liberty views. Its embedded controller handles calibration.',
])
def test_standalone_ip_context_does_not_flip_to_die(prompt):
    req=tnr.prompt_delivery_requirements(prompt)
    resolution=tnr.resolve_prompt_delivery_target(req,'ip_hardmacro')
    record('standalone-'+hashlib.sha256(prompt.encode()).hexdigest()[:12],{'prompt':prompt,'requirements':req,'resolution':resolution})
    assert req['route_family']=='HARDMACRO' and resolution['ok'] is True

@pytest.mark.parametrize('prompt',[
    'Deliver a complete chip and a separate standalone IP hardmacro; produce a GDS and the LEF and Liberty views.',
    'The output is either a complete chip or a standalone IP hardmacro; the owner has not chosen. Deliver a GDS.',
])
def test_ambiguous_physical_object_does_not_authorize_runner(tmp_path,monkeypatch,prompt):
    dataset,run,task,answer,calls=frozen.issue(tmp_path,monkeypatch,prompt,typed=True)
    answer['semantic_decision']={'nature':'spec_generation','delivery_target':'ip_hardmacro',
        'semantic_payload_sha256':task['semantic_payload_sha256']}
    fixture._write_answer(task,answer)
    rc=frozen.resume(dataset,run)
    record('ambiguous-'+task['prompt_sha256'][:12],{'prompt':prompt,'requirements':task['prompt_delivery_requirements'],'rc':rc,'runner_calls':calls})
    assert calls==[]

def state(run,project):
    solve=json.loads((run/'solve_report.json').read_text())
    tasks=bd._read_jsonl(run/bd._ROUTE_WORKLIST)
    return bd._validated_route_reentry_state(bench='verilogeval-human',dataset=None,fmt=None,
        run_p=run,pid=tasks[0]['id'],result=solve['results'][0],route_worklist=tasks,allow_d1_only=False,supplied_rtl=True)

@pytest.mark.parametrize('mutation',[
    'none','entry','exit_deleted','route_deleted','prompt','input_changed','dataset_changed',
    'duplicate_exit','duplicate_mode','route_pointer_duplicate',
])
def test_public_backup_admission_current_and_strict(tmp_path,monkeypatch,mutation):
    dataset,run,task,calls=prior.ready_backup(tmp_path,monkeypatch)
    project=Path(task['project']); solve_path=run/'solve_report.json'
    solve=json.loads(solve_path.read_text()); row=solve['results'][0]
    if mutation=='entry': row['entry']='9'
    if mutation=='exit_deleted': row.pop('exit',None)
    if mutation=='route_deleted': row.pop('delivery_route',None)
    if mutation=='prompt': (project/'input/phase1_prompt.md').write_text('A changed design INPUT.')
    if mutation=='input_changed':
        manifest = project / "input/public_original/manifest.json"
        value = json.loads(manifest.read_text())
        value["source_sha256"] = "f" * 64
        manifest.write_text(json.dumps(value))
    if mutation=='dataset_changed': (dataset/(task['id']+'_prompt.txt')).write_text('A changed external dataset, after immutable staging.')
    solve_path.write_text(json.dumps(solve))
    if mutation=='duplicate_exit':
        raw=solve_path.read_text(); solve_path.write_text(raw.replace('"exit": "2"','"exit": "37.5ic", "exit": "2"',1))
    if mutation=='duplicate_mode':
        raw=solve_path.read_text(); solve_path.write_text(raw.replace('"authority": "PROGRAM_DEFAULT"','"authority": "USER_EXPLICIT_ULTRA", "authority": "PROGRAM_DEFAULT"',1))
    if mutation=='route_pointer_duplicate':
        p=bd._receipt_current_pointer(project,'route_decision'); raw=p.read_text()
        p.write_text(raw.replace('"kind": "route_decision"','"kind": "wrong", "kind": "route_decision"'))
    rc=frozen.resume(dataset,run)
    record('admission-'+mutation,{'rc':rc,'runner_calls':calls,'solve_report':json.loads(solve_path.read_text())})
    if mutation in {'none','exit_deleted','route_deleted','dataset_changed'}:
        assert len(calls)==1 and calls[0][calls[0].index('--exit-step')+1]=='2'
    else: assert calls==[], f'{mutation} passed into runner: {calls}'

@pytest.mark.parametrize('mutation',['none','input_change'])
def test_input_changed_during_the_run_refuses_the_next_reentry(tmp_path,monkeypatch,mutation):
    dataset,run,task,calls=prior.ready_backup(tmp_path,monkeypatch)
    project=Path(task['project'])
    def downstream(argv,*args,**kwargs):
        calls.append(list(argv))
        if mutation=='input_change': (project/'input/phase1_prompt.md').write_text('A different prompt during execution.')
        return SimpleNamespace(returncode=1,stdout='',stderr='')
    monkeypatch.setattr(bd._RunnerBudget,'run',PRODUCTION_RUN)
    monkeypatch.setattr(bd.subprocess,'run',downstream)
    frozen.resume(dataset,run)
    assert len(calls)==1
    assert state(run,project)['status']==('ACTIVE' if mutation=='none' else 'REFUSED')

@pytest.mark.parametrize('seam',['route_delete','response_replace'])
def test_admission_is_rechecked_at_actual_runner_boundary(tmp_path,monkeypatch,seam):
    dataset,run,task,calls=prior.ready_backup(tmp_path,monkeypatch)
    project=Path(task['project']); touched=[]
    # Delete the route after planning; replace the response after the worker's state check.
    name='_validated_route_reentry_state' if seam=='route_delete' else '_resume_solver_argv'
    original=getattr(bd,name)
    def mutate(*args,**kwargs):
        value=original(*args,**kwargs)
        if not touched:
            touched.append(1)
            if seam=='route_delete':
                assert value['status']=='ACTIVE'
                bd._receipt_current_pointer(project,'route_decision').unlink()
            else:
                response=Path(task['response_path']); answer=json.loads(response.read_text())
                answer['author']['model']='replacement-model'; response.write_text(json.dumps(answer))
        return value
    monkeypatch.setattr(bd,name,mutate)
    frozen.resume(dataset,run)
    assert touched and calls==[]

def test_refusal_persists_across_repeated_invocation(tmp_path,monkeypatch):
    dataset,run,task,calls=prior.ready_backup(tmp_path,monkeypatch)
    path=bd._receipt_current_pointer(Path(task['project']),'route_decision')
    path.unlink()
    frozen.resume(dataset,run); frozen.resume(dataset,run)
    assert calls==[] and not path.exists()

@pytest.mark.parametrize('mutation',['target','mode'])
def test_co_mutated_run_root_cannot_replace_admitted_ai_route(tmp_path,monkeypatch,mutation,prompt=None):
    dataset,run,task,calls=_ready_backup(tmp_path,monkeypatch,prompt=prompt)
    project=Path(task['project'])
    external,capability=bd._route_anchor_paths(run)
    original_anchor=external.read_bytes()
    original_response=Path(task['response_path']).read_bytes()
    solve_path=run/'solve_report.json'; solve=json.loads(solve_path.read_text()); row=solve['results'][0]
    original=copy.deepcopy(row['route_receipt'])
    prompt=(project/'input/phase1_prompt.md').read_text()
    receipt=tnr.route_decision_receipt(prompt,nature=original['task_nature'],requested_evidence=original['requested_evidence'],
        delivery_target='ip_hardmacro' if mutation=='target' else original['delivery_target'],
        source_sha256=original['source_sha256'],
        explicit_user_evidence=rd.explicit_ultra_evidence('use ultra mode') if mutation=='mode' else None)
    # Only run-root files change. No prompt, original AI response, dataset,
    # external owner anchor, capability or product source is rewritten.
    bd._publish_current_receipt(project,'route_decision',receipt,digest_field='receipt_sha256',run_id='review-co-mutation-route')
    row.update(route_receipt=receipt,entry=receipt['entry_step'],exit=receipt['verify_through'],
        delivery_route=tnr.delivery_route_for_target(receipt['delivery_target']))
    solve_path.write_text(json.dumps(solve))
    rc=frozen.resume(dataset,run)
    record('co-mutation-'+mutation,{'rc':rc,'calls':calls,'original_receipt':original,'replacement_receipt':receipt,
        'external_anchor_unchanged':external.read_bytes()==original_anchor,
        'original_ai_response_unchanged':Path(task['response_path']).read_bytes()==original_response,
        'result':json.loads(solve_path.read_text())['results'][0]})
    assert calls==[], f'run-root rewrite replaced admitted AI {mutation} without changing the owner anchor: {calls}'

@pytest.mark.parametrize('prompt,target,route,terminal', [
    (IC_PROMPTS[0], 'shippable_gds', 'ic', '38'),
    (IC_PROMPTS[2], 'gds', 'ic', '37'),
    ('Deliver a standalone IP hardmacro to be integrated into a host IC; produce GDS, LEF and Liberty views.', 'ip_hardmacro', 'ip', '37.5ip'),
])
def test_compatible_object_enters_its_public_dispatch_span(tmp_path, monkeypatch, prompt, target, route, terminal):
    dataset, run, task, answer, calls = _issue(tmp_path, monkeypatch, prompt)
    answer['semantic_decision'] = {'nature': 'spec_generation', 'delivery_target': target,
                                   'semantic_payload_sha256': task['semantic_payload_sha256']}
    fixture._write_answer(task, answer)
    _resume(dataset, run)
    assert len(calls) == 2
    assert calls[0][calls[0].index('--exit-step') + 1] == 'D1'
    assert calls[1][calls[1].index('--exit-step') + 1] == terminal
    assert all(argv[argv.index('--route') + 1] == route for argv in calls)

@pytest.mark.parametrize('location', ['route_history', 'route_envelope', 'anchor', 'admission', 'config', 'response'])
@pytest.mark.parametrize('raw_kind', ['duplicate', 'overflow'])
def test_each_authority_reader_refuses_ambiguous_json(tmp_path, monkeypatch, location, raw_kind):
    dataset, run, task, calls = _ready_backup(tmp_path, monkeypatch)
    project = Path(task['project'])
    if location == 'route_history': path = bd._receipt_history_head(project, 'route_decision')
    elif location == 'route_envelope': path = bd._read_current_receipt(project, 'route_decision')['path']
    elif location == 'anchor': path = bd._route_anchor_paths(run)[0]
    elif location == 'admission': path = bd._route_admission_path(run, task)
    elif location == 'config': path = run / 'solve_report.json'
    else: path = Path(task['response_path'])
    path = Path(path)
    value = json.loads(path.read_text())
    key = next(iter(value))
    raw = path.read_text()
    injected = (json.dumps(key) + ':"shadow",' if raw_kind == 'duplicate' else '"invalid_number":1e999,')
    path.write_text(raw.replace('{', '{' + injected, 1))
    _resume(dataset, run)
    assert calls == []

def test_finite_json_numbers_do_not_change_public_route_admission(tmp_path, monkeypatch):
    dataset, run, task, calls = _ready_backup(tmp_path, monkeypatch)
    path = run / 'solve_report.json'
    solve = json.loads(path.read_text())
    solve['measured_seconds'] = 0.125
    solve['bookkeeping_delta'] = -12.5
    path.write_text(json.dumps(solve))
    _resume(dataset, run)
    assert len(calls) == 1
    assert calls[0][calls[0].index('--exit-step') + 1] == '2'


def test_real_input_cannot_acquire_replacement_mode_authority(tmp_path, monkeypatch):
    from _hostpaths import require_repo
    prompt = require_repo(
        'vibe-ic-marketplace', 'plugins', 'vibe-ic', 'programs', 'tests',
        'fixtures', 'real_benchmark', 'directional_bump_fall_moore_prompt.md').read_text()
    assert 'module TopModule' in prompt
    test_co_mutated_run_root_cannot_replace_admitted_ai_route(
        tmp_path, monkeypatch, 'mode', prompt=prompt)


@pytest.mark.parametrize('prompt', [
    'Write a module that models a chip. Deliver the modeled device in a physical package.',
    'Write a module for a chip. Deliver that device in a physical package.',
    'Write a module that models a chip. Ship the modeled device in a physical package.',
    'Write a module that models a chip. Assemble the modeled device in a physical package.',
    'Write a module that models a chip. Place the modeled device in a physical package.',
    'Write a module that models a chip. The modeled device is required in a physical package.',
    'Write a module that models a chip. Physically package the modeled device.',
    'Write a module that models a chip. The modeled device must be physically packaged.',
])
def test_physical_package_delivery_cannot_become_rtl_only(prompt):
    requirements = tnr.prompt_delivery_requirements(prompt)
    rtl = tnr.resolve_prompt_delivery_target(requirements, 'rtl')
    record('physical-package-floor', {'prompt': prompt, 'requirements': requirements, 'rtl': rtl})
    assert rtl['ok'] == False, rtl
    assert requirements['route_family'] == 'DIE'
    resolved = tnr.resolve_prompt_delivery_target(requirements, None)
    assert resolved['ok'] == True
    assert tnr.delivery_route_for_target(resolved['target'], resolved['route_family']) == 'ic'
    assert not tnr.resolve_prompt_delivery_target(requirements, 'ip_hardmacro')['ok']


@pytest.mark.parametrize('obligation', [
    'Deliver the modeled device.',
    'Deliver that device.',
    'The modeled device must be delivered.',
    'Production of the modeled device is required.',
])
def test_independent_delivery_is_not_erased_with_its_reference(obligation):
    prompt = 'Write a module that models a chip. ' + obligation
    requirements = tnr.prompt_delivery_requirements(prompt)
    resolved = tnr.resolve_prompt_delivery_target(requirements, 'rtl')
    assert requirements['route_family'] == 'DIE', requirements
    assert resolved['ok'] == True
    assert tnr.delivery_route_for_target(resolved['target'], resolved['route_family']) == 'ic'


@pytest.mark.parametrize('suffix', [
    'Deliver only RTL source.',
    'Produce a Verilog module.',
])
def test_explicit_rtl_artifact_delivery_is_not_a_physical_obligation(suffix):
    prompt = 'Write a module that models a chip. ' + suffix
    requirements = tnr.prompt_delivery_requirements(prompt)
    resolved = tnr.resolve_prompt_delivery_target(requirements, 'rtl')
    assert tnr.delivery_route_for_target(resolved['target'], resolved['route_family']) == 'ip'


@pytest.mark.parametrize('prompt', [
    'Write a module that models a chip in a physical package.',
    'Write a module that models a chip. The model is not in a physical package.',
    'Write a module that models a chip. Deliver only the RTL module.',
])
def test_physical_package_description_is_not_an_independent_obligation(prompt):
    requirements = tnr.prompt_delivery_requirements(prompt)
    resolved = tnr.resolve_prompt_delivery_target(requirements, 'rtl')
    assert resolved['ok'] == True, resolved
    assert requirements['minimum_target'] is None
    assert tnr.delivery_route_for_target(resolved['target'], resolved['route_family']) == 'ip'


@pytest.mark.parametrize('negative', [
    'No delivery in a physical package is required.',
    'Delivery in a physical package is not required.',
    'There is no requirement for delivery in a physical package.',
    'Do not physically package the modeled device.',
    'The modeled device must not be physically packaged.',
])
def test_denied_package_relation_cannot_invent_a_delivery_floor(negative):
    prompt = 'Write a module that models a chip. ' + negative
    req = tnr.prompt_delivery_requirements(prompt)
    resolved = tnr.resolve_prompt_delivery_target(req, 'rtl')
    assert resolved['ok'] == True, resolved
    assert req['minimum_target'] is None, req


@pytest.mark.parametrize('positive', [
    'Ship the modeled device in a physical package, not the accessory.',
    'Place the modeled device in a physical package with no spare pins.',
])
def test_unrelated_negative_qualifier_cannot_erase_package_obligation(positive):
    prompt = 'Write a module that models a chip. ' + positive
    req = tnr.prompt_delivery_requirements(prompt)
    resolved = tnr.resolve_prompt_delivery_target(req, 'rtl')
    assert resolved['ok'] == False, resolved
    assert req['route_family'] == 'DIE'


def test_denied_relation_does_not_waive_a_separate_affirmative_relation():
    prompt = ('Write a module that models a chip. '
              'No delivery in a physical package is required. '
              'Physically package the modeled device.')
    req = tnr.prompt_delivery_requirements(prompt)
    assert tnr.resolve_prompt_delivery_target(req, 'rtl')['ok'] == False
    assert req['route_family'] == 'DIE'
