import json,os,sys,subprocess,shutil
from pathlib import Path
sys.path.insert(0,sys.argv[1])
import simulation_model_delivery as m
base=Path(sys.argv[2]); image=sys.argv[3]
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
 @(posedge p); if($realtime!=13) $fatal(1,"start");
 @(negedge p); if($realtime!=21) $fatal(1,"width"); observed=1;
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
rc=m.run(task,r,image=image,cpus='30-31',memory='4g')
print('positive/late-mutant controls',rc,(r/'model-behavior-receipt.json').read_text(),flush=True)
assert rc==0
assert json.loads((r/'model-behavior-receipt.json').read_text())['product_acceptance']=='NOT_QUALIFIED'
for name,candidate in [('stuck-low',model.replace('#13 pulse=1; #8 pulse=0;','')),('wrong-width',model.replace('#8 pulse=0;','#7 pulse=0;')),('late-candidate',negative.replace('#130 pulse=1;','#140 pulse=1;'))]:
    t=task_make(name,candidate=candidate)
    result=base/(name+'-run')/'simulation-model-delivery'
    rc=m.run(t,result,image=image,cpus='30-31',memory='4g')
    print(name,'expected diagnostic fail:',rc,flush=True)
    assert rc==1
# No model under challenge even though it compiles; native hierarchy rejects.
challenge=challenge.replace('wire p; transient_probe d(.pulse(p));','wire p=0;')
t=task_make('no-dut')
r=base/'no-dut-run'/'simulation-model-delivery'
assert m.run(t,r,image=image,cpus='30-31',memory='4g')==1
print('missing DUT diagnostic rejected',flush=True)
