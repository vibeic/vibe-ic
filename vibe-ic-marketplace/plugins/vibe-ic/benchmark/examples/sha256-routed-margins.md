# SHA256 routed-State optimization example

Use the existing per-project `work/flow/native_overrides.json` PPA setting
channel, not a change to `PostRouteSizing` defaults:

```json
{
  "VIBEIC_PRR_SETUP_MARGIN": 0.5,
  "VIBEIC_PRR_HOLD_MARGIN": 0.1
}
```

These are repair targets, not acceptance limits. Explicit document settings
retain precedence. Rerun routed sizing, native routing, extraction and STA on
the design's own State; compare the result against the unchanged row limits.
The captured SHA256 measurement is in the backend verification skill. These
values are not prescribed for other designs or a different routed State.
