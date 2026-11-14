"""Package readiness must retain the physical State and its actual libraries."""
from pathlib import Path

import flow109_package_ready as ready
import flow_native_adapters as adapters


def test_readiness_dispatch_retains_matching_odb_and_core_libraries(tmp_path, monkeypatch):
    received = {}

    def measure(project, **kwargs):
        received.update(kwargs)
        return {"native_started": False, "checks": [],
                "component_status": "NOT_MEASURED", "reason": "test input observation"}

    monkeypatch.setattr(ready, "execute", measure)
    state = {"def": str(tmp_path / "physical.def"), "odb": str(tmp_path / "physical.odb")}
    config = {"DEFAULT_CORNER": "nom_tt", "TECH_LEFS": {"nom_*": "tech.lef"},
              "PAD_LEFS": ["pads.lef"], "CELL_LEFS": ["cells.lef"],
              "EXTRA_LEFS": ["macro.lef"],
              "MACROS": {"hard": {"lef": ["hard.lef"]}}}
    adapters.execute(tmp_path, tmp_path / "result", {"adapter": "package_readiness"},
                     {}, state=state, config=config)
    assert received["def_path"] == state["def"]
    assert received["odb_path"] == state["odb"]
    assert list(map(Path, received["cell_lefs"])) == [
        Path("cells.lef"), Path("macro.lef"), Path("hard.lef")]
