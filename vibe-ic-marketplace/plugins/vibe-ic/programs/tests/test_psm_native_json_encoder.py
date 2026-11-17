import json
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

from librelane.state import DesignFormat

from librelane_plugins.librelane_plugin_vibeic import ir_drop as native
import dynamic_ir_vectored_emit as dynamic


def test_retained_psm_report_preserves_native_decimal_period(tmp_path, monkeypatch):
    report = Path(__file__).with_name('fixtures') / 'psm-sampled-current-transient.rpt'
    (tmp_path / 'transient_ir.rpt').write_text(report.read_text())
    period = Decimal('1807.2')
    step = object.__new__(native.TransientIR)
    step.config = {'LIB': {}, 'VDD_NETS': ['VDD'], 'GND_NETS': ['VSS']}
    step.step_dir = str(tmp_path)
    step.toolbox = SimpleNamespace(filter_views=lambda *args: ['selected.lib'],
                                   get_lib_voltage=lambda *args: Decimal('5.0'))
    step.extract_env = lambda kwargs: (kwargs, {})
    monkeypatch.setattr(native.OpenROADStep, 'run', lambda *args, **kwargs: ({}, {}))
    monkeypatch.setattr(dynamic, 'derive_period_ns', lambda path: (period, 'full gate-level VCD duration'))
    _, metrics = step.run({DesignFormat.SPEF: {'nominal': 'selected.spef'}})
    # No gate-level trace reaches this step, so the report is not read as dynamic IR.
    result = json.loads((tmp_path / 'transient_ir.json').read_text(), parse_float=Decimal)
    assert result['verdict'] == 'NOT_MEASURED'
    assert 'vibeic__ir_dynamic__drop__worst' not in metrics
