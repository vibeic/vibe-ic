# Aurora peripheral

## Commands

| Command | Request Opcode | Request Length | Reply Policy |
| --- | --- | --- | --- |
| READ_STATUS | 0x21 | 2 bytes | response opcode 0xA4 |
| DIAG | 0xFE | 1 byte | Forbidden |
| RESERVED | 0xFD | 1 byte | Reserved |

Opcode 0xFC is reserved and must never be dispatched.
