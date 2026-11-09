# Subservient native slew implementation choice

Merge `slew.json` into the produced project's `plugin_output/declaration.json`
before physical implementation. It selects native OpenROAD `repair_design
-slew_margin 40`: a tighter optimization target, not a relaxed acceptance bound.
The original max-transition limit remains 0.75 ns in every corner.

The configuration bridge previously filtered out this already-supported native
actuator variable. This branch makes the authored choice available to the
native step without changing defaults for other designs.

Native v1.40.69 IP qualification on image 0.4.76:
- SS-corner final slew violations 138/66/192 -> 0/0/0.
- Final electrical row FAIL -> PASS; setup +1.467326746 ns, hold +0.014141966 ns.
- EM remains FAIL: 514 violations; utilization 664.63% -> 678.78% (more native
  cell power); original 0-violation/100% limits are unchanged.
- Final GLS remains FAIL: 5 -> 15 functional failures relative to the landed
  boundary-corrected baseline; annotation errors remain 0. This is a disclosed
  regression within an already-failing row, not claimed as full-chain closure.
- Native config/PPA tests: baseline 124 PASS / 1 SKIP; changed 125 PASS / 1 SKIP.

Evidence: `subservient-ip-native-slew-repair-i0476-oai`,
`subservient-native-slew-margin-unit-i0476-oai`.
