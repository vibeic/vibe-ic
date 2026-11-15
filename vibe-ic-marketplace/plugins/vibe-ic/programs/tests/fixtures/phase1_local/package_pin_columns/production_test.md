# Production test requirements

This revision requires production test by full scan of all functional flip-flops.
Provide one serial scan chain. Determine its length from the implemented design.

The test interface adds three dedicated pins. `scan_enable` is an active-high
input, `scan_in` is a serial input, and `scan_out` is a serial output. Use the
functional `clk` pin as the scan shift and capture clock. Shift on rising edges.
During scan shifting, hold the active-high functional reset `rst` at 0.

## Chip test pads and package pins

The chip bonds each dedicated scan pin to its own signal pad and package pin.
The scan input and enable use input pads. The scan output uses an output pad
whose driver remains enabled in both functional and scan modes. Select the pad
cells from the active PDK IO library, as for the functional pins.

The following assignments extend the functional pad sides in L3 and L9.
Each signal has one bond pad. The shared `clk` pad is the only test clock pad.
The `scan_enable` pin selects scan shift mode and supplies the complete test-mode
selection interface.

| Signal | Direction | Pad side | Package pin at `size = 32` | Package pin for other sizes |
|---|---|---|---|---|
| `clk` | input | East | 1 | 1 |
| `rst` | input | South | 2 | 2 |
| `y` | input | West | 3 | 3 |
| `p` | output | West | 4 | 4 |
| `x[i]`, for each `i` from 0 through `size - 1` | input | North | `i + 5`, pins 5 through 36 | `i + 5` |
| Core and IO power | supply | Chosen with the PDK supply pads | 37 | `size + 5` |
| Core and IO ground | supply | Chosen with the PDK supply pads | 38 | `size + 6` |
| `scan_enable` | input | South | 39 | `size + 7` |
| `scan_in` | input | South | 40 | `size + 8` |
| `scan_out` | output | West | 41 | `size + 9` |

The package provides at least `size + 9` pins. Any additional package pins are
unconnected. Power and ground use the active PDK's supply names and supply-pad
connections. The bond map above assigns package pins without fixing the package
body dimensions or the order of pads within a die side.

The tester drives `clk`, `rst`, `scan_enable`, and `scan_in` through their
package pins and samples `scan_out` at its package pin. Scan shift and capture
use the clock period and external IO timing budgets already stated in L9.

## Scan operation

With `scan_enable` at 0, the chip must retain all functional behaviour, reset
behaviour and timing requirements in the other design documents. Changing
`scan_in` must not affect functional outputs or state in this mode. With
`scan_enable` at 1, rising `clk` edges shift serial data through every functional
flip-flop and expose the chain output on `scan_out`. Return to functional mode
for capture. Apply the existing functional reset before normal operation resumes.

## Fault models

Production test must generate and replay patterns for stuck-at faults,
transition faults, path-delay faults and small-delay defects. Use the implemented
timing information for the delay fault tests. Report the achieved fault coverage
and any undetected faults for each fault model. No numeric coverage requirement
is specified.
