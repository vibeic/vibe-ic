import pytest

pytest.importorskip('librelane')

from librelane_plugins.librelane_plugin_vibeic.transient import (
    BOUND_PERIODS, vectorless_bound_basis, vectorless_bound_findings)


def block(net, drop, cap='On-die capacitance     : 1.24e-09 F', time='1.20e-08'):
    return (f"=== VIBEIC_TRANSIENT_BOUND {net}\n"
            "########## IR report #################\n"
            "Total power      : 2.00e-02 W\n"
            "Worstcase IR drop: 4.04e-03 V\n"
            "########## Dynamic (transient) IR report ##########\n"
            f"{cap}\n"
            "Worst static IR drop   : 4.04e-03 V\n"
            f"Worst dynamic IR drop  : {drop} V\n"
            "Current model          : vectorless\n"
            f"Worst droop time       : {time} s (step 50)\n")


def vector(drops):
    return {'verdict': 'MEASURED', 'per_net': {net: {'dynamic_drop_v': drop} for net, drop in drops.items()}}


def solved():
    return vectorless_bound_basis(24.0, 'sdc_create_clock', 100, {}, 1.24e-9)


def test_bound_needs_a_declared_clock_and_single_supply_cells():
    assert solved()['state'] == 'SOLVED' and solved()['periods'] == BOUND_PERIODS
    assert vectorless_bound_basis(10.0, 'default_fallback', 100, {}, 1.24e-9)['state'] == 'NOT_MEASURED'
    multi = vectorless_bound_basis(24.0, 'sdc_create_clock', 100, {'pad0': {}}, 1.24e-9)
    assert multi['state'] == 'NOT_MEASURED' and 'per-supply' in multi['reason']
    no_capacitance = vectorless_bound_basis(24.0, 'sdc_create_clock', 100, {}, None)
    assert no_capacitance['state'] == 'NOT_MEASURED' and 'capacitance' in no_capacitance['reason']


def test_bound_reports_each_net_and_compares_it_with_the_vector_run():
    report = block('VDD', '9.00e-02') + block('VSS', '8.50e-02')
    doc = vectorless_bound_findings(solved(), report, ['VDD', 'VSS'],
                                    vector({'VDD': 0.0104, 'VSS': 0.0101}), vector_run=True)
    assert doc['state'] == 'SOLVED' and doc['worst_net'] == 'VDD'
    assert doc['worst_drop_v'] == pytest.approx(0.09)
    assert doc['per_net']['VSS']['covers_vector_run'] is True
    assert doc['per_net']['VDD']['capacitance_model'] == 'on-die-cap 1.24e-09F'
    assert doc['per_net']['VDD']['worst_droop_time_s'] == pytest.approx(1.2e-08)
    assert doc['covers_every_vector_run'] is True


def test_a_bound_below_a_vector_run_is_reported_not_hidden():
    doc = vectorless_bound_findings(solved(), block('VDD', '5.00e-03'), ['VDD'],
                                    vector({'VDD': 0.0104}), vector_run=True)
    assert doc['state'] == 'SOLVED'
    assert doc['per_net']['VDD']['covers_vector_run'] is False
    assert doc['covers_every_vector_run'] is False


def test_without_a_vector_run_the_bound_stands_alone():
    doc = vectorless_bound_findings(solved(), block('VDD', '9.00e-02'), ['VDD'],
                                    vector({'VDD': 0.05}), vector_run=False)
    assert 'covers_vector_run' not in doc['per_net']['VDD']
    assert doc['covers_every_vector_run'] is None


def test_a_net_without_a_bound_line_is_not_measured():
    doc = vectorless_bound_findings(solved(), block('VDD', '9.00e-02'), ['VDD', 'VSS'],
                                    vector({'VDD': 0.01}), vector_run=True)
    assert doc['state'] == 'NOT_MEASURED' and 'VSS' in doc['reason']
