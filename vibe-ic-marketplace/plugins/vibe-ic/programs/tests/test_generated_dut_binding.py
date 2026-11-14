"""Instance bindings preserve the declared variant and main's working scopes."""
import json
import shutil
import subprocess
from pathlib import Path
import pytest
import testbench_gen as producer


@pytest.mark.parametrize("width", [8, 16])
def test_configured_known_answer_dut_runs_its_selected_variant(tmp_path, width):
    assert all(shutil.which(tool) for tool in ['iverilog', 'vvp', 'yosys'])
    rtl = tmp_path / 'phase2/stage1/rtl'
    rtl.mkdir(parents=True)
    dut = rtl / 'reflect_unit.sv'
    dut.write_text('''module reflect_unit #(parameter MODE=1, parameter W=8)
      (input clk, input rst_n, input [W-1:0] message, output [W-1:0] digest);
      assign digest = MODE ? ~message : message;
    endmodule\n''')
    docs = tmp_path / 'phase1/generated_docs'
    docs.mkdir(parents=True)
    (docs / 'L9_INTEGRATION_SPEC.json').write_text(json.dumps({'top_module':'reflect_unit'}))
    value = 'ab'.zfill(width // 4)
    contract = tmp_path / 'input/docs/contract.md'
    contract.parent.mkdir(parents=True)
    contract.write_text(f'Use reflect_unit with MODE=0, W={width}. In echo mode message {value} must produce digest {value}.\n')
    case = {'name': 'configured_echo', 'kind': 'known_answer_vector',
            'algorithm': 'echo', 'inputs': {'message': value},
            'expected_outputs': {'digest': value}, 'parameters': {},
            'transport': {'kind': 'port_mapped'}, 'source': 'input_document',
            'evidence': 'input/docs/contract.md', 'citation': 'Echo-mode input example'}
    (docs / 'L10_TEST_CASES.json').write_text(json.dumps({'test_cases': [case]}))
    config = tmp_path / 'work/flow/native_overrides.json'
    config.parent.mkdir(parents=True)
    config.write_text(json.dumps({'SYNTH_PARAMETERS': ['MODE=0', f'W={width}']}))
    report = {}
    produced = producer.emit_unit_tbs(tmp_path, top='reflect_unit', report=report, scaffold=False)
    assert produced == 1, report
    tb = tmp_path / 'phase2/stage1/sim/tb/configured_echo.v'
    assert tb.is_file(), report
    executable = tmp_path / 'echo.vvp'
    build = subprocess.run(['iverilog', '-g2012', '-s', 'configured_echo', '-o', str(executable), str(dut), str(tb)], capture_output=True, text=True)
    assert build.returncode == 0, build.stderr
    run = subprocess.run(['vvp', str(executable)], capture_output=True, text=True)
    assert run.returncode == 0, 'Declared MODE=0/W binding lost at generated DUT instance:\n' + run.stdout + run.stderr
    assert 'PASS' in run.stdout


def test_register_bus_tb_elaborates_the_configured_variant(tmp_path):
    """The register-bus route must bind the DUT, not just the port route."""
    import test_v1_17_39_plain_design_front_door_widths as fixture
    import known_answer_vector_tb_gen as generator
    assert shutil.which('verilator') and shutil.which('yosys')
    project = fixture._project(tmp_path)
    (project / 'phase1/generated_docs/L9_INTEGRATION_SPEC.json').write_text(json.dumps({'top_module':'block_cipher_core'}))
    rtl = project / 'phase2/stage1/rtl'
    # This independent fixture uses a fixed package interface and supplies only
    # variant zero. Elaborating the default variant is a native missing-module
    # error, as for any optional implementation absent from the input closure.
    (rtl / 'fabric_pkg.sv').write_text(fixture.PKG.replace('ADDR_W', '12').replace('DATA_W', '32'))
    dut = fixture.DUT.replace('parameter int ADDR_W', 'parameter int VARIANT=1, parameter int ADDR_W')
    dut = dut.replace('endmodule', 'generate if(VARIANT) begin unavailable_variant unsupported(); end endgenerate\nendmodule')
    (rtl / 'block_cipher_core.sv').write_text(dut)
    config = project / 'work/flow/native_overrides.json'
    config.parent.mkdir(parents=True)
    config.write_text(json.dumps({'SYNTH_PARAMETERS': ['VARIANT=0']}))
    text, why = generator.emit_case_register_bus(project, fixture.CASE,
                                                'block_cipher_core', fixture.PORTS)
    assert text is not None, why
    tb = project / 'configured_bus.sv'
    tb.write_text(text)
    result = subprocess.run(['verilator', '--lint-only', '--timing', '-Wno-fatal',
                             '--top-module', fixture.CASE['name'],
                             str(rtl / 'fabric_pkg.sv'), str(rtl / 'block_cipher_core.sv'), str(tb)],
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize('constant', ['errors', '__dut'])
@pytest.mark.parametrize('import_kind', ['named', 'wildcard'])
@pytest.mark.parametrize('simulator', ['iverilog', 'verilator'])
def test_dut_import_cannot_capture_a_bench_helper(tmp_path, constant, import_kind, simulator):
    imported = f'cfg_pkg::{constant}' if import_kind == 'named' else 'cfg_pkg::*'
    rtl = tmp_path / 'phase2/stage1/rtl'
    rtl.mkdir(parents=True)
    pkg = rtl / 'cfg_pkg.sv'
    pkg.write_text(f'package cfg_pkg; localparam integer {constant}=0; endpackage\n')
    dut = rtl / 'reflect_unit.sv'
    dut.write_text(f'''module reflect_unit import {imported};
      #(parameter MODE={constant}, parameter W=8)
      (input clk,rst_n,input [W-1:0] message,output [W-1:0] digest);
      assign digest=MODE ? ~message : message;
    endmodule\n''')
    docs = tmp_path / 'phase1/generated_docs'
    docs.mkdir(parents=True)
    contract = tmp_path / 'input/docs/contract.md'
    contract.parent.mkdir(parents=True)
    contract.write_text(f'reflect_unit uses MODE={constant} from cfg_pkg (zero), W=8; message ab produces digest ab.\n')
    case = {'name': 'configured_echo', 'kind': 'known_answer_vector', 'algorithm': 'echo',
            'inputs': {'message': 'ab'}, 'expected_outputs': {'digest': 'ab'},
            'parameters': {}, 'source': 'input_document', 'evidence': 'input/docs/contract.md',
            'citation': 'Declared echo example', 'transport': {'kind': 'port_mapped'}}
    (docs / 'L10_TEST_CASES.json').write_text(json.dumps({'test_cases': [case]}))
    (docs / 'L8_RTL_CONSTANTS.json').write_text(json.dumps({'parameters': [{'name':name,'value':value,'override':True} for name,value in [('MODE',constant),('W','8')]]}))
    (docs / 'L9_INTEGRATION_SPEC.json').write_text(json.dumps({'top_module':'reflect_unit'}))
    config = tmp_path / 'work/flow/native_overrides.json'
    config.parent.mkdir(parents=True)
    config.write_text(json.dumps({'SYNTH_PARAMETERS': [f'MODE={constant}', 'W=8']}))
    report = {}
    assert producer.emit_unit_tbs(tmp_path, top='reflect_unit', report=report, scaffold=False) == 1, report
    tb = tmp_path / 'phase2/stage1/sim/tb/configured_echo.v'
    if simulator == 'iverilog':
        exe = tmp_path / 'test.vvp'
        cmd = ['iverilog', '-g2012', '-s', 'configured_echo', '-o', str(exe), str(pkg), str(dut), str(tb)]
        run_cmd = ['vvp', str(exe)]
    else:
        build = tmp_path / 'build'
        cmd = ['verilator', '--binary', '--timing', '-j', '2', '-Wno-fatal', '--top-module', 'configured_echo', '--Mdir', str(build), str(pkg), str(dut), str(tb)]
        run_cmd = [str(build / 'Vconfigured_echo')]
    result = subprocess.run(cmd, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    run = subprocess.run(run_cmd, capture_output=True, text=True)
    assert run.returncode == 0 and 'PASS' in run.stdout, run.stdout + run.stderr


@pytest.mark.parametrize('declaration', ['import cfg_pkg::*;', 'import cfg_pkg::Direct, other_pkg::Unused;'])
def test_register_bus_variant_keeps_the_package_symbol(declaration, tmp_path):
    import test_v1_17_39_plain_design_front_door_widths as fixture
    import known_answer_vector_tb_gen as generator
    project = fixture._project(tmp_path)
    (project / 'phase1/generated_docs/L9_INTEGRATION_SPEC.json').write_text(json.dumps({'top_module':'block_cipher_core'}))
    rtl = project / 'phase2/stage1/rtl'
    (rtl / 'fabric_pkg.sv').write_text(fixture.PKG.replace('ADDR_W', '12').replace('DATA_W', '32'))
    pkg = rtl / 'cfg_pkg.sv'
    pkg.write_text('package cfg_pkg; typedef enum logic {Direct=0, Other=1} choice_t; endpackage\npackage other_pkg; localparam Direct=1; localparam Unused=0; endpackage\n')
    dut = fixture.DUT.replace('module block_cipher_core #(',
        f'module block_cipher_core {declaration} #(parameter cfg_pkg::choice_t VARIANT=cfg_pkg::Other,')
    dut = dut.replace('endmodule', 'generate if(VARIANT==cfg_pkg::Other) begin unavailable_variant unsupported(); end endgenerate\nendmodule')
    (rtl / 'block_cipher_core.sv').write_text(dut)
    config = project / 'work/flow/native_overrides.json'
    config.parent.mkdir(parents=True)
    config.write_text(json.dumps({'SYNTH_PARAMETERS': ['VARIANT=Direct']}))
    text, why = generator.emit_case_register_bus(project, fixture.CASE, 'block_cipher_core', fixture.PORTS)
    assert text is not None, why
    tb = project / 'configured_bus.sv'
    tb.write_text(text)
    result = subprocess.run(['verilator', '--lint-only', '--timing', '-Wno-fatal', '--top-module', fixture.CASE['name'],
        str(rtl / 'fabric_pkg.sv'), str(pkg), str(rtl / 'block_cipher_core.sv'), str(tb)], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr


def test_native_port_consumer_keeps_its_frozen_implementation(tmp_path):
    rtl = tmp_path / 'phase2/stage1/rtl'
    rtl.mkdir(parents=True)
    (rtl / 'reflect_unit.sv').write_text("module reflect_unit #(parameter MODE=1, W=8)(input clk,rst_n,input [W-1:0] message,output [W-1:0] digest); assign digest=MODE ? ~message : message; endmodule\n")
    docs = tmp_path / 'phase1/generated_docs'
    docs.mkdir(parents=True)
    (docs / 'L9_INTEGRATION_SPEC.json').write_text(json.dumps({'top_module':'reflect_unit'}))
    (docs / 'L10_TEST_CASES.json').write_text(json.dumps({'test_cases': [{
        'name':'frozen_echo','kind':'known_answer_vector','algorithm':'echo',
        'inputs':{'message':'ab'},'expected_outputs':{'digest':'ab'},
        'parameters':{},'source':'input_document','evidence':'input/docs/contract.md',
        'citation':'MODE=0 echo example','transport':{'kind':'port_mapped'}}]}))
    contract = tmp_path / 'input/docs/contract.md'
    contract.parent.mkdir(parents=True)
    contract.write_text('MODE=0, W=8: message ab produces digest ab. The implemented top is already elaborated with these settings.\n')
    config = tmp_path / 'work/flow/native_overrides.json'
    config.parent.mkdir(parents=True)
    config.write_text(json.dumps({'SYNTH_PARAMETERS':['MODE=0','W=8']}))
    implemented = tmp_path / 'implemented.sv'
    implemented.write_text('module reflect_unit(input clk,rst_n,input [7:0] message,output [7:0] digest); assign digest=message; endmodule\n')
    ports = [('input','','clk'),('input','','rst_n'),('input','[7:0]','message'),('output','[7:0]','digest')]
    report = {}
    assert producer.emit_unit_tbs(tmp_path, top='reflect_unit', dut_ports=ports, report=report, scaffold=False) == 1, report
    tb = tmp_path / 'phase2/stage1/sim/tb/frozen_echo.v'
    build_dir = tmp_path / 'build'
    build = subprocess.run(['verilator','--binary','--timing','-j','2','-Wno-fatal','--top-module','frozen_echo','--Mdir',str(build_dir),str(implemented),str(tb)],capture_output=True,text=True)
    assert build.returncode == 0, build.stdout + build.stderr
    run = subprocess.run([str(build_dir / 'Vfrozen_echo')],capture_output=True,text=True)
    assert run.returncode == 0 and 'PASS' in run.stdout, run.stdout + run.stderr


@pytest.mark.parametrize('transport',['l8','native_overrides'])
def test_supplied_native_bus_ports_keep_the_elaborated_parameterless_dut(tmp_path,transport):
    import re
    import test_v1_17_39_plain_design_front_door_widths as fixture
    from flow_config import design_parameters
    project=fixture._project(tmp_path/'project')
    docs=project/'phase1/generated_docs'
    (docs/'L9_INTEGRATION_SPEC.json').write_text(json.dumps({'top_module':'block_cipher_core'}))
    (docs/'L10_TEST_CASES.json').write_text(json.dumps({'test_cases':[fixture.CASE]}))
    (docs/'L8_RTL_CONSTANTS.json').write_text(json.dumps({'parameters':[{'name':'VARIANT','value':'0','override':True}]}))
    contract=project/'input/docs/contract.md';contract.parent.mkdir(parents=True)
    contract.write_text('Select VARIANT=0 for block_cipher_core. The supplied native implementation is already elaborated with that variant and keeps the declared register-bus interface.\n')
    rtl=project/'phase2/stage1/rtl'
    (rtl/'fabric_pkg.sv').write_text(fixture.PKG.replace('ADDR_W','12').replace('DATA_W','32'))
    source=fixture.DUT.replace('parameter int ADDR_W','parameter int VARIANT=1, parameter int ADDR_W',1)
    source=source.replace('endmodule','generate if(VARIANT) begin unavailable_variant unsupported(); end endgenerate\nendmodule')
    (rtl/'block_cipher_core.sv').write_text(source)
    if transport=='native_overrides':
        path=project/'work/flow/native_overrides.json';path.parent.mkdir(parents=True);path.write_text(json.dumps({'SYNTH_PARAMETERS':['VARIANT=0']}))
    implemented=tmp_path/'implemented.sv'
    text=re.sub(r'#\(.*?\)\s*\(', '(',fixture.DUT,count=1,flags=re.S)
    implemented.write_text(text.replace('endmodule',"assign bus_o='0;\nendmodule"))
    report={}
    produced=producer.emit_unit_tbs(project,top='block_cipher_core',dut_ports=fixture.PORTS,report=report,scaffold=False)
    tb=project/'phase2/stage1/sim/tb'/f"{fixture.CASE['name']}.v"
    result={'transport':transport,'parameters':design_parameters(project,{'DESIGN_NAME':'block_cipher_core'}),'produced':produced,'report':report}
    if tb.exists():
        result['instance']=[line.strip() for line in tb.read_text().splitlines() if 'block_cipher_core' in line and 'dut' in line]
        cmd=['verilator','--lint-only','--timing','-Wno-fatal','--top-module',fixture.CASE['name'],str(rtl/'fabric_pkg.sv'),str(implemented),str(tb)]
        run=subprocess.run(cmd,capture_output=True,text=True)
        result.update(compile_returncode=run.returncode,command=cmd)
        (tmp_path/'verilator.log').write_text(run.stdout+run.stderr)
    (tmp_path/'observation.json').write_text(json.dumps(result,indent=2)+'\n')
    assert produced==1,result
    assert tb.is_file(),result
    assert result['compile_returncode']==0,(result,(tmp_path/'verilator.log').read_text())
