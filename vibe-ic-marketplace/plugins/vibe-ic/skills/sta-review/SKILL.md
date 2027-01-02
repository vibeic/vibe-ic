---
name: sta-review
description: Read Static Timing Analysis reports, triage setup/hold/recovery/removal violations, and propose fixes (RTL pipelining, sizing, useful skew, buffer insertion). Use when the user says "STA", "timing report", "timing violation", "setup fail", "hold fail", "close timing", "WNS", "TNS".
---

# STA Review

## Captured rule — Apply a shared SDC to the linked top

When chip and hard-macro routes share an SDC, let the native flow link each
route's top before it reads the constraints. In that deck, remove a fixed
`current_design <top>` selection used by only one route. A query such as
`[current_design]` can still refer to the design that the flow linked.
OpenSTA diagnostic STA-0347 identifies an attempt to select a different top.
Check that port and clock queries resolve in both routes. If the two interfaces
need distinct constraints, put those commands in route-specific SDC inputs.
Compare the native SDC diagnostics and `check_setup` results in every declared
corner on both routes with the original timing budgets.

## Captured rule — a proven architectural setup residual goes back to RTL

A Phase-3 sign-off setup violation that exceeds every physical remedy's upper
bound (re-buffering + a perfectly balanced clock) is a RE-AUTHORING request:
placement and routing cannot remove a combinational depth the architecture
implies, so it goes back to Spec-to-RTL. This is distinct from physical STA
remedies. One-sided: it applies only when the residual is proven, and never
certifies the converse. See vibe-ic#2081 and `spec-to-rtl`'s "Route an
architectural timing failure" for the RTL remedy. Keep the original period
and signoff corner.

## Captured rule - Close electrical rules after the last routing

Detailed routing can add antenna diodes after fanout repair. Buffers inserted
on an earlier SPEF also receive their actual wires only from the reroute.
When final slew or fanout checks fail, compare the native step reports and
load counts before and after that routing.

`Vibeic.RoutedDesignRuleRepair` measures the final routed SPEFs, runs native
clock-net and design-rule repair plus the existing bounded drive-strength
pass, and legalizes its edits. It reopens only nets whose cells or connectivity
changed. Native routing, fill and extraction follow only when it edits the
design. This closing pass applies no slew repair margin and runs no timing
repair. It keeps the stock capacitance share (10 %) in reserve, because the
final extraction it reads has no dummy metal fill and the fill adds
capacitance after it (SPM scan IC: a wire buffer at 0.197503 of a 0.2 pF limit
read 0.201154 pF with the fill, so the row 94 fill bound failed in every
mode). Repeat while it changes the design, for at most three
rounds. That cap is a run budget. Final native STA and physical checks still
judge the result against the original limits, including after the cap or a
refused legalization.

SHA256 IP, default settings, full public entry, stock image 0.4.81, changes
final electrical analysis from FAIL to PASS. Maximum slew violations fall
from 8 to 0 and fanout violations from 4 to 0, with capacitance violations
remaining 0 across all nine corners. Two rounds insert 6 then 2 buffers and
reopen 33 then 5 routed nets. The third round makes no edit. Final routing
DRC remains 0 and applicable rows improve from 40/44 to 41/44. Default power
still exceeds the original < 5 mW limit. Clock-gated candidates and the IC
route require their own full-entry results.

## Captured rule — Repair clock nets on routed SPEFs

`repair_design` skips clock nets. After loading the routed SPEFs for every
required corner and propagating clocks, run native `repair_clock_nets` before
data-net electrical and timing repair. OpenROAD #83 supplies internal CTS-driver
capacitance repair. Take the physical cell/connectivity snapshot before this
call so inserted buffers trigger the existing legalization, reroute and RCX.

On stock image 0.4.78, PWM4 IC v1.41.5 has one final clock-capacitance violation
in each of nine corners, with clkbuf_0__core_port_0/Z reaching 0.275508 pF
against 0.2 pF. The routed clock-repair call closes all nine views. Setup, hold,
slew and fanout violations also remain zero. Worst setup/hold slack changes
from +12.735131/+0.159100 ns to +12.181815/+0.080364 ns, and maximum-view power
from 13.612065 to 13.650920 mW. Native clock-buffer count changes from 61 to 62.
Review these measured timing and power costs against the original requirements.

The bounded post-route-to-tapeout continuation passes 27 of 29 selected rows.
Its two aggregate failures carry the retained Phase 1 refusal. Candidate GLS
passes all four Icarus and four Verilator cases, and final GLS passes all 36
Icarus cases across nine corners and four Verilator cases. Applied delays are
32,624 / 287,640, with zero annotation or functional errors. The selected-row
comparison has NEW_FAILED=[].

> **Doctrine (v0.1.50):** 把修法寫進工具，而非寫進 prompt。
> Run the native timing tools first. AI reviews their results.

STA signoff uses the selected native OpenSTA, PrimeTime or Tempus reports.
Read the launch and capture paths, SDC clocks and exceptions, Liberty corner,
SPEF and electrical drive/load model before proposing an implementation fix.

## Read the native timing results

Read the selected rows in `<project>/reports/flow_engine.json` and open their
native `reports`. `flow/steps.json` names each current tool and
`flow/native_limits.json` retains its original limits. Review `tool_ran`,
`native_steps`, `native_metrics`, and each metric's value, operator and limit.
A missing native measurement is `NOT_MEASURED`. AI reviews the engineering
meaning of every result and fixes problems in the design, tool or plugin.

```bash
python3 programs/flow_engine.py report --project <project>
```

Classify the reported failing paths as cell delay, net delay, logic depth,
clock skew or hold problems. If the I/O constraints or drive/load model are
unresolved, fix those constraints before attributing the failure to RTL.
Use the actual path components to support each classification.

## When to use

- After synthesis, after CTS, after routing, after ECO
- Any time WNS (Worst Negative Slack) or TNS (Total Negative Slack) goes positive
- When hold violations appear after routing
- Multi-corner sign-off (ss/tt/ff × low/high temp × low/high Vdd)

## Inputs

1. STA report(s) — setup + hold + recovery/removal + min-pulse-width
2. SDC constraints
3. Top violating paths (usually `-max_paths 100`)
4. Corner/mode matrix
5. Optional: RTL source for the violating module

## Workflow

1. **Categorize** every violating endpoint:
   - Cell delay limited → upsize driver, Vt swap
   - Net delay limited → insert buffer, reroute, shorten wire
   - Logic depth limited → pipeline / restructure RTL
   - Clock skew limited → useful skew, CTS re-balance
   - Hold → buffer insertion on min paths
2. **Propose fix per endpoint** from the native violation and path components.
   For capacitance left after `repair_design`, compare the active SPEF's native
   STA load with the repair tree's geometric capacitance in the same scene.
   A legal geometric tree can still violate the annotated load limit; a count
   of nets processed does not establish that buffers were inserted or the
   violation closed. Use the existing native tool correction rather than a
   wrapper scaling formula or a global margin derived from one diagnostic.
   After a topology edit, use native parasitic updates for the edited nets,
   preserve unedited annotations, and read the resulting native STA checks.
3. **Flag paths that cannot be fixed by ECO** — require RTL change
4. **Cross-corner view**: compare the original views, constraints and parasitics
   before changing repair settings. A diagnostic margin is not a new design bound.
5. **Summarize**: WNS/TNS before → after, number of endpoints touched

## Output format

- `sta/sta_review.md`:
  - Summary (WNS, TNS, #failing endpoints, corner)
  - Top 20 paths with classification + fix + slack delta
  - RTL change recommendations (handoff to `/rtl-repair`)
  - ECO fix list (handoff to `/eco-plan`)

## Technical basis

Static timing analysis is governed by setup/hold relationships around launch/capture flops. Standard references: Bhasker & Chadha "Static Timing Analysis for Nanometer Designs". OpenSTA is the open-source signoff-class engine (https://github.com/The-OpenROAD-Project/OpenSTA).

## Handoff

- RTL change → `/rtl-repair`
- Metal-only fix → `/eco-plan`
- Power impact of sizing → `/ir-drop-triage`
## Captured rule — PnR must run set_wire_rc + repair_design + repair_timing -setup (not hold-fix-only)

**Enforced by two programs — no longer prose judgment:**
- The full deterministic command sequence (`set_wire_rc -signal/-clock` with
  NONFATAL fallbacks → `estimate_parasitics` → `repair_design` →
  `repair_timing -setup` → `detailed_placement`; then post-CTS `repair_timing -hold`;
  then post-global-route re-estimate + repair) is **emitted by
  `programs/phase3_one_shot_runner.py`** (phase3 PnR template).
- **`programs/pnr_timing_repair_completeness_check.py`** is the static gate that
  FAILs any PnR script missing that chain (the hold-only silicon-DOA shape).

Worked example (kept for context): benchmark_clean/sha256 v0.1.25 post-route
WNS = -102.76 ns, mis-blamed on the SHA round; real cause was the missing
`set_wire_rc` / `repair_design` / `repair_timing -setup` (STA optimistic,
RSZ-0089). After adding the chain (v0.1.26): WNS = +10.95 ns MET on the same RTL.
General across all OpenROAD-driven PnR — template-level, not chip-specific.

_Captured by benchmark-enhancement-capture 2026-05-28; extracted to programs in M4._

## Captured rule — a corner that is unreported is not a corner that met

**Enforced by a program — no longer prose judgment.**

This skill already said, in prose, *"Multi-corner sign-off (ss/tt/ff × low/high
temp × low/high Vdd)"* and *"Cross-corner view: if a path fails only at one
corner, adjust margin first."* Prose cannot fail a run. Measured consequence: a
campaign ledger carried **no STA column at all** while two ICs violated setup at
the slow sign-off corner (worst setup slack **-4.33 ns**, TNS -259.13; and
**-2.35 ns**, TNS -10.36), both persisting unchanged into the post-fix verify
runs. Because timing was simply absent from the record, "the phase-3 failures
were LVS tooling artifacts" — true of the LVS part — was allowed to stand as the
whole explanation.

```bash
python3 programs/flow_engine.py report --project <run_dir>
```

Review the native STA results and their original limits for each reported corner.
Open the referenced OpenSTA logs and resolved configuration. Check:

- **R1** a reported corner is unnamed, or a corner carrying no sign-off role is
  characterised only half-way (setup without hold, or the reverse);
- **R2** a corner the flow DECLARED it would analyse has no datapoint for the
  role it was declared to serve — including the case where an STA verdict JSON
  outlives the report it cites, and a corner whose native report says
  `No paths found.` (NOT_MEASURED, never 0 violations);
- **R3** any sign-off corner violates. **A typ-only "MET" is a misleading pass**
  and never carries the run; when the typ corner met while a sign-off corner
  violated, the finding says so in those words;
- **R4** a multi-corner claim is not backed by multiple corner LIBRARIES —
  either the collapse is undisclosed (`R4_MULTI_CORNER_CLAIM_UNSUPPORTED`) or
  the run records no corner-to-liberty resolution at all
  (`R4_LIBRARY_RESOLUTION_UNRECORDED`);
- **R5** DRV is violated (`R5_DRV_VIOLATION`) **or was never queried**
  (`R5_DRV_UNQUERIED`).

### R4: a "multi-corner" run that read one library

Measured: a flow's "multi-corner" STA read the **typ liberty three times**,
varying only the SPEF. Three corners were reported; **one library was analysed**,
and the report did not say so. The degradation path is *designed* — the runner's
own docstring says that when corner libs are unavailable *"it degrades to the
single-corner `read_liberty` (byte-identical to the pre-multi-corner
emission)"*. **The degradation is not the defect; the silence is.** A degraded
run was byte-indistinguishable from a genuine one. What that silence cost: real
PVT STA run by hand closed setup+hold at three corners with TNS=0, but carried
**139 `max_slew` DRV violations at the slow corner**, entirely invisible to the
flow's single-corner check.

R4 is judged at **run level**, not per axis: a single-library RC axis is *not* a
degradation (the RC axis varies parasitics, and one process library across its
corners is correct by design). The degradation is when the run as a whole reports
several corners while never analysing more than one distinct library on **any**
axis. Judging per axis would label every healthy run degraded — the mirror image
of the defect.

A disclosed collapse is **not** a FAIL. It yields the verdict
**`SINGLE_CORNER_ONLY`** (exit 0): a PDK that genuinely ships one library cannot
do better, and failing it would fabricate a violation on every single-library
PDK. But the verdict *string* carries the limitation, so no downstream summary
can quote a bare "PASS" and have it read as multi-corner closure. **Never record
a `SINGLE_CORNER_ONLY` run as multi-corner sign-off.**

### R5: DRV must actually be asked for

`report_check_types -max_slew -max_capacitance` is what surfaces slew/cap
violations. If the flow never emits it, the report **cannot** show a slew
violation however many exist — an unqueried limit is indistinguishable from a
met one, which is the same disease R2 names for unreported slack. The emitter
attests the query with a `SIGNOFF_CHECK_TYPES_REPORTED` marker; its **absence**
is what separates "queried and clean" from "never asked".

Use the native configuration's `STA_CORNERS`, resolved Liberty files and
per-corner OpenSTA reports to identify the analysed corners. Compare their
setup WNS, hold WNS, TNS and DRV values against the original limits. A corner
name alone does not prove which library was read. Report absent corner or
library measurements as `NOT_MEASURED`, and review every tool result before
claiming signoff.

## Captured rule — split register paths from port paths before repairing

Read the native `summary.rpt` column "Reg to Reg Paths" next to "Worst Slack"
before touching the core. When every register-to-register path meets and only
the overall worst slack fails, the violators start or end at a port. Port paths
include the chip SDC (input/output delay, output load), pad cells and the core
data segment. Classify those contributions before choosing a physical or RTL
repair.

Measured on the SHA256 chip (sky130, 25.9 ns, nine corners, 2026-11-08):
register-to-register setup +0.0158 ns and hold +0.0308 ns in all nine corners,
while the overall result was setup -0.207 ns (`address[2]` to `read_data[0]`,
combinational input to output) and hold -0.031 ns (`write_data[25]` to a
flip-flop), both only in `max_ss_100C_1v60`.

Do the budget arithmetic for a combinational input-to-output path through two
`sky130_ef_io__gpiov2_pad` cells at the slow corner. The stock 20 % input delay
plus 20 % output delay is 10.36 ns. Pad IN costs 2.36 ns and pad OUT 4.94 ns
into 1.2 pF. That is 17.66 ns of 25.9 ns before any core cell switches.

In the same corner, read the design-rule counts. Max slew 5,131 and max cap 179
in `max_ss` against 73 slew in the ff corners do not establish repair scope.
The repair logs subsequently confirmed all nine corners were loaded. Check
the native configuration and loaded libraries. Never pass by changing IO delays,
loads or limits: they are documented or stock values. Close it with repair over
every sign-off corner, or in the design: register the port, or have the design
documents declare the interface budget.

## Captured rule — preserve routed SPEF through native setup and hold repair

Initialize detailed-route parasitic estimation before reading routed SPEFs.
Run native `repair_design`, then `repair_timing -setup`, then `-hold`, keeping
native buffer-removal moves available. Recheck the rerouted, re-extracted State.

Measured together on one sky130 routed State at 25.9 ns with nine corners and
image 0.4.75: these changes moved setup/hold from -0.207178/-0.031304 ns to
+0.011912/+0.047841 ns, with route DRC and antenna zero. The input-port hold
path measured -0.031304 ns before hold repair and +0.189559 ns afterward,
before rerouting. IO delays, loads and zero-slack limits stayed unchanged.
This was a routed-State replay, not a fresh full-chain proof or an isolation
of each individual change.

Timing closure did not close DRV. The final `max_ss` report retained 5,042 slew
pin violations: 66 on PAD nets, 8 on pad core-facing nets and 4,968 on core
nets. Cap retained 179: 166 on two AMUX ring nets, 10 on pad core-facing nets
and 3 on clock nets. Design repair loaded all nine corners. Join native
violating pins to netlist nets before attributing residual DRV to pads or
missing corners; retain the native failures.

## Captured rule

Do not interpret a merged diagnostic as a changed native power model. On
SHA256's original routed State, cpu_queue
`sha256-power-stock-native-complete0476-oai` ran released 0.4.76 STAPostPNR
across nine corners: TT min/nom/max each remained **41.623584926 mW** against
the unchanged strict **<5 mW** limit. Native Liberty marks the shared AMUX
pins `signal_voltage_type : "analog"`; a functionless analog connection is
not an implicit digital toggle generator.

Fork repair https://github.com/vibeic/OpenSTA/pull/23 preserves that Liberty
attribute and leaves such unannotated pins unknown. In cpu_queue
`sha256-power-analog-compile0476-oai`, compiled baseline/patched OpenSTA on
the same SHA256 State gave TT **41.623584926 -> 0.001230405587 mW**;
SS **36.502283067 -> 0.148756459 mW**; FF
**104.360230267 -> 0.009407562 mW**. All non-power STA metrics were unchanged.
No chip activity annotation or original limit was changed. Minimal floating
analog activity changed **3.86100e6/s propagated -> 0/s unknown**; an explicit
annotation and a genuinely driven analog connection retained **3.86100e6/s**.
Two existing power regression outputs matched their goldens byte-for-byte.

These are source-repair measurements, not a released-image full-chain PASS.
Unknown analog activity does not mean physically zero power, and both reports
still have zero core dynamic power, which must be investigated independently
before claiming actual operating-power closure. Do not carry the repaired
TT number into another State or replace a fresh native FAIL with it.

A low native power total is not closure if a disabled bidirectional driver
has erased incoming activity. Probe the actual input-pad and core-clock
pins before interpreting it. On SHA256's routed State, released 0.4.76
reports **41.623584926 mW TT**. OpenSTA analog-source repair #23 alone drops
that to **0.001230405587 mW**, but the real pad PAD/IN and core flop CLK/Q
all remain at **0 transitions/s**. Do not adopt that as operating power.

Dependent native repair https://github.com/vibeic/OpenSTA/pull/24 preserves
load-side activity when a three-state driver is disabled, does not charge
that disabled driver's external switching to the chip, seeds clock roots,
and retains generated-clock waveforms. cpu_queue
`sha256-bidir-clock-waveform0476-oai` built both sources in image 0.4.76 and
replayed the same SHA256 State across nine corners: combined TT
**33.619578928 mW**, SS **27.256652713 mW**, FF **73.854938149 mW**. TT still
**FAILs the original <5 mW**. All non-power STA metrics were unchanged.

Actual pad PAD/IN and core flop CLK now have **7.72201e7 transitions/s**;
flop Q has **4.06224e4/s**. Three existing native power regressions remain
byte-identical to their goldens, including generated-clock **duty 0.250**.
An intermediate clock experiment produced duty 0.500 and was rejected,
not used to change the baseline. No chip activity override, clock-period
change, library edit, waiver or limit adjustment was used. Native TT group
power is **14.30617 mW Clock**, **16.48368 mW Macro**, **2.566122 mW Sequential**,
and **0.2634334 mW Combinational**; actual design power reduction is still
needed, not merely a new acceptance summary.

## Captured rule

Do not infer `CTS_DISTANCE_BETWEEN_BUFFERS` from cell height. The explicit
TritonCTS `-distance_between_buffers` mode is a different construction policy
from ordinary slew/capacitance characterization; a legal physical segment
length is not an electrical buffer-spacing budget. Preserve native automatic
spacing unless the implementation explicitly requests a distance. Do not
change max slew/capacitance, clock period, uncertainty, or I/O delay to make
a timing row pass.

Subservient on image 0.4.76, main v1.40.65 (document-authorized 35% utilization):
removing the injected 13.6 um forced distance changed Chip routed setup from
−5.38684845 ns to −2.67480268 ns and hold from −0.04831780 ns to +0.10409396 ns.
Chip candidate SI remains FAIL on its original setup >= 0 limit; no closure
claim is justified. Classic candidate SI now PASSes: setup +0.58434148 ns,
hold +0.10575452 ns (previously +0.26383874 ns / −0.01205236 ns). Bounded
chains: Chip 28 PASS / 1 FAIL; Classic 27 PASS / 0 FAIL. No new failed rows
relative to the utilization-corrected baseline. Before the utilization fix,
the same CTS change exposed compact-core placement/padding failures: fix the
earlier floorplan root cause, do not hide those failures or accept a fallback.
Native focused config/CTS/PPA tests before rebase: 140 passed / 1 skipped
baseline, 141 passed / 1 skipped changed. Evidence:
`subservient-{ic,ip}-cts-characterization-v14065-i0476-oai-20261109`, native
reports preserved in `reports/native-steps.tar.gz`.

Leader-review cleanup on v1.40.66 removes the obsolete spacing helper, its
import/call, and tests' helper monkeypatches rather than retaining a no-op.
Generated configuration tests cover both absent and explicitly selected CTS
spacing. Native narrow tests (`subservient-cts-cleanup-v14066-unit-i0476-oai`):
baseline 146 passed / 1 skipped; cleanup 148 passed / 1 skipped. No new design
chain was requested or run for this behavior-preserving cleanup. The IC
output-path document gap and negative setup slack above remain unresolved.

## Captured rule

Do not silently filter a design author's supported native repair actuator.
`VIBEIC_PRR_SLEW_MARGIN_PCT` is an implementation optimization target, not the
original signoff max-transition limit. Make it available in the same existing
configuration path as native setup/hold margins; keep signoff at the original
0.75 ns in all corners and retain electrical/functional regressions explicitly.

Subservient IP on v1.40.69/image 0.4.76, authored native slew margin 40%:
final SS slew counts 138/66/192 -> 0/0/0; final electrical row FAIL -> PASS,
setup +1.467326746 ns / hold +0.014141966 ns. Candidate GLS still PASSes. Final
GLS remains FAIL (5 -> 15 functional failures against the boundary-corrected
baseline), and EM remains FAIL (514 violations, 664.63% -> 678.78% utilization).
Do not call tighter slew closure full signoff, suppress the functional failure,
or weaken the original limits. Native configuration/PPA tests: 124 -> 125
passed, 1 unchanged skip. The authored choice is retained in
`docs/research/subservient-native-implementation/slew.json`; native evidence is
`subservient-ip-native-slew-repair-i0476-oai` and
`subservient-native-slew-margin-unit-i0476-oai`.

## Captured rule

### SHA256: retain floating extracted RC networks when `*CONN` is empty

If native OpenRCX emits `*D_NET`, an empty `*CONN`, then real `*CAP`/`*RES`
records, do not delete that network, rewrite SPEF, invent pin connections, or
call a parser abort a timing/power PASS. A floating extracted network can still
contain real resistance/capacitance. The native reader must retain those
components and continue parsing the next network without treating the empty
connection list as a terminal.

OpenSTA fork PR #25 (`38ad897`, base `7ffe5da`) extends the connection-list
production from one-or-more to zero-or-more. Measured cpu_queue
`sha256-spef-empty-conn-retained0476-oai`, image 0.4.76: identical **233** native
parasitics/power module tests, **1 FAIL -> 0 FAIL**, `NEW_FAILED=[]`; all existing
goldens remain unchanged. The new C++ control already passes with omitted
`*CONN`; the explicit-empty variant fails on base and passes after the repair.
Both assert two retained orphan nodes, **2/3 fF** capacitances, one **17 ohm**
resistor, no terminal on either orphan node, and the subsequent connected
network's **24.2 ohm** resistor.

`sha256-spef-empty-conn-state0476-oai` replays the unchanged gated SHA256
extraction: **nine parser-failed STA corners -> nine measured reports**. Those
reports expose residual hold violations and **TT 5.275317 mW**, still FAIL at
the original **<5 mW** bound. This is a parser repair, not SHA256 power/timing,
physical-connectivity, or final-adoption closure. Fork gatekeeper review and a
released image containing the repair remain required.

## Captured rule

An implementation setting accepted by configuration is not an automatic fix if
a fresh design never selects it. Offer native `VIBEIC_PRR_SLEW_MARGIN_PCT` values
20 and 40 as ordinary Level-2 proposals when the reference actually executed
`Vibeic.PostRouteSizing`. Keep reference-first ordering, the existing 24-run
budget, pinned document settings, and the original all-PASS/native-violation
eligibility in `flow_explore`; do not adopt an otherwise failing trial or feed
a hand-authored margin file into a proof chain.

Subservient's earlier native 40% actuator qualification changed original final
SS slew counts 138/66/192 to 0/0/0 at the unchanged 0.75 ns bound, but was not an
automatic fresh-chain selection and retained EM/GLS failures. The program now
proposes both isolated native margin moves inside the existing search budget;
it also records this setting in resolved candidate configuration. No default
margin or acceptance limit changes. Focused native PPA tests: 14 -> 17 passed,
1 unchanged skip (`subservient-native-slew-search-unit-i0476-oai`). A complete
Subservient all-PASS PPA winner is still required; no adoption is claimed while
an original electrical/functional row fails. The automatic proposer and the
unchanged native-only selector are the program-level capture.

## Captured rule

Clock-to-Q path SPICE must precondition the launch register before capturing
the requested transition. An asynchronous clear/preset is not a reason to omit
warmup when the native exported side-input assignments prove that control
inactive. Keep complex/unknown controls unsupported rather than guessing;
do not force Q or change the chosen path, PDK models, or correlation tolerance.
The program repair is https://github.com/vibeic/OpenSTA/pull/26, branch
`fix/spice-async-sequential-warmup`, head `8949df9f`, base `7ffe5dae` (fork
review/merge belongs to the gatekeeper, not the author).

Measured PWM4, image 0.4.76: `pwm4-ic-spice-and-pin-native-v14072-i0476-oai`
reported NOT_MEASURED on all three original worst-corner paths because the
endpoint never transitioned. `pwm4-ic-spice-async-warmup-after-i0476-oai`
reported the same native row PASS, correlation errors 0, 3/3 CORRELATED.
STA/SPICE delays were 15.846740/14.893308 ns, 15.757048/14.804521 ns, and
15.955847/14.911439 ns. Absolute percentage errors 6.0166%, 6.0451%, 6.5456%
are below their unchanged native tolerances 13.5726%, 13.6498%, 13.4798%.
`pwm4-opensta-async-spice-headers-i0476-oai` measured two failing async warmup
controls before the repair and all 20 native SPICE regressions passing after.
This capture is program-level: the actual fix is in the tool fork; this plugin
branch records the routing and measured reusable experience only.

## Captured rule

### SKY130: estimate unrouted wires with the platform's calibrated layer RC

When routed max-slew/max-cap counts are an order of magnitude above what
global-route repair reported, compare the pre-route wire estimate with the
extracted one before touching any repair margin. LibreLane applies wire RC
from the PDK variable `LAYERS_RC` (its `set_rc.tcl`); the sky130 PDK
configuration does not set it (the values sit commented out in LibreLane
`config/pdk_compat.py`), so OpenROAD falls back to tech-LEF RC, about half of
the extracted capacitance. OpenROAD-flow-scripts sets the calibrated values in
`flow/platforms/sky130hd/setRC.tcl`. Our default lives in ONE place,
`programs/flow_config.py` `SKY130_LAYERS_RC` (`native_wire_rc`), is compared
with the installed ORFS file by `test_native_wire_rc_matches_installed_orfs_platform`,
applies only when `PDK` starts with `sky130` and `LAYERS_RC` is unset, and
never overrides a PDK- or project-supplied value. Signoff extraction, limits
and corners are unchanged; it is not a margin.

Caravel `user_proj_example` IP, image 0.4.76, paired full child chains:
final max_ss slew/cap 579/13 -> 21/0 (nom_ss 551/12 -> 10/0), setup WS
+0.643 -> +1.271 ns, hold WS +0.157 -> +0.389 ns, std-cell area
108020 -> 109709 um2, power 0.773 -> 0.831 mW
(`caravel-child-layersrc-base-v14082-i0476-cl`, `caravel-child-wirerc2-i0476-cl`).
Subservient IP sky130 full public entry stays 44/44 before and after
(`caravel-wirerc2-subservient-ip-{before,after}-i0476-cl`). The 21 remaining
pins are weak drivers that routed `repair_design` does not resize (Resized 0);
that is a separate routed-sizing rule, not a wire-RC residue.

## Captured rule

### Routed max slew left by `repair_design`: size the weak driver, do not add a margin

On detailed-routing parasitics OpenROAD `repair_design` does not resize
drivers and buffers a net only when its own Steiner estimate violates, so a
weak driver whose routed load breaks the Liberty slew limit survives routed
sizing with `Resized 0`. When the routed SPEF still reports max slew after
`repair_design`, `Vibeic.PostRouteSizing` runs the existing bounded
linked-Liberty drive-strength pass (the one `Vibeic.PostRouteRepair` already
uses): smallest legal functionally-equivalent master that measurably improves
the violating net, kept only if it does. It is a measured repair on the routed
SPEF, not a target margin; the v1.40.82 routed-repair headroom and all limits
are unchanged. `VIBEIC_PRR_BOUNDED_DRIVE_STRENGTH` (default on) is the one switch.

Caravel `user_proj_example` IP, image 0.4.76, paired full child chains on the
calibrated wire RC: max_ss slew 21 -> 0, nom_ss 10 -> 0 (18 drivers tried, 16
kept: `and2_0`, `clkbuf_2`, `buf_1`), setup WS +1.271 -> +1.362 ns, hold WS
+0.389 -> +0.375 ns, std-cell area 109709 -> 109583 um2, power 0.831 -> 0.823 mW;
`final_electrical_analysis` FAIL -> PASS
(`caravel-child-wirerc2-i0476-cl`, `caravel-child-drivestrength-i0476-cl`).

## Captured rule

### Routed slew is judged again after the reroute: size within the stock slew share

`Vibeic.PostRouteSizing` measures on the routed SPEF, then the step legalizes,
reroutes the whole design and extracts again. A net just inside its limit on
the first SPEF can land outside it on the new wires with no cell on it changed,
and the sizing pass never saw it as a violator. So the routed repair keeps the
share of the limit that stock LibreLane already keeps in the last repair before
detailed routing: `VIBEIC_PRR_SLEW_MARGIN_PCT` defaults to the design's
`GRT_DESIGN_REPAIR_MAX_SLEW_PCT` (`flow_config.routed_repair_headroom`, the
one place that also derives the setup and hold headroom). `repair_design
-slew_margin` and the bounded drive-strength census both use it; the census
reads OpenSTA's full max-slew check list and counts a row whose slack is
inside that share of its own limit. This replaces the "no margin" wording of
the rule above for the selection of nets only: the swap is still the smallest
measured one, and the sign-off limit, corners and SDC are unchanged. An
authored `VIBEIC_PRR_SLEW_MARGIN_PCT` (including 0) wins.

How to recognise it: the violating driver is absent from
`bounded_strength_before.rpt`, the step's sizing log ends with slew 0, and the
same pins violate in the step's own closing STA.

Caravel `user_proj_example` hardened from the produced RTL, image 0.4.77:
`fanout2319/X` (buf_1, 17 pins) not a violator in the step, 1.0166 vs 1.0 ns at
max_ss after the reroute; with the 10 % share it is sized buf_1 -> buf_2 in the
step (15 -> 25 drivers kept), max_ss max slew 17 -> 0 at all nine corners,
setup WS +1.234 -> +0.511 ns, hold WS +0.321 -> +0.329 ns, cell area
115530.80 -> 115549.57 um2; `final_electrical_analysis` FAIL -> PASS
(`caravel-parent-child-in-context4-i0477-cl`,
`caravel-child-slew-headroom-diag-i0477-cl`).

## Captured rule

A native max-slew report can name both top-level ports and instance pins.
`get_ports` returns OpenSTA `Port` objects, which `get_nets -of_objects`
does not accept. Convert each fallback port with `sta::get_port_pin`.
For a top-level pin, follow its `term` to the die-side `net`, as OpenSTA's
native `report_pin` does. OpenROAD deliberately gives that pin no external
net, so calling `get_nets -of_objects` on the converted pin still yields
`NULL`. Keep the existing instance-pin lookup and refuse missing terms or
nets. Do not infer a net from its port name, drop port rows, or relax the
single-object and single-net checks in `vic_slew_violating_nets`.

The focused regression uses real OpenROAD slew violations on a port whose
net has a different name and on an instance pin. It also removes that
instance after the native report is written and requires the unresolved-pin
refusal. On image 0.4.76, the unchanged regressions fail twice before this
repair and both pass afterward. The positive test retains all nine native
violation rows; the stale instance is still refused. Whole-design timing
closure requires its own synthesis-origin consumer run.


## Captured rule — Keep native net identities across STA and OpenDB

OpenSTA display names can omit escapes that remain in an OpenDB net name.
Do not send `get_name` output to `dbBlock.findNet` as an identity conversion.
Convert the native STA net with `sta::sta_to_db_net` and use `dbNet.getName`
for the census key. For a hierarchical `dbModNet`, use its native
`findRelatedNet` connectivity. Keep unresolved physical nets as errors.

The synthesis-origin SHA256 consumer exposed an escaped bus-net refusal
after the top-level port repair. The new escaped-net case reproduces that
refusal before this conversion. Native hierarchical cases also demonstrate
why a flat-only conversion is incomplete. All six native cases now pass
across plain, escaped and hierarchical networks, with complete real
violation counts and explicit stale-pin refusal. These results qualify the
census repair; they do not establish whole-design timing closure.

## Captured rule — Read SPICE thresholds from the selected native pins

A mixed-rail path cannot use the largest DC source in its deck as every
signal's supply. `path_spice_tool` requests a companion HSPICE-format export
in the same OpenSTA session, with the same path arguments, cells and models.
Read each exact pin/edge's absolute threshold from its native delay cards;
keep the executed ngspice/Xyce deck, waveform event selection and original
Liberty-grid tolerance unchanged. Identify delay cards by their complete
native trigger/target name: an instance name containing `_delay_` must not
turn its slew card into a delay measurement. Missing, conflicting or failed
exports remain `NOT_MEASURED`, including independent grid references.

Neutral mixed-rail and nonzero-ground waveforms measure the expected 2 ns
delay using those native thresholds despite an unrelated 3.3 V source.
Correct thresholds cannot recover a missing launch. The retained SHA256
three-path run had no launch crossings: ideal side sources grounded passive
analog access pins connected to the clock pad. That separate tool defect is
OpenSTA PR 29; its native circuit controls establish the repair, while actual
path correlation still requires the complete consumer replay.

## Captured rule — Keep enabled flops outside the combinational cone

Use the correlated corner's own Liberty cell: an `ff`, `latch`, `statetable`
group or `clock_gating_integrated_cell` attribute declares sequential state.
Cell names do not establish that fact; a missing cell is a named error.
The existing path-correlation method compares the launch output pin through
the combinational cone, excluding its clock-to-Q stage.
When a native Liberty table cannot be derived, check the cell's `ff`
declaration and the selected timing type: a clock-pin `min_pulse_width`
constraint is not a `cell_rise` or `cell_fall` table. Correct the cell
classification and retain the original Liberty-grid calculation and limits.

## Captured rule — Load the selected PDK's native ngspice startup

Before diagnosing a SPICE convergence failure, check the selected PDK's
`libs.tech/ngspice/spinit` against the simulator's actual startup messages.
`path_spice_tool` copies a supplied profile to `.spiceinit` beside each native
arm and grid-reference deck. Preserve every byte except `num_threads`: it
states the CPUs available to that simulator process, so divide the existing
`container_cpus()` budget (affinity capped by the container quota) by the
number of simultaneous paths, with at least one thread. Set this before the
path worker pool starts; grid references inherit the same worker's share.
Three eight-thread simulators sharing four allowed CPUs need one thread each,
even when the outer container permits sixteen CPUs. Check the actual process
affinity and thread count before attributing elapsed time to convergence.
Ngspice reads that local user file after its system startup and before the
deck and models. Keep `HOME`,
`SPICE_SCRIPTS`, system code-model loading, original PVT, models and limits
unchanged. If the PDK supplies no profile, remove the producer's previous
local copy and retain native defaults.

A missing profile and a transient abort establish a control to run; they do
not prove that the profile cures convergence. Retain the original abort and
inspect the complete native replay before claiming path correlation. Partial
waveforms emitted after an aborted transient do not establish completion.

## Captured rule — Preserve Liberty meaning and the caller's comparison basis

Read exact cell/pin names and `direction`/`timing_sense` values in balanced
quoted or bare forms. A valid quoted declaration must not become a missing
cell or arc. Keep the original Liberty-grid calculation, its numeric samples
and bounds unchanged; do not supply a fixed tolerance when parsing fails.

For the standalone reference helper, an absent optional input-pin waveform
binding reaches the existing OpenSTA `write_path_spice` default ramp. The tool
owns its waveform, slew convention and receiving rails. A declared waveform
that cannot be resolved remains `NOT_MEASURED`; do not invent a pin binding.

The actual public three-path consumer changed from source `a4c62d99` reporting
`NOT_MEASURED` (`TOLERANCE_UNDERIVABLE`) to `6ed3fe0a` reporting all three
`CORRELATED` and Step 76
PASS, with `spice_correlation_errors = 0` meeting the original `== 0` limit.
SPICE delays were unchanged. Raw errors of 7.495436/4.577305/4.362303% met the
original derived grid bounds of 26.697739/19.945022/19.826403%. This caller uses
`characterize=False`; its JSON has no `pdk_characterisation`. This is raw
SPICE-versus-STA correlation, not full-path cell-reference calibration.

Separate component controls measured four untouched SS buf/clkbuf rise/fall
references and one explicit-NDW reference; the unresolved binding stayed
unmeasured with zero native reference executions. Both evidence sets used
qualified OpenSTA `fc82c72c` and image 0.4.77; the public replay additionally
used the PDK `740a7bf6` overlay. The image's default STA remains unproven by
this replay. Matched QA covered 157 unique IDs: 109 PASS/48 FAIL before and
136 PASS/21 FAIL after, with `NEW_FAILED=[]` and exactly the 21 original
baseline failures retained. These
results establish this row and the separate helper controls, not whole-IC
acceptance.

## Captured rule

For a generated chip wrapper, use the elaborated core port directions in
`work/flow/chip/preparation.json` when L9 does not declare the corresponding
scalar or bus. The pad generator already consumes these native directions.
An interface declaration in L9 may describe a bundled protocol without listing
its request, response, reset, and alert ports separately.

Keep explicit L9 directions. A structural direction alone does not remove a
timing obligation. OpenSTA must also report constant pad controls, and the
selected Liberty functions must prove that the reported reverse direction is
disabled. A live or unknown control leaves the finding open. Missing input
delay on an active input and missing output timing on an active output remain
failures at the original zero limit. The existing reader
`programs/flow_native_timing.py` combines these producer directions with its
native pad-control query and records both sources.

Measured on the 196-pad AES chip at 50 ns with stock image 0.4.81: each of
three native STA corners listed 122 input-pad endpoints. The existing reader
recognized only two clock directions from L9 and reported 360 required
endpoints. Reusing the elaborated directions and querying the same netlist's
constant controls changed the retained-report consumer from FAIL at 360 to
PASS at zero, with the original zero limit. Other native metrics stayed
unchanged. This measurement covers the report consumer, not a fresh full
implementation or a selected PPA trial.

## Captured rule

Preserve a supplied child configuration as an original input of its fresh
workspace. Carry an explicitly declared fanout bound into L19 before comparing
the native fanout report with that bound. An effective tool or PDK default is
not a design declaration, and a child's configuration does not set its parent's
limit. Native violations against a preserved declaration remain failures until
the physical repair meets that same limit.

## Captured rule — Diagnose iteration-index adjustment before critical selection

When a native worst path starts at iteration state and passes through an index
adjustment or range decode before a ROM, mux or operand-array selection, inspect
that cone and its fanout before proposing physical repair. The RTL may store a
count encoding that puts avoidable arithmetic ahead of the consumer's selector.
Hand this diagnosis to the RTL author using the existing `spec-to-rtl` index-domain
craft: store the active state in the index domain the consumer uses, reusing state
bits where possible and reserving other encodings for idle and completion.

This is a conditional RTL proposal, not permission to change input-mandated state
encoding or reset values. Preserve or remap any source-defined observables, and
retain command acceptance, reset aborts, completion edges and public latency.
Compare the original external behavior with native simulation or equivalence,
then remeasure setup and hold at every original signoff view and the same clock.
Report mapped and routed area at their actual stages as well; a timing recovery
can cost area and does not establish power or whole-design acceptance.

## Captured rule — Diagnose implemented clock power before attributing an area win

A smaller mapped netlist or floorplan does not establish lower implemented power.
When native power fails to improve with area, compare final clock-tree and
timing-repair cells, their loads and the native power breakdown at the same
activity, corner and extraction scope. Buffer area is diagnostic context, not a
substitute for measured power. Keep the input's clock and electrical limits.

If optimization is authorized, hand the diagnosis to the existing native CTS and
power-recovery proposal path, preserving document-pinned settings. A result from
joint characterization, clustering or other changes establishes that combined
candidate's outcome; do not attribute its gain to one knob without an isolating
native control. Keep rejected and failed candidates in the comparison. Report
area, power, setup and hold separately against the reference, including any
positive-but-reduced timing margin. Passing the original limits does not imply
an improvement in every metric or establish an overall better result.

## Captured rule — Printed SPICE nodes do not define the saved-vector population

When reviewing a SPICE memory or runtime optimization, preserve the original
native saving behavior, including source-authored saves and effective startup
inputs. Do not insert a restricted `.save` derived only from `.print` nodes.
Measurements, included decks, control blocks and the simulator's `.spiceinit`
can observe unprinted histories or define aliases that depend on them. Reading
only the top-level deck does not establish the effective observer population.

A completed transient and process exit zero do not prove those observations
survived. Compare the native original and candidate measurements, stored histories
and required waveforms; a matching printed waveform alone is insufficient.
If preservation cannot be established, keep the original native saving rather
than replacing a missing observation with zero or claiming successful correlation.
Do not override intentional source saves with a blanket save-all policy, alter
measurement definitions, or discard startup observers to qualify the optimization.

## Captured rule — Glitch noise is decided inside native timing windows, by a native deck

The routed signal-integrity row runs the glitch-noise program
(`glitch_noise.py`); read its result, do not redo it. Each quiet victim is
judged at every receiver against that receiver's noise margin (the documents'
margin, else the Liberty noise groups, else the PDK cell's DC transfer curve):
1. the charge-sharing bound (sum over aggressors of swing x the largest
   Cc / C at any victim node) passes a victim that stays within margin for
   any aggressor edge; an RC value from OpenSTA slopes is not a bound alone
   (a deck's near-step aggressor exceeded it 2.95x on Subservient IC);
2. otherwise a PDK-cell ngspice deck with every aggressor aligned decides;
3. only where that all-aligned deck fails a receiver, each aggressor is
   placed inside its own OpenSTA arrival window (same corner, every clock
   period); an aggressor driven from an input port takes its window from the
   constraints' `set_input_delay`. The linear superposition of each
   aggressor's largest in-window response bounds every staggered placement
   and picks the worst instant; the PDK-cell deck with every aggressor placed
   there decides. An aggressor the deck itself steps (no PDK cell, a near
   step) adds its charge-sharing term to that bound, so the bound covers its
   own deck; the worst instant and the deciding deck are still chosen from the
   windowed totals alone. A change to a bound never moves the deck that
   decides.

All-aligned is a bound, not a verdict: an aggressor that cannot switch at that
instant cannot add its bump there. The window bound alone neither passes nor
fails a victim, and the all-aligned deck does not fail it; the deck at the
worst in-window instant decides. The all-aligned result stands when there are
no windows, several clocks, a clock the constraints do not propagate (no
`set_propagated_clock`, so the arrivals omit its tree) or no linear network;
a window plan that fails leaves only that case on its all-aligned result. A
bump above the window bound while within margin contradicts the bound and is
not PASS. An aborted or truncated deck keeps FAIL or gives NOT_MEASURED, never
PASS. A real failure is fixed in the design (for example a stronger victim
driver through an ECO), never by moving the margin.

Deck stimulus: when source corners come from arithmetic (one aggressor's ramp
end, another's start), write them on a 1 fs grid. Two PWL corners 0.05 fs apart
stopped ngspice with "timestep too small" (delta 2.5e-24 s) under Gear, Trap,
KLU and an explicit MINBREAK; coincident or 1 fs apart, the same deck completes
with the same bump. That is the representation of the time, not a tolerance:
never loosen reltol, abstol or the minimum step to get past it.

A net that an input pad drives into the core is judged like any other net, and
always by a deck: the pad's library holding resistance is a delay slope, not its
output stage (on SPM-DFT IC the linear estimate said 1.59 of the margin, the
pad's own circuit 0.39). Without a pad circuit, or with a pad control pin the
netlist ties to no constant, it is NOT_MEASURED (`no_deck`). Its only repair is
spacing. Where ngspice cannot complete the circuit of a switching pad, the pad
is a near step: such a deck can clear a case, never fail one (`pad_model`). Do
not use the library's edge instead: the `gpiov2` circuit is steeper than its own
Liberty at the smallest load. `pad_model_list` names these cases.
A net that only pad cells receive has no library noise margin: the row
observes it and names it under `observed_nets`. Say so in a published record.

## Captured rule — Qualify transient solver speedups on unchanged signal-integrity cases

Use native transient accounting to identify the solver work that dominates
each decision tier before tuning its decks. If common integration orders
dominate truncation work, specialize them in the solver fork while preserving
the floating-point operation order and the fallback for other orders.

Qualify the solver change once on identical prepared decks with the same
build configuration, tolerances, and time-step criteria. First compare the
rebuilt baseline to the released binary. Then compare the engineering
measurements and decisions case by case between baseline and candidate,
including unresolved cases and near-limit cases that reach the reference
tier. Record CPU time by tier after establishing numerical parity.

### Large Step 70 runs

Prepare once with `glitch_shards.py`. Run repaired victims and hard cases first,
then finish the worst corner, the second worst and the rest. Budget one search
per core and cap concurrent simulators across all ranges at the granted cores.
Read non-PASS results as they arrive. Collect related failing victims for one
reroute once a native violation establishes the need for repair. Investigate
missing measurements separately. Prepare the changed route afresh and merge
each complete round, including reopened cases, before claiming a result.

## Captured rule — glitch margins and repairs use the receiver's own levels

A slope-based RC estimate is an observation, not a bound; only the charge-sharing
bound or a deck can pass a victim. A Liberty-stated margin is the receiver's own
input level: VIL for a low victim, VDD - VIH for a high one (not VIL - VOL of a
driver). The repair loop acts on every victim the judge fails on any basis it
decides with, Liberty included; a basis the judge cannot use stops the loop with
its reason on the row. A victim standard B leaves inside its guard band
(`distributed_guard_band`) is repaired the same way: upsizing a holder only adds
margin, and the next measurement decides it; never move the guard band to clear it.

Design rule the program cannot check: a 1x holder (`buf_1`, `dfxtp_1`, any `_1`
output stage) on a core net coupled to many neighbours or an input pad's core-side
net is the first to fail at the fast corner (ff, -40 C, margin VDD - VIH about
0.39 V on sky130): give such a net a 2x driver at implementation instead of
waiting for Step 70. A Step 70 that runs without Step 63 in its window leaves the
next request (`work/flow/glitch_repair_request.json`); re-enter from Step 63.

The loop asks for one extra routing track per victim first, for two where one was
not enough, then for a stronger driver. When you write a request by hand, keep
that order, and do not leave a victim out because its neighbour is spaced: the
reroute changes neighbours. `vibeic__glitch_repair__spacing_dropped` names the
nets that had no room for their rule; more spacing there cannot help.

Read an edit back before you pay for the next step. Right after Step 63 count
`GVR_ECO ... changed=1` against the request and read every `GVR_REFUSED` line; in the
routed database each `vic_glitch_buffer_*` must drive the receivers you meant. A
clean route and clean timing say nothing about either, and Step 70 finds it a day later.

Plan a batch by the wire length it reopens, not by the number of nets. On one sky130
route 159 spaced nets stayed at hundreds of violations, 66 nets of 1.7 mm in all were
clean in one pass, and 60 nets with 17 mm stalled. Space the short nets first. Give a
long trunk with many aggressors a repeater near its middle: it needs no free track.
In a request by hand, `buffer` with attempt 11 (farthest half) or 12 (farthest load)
uses the drive-8 repeater, and `size` with attempt N asks for drive N of the same
family; `size` and `spacing` also work on a clock net, a repeater never does.

Stay out of a full spot. When a repair stalls, the log names the 50 um window with most
violations. Put it in the request as `"avoid": [[x1, y1, x2, y2]]` (um): no new buffer
is placed there, and global routing takes the reopened nets around it. On that same route
33 repeaters stood at 418 violations after nine iterations, most of them in one window,
though not one driver sat in it: the wires only passed through. With the window closed
the same edits were below 100 after seven. Look at where the nets start and end before
you drop an edit; one that ends inside still enters, so give it a stronger driver
(`size`) instead of a repeater outside, which adds a second pass.

To edit a route that already passed Step 63, move its directory
`steps/post_route_timing_repair` to `local_route` and set `"keep_route": true`: only the
requested nets are opened again. Without `local_route` the earlier repairs of the row run
first and open wires nobody asked about.

After a repair, read `glitch_linear_peaks.json` of the row before its simulations
end: it names every net's linear peak over its margin on the new route. A reroute
moves neighbours, so nets that were quiet before can stand at the top. The list is
an observation: it says where to look, and only the row's own check decides a net.

## Captured rule — what a glitch PASS by samples or by legal search rests on

- **Margin from a DC sweep.** The unity-gain point lies between two sweep points.
  Take the point before the first |gain| >= 1, never the one after: rounding up
  by one step of a 400-point sweep made margins up to 0.9 % too large. When a
  margin rule changes, decide again every case whose stored numbers no longer fit.
- **Every hold scenario.** A victim driver can hold its net in several input
  states. Keep the screen value, level and climb ends of each scenario, not only
  of the deciding one; otherwise the others cannot be checked or decided again.
- **An early-ended search.** Judge it on the highest saved deck inside the arrival
  windows, not only on the level its climb reported. Level, allowance, guard and
  band must fit the margin with that deck too.
- **A search used as calibration.** Ask what it moved, and on which grid, before
  you trust its maximum. An older search that moved 2 or 3 aggressors on a coarse
  grid was beaten by a plain linear start in 3 of 6 replayed cases. Check a new
  search against an exhaustive grid on a small case.
- **What the alignment guard covers.** It is measured from the highest of the four
  samples, two of which ignore the arrival windows. The legal samples alone can
  miss far more than the guard (figures: `g_align_coverage` in
  `flow/rtl_conventions.json#distributed_glitch_guard_bands`). Look first at a
  PASS whose highest sample is a legal one.

## Captured rule — OpenSTA black boxes and dropped connections leave corners untimed

Require complete timing and link reports for each required operating point.
Check whether a black box is physically inert from native connectivity and
master class across every instance in the linked netlist. A matching configured name alone gives no credit. A dropped
named connection such as OpenSTA Warning 201 leaves that corner untimed even
if its slack table looks clean. Preserve measured violations elsewhere.

For regression, use a supply-only physical filler control, then put a signal
on an unresolved master with the same configured name. Drop a named port from
a separate timing model, or omit one corner's slack report while retaining
the others. Check that each affected corner loses coverage and a measured
violation in another corner survives (`c35f6911`, `f0db42b4`).

## Captured rule — Account for completed signal-integrity work

Compare completed spot checks with the already selected population and retain
any confirmed counterexample. A clean subset cannot supply a complete result.
Test by removing one selected measurement and then repeat with a confirmed
violation elsewhere (`db7e81a4`).

For a performance-only change, compare the native waveforms, case population,
peaks and decisions with unchanged decks and settings. Report elapsed stages
as measurements, outside result identity. Reuse waveforms from the same case
only while the probe and aligned deck are identical. Exercise coincident and
shifted edges to catch accidental reuse. With one thread per small deck,
compare an inherited CPU grant with an explicit worker setting and verify that
unrelated startup directives survive (`de52548d`, `8dbc9fac`).
