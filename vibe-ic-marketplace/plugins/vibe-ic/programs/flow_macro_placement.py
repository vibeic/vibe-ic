"""Native macro-placement selection; the reference placer remains the default."""
SETTING = "VIBEIC_RTLMP_MACRO_PLACEMENT"
REFERENCE_STEP = "Odb.ManualMacroPlacement"
RTLMP_STEP = "Vibeic.RTLMacroPlacement"


def selected_step(name, config):
    return RTLMP_STEP if name == REFERENCE_STEP and config.get(SETTING, False) else name
