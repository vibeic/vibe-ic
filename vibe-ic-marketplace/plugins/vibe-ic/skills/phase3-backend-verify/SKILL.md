---
name: phase3-backend-verify
description: Review backend native tool measurements and reports from the sole table engine against their original limits, including synthesis, DEF, GDS, STA and DRC.
tier: verification
paired_program: flow_engine.py
---

# Phase 3 Backend Verification

Read `<project>/reports/flow_engine.json` from the normal public runner. The
Router selects the task window and `flow/steps.json` defines its ordered rows;
there is one engine run path. Identify steps by their current table position
and `name`, never by a retired public step ID.

For every selected backend row, read `tool_ran`, `native_steps`,
`native_metrics`, `metrics`, and the native paths in `reports`. Open each
underlying tool report and compare the actual measurement, operator and limit
with the original spec, PDK or owner requirement. Check that the tool consumed
the intended design and corner. An exit code or summary PASS does not prove
that the resulting silicon satisfies its engineering requirements.

AI review each result for physical plausibility, missing coverage and defects
that the reported number cannot describe. Keep the existing per-row review
and measured review duration with that result. A missing native value, missing
original limit or unexecuted selected tool remains `NOT_MEASURED`; disclose it
without fabricating a number or changing a limit. Do not claim tapeout readiness
without DRC=0, WNS≥0 and all applicable native measurements meeting their
original limits. Deferred work remains open work.

Use the actual report paths saved by the engine. The paths below illustrate
the corresponding report type; they do not override the run's native paths.

## Verification checklist

1. **Synth quality**:
   - Read the actual Yosys log and native elaboration/synthesis result. Resolve inferred latches, width truncation, unresolved modules and other tool diagnostics in the design or tool before rerunning synthesis.
   - AI residual only: read cells/area/gate-types and compare cell count to L8
     typical_gate_count if defined (judgment, no fixed threshold in spec).

2. **Floorplan / utilization**:
   - Read utilization from the native physical database. Retain the advisory 50–75% planning band; fixed-die designs may legitimately differ. A value at or below zero or above 100% requires investigation, not a fabricated placement result.
   - AI residual only: confirm core_area covers all macro instances + std cells, and that the
     IO ring + power straps are not overlapping the core (structural judgment).

3. **STA — multi-corner**:
   - Read `phase3/reports/sta.rpt` — ALL slacks must be ≥0
   - Critical paths shouldn't hit `set_max_delay` boundary; identify margin
   - Hold violations are NOT acceptable even if setup is clean
   - For complete sign-off: SS / TT / FF corner all checked, not just TT

4. **DRC**:
   - Read `phase3/reports/drc.rpt`
   - violations=0 PASS, ≥1 FAIL or WAIVED depending on rule
   - If WAIVED with Calibre deck pointer: confirm offline Calibre run is scheduled
   - Density / antenna violations are common late-stage issues

5. **LVS**:
   - Read `phase3/reports/lvs.rpt` (or note if WAIVED)
   - Net mismatches indicate floorplan / connectivity bug
   - Device count mismatches indicate wrong macro picked

6. **GDS sanity**:
   - Open the final GDS with the native layout tool. Check that the intended geometry was loaded and compare its measured extent and content with the required design scope.
   - Read the GDS hierarchy with the native layout tool and confirm that the selected top cell is the intended root, with all required child cells resolved.
   - AI residual only: sanity-check that the file size is consistent with a merged macro
     PA-GDS (size jumps when a hard macro is merged) — judgment, no fixed threshold.

7. **Power / EM / IR estimates**:
   - if available, read `phase3/reports/power.rpt`
   - Compare to L8 power budget if defined

## Spot-check actions

- Open the GDS in KLayout (offscreen) and visually confirm metal stack reasonable.
- Diff this design's `area.rpt` and `sta.rpt` vs prior known-good run; flag regressions.
- Check critical timing paths: do they make sense (clock-to-clock through expected logic) or are they bizarre artifacts?

## When to escalate

- DRC violations >0 → invoke `drc-fix`
- Setup slack <0 → invoke `sta-review` then `eco-plan`
- Hold violations → invoke `hold-fix`
- LVS mismatch → invoke `lvs-triage`
- Utilization wildly off → re-run with adjusted `--die-um` / `--util`

## Output

Append findings to `<project>/reports/phase3_verify.md`. For each selected row, record its current position/name, native report and value, original limit, AI finding, and any FAIL or `NOT_MEASURED` obligation. Keep a measured PASS distinct from deferred or unmeasured work.

## Captured rule — Split full functional GLS from chip timing

Run the complete existing suite on the routed netlist with compiled zero-delay
simulation. When native pad models require unsupported switch primitives and
the PDK supplies no compatible functional view, export the routed core through
the declared preparation's pad connections. Keep native chip models on Icarus
for fixed documented transactions and a walking check of every signal pad path.
Repeated-message stress stays complete in the compiled arm. Both arms must pass.
Unlaunched or undecided checks stay NOT_MEASURED, and coverage limits stay intact.
Only restrict VPI visibility when the bench's DUT access is limited to port
values; retain full visibility for other access patterns.

One retained chip row failed after 61,753.1 seconds. The split row preserved FAIL
in 100.9 seconds with 126 native SDF errors; its pad checks passed 77/77 paths.
The complete professional suite passed 6/6 on the routed core in 272.0 seconds
including preparation and compilation, and all six HDL benches passed in a
separate 184.6-second replay. The corresponding IP prototype passed all six
tests and 2,951,777 cycles in 196.4 seconds plus 30.2 seconds compilation.
These single retained trials establish component execution and faster rejection,
not a healthy chip timing PASS.

## Captured rule

A physical pad Liberty master can be a simulation-only transparent wrapper:
Sky130 `sky130_ef_io__gpiov2_pad` has no specify block and instantiates the
pin-for-pin native `sky130_fd_io__top_gpiov2` as `gpiov2_base`. Bind the SDF
CELLTYPE/INSTANCE to that declared child scope. Preserve the original DIVIDER,
all conditional OUT/OE_N/PAD paths, unconditional INP_DIS paths, timing checks,
and every delay tuple; top-level INTERCONNECT endpoints stay at wrapper ports.
Do not synthesize specify arcs or turn conditional paths into unconditional ones.
On the original SHA256 v1.40.54 State, cpu_queue job `sha256-pad-sdf-bind-oai`
replayed both GLS rows: candidate SDF errors 2464 -> 0 (407862 applied records),
final nine-corner SDF errors 22638 -> 0 (3670758 applied records). Directed pad
checks passed 77/77 in every selected corner. This exposed, rather than waived,
5 candidate / 45 final functional transaction failures; full Verilator coverage
remained unmeasured. Annotation closure alone is not GLS PASS. The same packet's
broad unit selection was 402 PASS / 6 FAIL, all six in unrelated formal source
path assertions; do not describe that broad selection as green.

## Captured rule

For a physical chip GLS replay, bind the **external boundary environment** as
well as the testbench clock period to the native SDC. An RTL bench that changes
bus controls immediately after an external posedge does not implement an SDC
`set_input_delay 5.18`: the controls can race the propagated internal clock.
Do not change any cell/SDF arc, expected value, transaction, timeout or clock
period. Apply the declared uniform input arrival on the existing pad-driver
bridge (never on the clock), and observe the existing read capture at the SDC
`T - output_delay - uncertainty` deadline. Leave nonuniform/unsupported
constraints unguessed.

On the v1.40.54 SHA256 State, native tracing showed the initially valid one-hot
FSM become `0000` at INIT with the zero-offset RTL stimulus. Changing output
sampling alone from 1 ns to the SDC 20.47 ns deadline still failed 5 candidate /
45 final transactions. Binding the original SDC 5.18 ns external input arrival
as well closed those failures: cpu_queue `sha256-gls-sdc-boundary-oai` measured
candidate/final `gls_failures` **5/45 -> 0/0**, SDF annotation errors **0/0**,
with **407862/3670758** applied native delay records unchanged. Candidate:
6 Icarus + 7 Verilator PASS; final: 54 Icarus + 7 Verilator PASS, no unmeasured
functional arm. The original error limit is still zero. Parser tests: 5 PASS
locally; packet narrow suite had 109 PASS plus one newly added test's malformed
single-line fixture failure; correcting the fixture's instance line boundary
passes all 5 new tests without changing implementation behavior.

Routed timing-repair margins are per-design optimization settings, not signoff
limits or global headroom defaults. Preserve `PostRouteSizing`'s shipped defaults.
Allow an explicitly selected `VIBEIC_PRR_SETUP_MARGIN` / `VIBEIC_PRR_HOLD_MARGIN`
to survive document/native-config filtering just like the other PPA settings.
For the v1.40.54 SHA256 routed State, the original native setup/hold slacks were
-0.25775649011418533 / -0.03923617097834743 ns. Selecting 0.5 / 0.1 ns margins
in that design's `work/flow/native_overrides.json`, then native routed sizing,
rerouting, RCX and nine-corner STA measured +0.25528735403758707 /
+0.0747262273210573 ns (cpu_queue `sha256-per-design-routed-margins-oai`). The
original candidate SI checks remain >= 0 ns; both pass. Narrow tests: 14 passed,
1 skipped (the existing external-tool prerequisite). The replay harness failed
only when it tried to write into an uncreated SI report directory after STA;
`repair.json` and native STA reports completed, and the ordinary SI comparator
on those emitted Decimal metrics passes. This is not final electrical closure:
slew/cap/fanout and layout checks still require their own native results.

## Captured rule: functional GLS is not an STA timed-view consumer

Keep the v1.40.54 split explicit: Verilator runs the **complete original
functional suite** on the routed core (zero delay); Icarus runs the directed
SDF replay on the native physical chip, including pad paths and all requested
corners. Both arms must pass. Generated arithmetic scenario/serial-oracle
metadata must not send the compiled arm through STA-bound bench regeneration.
Its existing operands, reset/state checks, assertions, transaction population,
clock schedule and timeout remain those of the original functional bench.

On SPM gf180mcuD, v1.40.57's `_postlayout_output_deadline` correctly compared
resolved `nl`, `sdc` and the complete `sdf` path set against the selected native
STAPostPNR `state_out.json`. The split's functional `nl` was `routed_core.v`,
not that State's `spm_chip.nl.v`; the generated arithmetic preparation therefore
incorrectly rejected all five Verilator cases with
`POSTLAYOUT_OBSERVATION_UNMEASURED: GLS and STA do not use the same timed views`.
The Icarus arm already passed (6 candidate / 54 final runs), applying
11304 / 99942 SDF records with zero annotation errors. Do not loosen the view
identity check, substitute a chip STA deadline for a zero-delay core, or accept
a successful timing arm as coverage for an unmeasured functional arm. Restrict
STA observation preparation to the timed Icarus path, leaving its SDC/SDF,
scene provenance, deadline checks and original zero-error limits unchanged.
Native unit coverage must also inject a functional mismatch and prove that it
still fails with either scenario or serial-parallel generated-bench metadata.

Native proof: cpu_queue `spm-gls-functional-views-oai` (image 0.4.75) replayed
only Steps 75 and 96 from the retained SPM State. Both originally NOT_MEASURED
rows now have zero GLS errors: 6 Icarus + 5 Verilator PASS at candidate, 54
Icarus + 5 Verilator PASS at final. Applied delays remain 11304 / 99942 and
annotation errors remain zero. The focused packet suite reports 114 PASS /
303 deselected; the complete workload test file separately reports 23 PASS.
This is a two-row repair, not an unexecuted full-flow/adoption PASS claim.
SHA256 control: cpu_queue `sha256-gls-functional-views-oai` replayed the same
two rows on its retained native State; both stay PASS (6 Icarus + 7 Verilator
candidate, 54 Icarus + 7 Verilator final). Applied records remain
407862 / 3670758, annotation and GLS errors remain zero; focused tests are
114 PASS / 303 deselected. Neither replay has a newly failed row.

## Captured rule

### Derive child pin sets and SDC names from the native parent binding

A parameterized child must be physically prepared against its parent-bound
native interface, not its standalone default width. Preserve every supplied
pin pattern and its edge. Place missing bits on the edge of the numerically
highest already-placed bit of their bus; for a new bus or scalar, use the last
declared edge. Preserve reverse-edge directives. Supply pins remain owned by
the PDN, not signal IO placement. Run the native IO placer on the derived file;
do not relax missing-pin diagnostics or drop interface bits.

Where a supplied child SDC still queries a parent port name, map only static
`get_ports` objects using unambiguous equal-width whole-port connections from
the native elaborated parent hierarchy (the design's own L8 binding). Never
infer aliases through slices, casts, internal nets or ambiguous connections.
Retain every timing value, exception, clock, load and original limit. Stage
the same derived SDC into Phase 1 and native implementation. Child-authored
`work/flow/native_overrides.json` remains an independent design input; parent
configuration must not leak into the child.

Historical narrow measurements on Caravel/image 0.4.76: the L8 BITS=32 binding
and supplied 16-bit pin order yielded 48 missing pins, reduced to 0 by complete
pin placement; placement and CTS changed FAIL→PASS. The wrapper `user_irq` to
child `irq` alias reduced OpenSTA missing-port diagnostics from 6 to 0 over
three corners, with unconstrained paths/endpoints remaining 0 against limit 0.
These measurements motivated the general preparation code; hand-run per-design
recipes are not a valid fresh-chain fix and have been removed. The general
code is exercised with a neutral WIDTH=4 tile, including native `dir::` glob
preprocessing, preserved original edge placements and SDC values, and rejected
ambiguous/sliced aliases. Fresh from-documents packet
`caravel-ip-fromdocs-v14063-childinputs-glob-i0476-oai` on v1.40.63 plus this
fix ran without manual preparation: native missing-pin diagnostics **48→0**,
SDC invalid diagnostics **6→0** (limit **0**), placement/clock planning/CTS and
pre-layout timing **PASS**. All **16** targeted tests passed. Parent result was
**38 PASS / 7 FAIL / 0 NOT_MEASURED**, NEW_FAILED=[] relative to the provided
chain. The macro row still fails on later child setup timing (**-0.438153 ns**),
SDF annotation (**99** candidate errors), and final electrical analysis;
child functional simulation/activity remain unmeasured. Do not describe this
input-preparation repair as whole-macro or parent signoff closure.
