"""Typed producer controls for a synthetic irrigation valve controller."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import phase1_doc_one_shot_runner as producer  # noqa: E402

SPEC = (Path(__file__).parent / "fixtures/phase1_typed_fields/irrigation_valve.md").read_text()


def _emit(tmp_path, generator, text, *args):
    source = tmp_path / "input/docs/spec.md"
    source.parent.mkdir(parents=True)
    source.write_text(text)
    return json.loads(generator(tmp_path, {source.name: text}, *args).path.read_text())


@pytest.mark.parametrize("declaration", [
    "CRC-16 uses a reflected polynomial 0xA001, initial value 0x3C51, and final XOR 0x6982.",
    "CRC-16 polynomial 0xA001 (reflected), init 0x3C51, XOR-out: `0x6982`.",
    "CRC-16 normal polynomial 0x8005, reflected polynomial 0xA001, "
    "init 0x3C51 and final XOR 0x6982.",
])
def test_crc_declared_polynomial_orientation_and_final_xor(tmp_path, declaration):
    doc = _emit(tmp_path, producer.gen_l3_cmd_protocol, declaration, {})
    crc = doc["crc_parameters"]
    assert (crc["polynomial_hex"], crc["polynomial_reflected_hex"]) == ("0x8005", "0xA001")
    assert (crc["init_hex"], crc["xorout_hex"]) == ("0x3C51", "0x6982")
    state = int(crc["init_hex"], 16)
    for byte in b"open":
        state ^= byte
        for _ in range(8):
            state = (state >> 1) ^ (int(crc["polynomial_reflected_hex"], 16) if state & 1 else 0)
    assert state ^ int(crc["xorout_hex"], 16) == 0xEAE4


def test_worked_checksum_is_not_a_parameter_declaration(tmp_path):
    doc = _emit(tmp_path, producer.gen_l3_cmd_protocol,
                "Worked example: CRC16 = 0x795A. State after final XOR = 0x85DE.", {})
    assert doc["crc_parameters"] is None
