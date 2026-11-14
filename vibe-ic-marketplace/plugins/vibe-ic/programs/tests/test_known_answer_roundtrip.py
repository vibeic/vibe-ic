"""Only an input-requested pair may expand a known-answer test sequence."""
import copy
import json

import pytest
import known_answer_vector as vectors
import known_answer_vector_tb_gen as generator
import test_v1_17_39_plain_design_front_door_widths as fixture


NON_REQUIREMENTS = [
    'Do not verify an encrypt/decrypt round-trip.',
    'You must not test an encrypt/decrypt round-trip.',
    'Encrypt/decrypt round-trip tests are optional.',
    'Never run encrypt/decrypt round-trip verification.',
    'The encrypt/decrypt round-trip test shall be skipped.',
    'No requirement exists for an encrypt/decrypt round-trip test.',
    'The device can perform an encrypt/decrypt round-trip; this describes capability, not a verification requirement.',
    'Historical example: "Verify an encrypt/decrypt round-trip." This quoted example is not this request.',
]


@pytest.mark.parametrize('sentence', NON_REQUIREMENTS + [
    'Verification must drive a complete encrypt/decrypt round-trip.',
    'Verification must drive a complete encrypt/decrypt round-trip. Do not reset between encrypt and decrypt.',
    '經自建 TB 由 register interface 驅動完整 encrypt/decrypt round-trip。',
    'Verification uses the named vectors.',
    'Encryption only. Do not test decryption.',
    'Do not require an encrypt/decrypt round-trip.',
    'Does not require a complete encrypt/decrypt round-trip.',
])
def test_prose_never_authors_a_roundtrip_flag_or_changes_the_plain_bench(sentence, tmp_path):
    prefix = 'AES FIPS-197 verification. '
    baseline = vectors.extract({'phase1_prompt.md': prefix})
    extracted = vectors.extract({'phase1_prompt.md': prefix + sentence})
    assert extracted == baseline, 'Only the Phase-1 author writes verification intent'
    assert all('round_trip' not in case for case in extracted['vectors'])
    project = fixture._project(tmp_path)
    first = extracted['vectors'][0]
    text, why = generator.emit_case_register_bus(project, first, 'block_cipher_core', fixture.PORTS)
    expected, reason = generator.emit_case_register_bus(project, baseline['vectors'][0], 'block_cipher_core', fixture.PORTS)
    assert text is not None, why
    assert expected is not None, reason
    assert text == expected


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
    sentence = 'Verify the complete encrypt/decrypt round-trip over the register bus.'
    source = project/'input/docs/verification.md'
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(sentence)
    case['round_trip_source'] = {'path':'input/docs/verification.md','sentence':sentence}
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
