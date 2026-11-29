# TPH8 thermal print-head line driver — digital specification

**Chip name:** `TPH8`

TPH8 is a digital controller for an 8-inch thermal print head. A host sends commands over a
4-wire SPI slave port. The chip latches one dot line, heats the head in timed strobes and
steps the paper motor.

## 1. Pad list

| Pad | Type | Voltage class | Reset state | Function |
|---|---|---|---|---|
| SCLK | input | 3.3 V | Hi-Z | SPI clock from host |
| CS_N | input | 3.3 V | Hi-Z | SPI chip select, active low |
| MOSI | input | 3.3 V | Hi-Z | SPI data in |
| MISO | output | 3.3 V | Hi-Z | SPI data out |
| RST_N | input | 3.3 V | Hi-Z | Asynchronous reset, active low |
| XTAL_IN | input | 3.3 V | Hi-Z | 12 MHz crystal input |
| STROBE_N | output | 3.3 V | high | Head strobe, active low |
| LATCH_N | output | 3.3 V | high | Head latch, active low |
| DOT_CLK | output | 3.3 V | low | Head shift clock |
| DOT_DATA | output | 3.3 V | low | Head shift data |
| MOT_STEP | output | 3.3 V | low | Paper motor step |
| MOT_DIR | output | 3.3 V | low | Paper motor direction |
| TEMP_ALERT | input | 3.3 V | Hi-Z | Head thermistor comparator |
| IRQ_N | output | 3.3 V | high | Interrupt to host, open drain |

## 2. Clock domains

| Domain | Frequency | Source |
|---|---|---|
| clk_sys | 12 MHz | crystal on XTAL_IN |
| clk_spi | up to 8 MHz | host SCLK pad |
| clk_strobe | 750 kHz | clk_sys divided by 16 |

## 3. Clock-domain crossings

| Signal | From domain | To domain | Method |
|---|---|---|---|
| cmd_valid | clk_spi | clk_sys | two-flop synchroniser |
| line_wr_ptr | clk_spi | clk_sys | gray counter |
| status_snapshot | clk_sys | clk_spi | handshake |
| heat_duty | clk_sys | clk_strobe | quasi-static |

## 4. Register map

Every RW field resets to 0.

| Address | Name | Access | Fields |
|---|---|---|---|
| 0x0020 | HEAT_CTRL | RW | [5:0] duty, [9:6] strobe_bank, bit10 preheat_en |
| 0x0024 | MOTOR_CMD | RW | [2:0] cmd: 1 FEED, 2 REVERSE, 3 HOLD |
| 0x0028 | HEAD_STATE | RO | [2:0] state: 0 COLD, 1 WARMUP, 2 READY, 3 PRINT, 4 FAULT |
| 0x002C | ERR_CODE | RO | [7:0] code: 0x30 HEAD_OVERTEMP, 0x31 LINE_UNDERRUN |
| 0x0030 | LINE_LEN | RW | [9:0] dots |
| 0x0034 | SCRATCH | RW | scratch word |

## 5. Command table

| Opcode | Command | Request length | Response |
|---|---|---|---|
| 0x01 | WRITE_REG | 4 bytes | none |
| 0x02 | READ_REG | 2 bytes | register data shifted out in the same chip select |
| 0x0A | PRINT_LINE | 1 byte | none |

The host fills the dot line with LOAD_LINE (opcode 0x0B) before it sends PRINT_LINE.

### 5.1 Line block read-back

READ_LINE (opcode 0x0C) returns the latched dot line as one block.

| Field | Bytes |
|---|---|
| header | 3 |
| payload | 768 |
| crc16 | 2 |

Total block size is 773 bytes. Payload words are sent least significant byte first.

## 6. Line buffer

The line buffer LINE_BUF is 512 x 12 bit.

## 7. Strobe step timing

| Event | Tick | Signal | Set by |
|---|---|---|---|
| latch_pulse | 4 | LATCH_N | LINE_LEN |
| strobe_on | 16 | STROBE_N | HEAT_CTRL |
| strobe_off | 144 | STROBE_N | HEAT_CTRL |
| motor_step | 160 | MOT_STEP | MOTOR_CMD |

## 8. Supplies

| Rail | Nominal | Use |
|---|---|---|
| VDD | 3.3 V | core and pads |
| VHEAD | 24 V | head supply |
| VGATE | VHEAD - 6 V | strobe gate drive |
