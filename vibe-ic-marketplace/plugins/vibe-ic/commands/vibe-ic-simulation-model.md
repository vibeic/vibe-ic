---
name: vibe-ic-simulation-model
description: Deliver a separately scoped finite simulation-only HDL model through independent host-agent review and native timed verification.
argument-hint: <model-task-directory> <new-isolated-result-directory> --image <approved-immutable-EDA-image>
---
# /vibe-ic-simulation-model

Read CHARTER.md and agents/ic-expert-agent.md. Act as the live authenticated
requester's normal IC Expert coordinator, not as a file-only intake. This is
a distinct optional delivery; hardware gates, all 109 steps and PDK/PPA
qualification remain unchanged. Do not invoke on hardware-tool rejection.

1. From the actual current user command/session, establish explicit positive
   simulation-model-only delivery intent and preserve the exact original user
   input bytes, not generated requirements, benchmark labels or amended prompts.
   Review the entire original input; explicit or ambiguous hardware obligations,
   including synthesis, FPGA/physical/PPA requests, must be clarified or
   separately qualified. Never lower a hardware task. Save exact source and
   typed source-bound request.json with immutable model/top, finite horizon,
   selected own EDA image and exact source excerpt; keep hash from this session.
   Do not trust supplied local files as proof of user authorization.
2. Use normal source-bound Program First/AI Backup authoring; keep model files
   separate from hardware artifact trees. Freeze candidate bytes.
3. Through this host's real separate-agent delegation tool, assign independent
   reviewer (different from author) to read the exact current entire source,
   scope, candidate, and original requirements; write its own source-derived
   challenge and representative negative, checking actual DUT observations,
   counters and finite horizon. Reviewer must check assertions execute,
   refuse unconditional witness strings/dead waits and unrelated injected
   fatal mutations, and challenge stuck/missing/wrong/late behavior as relevant.
   Preserve actual tool invocation/result identity and exact returned review
   bytes and manifest; reviewer event must be genuinely observed in this
   session, not self-declared JSON/model name. Accept review.json only if it
   matches that actual event; verify all source clauses and agreed finite
   proof scope. Host cannot infer unbounded proof from a finite test.
   If no distinct review tool/event is available, do not issue accepted
   product delivery. Native diagnostic may still be run.
4. Run the native program (only diagnostic output):
   `python3 ${CLAUDE_PLUGIN_ROOT}/programs/simulation_model_delivery.py TASK OUTPUT --image OWN_PINNED_IMAGE`.
   The output is a new simulation-model-delivery directory outside hardware
   artifacts. Record actual native process result and its receipt hash and
   invocation ID from this run; don't accept a previously supplied receipt.
   Read actual native lint, positive/negative compile+run and full logs,
   elaborated DUT, per-obligation guarded witnesses, observed horizon. Any
   native failure, missing proof, unreviewed obligation or stale bytes blocks.
5. Use current-session values from steps 1,3,4, not hashes copied from a
   caller-supplied receipt:
   `python3 ${CLAUDE_PLUGIN_ROOT}/programs/simulation_model_host_integrity.py TASK OUTPUT --image OWN_PINNED_IMAGE --expected-request HOST_REQUEST_SHA --expected-review ACTUAL_REVIEW_RESPONSE_SHA --expected-receipt CURRENT_NATIVE_RECEIPT_SHA --expected-invocation CURRENT_INVOCATION_ID`.
   Integrity checker confirms exact source, model, challenge, receipt and
   native commands/logs/artifacts agree. It reports INTEGRITY_MATCH_ONLY,
   never product PASS. Hashes do not authenticate requester/reviewer.
6. Only the live host that actually observed authorized source and distinct
   reviewer event can issue a separate **Simulation Model Delivery Report**
   (model-only accepted finite behavior, not hardware qualification) after
   native diagnostic and integrity match. Report in actual user session;
   if saving, write MODEL-DELIVERY-REPORT.md separately beside (not inside)
   native simulation-model-delivery directory. Include actual user task/session
   identity, distinct author/reviewer event provenance, immutable request,
   candidate, review/native receipt hashes, finite horizon, obligations and
   negative controls, native tool evidence links, host integrity output; state
   hardware qualification NOT_MEASURED and unbounded behavior NOT_PROVEN.
   This report is a host-authored explanation, not a reusable programmatic
   hardware/benchmark eligibility token. If any element unavailable, report
   DIAGNOSTIC ONLY, not accepted delivery. Revalidate fresh review/current
   native evidence whenever resuming or collecting; no persisted PASS shortcut.

Never reinterpret an existing 109-row hardware result, repackage a model as
silicon-qualified RTL, or expose the output as a hardware phase artifact.
Never insert a simulation-only preamble into a benchmark source or change
official scores. The canonical benchmark command may continue an explicitly admitted model-only
scope through the existing source-owned semantic route, author and independent
review worklists, with a fresh native model proof and original-source
verification. This does not alter standalone diagnostic admission. It does not consume
this host report as a reusable acceptance token.
