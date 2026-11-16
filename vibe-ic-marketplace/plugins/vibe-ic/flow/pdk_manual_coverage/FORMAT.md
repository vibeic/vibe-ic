# Design-manual-to-deck coverage matrix: file format (one JSON file per PDK)

Purpose: for every rule/guideline ID the PDK's public design manual prints, say whether the open
signoff deck that Vibe-IC runs checks it, whether we add a check, or why it needs a human review
record instead. Industry criterion: GF180 DRM §6 "Essential Tapeout Checklist" + Appendix B "Rules
not coded" -- every manual rule must have a check or a reviewed entry.

```json
{
  "pdk": "gf180mcuD",
  "manual": {"title": "...", "url": "<index url>", "revision": "<as printed, or 'not stated'>"},
  "decks": [
    {"name": "klayout", "runset": "libs.tech/klayout/tech/drc/gf180mcu.drc",
     "selection_in_signoff": "decks=all,-antenna,-density (LibreLane KLayout.DRC default defines)",
     "image": "ghcr.io/vibeic/vibeic-eda:0.4.98"},
    {"name": "magic", "runset": "libs.tech/magic/gf180mcuD.tech", "selection_in_signoff": "drc full"}
  ],
  "summary": {"total": 0, "deck": 0, "added": 0, "review": 0},
  "rules": [
    {
      "id": "GR.7",                       // exactly as printed in the manual
      "section": "12.4",                  // manual section number
      "url": "https://.../drm_12_4.html", // page (or PDF + page number) where the ID is printed
      "text": "Minimum Contact to Contact spacing",   // manual wording, shortened only by cutting
      "value": "0.7",                     // value(s) as printed (string; "" if none); per-column values
                                          // as "wedge 40 / ball 40 / bump 4" when the table has columns
      "kind": "rule",                     // "rule" | "guideline" | "note" -- as the manual labels it
                                          // (table heading "GUIDELINE NO.", "(guideline)", "Guideline only",
                                          // "Recommended" (IHP *R rules), etc. => guideline)
      "coverage": "deck",                 // "deck"   = the open deck or named native flow profile emits a check
                                          // "added"  = Vibe-IC adds a check (only the IDs the brief lists)
                                          // "review" = not checked by any deck -> needs a review record entry
      "deck_rules": ["GR.7"],             // deck output/category names that check it ("deck"/"added")
      "deck_tag": "all",                  // for "added" only: the deck tag that selects it
      "review": {                         // for review-only and partially implemented entries
        "category": "electrical",         // one of: electrical | assembly | process | lvs |
                                          // drawing_only | not_geometric | not_applicable | ambiguous |
                                          // codeable_not_yet  (codeable_not_yet = geometric + manual gives
                                          // a value, but no check exists yet -> list it, do not hide it)
        "reason": "one sentence, factual, citing the manual's own words where possible"
      },
      "notes": "optional: discrepancies inside the manual, e.g. table vs appendix value"
    }
  ]
}
```

Rules:
- Never invent a value. Copy values as printed. If the manual prints two different values for the same ID
  (e.g. a table and an appendix), record both in "notes" and use the defining table's value in "value".
- "deck" requires evidence: the deck source must contain an output/category whose name is the ID (or a
  clearly derived name, e.g. "ANT.16_i_ANT.10" for ANT.16). Name-only coincidence is not enough when the
  deck output's description checks something different -- read the deck line.
- `coverage` records an implemented check, not complete coverage of every clause or a signed review.
  A partially implemented rule has `coverage_scope: "partial"` and a `review` object describing its
  remaining obligation, even when `coverage` is `deck` or `added`. The release manual review includes
  those objects. No source inspection in this matrix approves a design or signs a manual review.
- Native checks outside the signoff DRC runset carry their actual step or selection in `notes` and
  `deck_rules`, for example `plugin:VibeIC.LatchupRules:LU.1` at step 90. They are not step-89 deck credit.
- Every ID printed in the manual gets one entry per defining section. The manual repeats GF180 NW.2b
  with different meanings in two sections. Bind a human review by both `id` and `section`.
  Section-level items without an ID that Appendix B
  (or the manual) explicitly lists as not coded get an entry too, with id = the section number as printed
  (e.g. "14.6.2", "10.6.2").
