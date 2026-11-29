# Irrigation valve controller

The controller opens one of four greenhouse irrigation zones on command.

## Pad List

| Pad | Direction | Purpose |
| --- | --- | --- |
| SCLK | Input | Command clock |
| CS_N | Input | Frame select |
| MOSI | Input | Command bits |
| MISO | Output | Reply bits |
| RESET_N | Input | Reset |
| ZONE_EN | Output | Valve drive |

## Telemetry frame

CRC-16 uses a reflected polynomial 0xA001, initial value 0x3C51,
and final XOR 0x6982. The bits are transmitted LSB first.

## Command list

- SAMPLE_ZONE (opcode 0x69): Read the selected zone.
