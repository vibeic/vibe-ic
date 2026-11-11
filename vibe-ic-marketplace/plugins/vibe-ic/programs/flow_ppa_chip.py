"""Share the adopted chip boundary with the tools' native baseline flows."""
from pathlib import Path
import shutil

from flow_config import _load, build_config, _native_pdn_numbers


# The implementation knobs remain the native tool's defaults/search choices.
SHARED_INPUTS = {
    "DESIGN_NAME", "VERILOG_FILES", "FP_SIZING", "DIE_AREA", "CORE_AREA",
    "VDD_NETS", "GND_NETS", "FALLBACK_SDC", "PNR_SDC_FILE", "SIGNOFF_SDC_FILE",
    "PDN_ENABLE_PINS", "PDN_CFG", "MAGICRC", "MAGIC_EXT_USE_GDS",
    "PDN_CORE_VERTICAL_LAYER", "PDN_CORE_HORIZONTAL_LAYER",
}


def baseline_input(reference, adopted, output):
    """Copy reference inputs plus the adopted boundary, without trial overrides."""
    from flow_ppa_native import copy_project
    from flow_engine import write_json
    from vibeic_temp import relocate_project

    reference, adopted, output = [Path(path).resolve() for path in (reference, adopted, output)]
    copy_project(reference, output)
    shutil.copytree(adopted / "work/flow/chip", output / "work/flow/chip")
    write_json(output / "reports/flow_engine.json",
               {"route": _load(reference / "reports/flow_engine.json")["route"]})
    relocate_project(output, {str(reference): str(output), str(adopted): str(output)})
    return output


def baseline_config(project):
    """Keep the actual pad wrapper, placement lists, die/core and chip SDC."""
    project = Path(project)
    chip = _load(project / "work/flow/chip/config.json")
    if not chip:
        raise FileNotFoundError("Native chip baseline needs the measured work/flow/chip inputs")
    config = build_config(project, route="ic")
    config.update({key: value for key, value in chip.items()
                   if key in SHARED_INPUTS or key.startswith("PAD_")})
    # prepare() omits layers equal to the native grid layers: explicitly
    # repeating them asks pdngen to add the same connection twice.
    for axis in ("VERTICAL", "HORIZONTAL"):
        key = "PDN_CORE_" + axis + "_LAYER"
        if key not in chip:
            config.pop(key, None)
    return _native_pdn_numbers(config)


def orfs_inputs(config, directory):
    """Use ORFS's chip hooks with the PDK/native Chip pad and PDN scripts."""
    from librelane.common import Toolbox, TclUtils, get_script_dir
    from librelane.steps.tclstep import TclStep

    directory = Path(directory)
    scripts = Path(get_script_dir())
    settings = directory / "chip-settings.tcl"
    environment = {key: value for key, value in config.items() if value is not None
                   and (key.startswith(("PAD_", "PDN_", "SCL_")) or key in {
                       "DIE_AREA", "CORE_AREA", "VDD_NETS", "GND_NETS", "VDD_PIN", "GND_PIN",
                       "CLOCK_PORT", "CLOCK_PERIOD", "IO_DELAY_CONSTRAINT", "TIME_DERATING_CONSTRAINT",
                       "MAX_FANOUT_CONSTRAINT", "MAX_TRANSITION_CONSTRAINT", "OUTPUT_CAP_LOAD",
                       "CLOCK_UNCERTAINTY_CONSTRAINT", "CLOCK_TRANSITION_CONSTRAINT",
                       "SYNTH_DRIVING_CELL", "SYNTH_CLK_DRIVING_CELL"})}
    environment.update(SCRIPTS_DIR=str(scripts), _TCL_ENV_IN=str(settings))
    sdc = config.get("SIGNOFF_SDC_FILE") or config.get("PNR_SDC_FILE")
    if sdc:
        environment["_SDC_IN"] = str(sdc)
    settings.write_text("".join(f"set ::env({key}) {TclUtils.escape(TclStep.value_to_tcl(value))}\n"
                                for key, value in environment.items()))
    operations = {
        "global-connect": "source $::env(SCRIPTS_DIR)/openroad/common/set_global_connections.tcl\nset_global_connections\n",
        "footprint": """if {[info exists ::env(PAD_FAKE_SITES)]} {
    dict for {name size} $::env(PAD_FAKE_SITES) {
        make_fake_io_site -name $name -width [lindex $size 0] -height [lindex $size 1]
    }
}
""" + "source " + TclUtils.escape(str(config.get("PAD_CFG") or scripts / "openroad/common/pad_cfg.tcl")) + "\n",
        "pdn": "source $::env(SCRIPTS_DIR)/openroad/common/io.tcl\nread_pdn_cfg\n",
        "shared-sdc": "source $::env(SCRIPTS_DIR)/openroad/common/io.tcl\nread_current_sdc\n",
    }
    for name, operation in operations.items():
        (directory / (name + ".tcl")).write_text(
            "set _orfs_scripts_dir $::env(SCRIPTS_DIR)\nsource " + TclUtils.escape(str(settings)) +
            "\nnamespace eval ::librelane_chip {\n"
            "source $::env(SCRIPTS_DIR)/openroad/common/set_power_nets.tcl\n" + operation +
            "}\nset ::env(SCRIPTS_DIR) $_orfs_scripts_dir\n")
    toolbox = Toolbox(str(directory / "tool_tmp"))
    pad_config = config
    timing = {}
    if str(config["PDK"]).startswith("gf180mcu"):
        # The shipped ORFS gf180 platform searches BC (ff), including its
        # native via resistance/voltage. Use the declared PDK's timing views
        # in optimization as well as signoff, including its fanout model.
        for native_corner, process in (("BC", "ff"), ("TC", "tt"), ("WC", "ss")):
            corner = next(corner for corner in config["STA_CORNERS"]
                          if corner.startswith("nom_" + process + "_"))
            view_config = {**config, "DEFAULT_CORNER": corner}
            timing[native_corner + "_LIB_FILES"] = " ".join(
                map(str, toolbox.filter_views(view_config, config["LIB"])))
            if native_corner == "BC":
                pad_config = view_config
    # ORFS carries serialized SDC between stages. Refresh the shared input
    # after cells are inserted so its pin collections also constrain those
    # cells before later repair and scoring, just as fresh signoff does.
    refresh = {key: str(directory / "shared-sdc.tcl") for key in (
        "POST_CTS_TCL", "POST_GLOBAL_ROUTE_TCL", "PRE_FINAL_REPORT_TCL")} if sdc else {}
    return {"FOOTPRINT_TCL": str(directory / "footprint.tcl"),
            "GLOBAL_CONNECT_TCL": str(directory / "global-connect.tcl"),
            "PDN_TCL": str(directory / "pdn.tcl"),
            "ADDITIONAL_LEFS": " ".join(map(str, config.get("PAD_LEFS") or [])),
            "ADDITIONAL_GDS": " ".join(map(str, config.get("PAD_GDS") or [])),
            "ADDITIONAL_LIBS": " ".join(map(str, toolbox.filter_views(pad_config, config["PAD_LIBS"]))),
            **timing, **refresh}
