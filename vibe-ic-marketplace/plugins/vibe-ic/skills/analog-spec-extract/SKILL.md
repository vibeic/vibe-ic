---
name: analog-spec-extract
description: Extract analog block specifications from L1/L5 design documents into machine-readable spec.json per block. Use when starting the analog design track, or when the user says "extract analog specs", "what analog blocks do we need", "analog block list".
---

# Analog Spec Extract

Reads L1_DATASHEET.json (pin types, electrical specs) and L5_ADI_SPEC.json (analog-digital interface) to enumerate every analog block that needs transistor-level design, and produces a machine-readable `spec.json` for each.

## ⛔ HARD RULE — never silently emit empty block list (Wave 47, v0.120.1)

User directive (Wave 47): **"EVERY ITEM IN DESIGN DOCUMENTS SHOULD BE IMPLEMENTED!!!! EVERY!!!"**

Read the complete source documents and enumerate every required analog block
in L5 and the analog plan. Include functionally described blocks that a keyword
search misses. Mark missing implementation as design work rather than an
aggregate analog-skip pass.

A keyword hit is a candidate, not a requirement. Confirm the block's function,
count and specifications from its own source enumeration. A product-name hit
alone does not establish an oscillator, regulator or other analog block.

## When to use

- At the start of the analog design track (Step A1)
- After Phase 1 or Phase 1 has produced L1 + L5 layer documents
- When the user asks "what analog blocks does this chip need?"

## Inputs

1. `generated_docs/L1_DATASHEET.json` — pin definitions, electrical characteristics
2. `generated_docs/L5_ADI_SPEC.json` — analog-digital interface signals, protection, trim

## Analog block taxonomy

Classify the analog block from its actual source function and electrical requirements. Confirm its topology and model requirements rather than treating a name keyword as the specification.

| Type | Typical names | Key specs |
|------|--------------|-----------|
| LDO | ldo, regulator, vreg | Vout, Vin range, Iload, PSRR, dropout, Iq |
| Bandgap | bgr, bandgap, vref | Vref, TC (ppm/°C), PSRR, noise |
| Oscillator | osc, rc_osc, ring_osc | Frequency, accuracy, power, jitter |
| POR | por, power_on_reset | Trip voltage, hysteresis, delay |
| Comparator | comp, comparator | Offset, propagation delay, Vin range |
| ADC | adc, sar_adc | Resolution, sample rate, INL/DNL, ENOB |
| DAC | dac | Resolution, settling time, INL/DNL |
| PLL | pll, dpll | Lock range, jitter, loop BW |
| Charge pump | cp, charge_pump | Output current, compliance range |
| OTA/OpAmp | ota, opamp | Gain, UGB, PM, noise, CMRR |
| Bias | bias, ibias, current_ref | Accuracy, TC, compliance |
| Level shifter | ls, level_shift | Delay, Vin/Vout range |

## Workflow

1. Read L1 and L5 with their original source documents.
2. Enumerate required analog blocks, protection circuits and trim functions.
3. Classify each block by its actual electrical function and bind its min,
   typ, max, units and operating conditions to the source requirements.
4. Identify the digital control and observation interfaces, supplies and loads.
5. Write the block list and per-block specification. Disclose any unresolved
   requirement before topology or sizing consumes it.

## Output format

### `analog/analog_block_list.json`
```json
{
  "blocks": [
    {"name": "ldo_1v8", "type": "LDO", "spec_file": "analog/ldo_1v8/spec.json"},
    {"name": "por", "type": "POR", "spec_file": "analog/por/spec.json"}
  ],
  "block_count": 2
}
```

### `analog/<block>/spec.json`

This layout is for a file you write by hand. When the producer has left a
hand-off for the block, answer the hand-off instead (next section); use one
route per block, never both.

```json
{
  "block_name": "ldo_1v8",
  "block_type": "LDO",
  "supply": {"nom_v": 3.3, "min_v": 2.7, "max_v": 5.5},
  "specs": {
    "vout": {"min": 1.75, "typ": 1.80, "max": 1.85, "unit": "V"},
    "iload_max": {"typ": 50, "unit": "mA"},
    "iq": {"max": 60, "unit": "uA"},
    "psrr_1khz": {"min": 40, "unit": "dB"}
  },
  "interface": {
    "inputs": ["vin", "en"],
    "outputs": ["vout"],
    "digital_ctrl": ["trim[2:0]"]
  },
  "constraints": {
    "area_budget_um2": null,
    "power_budget_uw": null
  }
}
```

## Answering the producer's hand-off: cited candidates

`analog_a1_spec_emit` binds what Phase 1 attributed to each block and then
hands the rest over. Read `ai_handoff` in `phase3/analog/<block>/spec_gap.json`
(nothing bound) or in `spec.json:_provenance` (partial bind):

- `ambiguous` — clauses the program recognised and could not determine: a
  value under a row name the consumer does not know, a cell whose number could
  not be read as one value, a remark that carries a further number.
- `missing` — quantities the next steps read for this block type that the
  bound spec does not state.
- `unattached_tables` — specification tables Phase 1 recognised and attributed
  to no block, each with its reason (the heading names no block, or names it
  only among other words; no row of the table is a quantity the A-track reads).

Answer with candidates in `requirements/base_A1/spec_candidates.json`. Do not
write or edit the block's `spec.json` for this: the producer writes it. A
`spec.json` that carries another producer than `analog_a1_spec_emit` is kept
untouched by it, and candidates for that block are then not evaluated (the run
report lists them under `ai_candidates.not_evaluated`). So write `spec.json`
by hand only for a block whose specification cannot be cited line by line.

A value on a line of an `unattached_tables` table, or of a table attached to
another block, is not accepted as a candidate: which block a table belongs to
is the program's attribution or the owner's. Such a value needs the approved
`requirements/base_A1/electrical_row_attribution.json`, or a heading in the
document that names the block.

```json
{"candidates": [
  {"block": "adc_main", "name": "Supply voltage", "comparator": "",
   "number": 3.3, "unit": "V",
   "citation": {"document": "blocks.md", "line": 42, "quote": "3.3 V"}}
]}
```

`document` is the input document as Phase 1 names it (relative to
`input/docs/`); a citation of any file outside `input/docs/` (a note written
during the run, a generated artefact) is refused. `quote` is the exact text of the
whole quantity on that line: the sign, every digit and the unit, the
comparator written next to the number (`≥ 200 kS/s`, `40 mA max`), and the
whole range for a range. A fragment (`5 V` out of `-5 V`, `12` out of
`12 000 000 Hz`, one value of a list) is refused. `comparator` and
`unit` repeat what the quote writes; `number` is the number, or `[low, high]`
for a range.

Then re-run `analog_a1_spec_emit`. It uses a candidate only after it has found
the quote on the cited line, read number, unit and comparator from the quote
itself, bound `name` in the consumer vocabulary and found no contradiction
with a row already bound. Accepted rows appear in `spec.json` with
`origin: "ai_candidate"` and the citation; rejected ones are listed with the
reason under `_provenance.ai_candidates.rejected` (in `spec_gap.json` when
nothing bound). A number in a table's verification column ("Closure",
"Verified by", "Method") states how a target is checked and is refused as a
value. Fix a rejected candidate from its reason or drop it; never restate the
number without a line that carries it.

## Handoff

- `analog/<block>/spec.json` → `/analog-topology-select` (Step A2)
- `analog/analog_block_list.json` → triggers the analog track in the flow

## Captured rule

Carry the structured pin attributes supplied by Phase 1 through L9 into the
analog spec consumer, including the voltage-domain name and source description.
Names, order, missing fields and stated/derived authority must survive.
The IC expert records a chip's source-backed pin values in its Phase 1 result;
quoted prose does not authorize a program to infer electrical attributes.
Keep unresolved pin questions open and native noise/supply measurements separate
from interface documentation completeness.

## Captured rule — Applied-condition rows are reported, not graded

A row of the analog spec table whose own Note cell starts with "Applied
condition" (any case, colon optional) is an applied/operating condition: where
the circuit is exercised, not a measured result. Its range is the range the
condition may take, not an acceptance limit. Carry it into `spec.json` with
`role: "applied_condition"` and the note; it is never required or graded as a
measurement (reported OBSERVED). Only the row's own note declares it; prose
elsewhere does not. Convention table: `flow/rtl_conventions.json`
`analog_spec_row_applied_condition`.
