# Native PPA exploration

`programs/flow_explore.py` runs the public entry on isolated project copies and
adopts the selected native overrides. Native artifacts remain in the selected
copy. `results.json` records the level, its source, every proposal/result, native
metrics, objective components, elapsed time and selected project.

```sh
python3 programs/flow_explore.py /path/project --output /path/exploration \
  --ppa-level 1 --cpus 8 --jobs 2 -- --route ip
```

CLI `--ppa-level` overrides document `PPA_LEVEL`; the explorer defaults to 2.
The full public physical entry also uses this policy. Each candidate calls that
same entry with Level 0, so one trial executes one native flow. The adopted
trial's generated outputs are published to the original project's canonical
directories; the full population remains under `reports/ppa/`. The native flow
report records the selected level, native trial wall time and separate total
public wall time. `--ppa` requests Level 3, the native-tool search path.
Level 0 executes the reference once. Level 1 proposes seven high-value native
configurations, including the reference: minimum-drive exclusion, power recovery,
resizer maximum utilization, and candidate cell area/leakage sizing limits.
When native synthesis ran, the population also considers AREA 2 within that budget.
Document-pinned settings are removed from the proposal space. Identical remaining
overrides are deduplicated, so a constrained design can have fewer candidates.

Level 2 samples up to24 effective native combinations using private seed42,
porting the old baseline-first Cartesian proposal policy with bounded index
sampling. It adds total-site global/detailed padding, native density targets,
timing/routability-driven placement, global/per-layer route adjustment and active
PL/GRT resizer settings. CTS cluster size/diameter are sampled when the reference
native log shows preclustering actually ran; a clustering announcement alone
does not establish this. The report names skipped/inactive axes. Padding aliases
and global/per-layer route aliases are deduplicated by their native effect.
Document density aliases pin the canonical density target. Native ORFS's density
addon is used by Stage A; LibreLane consumes its native density-target setting.
Level 2 also tries a compact mapping with AREA 2 and the minimum-drive cells
when those settings are free to move. On an automatic floorplan it tries five
additional utilization points up to 60% and within any applicable document
range. Scalar utilization pins and fixed geometry keep their original settings.
The compact mapping is tried with native PDN and CTS proposals where the
reference supplies that evidence, using ordinary slew repair and the measured
repair family's headroom probe. Compact trials also try native power recovery
and automatic CTS characterization when those controls are active and unpinned.
The ordinary all-PASS selection and 24-trial budget apply to these combinations.

How the `native_NNN` trials are drawn: every free axis present for this
reference (after document pins and options without a native effect are
removed) has its own stream. Draw `i` (1 to 96) takes, on each axis, the
option at `random.Random("42:<axis>:<i>").randrange(<number of options>)`,
where option 0 leaves the axis at the reference. A draw that moves no axis is
skipped; the others are named `native_<i>` by their draw number, so the
numbers can have gaps. They fill the slots the fixed proposals leave in the
24-trial budget, after duplicates by native effect are dropped. Adding an
axis leaves every other coordinate of every draw unchanged; changing the
number of options on an axis changes only that axis. A run in a project that
holds its earlier adopted overrides (`work/flow/native_overrides.json`)
starts from them: its reference is the earlier adopted setting. A
from-documents run takes only the design documents.

The supply-grid capacity proposals come from a measured electromigration
overload. The reference supplies them for the planned population. A trial's
own measurement supplies one more: when a returned trial is not all-PASS, its
own worst supply-grid current-density utilization is above 100 %, and its PPA
without the failed rows would beat the best passing trial, one follow-up trial
`<name>_grid` reruns its settings with the first capacity proposal computed
from that measurement (strap pitch divided by the power of two that covers the
overload). It is an ordinary trial under the same native checks and limits;
the first trial stays in the report and `grid_followup_of` names it. A
document-pinned grid setting suppresses the follow-up. These trials are in
addition to the planned population.

Execution stays local within the CPU budget by default. The optional
`--spool OUTPUT RESULTS` publishes self-contained jobs through the caller's
job-folder spool. Each folder contains `job.json` and `run.sh`; the worker writes
its native `exit-code.txt` after collecting the native project under `reports/`.
The adapter reads native reports and preserves failed results. Child jobs
declare CPU, average CPU, memory and disk resources for the caller's scheduler.
After the reference returns, trial average CPU requests use its measured
CPU seconds / wall seconds, bounded by one and the per-job CPU budget.
It collects each project and launch diagnostics before removing its consumed
outbox/results payloads. Missing or incomplete returns become NOT_MEASURED
after `VIBEIC_PPA_SPOOL_TIMEOUT_SECONDS` (default604800 seconds, seven days),
with the reason retained; no automatic retry is submitted. This bounds queue
waiting and does not change native limits or the trial budget.
Container scratch comes from the job environment, with `VIBEIC_TMP` set to the
mounted scratch root. The adapter contains no host inventory or dispatcher.
Level 3 first runs the existing Level 2 exploration, then the unchanged native
search tools. LibreLane SynthesisExploration highlights minimum synthesis area;
the route's native flow runs with that strategy (the same selection rule as
native Optimizing): Classic for IP, Chip for IC. ORFS uses its block flow for
IP and its footprint/global-connection/PDN chip hooks for IC. The chip hooks
consume the PDK views and native Chip pad/PDN scripts; pad placement is not
reimplemented. Both IC arms retain the adopted design's pad wrapper, ordered
pad lists, die/core and SDC, without inheriting its free Level 2 tuning knobs.
IP arms retain an explicit SDC; otherwise both use the Level 2 reference's
native floorplan `write_sdc` output. It resolves LibreLane's fallback Tcl before
CTS adds implementation-specific clock pins, retaining the reference's clock,
I/O delays, loads and uncertainty without generating new constraints.
GF180 ORFS uses the declared PDK's standard-cell timing views for optimization
and signoff. Its native stage hooks refresh the shared SDC after cell insertion
and before final reporting, retaining constraints on newly inserted pins.
Fixed chip geometry removes utilization/aspect search axes and uses ORFS's
explicit die/core initialization alone.
ORFS AutoTuner runs `tune --algorithm hyperopt --stop_stage finish`, seed42,
with the platform's shipped `autotuner.json`. The default budget is150 samples;
`--native-samples N` changes that native budget. Runs below the default budget,
or whose native controller did not complete, remain probes and cannot supply
the tool's best baseline. Every result is retained. A full run uses AutoTuner's
saved best-trial selection; another candidate is not substituted if that result
fails fresh signoff. No plugin sampler proposes
Level 3 trials. Document-fixed axes are removed from the shipped space. A clock
and SDC pin does not also fix utilization, aspect ratio or density addon.
Only a declaration whose scope matches the run's PDK fixes an axis. A declared
utilization range bounds the shipped utilization distribution (both endpoints
included) instead of removing it; a single declared value fixes it.

`flow_ppa_handoff.prepare_import` uses the surviving State-copy kernel to copy
native final views. Imported metrics and single-corner SPEF are not signoff
inputs. The ordinary engine runs fresh declared-corner RCX, antenna, Magic and
KLayout DRC, LVS and STA with its original table checks and document bounds.
Foreign layouts use the declared SCL's native supply connections when writing
the powered netlist from DEF. Missing cell-library text annotations are copied
with KLayout; source polygons are preserved. This reconciles vendor two-supply
views with the declared library's explicit well/substrate pins. Magic extracts
the supplied GDS geometry rather than falling back to DEF/LEF abstractions.
Every finished AutoTuner layout is measured. Native padding rejections and
other failed samples remain visible. The existing native PPA objective ranks
the clean imports for `baseline`, which records the backend, settings, native
metrics and exact measured rows. `selected` and `selected_project` identify the
Level 2 adoption. The public project publishes that design and its own rows
determine the exit code.

`comparison_to_baseline` compares adopted area, power and setup with the
baseline on the same timing views. Overall is better when the adopted design
is all-PASS, the native baseline is clean, area and power are both strictly
better, and worst setup slack is at least equal. Equal area or power counts
as not better. Hold slack is displayed for both designs with met / not met
against zero and is excluded from scoring. Native limits and checks retain
their existing authority. Level 4 uses this baseline as its improvement target.
`--spool OUTPUT RESULTS` first fans out Level 2 trials through that same spool,
then publishes one self-contained job for only the native Level 3 searches.
The native job reuses the measured reference and does not repeat Level 2.
Native Ray resources and OpenROAD threads share its CPU budget.

AutoTuner uses the image's `autotuner-python` launcher when supplied, keeping
its search dependencies in their shipped Python environment. Dependencies
must already be in the EDA runtime. A failed native
import is NOT_MEASURED with its log and reason; LibreLane still runs. Product
execution never installs packages or repairs the image's ELF loader. The image
must provide Ray built for its own runtime. Level 4 remains unimplemented; this
handoff does not execute a Level 4 trial.

Reference execution precedes the other proposals. Local runs share the
8-thread total budget between at most two children, each with a thread count.
Processes inherit the caller's allowed CPUs; the kernel and container limits
place their work. The plugin never selects core numbers. With a spool, the
same CPU count is declared per job and concurrency belongs to the external
dispatcher. Every proposal invokes the ordinary public entry with the same
forwarded route/window arguments. Reports include each child's kernel CPU time
and wall time; spool waiting/packaging is visible in total exploration wall time.
The spool reference retains a conservative 60 GB disk and 4 GiB per CPU memory
request. Subsequent Level 2 trial jobs request twice the reference's returned
job-plus-owned-scratch size (including its collection archive), plus 2 GB,
rounded up to GB. This is a size at completion with a margin for transient
scratch and candidate growth, not a measured disk peak. When the container's
native cgroup memory peak is available, trials request 1.5 times that peak plus
1 GiB, rounded up with a 4 GiB floor; otherwise memory stays conservative.
The same memory request controls the container limit; the disk request is a
scheduler reservation and limits nothing. A candidate can need more memory
than its reference did. The worker reads the kernel's `oom_kill` count for its
container: a trial in which a process was killed at the limit returns
NOT_MEASURED (its rows are kept apart as `killed_rows`), never a failed row.
The driver reruns such a trial, or one whose container ended by SIGKILL without
a report, once with the reference's conservative request and records the first
attempt on the row. Missing disk measurements retain 60 GB. The grouped Level 3 search retains its conservative request;
one Level 2 reference does not size a full native search population.

Only an all-PASS result with comparable native PPA can win. The objective retains
raw area, power and slack, and computes percentage improvement against the
reference. Performance uses ORFS's clipped effective period
`clock_period - min(setup_ws, 0)`. Our area term uses native instance area,
including physical fill when present; it does not use ORFS's utilization
complement. Final native violations and failed rows add penalties. Intermediate
router DRC iterations are not final penalties. Native failure remains ineligible.

Document `PPA_PERFORMANCE_WEIGHT`, `PPA_POWER_WEIGHT` and `PPA_AREA_WEIGHT`, or
L19 `fields.ppa_weights`, supply weights. Missing preferences inherit ORFS
PPAImprov's performance:power:area ratio10000:100:100, reported per axis as
"inherited, not chosen". The score is explicitly adapted to actual native area;
it is not described as an unchanged ORFS score. Missing numbers or comparison
basis produce NOT_MEASURED, never a measured zero. Losses remain in the report.

The new post-route controls are optional:

| Setting | Native operation |
|---|---|
| `VIBEIC_PRR_RECOVER_POWER_PCT` | Separate `repair_timing -recover_power` before ordinary setup and hold repair |
| `VIBEIC_PRR_MAX_UTIL_PCT` | `-max_utilization` on each recovery/setup/hold call |
| `VIBEIC_PRR_LIMIT_SIZING_AREA` | `set_opt_config -limit_sizing_area` candidate/current cell-area ratio |
| `VIBEIC_PRR_LIMIT_SIZING_LEAKAGE` | `set_opt_config -limit_sizing_leakage` candidate/current cell-leakage ratio |

Unset controls preserve native behavior. Native recovery percentage0 still
attempts at least one eligible endpoint; omission is the disabled state. Native
sizing ratios default to4.0 and can also be inherited from the input ODB. They
filter candidate cells, not document area or power limits. PL setup/hold maximum
utilization variables use LibreLane's existing post-CTS consumer. Forwarded but
inert hold-TNS and setup-buffer-percent options are not counted as search axes.

Recovery retains setup/hold, legalization, native routing and final
verification sequence. An emitted command or successful native return is not
evidence of a measured improvement; the complete public result decides adoption.
