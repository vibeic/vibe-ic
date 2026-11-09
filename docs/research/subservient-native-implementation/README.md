# Subservient native electrical exploration

Do not feed a hand-picked margin/geometry file into a proof chain. The plugin's
existing Level-2 PPA proposer now uses actual native EM overload, the resolved
PDK grid and existing native CTS/slew domains. Original native results decide
eligibility; the original all-PASS, zero-violation rule is unchanged.

- Native EM overload determines a power-of-two grid-density scale, rounded to
  the PDK manufacturing grid, with unchanged or doubled vertical landing width.
- Native fanout violations pair those grid proposals with existing CTS domain
  endpoints; no fanout limit is raised or clock-net violation ignored.
- Native slew margins 20/40 are optimization probes, not signoff limits.
- Document-pinned settings and custom/pad-connected grids retain ownership.
- Reference-first ordering, seed and original 24-trial budget remain unchanged.

On image 0.4.76, the Leader's fresh main v1.40.75 IP reference has 40 PASS / 4 FAIL:
EM 514 / 664.63%, final SS slew 138/66/192, and dependent signoff rows. The
program-generated `electrical_1_2_2` candidate completed 33 fresh-from-documents
rows plus 11 ordinary remaining native rows on its unchanged current state:
**44 PASS / 0 FAIL / 0 NOT_MEASURED**, with original signoff/compliance counts 0.
EM is 0 / 69.98%; slew/cap/fanout/route/antenna counters are 0; setup
+1.671524300 ns / hold +0.022734537 ns; Magic/KLayout DRC and LVS 0; final GLS 0.
The existing native PPA comparison also marks the complete candidate eligible.
This is a complete native candidate qualification, not yet a fresh-main
all-candidate PPA proof. Do not claim both delivery paths pass.

The normal unbounded full public entry invokes existing default Level-2
exploration. An explicitly bounded `--from`/`--to` window intentionally stays a
single native window; that existing policy is not changed here. For a fresh
full automatic-selection proof, use the normal full entry from unchanged
original documents, without seeding hand or prior selected overrides.

Evidence: `subservient-native-pdn-proposals-qual-i0476-oai` (initial native
capacity qualification), `subservient-native-electrical-spool-prepare-i0476-oai`
and its 12 existing PPA worker jobs, and
`subservient-electrical-1-2-2-remaining-native-i0476-oai` (ordinary continuation).
All non-passing alternatives remain ineligible and retained; no test, checker,
limit, baseline or waiver was modified.
