from sdf_gate_sim import bind_sdf_model_scopes

MODELS = {'pads.v': '''
module pad (PAD, OUT, EN, IN);
 inout PAD; input OUT, EN; output IN;
 base native_pad (.PAD(PAD), .OUT(OUT), .EN(EN), .IN(IN));
endmodule
module base (PAD, OUT, EN, IN);
 inout PAD; input OUT, EN; output IN;
 assign IN = PAD;
 specify
  if (EN == 1'b1) (OUT => PAD) = (0, 0);
  (EN => IN) = (0, 0);
 endspecify
endmodule
'''}


def test_transparent_wrapper_only_changes_scope():
    sdf = '''(DELAYFILE (DIVIDER /)
 (CELL (CELLTYPE "chip") (INSTANCE)
  (DELAY (ABSOLUTE (INTERCONNECT p.OUT q.IN (1:2:3)))))
 (CELL (CELLTYPE "pad") (INSTANCE p)
  (DELAY (ABSOLUTE
   (COND EN==1'b1 (IOPATH OUT PAD (0.2:0.3:0.4)))
   (IOPATH EN IN (0.5:0.6:0.7))))))'''
    result = bind_sdf_model_scopes(sdf, MODELS)
    assert result == sdf.replace('(CELLTYPE "pad") (INSTANCE p)',
                                 '(CELLTYPE "base") (INSTANCE p/native_pad)')


def test_native_divider_and_no_second_rebinding():
    sdf = '(DELAYFILE (DIVIDER .) (CELL (CELLTYPE "pad") (INSTANCE p)))'
    result = bind_sdf_model_scopes(sdf, MODELS)
    assert '(INSTANCE p.native_pad)' in result
    assert bind_sdf_model_scopes(result, MODELS) == result


def test_logic_or_renamed_pin_is_not_transparent():
    sdf = '(CELL (CELLTYPE "pad") (INSTANCE p))'
    for text in [MODELS['pads.v'].replace('.EN(EN)', '.EN(1\'b1)'),
                 MODELS['pads.v'].replace('base native_pad', 'assign IN = PAD;\n base native_pad')]:
        assert bind_sdf_model_scopes(sdf, {'pads.v': text}) == sdf


def test_wrapper_with_own_paths_is_not_rebound():
    sdf = '(CELL (CELLTYPE "pad") (INSTANCE p))'
    models = {'pads.v': MODELS['pads.v'].replace('base native_pad',
              'specify (OUT => PAD) = (1, 1); endspecify\n base native_pad')}
    assert bind_sdf_model_scopes(sdf, models) == sdf
