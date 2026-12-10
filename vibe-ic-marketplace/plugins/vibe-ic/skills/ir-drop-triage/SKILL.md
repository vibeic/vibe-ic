---
name: ir-drop-triage
description: Triage static and dynamic IR-drop and electromigration (EM) reports from power signoff tools (Voltus, RedHawk, PrimePower). Use when the user says "IR drop", "power grid", "dynamic voltage drop", "electromigration", "EM violation", "hotspot", "power signoff".
---

# IR-Drop / EM Triage

Power integrity failures can turn a timing-clean chip into a field failure. This skill reads native IR-drop and EM reports, pinpoints hot regions, and proposes power-grid fixes. The native tool result against its original limit determines signoff.

## When to use

- After initial power grid insertion
- After placement (static IR)
- After routing + SDF back-annotation (dynamic IR)
- Whenever tapeout checklist flags an EM-density violation

## Inputs

1. IR-drop report (static + dynamic)
2. EM report (current density per metal layer)
3. Power grid definition
4. Switching activity file (VCD, SAIF, or propagation from simulation)
5. Floorplan with macro/standard-cell placement

## Workflow

1. **Read the native drop and declared budget.** Compare the selected row's
   native report with its original limit and operator. The static-report reader
   `programs/ir_drop_budget_check.py` accepts a supplied budget; it provides no
   default acceptance limit. Without a declared target, disclose the measured
   value and missing target as observations instead of inventing a percentage.
2. **Verify the declared native view population.** Match the required PVT/RC
   views to the completed native IR and EM reports before reducing to a worst
   value. A default nominal view or a subset selected by a corner-name pattern
   does not establish coverage of the remaining required views. Use each view's
   own supply voltage when reading percent drop. An unchanged worst value does
   not prove an unchanged or complete population. Retain missing required views
   as unmeasured obligations; use existing completed reports without rerunning
   passing views merely to confirm them.
3. **Identify the native analysis and its claim.** Keep static solutions,
   scaled-static bounds, native vectorless dynamic bounds and activity-driven
   transient results distinct. Multiplying a static drop by a constant does not
   measure a dynamic waveform; a vectorless bound is not an operating trace.
   Compare each declared requirement with its own eligible native result and
   original limit. If the required dynamic evidence is absent, retain that
   unmeasured obligation alongside any valid static result; do not substitute
   the larger bound or invent a dynamic requirement when the input is silent.
   Preserve a required native transient failure rather than clearing it because
   static IR passed. Keep the model, stimulus and unmeasured reason visible.
4. **Classify the measured cause.** Inspect the native voltage/current map,
   grid connectivity, via arrays, strap pitch, metal width and switching
   activity at each hotspot. Separate sparse straps, narrow metal, weak via
   connections and local switching demand using the tool's actual data.
5. **Choose a physical fix.** Add straps or vias, widen metal, add decoupling,
   or reduce local switching demand when the measured cause supports it.
   Rerun native IR and EM analysis against the same original budgets.

## Native PDN implementation choices

Read the failing segment's layer, coordinates, current, cross-section and
original limit from the native EM report. Distinguish a metal-width violation
from a per-cut via violation before choosing a repair. A width-scaled utilization
is only a prediction; rebuilding the grid can redistribute current.

For the native flow, use `programs/flow_config.py --project <project> --route ic
--set KEY=JSON` to record the selected `PDN_*` setting. The program preserves
other choices in the existing `plugin_output/declaration.json` and emits the
configuration that consumes the move. This is an implementation choice, not a
new specification limit or a required declaration contract. Do not change the
user's prompt or generated L documents to express it.

Keep the original report and the rollback value. Resume through the public
entry from PDN generation, then remeasure EM, IR, timing and physical verification
with their original limits. A changed declaration alone does not invalidate a
retained result or establish that the candidate ran.

## Output format

- `power/ir_triage.md`:
  - Hotspot table with coordinates, cell, drop %, fix
  - EM violation table with metal layer, current density, fix
  - P&R script snippets (strap insertion, decap placement)
  - Estimated impact on routing congestion

## Technical basis

Power integrity references: Tan & Roy "On-Chip Power Delivery and Management". Commercial signoff: Ansys RedHawk, Cadence Voltus, Synopsys PrimePower. Open-source: OpenROAD `psm` (PDN analysis).

## Handoff

- PDN changes → `/flow-orchestrate` to re-run PDN + route
- Timing impact of sizing changes → `/sta-review`
- Decap placement → `/placement-optimize`

## Captured rule

Read the native EM report's layer, coordinates, current, cut count, area and
original current-density limit before choosing a repair. A small IR drop does
not clear an overloaded via array. For a via-array bottleneck, use the native
PDN geometry options through `flow_config.py` to widen the landing or provide
more connections, then regenerate PDN and rerun the affected routing, timing,
physical checks, IR and EM against their original limits. Preserve a proven
design requirement in its own input documents so Phase 1 carries it into L19;
do not make one measured width a global default or use a hand-set declaration
as proof of document ingestion.

An EM via-array bottleneck is not repaired by IR drop alone. Subservient's native
Classic reference had only low IR drop but514 EM violations /664.63% utilization
at the original100% limit. A wider landing alone still failed313/390.73%; retain
that failure. Derive denser template-grid proposals from measured native EM,
then let original native EM/DRC/routing/timing decide. Include native CTS/slew
choices when clock power/fanout remains a constraint; do not waive fanout1 just
because33 earlier rows PASS. The program-derived eligible complete candidate
measured EM0/69.98%, DRC/LVS0 and44/44 native rows PASS on image0.4.76. The actual
proposer/selector (not a hand setting or this lesson) captures the recovery.

## Captured rule

Before changing a power grid for a via electromigration failure, read what the
report compared. A foundry states a via limit as a current per cut; a density
over the cut area against that same number is a different, far stricter rule.
The native report says which it used ("Vias judged per cut", and the basis
column of the per-segment rows). When a PDK's cut limits are per via, its cited
per-via table belongs in `programs/pdk_registry.json` (`em_current_limits`,
with source, temperature and cut size), and the same per-cut comparison then
serves every design on that PDK. Measured on SKY130 (the technology LEF says
"mA per via"): a hard macro's rail-to-strap crossings carried at most 0.109 mA
through 10 cuts. Read as a density that was 19 violations, worst 166.44 %; per
cut it is 3.7 % of the 0.29 mA limit, and the row passed with 0 violations,
worst 8.08 % (met1), on identical segment currents. The limit itself is
unchanged. Widening the straps does not address such a finding.

## Captured rule

A connected, unloaded power grid can have a valid native PSM solution with
solved supply voltages and zero load current. An empty load-current map does
not invalidate that solution. Judge IR drop and electromigration from the
native reports against the original limits. Do not invent a load to obtain a
solution or waive an unmeasured result.

An unloaded-grid result does not establish loaded-grid performance. Include
the design's actual power demand when evaluating loaded IR drop and EM.

## Captured rule

A reduced macro timing model may omit power groups while its native child
State already contains corner power. Pass that measured watt value to the
native PSM instance-power input for the matching parent instance and corner.
Let PSM convert power to current through the actual supply connections. Do not
invent a load, reuse a different corner, or substitute zero for missing power.
A repeated handoff must use the current child State rather than an earlier
generated power input. Keep actual loaded analysis open until the native
report includes the design's demand.

If a requested child corner has no native power, report NOT_MEASURED with the
child and corner before launching IR/EM. Preserve the effective authored
post-read hook, including a root override. A repeated handoff regenerates
power from the current child State and never sources an earlier generated
power script.

## Captured rule — Compare IR observations over the same population

Before comparing native average IR drop across a model, geometry or library
change, read what the tool averages. A mean over network nodes changes its
population when pin metal or network discretization adds or removes nodes;
its movement alone does not establish improved physical resistance or accuracy.
Use native voltage or drop reports at the same instances or supply terminals,
with matching loads, sources, corners and physical scope, for that comparison.
Report the original average with its population scope rather than silently
substituting a different metric or redefining an acceptance limit.

A diagnostic control that simplifies pin geometry is not the production design.
Keep its result separate from qualification of the original geometry, and use
native reference controls to investigate a suspected network-model defect in
the tool fork. Retain the original native IR/EM verdicts and required limits;
neither a smaller average nor low IR drop clears a native EM violation.


## Captured rule — An IR budget comes from the declared requirement

The static-report reader's native value and successful execution do not supply
an absent acceptance target. Read its `missing_document_targets` and the original
requirement before crediting compliance; a former plugin default is not a source
limit. Preserve an explicit budget and its comparison semantics. When no target
is declared, retain the observation without creating a new pass band; when a
required measurement is missing, retain that unmeasured obligation. Do not turn
either case into a design PASS merely because the report reader exited zero.

## Captured rule — EM limits carry their temperature

A current-density limit is stated at a temperature. A corner hotter than that
basis is never compared to it silently: use the documents' EM temperature and
activation energy, else the recorded derating convention
(`flow/rtl_conventions.json` `electromigration_temperature_derating`), else
report that corner NOT_MEASURED. Report the basis result beside the derated one.

## Captured rule — a tool refusing its input is NOT_MEASURED

When the analysis tool refuses an input it should accept (for example a
negative instance power from the activity annotation), the quantity it was asked
for was not computed: the row is NOT_MEASURED with the refusal named, never PASS
and never a design FAIL. Fix the tool (fork) or the input producer, then re-run.

## Captured rule

Size the core supply pads from the current and the power-integrity limits, not
as one fixed pair. A bonded supply/return pair carries only what its pad cell
and bond wire are rated for (read it from the PDK or provider datasheet), every
ring segment between neighbouring pairs carries the current of the core sector
it feeds against that segment's own Jmax, width and thickness, IR drop falls as
feed points are added, and simultaneous-switching bounce falls with the number
of parallel bonds. An IC designer therefore needs at least the largest of: the
peak core current of the native power analysis divided by the pad rating; the
current of the busiest ring segment divided by its native EM capacity at the
hottest and derated corner; and the pair count that brings the native static IR
inside its budget. Spread the pairs evenly around the ring, weighted toward the
sides that feed the most current, with every side that feeds logic having one.

When native EM or IR violations sit on the ring tracks and the worst segment ends
at the only feed, add pairs through the design declaration
`core_supply_pad_sides` (one bonded pair per listed side, a side may repeat; the
pairs share the same internal rails and each has its own bond port). Do not widen
metal, relax a limit or hand-edit the pad ring instead. Rebuild the pad ring,
PDN and routing, then remeasure EM and IR at every eligible corner, including the
hottest derated one. A count chosen without those currents is a declaration, not
evidence: only the native rows against their original limits decide. Measured on
a 7 mm SKY130 RISC-V core with one north pair: VPWR 198.14 % and VGND 205.65 % of
Jmax at -40 C and 1.95 V. Four distributed pairs, each with a local bridge cell,
cleared that corner (82.25 % and 72.15 %), yet the 100 C, 1.95 V corner still
failed at its derated limit (VPWR 198.33 %), so the corner that sets the count is
the hottest derated one.
