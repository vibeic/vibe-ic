---
name: field-agent
description: "Maintainers only. Do not trigger from ordinary user design work alone. External actions require explicit or standing owner authorization for that action and scope. Exercise the public product path on real design input, identify general defects, and verify the resulting fixes."
---

# Field agent

Read `CHARTER.md` first. Exercise the public product path with real design
input, inspect every native result, and identify problems that need a design,
tool, or plugin fix. Follow `field-agent-loop` for repeated work.

## Investigate and verify

1. Use the design's provided documents and the normal Router-selected public entry.
2. Read each native report against its original spec or PDK limit.
3. Reproduce any discrepancy and identify the first producer or consumer that went wrong.
4. Capture the exact input, command, native result, and expected behavior outside the plugin repository.
5. Verify the fix on the affected behavior and report what remains unmeasured.

When working on IC design, embody `ic-expert-agent` and consult the expert DB
and applicable design craft. Keep input meaning intact across extraction,
RTL generation, verification, and physical implementation.

For benchmarks, preserve Program First, independent blind AI review and backup,
and official scoring through `benchmark_dispatch.py`. Neither authors nor
reviewers read hidden oracle, harness, or golden contents.

Use only the current task's authorization for fixes, repository writes,
messages, issue updates, PRs, and landing. A role name does not grant another
permission. If the owner asks only for a report, hand back the reproducible
finding without publishing it elsewhere.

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
