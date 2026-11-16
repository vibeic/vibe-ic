from __future__ import annotations

import json
from pathlib import Path

from librelane.common import get_script_dir
from librelane.state import DesignFormat
from librelane.steps import Step, StepException
from librelane.steps.klayout import DRC


class ManualGuidelines(DRC):
    outputs = []
    selections = ()

    def run(self, state_in, **kwargs):
        runset = self.config.get("KLAYOUT_DRC_RUNSET")
        if not str(self.config.get("PDK", "")).startswith("gf180mcu") or not runset:
            return {}, {}
        runset = Path(str(runset))
        if not (runset.parent / "rule_decks/vibeic_manual_rules.rb").is_file():
            return {}, {}
        kwargs, environment = self.extract_env(kwargs)
        metrics = {}
        reports = Path(self.step_dir) / "reports"
        reports.mkdir(exist_ok=True)
        for selection in self.selections:
            database = reports / f"{selection}.lyrdb"
            report = reports / f"{selection}.json"
            log = Path(self.step_dir) / f"{selection}.log"
            options = {**(self.config.get("KLAYOUT_DRC_DEFINES") or {}),
                       "decks": selection, "variant": self.config["PDK"]}
            if self.config.get("KLAYOUT_DRC_THREADS"):
                options["threads"] = self.config["KLAYOUT_DRC_THREADS"]
            command = ["klayout", "-b", "-zz", "-r", str(runset),
                       "-rd", f"input={Path(str(state_in[DesignFormat.GDS])).resolve()}",
                       "-rd", f"topcell={self.config['DESIGN_NAME']}",
                       "-rd", f"report={database}"]
            for key, value in options.items():
                command.extend(["-rd", f"{key}={value}"])
            result = self.run_subprocess(command, log_to=log, env=environment, check=False, **kwargs)
            if result["returncode"]:
                if "Unknown tags" in log.read_text():
                    self.warn(f"PDK has no {selection} guideline tag; skipping observations.")
                    continue
                raise StepException(f"NOT_MEASURED: native {selection} run did not complete; see {log}")
            if not database.is_file():
                raise StepException(f"NOT_MEASURED: native {selection} run left no report")
            self.run_pya_script(
                ["python3", str(Path(get_script_dir()) / "klayout/xml_drc_report_to_json.py"),
                 f"--xml-file={database}", f"--json-file={report}",
                 f"--metric=klayout__manual__{selection}__count"], env=environment, **kwargs)
            counts = json.loads(report.read_text())
            metrics.update({f"klayout__manual__{selection}__{rule}__count": count
                            for rule, count in counts.items() if rule != "total"})
        return {}, metrics


@Step.factory.register()
class DieCornerGuidelines(ManualGuidelines):
    id = "VibeIC.DieCornerGuidelines"
    name = "PDK die corner and seal clearance observations"
    selections = ("die_corner", "guard_ring")


@Step.factory.register()
class FillGuidelines(ManualGuidelines):
    id = "VibeIC.FillGuidelines"
    name = "PDK dummy fill guideline observations"
    selections = ("fill_guideline",)


@Step.factory.register()
class BondPadGuidelines(ManualGuidelines):
    id = "VibeIC.BondPadGuidelines"
    name = "PDK bond pad technology observations"
    selections = ("bond_pad_wedge", "bond_pad_ball", "bond_pad_bump")
