# PWM4 external input timing

The 0.8 ns external input transition declared in design_description.md is expressed in the flow's existing L9 constraint syntax.

| Key | Value |
|---|---|
| set_input_transition | 0.8 |

Revised 2026-11-10: the GF180 I/O input cells are characterized to a 1 ns maximum input transition; the board must drive these pins within that range (0.8 ns leaves margin). SPI timing is unaffected: the pins are synchronized asynchronous inputs at <=1 MHz.
