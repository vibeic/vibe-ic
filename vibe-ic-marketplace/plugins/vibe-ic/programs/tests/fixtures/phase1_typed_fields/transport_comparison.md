# Vent hub

**Chip name:** `VENT_HUB`

## Host interface

The vent hub implements an SPI interface with MOSI, MISO and SCK.

## Rejected comparison

The alternate DDR3 SDRAM interface programs the mode register MR0 and issues ACTIVATE and PRECHARGE commands per JEDEC. It is not used.
