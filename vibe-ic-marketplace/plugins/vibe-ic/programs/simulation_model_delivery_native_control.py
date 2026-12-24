"""Portable neutral native control: resources are selected by the caller."""
import json,os,sys
from pathlib import Path
def resource_options(environ=None, affinity=None):
    """Use explicit limits or the first CPU in the executing process's affinity."""
    environ = os.environ if environ is None else environ
    cpus = environ.get("VIBEIC_SIMULATION_MODEL_TEST_CPUS")
    if not cpus:
        if affinity is None and hasattr(os,"sched_getaffinity"):
            affinity = os.sched_getaffinity(0)
        if affinity:
            cpus = str(min(affinity))
    return {"cpus":cpus or None,
            "memory":environ.get("VIBEIC_SIMULATION_MODEL_TEST_MEMORY") or None}

def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    sys.path.insert(0,argv[0])
    import simulation_model_delivery as m
    base=Path(argv[1]); image=argv[2]
    resources=resource_options()
    source=b'Deliver only a simulation model. No hardware qualification is requested. Output starts low; at 13ns becomes high for 8ns; remains low throughout the 200ns observation horizon.'
    model='''`timescale 1ns/1ps
module transient_probe(output reg pulse=0);
initial begin #13 pulse=1; #8 pulse=0; end
endmodule
'''
    negative=model.replace('#13 pulse=1; #8 pulse=0;', '#13 pulse=1; #8 pulse=0; #130 pulse=1; #1 pulse=0;')
    challenge='''`timescale 1ns/1ps
module challenge;
wire p; transient_probe d(.pulse(p));
reg observed=0;
initial begin
 #0.001; if(p!==0) $fatal(1,"initial");
 @(posedge p); if(p!==1 || $realtime!=13) $fatal(1,"start or high level");
 @(negedge p); if(p!==0 || $realtime!=21) $fatal(1,"width or low level"); observed=1;
end
always @(posedge p) if($realtime>13) $fatal(1,"late pulse");
initial begin #200; if(p!==0 || !observed) $fatal(1,"missing or wrong event"); $display("VIBEIC_MODEL_WITNESS=timed_pulse"); $finish; end
endmodule
'''
    def task_make(name, candidate=model, scope='simulation_model',decision='explicit_simulation_model_only_no_hardware_obligations', hardware='not_requested'):
        task=base/name; task.mkdir(exist_ok=True)
        (task/'source.txt').write_bytes(source)
        req={'schema':m.SCHEMA,'target':scope,'hardware_qualification':hardware,'source_sha256':m.digest(source),
             'scope_excerpt':'Deliver only a simulation model.','horizon_ps':200000,
             'model_top':'transient_probe','challenge_top':'challenge','image':image}
        (task/'request.json').write_text(json.dumps(req))

        files={}
        for group,filename,data in [('model','transient_probe.v',candidate),('negative','transient_probe.v',negative),('challenge','challenge.sv',challenge)]:
            m.write(task/group/filename,data.encode()); files[group]={filename:m.digest(data.encode())}
        review={'schema':m.SCHEMA,'request_sha256':m.digest((task/'request.json').read_bytes()),'source_sha256':m.digest(source),
                'scope_decision':decision,'coverage_decision':'finite_horizon_challenges_cover_obligations',
                'obligations':[{'source_excerpt':'Output starts low; at 13ns becomes high for 8ns; remains low throughout the 200ns observation horizon.','challenge_observation':'initial state, 13ns rise, 21ns fall and any late pulse until 200ns','witness':'timed_pulse'}],
                'negative_control_reason':'late pulse at 151ns would pass a shorter challenge; fails same 200ns test','files':files}
        (task/'review.json').write_text(json.dumps(review))
        return task
    task=task_make('positive')
    assert m.admit(task,image=image)
    for n,scope,decision,hw in [('hardware','rtl','explicit_simulation_model_only_no_hardware_obligations','requested'),('ambiguous','simulation_model','mixed_FPGA_synth_PPA','not_requested')]:
        bad=task_make(n,scope=scope,decision=decision,hardware=hw)
        try: m.admit(bad,image=image); raise AssertionError(n)
        except ValueError: pass
    stale=task_make('stale'); (stale/'source.txt').write_bytes(source+b' FPGA required')
    try: m.admit(stale,image=image); raise AssertionError('stale accepted')
    except ValueError: pass
    for field,val in [('review.json',b'bad'),('model/transient_probe.v',b'changed')]:
        t=task_make('tamper-'+field.replace('/','-')); (t/field).write_bytes(val)
        try: m.admit(t,image=image); raise AssertionError(field)
        except ValueError: pass
    print('admission controls PASS',flush=True)
    r=base/'positive-run'/'simulation-model-delivery'
    rc=m.run(task,r,image=image,**resources)
    print('positive/late-mutant controls',rc,(r/'model-behavior-receipt.json').read_text(),flush=True)
    assert rc==0
    assert json.loads((r/'model-behavior-receipt.json').read_text())['product_acceptance']=='NOT_QUALIFIED'
    for name,candidate in [('stuck-low',model.replace('#13 pulse=1; #8 pulse=0;','')),('wrong-width',model.replace('#8 pulse=0;','#7 pulse=0;')),('late-candidate',negative.replace('#130 pulse=1;','#140 pulse=1;')),('unknown-level',model.replace('pulse=1; #8',"pulse=1'bx; #8"))]:
        t=task_make(name,candidate=candidate)
        result=base/(name+'-run')/'simulation-model-delivery'
        rc=m.run(t,result,image=image,**resources)
        print(name,'expected diagnostic fail:',rc,flush=True)
        assert rc==1
        if name=="unknown-level":
            receipt=json.loads((result/"model-behavior-receipt.json").read_text())
            actual={row["tool"]:row["rc"] for row in receipt["native_runs"]}
            assert actual["model-compile"]==0 and actual["model-run"]==1
            assert b"start or high level" in (result/"model-run.log").read_bytes()
    # No model under challenge even though it compiles; native hierarchy rejects.
    challenge=challenge.replace('wire p; transient_probe d(.pulse(p));','wire p=0;')
    t=task_make('no-dut')
    r=base/'no-dut-run'/'simulation-model-delivery'
    assert m.run(t,r,image=image,**resources)==1
    print('missing DUT diagnostic rejected',flush=True)

if __name__=="__main__":
    main()
