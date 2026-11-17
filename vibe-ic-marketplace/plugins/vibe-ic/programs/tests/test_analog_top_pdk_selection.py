"""The native flow owns the optional root of the explicitly selected PDK."""
from pathlib import Path
import sys
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import analog_macro_top_run as producer
from test_analog_top_connectivity_report import execute_report


def test_native_flow_can_use_its_default_pdk_root(execute_report):
    report = execute_report(execution={'pdk': 'native_pdk', 'scl': 'native_scl', 'pad': 'native_pad'})
    assert report['component_status'] == 'PASS'


@pytest.mark.parametrize('missing', ['pdk', 'scl', 'pad'])
def test_required_tool_selection_is_still_required(tmp_path, execute_report, missing):
    selection = {'pdk': 'native_pdk', 'pdk_root': str(tmp_path),
                 'scl': 'native_scl', 'pad': 'native_pad'}
    del selection[missing]
    with pytest.raises(producer.Refusal, match='A18_TOOL_SELECTION_ABSENT: ' + missing):
        execute_report(execution=selection)
