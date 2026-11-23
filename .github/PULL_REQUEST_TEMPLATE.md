## What this PR does

<!-- One-paragraph summary. Link the issue: "Closes #NNN" -->

## Type of change

- [ ] Bug fix
- [ ] New skill / new MCP tool wrapper / new device driver
- [ ] New deterministic check / gate
- [ ] New benchmark fixture
- [ ] Documentation / typo
- [ ] Refactor (no behaviour change)
- [ ] Test only

## How was this tested?

<!--
  Paste the commands you ran. At minimum:
    ( cd vibe-ic-marketplace/plugins/vibe-ic && ./run_tests.sh )
-->

## Native evidence

- Positive result and original limit
- Negative controls for missing, damaged, stale, zero and short input
- Chip A/B with run IDs, input fingerprints, image version and tool commits

Use formal acceptance counts from the flow report. Diagnostic results may
support root-cause analysis. Record them separately, including their upstream
known failures. Treat missing or invalid diagnostic metadata as unmeasured.

## Checklist

- [ ] I read [CONTRIBUTING.md](../CONTRIBUTING.md)
- [ ] `vibe-ic-marketplace/plugins/vibe-ic/run_tests.sh` passes (it is the full suite — bare `pytest` runs ONE tree by design)
- [ ] If I added a walker / regex / merge patch, I shipped a real-shape fixture under `tests/fixtures/real_benchmark/`
- [ ] If I changed behaviour, I updated the relevant `docs/` page
- [ ] If I bumped a version, I updated `plugin.json`, `marketplace.json`, and `package.json` together
- [ ] If I added a new MCP tool wrapper, I also opened a PR against [awesome-open-ic](https://github.com/vibeic/awesome-open-ic) to mark the upstream project as MCP-wrapped
- [ ] No `git push --force` on `main`, no `--no-verify`, no skipped pre-commit hooks
- [ ] No bundled secrets / API keys / proprietary PDK files
