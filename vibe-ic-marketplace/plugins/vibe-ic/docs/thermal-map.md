# Activity power and steady-state thermal map

Step 77 retains native OpenSTA `report_power -instances` JSON for the leaf
instances under its existing VCD activity and analysis corner. Step 94 joins
those names to placed OpenDB instances and bins each leaf's entire power at its
bounding-box centroid into 4 × 4 equal die regions. `thermal/power-map.json`
records the native total, leaf sum, region bounds in metres, source report and power corner.
The aggregate and leaf rounding intervals must overlap at OpenSTA PowerResult
binary32 precision; no watt or percentage acceptance tolerance is introduced.
Unreconciled leaf power is unmeasured, and native leaf values are never rescaled.
Step 77 also writes `leaf-instances.txt` directly from the same native OpenSTA
leaf-instance collection. Each of those names must appear exactly once in the
power report: duplicates, missing names and unexpected names are unmeasured,
including zero-power leaves. No total-power agreement can replace this join.
This is a spatial observation at that activity/corner, not a worst-case power
claim or a device-level temperature model.

A bare die supplies no thermal boundary. Without complete declarations,
`thermal/temperature.json` explicitly remains `NOT_MEASURED`; no package,
ambient, silicon material or temperature rise is inferred from the low power.
The existing electrical checks and metrics retain their original limits.

To request the supported native Elmer model, declare
`input/thermal/package.json` with these fields:

| Field | Meaning |
|---|---|
| `ambient_temperature_c` | Declared ambient temperature, °C |
| `die_thickness_m` | Declared die thickness, m |
| `die_thermal_conductivity_w_per_m_k` | Declared homogeneous die conductivity, W/(m·K) |
| `package_top_to_ambient_resistance_k_per_w` | Declared resistance from the die's top surface to ambient, K/W |
| `boundary_condition` | `uniform_top_convection_other_faces_adiabatic` |

The package provider/design documents must support these data and the explicit
boundary assumption. A scalar junction-to-ambient θJA is insufficient: it
already includes the die path and cannot be reused as the top-surface boundary
resistance. Other package geometries/boundaries remain unmeasured by this model.

ElmerGrid extrudes the region tiles through the declared thickness. Native
Elmer HeatSolver solves steady state with each region's volumetric heat source,
the declared conductivity and a uniform top convection coefficient
`1 / (package_top_to_ambient_resistance_k_per_w × die_area_m2)`; the other faces
are adiabatic as explicitly declared. Native SaveScalars supplies min/max
Kelvin, converted to °C. Native mesh, SIF, VTU and solver logs accompany the
measurement. The region map is a coarse spatial approximation; it does not
resolve local transistor/interconnect hot spots or a heterogeneous package.

When a thermal model is declared, only the original declared operating junction
temperature range is a physical limit that can FAIL: its lower bound uses
the native coldest point and its upper bound uses the native hottest point. The hottest actually timed
Liberty temperature and reported EM per-cut column are analysis-coverage facts.
A die hotter than those columns has NOT_MEASURED temperature coverage, with the
missing analysis named; it is never a thermal FAIL from a characterization point.
If no actual EM report is present, the observation explicitly identifies the
configured native PDK per-cut column instead. This does not establish whole-chip
EM closure, choose a new corner, derate any rule, or alter the netlist/layout.
