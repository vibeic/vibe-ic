from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import zlib
from pathlib import Path

from librelane.state import DesignFormat, State
from librelane.steps import Step, StepError, StepException
from librelane.steps.magic import DRC as MagicDRC


def timing_folder(state):
    sdfs = state.get(DesignFormat.SDF) or {}
    paths = list(sdfs.values()) if isinstance(sdfs, dict) else [sdfs]
    folders = {Path(str(path)).parent.parent for path in paths}
    if len(folders) != 1:
        raise StepException("NOT_MEASURED: native post-route timing output is missing or ambiguous")
    return folders.pop()


def completed(process, name):
    if process is None:
        raise StepException(f"NOT_MEASURED: native {name} executable is unavailable")
    if process.returncode:
        raise StepError(f"Native {name} exited with code {process.returncode}")
    return process


@Step.factory.register()
class SpiceCorrelation(Step):
    id = "VibeIC.SpiceCorrelation"
    name = "Native extracted path SPICE correlation"
    inputs = [DesignFormat.NETLIST, DesignFormat.SDC, DesignFormat.SPEF, DesignFormat.SDF]
    outputs = []

    def run(self, state_in, **kwargs):
        from path_spice_tool import run_case_correlation
        from librelane_contract import Refusal

        try:
            result = run_case_correlation(Path(self.config["DESIGN_DIR"]),
                os.environ.get("VIBEIC_EDA_IMAGE", ""), Path(str(self.config["PDK_ROOT"])),
                self.config["PDK"], sta_step_dir=timing_folder(state_in))
        except (Refusal, RuntimeError) as exc:
            raise StepException(f"NOT_MEASURED: {exc}") from exc
        (Path(self.step_dir) / "spice_correlation.json").write_text(json.dumps(result, indent=2) + "\n")
        rows = result.get("paths", [])
        if result.get("sta_rc") not in (None, 0) or any(
                row.get("sim_rc", row.get("simulator_execution", {}).get("rc")) not in (None, 0)
                for row in rows):
            raise StepError("Native SPICE correlation tool failed; see spice_correlation.json")
        metrics = {"spice_correlation_paths_sampled": len(rows),
                   "spice_correlation_corners": len(result.get("corners", [])),
                   "missing_document_targets": result.get("missing_document_targets", [])}
        failures = sum(row.get("setup_verdict") == "FAIL" for row in rows)
        if failures or result.get("verdict") == "PASS":
            metrics["spice_setup_violations"] = failures
        errors = [abs(row['error_pct']) for row in rows if row.get('error_pct') is not None]
        if errors:
            metrics['spice_correlation_max_error_pct'] = max(errors)
        return {}, metrics


@Step.factory.register()
class ElectricalRules(Step):
    id = "VibeIC.ElectricalRules"
    name = "Native PDK CVC electrical rules"
    inputs = [DesignFormat.SPICE, DesignFormat.NETLIST]
    outputs = []

    def run(self, state_in, **kwargs):
        from flow_native_adapters import Commands
        from flow109_final_perc import _parse_native_cvc_report
        from _cvc_pdk import assemble_cdl, normalize_cdl, power_setup

        root = Path(self.step_dir).resolve()
        pdk = Path(str(self.config["PDK_ROOT"])) / self.config["PDK"]
        recipe = pdk / "libs.tech/librelane/cvc"
        library = self.config["STD_CELL_LIBRARY"]
        cdl = pdk / f"libs.ref/{library}/cdl/{library}.cdl"
        materials = [recipe / name for name in ("cvcrc", "models", "cdl.awk", "power.awk")]
        if any(not path.is_file() for path in [*materials, cdl]):
            raise StepException("NOT_MEASURED: selected PDK CVC recipe or standard-cell CDL is unavailable")
        power = self.config.get("VDD_NETS") or [self.config["VDD_PIN"]]
        ground = self.config.get("GND_NETS") or [self.config["GND_PIN"]]
        commands = Commands(root)
        cleaned = completed(commands.run(["awk", "-f", recipe / "cdl.awk", state_in[DesignFormat.SPICE]]), "CDL conversion")
        models = (recipe / "models").read_text()
        netlist = assemble_cdl(cleaned.stdout, self.config, pdk, models, state_in[DesignFormat.SPICE])
        netlist, models = normalize_cdl(netlist, pdk, models)
        (root / "design.cdl").write_text(netlist)
        (root / "models").write_text(models)
        supplies = completed(commands.run(["awk", "-v", f"vdd={power[0]}", "-v", f"gnd={ground[0]}",
            "-f", recipe / "power.awk", state_in[DesignFormat.NETLIST]]), "CVC power declaration")
        try:
            (root / "top.power").write_text(power_setup(supplies.stdout, self.config, netlist))
        except (ValueError, RuntimeError) as exc:
            raise StepException(f"NOT_MEASURED: PDK CVC power setup: {exc}") from exc
        top = self.config["DESIGN_NAME"]
        text = (recipe / "cvcrc").read_text()
        for old, new in (("$CVC_SCRIPTS_DIR/models", root / "models"),
                         ("$signoff_tmpfiles/$DESIGN_NAME.cdl", root / "design.cdl"),
                         ("$signoff_tmpfiles/$CVC_TOP.power", root / "top.power"),
                         ("$signoff_reports/$CVC_TOP.rpt", root / "report.rpt"),
                         ("$DESIGN_NAME", top)):
            text = text.replace(old, str(new))
        config = root / "cvcrc"
        config.write_text(text)
        completed(commands.run(["cvc_rv", config]), "CVC")
        report = root / "report.rpt"
        parsed = _parse_native_cvc_report(report.read_text() if report.is_file() else "")
        (root / "cvc.json").write_text(json.dumps(parsed, indent=2) + "\n")
        metrics = {}
        total = parsed["counts"].get("Total")
        if parsed["result"] in {"PASS", "FAIL"} or total:
            metrics["cvc_electrical_errors"] = total
        for name in ("instances", "nets", "devices"):
            if parsed[name] is not None:
                metrics[f"cvc_{name}"] = parsed[name]
        if parsed["result"] in {"PASS", "FAIL"}:
            metrics.update(declared_max_supply_overvoltage(root, text, commands, self.config.get("DESIGN_DIR"),
                                                           pdk_name=self.config.get("PDK")))
        return {}, metrics


def overvoltage_errors(text):
    """Native CVC over-voltage error blocks: device, model, check, rating and terminal voltages."""
    found = []
    for block in text.split("\n\n"):
        lines = block.strip().splitlines()
        if len(lines) < 2 or not lines[0].startswith("Overvoltage Error:"):
            continue
        check, _, rating = lines[0].removeprefix("Overvoltage Error:").rpartition(":")
        device = lines[1].split()
        terminals, current = {}, None
        for line in lines[2:]:
            if line[:2] in ("G:", "S:", "D:", "B:"):
                current = line[0]
                terminals[current] = {"net": line[2:].strip()}
            elif current and line.strip().startswith(("Min:", "Max:")):
                key, value = line.strip().split(":", 1)
                terminals[current][key.lower()] = value.split()[0] if value.split() else None
        found.append({"check": check.strip(), "rating": rating.strip(), "device": device[0],
                      "model": device[2] if len(device) > 2 else None, "terminals": terminals})
    return found


_OVERVOLTAGE = ("Overvoltage-VBG", "Overvoltage-VBS", "Overvoltage-VDS", "Overvoltage-VGS")


def used_models(text):
    """Native CVC ModelList: each model with devices in the design, its device kind and voltage ratings."""
    models = {}
    for match in re.finditer(r"^\s*Model>\s+(\S+)\s+(\d+)\s+(\w)->(\w+)\s+Parameters>(.*)$", text, re.M):
        if int(match[2]):
            models[match[1]] = {"devices": int(match[2]), "kind": match[4],
                                "ratings": sorted(set(re.findall(r"\b(Vgs|Vds|Vbg|Vbs)=", match[5])))}
    return models


def overvoltage_coverage(parsed, text):
    """(errors, None) when every transistor in the design is rated and judged; (None, reason) otherwise.

    Scope: MOS transistors (CVC M devices). A transistor model without a rating, a CVC model
    error or a missing over-voltage count makes a zero meaningless. Used devices of other kinds
    without a rating are listed as not judged."""
    if missing := [name for name in _OVERVOLTAGE if name not in parsed["counts"]]:
        return None, f"CVC report has no {', '.join(missing)} count"
    total = sum(parsed["counts"][name] for name in _OVERVOLTAGE)
    if total:
        return total, None  # a device beyond its rating is an error whatever else is unrated
    models = used_models(text)
    transistors = {name: item for name, item in models.items() if item["kind"] in ("nmos", "pmos")}
    unrated = sorted(name for name, item in transistors.items() if not item["ratings"])
    if "Model errors" not in parsed["counts"]:
        return None, "CVC report has no Model errors count"
    if parsed["counts"]["Model errors"] != 0:
        return None, f"CVC reported {parsed['counts']['Model errors']} model error(s)"
    if not transistors:
        return None, "the CVC model list shows no MOS transistor in the design"
    if unrated:
        return None, f"transistor model(s) without a CVC voltage rating: {', '.join(unrated)}"
    return 0, None


def declared_max_supply_overvoltage(root, cvcrc, commands, project, pdk_name=None):
    """Rerun the same native CVC deck with each rail at its declared maximum.

    The table is the PDK's own, with the core devices' ratings raised to the operating range the PDK documents
    (documented_operating_ratings); the nominal run keeps the PDK table unchanged."""
    import gzip
    from flow109_final_perc import _parse_native_cvc_report
    from signoff_inputs import declared_supply_maxima

    record_path = root / "cvc_declared_max_supply.json"
    power = (root / "top.power").read_text()
    rails = {words[0]: float(words[2]) for line in power.splitlines()
             if len(words := line.split()) == 3 and words[1] == "power" and float(words[2]) > 0}
    maxima, record = declared_supply_maxima(project, rails)
    if maxima is None:
        record_path.write_text(json.dumps(record, indent=2) + "\n")
        return {}
    lines = []
    for line in power.splitlines():
        words = line.split()
        lines.append(f"{words[0]} power {maxima[words[0]]}" if words[:1] and words[0] in maxima
                     and len(words) == 3 and words[1] == "power" else line)
    (root / "top.declared_max.power").write_text("\n".join(lines) + "\n")
    report = root / "report.declared_max.rpt"
    report.unlink(missing_ok=True)
    Path(f"{report}.error.gz").unlink(missing_ok=True)
    config = root / "cvcrc.declared_max"
    from _cvc_pdk import documented_operating_ratings
    deck = cvcrc.replace(str(root / "top.power"), str(root / "top.declared_max.power")).replace(str(root / "report.rpt"), str(report))
    models, documented = documented_operating_ratings(
        (root / "models").read_text() if (root / "models").is_file() else "", pdk_name)
    record["documented_ratings"] = documented
    if documented:
        (root / "models.declared_max").write_text(models)
        deck = deck.replace(str(root / "models"), str(root / "models.declared_max"))
    config.write_text(deck)
    try:
        completed(commands.run(["cvc_rv", config]), "CVC at the declared maximum supply")
    except (StepError, StepException) as exc:
        # The nominal CVC verdict stands; this added measurement records its own tool failure.
        record_path.write_text(json.dumps({**record, "not_measured": str(exc)}, indent=2) + "\n")
        return {}
    errors = Path(f"{report}.error.gz")
    try:
        text = report.read_text() if report.is_file() else ""
        listed = overvoltage_errors(gzip.open(errors, "rt").read()) if errors.is_file() else []
    except (OSError, EOFError, zlib.error, ValueError, IndexError) as exc:
        # The nominal CVC verdict stands; this added measurement records its unreadable output.
        record_path.write_text(json.dumps({**record, "not_measured": f"CVC output at the declared maximum "
                                           f"is unreadable: {type(exc).__name__}: {exc}"}, indent=2) + "\n")
        return {}
    parsed = _parse_native_cvc_report(text)
    models = used_models(text)
    record.update(declared_max_rails=maxima, result=parsed["result"], counts=parsed["counts"],
                  judged_transistor_models={n: m for n, m in models.items() if m["kind"] in ("nmos", "pmos")},
                  not_judged_unrated_models={n: m for n, m in models.items()
                                             if m["kind"] not in ("nmos", "pmos") and not m["ratings"]},
                  overvoltage=listed)
    if parsed["result"] not in {"PASS", "FAIL"}:
        record["not_measured"] = parsed.get("note") or "CVC did not complete at the declared maximum"
        record_path.write_text(json.dumps(record, indent=2) + "\n")
        return {}
    count, reason = overvoltage_coverage(parsed, text)
    if count is None:
        record["not_measured"] = reason
    record_path.write_text(json.dumps(record, indent=2) + "\n")
    return {} if count is None else {"cvc_overvoltage_errors_at_declared_max_supply": count}


@Step.factory.register()
class EsdTopology(Step):
    id = "VibeIC.EsdTopology"
    name = "Native IO-library ESD topology"
    inputs = [DesignFormat.SPICE]
    outputs = []

    def run(self, state_in, **kwargs):
        from flow_native_adapters import Commands
        from _klayout_launch import find_engine

        root = Path(self.step_dir).resolve()
        libraries = list(dict.fromkeys(map(str, [
            *(self.config.get("PAD_CDLS") or []),
            *(self.config.get("PAD_SPICE_MODELS") or []),
        ])))
        profiles = {profile for profile in ("gf180mcu_fd_io", "sky130_fd_io", "sg13g2_io")
                    if any(profile in path.lower() for path in libraries)}
        if len(profiles) != 1:
            raise StepException("NOT_MEASURED: ESD topology needs one supported IO library in PAD_CDLS/PAD_SPICE_MODELS")
        engine = find_engine("perc_esd", "esd_topology.py")
        if engine is None:
            raise StepException("NOT_MEASURED: the native KLayout ESD topology engine is unavailable")
        supplies = root / "esd_supplies.json"
        supplies.write_text(json.dumps({
            "power": self.config.get("VDD_NETS") or [self.config["VDD_PIN"]],
            "ground": self.config.get("GND_NETS") or [self.config["GND_PIN"]],
        }, indent=2) + "\n")
        report = root / "esd_topology.json"
        report.unlink(missing_ok=True)
        process = Commands(root).run([
            "env", f"PE_NETLIST={state_in[DesignFormat.SPICE]}",
            f"PE_CELL={self.config['DESIGN_NAME']}", f"PE_PROFILE={profiles.pop()}",
            f"PE_SUPPLIES={supplies}", f"PE_LIBS={os.pathsep.join(libraries)}",
            f"PE_OUT={report}", "klayout", "-b", "-r", engine,
        ])
        if process is None or process.returncode != 0:
            raise StepException("NOT_MEASURED: native KLayout ESD topology did not complete; see command_1.log")
        try:
            measured = json.loads(report.read_text())
        except (OSError, ValueError) as exc:
            raise StepException(f"NOT_MEASURED: KLayout ESD topology left no readable report: {exc}") from exc
        count = measured.get("violations")
        if (measured.get("verdict") not in {"PASS", "FAIL"} or measured.get("errors")
                or type(count) is not int or count < 0
                or (measured["verdict"] == "PASS") != (count == 0)):
            raise StepException(f"NOT_MEASURED: KLayout ESD topology did not complete: {measured}")
        return {}, {"final_esd_topology_errors": count}


SHADOW_RCX_ZERO_REPORT = "glitch_noise_shadow_rcx_zero.json"


@Step.factory.register()
class GlitchNoise(Step):
    id = "VibeIC.GlitchNoise"
    name = "Native static glitch noise on quiet victims"

    def __init__(self, config=None, *args, **kwargs):
        super().__init__(config, *args, **kwargs)
        self.rcx_config = config if config is not None else self.config

    inputs = [DesignFormat.SPEF]
    outputs = []

    def run(self, state_in, **kwargs):
        try:
            directory = os.environ.get("VIBEIC_GLITCH_SHARDS")
            previous = os.environ.get("VIBEIC_GLITCH_REJUDGE")
            if previous:
                # The public entry builds each child afresh. Never load an earlier
                # layout as its preparation, even if a shard directory was inherited.
                directory = tempfile.mkdtemp(prefix="shards-", dir=self.step_dir)
            if directory:
                from glitch_shards import GlitchShards, IncompleteRound
                current = GlitchShards(directory)
                if not current.prepared.is_file():
                    # Phase A of a sharded Step 70: prepare into the shard directory (as `glitch_shards prepare`),
                    # lay out the tier-2 round, simulate nothing; the shards and the official run come after.
                    try:
                        return self.measure(state_in, shard_directory=directory)
                    except IncompleteRound as exc:
                        source = Path(previous) / self.config["DESIGN_NAME"] if previous else None
                        if source is None or not (source / "prepared.pickle.gz").is_file():
                            raise StepException(f"NOT_MEASURED: glitch_shards_prepared: {exc}") from exc
                        current.rejudge(source)
            return self.measure(state_in, shard_directory=directory, complete_missing=True)
        except StepException:
            raise
        except Exception as exc:  # an analysis defect leaves glitch unmeasured, not the SI timer
            raise StepException(f"NOT_MEASURED: glitch analysis did not complete: {exc!r}") from exc

    def prepare(self, state_in, root, decks, deck_run):
        from concurrent.futures import ThreadPoolExecutor
        import time
        from flow_native_adapters import Commands
        import glitch_noise as glitch

        started = time.monotonic()
        spefs = state_in.get(DesignFormat.SPEF)
        if not isinstance(spefs, dict) or not spefs:
            raise StepException("NOT_MEASURED: the step has no extracted SPEF with coupling capacitance")
        parsed, report = {}, {"assumptions": glitch.ASSUMPTIONS, "corners": {}}
        default = self.config["DEFAULT_CORNER"]
        # The standard cells' SPICE: the deck and characterisation views of the core logic.
        cells = list(dict.fromkeys(map(str, self.config.get("CELL_SPICE_MODELS") or [])))
        tech = Path(str(self.config["PDK_ROOT"])) / self.config["PDK"] / "libs.tech/ngspice"
        netlist, sdc = state_in.get(DesignFormat.NETLIST), state_in.get(DesignFormat.SDC)
        # Scope is decided first, from pad identity: the cells of the PDK's IO pad library and
        # LEF macros. Victims only they receive are observed; everything else is the judged core.
        pad_libs = {str(p) for paths in (self.config.get("PAD_LIBS") or {}).values() for p in paths}
        pads = set(self.config.get("PAD_CORNER") or []) | set(self.config.get("PAD_FILLERS") or [])
        for lef in self.config.get("PAD_LEFS") or []:
            try:
                pads |= set(re.findall(r"^\s*MACRO\s+(\S+)", Path(str(lef)).read_text(errors="replace"), re.M))
            except OSError:
                pass
        # A design that places IO cells also gets the PDK's IO-cell SPICE, so an IO cell that drives a core
        # net is its transistor circuit in the deck (the distributed deck has no other model for it).
        if pads and netlist and re.search(r"(?<![\w$])(?:" + "|".join(map(re.escape, sorted(pads))) + r")(?![\w$])",
                                          Path(str(netlist)).read_text(errors="replace")):
            cells += [p for p in dict.fromkeys(map(str, self.config.get("PAD_SPICE_MODELS") or []))
                      if p.endswith((".spice", ".sp")) and p not in cells]
            # A pad cell whose only transistor view is a PDK CDL (sky130's gpiov2 pad) joins as its own block.
            cdls = [p for p in dict.fromkeys(map(str, self.config.get("PAD_SPICE_MODELS") or []))
                    if p.endswith(".cdl")]
            pad_cdl = glitch.pad_cdl_cells(cdls, cells, Path(str(netlist)).read_text(errors="replace")) if cdls else ""
            if pad_cdl:
                (Path(root) / "pad_cdl_cells.spice").write_text(pad_cdl)
                cells.append(str(Path(root) / "pad_cdl_cells.spice"))
        from sdc_environment import glitch_input_driver
        input_driver = glitch_input_driver(getattr(self, "rcx_config", self.config), root)
        design, design_note = design_margin(self.config.get("DESIGN_DIR"))
        report["design_margin"] = {"value": design, "note": design_note}

        extra = {}
        if design_note.startswith("conflicting"):
            extra["design_margin_conflict"] = 1
        connections = glitch.macro_connections(self.config.get("MACROS"), root, Commands(root).run)
        groups, spef_paths = {}, {}
        corners = list(self.config["STA_CORNERS"])
        for position, corner in enumerate(corners):
            _, libs, _, _ = self.toolbox.get_timing_files_categorized(self.config, corner)
            views = self.toolbox.filter_views(self.config, spefs, corner)
            if not libs or not views:
                raise StepException(f"NOT_MEASURED: corner {corner} has no Liberty or SPEF view")
            spef_paths[corner] = views[0]
            for path in libs:
                if str(path) not in parsed:
                    parsed[str(path)] = glitch.read_liberty(path)
            try:
                glitch.core_supply([parsed[str(path)] for path in libs])
            except ValueError as exc:
                raise StepException(f"NOT_MEASURED: corner {corner}: {exc}") from exc
            groups.setdefault(tuple(map(str, libs)), []).append((position, corner))

        def analyze_group(item):
            index, (key, members) = item
            libraries = [parsed[path] for path in key]
            corner_pads = frozenset(pads | {name for lib in libraries if lib["path"] in pad_libs
                                            for name in lib["cells"]})
            characterization, measured = None, None
            cell_dc_seconds = 0.0
            if cells and tech.is_dir():
                measure = glitch.characterizer(libraries, cells, tech, self.config["VDD_PIN"],
                                               self.config["GND_PIN"], root / "pdk_dc" / str(index),
                                               deck_run, workers)

                def characterization(receivers, drivers):
                    # Match the serial run: the first corner using this Liberty set supplies
                    # the receiver/driver requests, even when another corner would finish first.
                    nonlocal measured, cell_dc_seconds
                    if measured is None:
                        began = time.monotonic()
                        measured = measure(receivers, drivers)
                        cell_dc_seconds = time.monotonic() - began
                    return measured

            # Receiver capacitance (glitch.receiver_capacitance): a second OpenSTA run per corner reads Liberty
            # copies that state the measured minimum of every input pin on a switching core net. Its steeper
            # edges are an extra condition on the tier-1 and tier-1.5 bounds and its windows can only add legal
            # decision samples (slews["_measured"]); everything else stays on the Liberty run. Without it (nothing
            # measured, a pin not written, the run failed) the step is the Liberty run alone, and the detail says why.
            # Keep the original IO-only STA in mixed designs. Pin minima alone do not order STA slews.
            io_libs = measured_libs = None
            if cells and tech.is_dir():
                libraries[0] = {**libraries[0], "receiver_capacitance": {}}
                try:
                    power, ground = self.config["VDD_PIN"], self.config["GND_PIN"]
                    pins = glitch.switching_receiver_pins(glitch.read_spef(spef_paths[members[0][1]]), libraries)
                    views = root / "pdk_dc" / str(index)
                    cells_path, models_path, _ = (glitch.spice_views(libraries, cells, tech, power, ground, views)
                                                  if pins else (None, None, None))
                    caps = {} if not pins else glitch.receiver_capacitance(
                        libraries, cells_path, models_path,
                        glitch.cell_devices(Path(cells_path).read_text(), power, ground),
                        pins, power, ground, root / "receiver_cap" / str(index), deck_run, workers)
                    libraries[0]["receiver_capacitance"] = caps
                    report.setdefault("receiver_capacitance", {}).update(
                        {f"{key[0]}|{c}/{p}": v for (c, p), v in caps.items()})
                    unmeasured = sorted(f"{c}/{p}" for c, p in set(pins) - set(caps))
                    if unmeasured:
                        report.setdefault("receiver_capacitance_unmeasured", {})[key[0]] = unmeasured
                    problem = None
                    if caps:
                        io_caps = {k: v["min_f"] for k, v in caps.items() if k[0] in corner_pads}
                        if io_caps and len(io_caps) < len(caps):
                            io_libs, io_problem = glitch.receiver_libraries(
                                libraries, key, io_caps, root / "receiver_cap_io" / str(index))
                            if io_problem:
                                report.setdefault("receiver_capacitance_fallback", {})[key[0] + "|io"] = io_problem
                        measured_libs, problem = glitch.receiver_libraries(libraries, key,
                                                                           {k: v["min_f"] for k, v in caps.items()},
                                                                           root / "receiver_cap" / str(index))
                    elif pins:
                        problem = "no IO-cell input pin was measured"
                    if problem:
                        report.setdefault("receiver_capacitance_fallback", {})[key[0]] = problem
                except Exception as exc:  # the Liberty run alone
                    measured_libs = None
                    report.setdefault("receiver_capacitance_fallback", {})[key[0]] = repr(exc)

            results, timing = {}, {}
            for position, corner in members:
                directory = root / corner
                directory.mkdir(parents=True, exist_ok=True)
                run = Commands(directory).run
                path = spef_paths[corner]
                cell_dc_seconds = 0.0
                began = time.monotonic()
                slews = None
                if netlist:
                    slews = glitch.sta_slews(key, str(netlist), str(sdc) if sdc else None, str(path),
                                             self.config["DESIGN_NAME"], libraries[0]["time_s"],
                                             run, directory)
                    for paths, field, name in ((io_libs, "_io_measured", "receiver_cap_io_sta"),
                                               (measured_libs, "_measured", "receiver_cap_sta")):
                        if not paths or not slews:
                            continue
                        folder = directory / name
                        folder.mkdir(parents=True, exist_ok=True)
                        measured_slews = glitch.sta_slews(
                            paths, str(netlist), str(sdc) if sdc else None, str(path),
                            self.config["DESIGN_NAME"], libraries[0]["time_s"], Commands(folder).run, folder)
                        if measured_slews:
                            slews[field] = measured_slews
                        else:
                            label = corner + ("|io" if field == "_io_measured" else "")
                            report.setdefault("receiver_capacitance_fallback", {})[label] = (
                                "the OpenSTA run with the measured IO receiver capacitances did not complete")
                    if input_driver and sdc and slews and slews.get("_ports") is not None:
                        slews["_input_driver"] = input_driver
                sta_seconds = time.monotonic() - began if netlist else None
                began = time.monotonic()
                try:
                    spef, cases, result = glitch.analyze_corner(path, libraries, run, directory,
                                                                characterization, slews, pads=corner_pads,
                                                                design=design, workers=workers,
                                                                deck_run=deck_run, connections=connections)
                except RuntimeError as exc:
                    raise StepException(f"NOT_MEASURED: {exc}") from exc
                results[position] = (corner, spef, cases, libraries, key, result, slews)
                timing[corner] = {
                    "opensta": sta_seconds, "cell_dc": cell_dc_seconds,
                    "openroad": result["stage_seconds"]["openroad"], "tighten": result["linear"]["seconds"],
                    "remaining_analysis": time.monotonic() - began - cell_dc_seconds,
                }
            return results, timing

        # Each group reserves its share of the CPU grant for DC and linear deck workers.
        # Reassemble in STA_CORNERS order so tier-2 ties and the report keep their order.
        group_workers = min(decks, max(1, len(groups)))
        workers = max(1, decks // group_workers)
        by_position, corner_seconds = {}, {}
        with ThreadPoolExecutor(max_workers=group_workers) as pool:
            for results, timing in pool.map(analyze_group, enumerate(groups.items())):
                by_position.update(results)
                corner_seconds.update(timing)
        analysed = [by_position[position] for position in range(len(corners))]
        report["stage_seconds"] = {"prestage_wall": time.monotonic() - started,
                                   "corners": {corner: corner_seconds[corner] for corner in corners}}
        return {
            "analysed": analysed, "report": report, "extra": extra, "default": default,
            "spef_paths": {corner: str(path) for corner, path in spef_paths.items()},
            "spice_available": bool(cells and tech.is_dir()),
            "settings": {"cell_sources": cells, "tech_dir": str(tech),
                         "power": self.config["VDD_PIN"], "ground": self.config["GND_PIN"],
                         "two_stage": glitch.TWO_STAGE.get(str(self.config.get("PDK")))},
        }

    def measure(self, state_in, *, judgement_shadow=None, **options):
        if judgement_shadow is None:
            judgement_shadow = os.environ.get("VIBEIC_GLITCH_JUDGEMENT_SHADOW") == "1"
        if not judgement_shadow:
            return GlitchNoise._measure(self, state_in, judgement_shadow=False, **options)
        # Every shadow working file (replay decks, its zero-threshold State, config and SPEF, its re-run)
        # lives in a temporary folder outside the row: no State, config or report lookup can find it.
        # Only the diagnostic report JSON comes back into the row, under names no lookup uses. The
        # folder is removed however the step ends.
        scratch = Path(tempfile.mkdtemp(prefix="vibeic-glitch-shadow-"))
        try:
            return GlitchNoise._measure(self, state_in, judgement_shadow=True, shadow_scratch=scratch, **options)
        finally:
            shutil.rmtree(scratch, ignore_errors=True)

    def _measure(self, state_in, *, shard_directory=None, complete_missing=False, root=None,
                 judgement_shadow=False, shadow_scratch=None, cases_by_corner=None,
                 report_name="glitch_noise.json"):
        import time
        from flow_native_adapters import Commands, container_cpus
        import glitch_deck_cache
        import glitch_noise as glitch

        started = time.monotonic()
        decks = container_cpus(thread_budget=False)  # one single-threaded ngspice per deck
        shadow_rcx = root is not None
        root = Path(self.step_dir).resolve() if root is None else root
        shadow_replays = {} if judgement_shadow else None

        def deck_run(argv, cwd):  # decks run side by side: one log folder per deck
            return Commands(Path(str(argv[-1])).parent).run(argv, cwd=cwd)

        shards = None
        if shard_directory is not None:
            from glitch_shards import GlitchShards
            shards = GlitchShards(shard_directory)
        # The stock, single-container repair loop keeps its existing scoped cache.
        deck_cache = glitch_deck_cache.for_project(self.config.get("DESIGN_DIR")) if shards is None and not shadow_rcx else None
        loaded = shards is not None and (complete_missing or shards.prepared.is_file())
        if loaded:
            prepared = shards.load()
        else:
            # Cell measurements do not depend on the route: the loop's cache, else the folder the user names.
            cell_cache = deck_cache or (None if shadow_rcx else glitch_deck_cache.named(self.config.get("DESIGN_DIR")))
            cell_run = cell_cache.runner(deck_run, glitch_deck_cache.CELL_DECKS) if cell_cache else deck_run
            prepared = GlitchNoise.prepare(self, state_in, root, decks, cell_run)
            if cell_cache is not None and cell_cache is not deck_cache:
                if cell_cache.switched_off() and cell_cache.hits:  # the self-audit differed: measure every cell
                    shutil.rmtree(root / "receiver_cap", ignore_errors=True)
                    prepared = GlitchNoise.prepare(self, state_in, root, decks, deck_run)
                    prepared["report"]["cell_decks_discarded"] = True
                prepared["report"]["cell_decks"] = cell_cache.summary(root)

        analysed, report, extra = (prepared[name] for name in ("analysed", "report", "extra"))
        default, spef_paths = prepared["default"], prepared["spef_paths"]
        settings, spice_available = prepared["settings"], prepared["spice_available"]
        cells, tech, power, ground, two_stage = (settings[name] for name in (
            "cell_sources", "tech_dir", "power", "ground", "two_stage"))
        # The route's linear peaks, by net, before any transistor deck: observation only.
        peaks = glitch.linear_peaks([(entry[0], entry[2], entry[5].get("annotation")) for entry in analysed])
        (root / "glitch_linear_peaks.json").write_text(json.dumps(peaks, indent=1) + "\n")
        report["linear_peaks"] = {**peaks, "peaks": [row for row in peaks["peaks"] if row["peak_over_margin"] > 1]}
        print(f"Linear glitch peaks (observation): {peaks['nets_above_margin']} of {peaks['nets']} nets above "
              f"their margin, {peaks['nets_not_measured']} not measured; by net in glitch_linear_peaks.json",
              flush=True)
        if not shadow_rcx and not judgement_shadow and not loaded:
            rank = getattr(self, "early_spacing", None)
            if rank and rank(peaks):
                raise StepException("NOT_MEASURED: rerouting before glitch simulation")
        if shards is not None and not loaded:
            shards.save(prepared)
        tier2_run = deck_cache.runner(deck_run) if deck_cache else deck_run
        metrics = {}

        progress_file = root / "glitch_progress.json"
        progress_temp = progress_file.with_suffix(".tmp")
        progress = {}
        corner_of = {id(case): position for position, (_, _, cases, *_) in enumerate(analysed)
                     for case in cases}

        def settle_round(name, selected):
            counts = [dict(corner=corner, total=0, done=0, candidate_decided=0,
                           default_transient=0, window=0, ref_b=0) for corner, *_ in analysed]
            for case, _ in selected:
                counts[corner_of[id(case)]]["total"] += 1
            progress[name] = counts
            last = float("-inf")

            def publish():
                nonlocal last
                last = time.monotonic()
                try:
                    progress_temp.write_text(json.dumps(progress) + "\n")
                    progress_temp.replace(progress_file)
                except OSError:
                    pass  # Live progress is observational and never affects the verdict.

            def on_settled(case, result):
                count = counts[corner_of[id(case)]]
                count["done"] += 1
                attempts = {item["attempt"] for item in result.get("passes", ())}
                count["candidate_decided"] += bool(two_stage and result.get("numerics") == two_stage["candidate"])
                count["default_transient"] += bool(attempts & {"probe", "aligned"})
                count["window"] += "window" in attempts
                count["ref_b"] += any(attempt.startswith("reference_") for attempt in attempts)
                if time.monotonic() - last >= 5:
                    publish()

            publish()
            def simulate(cases, **options):
                if judgement_shadow:
                    options.update(judgement_shadow=shadow_replays, shadow_run=deck_run,
                                   shadow_folder=shadow_scratch / name)
                return glitch.settle(
                    cases, **settings, folder=root / name, run=tier2_run,
                    seconds=glitch.SIMULATION_SECONDS, workers=decks,
                    batch_candidates=deck_cache is None, holding_chords=chords, **options)

            project = self.config.get("DESIGN_DIR")
            if (selected and project and shards is None and not shadow_rcx and not judgement_shadow
                    and deck_cache is None and not (Path(project) / glitch_deck_cache.REQUEST_REL).exists()
                    and not (Path(project) / glitch_deck_cache.LEDGER_REL).exists()):
                from glitch_shards import GlitchShards
                corners = sorted({corner_of[id(case)] for case, _ in selected})
                with GlitchShards.whole_with_views(project, root, analysed, corners, settings) as (checkpoint, views):
                    if checkpoint is not None:
                        result = checkpoint.merge(
                            name, analysed, selected, settings, decks, on_settled=on_settled, checkpoint=True,
                            simulate_missing=lambda cases, **kw: simulate(cases, prepared_views=views, **kw),
                            checkpoint_fallback=lambda: simulate(selected, on_settled=on_settled))
                    else:
                        result = simulate(selected, on_settled=on_settled)
            elif shards is None:
                result = simulate(selected, on_settled=on_settled)
            else:
                result = shards.merge(
                    name, analysed, selected, settings, decks, on_settled=on_settled,
                    simulate_missing=simulate if complete_missing else None)
            publish()
            return result

        chords = {id(spef): glitch.holding_chords(cases) for _, spef, cases, *_ in analysed}
        # Tier 2: a core bound above a margin is decided by simulating that victim, decks side by
        # side on the container's CPUs; no clock is chosen here (vibe-ic#2051).
        pending = [(case, (key, spef, libraries, slews))
                   for corner, spef, cases, libraries, key, _, slews in analysed
                   for case in cases if case.get("reason") == "pending"]
        if spice_available:
            report["tier2"] = settle_round("tier2", pending)
        else:
            extra["no_cell_spice"] = len(pending)

        def correlate():
            for corner, spef, cases, libraries, key, _, slews in analysed:
                if corner != default or not spice_available:
                    continue
                began = time.monotonic()
                try:
                    sources = shards.spot_sources(prepared) if shards is not None else cells
                    report["spice_correlation"] = glitch.correlate(
                        spef, cases, libraries, sources, tech, power, ground, root / "spice",
                        deck_run, slews=slews, workers=container_cpus(), seconds=None, sharded=shards is not None)
                except Exception as exc:  # no spot check: the bound's passes are not confirmed
                    report["spice_correlation_error"] = repr(exc)
                    extra["spot_check_missing"] = 1
                finally:
                    report["stage_seconds"]["correlate"] = time.monotonic() - began

        if shards is None or complete_missing:
            correlate()
        else:
            shards.correlate(correlate, report, extra)
        # Fail closed: every case of a net whose bound a simulation contradicted (here or in any
        # other corner, or in the spot check) is decided by simulation, never by a bound alone.
        checked, rounds = set(), 0
        while spice_available:
            nets = glitch.contradicted_nets([a[2] for a in analysed], report.get("spice_correlation")) - checked
            checked |= nets
            reopened = [(case, (key, spef, libraries, slews))
                        for corner, spef, cases, libraries, key, _, slews in analysed
                        for case in glitch.reopen_bound_passes(cases, nets)]
            if not reopened:
                break
            rounds += 1
            report.setdefault("tier2_reopened", []).append(
                {"nets": sorted(nets), **settle_round(f"tier2_reopen_{rounds}", reopened)})
        if judgement_shadow:
            report["judgement_shadow"] = {"evidence_class": "diagnostic", "corners": {}}
        for corner, spef, cases, libraries, key, first, _ in analysed:
            result = glitch.summary(cases, glitch.core_supply(libraries))
            for name in ("input_drivers", "characterization", "aggressor_edges", "annotation", "non_receiver_loads",
                                 "zero_couplings", "linear", "measured_edges"):
                if name in first:
                    result[name] = first[name]
            result["bound_exceeded_list"] = [{**glitch._brief(c), "bound_exceeded": c.get("bound_exceeded_detail")}
                                             for c in cases if c.get("bound_exceeded")]
            # A corner name listed twice in STA_CORNERS keeps both results (a later PASS never replaces an
            # earlier FAIL or unresolved case): the repeat is reported as "<corner>#<n>".
            entry, repeat = corner, 1
            while entry in report["corners"]:
                repeat += 1
                entry = f"{corner}#{repeat}"
            report["corners"][entry] = {"spef": str(spef_paths[corner]), "libraries": list(key), **result}
            peak = f"glitch__peak__max_v__corner:{corner}"
            metrics[peak] = max(result["peak_max_v"], metrics.get(peak, result["peak_max_v"]))
            if cases_by_corner is not None:
                cases_by_corner[entry] = {(c["net"], c["state"]): c["verdict"] for c in cases if c["scope"] == "core"}
            if judgement_shadow:
                import glitch_judgement_shadow as shadow

                diagnostics = shadow.guarded_report(cases, spef, libraries, shadow_replays)
                if shards is not None and "alignment" in diagnostics:
                    for case in cases:
                        if "simulation" in case and "alignment_shadow" not in case:
                            diagnostics["alignment"].append({
                                "net": case["net"], "state": case["state"], "original_status": case["verdict"],
                                "status": "NOT_MEASURED", "reason": "no shadow replay for this sharded transient",
                            })
                report["judgement_shadow"]["corners"][entry] = diagnostics
        corners = list(report["corners"].values())
        count, reasons = glitch.row_verdict(corners, report.get("spice_correlation"), extra)
        report["verdict"] = {"margin_violation_count": count, "unresolved_by_reason": reasons,
                             "status": "FAIL" if count else "PASS" if count == 0 else "NOT_MEASURED"}
        metrics.update({
            "glitch__victims": max(c["victims"] for c in corners),
            "glitch__peak__max_v": max(c["peak_max_v"] for c in corners),
            "glitch__judged": sum(c["judged"] for c in corners),
            "glitch__observed": sum(c["observed"] for c in corners),
            "glitch__uncoupled": sum(c["uncoupled"] for c in corners),
            "glitch__safe_by_bound": sum(c["safe_by_bound"] for c in corners),
            "glitch__simulated": sum(c["simulated"] for c in corners),
            "glitch__not_measured": sum(c["not_measured"] for c in corners),
            "glitch__io__cases": max(c["observed_by_scope"].get("pad", 0) for c in corners),
            "glitch__unresolved__count": sum(reasons.values()),
            "glitch__wall_seconds": time.monotonic() - started})
        for reason, number in reasons.items():
            metrics[f"glitch__unresolved__count__reason:{reason}"] = number
        # A PASS through standard B rests on the declared guard bands: the row carries the count and the guards.
        standard_b = [c["standard_b"] for c in corners if c.get("standard_b")]
        passed = sum(n for sb in standard_b for key, n in (sb.get("by_tier_and_verdict") or {}).items()
                     if key.endswith(":PASS"))
        if passed:
            metrics["glitch__standard_b__pass__count"] = passed
            for name, value in (standard_b[0].get("guards") or {}).items():
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    metrics[f"glitch__standard_b__guard__{name}"] = value
        # Verdict order: a confirmed core failure FAILs; else any unresolved core case leaves the
        # count absent (the row reads NOT_MEASURED, reasons above); else every core case passed.
        if count is not None:
            metrics["glitch__margin_violation__count"] = count
            metrics["glitch__state_changing_violation__count"] = sum(
                c["state_changing_violations"] for c in corners)
        tier2 = report.get("tier2") or {}
        if tier2.get("deck_seconds_mean") is not None:
            metrics["glitch__tier2__deck_seconds_mean"] = tier2["deck_seconds_mean"]
            metrics["glitch__tier2__decks"] = tier2["simulated_decks"]
        correlation = report.get("spice_correlation")
        if correlation:
            metrics["glitch__spice__decks"] = correlation["simulated"]
            metrics["glitch__spice__bound_violations"] = correlation["bound_violations"]
            if correlation["min_ratio"] is not None:
                metrics["glitch__spice__min_bound_over_simulated"] = correlation["min_ratio"]
        if deck_cache:
            report["deck_cache"] = deck_cache.summary(root)
        if two_stage:
            # Every simulated case names the numerics that decided it (candidate, original or REF-B).
            report["two_stage"] = {**two_stage, "reference_options": glitch.REFERENCE_OPTIONS,
                                   "cases": "glitch_numerics.jsonl"}
            decided = {}
            with (root / "glitch_numerics.jsonl").open("w") as stream:
                for corner, _, cases, *_ in analysed:
                    for case in cases:
                        simulation = case.get("simulation") or {}
                        if "numerics" in simulation:
                            decided[simulation["numerics"]] = decided.get(simulation["numerics"], 0) + 1
                            stream.write(json.dumps({
                                "corner": corner, "net": case["net"], "state": case["state"],
                                "verdict": case.get("verdict"), "reason": case.get("reason"),
                                "numerics": simulation["numerics"],
                                "receivers_level_v": simulation.get("receivers_level_v"),
                                "margins_v": {f"{r['inst']}/{r['pin']}": r.get("margin_v") for r in case["receivers"]},
                            }, default=str) + "\n")
            for name, number in decided.items():
                metrics[f"glitch__tier2__decided_by:{name}"] = number
        if judgement_shadow:
            original = {entry: {(c["net"], c["state"]): c["verdict"] for c in cases if c["scope"] == "core"}
                        for entry, cases in zip(report["corners"], (row[2] for row in analysed))}
            try:
                report["judgement_shadow"]["rcx_zero"] = self.zero_coupling_shadow(
                    state_in, shadow_scratch, original, root)
            except Exception as exc:  # the shadow boundary: never the row's result
                report["judgement_shadow"]["rcx_zero"] = {"status": "NOT_MEASURED", "reason": f"shadow error: {exc!r}"}
        (root / report_name).write_text(json.dumps(report, indent=2, default=str) + "\n")
        return {}, metrics


    def zero_coupling_shadow(self, state, scratch, original, root):
        """Re-use the native RCX recipe without passing shadow parasitics to other steps: the
        extraction and re-run work in `scratch`; only the re-run's report JSON is copied to `root`."""
        from librelane.steps.openroad import RCX

        class ZeroCouplingRCX(RCX):
            id = "VibeIC.GlitchZeroCouplingRCX"
            name = "Extract zero-threshold SPEF for glitch shadow"

            def get_script_path(self):
                text = Path(super().get_script_path()).read_text()
                command = "log_cmd extract_parasitics "
                if text.count(command) != 1:
                    raise StepException("cannot locate the native RCX extraction command")
                script = Path(self.step_dir) / "rcx_zero.tcl"
                script.write_text(text.replace(command, command + "-coupling_threshold 0 ", 1))
                return str(script)

        try:
            init = State(state, overrides={DesignFormat.SPEF: {}}, metrics=state.metrics)
            extracted = ZeroCouplingRCX(self.rcx_config, init).start(
                toolbox=self.toolbox, step_dir=str(scratch / "rcx_zero"))
            rerun = scratch / "rcx_zero_glitch"
            rerun.mkdir()
            observed = {}
            # Its own report name: the repair loop and later steps read only glitch_noise.json.
            self.measure(extracted, root=rerun, judgement_shadow=False, cases_by_corner=observed,
                         report_name=SHADOW_RCX_ZERO_REPORT)
            shutil.copyfile(rerun / SHADOW_RCX_ZERO_REPORT, root / SHADOW_RCX_ZERO_REPORT)
            resources = {}
            for stats in sorted((scratch / "rcx_zero").glob("*/rcx.process_stats.json")):
                resources[stats.parent.name] = json.loads(stats.read_text())
        except Exception as exc:
            return {"status": "NOT_MEASURED", "reason": str(exc)}
        changed = []
        checked = 0
        for corner, cases in original.items():
            for (net, state), before in cases.items():
                if before != "PASS":
                    continue
                after = observed.get(corner, {}).get((net, state), "NOT_MEASURED")
                checked += 1
                if after != "PASS":
                    changed.append({"corner": corner, "net": net, "state": state, "status": after})
        return {"conditional_pass_cases": checked, "changes": changed,
                "status": "FAIL" if any(c["status"] == "FAIL" for c in changed) else
                          "NOT_MEASURED" if changed or not checked else "PASS",
                "report": str(root / SHADOW_RCX_ZERO_REPORT), "rcx_process_stats": resources}

def design_margin(design_dir):
    """The design documents' stated receiver noise margin (`receiver_noise_margin_v`: a number
    for both rails or {"low": V, "high": V}); it takes precedence over the library and the PDK
    convention. Returns ({state: V} or None, note)."""
    if not design_dir:
        return None, "no design directory"
    from flow_engine import document_value
    value = document_value(Path(str(design_dir)), {"metric": "receiver_noise_margin_v"})
    if value is None:
        return None, "not stated by the design documents"
    if isinstance(value, dict) and "conflicting_bounds" in value:
        return None, f"conflicting statements {value['conflicting_bounds']}"
    if isinstance(value, (int, float)) and value > 0:
        return {"low": float(value), "high": float(value)}, "stated"
    if isinstance(value, dict) and all(isinstance(value.get(k), (int, float)) and value[k] > 0
                                       for k in ("low", "high")):
        return {"low": float(value["low"]), "high": float(value["high"])}, "stated"
    return None, f"conflicting or unusable statement {value!r}"


@Step.factory.register()
class PercGeometry(Step):
    id = "VibeIC.PercGeometry"
    name = "Native PERC geometry screen"
    inputs = [DesignFormat.DEF]
    outputs = []
    config_vars = [variable for variable in Step.factory.get("OpenROAD.TapEndcapInsertion").config_vars
                   if variable.name in {"WELLTAP_CELL", "FP_TAPCELL_DIST"}]

    def run(self, state_in, **kwargs):
        from flow_chip_inputs import _paths
        from latchup_esd_spacing_check import run_geometry_layer, GAP_STATUSES

        lefs = [path for key in ("CELL_LEFS", "PAD_LEFS", "EXTRA_LEFS")
                for path in _paths(self.config.get(key))]
        macro_lefs = [path for macro in (self.config.get("MACROS") or {}).values()
                      for path in _paths(macro.get("lef") if isinstance(macro, dict) else macro.lef)]
        tech_lefs = (self.toolbox.filter_views(self.config, self.config["TECH_LEFS"])
                     if macro_lefs and self.config.get("TECH_LEFS") else ())
        tap = self.config.get("WELLTAP_CELL")
        settings = ({"screen_um": float(self.config["FP_TAPCELL_DIST"])}
                    if self.config.get("FP_TAPCELL_DIST") else {})
        report = run_geometry_layer(str(state_in[DesignFormat.DEF]),
            netlist_file=state_in.get(DesignFormat.SPICE), lefs=lefs,
            macro_lefs=macro_lefs, tech_lefs=tech_lefs,
            rated_tap_masters=[tap] if tap else [], tapless_pdk=not bool(tap), **settings)
        (Path(self.step_dir) / "perc_geometry.json").write_text(json.dumps(report, indent=2) + "\n")
        if report["any_conclusive_gap"]:
            raise StepError("Native PERC geometry found a conclusive tap-spacing or clamp-connectivity gap")
        # Only known macro internals outside the DEF screen can defer to the
        # final GDS latch-up rule. A mixed/unresolved top-level population is not
        # proved by the macro reason alone.
        spacing = report["spacing"]
        macro_only = (spacing["status"] == "INCOMPLETE"
                      and spacing.get("reason") == "MACRO_INTERNAL_TAP_SPACING_UNMEASURED"
                      and spacing.get("macro_masters")
                      and spacing.get("n_std") == 0
                      and not spacing.get("unknown_masters")
                      and not spacing.get("unavailable_macro_lefs"))
        if spacing["status"] in {"INCOMPLETE", "UNDECIDED"} and not macro_only:
            raise StepException(f"NOT_MEASURED: native PERC tap spacing: {spacing}")
        metrics = {"perc_conclusive_geometry_gaps": sum(
            report.get(name, {}).get("status") in GAP_STATUSES
            for name in ("spacing", "guardring", "clamp_netlist"))}
        for native, metric in (("n_tap", "perc_tap_count"), ("n_std", "perc_logic_count")):
            if native in report["spacing"]:
                metrics[metric] = report["spacing"][native]
        return {}, metrics


def ihp_lu_rules(step, state):
    from flow_native_adapters import Commands
    from _a6_drc_authority import lyrdb_text_rules

    root = Path(step.step_dir).resolve()
    drc = Path(str(step.config["PDK_ROOT"])) / step.config["PDK"] / "libs.tech/klayout/tech/drc"
    decks = (
        ("ihp_lu_b", drc / "ihp-sg13g2.drc", ("LU.b",),
         ["-rd", "tables=latchup", "-rd", "no_feol=true", "-rd", "no_beol=true",
          "-rd", "no_offgrid=true", "-rd", "no_angle=true", "-rd", "precheck_drc=false"],
         "KLayout DRC run for tables 'latchup' completed"),
        ("ihp_lu_maximal", drc / "rule_decks/sg13g2_maximal.drc",
         ("LU.a", "LU.c", "LU.c1", "LU.d", "LU.d1"),
         ["-rd", "latchUpRules=true"], "KLayout DRC run for maximum ruleSet completed"),
    )
    if any(not deck.is_file() for _, deck, _, _, _ in decks):
        raise StepException("NOT_MEASURED: the installed IHP latch-up decks are unavailable")
    commands, count = Commands(root), 0
    unassigned = False
    for name, deck, rules, options, completion in decks:
        report = root / f"{name}.lyrdb"
        report.unlink(missing_ok=True)
        process = completed(commands.run(["klayout", "-b", "-r", deck,
            "-rd", f"input={state[DesignFormat.GDS]}", "-rd", f"topcell={step.config['DESIGN_NAME']}",
            "-rd", "threads=1", "-rd", "run_mode=deep", "-rd", f"report={report}",
            "-rd", f"log={root / (name + '.log')}", *options]), "IHP latch-up")
        try:
            measured = lyrdb_text_rules(report.read_text())
        except OSError as exc:
            raise StepException(f"NOT_MEASURED: IHP latch-up left no readable native RDB: {exc}") from exc
        if completion not in process.stdout or not set(rules).issubset(measured["graded"]):
            raise StepException(f"NOT_MEASURED: IHP latch-up did not complete all native rules: {rules}")
        count += sum(measured["violations"].get(rule, 0) for rule in rules)
        unassigned |= "" in measured["violations"]
    if unassigned and not count:
        raise StepException("NOT_MEASURED: IHP latch-up marker has no category")
    return {}, {"final_perc_latchup_errors": count}


def sky130_latchup_rules(step, state):
    import xml.etree.ElementTree as ET
    from flow_native_adapters import Commands
    from _klayout_launch import find_engine
    from analog_a6_librelane_drc import lyrdb_rules
    from sealring.latchup_abstract import matching_views

    engine = find_engine("perc_latchup", "sky130_latchup.py")
    if engine is None:
        raise StepException("NOT_MEASURED: the SKY130 native KLayout latch-up engine is unavailable")
    root = Path(step.step_dir).resolve()
    views = list(step.config.get("MAGIC_DRC_MAGLEFS") or []) + matching_views(step, state)
    magic = MagicDRC(step.config.copy(MAGIC_DRC_USE_GDS=True, MAGIC_DRC_MAGLEFS=views or None), state)
    checked = magic.start(toolbox=step.toolbox, step_dir=str(root / "magic"))
    if type(checked.metrics.get("magic__drc_error__count")) is not int:
        raise StepException("NOT_MEASURED: native Magic DRC left no measurement")
    try:
        measured = lyrdb_rules(root / "magic/reports/drc.magic.lyrdb")
    except (OSError, ET.ParseError) as exc:
        raise StepException(f"NOT_MEASURED: native Magic DRC left no readable report: {exc}") from exc
    magic_errors = sum(measured["violations"].get(rule, 0) for rule in ("LU.2", "LU.2.1", "LU.3"))
    report = root / "sky130_latchup.json"
    report.unlink(missing_ok=True)
    completed(Commands(root).run(["env", f"PL_GDS={state[DesignFormat.GDS]}",
        f"PL_CELL={step.config['DESIGN_NAME']}", f"PL_OUT={report}",
        f"PL_RVE={root / 'sky130_latchup.lyrdb'}", "klayout", "-b", "-r", engine]), "KLayout latch-up")
    try:
        measured = json.loads(report.read_text())
    except (OSError, ValueError) as exc:
        raise StepException(f"NOT_MEASURED: SKY130 KLayout left no readable native report: {exc}") from exc
    if not isinstance(measured, dict):
        raise StepException("NOT_MEASURED: SKY130 latch-up native report is not an object")
    rules = measured.get("rules") or {}
    if not isinstance(rules, dict) or any(not isinstance(row, dict) for row in rules.values()):
        raise StepException("NOT_MEASURED: SKY130 latch-up native rule counts are missing")
    rows = [rules.get(rule, {}) for rule in ("chipint.1", "chipint.2")]
    values = [row.get(field) for row in rows for field in ("checked", "violations")]
    count = measured.get("violations")
    if (measured.get("verdict") not in {"PASS", "FAIL"} or measured.get("errors")
            or type(count) is not int or count < 0
            or any(type(value) is not int or value < 0 for value in values)
            or sum(row["violations"] for row in rows) != count
            or (measured["verdict"] == "PASS") != (count == 0)):
        raise StepException(f"NOT_MEASURED: SKY130 latch-up did not complete: {measured}")
    return {}, {"final_perc_latchup_errors": magic_errors + count}


@Step.factory.register()
class LatchupRules(Step):
    id = "VibeIC.LatchupRules"
    name = "Native PDK latch-up and IO rules"
    config_vars = MagicDRC.config_vars
    inputs = [DesignFormat.GDS, DesignFormat.SPICE, DesignFormat.NETLIST]
    outputs = []

    def run(self, state_in, **kwargs):
        from flow_native_adapters import Commands
        from _cvc_pdk import assemble_cdl, power_setup
        from _klayout_launch import find_engine
        from pdk_family_identity import canonical_entry

        if self.config["PDK"] == "ihp-sg13g2":
            return ihp_lu_rules(self, state_in)
        if self.config["PDK"] == "sky130A":
            return sky130_latchup_rules(self, state_in)
        if not self.config["PDK"].startswith("gf180mcu"):
            raise StepException("NOT_MEASURED: the native latch-up profile currently implements GF180 DRM LU/IO rules")
        engine = find_engine("perc_latchup", "gf180_latchup.py")
        if engine is None:
            raise StepException("NOT_MEASURED: the GF180 native KLayout latch-up engine is unavailable")
        root = Path(self.step_dir).resolve()
        pdk = Path(str(self.config["PDK_ROOT"])) / self.config["PDK"]
        recipe = pdk / "libs.tech/librelane/cvc"
        if any(not (recipe / name).is_file() for name in ("cdl.awk", "power.awk")):
            raise StepException("NOT_MEASURED: the selected PDK power declaration recipe is unavailable")
        commands = Commands(root)
        power = self.config.get("VDD_NETS") or [self.config["VDD_PIN"]]
        ground = self.config.get("GND_NETS") or [self.config["GND_PIN"]]
        cleaned = completed(commands.run(["awk", "-f", recipe / "cdl.awk", state_in[DesignFormat.SPICE]]), "CDL conversion")
        supplies = completed(commands.run(["awk", "-v", f"vdd={power[0]}", "-v", f"gnd={ground[0]}",
            "-f", recipe / "power.awk", state_in[DesignFormat.NETLIST]]), "PDK power declaration")
        try:
            netlist = assemble_cdl(cleaned.stdout, self.config, pdk, "", state_in[DesignFormat.SPICE])
            declaration = power_setup(supplies.stdout, self.config, netlist)
            rails = [{"net": words[0], "voltage": float(words[2])}
                     for line in declaration.splitlines() if len(words := line.split()) == 3
                     and words[1] == "power" and not words[0].startswith("/")]
            _, pdk_entry = canonical_entry(self.config["PDK"], exact_distribution=True)
            parameters = pdk_entry["native_gds_lvs"]["parameters"]
            metal_level = int(parameters["metal_level"].removesuffix("LM"))
        except (OSError, ValueError, RuntimeError, KeyError) as exc:
            raise StepException(f"NOT_MEASURED: PDK latch-up supply context: {exc}") from exc
        context = root / "latchup_supplies.json"
        context.write_text(json.dumps({"metal_level": metal_level, "mim_option": parameters.get("mim_option"),
                                       "supplies": rails}, indent=2) + "\n")
        report = root / "gf180_latchup.json"
        report.unlink(missing_ok=True)
        completed(commands.run(["env", f"PL_GDS={state_in[DesignFormat.GDS]}",
            f"PL_CELL={self.config['DESIGN_NAME']}", f"PL_SUPPLIES={context}",
            f"PL_OUT={report}", f"PL_RVE={root / 'gf180_latchup.lyrdb'}",
            "klayout", "-b", "-r", engine]), "KLayout latch-up")
        try:
            measured = json.loads(report.read_text())
        except (OSError, ValueError) as exc:
            raise StepException(f"NOT_MEASURED: KLayout latch-up left no readable native report: {exc}") from exc
        if not isinstance(measured, dict):
            raise StepException("NOT_MEASURED: KLayout latch-up native report is not an object")
        count = measured.get("violations")
        rules = measured.get("rules") or {}
        if not isinstance(rules, dict) or any(not isinstance(row, dict) for row in rules.values()):
            raise StepException("NOT_MEASURED: KLayout latch-up native rule counts are missing")
        counts = [rules.get(rule, {}).get("violations")
                  for rule in ("LU.1", "LU.2", "LU.3", "LU.4", "LU.5", "IO.1", "IO.2", "IO.3", "IO.4")]
        if (measured.get("verdict") not in {"PASS", "FAIL"} or measured.get("errors")
                or type(count) is not int or count < 0
                or any(type(value) is not int or value < 0 for value in counts)
                or sum(counts) != count or (measured["verdict"] == "PASS") != (count == 0)):
            raise StepException(f"NOT_MEASURED: KLayout latch-up did not complete: {measured}")
        return {}, {"final_perc_latchup_errors": count}


@Step.factory.register()
class WellSoftConnections(Step):
    id = "VibeIC.WellSoftConnections"
    name = "Native KLayout well and substrate soft-connection check"
    inputs = [DesignFormat.GDS]
    outputs = []

    def run(self, state_in, **kwargs):
        from flow_native_adapters import Commands
        from _klayout_launch import find_engine
        from pdk_family_identity import canonical_entry

        pdk = self.config["PDK"]
        gf180 = pdk.startswith("gf180mcu")
        if not gf180 and pdk not in {"ihp-sg13g2", "sky130A"}:
            raise StepException("NOT_MEASURED: the native soft-connection engine supports GF180, IHP SG13G2 and SKY130A LVS decks")
        engine = find_engine("lvs_softcheck", "softcheck.py")
        _, entry = canonical_entry(pdk, exact_distribution=True)
        deck = entry.get("klayout_lvs_deck")
        parameters = (entry.get("native_gds_lvs") or {}).get("parameters", {})
        if (engine is None or (pdk != "sky130A" and not deck)
                or (gf180 and (not parameters.get("metal_level") or not parameters.get("metal_top")))):
            raise StepException("NOT_MEASURED: the native soft-connection engine, LVS deck or metal stack is unavailable")
        root = Path(self.step_dir).resolve()
        report = root / "softcheck.json"
        report.unlink(missing_ok=True)
        options = (["--metal-level", parameters["metal_level"], "--metal-top", parameters["metal_top"]]
                   if gf180 else ["--pdk", pdk])
        if pdk != "sky130A":
            options = ["--deck", Path(str(self.config["PDK_ROOT"])) / pdk / deck, *options]
        process = Commands(root).run(["python3", engine, "--gds", state_in[DesignFormat.GDS],
            "--cell", self.config["DESIGN_NAME"], "--out", report, *options])
        try:
            measured = json.loads(report.read_text())
        except (OSError, ValueError) as exc:
            raise StepException(f"NOT_MEASURED: soft-connection engine left no readable report: {exc}") from exc
        if not isinstance(measured, dict):
            raise StepException("NOT_MEASURED: soft-connection report is not an object")
        status = measured.get("status")
        soft = measured.get("soft_connection_errors")
        errors = measured.get("extraction_errors")
        floating = measured.get("floating_wells_observation")
        if (process is None or status not in ("PASS", "FAIL")
                or process.returncode != (0 if status == "PASS" else 1)
                or type(soft) is not int or type(errors) is not int or not 0 <= soft <= errors
                or (status == "PASS") != (errors == 0)
                or not isinstance(floating, dict)
                or any(not isinstance(rows, list) for rows in floating.values())):
            raise StepException(f"NOT_MEASURED: soft-connection engine did not complete: {measured.get('error')}")
        return {}, {"klayout__soft_connection_error__count": soft,
                    "klayout__extraction_error__count": errors,
                    "klayout__floating_well__count": sum(len(rows) for rows in floating.values())}
