# Native evidence and milestone reporting

`flow_engine.json` retains its native row statuses and compatibility counts.
`evidence_summary` is the publishing headline. Its four counts distinguish
measured comparisons with retained original limits, native observations without
such comparisons, report reuse, and unavailable measurements. Native failures
remain visible separately. A failed alias appears both in the reuse count and
the native-failure list. A direct measured failure is listed separately from the
four groups. Aggregates reuse earlier results and are not additional tool runs.
Selected rows which have no result yet count as not measured.

Each evidence row retains the native status and compared values, identifies
report reuse, and lists unmeasured diagnostic subchecks. Historical literals
which no longer exist in the supplied step table are listed separately, not
promoted back to original acceptance limits. A document-resolved target keeps
its captured bound. Replaying this reporting code does not run a tool, change a
native result, or claim current-version qualification for an old run.

`milestone` is the earliest cumulative **measurement** milestone for an applicable
row. `milestone_reference` gives the published practice motivating the mapping.
The tags do not change applicability, execution order, limits, native verdicts,
route windows, or exit codes. The prototype label means a pre-silicon functional
prototype. Shuttle means fabrication submission. Volume includes additional
manufacturing-test and yield evidence. These are engineering mappings,
not assertions that every provider imposes each row universally. Actual delivery
requirements remain those of the design, PDK and chosen provider.

The sources serve different purposes. [OpenTitan's development checklists](https://opentitan.org/book/doc/project_governance/checklist/index.html)
motivate pre-silicon functional verification. [Synopsys's integration guidance](https://www.synopsys.com/articles/guidelines-for-integration.html)
motivates interface and physical integration evidence. [GF180's tapeout checklist](https://gf180mcu-pdk.readthedocs.io/en/latest/physical_verification/design_manual/drm_06.html)
and [the MPW provider precheck](https://github.com/wafer-space/gf180mcu-precheck)
motivate submission checks. [GF180's reliability guidance](https://gf180mcu-pdk.readthedocs.io/en/latest/physical_verification/design_manual/drm_14.html)
and [analog layout guidance](https://gf180mcu-pdk.readthedocs.io/en/latest/physical_verification/design_manual/drm_05_4.html)
motivate applicable physical evidence; their advice is not converted into new
acceptance limits. [GF180's DFM guidance](https://gf180mcu-pdk.readthedocs.io/en/latest/physical_verification/design_manual/drm_05.html)
distinguishes functional demonstration from yield improvement.
[EUROPRACTICE's production phases](https://europractice-ic.com/services/fabrication/volume-production/)
place test insertion in design, test development alongside fabrication, and
characterization and qualification before volume production. The volume tags
for ATPG, final pattern replay and package/test readiness follow that distinction.
Declared ECO preparation stays before shuttle because its physical cells must
already exist when fabricated. Design release stays before shuttle because
submission requires the actual deliverable handoff, not merely its generation. Final aggregates carry the volume tag because
they summarize the complete selected population, including volume rows.

`milestone_readiness` reports the applicable rows at or before each milestone,
including rows outside a requested execution window. Unavailable feature scope
is disclosed instead of assuming rows inapplicable. `measurement_status` means
only that the applicable rows have measurements. Native failures are listed
independently, so COMPLETE can coexist with FAIL. Missing optional diagnostic
observations are listed but cannot create an acceptance gate. Row completeness
alone establishes neither provider acceptance nor volume qualification. Device
characterization, production qualification and provider approval are outside
this pre-silicon row-completeness report.

Publish JSON, Markdown or HTML from a captured report with the plugin program:

```sh
python3 programs/flow_engine_evidence.py flow_engine.json --format markdown
```

Use `--table` to select the table whose reporting metadata and retained literal
checks are the basis of the view. The command writes only to stdout. The HTML
view escapes all report text. Publishers should consume this summary rather
than replacing its categories with the compatibility PASS count.

## Known-fail diagnostics

Run the complete Router selection at PPA level 0 with
`vibe_ic_one_shot_runner.py PROJECT --ppa-level 0 --with-known-fails FILE`.
The engine prints the new run directory in the `.flow-diagnostics/` directory beside the project.
Read its `reports/flow_engine.json` for the diagnostic result. The original
project remains available for formal execution. Start subsequent runs from
the original project. The JSON file maps each registered row name to a
ticket and reason code, for example
`{"rtl_authoring":{"ticket":"#42","reason_code":"AUTHOR_FAILED"}}`.
Duplicate keys are rejected. Only a measured FAIL with all required metrics
can activate a registration.
The engine retains the failure and continues through the later measurement
steps. `known_fail_attempts` retains the first registered FAIL and any later
observations of that row in execution order. Missing artifacts follow the
usual native input handling.

The run and each published row carry `evidence_class: diagnostic`. Each row
also carries `upstream_known_fails` with the earlier failed steps, tickets and
reason codes. Read `native_result.status` and the unchanged metrics to diagnose
the design. A diagnostic native PASS has `status: NOT_MEASURED` for formal
acceptance. The report, milestone readiness and public exit code exclude it
from signoff. The run does not export a release package.
