# Garden vent selector

**Chip name:** `GARDEN_VENT_SELECTOR`

## Register map

| Address | Name | Access | Fields |
| --- | --- | --- | --- |
| 0x50 | VENT_STATUS | RO | [3:0] position |
| 0x54 | SHADE_CFG | RW | [2:0] strategy |
| 0x5C | LAMP_CFG3 | RW | [2:0] PROFILE selector |

### SHADE_CFG [2:0] strategy codes

Reset value: 2. Codes: 0 = Manual control; 2 = Automatic glare control.

### Position codes for VENT_STATUS bits [3:0]

| Binary code | Meaning |
| --- | --- |
| 0000 | Closed |
| 0010 | Half open |
| 1000 | Fully open |
