# Mosaic peripheral

Mosaic is a digital serial peripheral. PIN_A is an input and VALID is an output.

## Registers

| Address | Register | Access | Reset | Fields |
|---------|----------|--------|-------|--------|
| 0x10 | CTRL | RW | 0x00 | [1:0] mode |
| 0x10 | CTRL | RO | 0x03 | [1:0] mode |

## Clock domains

| Domain | Frequency | Source |
|--------|-----------|--------|
| core_clk | 20 MHz | oscillator |
| core_clk | 40 MHz | oscillator |
