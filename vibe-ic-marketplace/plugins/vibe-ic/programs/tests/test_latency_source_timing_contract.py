"""Independent neutral source-declared latency contract positive/negative controls."""
import shutil
from pathlib import Path

import pytest
import latency_conformance_check as lc


def contract(**kw):
    return dict(clock="sample_clock", clock_edge="negedge", observation="post",
                event_idle=1, event_value=0, output_value=0, **kw)


def run(tmp_path, rtl, expect, source, **kw):
    path = tmp_path / "device.sv"
    path.write_text(rtl)
    args = dict(rtl_path=path, top="device", event="request_n", output="done_n",
                expect=str(expect), params_override={}, reset_override="reset",
                reset_active_low_flag=False, input_const=-1, max_cycles_override=20)
    args.update(kw)
    if source is not None:
        args["source_timing"] = source
    return lc.run_latency_conformance(**args)


ACTIVE_LOW = """
module device(input sample_clock, reset, request_n, output reg done_n);
always @(negedge sample_clock) if (reset) done_n <= 1'b1;
else done_n <= request_n;
endmodule
"""


def test_source_contract_generates_selected_edge_polarity_and_post_sampling(tmp_path, monkeypatch):
    captured = []
    monkeypatch.setattr(lc.shutil, "which", lambda name: "/native/" + name)
    def measure(path, tb, work, **kw):
        captured.append(tb)
        assert kw["strict_exit"] is True
        return 0, "ok", ""
    monkeypatch.setattr(lc, "measure_latency", measure)
    rc, report = run(tmp_path, ACTIVE_LOW, 0, contract())
    assert rc == 0 and report["verdict"] == "PASS"
    text, = captured
    assert ".sample_clock(__latency_clock)" in text
    assert "repeat (5) @(negedge __latency_clock)" in text
    assert "request_n = 1'd1" in text and "request_n = 1'd0" in text
    assert "done_n === 1'd0" in text
    assert "#1; // observe committed edge" in text
    assert report["source_timing"]["observation"] == "post"


def test_exact_timeout_cannot_be_waived_or_retry_stimulus(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(lc.shutil, "which", lambda name: "/native/" + name)
    def measure(*args, **kw):
        calls.append(args)
        return None, "timeout", ""
    monkeypatch.setattr(lc, "measure_latency", measure)
    rc, report = run(tmp_path, ACTIVE_LOW, 2, contract(), allow_no_handshake=True)
    assert rc == 1 and report["verdict"] == "TIMEOUT" and len(calls) == 1


def test_source_values_and_reset_authority_fail_closed(tmp_path):
    rtl = ACTIVE_LOW.replace("request_n, output", "request_n, stall, output")
    rc, report = run(tmp_path, rtl, 1, contract())
    assert rc == 2 and "missing=['stall']" in report["reason"]
    rc, report = run(tmp_path, rtl, 1, contract(input_values={"stall": 2}))
    assert rc == 2 and "does not fit" in report["reason"]
    rc, report = run(tmp_path, ACTIVE_LOW, 1, contract(), reset_active_low_flag=None)
    assert rc == 2 and "explicit polarity" in report["reason"]


def require_native():
    assert shutil.which("iverilog") and shutil.which("vvp"), "native Icarus required"


@pytest.mark.parametrize("observation,expected", [("post", 0), ("pre", 1)])
def test_native_active_low_negedge_exact_early_late(tmp_path, observation, expected):
    require_native()
    source = contract()
    source["observation"] = observation
    for wanted in (expected, expected + 1):
        rc, report = run(tmp_path, ACTIVE_LOW, wanted, source)
        assert report["measured_latency"] == expected, report
        assert rc == (0 if wanted == expected else 1), report
    # Two falling-edge stages: independently check a genuine early candidate
    # against its required two pre-edge cycles / one post-edge cycle.
    if observation == "pre":
        rc, report = run(tmp_path, ACTIVE_LOW, 2, source)
        assert rc == 1 and report["verdict"] == "MISMATCH"


READY = """
module device(input sample_clock, reset, request_n, sink_ready,
              output ready_n, output reg done_n);
reg [2:0] wait_count;
reg accepted;
assign ready_n = (wait_count < 3);
always @(negedge sample_clock) begin
  if (reset) begin wait_count <= 0; done_n <= 1; accepted <= 0; end
  else begin
    if (!request_n && ready_n) wait_count <= wait_count + 1;
    if (!request_n && !ready_n) accepted <= 1;
    if (accepted) done_n <= 0;
  end
end
endmodule
"""


@pytest.mark.parametrize("mutant", ["none", "before_acceptance", "wait_for_sink", "never_ready", "late"])
def test_native_held_request_acceptance_and_backpressure(tmp_path, mutant):
    require_native()
    rtl = READY
    if mutant == "before_acceptance":
        rtl = rtl.replace("if (accepted) done_n <= 0;", "if (!request_n) done_n <= 0;")
    elif mutant == "wait_for_sink":
        rtl = rtl.replace("if (accepted) done_n <= 0;", "if (accepted && sink_ready) done_n <= 0;")
    elif mutant == "never_ready":
        rtl = rtl.replace("(wait_count < 3)", "1'b1")
    elif mutant == "late":
        rtl = rtl.replace("reg accepted;", "reg accepted, delayed;").replace(
            "accepted <= 0;", "accepted <= 0; delayed <= 0;").replace(
            "if (accepted) done_n <= 0;", "delayed <= accepted; if (delayed) done_n <= 0;")
    source = contract(accept_ready="ready_n", ready_value=0, input_values={"sink_ready": 0})
    rc, report = run(tmp_path, rtl, 1, source, allow_no_handshake=True)
    assert (rc, report["verdict"]) == {
        "none": (0, "PASS"), "before_acceptance": (1, "SOURCE_EARLY"),
        "wait_for_sink": (1, "TIMEOUT"), "never_ready": (1, "SOURCE_ACCEPT_TIMEOUT"),
        "late": (1, "MISMATCH")}[mutant], report
    if mutant == "none":
        assert report["measured_latency"] == 1
    if mutant == "late":
        assert report["measured_latency"] == 2


def test_native_no_handshake_explicit_data_result(tmp_path):
    require_native()
    rtl = """
module device(input sample_clock, reset, input [3:0] request_n, output reg [3:0] done_n);
reg [3:0] first;
always @(posedge sample_clock) if (reset) begin first <= 0; done_n <= 0; end
else begin first <= request_n + 2; done_n <= first; end
endmodule
"""
    source = dict(clock="sample_clock", clock_edge="posedge", observation="post",
                  event_idle=0, event_value=5, output_value=7, event_hold_cycles=2)
    rc, report = run(tmp_path, rtl, 1, source, allow_no_handshake=True)
    assert rc == 0 and report["measured_latency"] == 1, report
    bad = rtl.replace("done_n <= first", "done_n <= request_n + 2")
    rc, report = run(tmp_path, bad, 1, source)
    assert rc == 1 and report["measured_latency"] == 0, report


def test_native_prior_pulse_model_cannot_measure_declared_contract(tmp_path):
    require_native()
    # Old model applies a high pulse and positive-edge observation. On
    # this low/falling one-stage design it accidentally measures inactive
    # high at 0; the source's PRE-falling-edge observation requires 1.
    rc, old = run(tmp_path, ACTIVE_LOW, 1, None)
    assert rc == 1 and old["verdict"] == "MISMATCH" and old["measured_latency"] == 0, old
    source = contract()
    source["observation"] = "pre"
    rc, result = run(tmp_path, ACTIVE_LOW, 1, source)
    assert rc == 0 and result["measured_latency"] == 1, result


HELD_ACTIVE_HIGH = """
module device(input clk, reset, request_n, output ready, output reg done_n);
reg [2:0] wait_count;
reg accepted;
assign ready = (wait_count >= 3);
always @(posedge clk) begin
  if (reset) begin wait_count <= 0; accepted <= 0; done_n <= 0; end
  else begin
    if (request_n && !ready) wait_count <= wait_count + 1;
    if (request_n && ready) accepted <= 1;
    if (accepted) done_n <= 1;
  end
end
endmodule
"""


def test_native_fixed_latency_not_na_when_pulse_misses_actual_acceptance(tmp_path):
    require_native()
    rc, old = run(tmp_path, HELD_ACTIVE_HIGH, 1, None, allow_no_handshake=True)
    assert rc == 3 and old["verdict"] == "NOT_APPLICABLE", old
    source = dict(clock="clk", clock_edge="posedge", observation="post",
                  event_idle=0, event_value=1, output_value=1, accept_ready="ready", ready_value=1)
    rc, new = run(tmp_path, HELD_ACTIVE_HIGH, 1, source, allow_no_handshake=True)
    assert rc == 0 and new["measured_latency"] == 1, new


def test_source_native_exit_failure_cannot_pass_from_printed_marker(tmp_path, monkeypatch):
    calls = iter([(0, "", ""), (1, "MEASURED_LATENCY=1\n", "native failure")])
    monkeypatch.setattr(lc, "_run", lambda *a, **kw: next(calls))
    measured, status, err = lc.measure_latency(tmp_path / "device.sv", "module latency_tb; endmodule",
                                              tmp_path, strict_exit=True)
    assert measured is None and status == "" and "native vvp exited 1" in err


def test_source_exact_unsupported_and_missing_native_are_nonpass(tmp_path, monkeypatch):
    monkeypatch.setattr(lc.shutil, "which", lambda _: None)
    # Not a second clock inferred from its spelling: the actual second
    # edge-sensed input is neither selected clock, event nor reset.
    rtl = ACTIVE_LOW.replace("request_n, output", "request_n, timing_aux, output")
    rtl = rtl.replace("endmodule", "reg aux; always @(posedge timing_aux) aux <= 1; endmodule")
    rc, report = run(tmp_path, rtl, 0, contract(input_values={"timing_aux": 0}))
    assert rc == 2 and report["verdict"] == "NOT_MEASURED" and "timing_aux" in report["reason"]
    arr = ACTIVE_LOW.replace("output reg done_n", "output reg done_n [1:0]")
    rc, report = run(tmp_path, arr, 0, contract())
    assert rc == 2 and report["verdict"] == "NOT_MEASURED", report
    bad_reset = ACTIVE_LOW.replace("sample_clock, reset, request_n",
                                   "sample_clock, input [1:0] reset, input request_n")
    rc, report = run(tmp_path, bad_reset, 0, contract())
    assert rc == 2 and report["verdict"] == "NOT_MEASURED" and "scalar" in report["reason"]
    rc, report = run(tmp_path, ACTIVE_LOW, 0, contract())
    assert rc == 2 and report["verdict"] == "NOT_MEASURED" and not report["tool_available"]
    rc, report = run(tmp_path, ACTIVE_LOW, 0, None)
    assert rc == 0 and report["verdict"] == "SKIP"


def test_exact_explicit_source_values_ready_pair_and_legacy_kwargs(tmp_path, monkeypatch):
    source = contract()
    source.pop("output_value")
    rc, report = run(tmp_path, ACTIVE_LOW, 0, source)
    assert rc == 2 and report["verdict"] == "ERROR"
    for source in (contract(ready_value=1), contract(accept_ready="ready_n")):
        rc, report = run(tmp_path, READY, 1, source)
        assert rc == 2 and report["verdict"] == "ERROR"
    monkeypatch.setattr(lc.shutil, "which", lambda name: "/native/" + name)
    def legacy_measure(path, tb, work, context_files=None):
        return 1, "ok", ""
    monkeypatch.setattr(lc, "measure_latency", legacy_measure)
    rc, report = run(tmp_path, ACTIVE_LOW, 1, None)
    assert rc == 0 and report["verdict"] == "PASS"


def test_exact_source_clock_and_internal_names_do_not_collide(tmp_path, monkeypatch):
    rtl = ACTIVE_LOW.replace("request_n, output", "request_n, clk, __latency_cycle, output")
    monkeypatch.setattr(lc.shutil, "which", lambda name: "/native/" + name)
    def measure(path, tb, work, **kw):
        assert "reg clk;" in tb and ".sample_clock(__latency_clock)" in tb
        assert "integer __latency_cycle_;" in tb
        return 0, "ok", ""
    monkeypatch.setattr(lc, "measure_latency", measure)
    rc, report = run(tmp_path, rtl, 0, contract(input_values={"clk": 0, "__latency_cycle": 0}))
    assert rc == 0 and report["verdict"] == "PASS"


@pytest.mark.parametrize("extra", [
    ["--input-drive", "x=0", "--input-drive", "x=1"],
    ["--ready-value", "1"],
    ["--input-const", "0"],
    ["--reset-active-low"],
    ["--second-output", "other"],
])
def test_source_cli_rejects_ignored_duplicate_options(tmp_path, extra):
    path = tmp_path / "device.sv"; path.write_text(ACTIVE_LOW)
    with pytest.raises(SystemExit) as exc:
        lc.main(["--rtl", str(path), "--top", "device", "--event", "request_n",
                 "--output", "done_n", "--expect", "0", "--source-exact",
                 "--clock", "sample_clock", "--clock-edge", "negedge",
                 "--observation", "post", "--latency-origin", "exclusive",
                 "--event-idle-value", "1", "--event-value", "0", "--output-value", "0",
                 *extra])
    assert exc.value.code == 2


def test_source_cli_requires_explicit_literals_and_counting_origin(tmp_path):
    path = tmp_path / "device.sv"; path.write_text(ACTIVE_LOW)
    with pytest.raises(SystemExit) as exc:
        lc.main(["--rtl", str(path), "--event", "request_n", "--output", "done_n",
                 "--expect", "0", "--source-exact", "--clock", "sample_clock",
                 "--clock-edge", "negedge", "--observation", "post"])
    assert exc.value.code == 2


ACTIVE_LOW_TWO_STAGE = """
module device(input sample_clock, reset, request_n, output reg done_n);
reg stage_n;
always @(negedge sample_clock) if (reset) begin stage_n <= 1'b1; done_n <= 1'b1; end
else begin stage_n <= request_n; done_n <= stage_n; end
endmodule
"""


@pytest.mark.parametrize("observation,expected", [("pre", 2), ("post", 1)])
def test_native_two_falling_edge_stages_exact_observation(tmp_path, observation, expected):
    require_native()
    source = contract()
    source["observation"] = observation
    rc, report = run(tmp_path, ACTIVE_LOW_TWO_STAGE, expected, source)
    assert rc == 0 and report["measured_latency"] == expected, report
    # A one-stage implementation is genuinely early relative to the same
    # two-stage source contract, not a change in counting convention.
    rc, report = run(tmp_path, ACTIVE_LOW, expected, source)
    assert rc == 1 and report["measured_latency"] == expected - 1, report


def test_native_opposite_edge_mutation_misses_source_selected_event(tmp_path):
    require_native()
    rtl = ACTIVE_LOW_TWO_STAGE.replace("negedge sample_clock", "posedge sample_clock")
    rc, report = run(tmp_path, rtl, 1, contract(), allow_no_handshake=True)
    assert rc == 1 and report["verdict"] == "TIMEOUT", report


# A falling-edge command link. A response must remain valid and unchanged
# through the first edge at which the consumer is allowed to take it.
HELD_WORD = """
module device(input sample_clock, reset, request_n, take,
              output reg done_n, output reg [6:0] payload);
always @(negedge sample_clock) begin
  if (reset) begin done_n <= 1; payload <= 0; end
  else if (!request_n) begin done_n <= 0; payload <= 7'h59; end
  else if (take) begin done_n <= 1; payload <= 0; end
  else if (!done_n) begin /* stalled */ end
end
endmodule
"""


@pytest.mark.parametrize("observation,expected", [("pre", 1), ("post", 0)])
@pytest.mark.parametrize("defect", [
    "", "done_n <= 1;", "payload <= 3;", "payload <= 'x;",
    "payload <= payload + 1;",
])
def test_source_output_stall_until_transfer(tmp_path, observation, expected, defect):
    require_native()
    source = contract(input_values={"take": 0}, sink_ready="take", stall_cycles=2,
                      held_output="payload")
    source["observation"] = observation
    rtl = HELD_WORD.replace("/* stalled */", defect)
    rc, report = run(tmp_path, rtl, expected, source)
    assert (rc, report["verdict"]) == ((1, "SOURCE_UNSTABLE") if defect else (0, "PASS")), report
    if not defect:
        assert report["measured_latency"] == expected
        assert run(tmp_path, rtl, expected + 1, source)[0] == 1


@pytest.mark.parametrize("change", [
    {"stall_cycles": 0}, {"sink_ready": "request_n"}, {"held_output": "absent"},
    {"held_output": "done_n"}, {"sink_ready": "payload"}, {"stall_cycles": None},
])
def test_invalid_hold_measurement_never_silently_ignored(tmp_path, change):
    source = contract(input_values={"take": 0}, sink_ready="take", stall_cycles=2,
                      held_output="payload")
    source.update(change)
    assert run(tmp_path, HELD_WORD, 0, source)[0] == 2


@pytest.mark.parametrize("break_on_release", [False, True])
def test_cli_active_low_sink_rechecks_transfer_edge(tmp_path, break_on_release):
    require_native()
    # The sink is inactive high. A combinational change on release would
    # otherwise pass both the first-valid and the blocked-edge samples.
    rtl = HELD_WORD.replace("if (take)", "if (!take)")
    if break_on_release:
        rtl = rtl.replace("reg [6:0] payload);", "wire [6:0] payload);\n"
                          "reg [6:0] saved; assign payload = take ? saved : 7'd0;")
        rtl = rtl.replace("payload <=", "saved <=")
    path = tmp_path / "device.sv"
    path.write_text(rtl)
    rc = lc.main(["--rtl", str(path), "--top", "device", "--event", "request_n",
                  "--output", "done_n", "--expect", "0", "--source-exact",
                  "--clock", "sample_clock", "--clock-edge", "negedge",
                  "--observation", "post", "--latency-origin", "exclusive",
                  "--event-idle-value", "1", "--event-value", "0", "--output-value", "0",
                  "--reset", "reset", "--reset-active-high", "--input-drive", "take=1",
                  "--sink-ready", "take", "--held-output", "payload", "--stall-cycles", "1"])
    assert rc == int(break_on_release)


@pytest.mark.parametrize("stall", [1, 4])
def test_input_and_output_backpressure_do_not_shift_latency(tmp_path, stall):
    require_native()
    # Delay acceptance on the input side, then stall the independent output.
    # The first valid response remains one cycle after acceptance.
    rtl = READY.replace("output reg done_n);", "output reg done_n, output reg [3:0] tag);")
    rtl = rtl.replace("if (accepted) done_n <= 0;", """
    if (accepted) begin done_n <= 0; tag <= 4'h9; accepted <= 0; end
    else if (!done_n && sink_ready) begin done_n <= 1; tag <= 0; end""")
    source = contract(accept_ready="ready_n", ready_value=0, input_values={"sink_ready": 0},
                      sink_ready="sink_ready", held_output="tag", stall_cycles=stall)
    rc, report = run(tmp_path, rtl, 1, source)
    assert (rc, report["measured_latency"]) == (0, 1), report
    rc, report = run(tmp_path, rtl.replace("4'h9", "4'bx001"), 1, source)
    assert (rc, report["verdict"]) == (1, "SOURCE_UNKNOWN"), report
