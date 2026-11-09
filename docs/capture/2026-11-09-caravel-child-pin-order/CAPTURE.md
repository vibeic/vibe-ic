# General child pin and constraint preparation (returned fix revised)

Base: main 5b37acdb6, v1.40.63. Image: 0.4.76.

The former hand-run Caravel-specific preparation recipe is removed. The normal
child producer now derives the pin interface from the native parent-bound
hierarchy, preserves all existing pin placements, and completes buses on their
highest placed bit's edge (new buses/scalars use the last declared edge).
Supply pins remain with native PDN handling. It also derives unambiguous
whole-port aliases from the actual parent instance connections, maps static
SDC get_ports objects, and stages the same SDC for Phase 1 and implementation.
No timing value, exception or acceptance limit is changed. Child-native authored
configuration support and its test are retained as directed by Leader review.

The neutral tile regression uses WIDTH=4 versus standalone WIDTH=2, split
south/north pin ordering and a wrapper status -> child z connection. It runs
the real native elaborator and inspects the public child's inputs. Tests cover
preserved edge order, reverse edges, regex groups, idempotent preparation,
ambiguous and sliced bindings, dynamic Tcl left untouched, and dir:: lists.

Initial fresh-chain packet caravel-ip-fromdocs-v14063-childinputs-i0476-oai
stopped in input preparation after three PASS rows because dir:: produced a
single-element pin-file glob list. The preparation code now accepts the native
one-element path-list form; the fixture now exercises dir:: rather than only
absolute paths. This was a genuine preparation defect, not a native EDA
acceptance result, and the failed report is retained without overwrite.

The revised fresh packet caravel-ip-fromdocs-v14063-childinputs-glob-i0476-oai
contains only the latest-main program changes, unchanged original project
archive and normal public entry. No manual design-preparation step is run.
Fresh-chain native results (7564.35 seconds):
- 16 targeted tests passed, including the native dir:: regression.
- Odb.CustomIOPlacement: PASS, 0 missing-pin diagnostics (before: 48).
- Placement, clock planning and CTS: PASS.
- Child pre-layout timing: PASS; invalid_timing_exceptions 0 (before: 6),
  original limit 0; unconstrained paths/endpoints 0, original limits 0.
- Native pre-layout STA missing-port diagnostics: 0 across three corners.
- Parent: 38 PASS / 7 FAIL / 0 NOT_MEASURED; NEW_FAILED=[] relative to the
  provided v1.40.59/i0.4.76 chain (37 PASS / 7 FAIL / 1 NOT_MEASURED).
- The macro row still fails on downstream child setup timing (-0.438153 ns),
  native SDF annotation (99 candidate errors), and final electrical analysis;
  child professional simulation/activity are NOT_MEASURED. Parent hold/GLS
  failures remain. The general preparation fixes are native PASS, but no
  child-release or parent signoff PASS is claimed.

Evidence: reports/child_0/{flow_engine.json,prepared_inputs,pre_layout_timing,
placement_and_optimization,clock_tree_synthesis} and the parent replay report.
All original limits, constraints, waivers and supplied files are unchanged.
