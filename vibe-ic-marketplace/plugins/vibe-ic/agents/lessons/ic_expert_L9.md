# IC Expert Schema & Lessons — L9

## Schema (REQUIRED top-level keys, benchmark-derived)

Target filename: `L9_INTEGRATION_SPEC.json`

The output JSON **must** have exactly these top-level keys, in this order:

| Key | Type |
|-----|------|
| `document_id` | string |
| `document_version` | string |
| `ic_name` | string |
| `description` | string |
| `generated_from` | list of strings (len 12) |
| `dtop_top_level` | dict (keys: module_name, description, ports) |
| `submodules` | dict (keys: PAD_CTRL, DCLK, DRST, RX_PHY, TX_PHY, MAC, CRC8, RX_CHK...) |
| `internal_wire_map` | dict (keys: description, wires, total_internal_wires, total_wire_bits) |
| `register_set_clear_logic` | dict (keys: description, reg_PH, reg_PT, reg_RD_DIS, reg_cc_pd_on, reg_TEST, reg_AWAKE) |
| `analog_output_assignments` | dict (keys: description, assignments) |
| `instantiation_order` | dict (keys: description, order) |

**Forbidden**: do NOT add extra top-level keys (e.g., `compliance`, `references`, `channels`, `power_domains`, `notes`, `top_module`). The extractor expects this exact schema.

## Captured rule — Withdraw the L9 port roster on a current refusal

A failed selected-interface bind or an early fatal block-count refusal must
withdraw an earlier L9 port roster so downstream CDC cannot read it as current.
Read the current outcome and live L9 together. In a regression, produce L9,
repeat with an invalid interface or refused block count, and confirm that the
refusal leaves no usable port list. Recover through the same entry point with
a valid input (`2baf63a4`, `fba0c6ba`).
