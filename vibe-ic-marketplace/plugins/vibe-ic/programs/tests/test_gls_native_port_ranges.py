"""Native range metadata is read once, lazily, from the original State netlist."""
import json
import shutil
from pathlib import Path

import pytest

from flow_native_adapters import Commands
from flow_native_verification import gls


def fixture(tmp_path, indexed=True, support=False):
    if not all(shutil.which(x) for x in ('yosys', 'iverilog', 'vvp')):
        pytest.skip('Native Yosys and Icarus required')
    project, run = tmp_path/'project', tmp_path/'run'
    project.mkdir(); run.mkdir()
    model = project/'model.v'
    model.write_text("""`timescale 1ns/1ps
module low_cell(input clk, output reg y=0);
always @(posedge clk) y<=#19 1'b1;
specify (clk=>y)=(0,0); endspecify
endmodule
module high_cell(input clk, output reg y=0);
always @(posedge clk) y<=#17 1'b1;
specify (clk=>y)=(0,0); endspecify
endmodule
""")
    netlist = project/'original-routed.v'
    netlist.write_text("""module chip(input clk, output [5:4] result);
low_cell lo(.clk(clk),.y(result[4]));
high_cell hi(.clk(clk),.y(result[5]));
endmodule
""")
    sdf = project/'timing.sdf'
    sdf.write_text('(DELAYFILE (SDFVERSION "3.0") (DESIGN "chip") (DIVIDER /) (TIMESCALE 1ns)\n(CELL (CELLTYPE "chip") (INSTANCE)\n(DELAY (ABSOLUTE (INTERCONNECT clk lo/clk (0.1:0.1:0.1))\n(INTERCONNECT clk hi/clk (0.1:0.1:0.1)))))\n'
        '(CELL (CELLTYPE "low_cell") (INSTANCE lo))\n(CELL (CELLTYPE "high_cell") (INSTANCE hi)))\n')
    sdc = project/'timing.sdc'
    sdc.write_text('set_units -time ns\ncreate_clock -period 24 [get_ports clk]\n' +
        ('set_output_delay 4 -clock clk [get_ports {result[4]}]\n'
         'set_output_delay 6 -clock clk [get_ports {result[5]}]\n' if indexed else
         'set_output_delay 4 -clock clk [get_ports {result}]\n'))
    tb = project/'phase2/stage1/sim/tb'; tb.mkdir(parents=True)
    supporttext = 'helper helper_instance();' if support else ''
    if support:
        helper=project/'phase2/stage1/rtl/helper.sv'; helper.parent.mkdir(parents=True)
        helper.write_text("module helper; logic [1:0] token; always_comb token=2'b11; endmodule\n")
    for i in range(2):
        (tb/f'case_{i}.v').write_text(f"""`timescale 1ns/1ps
module bench_{i};
reg clk=0; always #12 clk=~clk;
wire [1:0] sample_bus; reg [1:0] observed;
{supporttext}
chip dut(.clk(clk),.result(sample_bus));
initial begin @(posedge clk); #23 observed=sample_bus;
if (observed !== 2'b11) $fatal(1,"wrong sampled output %b",observed);
$display("ORACLE_TB_DONE pass=1/1"); $finish; end
initial begin #100; $fatal(1,"timeout"); end
endmodule
""")
    paths=[model,netlist,sdf,sdc,*tb.glob('*.v')] + ([helper] if support else [])
    return project,run,netlist,sdf,sdc,model,{p:p.read_bytes() for p in paths}


def execute(data, commands):
    project,run,netlist,sdf,sdc,model,_=data
    result=gls(project,run,{'corners':'all','testbenches':sorted(map(str,(project/'phase2/stage1/sim/tb').glob('*.v')))},commands,
        state={'nl':str(netlist),'sdf':{'nom_tt':str(sdf),'max_ff':str(sdf)},'sdc':str(sdc)},
        config={'DESIGN_NAME':'chip','CELL_VERILOG_MODELS':[str(model)]})
    (run/'result.json').write_text(json.dumps(result,indent=2)+'\n')
    return result


def yosys_calls(commands):
    return [r for r in commands.records if Path(r['command'][0]).name=='yosys']


@pytest.mark.parametrize('support',[False,True])
def test_native_port_ranges_read_original_once_for_all_benches_and_corners(tmp_path,support):
    data=fixture(tmp_path,support=support); commands=Commands(data[1]); result=execute(data,commands)
    assert [r['status'] for r in result['native_steps']]==['PASS']*4,result
    assert len(yosys_calls(commands))==1
    if support:
        assert any(Path(r['command'][0]).name=='sv2v' for r in commands.records)
    script=(data[1]/'native-port-ranges.ys').read_text()
    assert str(data[2]) in script and 'signal_netlist.v' not in script
    ports=json.loads((data[1]/'native-port-ranges.json').read_text())['modules']['chip']['ports']
    assert ports['result']['offset']==4 and len(ports['result']['bits'])==2
    assert all(r['output_samples']['result']['bit_sample_offsets_ns']=={'4':20.0,'5':18.0}
               for r in result['native_steps'])
    assert result['metrics']['sdf_annotation_errors']==0
    assert result['metrics']['sdf_delays_applied']>0
    assert all(p.read_bytes()==b for p,b in data[-1].items())


def test_scalar_output_keeps_existing_path_without_yosys(tmp_path,monkeypatch):
    data=fixture(tmp_path,indexed=False)
    which=shutil.which
    monkeypatch.setattr(shutil,"which",lambda name: None if name=="yosys" else which(name))
    class NoYosys(Commands):
        def run(self,argv,**kwargs):
            assert Path(str(argv[0])).name!='yosys','Scalar output gained a Yosys dependency'
            return super().run(argv,**kwargs)
    commands=NoYosys(data[1]); result=execute(data,commands)
    assert [r['status'] for r in result['native_steps']]==['PASS']*4,result
    assert not yosys_calls(commands)
    assert not (data[1]/'native-port-ranges.json').exists()


def test_native_range_failure_is_cached_controlled_and_retains_native_reason(tmp_path):
    data=fixture(tmp_path)
    class BrokenReader(Commands):
        def run(self,argv,**kwargs):
            if Path(str(argv[0])).name=='yosys':
                return super().run(['yosys','-p','native_range_failure_control'],**kwargs)
            return super().run(argv,**kwargs)
    commands=BrokenReader(data[1]); result=execute(data,commands)
    assert len(yosys_calls(commands))==1
    assert [r['status'] for r in result['native_steps']]==['NOT_MEASURED']*4,result
    assert all('native_range_failure_control' in r['detail'] for r in result['native_steps'])
    assert all(not r['ran'] for r in result['native_steps'])
    assert 'gls_failures' not in result['metrics']


def test_native_json_keeps_escaped_names_and_ascending_negative_bounds(tmp_path):
    if not shutil.which('yosys'):
        pytest.skip('Native Yosys required')
    source=tmp_path/'routed.v'
    source.write_text(r"""module \chip.dot (input clk, output [5:4] \result.dot ,
output [0:1] ascending, output [-3:-2] negative); endmodule
""")
    original=source.read_bytes(); output=tmp_path/'ports.json'
    from flow_native_adapters import _word
    commands=Commands(tmp_path)
    read=commands.run(['yosys','-p',f'read_verilog -sv -lib -icells {_word(source)}; write_json {_word(output)}'])
    assert read.returncode==0,read.stderr
    ports=json.loads(output.read_text())['modules']['chip.dot']['ports']
    assert ports['result.dot']['offset']==4 and not ports['result.dot'].get('upto',0)
    assert ports['ascending'].get('offset',0)==0 and ports['ascending']['upto']==1
    assert ports['negative']['offset']==-3 and ports['negative']['upto']==1
    assert all(len(ports[name]['bits'])==2 for name in ['result.dot','ascending','negative'])
    assert source.read_bytes()==original
