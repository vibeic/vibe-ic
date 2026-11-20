"""Typed environment contracts: refused when unfounded; one cited assume when valid."""

import json

import pytest

import environment_contracts as E

PORTS = {"clk_b": {"direction": "input", "bits": [2]}, "rst_b_ni": {"direction": "input", "bits": [3]},
         "rst_a_ni": {"direction": "input", "bits": [4]}, "ack_i": {"direction": "input", "bits": [5, 6]},
         "req_o": {"direction": "output", "bits": [7]}}


def project(tmp_path, contract=None, raw=None):
    docs = tmp_path / "input/docs"
    docs.mkdir(parents=True)
    (docs / "if.md").write_text("# Interface\n\nThe destination is not allowed to send an ACK without a REQ.\n")
    if contract is not None or raw is not None:
        (tmp_path / "input/verification").mkdir(parents=True)
        (tmp_path / E.FILE).write_text(raw if raw is not None else json.dumps({"contracts": [contract]}))
    return tmp_path


def good(**change):
    item = {"kind": "req_ack_no_ack_without_req", "req": "req_o", "ack": "ack_i[1]", "clock": "clk_b",
            "resets": ["rst_a_ni", "rst_b_ni"], "source": [{"file": "input/docs/if.md", "line": 3}]}
    item.update(change)
    return item


def test_no_file_means_no_contract(tmp_path):
    assert E.load(project(tmp_path), PORTS) == []


def test_valid_contract_is_one_cited_assume(tmp_path):
    [contract] = E.load(project(tmp_path, good()), PORTS)
    assert contract["source"][0]["text"].startswith("The destination is not allowed")
    lines = "\n".join(E.assume_lines(contract))
    assert "assume (!$past(ack_i[1]) || $past(req_o))" in lines
    assert "clk_b && !$past(clk_b) && $past(rst_a_ni) && $past(rst_b_ni)" in lines
    assert "input/docs/if.md:3" in lines and "input/docs/if.md:3" in E.describe(contract)
    assert "not allowed to send an ACK without a REQ" in E.describe(contract)


@pytest.mark.parametrize("change", [
    {"kind": "anything_goes"},
    {"req": "missing_o"},
    {"ack": "ack_i"},                      # two bits, no bit select
    {"ack": "ack_i[2]"},                   # out of range
    {"ack": "req_o"},                      # not an input
    {"req": "ack_i[0]"},                   # the request must be a top output
    {"clock": "req_o"},
    {"resets": []},
    {"resets": ["nope_ni"]},
    {"source": []},
    {"source": [{"file": "input/docs/if.md", "line": 2}]},     # blank line
    {"source": [{"file": "input/docs/if.md", "line": 99}]},    # past the end
    {"source": [{"file": "input/docs/missing.md", "line": 1}]},
    {"source": [{"file": "../outside.md", "line": 1}]},
    {"extra": 1},
])
def test_unfounded_contract_is_refused(tmp_path, change):
    item = good(**change)
    if "extra" in change:
        item["extra"] = 1
    with pytest.raises(E.Refusal):
        E.load(project(tmp_path, item), PORTS)


@pytest.mark.parametrize("raw", ["not json", "{}", '{"contracts": {}}'])
def test_malformed_file_is_refused(tmp_path, raw):
    with pytest.raises(E.Refusal):
        E.load(project(tmp_path, raw=raw), PORTS)


HANDSHAKE = """module hs(input clk_a, input rst_a_ni, input go_i, input clk_b, input rst_b_ni,
          input ack_i, output req_o);
  reg src_q, dst_q;
  reg [1:0] sa, sb;
  always @(posedge clk_a or negedge rst_a_ni) if (!rst_a_ni) sa <= 2'b0; else sa <= {sa[0], dst_q};
  always @(posedge clk_a or negedge rst_a_ni)
    if (!rst_a_ni) src_q <= 1'b0; else if (go_i && (ACKED)) src_q <= ~src_q;
  always @(posedge clk_b or negedge rst_b_ni) if (!rst_b_ni) sb <= 2'b0; else sb <= {sb[0], src_q};
  always @(posedge clk_b or negedge rst_b_ni)
    if (!rst_b_ni) dst_q <= 1'b0; else if (ack_i) dst_q <= ~dst_q;
  assign req_o = sb[1] ^ dst_q;
endmodule
"""


CORRECT, EARLY = "src_q == sa[1]", "src_q == sa[1] || sa[0]"


@pytest.mark.parametrize("declared,acked,verdict", [
    (False, CORRECT, "FAIL"),   # an environment acking with no request refutes the handshake
    (True, CORRECT, "PASS"),    # the cited contract excludes exactly that environment
    (True, EARLY, "FAIL"),      # a real bug (source re-requests on the unsynchronised first stage) still fails
])
def test_native_cdc_handshake_under_declared_contract(tmp_path, declared, acked, verdict):
    import cdc_signoff
    from flow_native_adapters import Commands, formal

    # The ack's own domain reset only: the cited text has no exception for the other domain's reset
    # (an ack during a staggered release, with the source still in reset, refutes the handshake).
    contract = {"kind": "req_ack_no_ack_without_req", "req": "req_o", "ack": "ack_i", "clock": "clk_b",
                "resets": ["rst_b_ni"], "source": [{"file": "input/docs/if.md", "line": 3}]}
    proj = project(tmp_path, contract if declared else None)
    rtl = proj / "phase2/stage1/rtl"
    rtl.mkdir(parents=True)
    (rtl / "hs.v").write_text(HANDSHAKE.replace("ACKED", acked))
    (proj / "phase2/stage1/formal").mkdir()
    work = proj / "cdc"
    deck = cdc_signoff.protocol_deck(proj, proj / "phase2/stage1/formal", [rtl / "hs.v"], "hs", {}, work)
    assert deck is not None
    obligations = json.loads((proj / "phase2/stage1/formal/cdc_protocol_obligations.json").read_text())
    assert any(o["kind"] == "handshake" and not o.get("refused") for o in obligations["obligations"])
    assert ("m_env_1: assume" in (proj / "phase2/stage1/formal/cdc_protocol.sv").read_text()) is declared
    directory = proj / "native"
    directory.mkdir()
    result = formal(proj, directory, {"properties": [str(deck)]}, Commands(directory))
    handshake = [o["property"] for o in obligations["obligations"] if o["kind"] == "handshake"]
    status = (directory / "proof_1_1/status").read_text().split()[0]
    assert status == verdict, (handshake, result["detail"])
    assert ("Assumed declared environment contracts" in result["detail"]) is declared
    if declared:
        assert "input/docs/if.md:3" in result["detail"]


def test_native_refused_contract_forms_no_cdc_proof(tmp_path):
    import cdc_signoff
    bad = {"kind": "req_ack_no_ack_without_req", "req": "req_o", "ack": "ack_i", "clock": "clk_b",
           "resets": ["rst_a_ni", "rst_b_ni"], "source": [{"file": "input/docs/if.md", "line": 2}]}
    proj = project(tmp_path, bad)
    rtl = proj / "phase2/stage1/rtl"
    rtl.mkdir(parents=True)
    (rtl / "hs.v").write_text(HANDSHAKE.replace("ACKED", CORRECT))
    (proj / "phase2/stage1/formal").mkdir()
    deck = cdc_signoff.protocol_deck(proj, proj / "phase2/stage1/formal", [rtl / "hs.v"], "hs", {}, proj / "cdc")
    assert deck is None
    obligations = json.loads((proj / "phase2/stage1/formal/cdc_protocol_obligations.json").read_text())
    assert obligations["environment_contract_refusal"]
    assert obligations["obligations"] and all(o.get("refused") for o in obligations["obligations"])


@pytest.mark.parametrize("target,count", [("ip", 1), ("ic", 0), (None, 0)])
def test_route_contract_file_is_read_only_on_its_route(tmp_path, target, count):
    proj = project(tmp_path)
    (proj / "input/verification/ip").mkdir(parents=True)
    (proj / "input/verification/ip/environment_contracts.json").write_text(json.dumps({"contracts": [good()]}))
    assert len(E.load(proj, PORTS, target)) == count
