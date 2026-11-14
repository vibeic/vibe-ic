"""Only an input-requested pair may expand a known-answer test sequence."""
import copy
import json

import pytest
import known_answer_vector as vectors
import known_answer_vector_tb_gen as generator
import test_v1_17_39_plain_design_front_door_widths as fixture


@pytest.mark.parametrize('input_text', [
    'AES FIPS-197 verification must drive a complete encrypt/decrypt round-trip.',
    'AES FIPS-197 verification must drive a complete encrypt/decrypt round-trip. Do not reset between encrypt and decrypt.',
    'AES FIPS-197：經自建 TB 由 register interface 驅動完整 encrypt/decrypt round-trip。',
])
def test_explicit_roundtrip_reaches_the_consumed_case(input_text):
    result = vectors.extract({'phase1_prompt.md': input_text})
    assert result['vectors']
    assert all(case.get('round_trip') is True for case in result['vectors']), 'The explicit input round-trip was lost before L10 consumption'
    assert all('plaintext' in case['inputs'] and 'ciphertext' in case['expected_outputs'] for case in result['vectors'])


@pytest.mark.parametrize('prompt', [
    'AES FIPS-197 verification uses the named vectors.',
    'AES FIPS-197: encryption only. Do not test decryption.',
    'AES FIPS-197: do not require an encrypt/decrypt round-trip.',
    'AES FIPS-197: does not require a complete encrypt/decrypt round-trip.',
])
def test_unstated_or_excluded_pair_is_not_invented(prompt):
    result = vectors.extract({'phase1_prompt.md': prompt,
        'vendor_theory.md': 'Verification must drive a complete encrypt/decrypt round-trip.'})
    assert result['vectors']
    assert all(not case.get('round_trip') for case in result['vectors'])


def _project(tmp_path, reverse_encoding=True):
    project = fixture._project(tmp_path)
    if reverse_encoding:
        table = fixture._l15()
        for item in table['fields']['tables']:
            if item['name'].endswith('OPERATION'):
                item['rows'].append('0x2 | AES_DEC | Decryption.')
        (project / 'phase1/generated_docs/L15_ENCODING_TABLES.json').write_text(json.dumps(table))
    case = copy.deepcopy(fixture.CASE)
    case['round_trip'] = True
    return project, case


def test_bus_roundtrip_drives_and_compares_both_operations(tmp_path):
    project, case = _project(tmp_path)
    text, why = generator.emit_case_register_bus(project, case, 'block_cipher_core', fixture.PORTS)
    assert text is not None, why
    enc = "bus_write(12'h020, 32'h00000105)"
    dec = "bus_write(12'h020, 32'h00000106)"
    assert enc in text and dec in text, 'The input requested encrypt then decrypt, but no reverse operation was emitted'
    assert text.index(enc) < text.index(dec)
    assert "bus_write(12'h060, 32'hd8e0c469)" in text, 'Decrypt must receive the checked ciphertext'
    assert "if (rdata !== 32'h33221100)" in text, 'Decrypt must compare against the input plaintext'
    assert "rst_ni = 1'b0" not in text[text.index(dec):], 'Keep the same live DUT for the paired sequence'


def test_missing_reverse_encoding_is_not_guessed(tmp_path):
    project, case = _project(tmp_path, reverse_encoding=False)
    text, why = generator.emit_case_register_bus(project, case, 'block_cipher_core', fixture.PORTS)
    assert text is None, 'An enc-only result cannot satisfy the required round-trip'
    assert 'AES_DEC' in why


def test_port_only_emitter_does_not_claim_an_unimplemented_pair():
    case = copy.deepcopy(fixture.CASE)
    case['round_trip'] = True
    ports = [('input', '[127:0]', 'key'), ('input', '[127:0]', 'plaintext'),
             ('output', '[127:0]', 'ciphertext')]
    text, why = generator.emit_case_oracle_from_ports(case, 'port_cipher', ports)
    assert text is None, 'A single-direction port test is not a round-trip'
    assert why
