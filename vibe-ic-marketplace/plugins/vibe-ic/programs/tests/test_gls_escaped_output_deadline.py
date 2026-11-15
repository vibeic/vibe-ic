import json
import pytest
from flow_native_adapters import Commands
from test_gls_native_port_ranges import fixture,execute

@pytest.mark.parametrize('late', [False, True])
def test_escaped_port_keeps_its_per_bit_sdc_deadlines(tmp_path, late):
    data=fixture(tmp_path)
    project,run,netlist,sdf,sdc,model,_=data
    netlist.write_text(netlist.read_text().replace('result',r'\out.data '))
    sdc.write_text(sdc.read_text().replace('result','out.data'))
    if late:
        model.write_text(model.read_text().replace('#17', '#23.5'))
    for bench in (project/'phase2/stage1/sim/tb').glob('*.v'):
        bench.write_text(bench.read_text().replace('.result(',r'.\out.data ('))
    result=execute(data,Commands(run))
    (tmp_path/'observed.json').write_text(json.dumps(result,indent=2)+'\n')
    assert [r['status'] for r in result['native_steps']] == ['FAIL' if late else 'PASS'] * 4, result
    assert result['metrics']['gls_failures'] == (4 if late else 0), result
    assert result['metrics']['sdf_annotation_errors'] == 0, result
    assert all(r['output_samples']['out.data']['bit_sample_offsets_ns'] == {'4':20.0, '5':18.0}
               for r in result['native_steps']), result
