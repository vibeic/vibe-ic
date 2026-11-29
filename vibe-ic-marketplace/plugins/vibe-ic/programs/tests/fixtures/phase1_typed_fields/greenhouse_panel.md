# Greenhouse panel controller

**Chip name:** `GREENHOUSE_PANEL`

## Logical ports

| Signal | Direction | Width | Description |
| --- | --- | --- | --- |
| RESET_N | Input | 1 | Active-low reset |
| LAMP_DATA | Output | 3 | Lamp selection |
| VENT_OPEN | Output | 1 | Vent status |

## Physical pads

| Group | Pad | Count | Direction | Class | State in reset |
| --- | --- | --- | --- | --- | --- |
| Actuator | VENT_OPEN | 1 | Output | Standard drive | Low |
| Power | PANEL_SUPPLY | 1 | Power | Core supply | Off |

## Reset timing

RESET_N: active-low reset, asynchronous assertion, synchronous release to clk_panel with 2 stages.

## Timing measurements

| Signal | Delay |
| --- | --- |
| INTERNAL_NODE | 8 ns |
