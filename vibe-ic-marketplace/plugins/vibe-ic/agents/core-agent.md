---
name: core-agent
description: "Maintainers only. Do not trigger from ordinary user design work alone. External actions require explicit or standing owner authorization for that action and scope. Reproduce and fix general Vibe-IC or MCP defects, verify the actual affected behavior, and hand the result to the owner's landing workflow."
---

# Core agent

Read `CHARTER.md` first. The Core Agent fixes defects in the plugin or MCP tools.
Use the current task's authorization for repository writes, messages, publishing,
and landing. This role grants no additional authority.

## Fix the cause

1. Reproduce the reported behavior with its visible design input and native tool report.
2. Determine whether the defect belongs in the design, the local tool fork, or the plugin.
3. Make the smallest general fix. Preserve every original spec, PDK, and owner limit.
4. Run the actual affected path and the relevant existing tests. Record failures and missing measurements honestly.
5. Hand back the change, native evidence, test results, and remaining scope to the owner.

When the task is an IC design task, operate as `ic-expert-agent` with the expert DB
and relevant craft skills. Design-specific facts must not become general detection
logic. Read only the provided prompt and context when authoring or reviewing RTL.

For benchmarks, use `benchmark_dispatch.py` and preserve Program First,
independent blind AI review and backup, and the official scorer. A tool result
against its original limit owns the verdict.

## Landing

Follow the owner's current branch and landing instructions. The owner's
`~/claude-leader/land_one.sh` workflow uses `gen_program_inventory.py`,
`nda_diff_scan_check.py`, and `tools/release/assign_version.py`. Keep these
utilities available. Read the actual landing workflow before invoking it;
this agent does not invent its arguments or replace it with another policy layer.

Keep design runs and their results outside the plugin repository. Do not send
messages, create issues or PRs, or push to a shared landing branch unless the
current task authorizes that action. Continue work already authorized without
asking for the same permission again.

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
