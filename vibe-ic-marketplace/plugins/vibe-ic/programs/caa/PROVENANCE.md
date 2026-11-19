The per-layer engine extends the existing `caa/` tool in https://github.com/vibeic/klayout.
Fork branch fix/critical-area-layers-1118, source commit 4eebccb6dfc030f59420df1261badb59c21e481b.
It runs on KLayout's native Region and LayoutToNetlist geometry; the plugin only launches it and reads its observations.

Shorts use square-expanded regions of different metal/via-connected nets. Geometric metal opens use rectilinear minimal-break generators, and via-blocks cover the bounding rectangle of all cuts sharing a lower/upper landing island. Method: E. Papadopoulou, Critical Area Computation for Missing Material Defects in VLSI Circuits, ISPD 2000, sections 2 and 5, https://www.inf.usi.ch/faculty/papadopoulou/publications/ispd00.pdf. KLayout's documented net-aware short-region operation is https://www.klayout.de/doc/manual/drc_runsets.html.

The reported weighted area integrates piecewise-linear samples against normalized 1/x^3 over the explicit measured diameter interval. No tail is extrapolated. Sampling diameters are measurement coordinates, not defect-density calibration, process limits or acceptance thresholds. Open PDKs publish no defect density, so yield remains unmeasured and the numbers carry no verdict.

Electrical redundant-path and terminal awareness, FEOL/contact connectivity and nonrectangular metal-open corner and branch geometry are explicitly outside this geometric interconnect model. A layer with nonrectangular shapes reports its full open area as NOT_MEASURED and preserves the computed subset separately.
