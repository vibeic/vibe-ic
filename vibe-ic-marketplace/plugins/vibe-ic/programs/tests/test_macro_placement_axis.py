from flow_macro_placement import REFERENCE_STEP, RTLMP_STEP, SETTING, selected_step
from flow_ppa_variants import L2_SETTINGS, level_two_axes


def test_default_preserves_every_native_step():
    for name in (REFERENCE_STEP, 'OpenROAD.Floorplan', 'OpenROAD.PadRing'):
        assert selected_step(name, {}) == name
        assert selected_step(name, {SETTING: False}) == name
    assert selected_step(REFERENCE_STEP, {SETTING: True}) == RTLMP_STEP
    assert selected_step('OpenROAD.PadRing', {SETTING: True}) == 'OpenROAD.PadRing'
    assert selected_step('OpenROAD.STAPostPNR-1', {SETTING: True}) == 'OpenROAD.STAPostPNR-1'


def test_registered_native_variable_defaults_off():
    from librelane_plugins.librelane_plugin_vibeic.macro_placement import RTLMacroPlacement
    from librelane.steps import Step
    variable = next(v for v in RTLMacroPlacement.config_vars if v.name == SETTING)
    assert variable.default is False
    assert Step.factory.get(RTLMP_STEP) is RTLMacroPlacement


def test_level_two_only_proposes_axis_with_native_macro_evidence():
    def axes(effect):
        return level_two_axes({}, {'steps': ['OpenROAD.Floorplan'], 'knob_probe': {
            'macro placement': {'kind': 'structural', 'effect': effect,
                                'evidence': 'native macro count'}}})
    assert SETTING in L2_SETTINGS
    offered, _ = axes('possible')
    assert offered['macro_placement'] == [None, {SETTING: True}]
    for effect in ('none', None):
        offered, skipped = axes(effect)
        assert 'macro_placement' not in offered
        assert skipped['macro placement'] == 'native macro count'


def test_native_flow_replaces_only_manual_slot_and_keeps_generated_alias_classes(tmp_path):
    import os
    from librelane.flows import Flow
    from flow_config import create_native_flow
    rtl = tmp_path / 'axis_test.v'
    rtl.write_text('module axis_test(input clk, input d, output reg q); always @(posedge clk) q <= d; endmodule\n')
    flow = create_native_flow('Classic', {'PDK': 'sky130A', 'DESIGN_NAME': 'axis_test',
        'VERILOG_FILES': [str(rtl)], 'CLOCK_PORT': 'clk', 'CLOCK_PERIOD': 10,
        SETTING: True}, design_dir=str(tmp_path), pdk_root=os.environ['PDK_ROOT'])
    original = Flow.factory.get('Classic').Steps
    assert len(flow.Steps) == len(original)
    assert any(step.id == REFERENCE_STEP for step in original)
    for actual, reference in zip(flow.Steps, original):
        if reference.id == REFERENCE_STEP:
            assert actual.id == RTLMP_STEP
        else:
            assert actual is reference


def test_native_tcl_keeps_non_macro_pose_after_rtlmp_coarse_placement(tmp_path):
    """RTLMP's soft-cluster centroids must not become placed cells before PDN."""
    import subprocess
    from pathlib import Path
    script = Path(__file__).parents[1] / 'librelane_plugins/librelane_plugin_vibeic/macro_placement.tcl'
    fixture = tmp_path / 'macro_only.tcl'
    fixture.write_text(r'''
rename source original_source
proc source {path} {
    if {[file tail $path] eq "io.tcl"} {return}
    uplevel 1 [list original_source $path]
}
proc read_current_odb {} {}
set poses [dict create std [dict create location {10 20} orientation MY status UNPLACED] \
                       macro [dict create location {0 0} orientation R0 status UNPLACED]]
proc instance {name method args} {
    global poses
    switch $method {
        getMaster {return ${name}_master}
        getLocation {return [dict get $poses $name location]}
        getOrient {return [dict get $poses $name orientation]}
        getPlacementStatus {return [dict get $poses $name status]}
        setLocation {dict set poses $name location $args}
        setOrient {dict set poses $name orientation [lindex $args 0]}
        setPlacementStatus {dict set poses $name status [lindex $args 0]}
        default {error "Unexpected instance method $method"}
    }
}
interp alias {} std {} instance std
interp alias {} macro {} instance macro
proc std_master {method} {return 0}
proc macro_master {method} {return 1}
proc block {method} {
    switch $method {
        getInsts {return {std macro}}
        getCoreArea {return core}
        getDbUnitsPerMicron {return 1000}
        default {error "Unexpected block method $method"}
    }
}
proc core {method} {return [dict get {xMin 0 yMin 0 xMax 100000 yMax 100000} $method]}
rename ord::get_db_block ord::original_get_db_block
proc ord::get_db_block {} {return block}
rename rtl_macro_placer original_rtl_macro_placer
proc rtl_macro_placer {args} {
    global poses
    dict set poses std [dict create location {90 90} orientation R0 status PLACED]
    dict set poses macro [dict create location {30 40} orientation R0 status LOCKED]
}
proc write_views {} {
    global poses
    puts "STD_LOCATION=[join [dict get $poses std location] ,]"
    puts "STD_ORIENTATION=[dict get $poses std orientation]"
    puts "STD_STATUS=[dict get $poses std status]"
    puts "MACRO_LOCATION=[join [dict get $poses macro location] ,]"
    puts "MACRO_STATUS=[dict get $poses macro status]"
}
set ::env(SCRIPTS_DIR) /fixture
set ::env(STEP_DIR) /fixture
set ::env(FP_MACRO_HORIZONTAL_HALO) 10
set ::env(FP_MACRO_VERTICAL_HALO) 10
''' + '\nsource {' + str(script) + '}\n')
    result = subprocess.run(['openroad', '-exit', str(fixture)], text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    assert result.returncode == 0, result.stdout
    for expected in ['STD_LOCATION=10,20', 'STD_ORIENTATION=MY', 'STD_STATUS=UNPLACED',
                     'MACRO_LOCATION=30,40', 'MACRO_STATUS=LOCKED']:
        assert expected in result.stdout, result.stdout
