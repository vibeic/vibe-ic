# Vibe-IC Design Charter

Status: fixed by the owner on 2026-11-03. Only the owner changes this file.
It binds every program, skill, agent, review and landing in this plugin, and it
wins over any older rule, ruling or doc that conflicts with it.

## Principle

Stand on the shoulders of giants. LibreLane, OpenROAD, Yosys, KLayout, Magic,
Netgen, OpenSTA, ngspice and the other EDA tools do the engineering. Vibe-IC
gets a chip through them with the least effort and the shortest path.

## Architecture: three layers

| Layer | What it is | Who owns the verdict |
|---|---|---|
| 1. Tools | The EDA tools and their native reports | The tool |
| 2. Flow | Flow109: each step is a tool command, its native report and the original limit. LibreLane State carries data between steps. | The tool's result against the limit |
| 3. Proprietary | Only what no tool does (below) | Measured by layer 1 like everything else |

Proprietary means: natural-language requirements to L-documents, IC-expert
knowledge, analog topology and sizing, analog layout generation where no open
tool covers it, PPA improvement on top of tool results, running the flow, and AI review of every
tool result (C9). Everything else is the tools' job.

## Rules

**C1. Tool first.** Use, in this order: a LibreLane step; another tool's native
command; a fix in our fork of the tool; our own code. Our own code must name why
no tool does the job. Where LibreLane or OpenROAD defines a method, that is the
method. A stricter method needs the owner's approval.

**C2. A verdict is the tool's result against the original limit.**
- PASS: the tool ran and its native report meets the limit.
- FAIL: its native report violates the limit.
- NOT_MEASURED: the tool did not run, or left no report.
AI review (C9) can hold a PASS open. A FAIL becomes a PASS only when a C9 fix is in
and the tool, rerun, meets the limit. If the wrapper disagrees with a native result,
the wrapper is the bug.

**C3. Glue stays thin.** Glue around a tool runs it, reads its report and compares
the numbers. It does not rebuild what the tool knows.

**C4. No self-imposed gates.** Do not add receipts, identity or adoption records,
hash chains, provenance checks, cross-image validators, schema layers, shadow
checkers or review lanes. A new check is allowed only if it catches a real chip
defect that the tools do not check, and it must show that defect.

**C5. Subtract first.** When a wrapper blocks a tool result, delete or shrink the
wrapper. Do not add code to satisfy it. Do not change a tool result to satisfy it.

**C6. Honest numbers, unchanged limits.** Limits come from the spec, the PDK or the
owner. Never move a limit to pass. Never fabricate data. NOT_APPLICABLE needs a
contract citation. When a shortcut leaves something out, say what it leaves out.

**C7. Cost is a requirement.** Prefer the fastest method the tools accept. Do not
rerun work whose inputs did not change. A step that takes hours must change a
signoff outcome, or it does not run.

**C8. Agents do not grow the framework.** No agent, skill, ruling or brief may widen
this architecture or edit this charter. If a task seems to need that, stop and ask
the owner. Reviewers and the gatekeeper refuse a change that breaks a rule here,
and cite the rule.

**C9. AI is the backup: it runs the flow end to end, watches it, and reviews every
result.** A tool's result is the first answer, not the last. When a tool finishes, the
AI reads the native report and asks: did it run on the right design and the right
limit, do the numbers make physical sense, and what did it leave out? The review is
about this run's output, not the tool's ability. A tool is qualified once, before it
enters the flow. After that every case trusts it: IC path, IP path and benchmark. Do
not plant errors or run positive controls to test a tool during a case.

When the review finds a problem, the fix goes to one of three places:
- **The design.** The tool is right and the IC or IP is wrong. Change this IC's or
  IP's RTL, netlist, circuit or layout.
- **The tool.** The tool missed a real problem, or it failed something the AI judges
  correct. Open an issue or PR and fix the tool in our local fork.
- **The plugin.** The flow, its control or our own code is wrong or weak. Capture the
  enhancement and fix the plugin.

The step stays open until the fix lands and the tool's result meets the limit, or the
reviewer writes down why the problem does not affect the chip. Review never moves a
limit. It is a reading and a fix, not a new gate, receipt or lane (C4). These fixes
are the extra value Vibe-IC adds on top of the tools.

**C10. Fix the original problem with the smallest change.** Added by the owner on
2026-11-14: "fixing PR/issue 不要越搞越複雜，用最小的方式、最小的改動去修正原來的問題." State the
original problem in one sentence before writing a fix, and keep main's existing path;
change only what that problem needs. A review asks three questions only: is the original
problem fixed, is anything worse than main, and is the fix general and no-cheating? A defect a reviewer finds in behaviour
that main already has is a separate known gap, written down, not folded into the same
PR. When a PR or issue has been sent back about twice, or keeps growing new mechanism
(parsers, analyses, inventories, readers) to answer counterexamples, stop and restart
it from main as the smallest fix of the original problem. This binds authors,
reviewers, the repo gatekeeper and the fork gatekeeper alike. A smallest fix still enters the plugin or a skill only when it is general and
no-cheating (owner, same day: "最小修正 also 必須要是 General no-cheating 才可以進入 plugin or skills"):
it must hold for any design that meets the same condition, name no benchmark, problem,
design or testbench, and take nothing from a testbench, reference answer, scorer or score.

## Before any change

1. Does a tool already do this? Then use the tool.
2. Does the chip need this, or only our wrapper? If only the wrapper, do not build it.
3. Can it be done by deleting something? Then delete.
4. Is this the smallest path to a native result against the original limit?

## Existing code

Older layers that break these rules are debt. No rewrite is needed. Remove a layer
when it blocks a tool result or when the code around it changes. Until then, a step
is judged on its native result, and the gap in the front door is reported, not hidden.
