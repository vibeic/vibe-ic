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
