# PWM4 verification plan

- **Reset and release**: Assert reset with the system clock stopped, wait 40 ns and expect all outputs low. Release reset under the timing above, run the system clock and expect outputs to remain low without writes.
- **Four independent channels**: Configure distinct period/duty pairs through complete SPI frames, enable all channels and check each output's high count and period over repeated complete cycles.
- **Boundary adoption**: While a channel is running, change duty and period through SPI. Expect the old pulse and period to finish and the new configuration to start at a period boundary. Change enable in a running period and expect boundary adoption.
- **Register isolation and malformed transfers**: Write each channel independently. Issue read-bit-clear commands, unmapped addresses, short frames and overlong frames. Expect existing waveforms to remain unchanged.
- **Numeric boundaries**: Exercise period 0, 1, 2 and 65535; duty 0, 1, period-1, period and 65535; all enable masks; and deterministic varied 16-bit period/duty payloads. Check all four outputs against the specified count rule.
- **Reset during traffic**: Assert reset while PWM is active and during a partial SPI frame. Expect settled outputs low, no retained configuration after release and correct acceptance of the next complete frame.

## Directed timing transactions

Each case below exercises one timing-relevant transaction once with short stimulus. They are the cases the SDF-annotated gate-level simulation runs at every corner; the scenarios above stay in the suite unchanged. The test program of each case is delivered in `verification/tb/<case name>.v`.

- **Directed reset release**: Drive rst_n low for 80 ns with CS high and SCLK low, release it halfway between rising clk edges and run 8 clk cycles without writes; expect pwm_out == 0 and spi_miso == 0 at 40 ns, at 80 ns and at every falling clk edge after release.
- **Directed register writes and PWM edges**: Write period 3, 4, 5, 6 to addresses 0x00 to 0x03 and duty 1, 2, 3, 4 to addresses 0x04 to 0x07 in complete 24-bit frames at 1 MHz, then write 0x000F to address 0x08; expect pwm_out == 0 before the enable write and afterwards pwm_out[n] high for exactly n+1 of every n+3 clk cycles over two periods on each channel n.
- **Directed asynchronous reset**: Write period 4 and duty 2 to channel 0, enable it, then drive rst_n low 13 ns after a rising clk edge for at least 80 ns and release it halfway between rising clk edges; expect pwm_out[0] high for 4 of 8 clk cycles before reset, pwm_out == 0 at 40 ns after reset and at each of 12 falling clk edges after release.
