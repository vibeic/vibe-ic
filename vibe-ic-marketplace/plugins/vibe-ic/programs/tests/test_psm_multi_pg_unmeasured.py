import pytest
from librelane.steps import StepException

from psm_activity_current import require_pg_current_data


@pytest.mark.parametrize("second,missing", [("core", False), ("io", True)])
def test_whole_cell_power_requires_one_connected_supply(tmp_path, second, missing):
    library = tmp_path / "native.lib"
    library.write_text('''library(unit) {
cell(PAD) {
pg_pin(VCCD) {pg_type: primary_power;}
pg_pin(VDDIO) {pg_type: primary_power;}
leakage_power() {value: 1;}
}
}''')
    powered = tmp_path / "native.pnl.v"
    powered.write_text(f"module chip;\nPAD pad (.VCCD(core), .VDDIO({second}));\nendmodule\n")
    if missing:
        with pytest.raises(StepException, match="NOT_MEASURED.*whole-cell.*related_pg_pin"):
            require_pg_current_data(powered, [library])
    else:
        require_pg_current_data(powered, [library])
