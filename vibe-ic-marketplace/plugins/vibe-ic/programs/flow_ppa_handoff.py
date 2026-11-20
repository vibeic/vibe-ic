"""Import native final views, then measure them with the ordinary native table.

Imported metrics are deliberately discarded. A tool's search result is not a
signoff result; the declared-corner extraction and native checks run afresh.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

from librelane_contract import _copy_state_views


_LIBRARY_TEXTS = '''import json,pya
from pathlib import Path
context=json.loads(Path(input_file).read_text())
layout=pya.Layout();layout.read(context["source"])
added=[]
for file in context["libraries"]:
    library=pya.Layout();library.read(file)
    for cell in library.each_cell():
        target=layout.cell(cell.name)
        if target is None:continue
        for layer in library.layer_indices():
            info=library.get_info(layer);destination=layout.layer(info)
            existing={str(shape.dtext) for shape in target.shapes(destination).each() if shape.is_text()}
            for shape in cell.shapes(layer).each():
                if shape.is_text() and str(shape.dtext) not in existing:
                    target.shapes(destination).insert(shape.dtext)
                    existing.add(str(shape.dtext))
                    added.append([cell.name,str(info),str(shape.dtext)])
layout.write(context["output"])
Path(context["labels"]).write_text(json.dumps(added,indent=2)+"\\n")
'''


def declared_library_texts(source, config, folder):
    """Bind declared-library pin texts without replacing any source polygons."""
    folder = Path(folder)
    output = folder / "declared-labels.gds"
    inputs = folder / "library-texts.json"
    inputs.write_text(json.dumps({"source": str(source), "output": str(output),
        "libraries": [str(path) for path in config.get("CELL_GDS") or []],
        "labels": str(folder / "added-library-texts.json")}, indent=2) + "\n")
    script = folder / "library-texts.py"
    script.write_text("input_file=" + repr(str(inputs)) + "\n" + _LIBRARY_TEXTS)
    with (folder / "library-texts.log").open("w") as log:
        subprocess.run(["klayout", "-b", "-r", str(script)], stdout=log,
                       stderr=subprocess.STDOUT, check=True)
    return output


def powered_script(output):
    """OpenROAD script: read the final DEF, then write the native views.

    LibreLane's readers that load a database (read_current_odb) end with
    set_global_vars, which binds ::db, ::block and ::libs; reading a DEF does
    not. write_views lists the timing-excluded cells from ::libs, so the DEF
    read must bind them the same way before write_views."""
    return ("source $::env(SCRIPTS_DIR)/openroad/common/io.tcl\n"
            "read_pnr_libs\nread_lefs\nread_def $::env(CURRENT_DEF)\nset_global_vars\n"
            "read_current_sdc\nwrite_views\n" +
            f"write_verilog -include_pwr_gnd {{{output}}}\n")


def declared_powered_netlist(config, state, toolbox, folder):
    """Use native write_views and its SCL supply connections on the final DEF."""
    from librelane.state import DesignFormat
    from librelane.steps import Step

    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    output = folder / "declared.pnl.v"
    script = folder / "powered.tcl"
    script.write_text(powered_script(output))
    step = Step.factory.get("OpenROAD.Floorplan")(config, state)
    step.inputs = list(dict.fromkeys([*step.inputs, DesignFormat.DEF, DesignFormat.SDC]))
    step.get_script_path = lambda: str(script)
    step.start(toolbox=toolbox, step_dir=str(folder))
    return output


def supplement_vias(corner_text, route_text):
    """Keep corner layer RC data; add only route-owned via definitions absent there."""
    pattern = re.compile(r"(?ms)^[ \t]*VIA\s+(\S+)[^\n]*\n.*?^[ \t]*END[ \t]+\1[ \t]*$")
    present = {match.group(1) for match in pattern.finditer(corner_text)}
    missing = [match.group(0) for match in pattern.finditer(route_text)
               if match.group(1) not in present]
    if not missing:
        return corner_text
    additions = "\n".join(missing) + "\n"
    end = re.search(r"(?m)^\s*END LIBRARY\s*$", corner_text)
    index = end.start() if end else len(corner_text)
    return corner_text[:index] + additions + corner_text[index:]


def route_tech_lefs(odb, config, folder):
    """LibreLane RCX reads DEF: retain the source database's named vias in its LEFs."""
    folder = Path(folder)
    tech = folder / "route.tlef"
    code = ("import odb,sys; db=odb.dbDatabase.create(); "
            "odb.read_db(db,sys.argv[1]); odb.write_tech_lef(db.getTech(),sys.argv[2])")
    with (folder / "route-tech.log").open("w") as log:
        subprocess.run([sys.executable, "-c", code, str(odb), str(tech)],
                       stdout=log, stderr=subprocess.STDOUT, check=True)
    route_text = tech.read_text()
    views = {}
    for index, (corner, source) in enumerate(config["TECH_LEFS"].items()):
        text = Path(source).read_text()
        supplemented = supplement_vias(text, route_text)
        if supplemented == text:
            views[corner] = source
        else:
            destination = folder / f"corner-{index}.tlef"
            destination.write_text(supplemented)
            views[corner] = str(destination)
    return views


def prepare_import(source, output, *, backend, path_map=None):
    source, output = Path(source).resolve(), Path(output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    if backend == "orfs":
        views = {key: str(source / name) for key, name in {
            "odb": "6_final.odb", "def": "6_final.def", "nl": "6_final.v",
            "sdc": "6_final.sdc", "gds": "6_final.gds",
            "mag_gds": "6_final.gds", "klayout_gds": "6_final.gds"}.items()}
    elif backend == "librelane":
        state_path = source if source.is_file() else source / "state_out.json"
        views = {key: value for key, value in json.loads(state_path.read_text()).items()
                 if key != "metrics" and isinstance(value, str)}
    else:
        raise ValueError(f"Unknown native backend: {backend}")
    incoming = output / "native_views.json"
    incoming.write_text(json.dumps(views, indent=2) + "\n")
    targets = {key: output / (key + Path(value).suffix) for key, value in views.items()}
    _copy_state_views(incoming, targets, path_map=path_map)
    state = {key: str(path) for key, path in targets.items()}
    state["metrics"] = {}
    prepared = output / "state_in.json"
    prepared.write_text(json.dumps(state, indent=2) + "\n")
    return prepared


def measure_import(project, state_path, *, config=None, route=None):
    """Use the public engine's native runners and original final checks."""
    from librelane.common import Toolbox, Path as LanePath
    from librelane.state import State, DesignFormat
    import vibeic_temp
    from flow_config import create_native_flow
    from flow_engine import (NativeChain, TABLE, choose_tool, design_features,
                             finish_step, read_json, write_json)

    project = Path(project).resolve()
    route = route or {"delivery_target": "ip_hardmacro"}
    table = read_json(TABLE)
    features = design_features(project, route, table)
    chain = NativeChain(project, route)
    if config is None:
        chain.initialize()
    else:
        # to_raw_dict carries the native Meta object; Config.load expects a
        # serialized meta mapping. This new run owns its own native metadata.
        config = {key: value for key, value in config.items() if key != "meta"}
        kind = "Chip" if route.get("delivery_target") in {"gds", "shippable_gds", "foundry_handoff"} else "Classic"
        chain.owner = create_native_flow(kind, config, design_dir=str(project),
                                          pdk_root=os.environ.get("PDK_ROOT"))
        chain.config = chain.owner.config.to_raw_dict()
        chain.toolbox = Toolbox(str(vibeic_temp.current_run() / "tool_tmp"))
    chain.state = State.load(read_json(Path(state_path)))
    if chain.state.get("gds") and not chain.state.get("mag"):
        # A foreign GDS has no native Magic database. Extract its actual
        # geometry rather than falling back to the DEF/LEF abstraction.
        chain.owner.config = chain.owner.config.copy(MAGIC_DRC_USE_GDS=True, MAGIC_EXT_USE_GDS=True)
        chain.config = chain.owner.config.to_raw_dict()
    from flow_chip_inputs import netlist_area
    preparation = []
    area_dir = project / "reports/imported_area"
    netlist_area(chain.owner.config, chain.state, chain.toolbox, area_dir,
                 on_tool_run=preparation.append, database=True)
    chain.state = State(chain.state, metrics={**chain.state.metrics,
                                             **read_json(area_dir / "or_metrics_out.json")})
    folder = Path(state_path).parent
    technology = route_tech_lefs(chain.state["odb"], chain.config, folder)
    chain.owner.config = chain.owner.config.copy(TECH_LEFS=technology)
    chain.config = chain.owner.config.to_raw_dict()
    if not chain.state.get("pnl"):
        powered = declared_powered_netlist(chain.owner.config, chain.state,
                                          chain.toolbox, folder / "powered")
        annotated = declared_library_texts(chain.state["gds"], chain.config, folder)
        chain.state = State(chain.state, overrides={
                            DesignFormat.POWERED_NETLIST: LanePath(str(powered)),
                            DesignFormat.GDS: LanePath(str(annotated)),
                            DesignFormat.MAG_GDS: LanePath(str(annotated)),
                            DesignFormat.KLAYOUT_GDS: LanePath(str(annotated))},
                            metrics=chain.state.metrics)
    names = ("antenna_checks", "final_geometry_rc_and_pex",
             "final_physical_verification", "final_electrical_analysis")
    rows = []
    for name in names:
        row = next(row for row in table["steps"] if row["name"] == name)
        tool = choose_tool(row["tool"], features)
        directory = project / "steps" / name
        directory.mkdir(parents=True, exist_ok=True)
        native = chain.execute(directory, tool)
        result = finish_step(project, row, tool, native, chain.config, features,
                             elapsed=native.tool_seconds)
        write_json(directory / "result.json", result)
        rows.append(result)
    metrics = dict(chain.state.metrics)
    report = {"steps": rows, "all_pass": all(row["status"] == "PASS" for row in rows),
              "measurement_scope": "Imported final-layout native signoff",
              "fail": sum(row["status"] == "FAIL" for row in rows),
              "not_measured": sum(row["status"] == "NOT_MEASURED" for row in rows),
              "preparation": preparation,
              "native_metrics": metrics, "config": chain.config}
    write_json(project / "reports/flow_engine.json", report)
    return report
