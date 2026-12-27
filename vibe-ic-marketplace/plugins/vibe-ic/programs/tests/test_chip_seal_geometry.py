from pathlib import Path
from types import SimpleNamespace
import os

import pytest

from flow_chip_seal_geometry import band_from_layout, pad_setback, footprint


def test_band_is_measured_from_all_actual_provider_geometry():
    pya=pytest.importorskip('pya')
    layout=pya.Layout();layout.dbu=1;top=layout.create_cell('provider')
    layer=layout.layer(1,0)
    ring=pya.Region(pya.Box(0,0,1000,1000))-pya.Region(pya.Box(10,10,990,990))
    top.shapes(layer).insert(ring)
    assert band_from_layout(layout,[0,0,1000,1000])==10
    top.shapes(layer).insert(pya.Box(0,0,100,100))
    assert band_from_layout(layout,[0,0,1000,1000])==100


def test_provider_slab_is_not_a_seal_footprint():
    pya=pytest.importorskip('pya')
    layout=pya.Layout();layout.dbu=1;top=layout.create_cell('slab')
    top.shapes(layout.layer(1,0)).insert(pya.Box(0,0,1000,1000))
    with pytest.raises(ValueError,match='covers the die centre'):
        band_from_layout(layout,[0,0,1000,1000])


def test_setback_is_outside_native_footprint_on_native_io_site(monkeypatch):
    import flow_chip_inputs as chip
    import flow_chip_pad_geometry as access
    class Sites:
        def __init__(self,*args,**kwargs):pass
        def resolve_site(self,name):return {'size':[1,200]}
    monkeypatch.setattr(chip.pads,'IoLibrary',Sites)
    monkeypatch.setattr(chip.pads,'discover_io_library_configs',lambda *args, **kwargs:[])
    monkeypatch.setattr(access,'pad_edge_spacing',lambda native,*args:native['PAD_EDGE_SPACING'])
    native={'PAD_EDGE_SPACING':0,'PAD_SITE_NAME':'native_site'}
    library={'lefs':[],'root':Path('/fixture'),'pdk':'native'}
    args=(native,{}, {},library,1,None,None,None,{'band_um':107.763})
    assert pad_setback(*args)==108
    assert pad_setback(*args,explicit=0)==0
    assert pad_setback(*args,explicit=110)==110


def test_no_missing_provider_footprint_is_invented():
    assert pad_setback({'PAD_EDGE_SPACING':2},{},{},{},1,None,None,None,None)==2


def test_native_generic_provider_footprint_is_verified_before_rows(tmp_path):
    pytest.importorskip('librelane');pytest.importorskip('pya')
    from flow_config import create_native_flow,native_defaults
    root=os.environ.get('PDK_ROOT')
    if not root or not (Path(root)/'sky130A').is_dir():pytest.skip('native PDK fixture')
    rtl=tmp_path/'unit.v';rtl.write_text('module unit(input clk,output q); assign q=clk; endmodule\n')
    owner=create_native_flow('Chip',{'DESIGN_NAME':'unit','PDK':'sky130A',
        'VERILOG_FILES':[str(rtl)],'CLOCK_PORT':'clk','CLOCK_PERIOD':10},
        design_dir=str(tmp_path),pdk_root=root)
    native=native_defaults(owner.config).to_raw_dict();runs=[]
    measured=footprint(tmp_path,native,[0,0,1000,1000],tmp_path/'footprint',runs.append)
    assert measured and 0<measured['band_um']<500
    assert Path(measured['gds']).is_file()
    assert len(runs)==1 and runs[0]['status']=='PASS'


def test_documented_edge_is_not_replaced_by_a_default(tmp_path):
    import json
    from flow_chip_seal_geometry import declared_edge
    assert declared_edge(tmp_path,{'PAD_EDGE_SPACING':3})==3
    docs=tmp_path/'phase1/generated_docs';docs.mkdir(parents=True)
    (docs/'L19_CONSTRAINTS_PDK.json').write_text(json.dumps({'fields':{'pad_edge_spacing_um':120}}))
    assert declared_edge(tmp_path,{'PAD_EDGE_SPACING':3})==120


def test_native_verified_ring_pairs_do_not_treat_a_new_marker_slab_as_ring():
    pya=pytest.importorskip('pya')
    layout=pya.Layout();layout.dbu=1;top=layout.create_cell('provider')
    top.shapes(layout.layer(1,0)).insert(pya.Region(pya.Box(0,0,1000,1000))-pya.Region(pya.Box(10,10,990,990)))
    top.shapes(layout.layer(2,0)).insert(pya.Box(0,0,1000,1000))
    assert band_from_layout(layout,[0,0,1000,1000],{(1,0)})==10


def test_edge_band_ignores_corner_pieces_and_unshared_marker_layers():
    pya=pytest.importorskip('pya')
    from flow_chip_seal_geometry import edge_band_from_layout
    layout=pya.Layout();layout.dbu=1;top=layout.create_cell('provider')
    drawn=layout.layer(65,20);marker=layout.layer(81,52)
    top.shapes(drawn).insert(pya.Region(pya.Box(0,0,1000,1000))-pya.Region(pya.Box(6,6,994,994)))
    top.shapes(drawn).insert(pya.Box(0,0,100,100))
    top.shapes(marker).insert(pya.Region(pya.Box(0,0,1000,1000))-pya.Region(pya.Box(102,102,898,898)))
    assert edge_band_from_layout(layout,[0,0,1000,1000],{(65,20)})==6
    assert edge_band_from_layout(layout,[0,0,1000,1000],{(65,20),(81,52)})==102
    assert edge_band_from_layout(layout,[0,0,1000,1000],set())==0


@pytest.mark.parametrize('placement,expected',[(None,[0,0,1000,800]),('inside',[0,0,1000,800]),('outside',None)])
def test_the_native_seal_step_honours_the_declared_placement(tmp_path,placement,expected):
    """A ring declared outside encloses the declared die and does not enter it."""
    import json
    pya=pytest.importorskip('pya');pytest.importorskip('librelane')
    root=os.environ.get('PDK_ROOT')
    if not root or not (Path(root)/'ihp-sg13g2').is_dir():pytest.skip('native PDK fixture')
    from librelane.common import Path as NativePath,Toolbox
    from librelane.config import Config
    from librelane.state import State,DesignFormat
    from flow_config import create_native_flow,native_defaults
    from flow_engine import NativeChain
    answers={'deliverable':'DIE','die_area_um':[0,0,1000,800]}
    if placement:answers['seal_ring_placement']=placement
    path=tmp_path/'input/submission_template/tapeout_declaration.json';path.parent.mkdir(parents=True)
    path.write_text(json.dumps({'schema':'vibe-ic/tapeout_declaration/1','answers':answers,'answer_provenance':{
        key:{'answered_by':'owner','citation':'synthetic owner declaration'} for key in answers}}))
    rtl=tmp_path/'unit.v';rtl.write_text('module unit(input clk,output q); assign q=clk; endmodule\n')
    flow=create_native_flow('Chip',{'DESIGN_NAME':'unit','PDK':'ihp-sg13g2','VERILOG_FILES':[str(rtl)],
        'CLOCK_PORT':'clk','CLOCK_PERIOD':10,'DIE_AREA':[0,0,1000,800]},design_dir=str(tmp_path),pdk_root=root)
    layout=pya.Layout();layout.dbu=.001;top=layout.create_cell('unit')
    top.shapes(layout.layer(8,0)).insert(pya.DBox(150,100,250,200));source=tmp_path/'unit.gds';layout.write(str(source))
    chain=NativeChain(tmp_path,{'delivery_target':'shippable_gds'})
    chain.owner=SimpleNamespace(config=native_defaults(flow.config),gating_config_vars={})
    chain.config=chain.owner.config.to_raw_dict();chain.toolbox=Toolbox(str(tmp_path/'tool_tmp'))
    chain.state=State({DesignFormat.GDS:NativePath(str(source))})
    result=chain.execute(tmp_path/'row',{'steps':['KLayout.SealRing']})
    assert result.metrics['design__seal_ring__verified']==1,result.detail
    die=json.loads(next((tmp_path/'row').glob('klayout_sealring/seal_ring_verification.json')).read_text())['die_um']
    if expected:
        assert die==expected
        return
    margin=-die[0]
    assert margin>0 and die==[-margin,-margin,1000+margin,800+margin]
    final=pya.Layout();final.read(str(chain.state[DesignFormat.GDS]));cell=final.top_cell()
    metal=pya.Region(cell.begin_shapes_rec(final.layer(8,0)))&pya.Region(pya.Box(0,0,1000000,800000))
    assert metal.bbox()==pya.Box(150000,100000,250000,200000)
