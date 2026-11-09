# Native routed-repair headroom

Capture level: program. Base main v1.40.79, 72e89574c.

The routed sizing step is followed by legalization and rerouting. A native
sizing result of +0.431 ns was therefore not closure: extracted final setup
was -0.630003 ns. The existing design clock/derating budget is now reused for
unspecified optimization headroom. Explicit project/document targets still win.
No original limit, signoff scene, delay, derate, waiver or clock was modified.

Native before: caravel-child-timing-native-v14077-i0476-oai.
Native after: caravel-routed-headroom-native-v14079-i0476-oai.
Both are image 0.4.76, normal child staging, same L8 binding, through candidate SI.
- Setup slack: -0.630002734 -> +0.643368044 ns, original limit >= 0.
- Hold slack: -0.067879038 -> +0.157165840 ns, original limit >= 0.
- Candidate SI: FAIL -> PASS.
- Original 25 ns clock and 5% derating are retained; routed targets change
  from default 0/0 to 1.25/0.2 ns, using existing native configuration.
- Targeted flow-config/child-view tests: 129 passed; NEW_FAILED=[].
- Slew/cap/fanout violations remain 579/13/7 and are not waived.

The separate CTS corner-selection prototype was rejected after native
measurement (-0.621924/-0.045779 ns); its source is not part of this branch.
No per-design preparation script or acceptance wrapper is introduced.
