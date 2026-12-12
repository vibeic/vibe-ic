"""Two contributor-derived public document gaps on the canonical99 schema."""
from itertools import permutations
import json
from pathlib import Path
import sys

import pytest

PROGRAMS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROGRAMS))
import phase1_doc_one_shot_runner as producer
from _specrtl_common import extract_spec_contract

FIXTURES = Path(__file__).parent / "fixtures/phase1_local/typed_port_and_subject_url"


def publish(tmp_path, text):
    docs = {"interfaces.md": text}
    gen = producer.gen_l1_datasheet(tmp_path, docs)
    l1 = json.loads(Path(gen.path).read_text())
    l9 = json.loads(Path(producer.gen_l9_integration_spec(tmp_path, docs, {}).path).read_text())
    return l1, l9


def _table(width, name="sample_o", typ="logic"):
    return ("Signal | Direction | Type | Width | Description\n"
            "---|---|---|---|---\n"
            f"{name} | output | {typ} | {width} | Sample indication.\n")


_SCALAR = ("Signal | Direction | Type | Description\n---|---|---|---\n"
           "sample_o | output | logic | Sample indication.\n")
_BUS = "Signal | Direction | Width\n---|---|---\nsample_o | output | 5\n"


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("partial, stated, bits", [(_SCALAR, _table("1"), 1), (_table(""), _BUS, 5)],
                         ids=["default", "blank"])
def test_width_evidence_follows_the_declaration(tmp_path, reverse, partial, stated, bits):
    sources = [("partial.md", partial), ("stated.md", stated)]
    docs = dict(reversed(sources) if reverse else sources)
    l1 = json.loads(producer.gen_l1_datasheet(tmp_path, docs).path.read_text())
    pin, = l1["pin_table"]
    assert (pin["type_ref"], pin["width"], pin["evidence"]) == ("logic", bits, "input/docs/stated.md")


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("other", ["", "5", "5-bit"], ids=["blank", "same", "equivalent"])
def test_declared_width_survives_typed_table_merge(tmp_path, reverse, other):
    rows = [_table(other), _table("5")]
    l1, l9 = publish(tmp_path, "\n".join(rows[::-1] if reverse else rows))
    for ports in (l1["pin_table"], l9["ports"], l9["top_ports"], l9["top_module_pins"]):
        pin, = ports
        assert pin["name"] == "sample_o" and pin["type_ref"] == "logic"
        assert (pin["width"], pin["msb"], pin["lsb"]) == (5, 4, 0)


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("split", [False, True], ids=["typed", "blank-and-width"])
def test_instance_connection_cannot_contradict_a_declared_output(tmp_path, reverse, split):
    publish(tmp_path, _table("9", name="state"))
    sources = [("port.md", _table("5", name="state"))]
    if split:
        sources = [("type.md", _table("", name="state")), ("port.md", _BUS.replace("sample_o", "state"))]
    sources.append(("use.md", "```systemverilog\nexample u_example (\n .state(result)\n);\n```\n"))
    docs = dict(reversed(sources) if reverse else sources)
    l1 = json.loads(producer.gen_l1_datasheet(tmp_path, docs).path.read_text())
    l9 = json.loads(producer.gen_l9_integration_spec(tmp_path, docs, {}).path.read_text())
    for ports in (l1["pin_table"], l9["ports"], l9["top_ports"], l9["top_module_pins"]):
        pin, = ports
        assert (pin["name"], pin["mode"], pin["type_ref"]) == ("state", "output", "logic")
        assert (pin["width"], pin["msb"], pin["lsb"], pin["evidence"]) == (5, 4, 0, "input/docs/port.md")


@pytest.mark.parametrize("reverse", [False, True])
def test_equivalent_symbolic_ranges_merge_without_resolving_them(tmp_path, reverse):
    widths = ["[N-1:0]", "[N - 1:0]"]
    if reverse:
        widths.reverse()
    l1, l9 = publish(tmp_path, "\n".join(_table(w) for w in widths))
    for ports in (l1["pin_table"], l9["ports"], l9["top_ports"], l9["top_module_pins"]):
        pin, = ports
        assert pin["width"] in widths and pin["width_symbolic"] == "N-1:0"


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("rows", [
    (_table("1"), _table("5")),
    (_table("", name="sample_o[0:0]"), _table("5")),
    (_SCALAR, _table("5")),
    (_SCALAR, _table("[N-1:0]")),
    ("```systemverilog\nmodule example (\n  output logic sample_o\n);\nendmodule\n```\n",
     _table("5")),
    (_table("WIDTH"), _table("5")),
    (_table(""), _table("", typ="transport_pkg::reply_t")),
    (_table(""), _BUS.replace("output", "input")),
    (_table("[N-1:0]"), _table("[M - 1:0]")),
], ids=["explicit", "range", "no-width-column", "symbolic", "hdl", "unparsed", "type", "direction",
        "different-symbols"])
def test_typed_port_conflicts_cannot_be_ranked_by_order(tmp_path, reverse, rows):
    with pytest.raises(ValueError, match="conflicting.*sample_o"):
        publish(tmp_path, "\n".join(rows[::-1] if reverse else rows))


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("mention", ["state", "state (output)", "state[4:0]", "state - active in idle"])
def test_ports_list_does_not_invent_an_opposite_direction(tmp_path, reverse, mention):
    publish(tmp_path, _table("1", name="state"))
    parts = [_table("5", name="state"), f"Ports:\n- {mention}\n"]
    l1, l9 = publish(tmp_path, "\n".join(parts[::-1] if reverse else parts))
    for ports in (l1["pin_table"], l9["ports"], l9["top_ports"], l9["top_module_pins"]):
        pin, = ports
        assert (pin["name"], pin["mode"], pin["width"], pin["msb"], pin["lsb"]) == (
            "state", "output", 5, 4, 0)


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("tag", ["input", "input, clock", "input [4:0]", "5-bit input"])
def test_explicit_input_in_ports_list_conflicts_with_output(tmp_path, reverse, tag):
    parts = [_table("5", name="state"), f"Ports:\n- state ({tag})\n"]
    with pytest.raises(ValueError, match="conflicting.*state"):
        publish(tmp_path, "\n".join(parts[::-1] if reverse else parts))


@pytest.mark.parametrize("order", permutations(range(3)))
def test_blank_cannot_hide_two_different_declared_widths(tmp_path, order):
    parts = [_BUS, _BUS.replace("5", "9"), _table("")]
    with pytest.raises(ValueError, match="conflicting.*sample_o"):
        publish(tmp_path, "\n".join(parts[i] for i in order))


@pytest.mark.parametrize("name", ["directed_direction_first.md", "directed_type_first.md"])
def test_directed_nominal_type_survives_producer_and_both_projections(tmp_path, name):
    l1, l9 = publish(tmp_path, (FIXTURES / name).read_text())
    promoted = producer._promote_l1_pins_to_l9_ports(l1["pin_table"], None)
    for pins in [l1["pin_table"], l9["ports"], l9["top_ports"], l9["top_module_pins"], promoted]:
        rows = {p["name"]: p for p in pins}
        assert "reply_i" in rows, "DIRECTED_TYPE_ROW_LOST"
        assert rows["reply_i"].get("type_ref") == "transport_pkg::reply_t"
        assert rows["reply_i"].get("width") is None
        assert rows["reply_i"]["width_symbolic"] == "transport_pkg::reply_t"
        assert rows["ready_o"].get("type_ref") == "logic"
        assert rows["ready_o"]["width"] == 1
    mirrored = {"pin_table": []}
    assert producer._v1_6_555_crosswalk_l9_ports_to_l1_pin_table(mirrored, l9["ports"])
    reply = next(p for p in mirrored["pin_table"] if p["name"] == "reply_i")
    assert reply["type_ref"] == "transport_pkg::reply_t"
    assert reply["width_symbolic"] == "transport_pkg::reply_t" and reply.get("width") is None
    contract = extract_spec_contract(json.dumps(l9), is_json=True, confirm=False)
    assert next(p for p in contract.ports if p.name == "reply_i").width == 0
    assert next(p for p in contract.ports if p.name == "ready_o").width == 1


def test_symbolic_projection_without_literal_is_unknown_in_real_consumer():
    contract = extract_spec_contract(json.dumps({"ports": [{"name": "reply_i", "dir": "input", "type_ref": "transport_pkg::reply_t", "width_symbolic": "transport_pkg::reply_t"}]}), is_json=True, confirm=False)
    assert contract.ports[0].width == 0


def test_preceding_url_subject_reaches_normal_l9(tmp_path):
    text = (FIXTURES / "preceding_url.md").read_text()
    assert producer._doc_module_name_label_or_inline({"interfaces.md": text}) == "sha256"
    _l1, l9 = publish(tmp_path, text)
    assert l9["top_module"] == "sha256"
    assert l9["top_module_status"] == "declared_in_input"


def test_real_hdl_comment_does_not_become_a_url_subject(tmp_path):
    text = "// " + (FIXTURES / "preceding_url.md").read_text()
    assert producer._doc_module_name_label_or_inline({"interfaces.md": text}) is None
    block_comment = "/* " + (FIXTURES / "preceding_url.md").read_text() + " */"
    assert producer._doc_module_name_label_or_inline({"interfaces.md": block_comment}) is None
    _l1, l9 = publish(tmp_path, text)
    assert l9["top_module"] is None and l9["top_module_status"] == "top_undeclared"


def test_explicit_wrapper_stays_above_url_interface_subject(tmp_path):
    text = (FIXTURES / "preceding_url.md").read_text() + "\nThe top module is `wrapper_top`.\n"
    _l1, l9 = publish(tmp_path, text)
    assert l9["top_module"] == "wrapper_top"
    assert l9["top_module_status"] == "declared_in_input"


def test_url_subject_conflict_cannot_select_the_other_interface(tmp_path):
    text = (FIXTURES / "preceding_url.md").read_text() + "\nthe module `other_engine` has the following hardware interfaces defined\n"
    _l1, l9 = publish(tmp_path, text)
    assert l9["top_module"] is None and l9["top_module_status"] == "top_undeclared"
