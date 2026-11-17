from pathlib import Path

import pytest


@pytest.mark.parametrize("removed", [False, True])
def test_finishing_metrics_survive_native_report_output(tmp_path, removed):
    db = pytest.importorskip("klayout.db")
    pytest.importorskip("librelane")
    from librelane.common import Path as NativePath
    from librelane.config import Config
    from librelane.state import DesignFormat, State
    from librelane_plugins.librelane_plugin_vibeic.signoff import FinishingXOR

    paths = []
    for name in ("before", "after"):
        layout = db.Layout()
        cell = layout.create_cell("unit")
        for layer in range(1, 105):
            edge = 99 if removed and name == "after" and layer == 1 else 100
            cell.shapes(layout.layer(layer, 0)).insert(db.Box(0, 0, edge, 100))
        path = tmp_path / f"{name}.gds"
        layout.write(str(path))
        paths.append(path)

    config, _ = Config.load({
        "DESIGN_NAME": "unit", "PDK": "sky130A",
        "VIBEIC_FINISHING_PRE_GDS": str(paths[0]),
        "VIBEIC_FINISHING_CORE_AREA": "0,0,1,1",
        "VIBEIC_FINISHING_XOR_THREADS": 2,
    }, FinishingXOR.get_all_config_variables(), design_dir=str(tmp_path))
    measured = FinishingXOR(config, State({DesignFormat.GDS: NativePath(str(paths[1]))})).start(
        step_dir=str(tmp_path / "native"))
    assert measured.metrics["vibeic__finishing_xor__defect__count"] == int(removed)
    assert measured.metrics["vibeic__finishing_xor__design_pair__count"] == 104
