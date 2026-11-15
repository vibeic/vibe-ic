"""The existing Main reader must preserve the documented functional level."""
import pytest

from programs.tests.test_flow_scan_prose import PRODUCTION_TEST, project
from l20_dft_scan_topology_extract import extract_dft_scan_topology


@pytest.mark.parametrize("declaration,expected", [
    ("With `scan_enable` at 0, the chip must retain all functional behaviour, reset\n"
     "behaviour and timing requirements in the other design documents.", 0),
    ("Rejected settings:\n\n`scan_enable` is an active-high input.", None),
    ("## Rejected settings\nWith `scan_enable` at 0, the chip must retain all functional behaviour.", None),
    ("## Future mode statements\nWith `scan_enable` at 0, the chip must retain all functional behaviour.", None),
])
def test_functional_level_and_existing_denial_refusals(tmp_path, declaration, expected):
    text = PRODUCTION_TEST.format(polarity="active-high", reset="rst", level=0,
                                 models="stuck-at faults")
    text = text[:text.index("With `scan_enable` at 0,")] + declaration
    fields = extract_dft_scan_topology(project(tmp_path, text))
    assert fields.get("test_mode", {}).get("functional_values", {}).get("scan_enable") == expected
