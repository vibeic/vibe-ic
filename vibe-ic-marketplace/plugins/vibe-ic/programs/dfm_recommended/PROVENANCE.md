# Vendored KLayout-fork engine

These files are a VERBATIM copy of the KLayout fork's `dfm-recommended/`
engine and its GF180MCU rule table, vendored so a clean plugin install reaches
the capability with no container re-image.

* upstream: `vibeic/klayout` - `dfm-recommended/`
* upstream commit: 6e00cdecf91abab41e8b944ab7a9b5e59b2c2141

Do NOT edit these in place: fix them in the fork and re-vendor. Setting
`$VIBEIC_KLAYOUT_TOOLS` to a fork checkout or an image that ships the engine
OVERRIDES this copy (see `_klayout_launch.find_engine`). The fork's
`plugin-wiring/vendored_sync_check.py` checks that these bytes equal the fork
content at the commit named above.
