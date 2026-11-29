# Irrigation valve controller

The controller opens one of four greenhouse irrigation zones on command.

## Logical ports

| Signal | Direction | Width | Purpose |
| --- | --- | --- | --- |
| SCLK | Input | 1 | Command clock |
| CS_N | Input | 1 | Frame select |
| MOSI | Input | 1 | Command bits |
| MISO | Output | 1 | Reply bits |
| RESET_N | Input | 1 | Reset |
| ZONE_EN | Output | 4 | Valve drive |

## Physical pads

| Group | Pad | Count | Direction | Class | State in reset | Drive mode | Condition |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Control | SCLK | 1 | Input | Digital | High-Z | | |
| Control | CS_N | 1 | Input | Digital | High-Z | | |
| Control | MOSI | 1 | Input | Digital | High-Z | | |
| Control | MISO | 1 | Output | Digital | High-Z | Push-pull | |
| Control | RESET_N | 1 | Input | Digital | High-Z | | |
| Actuator | ZONE_EN | 8 | Output | High-current | Low | Push-pull | Always |
| Factory | TEST_SUPPLY (optional) | 1 | Power | Test supply | Off | | When enabled |

## Telemetry frame

CRC-16 uses a reflected polynomial 0xA001, initial value 0x3C51,
and final XOR 0x6982. The bits are transmitted LSB first.

## Command list

- SAMPLE_ZONE (opcode 0x69): Read the selected zone.
