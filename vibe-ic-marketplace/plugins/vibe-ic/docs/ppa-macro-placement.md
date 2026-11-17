# Optional native macro placement

`VIBEIC_RTLMP_MACRO_PLACEMENT` is a registered LibreLane Boolean variable with a
`false` default. Enabling it replaces `Odb.ManualMacroPlacement` with
`Vibeic.RTLMacroPlacement`, which calls OpenROAD's `rtl_macro_placer` (Hier-RTLMP).
It changes macro locations; it is a measured trial, not a new default.

The step retains the native core fence and uses the design's
`FP_MACRO_HORIZONTAL_HALO` and `FP_MACRO_VERTICAL_HALO`. OpenROAD converts its old
halo options to twice those values as `-min_channel_size`; the step uses that
same conversion. It offers only hard macros to the placer. Fixed pads retain
their placement status. The remaining placement, routing and checks are the
ordinary native flow.
RTLMP's temporary standard-cell cluster locations are discarded; non-macro
locations, orientations and placement status retain their input values.

Level 2 can select the `macro_placement` axis when the successful reference
`OpenROAD.Floorplan` reports macros. The knob probe reports structural `none`
when `design__instance__count__macros` is zero. Missing or invalid native counts
remain `NOT_MEASURED`; they are not evidence that the design has no macros.

Compare the resulting post-route timing, wirelength and DRC reports using the
original design and provider limits. A wirelength with no declared limit is an
observation. A passing bounded placement trial does not establish whole-design
signoff or permit a change to a documented fixed macro location.
