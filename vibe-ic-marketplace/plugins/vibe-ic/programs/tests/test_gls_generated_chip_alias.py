"""Generated GLS keeps its logical interface until the chip port binder runs."""
import json
import pytest
import arith_oracle_tb_gen as arith
import flow_native_verification as verify
from flow_native_adapters import Commands


@pytest.mark.parametrize("unobserved_output", [False, True])
def test_native_generated_icarus_replays_explicit_chip_port_aliases(tmp_path, unobserved_output):
    project, run = tmp_path/'project', tmp_path/'run'
    project.mkdir(); run.mkdir()
    mapping={'clk':'chip_clock','rst':'chip_reset','operand':'chip_word',
             'b':'chip_serial','p':'chip_result'}
    spec={'top':'unit','width':2,'parallel':'operand','serial_in':'b','serial_out':'p',
          'clk':'clk','rst':'rst','reset_active_low':False,'operator':'*','signed':False,
          'ports':[{'name':name,'dir':'output' if name=='p' else 'input',
                    'numeric_width':2 if name=='operand' else 1} for name in mapping]}
    plan={'schema':'vibeic.arithmetic_scenario.v1','spec':spec,'framing':{'settled_latency':0,'transaction_rearm':'clocked_reset',
          'rearm_reset_cycles':2,'bit_order':'LSB'},'pairs':[[1,3],[1,2]],
          'scenario':'random_transactions','observation':{'top':'unit','clock':'clk',
          'output':'p','clock_period_ns':24,'sample_offset_ns':19.2}}
    bench=project/'bench.v'
    bench.write_text(arith.emit_arithmetic_scenario_module('bench',plan))
    netlist=project/'chip.v'
    netlist.write_text('''`timescale 1ns/1ps
module chip(chip_clock,chip_reset,chip_word,chip_serial,chip_result);
 inout chip_clock,chip_reset,chip_serial,chip_result;
 input [1:0] chip_word;
 wire clk,rst,b;reg p=0;reg [2:0] acc=0,sum;
 pad_in clock_pad(.PAD(chip_clock),.Y(clk));
 pad_in reset_pad(.PAD(chip_reset),.Y(rst));
 pad_in serial_pad(.PAD(chip_serial),.Y(b));
 pad_out output_pad(.A(p),.PAD(chip_result));
 always @(posedge clk or posedge rst)
 if(rst) begin p<=0;acc<=0;end
 else begin sum=acc+(b?chip_word:0);p<=sum[0];acc<=sum>>1;end
endmodule
''')
    if unobserved_output:
        netlist.write_text(netlist.read_text().replace(
            'chip_serial,chip_result);', 'chip_serial,chip_result,scan_out);')
            .replace(' input [1:0] chip_word;', ' output scan_out;\n input [1:0] chip_word;')
            .replace(' always @(posedge clk',
                     ' pad_out scan_pad(.A(p),.PAD(scan_out));\n always @(posedge clk'))
    pads=project/'pads.v'
    pads.write_text('''`timescale 1ns/1ps
module pad_in(inout PAD,output Y);
 assign Y=PAD;specify (PAD=>Y)=(0,0);endspecify
endmodule
module pad_out(input A,inout PAD);assign PAD=A;endmodule
''')
    wrapper=project/'wrapper.v';wrapper.write_text('module chip;endmodule\n')
    record=project/'reports/phase3/io_pad_chip_top.json';record.parent.mkdir(parents=True)
    record.write_text(json.dumps({'verdict':'WROTE','core_module':'unit',
        'chip_top_module':'chip','chip_top_verilog':'wrapper.v','port_map':mapping}))
    sdc=project/'chip.sdc'
    sdc.write_text('set_units -time ns\ncreate_clock -name core -period 24 [get_ports chip_clock]\n'
                  'set_output_delay -max 4.8 -clock core [get_ports chip_result]\n')
    sdf=project/'chip.sdf'
    sdf.write_text('(DELAYFILE (SDFVERSION "3.0") (DESIGN "chip") (DIVIDER /) (TIMESCALE 1ns)\n'
                   '(CELL (CELLTYPE "chip") (INSTANCE) (DELAY (ABSOLUTE '
                   '(INTERCONNECT chip_clock clock_pad/PAD (0:0:0)))))\n'
                   '(CELL (CELLTYPE "pad_in") (INSTANCE clock_pad) '
                   '(DELAY (ABSOLUTE (IOPATH PAD Y (0:0:0) (0:0:0))))))\n')
    if unobserved_output:
        sdf.write_text(sdf.read_text().replace(
            '(INTERCONNECT chip_clock clock_pad/PAD (0:0:0))',
            '(INTERCONNECT chip_clock clock_pad/PAD (0:0:0))\n'
            '(INTERCONNECT scan_pad/PAD scan_out (0:0:0))'))
    result=verify.gls(project,run,{'simulator':'icarus','testbenches':[str(bench)]},Commands(run),
        state={'nl':str(netlist),'sdf':{'nom_tt':str(sdf)},'sdc':str(sdc)},
        config={'DESIGN_NAME':'chip','PAD_VERILOG_MODELS':[str(pads)]})
    rows=result['native_steps']
    assert len(rows)==1
    assert rows[0]['ran'], rows[0].get('detail')
    assert rows[0]['compile_exit_code']==0, rows[0]
    assert rows[0]['exit_code']==0 and rows[0]['failures']==0, rows[0]
    assert rows[0]['tests']>0 and rows[0]['sdf_errors']==0, rows[0]
    assert rows[0]['status']=='PASS' and rows[0]['sdf_delays_applied']>0, rows[0]
