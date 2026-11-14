from pathlib import Path

import pytest

import _pad_ring as pads
import io_pad_chip_top_gen as chip


def _ports(tmp_path: Path, text: str):
    model = tmp_path / "pad.v"
    model.write_text(text)
    return chip.io_bus_ports([model])


def _pairs(tmp_path: Path, text: str):
    model = tmp_path / "rail.v"
    model.write_text(text)
    return pads.rail_model_connections(
        [model], "rail_join", options=("--no-synthesis-define",))


def test_parameterized_pad_port_range_is_elaborated(tmp_path):
    got = _ports(tmp_path, """module generic_pad(DM);
parameter WIDTH = 3;
input [WIDTH-1:0] DM;
endmodule
""")
    assert got == {"generic_pad": {"DM": (2, 0)}}


def test_pad_port_range_uses_the_active_preprocessor_branch(tmp_path):
    got = _ports(tmp_path, """module generic_pad(DM);
`ifdef NARROW
input [3:0] DM;
`else
input [7:0] DM;
`endif
endmodule
""")
    assert got == {"generic_pad": {"DM": (7, 0)}}


def test_one_bit_indexed_pad_port_keeps_its_connection_range(tmp_path):
    got = _ports(tmp_path, "module generic_pad(DM); input [0:0] DM; endmodule\n")
    assert got == {"generic_pad": {"DM": (0, 0)}}


@pytest.mark.parametrize("timing", ["", "specify\nendspecify\n"])
def test_an_actual_direct_inout_identity_is_a_rail_connection(tmp_path, timing):
    got = _pairs(tmp_path, "module rail_join(A, B); inout A, B;\n"
                 + timing + "assign A = B; endmodule\n")
    assert got == [("A", "B")]


def test_an_inactive_identity_does_not_hide_active_model_behavior(tmp_path):
    got = _pairs(tmp_path, """`ifdef ENABLE_ALIAS
module rail_join(A, B); inout A, B; assign A = B; endmodule
`else
module rail_join(A, B); inout A, B; assign A = ~B; endmodule
`endif
""")
    assert not got


@pytest.mark.parametrize("body", [
    "assign A = B; assign C = 1'b1;",
    "assign #5 A = B;",
    "assign A = ~B;",
    "",
    "wire internal; assign internal = B; assign A = internal;",
])
def test_every_connection_must_be_an_untimed_direct_port_identity(tmp_path, body):
    got = _pairs(tmp_path, f"module rail_join(A, B, C); inout A, B, C; {body} endmodule\n")
    assert not got


def test_configured_pad_reader_uses_actual_models_and_power_define(tmp_path):
    model = tmp_path / 'pad.v'
    model.write_text('''module generic_pad(DM);
`ifdef CHIP_POWER
input [3:0] DM;
`else
input [7:0] DM;
`endif
endmodule
''')
    config = {'PDK': 'example-pdk', 'STD_CELL_LIBRARY': 'example_cells',
              'PAD_VERILOG_MODELS': [str(model)], 'VERILOG_POWER_DEFINE': 'CHIP_POWER',
              'VERILOG_DEFINES': [], 'VERILOG_INCLUDE_DIRS': [str(tmp_path)]}
    paths, defines, includes = chip.io_model_context(config)
    assert paths == [model]
    assert chip.io_bus_ports(paths, defines=defines, include_dirs=includes)['generic_pad']['DM'] == (3, 0)


def test_pad_reader_uses_include_directory_with_spaces(tmp_path):
    includes = tmp_path / 'model includes'
    includes.mkdir()
    (includes / 'width.vh').write_text('`define PAD_WIDTH 4\n')
    model = tmp_path / 'pad model.v'
    model.write_text('''`include "width.vh"
module generic_pad(DM);
`ifdef ENABLE_PAD
input [`PAD_WIDTH-1:0] DM;
`else
input [1:0] DM;
`endif
endmodule
''')
    got = chip.io_bus_ports([model], defines=['ENABLE_PAD'], include_dirs=[includes])
    assert got['generic_pad']['DM'] == (3, 0)


def test_pad_models_share_native_preprocessor_defines_across_files(tmp_path):
    first, second = tmp_path / 'first.v', tmp_path / 'second.v'
    first.write_text('`define ACTUAL_WIDTH 3\nmodule first(input A); endmodule\n')
    second.write_text('module second(input [`ACTUAL_WIDTH-1:0] D); endmodule\n')
    assert chip.io_bus_ports([first, second])['second']['D'] == (2, 0)


def test_standalone_sky130_reads_native_pdk_model_selection():
    import os
    pytest.importorskip('librelane')
    root = os.environ.get('PDK_ROOT')
    if not root or not (Path(root) / 'sky130A').is_dir():
        pytest.skip('installed Sky130 PDK required')
    models, defines, includes = chip.io_model_context(None, pdk_root=root, pdk='sky130A')
    ports = chip.io_bus_ports(models, defines=defines, include_dirs=includes)
    assert ports['sky130_ef_io__gpiov2_pad']['DM'] == (2, 0)


@pytest.mark.parametrize('pdk', ['sky130A', 'gf180mcuD', 'ihp-sg13g2'])
def test_standalone_native_pdk_models_are_readable(pdk):
    import os
    pytest.importorskip('librelane')
    root = os.environ.get('PDK_ROOT')
    if not root or not (Path(root) / pdk).is_dir():
        pytest.skip('installed PDK required')
    models, defines, includes = chip.io_model_context(None, pdk_root=root, pdk=pdk)
    assert models
    assert isinstance(chip.io_bus_ports(models, defines=defines, include_dirs=includes), dict)


@pytest.mark.parametrize('bus,expected', [('[2:0]', (2, 0)), ('[4:4]', (4, 4)), ('[0:0]', (0, 0))])
@pytest.mark.parametrize('reverse', [False, True])
def test_scalar_view_does_not_conflict_with_an_indexed_bus_view(tmp_path, bus, expected, reverse):
    scalar, indexed = tmp_path / 'scalar.v', tmp_path / 'indexed.v'
    scalar.write_text('module pad(input D); endmodule\n')
    indexed.write_text(f'module pad(input {bus} D); endmodule\n')
    models = [indexed, scalar] if reverse else [scalar, indexed]
    assert chip.io_bus_ports(models) == {'pad': {'D': expected}}


def test_scalar_ports_are_not_reported_as_bus_declarations(tmp_path):
    assert _ports(tmp_path, 'module pad(input D); endmodule\n') == {}


def test_only_configured_models_supply_bus_ranges(tmp_path):
    selected, extra = tmp_path / 'selected.v', tmp_path / 'extra.v'
    selected.write_text('module other(input A); endmodule\n')
    extra.write_text('module pad(input [4:0] ref_sel); endmodule\n')
    config = {'PDK': 'test', 'STD_CELL_LIBRARY': 'cells',
              'PAD_VERILOG_MODELS': [str(selected)]}
    pairs = [(f'ref_sel[{index}]', f'signal_{index}') for index in range(5)]
    models, defines, includes = chip.io_model_context(config)
    buses = chip.io_bus_ports(models, defines=defines, include_dirs=includes)
    with pytest.raises(chip.Refusal) as error:
        chip._named_connections('u', 'pad', pairs, buses)
    assert error.value.rule == 'PAD_BUS_PIN_UNDECLARED'
    config['PAD_VERILOG_MODELS'].append(str(extra))
    models, defines, includes = chip.io_model_context(config)
    buses = chip.io_bus_ports(models, defines=defines, include_dirs=includes)
    assert chip._named_connections('u', 'pad', pairs, buses) == [
        '.ref_sel({signal_4, signal_3, signal_2, signal_1, signal_0})']
