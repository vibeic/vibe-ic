# Aurora peripheral

## Commands

| Command | Opcode | Request | Reply | Description |
| --- | --- | --- | --- | --- |
| READ_STATUS | 0x21 | 2 bytes | 1 byte | Normal operation |
| READ_STATUS | 0x21 | 4 bytes | none | Conflicting declaration |
| DIAG | 0xFE | 1 byte | none | Reserved, do not implement this command |
| MAYBE | 0xFC | 2 bytes or 4 bytes | 1 byte | Response opcode 0xEF must never be used |
| RESERVED | 0xFD | | | |
| ACTIVE | 0xFB | 1 byte | none | Send only when ready |

Opcode 0xFB is reserved.
Opcode 0xFA is reserved and must never be dispatched.
