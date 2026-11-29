# Aurora peripheral

The request opcode for READ_STATUS is 0x21 and its response opcode is 0xA4.
The request opcode for TEST_ENTRY must never be 0xFE.
The controller shall never reply to TEST_ENTRY with response opcode 0xEF.
CRC-8 uses polynomial 0x07 and initial value 0x00. Do not use final XOR 0xFF.
