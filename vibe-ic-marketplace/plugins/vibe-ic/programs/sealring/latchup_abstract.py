"""Select the PDK seal view only after native, zero-tolerance identity checking."""
import hashlib
import json
from pathlib import Path
import tempfile


def matching_views(step, state):
    from librelane.state import DesignFormat

    root = Path(step.step_dir)
    helpers = (Path(step.config["PDK_ROOT"]) / step.config["PDK"]
               / "libs.tech/magic/seal_ring_generator")
    providers = sorted(helpers.glob("*seal*ring*.py"))
    area = step.config.get("DIE_AREA")
    if len(providers) != 1 or area is None:
        return []
    import pya

    work = Path(tempfile.mkdtemp(prefix="seal-reference-", dir=root))
    target = work / "output"
    receipt = {"authority": "owner ruling 2026-11-16 (option A)", "identical": False,
               "provider": str(providers[0]), "comparison": "KLayout LayoutDiff, tolerance=0"}
    views = []
    try:
        step.run_subprocess(
            ["python3", str(providers[0]), str(area[2] - area[0]),
             str(area[3] - area[1]), str(target), "-outer", "-keep"],
            cwd=str(work), log_to=str(work / "generator.log"))
        outputs = list(target.glob("*.gds"))
        if len(outputs) != 1:
            raise ValueError("PDK generator did not produce one reference GDS")
        reference, layout = pya.Layout(), pya.Layout()
        reference.read(str(outputs[0]))
        layout.read(str(state[DesignFormat.GDS]))
        if len(reference.top_cells()) != 1:
            raise ValueError("PDK reference has no unique top")
        top = reference.top_cell()
        actual = layout.cell(top.name)
        receipt.update(cell=top.name, reference_sha256=hashlib.sha256(outputs[0].read_bytes()).hexdigest())
        if actual is not None and reference.dbu == layout.dbu:
            isolated = pya.Layout()
            isolated.dbu = layout.dbu
            cell = isolated.create_cell(actual.name)
            cell.copy_tree(actual)
            for database, subtree in ((isolated, cell), (reference, top)):
                for layer in list(database.layer_indexes()):
                    if subtree.begin_shapes_rec(layer).at_end():
                        database.delete_layer(layer)
            flags = pya.LayoutDiff.Silent | pya.LayoutDiff.BoxesAsPolygons | pya.LayoutDiff.FlattenArrayInsts
            receipt["identical"] = pya.LayoutDiff().compare(cell, top, flags, 0)
        if receipt["identical"]:
            views = sorted(target.glob("*.mag"), key=lambda p: p.stem == top.name)
            if (not (target / (top.name + ".mag")).is_file()
                    or any(layout.cell(p.stem) is not None for p in views if p.stem != top.name)):
                raise ValueError("PDK abstract is absent or would shadow a non-seal cell")
    except Exception as exc:
        receipt.update(identical=False, reason=str(exc))
        views = []
    receipt["abstracts"] = [str(p) for p in views]
    (root / "seal_identity.json").write_text(json.dumps(receipt, indent=2) + "\n")
    return receipt["abstracts"]
