import pytest

from test_atpg_library_corner_selection import (
    IO,
    STD,
    _assert_selection_missing,
    _assert_transport,
    _config,
    _run_adapter,
)


PAD_VIEWS = {
    "cell": '''library(aux) { cell("IO_IN") { pad_cell : true;
pin(PAD) { direction:input; }
pin(Y) { direction:output; function:"PAD"; } } }'''.replace("\n", " "),
    "pin": '''library(aux) {
cell(IO_IN) {
pin(PAD) { direction:input; is_pad : true; }
pin(Y) { direction:output; function:"PAD"; }
}
}''',
    "pg_pin": '''library(aux) { cell("IO_IN") {
pg_pin(RAIL) { pg_type:primary_power; is_pad : true; }
pin(PAD) { direction:input; }
pin(Y) { direction:output; function:"PAD"; } } }'''.replace("\n", " "),
    "pg_pin_punctuation": '''library(aux) { cell("IO_IN") {
pg_pin("RAIL!") { pg_type:primary_power; is_pad : true; }
pin(PAD) { direction:input; }
pin(Y) { direction:output; function:"PAD"; } } }'''.replace("\n", " "),
    "quoted_boolean": '''library(aux) { cell("IO_IN") {
pin(PAD) { direction:input; is_pad : "true"; }
pin(Y) { direction:output; function:"PAD"; } } }'''.replace("\n", " "),
    "header_comment_pg": '''library(aux) { cell(IO_IN) {
pg_pin(RAIL) /* role */ { pg_type:primary_power; is_pad:true; }
pin(PAD) { direction:input; }
pin(Y) { direction:output; function:"PAD"; } } }''',
    "attribute_comment_before_colon": '''library(aux) { cell(IO_IN) {
pg_pin(RAIL) { pg_type:primary_power; is_pad /* role */ : true; }
pin(PAD) { direction:input; }
pin(Y) { direction:output; function:"PAD"; } } }''',
    "attribute_comment_after_colon": '''library(aux) { cell(IO_IN) {
pg_pin(RAIL) { pg_type:primary_power; is_pad: /* role */ true; }
pin(PAD) { direction:input; }
pin(Y) { direction:output; function:"PAD"; } } }''',
    "quoted_name_brace": '''library(aux) { cell(IO_IN) {
pg_pin("RAIL{!") { pg_type:primary_power; is_pad:true; }
pin(PAD) { direction:input; }
pin(Y) { direction:output; function:"PAD"; } } }''',
    "quoted_name_literal_comment": '''library(aux) { cell(IO_IN) {
pg_pin("RAIL/*literal*/") { pg_type:primary_power; is_pad:true; }
pin(PAD) { direction:input; }
pin(Y) { direction:output; function:"PAD"; } } }''',
    "cell_header_comment": '''library(aux) { cell(IO_IN) /* role */ {
pad_cell:true;
pin(PAD) { direction:input; }
pin(Y) { direction:output; function:"PAD"; } } }''',
    "cell_word_comment": '''library(aux) { cell /* role */ (IO_IN) {
pad_cell:true;
pin(PAD) { direction:input; }
pin(Y) { direction:output; function:"PAD"; } } }''',
}


@pytest.fixture
def views(tmp_path):
    files = {key: tmp_path / name for key, name in (
        ("std", "base.lib"), ("other_std", "alternate_base.lib"),
        ("io", "payload_a.lib"), ("other_io", "payload_b.lib"))}
    for key, path in files.items():
        path.write_text(STD if key in {"std", "other_std"} else IO)
    return files


@pytest.mark.parametrize("kind", ["transition", "path_delay"])
@pytest.mark.parametrize("role", list(PAD_VIEWS))
@pytest.mark.parametrize("filename", ["looks_tt.lib", "looks_ss.lib"])
def test_flat_extra_declared_pad_requires_corner_authority(
        tmp_path, monkeypatch, views, kind, role, filename):
    provider = tmp_path / filename
    provider.write_text(PAD_VIEWS[role])
    config = _config(views, EXTRA_LIBS=[str(provider)])
    result, calls = _run_adapter(tmp_path, monkeypatch, kind, config)
    _assert_selection_missing(result, calls, "nom_tt")


@pytest.mark.parametrize("kind", ["transition", "path_delay"])
@pytest.mark.parametrize("field", ["LIB", "CELL_LIBS"])
def test_flat_main_declared_pad_requires_corner_authority(
        tmp_path, monkeypatch, views, kind, field):
    views["io"].write_text(PAD_VIEWS["cell"])
    config = _config(views, **{field: [str(views["std"]), str(views["io"])]})
    result, calls = _run_adapter(tmp_path, monkeypatch, kind, config)
    _assert_selection_missing(result, calls, "nom_tt")


@pytest.mark.parametrize("kind", ["transition", "path_delay"])
@pytest.mark.parametrize("role", list(PAD_VIEWS))
def test_matching_extra_roster_transports_declared_pad(
        tmp_path, monkeypatch, views, kind, role):
    views["io"].write_text(PAD_VIEWS[role])
    config = _config(views, EXTRA_LIBS={"nom_*": [str(views["io"])]})
    result, calls = _run_adapter(tmp_path, monkeypatch, kind, config)
    _assert_transport(result, calls, [views["std"], views["io"]])


@pytest.mark.parametrize("kind", ["transition", "path_delay"])
def test_same_canonical_provider_can_use_mapped_authority_without_duplicate_transport(
        tmp_path, monkeypatch, views, kind):
    views["io"].write_text(PAD_VIEWS["cell"])
    alias = tmp_path / "same_payload.lib"
    alias.symlink_to(views["io"].name)
    config = _config(views, LIB=[str(views["std"]), str(alias)],
                     PAD_LIBS={"nom_*": [str(views["io"])]})
    result, calls = _run_adapter(tmp_path, monkeypatch, kind, config)
    _assert_transport(result, calls, [views["std"], alias])


@pytest.mark.parametrize("kind", ["transition", "path_delay"])
def test_different_provider_cannot_lend_its_mapped_authority(
        tmp_path, monkeypatch, views, kind):
    for key in ("io", "other_io"):
        views[key].write_text(PAD_VIEWS["cell"])
    config = _config(views, LIB=[str(views["std"]), str(views["io"])],
                     PAD_LIBS={"nom_*": [str(views["other_io"])]})
    result, calls = _run_adapter(tmp_path, monkeypatch, kind, config)
    _assert_selection_missing(result, calls, "nom_tt")


@pytest.mark.parametrize("kind", ["transition", "path_delay"])
@pytest.mark.parametrize("reverse", [False, True])
def test_unbound_provider_does_not_resolve_ambiguous_matching_rosters(
        tmp_path, monkeypatch, views, kind, reverse):
    for key in ("io", "other_io"):
        views[key].write_text(PAD_VIEWS["cell"])
    rosters = [("nom_*", [str(views["io"])]), ("*", [str(views["other_io"])])]
    config = _config(views, LIB=[str(views["std"]), str(views["io"])],
                     PAD_LIBS=dict(reversed(rosters) if reverse else rosters))
    result, calls = _run_adapter(tmp_path, monkeypatch, kind, config)
    _assert_selection_missing(result, calls, "nom_tt")


@pytest.mark.parametrize("kind", ["transition", "path_delay"])
@pytest.mark.parametrize("field", ["LIB", "EXTRA_LIBS"])
def test_no_requested_corner_preserves_explicit_flat_pad_transport(
        tmp_path, monkeypatch, views, kind, field):
    views["io"].write_text(PAD_VIEWS["cell"])
    config = _config(views, LIB=[str(views["std"])])
    config.pop("DEFAULT_CORNER")
    config[field] = ([str(views["std"]), str(views["io"])] if field == "LIB"
                     else [str(views["io"])])
    result, calls = _run_adapter(tmp_path, monkeypatch, kind, config)
    _assert_transport(result, calls, [views["std"], views["io"]])


@pytest.mark.parametrize("kind", ["transition", "path_delay"])
def test_unused_pad_in_a_needed_macro_file_does_not_restrict_the_macro(
        tmp_path, monkeypatch, views, kind):
    views["io"].write_text(IO.rsplit("}", 1)[0] + '''
cell(UNUSED_CONNECTION) { pad_cell:true; pin(TERMINAL) { direction:inout; } }
}''')
    config = _config(views, EXTRA_LIBS=[str(views["io"])])
    result, calls = _run_adapter(tmp_path, monkeypatch, kind, config)
    _assert_transport(result, calls, [views["std"], views["io"]])


@pytest.mark.parametrize("kind", ["transition", "path_delay"])
@pytest.mark.parametrize("text", [
    "/* pad_cell:true; pin(PAD) { is_pad:true; } } */",
    "// pad_cell:true; is_pad:true;\n",
    'cell_footprint:"pad_cell:true; is_pad:true; cell(FAKE) { pad_cell:true; }";',
], ids=["block_comment", "line_comment", "quoted_attribute"])
def test_comments_and_strings_do_not_declare_a_pad_role(
        tmp_path, monkeypatch, views, kind, text):
    views["io"].write_text(IO.replace("cell(IO_IN) {", "cell(IO_IN) { " + text))
    config = _config(views, EXTRA_LIBS=[str(views["io"])])
    result, calls = _run_adapter(tmp_path, monkeypatch, kind, config)
    _assert_transport(result, calls, [views["std"], views["io"]])
