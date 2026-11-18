# Opt-in memory test attachment at step 35

`VibeIC.ScanInsertion` reads typed `fields.bist_mbist` entries in L20. An omitted or empty list, or a list containing only BIST inventory without an attachment field or `kind: memory_test` tag, leaves the normal step-35 path unchanged. A tag or any attachment field requests insertion; partial or mistagged requests are refused. Intent anywhere within `bist_mbist` requires a flat list of objects; keyed, nested or singleton requests are refused, not unwrapped. Combined scan/TAP and MBIST is NOT_MEASURED; this step does not replay both on one exported view. An explicit request with an absent macro or unsupported interface is not measured. The supported interface is a single clock, one read/write port, one-cycle synchronous read, active-high chip and write enables, active-high bitwise write mask, and a full power-of-two address space. Pin directions and complete, zero-based address/data/mask buses are checked against the existing OpenDB macro. The declaration supplies the memory semantics; these are not inferred from a cell name. Example:

```json
{"fields":{"bist_mbist":[{
  "kind":"memory_test", "algorithm":"march_c_minus",
  "instance":"ram", "master":"fakeram45_2048x39", "depth":2048,
  "interface":"sync_1rw_active_high_bit_mask",
  "pins":{"clk":"clk","en":"ce_in","we":"we_in","addr":"addr_in",
          "din":"wd_in","mask":"w_mask_in","dout":"rd_out"},
  "signals":{"mode":"mode","rst_n":"rst_n","start":"start","done":"done","fail":"fail"}
}]}}
```

Names in `signals` are existing design nets, not new package pins. `mode`, `rst_n`, and `start` must have one driver each; the attachment becomes the only driver of `done` and `fail`. Tie `mode` low for functional access. Keep controls synchronous to the SRAM clock. With functional users quiesced, assert `mode`, clock `rst_n` low, then release reset and pulse `start` for one clock. Sample `fail` at `done`; the March test overwrites memory. Deassert `mode` to restore functional ownership and reload any required contents before resuming. The native attachment result is separate from the `NOT_MEASURED` fault-coverage measurement: the flow does not run March on the real macro. This attachment does not prove SRAM fault coverage in a normal design run and does not qualify downstream preservation, at-speed timing, silicon behavior, or access via a TAP.

The simulation-only mechanism test uses the unmodified clean FakeRAM45 model and LEF/Liberty assets from `vibeic/benchmark-data` (`ic/edge_llm_accel/input/pdk_local/fakeram45`), with GF180MCU-D standard cells for the mapped controller. This mixed fixture is not a chip or a physical implementation. Point `VIBEIC_TEST_FAKERAM45` at that directory and, using the stock EDA environment, run `python3 -m pytest programs/tests/test_flow_mbist.py`. The test switches ownership and checks functional masked access, then uses the same mapped step-35 netlist against the clean model and single-fault mutants. The tested classes are stuck-at, directional transition, two-cell inversion coupling, and address aliasing. This is not exhaustive coverage of all fault instances or intra-word coupling.
