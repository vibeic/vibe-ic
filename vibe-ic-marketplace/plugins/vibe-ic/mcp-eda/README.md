# MCP EDA Server v2.0 — Open-Source IC Design Tools for AI Agents

28 MCP tools around the open-source EDA tools and lab hardware. One Docker image. Any AI agent can design digital + analog ICs from spec to GDS.

```
User: "Design an AID bus IC, 5MHz, 180nm, with OTP"
  ↓ AI Agent + MCP EDA Server + vibe-ic plugin
GDS file (tapeout-ready)
```

## Proven Results

- **Production IC**: 17 RTL modules generated from 9-layer design documents
- **Hardware protocol test**: 3/3 PASS on FPGA
- **ASIC flow**: Commercial 180nm PDK → 2,827 cells → 5.2 MB GDS
- **3-corner STA**: SS/TT/FF all setup timing MET

## Quick Start

```bash
# 1. Install the plugin. It packages and auto-registers this MCP server.
claude plugin marketplace add https://github.com/vibeic/vibe-ic
claude plugin install vibe-ic

# 2. Start a new Claude Code session. The shipped bootstrap pulls the newest
#    Nix image, resolves it to an immutable digest, and starts the container.
claude

# 3. Run eda_doctor(skip_versions=false).
```

The shipped `.mcp.json` starts `mcp-eda/src/bootstrap.mjs`, which manages the
published Nix runtime and self-heals Node dependencies before loading the
server. It uses the operator's normal Docker context and contains no host-specific
socket or storage path. Do not create a second manual MCP registration. See
[INSTALL_GUIDE.md](INSTALL_GUIDE.md) for policy, verification, and troubleshooting.

## 28 MCP Tools (20 EDA + 7 Device + 1 health)

> The canonical list is `MCP_TOOL_INVENTORY.json`, generated from the server code by
> `tools/gen_mcp_tool_inventory.py` (`--check` and `test/test_mcp_tool_inventory_no_drift.py`
> fail when it drifts). The flow itself runs the EDA tools through
> `programs/vibe_ic_one_shot_runner.py`; these MCP tools are the interactive side.

### Flow and tool access

| Tool | Description |
|------|-------------|
| `eda_doctor` | Pre-flight health check of the container, every tool binary and an optional custom PDK |
| `eda_run_tcl` | Run a script in a native backend (OpenROAD, Yosys, KLayout Python, Netgen, Magic, ngspice) |
| `eda_workflow_run` | Plan a sequence of MCP tool calls (planner only, it does not execute) |
| `eda_phase23_completion_audit` | Read the Router-selected native flow results and their original limits |
| `eda_pdk_lint` | Validate a PDK (Liberty, LEF, GDS-LEF cell names, cut resistance) before use |

### Design input and RTL

| Tool | Description |
|------|-------------|
| `eda_doc_extract` | Extract text and structured JSON from vendor documents for Phase 1 |
| `eda_chip_top_gate_wrapper_gen` | Generate a synthesizable chip_top wrapper |
| `eda_rtl_name_semantic_check` | Check active-low names against active-high values in RTL |
| `eda_spinalhdl_gen` | Elaborate a SpinalHDL/sbt project to Verilog in the container |

### Analog and layout

| Tool | Description |
|------|-------------|
| `eda_analog_layout` | Run Magic on a sized SPICE netlist and stream GDS, LEF and the extracted netlist |
| `eda_extraction` | Magic parasitic extraction (SPEF or extracted SPICE) |

### FPGA and lab

| Tool | Description |
|------|-------------|
| `eda_fpga_program` | Program a SOF or BIT file with the native FPGA programmer |
| `eda_fpga_adc_read` | Read the DE10-Lite MAX10 12-bit ADC over JTAG |
| `eda_fpga_gds_reverify` | Run the FPGA gate-level reverify chain |
| `eda_fpga_gate_attestation_check` | Check that Quartus compiled the gate-level netlist |
| `eda_rtl_signaltap_autogen` | Instrument RTL for SignalTap / ILA |
| `eda_oracle_bytewise_dump` | Program a known-good SOF and record the host tester's bytes |
| `eda_scope_protocol_decode` | Decode a scope capture into protocol events |
| `eda_pass_reference_scope_diff` | Compare two decoded scope timelines event by event |
| `eda_device_list` | List the discovered lab devices |

### Device tools (auto-registered from vendor manifests)

| Tool | Hardware | Description |
|------|----------|-------------|
| `device_scope_capture` | Keysight InfiniiVision | Oscilloscope waveform capture |
| `device_scope_periodic_pulse_check` | Keysight InfiniiVision | Periodic pulse measurement |
| `device_camera_capture` | USB camera | LED / visual inspection capture |
| `device_camera_led_diff` | USB camera | LED state diff detection |
| `device_fpga_de10lite_detect` | DE10-Lite | FPGA board detection via JTAG |
| `device_fpga_de10lite_program` | DE10-Lite | FPGA SOF programming via JTAG |
| `device_fpga_de10lite_adc_read` | DE10-Lite MAX10 ADC | 12-bit internal ADC read via JTAG |

`mcp_server_health_check` is the server's liveness probe.

## Supported PDKs

| PDK | Node | Status | Source |
|-----|------|--------|--------|
| **GF180MCU** | 180nm | Built into Docker | Open-source (GlobalFoundries) |
| **SKY130** | 130nm | Built into Docker | Open-source (SkyWater) |
| **Custom** | Any | User-provided libs | `pdk: "custom"` + liberty/LEF/GDS paths |

Validate a custom PDK with `eda_pdk_lint` before use.

## Architecture

```
┌─────────────────────────────────────────────────┐
│              Claude Code / AI Agent              │
│           (with vibe-ic plugin skills)           │
├─────────────────────────────────────────────────┤
│          MCP EDA Server v2.0 (Node.js)           │
│        28 tools (see MCP_TOOL_INVENTORY.json)     │
├─────────────────────────────────────────────────┤
│       IIC-OSIC-Tools Docker (hpretl/iic-osic)    │
│  Yosys │ OpenROAD │ OpenSTA │ KLayout │ Magic    │
│  Verilator │ iverilog │ ngspice │ cocotb │ ...    │
│  Built-in: GF180MCU + SKY130 PDKs                │
├─────────────────────────────────────────────────┤
│          Host-only (optional)                    │
│  Quartus Lite │ Vivado │ Custom PDK libraries    │
└─────────────────────────────────────────────────┘
```

## Tapeout Options

| Option | PDK | Cost | Timeline |
|--------|-----|------|----------|
| [Efabless chipIgnite](https://efabless.com/chipignite) | GF180MCU | ~$10K | 8-10 weeks |
| [Google Open MPW](https://efabless.com/open_shuttle_program) | SKY130 | Free | Apply |
| [Tiny Tapeout](https://tinytapeout.com/) | SKY130 | $100-300 | Shared area |

## License

MIT
