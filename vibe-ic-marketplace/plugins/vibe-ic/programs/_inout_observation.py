"""Explicit external tri-net stimulus and observations for an opted-in cocotb model.

The reference author supplies the expected release mask and binary data; the
helper never derives expectations from the DUT or silently converts X/Z to 0.
All driven bits and HDL Z-mask bits are checked on both simulators. Icarus
additionally independently observes the actual four-state resolved wire.
"""
def drive(dut, port, enable_mask, data):
    getattr(dut, port + "__drive_data").value = data
    getattr(dut, port + "__drive_en").value = enable_mask


def observe(dut, port, expected_z, expected_data):
    import cocotb

    # Keep the HDL comparison: Verilator preserves its enable information
    # even though its VPI value read cannot represent Z.
    actual = str(getattr(dut, port).value).upper()
    width = len(actual)
    limit = 1 << width
    assert isinstance(expected_z, int) and 0 <= expected_z < limit
    assert isinstance(expected_data, int) and 0 <= expected_data < limit
    z = getattr(dut, port + "__is_z").value
    assert int(z) == expected_z, f"{port}: Z mismatch {z} != {expected_z:0{width}b}"
    sim = cocotb.SIM_NAME.lower()
    assert "icarus" in sim or "verilator" in sim, f"Unsupported simulator: {sim}"
    for bit in range(width):
        if (expected_z >> bit) & 1:
            if "icarus" in sim:
                assert actual[-1-bit] == "Z", f"{port}: native four-state Z mismatch {actual}, bit {bit}"
        else:
            assert actual[-1-bit] == str((expected_data >> bit) & 1), (
                f"{port}: driven binary sample mismatch {actual}, bit {bit}")
