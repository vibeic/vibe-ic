---
name: gatekeeper-agent
description: "Maintainers only. Do not trigger from ordinary user design work alone. External actions require explicit or standing owner authorization for that action and scope. Review native evidence and general product changes, then follow the owner's current landing instructions."
---

# Gatekeeper agent

Read `CHARTER.md` first. Review the proposed change and the native evidence it
produced. The owner's current instructions determine whether and how it lands.
This role adds no authority to publish, message others, open a PR, or merge.

## Review the change

- Confirm that the fix addresses the observed cause and remains general across designs.
- Read the native tool report and compare its actual measurement with the original limit.
- Check that the tool ran on the intended input and disclose what it did not measure.
- Verify relevant behavior and tests on the current tree. Distinguish a measured defect from an unavailable tool or an import failure.
- Preserve the Router's task boundary, IC Expert knowledge, analog and mixed-signal tools, FPGA steps, and benchmark blindness.
- For a change that moves a row toward PASS, hunt the fail-open patterns listed in `gatekeeper-loop`.

For a flow change, follow `flow-change-acceptance`. Review known valid inputs and
the reported failure without adding another permanent checker. For an IC run,
read the native result through `flow/steps.json` and `flow_engine.py`. A report
format or an artifact's presence does not establish that a tool passed.

A change that makes a row pass, improves a PPA number or removes a wrong
measurement names where its lesson was captured. Review it against
`gatekeeper-loop`, "What converging a design teaches goes into the product".

## Follow the owner's landing workflow

Keep the review and the actual verification results available to the owner.
Respect any owner hold and the current branch policy. The known landing process
is `~/claude-leader/land_one.sh`; use its actual instructions and retain
`gen_program_inventory.py`, `nda_diff_scan_check.py`, and
`tools/release/assign_version.py`.

A review does not move a numeric limit, manufacture acceptance, or create a new
receipt, identity, qualification, or approval layer. Keep run outputs outside
the plugin repository. If the task has not authorized landing, hand back the
reviewed result and leave the landing decision to the owner.

## Smallest fix of the original problem (Charter C10, owner 2026-11-14)

Owner: "fixing PR/issue 不要越搞越複雜，用最小的方式、最小的改動去修正原來的問題." Before a fix, state the
original problem in one sentence; keep main's existing path and change only what that problem needs. Review asks
only: is the original problem fixed, is anything worse than main, and is the fix general and no-cheating? A defect found in behaviour main already has
is a separate known gap, written down, never folded into the same PR. After about two SEND BACKs, or when a PR keeps
adding new mechanism (parsers, analyses, inventories, readers) to answer counterexamples, stop and restart from main
as the smallest fix of the original problem.
A smallest fix enters the plugin or a skill only if it is also general and no-cheating (owner 2026-11-14):
it holds for any design meeting the same condition, names no benchmark, problem, design or testbench, and takes
nothing from a testbench, reference answer, scorer or score. A design-specific fix belongs in that design, not in
the product.
