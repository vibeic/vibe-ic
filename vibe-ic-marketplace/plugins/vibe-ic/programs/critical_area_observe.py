"""Observe final-mask critical area with the KLayout fork; no yield or limit."""
from __future__ import annotations

import json
from pathlib import Path


def observe(state, config, directory):
    from _klayout_launch import find_engine
    from flow_native_adapters import Commands

    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    output = directory / "critical_area.json"
    engine = find_engine("caa", "layout_caa.py")
    rules_engine = find_engine("dfm_recommended", "dfm_recommended.py")
    pdk = str(config.get("PDK") or "")
    table_path = next((p for p in sorted(rules_engine.parent.glob("*.json"))
                       if pdk.startswith(p.stem)), None) if rules_engine else None
    gds = state.get("gds") if state is not None else None
    missing = ("final GDS is absent from native State" if not gds or not Path(gds).is_file()
               else "KLayout critical-area engine is unavailable" if engine is None
               else f"no published layer-stack table for {pdk or 'unknown PDK'}" if table_path is None
               else None)
    if not missing:
        table = json.loads(table_path.read_text())
        stack = table.get("variants", {}).get(pdk[len(table_path.stem):])
        if not stack:
            missing = f"no published layer-stack variant for {pdk}"
    if not missing:
        metals = stack["metals"]
        settings = {
            "metals": [{"name": name, "layer": table["layers"][name]} for name in metals],
            "vias": [{"name": cut, "layer": table["layers"][cut],
                      "bottom": lower, "top": upper}
                     for cut, lower, upper in zip(stack["cuts"][1:], metals, metals[1:])],
            "diameters_um": [0.1, 0.2, 0.3, 0.5, 0.75, 1, 1.5, 2, 3, 5, 10],
        }
        settings_path = directory / "critical_area_config.json"
        settings_path.write_text(json.dumps(settings, indent=2) + "\n")
        output.unlink(missing_ok=True)
        process = Commands(directory).run([
            "env", f"CAA_GDS={gds}", f"CAA_CONFIG={settings_path}", f"CAA_OUT={output}",
            f"CAA_CELL={config.get('DESIGN_NAME') or ''}", "klayout", "-b", "-r", str(engine)])
        try:
            report = json.loads(output.read_text())
        except (OSError, ValueError):
            report = {}
        if process is None or process.returncode != 0 or report.get("state") != "OBSERVED":
            missing = str(report.get("reason") or report.get("error") or
                          "KLayout critical-area run did not produce observations; see command log")
        else:
            report["layer_stack_source"] = str(table_path)
            report.setdefault("not_measured", []).append(
                "FEOL/contact masks and transistor-aware electrical redundancy are outside this interconnect model")
    if missing:
        report = {"state": "NOT_MEASURED", "reason": missing, "layers": [],
                  "defect_density": None, "yield_estimate": None}
    directory.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2) + "\n")
    metrics = {}
    for layer in report["layers"]:
        value = layer.get("weighted_critical_area_um2")
        if value is not None:
            metrics[f"critical_area__{layer['layer']}__{layer['defect_type']}__weighted_um2"] = value
    return {"report": str(output), "metrics": metrics, "observation": report}
