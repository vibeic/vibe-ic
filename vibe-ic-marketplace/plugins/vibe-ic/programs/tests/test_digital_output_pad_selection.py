import io_pad_chip_top_gen as pads


def test_output_prefers_library_output_class_over_analog_and_gpio():
    classes = {'analog': 'PAD INOUT', 'gpio': 'PAD INOUT', 'driver': 'PAD OUTPUT'}
    sizes = {'analog': (10, 100), 'gpio': (20, 100), 'driver': (80, 100)}
    terminals = {master: 'BOND' for master in classes}
    master, kind, fallback = pads._select_master('output', classes, sizes,
                                                terminals=terminals)
    assert (master, kind, fallback) == ('driver', 'PAD OUTPUT', False)


def test_output_function_without_three_state_is_always_driven():
    pins = {'BOND': {'direction': 'output', 'is_pad': True, 'function': 'CORE'},
            'CORE': {'direction': 'input'}}
    faces = pads.PR.pad_cell_faces(pins, 'output')
    assert faces.refused == ''
    assert (faces.terminal, faces.core_pin, faces.ties) == ('BOND', 'CORE', {})


def test_bidirectional_terminal_still_requires_a_driver_enable():
    pins = {'BOND': {'direction': 'inout', 'is_pad': True, 'function': 'CORE'},
            'CORE': {'direction': 'input'}}
    faces = pads.PR.pad_cell_faces(pins, 'output')
    assert 'three_state' in faces.refused


def test_output_driver_must_be_a_distinct_library_input():
    for function in ("MISSING", "PAD", "OTHER"):
        pins = {"PAD": {"direction": "output", "is_pad": True, "function": function},
                "OTHER": {"direction": "output"}}
        faces = pads.PR.pad_cell_faces(pins, "output")
        assert faces.refused, function
        assert not faces.core_pin
