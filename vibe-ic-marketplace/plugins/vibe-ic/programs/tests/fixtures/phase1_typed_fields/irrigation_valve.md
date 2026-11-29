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

## Register map

| Address | Name | Access | Fields |
| --- | --- | --- | --- |
| 0x54 | VALVE_PHASE | RO | [3:0] |
| 0x58 | PULSE_LIMIT | RW | [7:0] 5–90 seconds |
| 0x5C | WINDOW_DURATION | RO | 30 seconds ([7:0]) |
| 0x60 | ZONE_GATE | RW | bit 2, bit 3 gate flags; bit 4 valve_latch |
| 0x70 | ELAPSED_TICKS | RO | [1:0] ticks |
| 0x74 | WATER_MODE | RW | [1:0] selector: 0 LOCAL, 1 TIMER, 2 REMOTE |
| 0x78 | VALVE_FAULT | RO | bits 2 through 4 follow the ordered list in "Valve fault labels" |

## Valve fault labels

1. OVERFLOW
2. SENSOR_OPEN
3. DRIVE_TIMEOUT

## Service report flags

- 00 = DIAGNOSTIC
- 11 = MAINTENANCE

## Valve timing schedule

| Tick | Time | Event | Register | Clock domain |
| --- | --- | --- | --- | --- |
| 2, 5, 8 | | SCLK rising edge if armed | WATER_MODE.selector | clk_valve |
| next cycle | | ZONE_EN falling edge | ZONE_GATE.valve_latch | clk_valve |

## Meter register details

| Address | Name | Access | Fields | Now |
| --- | --- | --- | --- | --- |
| 0x90 | FLOW_COUNT | ro | [7:0] pulses | 0x2A |
| 0x94 | SERVICE_STATE | ro | [2:0] state: 0 IDLE, 1 RUN, 2 STOP | 0x02 |

## Clock crossings

| Index | Signal | From → to | Method | Condition |
| --- | --- | --- | --- | --- |
| 1 | sample_ready | clk_meter → clk_valve | two-stage synchronizer | Rising edge |
| 2 | zone_status | clk_host ↔ clk_valve | handshake | While enabled |

## Service commands

| Command | Opcode | Request | Reply | Effect |
| --- | --- | --- | --- | --- |
| BLEED_ZONE | 0x76 | 3 bytes | none | Disable valve drive |
| READ_METER | 0x77 | uses Meter request frame | 4 bytes | Read counter |
| RESERVED | 0x79 | | | |

BLEED_ZONE is allowed only in service mode.

## Valve FSM states

| State | Encoding | Behaviour |
| --- | --- | --- |
| IDLE | 0b10 | Keep valves closed |
| OPEN | 0b11 | Enable the selected valve |
| Reserved | 0b00 | Do not enter |

## Valve status registers

| Address | Name | Access | Fields |
| --- | --- | --- | --- |
| 0xA0 | VALVE_STATUS | RO | bit0 ready, bit1 jam |
| 0xA4 | VALVE_MASK | RW | same bits as VALVE_STATUS |

## Meter report frame

Used by READ_METER and SAMPLE_ZONE.
Direction: response.
Most significant byte first.
CRC covers bytes 0–2.

### Header

| Field | Byte offset |
| --- | --- |
| status | 0 |

### Payload

| Field | Byte range |
| --- | --- |
| counter | 1–2 |

### Trailer

| Field | Byte range |
| --- | --- |
| crc | 3–4 |

## Meter request frame

Used by READ_METER and SAMPLE_ZONE.
Direction: request.
Total frame size is 1 byte.

| Field | Byte offset |
| --- | --- |
| selector | 0 |

## Power rails

| Rail | Nominal |
| --- | --- |
| PUMP_PWR, return PUMP_RTN | 3.6 V |
| BOOST_PWR, return PUMP_PWR | PUMP_PWR + 2.4 V |
| PUMP_RTN | 0 V |

## Auxiliary power rails

| Rail | Purpose |
| --- | --- |
| CIRC_PWR (3.6 V), return CIRC_RTN | Circulation driver |
| CIRC_RTN (0 V) | Circulation return |

## Job setup

Validate configuration at START_ZONE:
- OPEN_TICK + DWELL_TICKS ≤ CYCLE_TICKS.
- 4 ticks ≤ FLUSH_TICK < PERIOD_TICKS.

## Digital blocks

| Block | Function | Clock domain | Source |
| --- | --- | --- | --- |
| Meter sampler | Collect the pulse count | clk_meter | Meter specification |
| Valve sequencer | Drive zone changes | clk_valve | Valve timing rules |

## Rejected faster alternative

Primary clock is 48 MHz.

## Selected clocks

| Domain | Frequency | Source |
| --- | --- | --- |
| clk_host | up to 3 MHz | host SCLK pad |
| clk_meter | nominal 12 MHz; 10–14 MHz; duty 45–55% | internal oscillator |
| clk_valve | 250 kHz | internal oscillator |

## Package

Proposed package: QFN with 24 leads and a 5 × 4 mm body.
The die has 29 die pads.

## Memory

FIFO zone_queue: 16 × 12 bits.
The zone_queue implementation is latch-based with a registered read and a read latency of 2 cycles.

```verilog
reg [11:0] zone_queue [0:15];
```

## Reset timing

RESET_N: active-low reset, asynchronous assertion, synchronous release to clk_valve with 2 stages.
RESET_N: active-low reset, asynchronous assertion, synchronous release to clk_host with 2 stages when host_ready.
RESET_N minimum pulse width: 14 ns.
