"""A documented GCM procedure supplements, never impersonates, a KAT."""
import copy
import json
import pytest
import known_answer_vector as vectors
import known_answer_vector_tb_gen as generator
import test_v1_17_39_plain_design_front_door_widths as fixture

GUIDE = '''The registers are little-endian.
GCM uses a fixed IV length of 96 bits and a fixed tag length of 128 bits.
### GCM Encryption
Software configures MODE=AES_GCM, OPERATION=AES_ENC.
Write CTRL_GCM_SHADOWED.PHASE to GCM_INIT, then GCM_AAD, GCM_TEXT and GCM_TAG.
NUM_VALID_BYTES is 16 for each full block. Software writes the key and the 96-bit IV,
then inputs AAD and plaintext, reads ciphertext and the final authentication tag.
### GCM Decryption
Software configures MODE=AES_GCM, OPERATION=AES_DEC and repeats the procedure.
Software compares the final authentication tag against the expected tag.
'''


def test_full_procedure_is_retained_as_self_consistent_supplement():
    result = vectors.extract({'phase1_prompt.md': 'AES FIPS-197 verification.',
                              'programmers_guide.md': GUIDE})
    assert result['vectors']
    assert all(c.get('gcm_round_trip') is True for c in result['vectors'])
    assert all(c.get('gcm_procedure_evidence') == 'programmers_guide.md' for c in result['vectors'])
    assert all(c['parameters']['mode'] == 'ECB' for c in result['vectors']), 'Do not relabel ECB KATs as GCM vectors'


@pytest.mark.parametrize('text', [
    'AES cites SP 800-38D for the inc32 counter definition.',
    'AES supports GCM with a 96-bit IV and 128-bit tag.',
    GUIDE.split('### GCM Decryption')[0],
])
def test_a_reference_or_capability_alone_is_not_a_procedure(text):
    result = vectors.extract({'phase1_prompt.md': 'AES FIPS-197 verification.',
                              'context.md': text})
    assert result['vectors']
    assert all(not c.get('gcm_round_trip') for c in result['vectors'])


def _project(tmp_path, *, enabled=1, missing_phase=False):
    declaration = fixture.DUT if enabled is None else fixture.DUT.replace(
        'parameter int ADDR_W', f'parameter bit AESGCMEnable={enabled}, parameter int ADDR_W', 1)
    project = fixture._project(tmp_path, dut_text=declaration)
    (project/'phase1/input_doc/programmers_guide.md').write_text(GUIDE)
    l4 = fixture._l4()
    l4['registers'].append(fixture._reg('CTRL_GCM_SHADOWED', '0xe0', [('PHASE', 4), ('NUM_VALID_BYTES', 10)]))
    l4['registers'][-1]['fields'][0]['msb'] = 9
    l4['registers'][-1]['fields'][1]['msb'] = 14
    for reg in l4['registers']:
        if reg['name'] == 'STATUS':reg['fields'].append({'field_name':'INPUT_READY','lsb':4,'msb':4})
    for i in range(4):l4['registers'].append(fixture._reg(f'IV_{i}', hex(0x90+4*i)))
    l15=fixture._l15()
    for table in l15['fields']['tables']:
        if table['name'].endswith('MODE'):table['rows'].append('0x20 | AES_GCM | Galois/counter mode.')
        if table['name'].endswith('OPERATION'):table['rows'].append('0x2 | AES_DEC | Decryption.')
    l15['fields']['tables'].append({'name':'CTRL_GCM_SHADOWED . PHASE','rows':[
        '0x01 | GCM_INIT | Initialization.', '0x04 | GCM_AAD | AAD.',
        '0x08 | GCM_TEXT | Text.', *([] if missing_phase else ['0x20 | GCM_TAG | Tag.'])]})
    (project/'phase1/generated_docs/L4_REGMAP.json').write_text(json.dumps(l4))
    (project/'phase1/generated_docs/L15_ENCODING_TABLES.json').write_text(json.dumps(l15))
    case=copy.deepcopy(fixture.CASE);case.update(gcm_round_trip=True,gcm_procedure_evidence='programmers_guide.md')
    return project,case


def test_bus_procedure_uses_input_addresses_encodings_and_compares_tag(tmp_path):
    project,case=_project(tmp_path)
    text,why=generator.emit_case_register_bus(project,case,'block_cipher_core',fixture.PORTS)
    assert text is not None,why
    assert 'GCM self-consistent' in text
    assert "bus_write(12'h0e0, 32'h00004010)" in text, 'Phase and valid-byte positions must come from L4/L15'
    assert 'gcm_ciphertext' in text and 'gcm_tag_enc' in text
    assert 'gcm_tag_dec' in text and '!== gcm_tag_enc' in text, 'Tag equality must be executable'
    assert 'not an independent GCM known-answer vector' in text


def test_missing_tag_encoding_does_not_invent_a_phase(tmp_path):
    project,case=_project(tmp_path,missing_phase=True)
    text,why=generator.emit_case_register_bus(project,case,'block_cipher_core',fixture.PORTS)
    assert text is None
    assert 'GCM_TAG' in why


@pytest.mark.parametrize("enabled", [0, None])
def test_input_disabled_or_unresolved_gcm_keeps_the_existing_kat(tmp_path, enabled):
    project,case=_project(tmp_path,enabled=enabled)
    text,why=generator.emit_case_register_bus(project,case,'block_cipher_core',fixture.PORTS)
    assert text is not None,why
    assert 'gcm_ciphertext' not in text
    assert "if (rdata !== 32'hd8e0c469)" in text


def test_port_only_path_cannot_claim_the_register_procedure():
    case=copy.deepcopy(fixture.CASE);case['gcm_round_trip']=True
    text,why=generator.emit_case_oracle_from_ports(case,'port_cipher',[
        ('input','[127:0]','key'),('input','[127:0]','plaintext'),('output','[127:0]','ciphertext')])
    assert text is None
    assert 'GCM' in why


def test_other_instances_do_not_disable_the_selected_root(tmp_path):
    project,case=_project(tmp_path)
    rtl=project/'phase2/stage1/rtl'
    (rtl/'unused_container.sv').write_text('module unused_container; block_cipher_core #(.AESGCMEnable(0)) ignored(); endmodule\n')
    text,why=generator.emit_case_register_bus(project,case,'block_cipher_core',fixture.PORTS)
    assert text is not None,why
    assert 'gcm_ciphertext' in text, 'Capability belongs to the selected root, not an unrelated instance'


def test_frozen_bus_uses_input_feature_scope_without_rebinding_parameters(tmp_path):
    project,case=_project(tmp_path)
    gd=project/'phase1/generated_docs'
    (gd/'L9_INTEGRATION_SPEC.json').write_text(json.dumps({'top_module':'block_cipher_core'}))
    (gd/'L8_RTL_CONSTANTS.json').write_text(json.dumps({'parameters':[{'name':'AESGCMEnable','value':'0','override':True}]}))
    text,why=generator.emit_case_register_bus(project,case,'block_cipher_core',fixture.PORTS,parameters={})
    assert text is not None,why
    assert 'gcm_ciphertext' not in text
    assert 'block_cipher_core #(' not in text, 'Frozen consumer still receives no RTL parameter clause'


def test_unresolved_feature_override_never_reuses_the_opposite_default(tmp_path):
    project,case=_project(tmp_path)
    (project/'phase2/stage1/rtl/feature_pkg.sv').write_text('package feature_pkg; localparam bit Off=0; endpackage\n')
    text,why=generator.emit_case_register_bus(project,case,'block_cipher_core',fixture.PORTS,parameters={'AESGCMEnable':'feature_pkg::Off'})
    assert text is not None,why
    assert 'gcm_ciphertext' not in text, 'An unsupported scoped override cannot inherit enabled default1'
    assert '.AESGCMEnable(feature_pkg::Off)' in text, 'Actual DUT binding is preserved'
