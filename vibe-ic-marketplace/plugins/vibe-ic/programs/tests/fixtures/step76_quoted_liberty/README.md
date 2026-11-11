The Liberty fixture contains the original library preamble and the complete
`sky130_fd_sc_hd__buf_2` cell block from the installed SKY130 SS 100 C, 1.60 V
Liberty in image 0.4.77. The source file SHA256 is
`9b24f0db3967ac67b4cae1f74bb480fd47922d18d0ed577e3c121739b412c361`.
Only the other cell blocks were omitted. The retained source copyright is in
the fixture preamble.

The original cell has quoted cell/pin names, directions and timing sense.
Its waveform attributes are at cell scope; its input pin has no optional
driver-waveform binding. OpenSTA therefore selects its native default ramp.
Tests that add an explicit pin binding are own positive controls; they do not
alter the installed PDK or the untouched-source default control.
