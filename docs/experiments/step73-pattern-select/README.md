# Step 73 LOC pattern selection experiment

This is the source snapshot of the completed queue experiment
`pwm4-sdd-logic-compact-22b2a72e-r2-i0516-cx`. It runs in its historical queue
packet with the retained serial STIL, the native cut and flatten flow from
`22b2a72e`, and image `0.5.16`. The packet's `inputs.sha256` binds the inputs
and snapshot. The Python source SHA-256 is
`dabf7bb54b2d82fd64c65cd3a4a97348fa0a2aeaeaeee783399a7d8e7175f3a4`.

The experiment builds the logic transition fault detection matrix with a packed
two-frame zero-delay LOC simulation. It injects the old value at the target stem
in frame two and checks capture D and primary outputs. Reverse-order pruning and
greedy selection with reverse pruning each preserve the union of the detected
(net, polarity) pairs. It records the smaller subset in original pattern order.

`reports/cover-6705.json` records the measured subset and
`reports/logic-inputs.json` binds the circuit, STIL, and Liberty inputs. The
subset size is a feasible result with no optimality certificate. Timed SDD
grading is outside the experiment's scope. No production entry point imports
this source.
