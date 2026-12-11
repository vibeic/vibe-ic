"""Native calibration of the liberty_equivalent IO-cell aggressor against the transistor-level aggressor (Step 70 decision tier,
REF-B numerics, same victim and wire; each deck aligned by its own probe). Retained prepared rounds of Subservient IC (sky130A) and
PWM4 IC (gf180mcuD), plugin head 36a6903a2 on main v1.49.53, image 0.5.28. Levels are the receiver's distance from the held rail (V).
Rows whose transistor deck never converged have no `transistor_v`; the equivalent level is then only recorded."""
CALIBRATION = [
    {"pdk": "sky130A", "round": "subservient-ic ff_n40C", "case": 976, "net": "_0501_ held low", "margin_v": 0.39, "screen_v": 0.2558,
     "transistor_v": 0.032338632, "equivalent_v": 0.032250595, "equivalent_a_alignment_v": 0.032089638, "edge_s": 1.86694e-10, "ohm": 829.083},
    {"pdk": "gf180mcuD", "round": "pwm4-ic corner 0", "case": 263, "net": "_0145_ held high", "margin_v": 2.45, "screen_v": 0.6754,
     "transistor_v": 0.3262668, "equivalent_v": 0.3150635, "equivalent_a_alignment_v": 0.2769398, "edge_s": 1.28931e-10, "ohm": 1395.63},
    {"pdk": "gf180mcuD", "round": "pwm4-ic corner 0", "case": 631, "net": "_0339_ held low", "margin_v": 1.73, "screen_v": 0.415,
     "transistor_v": 0.10741641, "equivalent_v": 0.10467537, "equivalent_a_alignment_v": 0.10052237},
    {"pdk": "sky130A", "round": "subservient-ic ff_n40C", "case": 1420, "net": "net67 held low", "margin_v": 0.39, "screen_v": 0.166,
     "transistor_v": None, "equivalent_v": 0.079004777},
    {"pdk": "sky130A", "round": "subservient-ic ff_n40C", "case": 956, "net": "_0491_ held low", "margin_v": 0.39, "screen_v": 0.160,
     "transistor_v": None, "equivalent_v": 0.09315258},
    {"pdk": "sky130A", "round": "subservient-ic ff_n40C", "case": 36, "net": "_0018_ held low", "margin_v": 0.39, "screen_v": 0.146,
     "transistor_v": None, "equivalent_v": 0.004713764},
    {"pdk": "sky130A", "round": "subservient-ic ff_n40C", "case": 4, "net": "_0002_ held low", "margin_v": 0.39, "screen_v": 0.135,
     "transistor_v": None, "equivalent_v": 0.030762078},
]
