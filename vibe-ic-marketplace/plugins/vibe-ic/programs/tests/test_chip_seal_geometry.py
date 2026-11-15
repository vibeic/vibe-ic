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
