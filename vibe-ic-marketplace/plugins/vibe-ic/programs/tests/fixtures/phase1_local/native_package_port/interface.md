# Packet interface
Module name: packet_unit

| Signal | Direction | Type | Description |
| --- | --- | --- | --- |
| payload_i | input | typo_pkg::payload_t | Supplied packed payload. |
| clk_i | input | logic | Input clock. |

The payload consumer reads payload_i[32:0].
