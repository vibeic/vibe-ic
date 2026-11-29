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
| Lamps | LAMP_A, LAMP_B | 2 | Output (open-drain) | Standard drive | High-Z |
| Lamps | LAMP_C (optional) | 1 | Output (open-drain) | Standard drive | Same as LAMP_A |
| Lamps | LAMP_D | 1 | Output | Standard drive | Same as UNKNOWN_PAD |
| Example | DUMMY_PIN | 1 | Example mode | Placeholder | Low |
| Power | PANEL_SUPPLY | 1 | Power | Core supply | Off |

## Reset timing

RESET_N: active-low reset, asynchronous assertion, synchronous release to clk_panel with 2 stages.

## Timing measurements

| Signal | Delay |
| --- | --- |
| INTERNAL_NODE | 8 ns |

## Block illustration

```verilog
module pulse_example(input sample_internal_i, output sample_internal_o);
endmodule
```

## Register map

| Address | Name | Access | Fields |
| --- | --- | --- | --- |
| 0x40 | LAMP_CFG0 | RW | [2:0] PROFILE selector; [5:3] STEP_RATE rate |
| 0x44 | LAMP_CFG1 | RW | [2:0] PROFILE selector |
| 0x48 | LAMP_CFG2 | RW | [2:0] PROFILE selector |
| 0x50 | VENT_STATUS | RO | [3:0] position |
| 0x54 | SHADE_CFG | RW | [2:0] strategy |
| 0x58 | OTHER_CFG | RW | [2:0] PROFILE selector |
| 0x5C | LAMP_CFG3 | RW | [2:0] PROFILE selector |

### LAMP_CFG0–LAMP_CFG2 [2:0] operating profile

| Code | Mode |
| --- | --- |
| `0` | Use the local timer |
| `1` | Follow the daylight sensor |
| `4` | Rejected |

Default code: 0.

### VENT_STATUS [3:0] position codes

| Value | Meaning |
| --- | --- |
| 0x0 | Closed |
| 0x2 | Half open |

### SHADE_CFG [2:0] strategy codes

- `0` = Manual control
- `2` = Automatic glare control
- Reset value: 2.

### Comparison example

| Code | Mode |
| --- | --- |
| 3 | Example only |

## Lamp schedule

| Tick | Time | Event | Controlled by | Domain |
| --- | --- | --- | --- | --- |
| 1 | 12 ns | End of warming | LAMP_CFG0 | clk_panel |
| 2, 4, 8 | | LAMP_DATA remains high | LAMP_CFG1 | clk_panel |
| 3 | | VENT_OPEN rises | LAMP_CFG2 | clk_panel |
| 9 | | Unbound example | — | |

## Applying a profile

At APPLY_PROFILE, configuration is valid only if:
- LAMP_DELAY ≤ LAMP_PERIOD.
- WARMUP_TICKS = BASE_TICKS + EXTRA_TICKS.

Outside the validation block, consider another example:
- EXAMPLE_TICKS ≤ LAMP_PERIOD.

## Panel commands

| Command | Opcode | Request length | Reply length |
| --- | --- | --- | --- |
| READ_LIGHT | 0x61 | Uses Panel SPI framing | Fixed at 4 bytes |
| SET_BRIGHTNESS | 0x62 | Uses Panel SPI framing | No reply |
| READ_LOG | 0x63 | Variable | 8 bytes |

SET_BRIGHTNESS is rejected while the lamp timer is locked.
Opcode 0x6A is reserved.

## Panel SPI framing

Total frame size is 3 bytes.

| Byte interval | Field |
| --- | --- |
| Byte 0 | command |
| Bytes 1 through 2 | arguments |

### Rejected alternative

| Byte interval | Field |
| --- | --- |
| Byte 3 | comparison checksum |

## SET_BRIGHTNESS lifecycle

- Apply: At the next valid latch pulse.
- Precedence: A shutdown request takes priority.
- Preserve: Already latched channel addresses.
- Ownership: Transfer on the latch acknowledgement.
- Range: Only channels enabled by the current mask.

## READ_LIGHT lifecycle

- Allocate: Reserve a sample ID before asserting the ready signal.

### Worked example

- Preserve: A hypothetical debug counter.

## Panel telemetry detail

| Address | Name | Access | Fields | Now |
| --- | --- | --- | --- | --- |
| 0x90 | LAMP_HOURS | RO | [7:0] hours | 0x12 |
| 0x94 | VENT_ATTEMPTS | RO | [7:0] attempts | 0x03 |
| 0x98 | PANEL_ERRORS | RO | [7:0] errors | 0x01 |

### Motor message

Reset value: 0x5A.

VENT_ATTEMPTS reset value: 0x2.
PANEL_ERRORS reset value: 0x4.
PANEL_ERRORS reset value: 0x6.

## Protection registers

| Address | Name | Access | Fields |
| --- | --- | --- | --- |
| 0xA0 | LAMP_LIMIT | RW | [7:0] CEILING; bit 8 LOCK |
| 0xA4 | LAMP_SHADOW | RW | [7:0] CEILING |

### LAMP_LIMIT.CEILING

- Reset: 72
- Write rule: New ceiling can only decrease.
- Apply: Before the next latch pulse.

### LAMP_LIMIT.LOCK

- Reset: 0
- Write rule: Once set, freezes both limit fields until reset.

## Panel clock declarations

| Domain | Frequency | Source |
| --- | --- | --- |
| clk_unused | 33 MHz | comparison only |
| clk_panel | 8 MHz nominal (6–10 MHz allowed) | external pad PANEL_CLK |
| clk_link | up to 2 MHz | externally driven per transaction |
| clk_lamp | nominal 500 kHz when the lamp carrier is enabled | gated internal clock |

## Panel power rails

| Rail | Voltage |
| --- | --- |
| LAMP_PWR (3 pads) / LAMP_RTN (2 pads) | 3.2 V |
| OTHER_GND | 0 V |

## Lamp voltage classes

| Name | Direction | Width | Description |
| --- | --- | --- | --- |
| DRIVE_SELECT | Output | 2 | 3.2 V lamp drivers |
| DAY_SENSE | Input | 1 | 1.1 V sense input |

## Gate voltage classes

| Class | Gate voltage |
| --- | --- |
| MODULATOR | 1.1 V |

## Panel clock crossings

| Signal | From → to | Method | Assertion | Release |
| --- | --- | --- | --- | --- |
| ALERT | analog latch bank → clk_panel | Synchronizer | | |
| WAKE | connector input + analog alert → clk_panel | Sticky request | | |
| RESET_N | reset pad → clk_panel and clk_lamp | | Asynchronous | Synchronous per destination |
| AMBIG | clk_panel or clk_lamp → clk_link | Synchronizer | | |

## Panel frame integrity

CRC-16 uses a reflected polynomial 0xA001, initial value 0x3C51, and final XOR 0x6982; the worked check vector gives result 0xEAE4.

## Lamp buffer
Buffer lamp_history_mem: 12 × 10 bits.
Buffer lamp_debug_mem: 8 × 10 bits.

| Field | Value |
| --- | --- |
| Name | lamp_history_mem |
| Selected implementation | latch-based |
| Read timing | registered, one-clock read |
| Read clock | clk_lamp |
| Alternative implementation | compiled SRAM |

```verilog
reg [9:0] lamp_history_mem [0:11];
reg [9:0] lamp_debug_mem [0:7];
```

## Future memory alternative

| Field | Value |
| --- | --- |
| Name | lamp_history_mem |
| Selected implementation | compiled SRAM |

## Package selection

The selected package is a 28-lead QFN with a 5 × 6 mm body.
An alternative package is a 36-lead QFN with a 6 × 6 mm body.

## Pad budget

Die pad budget: 31 pads in total, including down-bonded pads.

## SET_BRIGHTNESS sequence

1. Assert the panel chip select.
2. Write the brightness command and one setting byte.
3. Deassert the panel chip select.

### LAMP_CFG0.PROFILE

- Apply: At the first latch boundary.
- Preserve: The previous channel selection while busy.

## Panel state encoding

| State | Encoding | Behavior | Ownership |
| --- | --- | --- | --- |
| WAIT_LATCH | 0b00 | Await latch | Retain the pending setting |
| APPLY_LAMP | 0b01 | Change brightness | Commit on latch acknowledgement |
| FINISH_LAMP | 0b10 | End command | |
