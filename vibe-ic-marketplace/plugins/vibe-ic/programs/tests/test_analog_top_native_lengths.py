"""Actual OpenROAD wire measurements reach the existing A18 length consumer."""
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import analog_macro_top_run as producer
from analog_native_flow import _a18_metrics
from test_analog_top_connectivity_report import execute_report


def declare(project, limits):
    path = project / 'requirements/analog_top_route/analog_sensitive_route_constraints.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({'limits': limits, 'units': {name: 'um' for name in limits}}))


@pytest.fixture
def native_route(tmp_path, request):
    cli = shutil.which('openroad')
    assert cli is not None, 'The selected stock EDA image must provide OpenROAD'
    directory = tmp_path / 'native route'
    directory.mkdir()
    lef = directory / 'tech.lef'
    lef.write_text("""VERSION 5.8 ;
BUSBITCHARS "[]" ;
DIVIDERCHAR "/" ;
UNITS
 DATABASE MICRONS 1000 ;
END UNITS
MANUFACTURINGGRID 0.005 ;
LAYER M1
 TYPE ROUTING ;
 DIRECTION HORIZONTAL ;
 PITCH 0.4 ;
 WIDTH 0.2 ;
 SPACING 0.2 ;
 RESISTANCE RPERSQ 0.1 ;
 CAPACITANCE CPERSQDIST 0.0001 ;
 EDGECAPACITANCE 0.0001 ;
END M1
END LIBRARY
""")
    definition = directory / 'routed.def'
    length_dbu = getattr(request, "param", 100000)
    definition.write_text("""VERSION 5.8 ;
DIVIDERCHAR "/" ;
BUSBITCHARS "[]" ;
DESIGN neutral_routes ;
UNITS DISTANCE MICRONS 1000 ;
DIEAREA ( 0 0 ) ( 1200000 1200000 ) ;
COMPONENTS 0 ;
END COMPONENTS
PINS 4 ;
- a + NET sense + DIRECTION INPUT + USE SIGNAL
 + LAYER M1 ( 0 0 ) ( 200 200 ) + FIXED ( 1000 1000 ) N ;
- b + NET sense + DIRECTION OUTPUT + USE SIGNAL
 + LAYER M1 ( 0 0 ) ( 200 200 ) + FIXED ( 101000 1000 ) N ;
- c + NET missing_route + DIRECTION INPUT + USE SIGNAL
 + LAYER M1 ( 0 0 ) ( 200 200 ) + FIXED ( 1000 11000 ) N ;
- d + NET missing_route + DIRECTION OUTPUT + USE SIGNAL
 + LAYER M1 ( 0 0 ) ( 200 200 ) + FIXED ( 101000 11000 ) N ;
END PINS
NETS 2 ;
- sense ( PIN a ) ( PIN b ) + ROUTED M1 ( 1000 1000 ) ( 101000 1000 ) ;
- missing_route ( PIN c ) ( PIN d ) ;
END NETS
END DESIGN
""".replace("101000", str(1000 + length_dbu)))
    odb = directory / 'routed.odb'
    script = directory / 'build.tcl'
    script.write_text(f'read_lef {{{lef}}}\nread_def {{{definition}}}\nwrite_db {{{odb}}}\nexit\n')
    result = subprocess.run([cli, '-exit', str(script)], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    return cli, odb, directory


@pytest.mark.parametrize('maximum,expected', [(150, 'PASS'), (50, 'FAIL')])
def test_actual_native_length_reaches_existing_bounds(tmp_path, native_route, maximum, expected):
    _, odb, directory = native_route
    declare(tmp_path, {'sense': {'max': maximum}})
    routes = producer._route_measurements(tmp_path, odb, directory)
    assert routes == [{'net': 'sense', 'length_um': 100.0}]
    measured = _a18_metrics(tmp_path, {'route_measurements': routes})
    assert measured['metrics']['analog_sensitive_route_constraints']['status'] == expected


@pytest.mark.parametrize('limits', [{'missing_route': {'max': 150}},
                                  {'sense': {'max': 150}, 'missing_route': {'max': 150}}])
def test_unrouted_required_net_never_becomes_zero_length(tmp_path, native_route, limits):
    _, odb, directory = native_route
    declare(tmp_path, limits)
    routes = producer._route_measurements(tmp_path, odb, directory)
    assert all(row['net'] != 'missing_route' for row in routes)
    measured = _a18_metrics(tmp_path, {'route_measurements': routes})
    assert measured['metrics']['analog_sensitive_route_constraints']['status'] == 'NOT_MEASURED'


def test_absent_bounds_preserve_unmeasured_behavior(tmp_path):
    assert producer._route_measurements(tmp_path, tmp_path / 'absent.odb', tmp_path) == []


def test_absent_native_database_cannot_publish_a_measurement(tmp_path):
    declare(tmp_path, {'sense': {'max': 150}})
    routes = producer._route_measurements(tmp_path, tmp_path / 'absent.odb', tmp_path)
    assert routes == []
    measured = _a18_metrics(tmp_path, {'route_measurements': routes})
    assert measured['metrics']['analog_sensitive_route_constraints']['status'] == 'NOT_MEASURED'


@pytest.mark.parametrize('stand_in', [False, True])
def test_completed_execution_publishes_actual_route_report(tmp_path, monkeypatch, execute_report, stand_in):
    routes = [{'net': 'sense', 'length_um': 100.0}]
    monkeypatch.setattr(producer, '_route_measurements', lambda *args: routes, raising=False)
    report = execute_report(stand_in=stand_in)
    assert report.get('route_measurements') == ([] if stand_in else routes)


@pytest.mark.parametrize('native_route', [1000005, 1000015], indirect=True)
def test_native_report_keeps_database_precision(tmp_path, native_route, request):
    _, odb, directory = native_route
    declare(tmp_path, {'sense': {'max': 2000}})
    routes = producer._route_measurements(tmp_path, odb, directory)
    expected = request.node.callspec.params['native_route'] / 1000
    assert routes == [{'net': 'sense', 'length_um': expected}]


def test_producer_and_consumer_use_the_native_odb_length(tmp_path, native_route, execute_report):
    _, odb, _ = native_route
    (tmp_path / 'synthetic-unit-view').write_bytes(odb.read_bytes())
    declare(tmp_path, {'sense': {'max': 150}})
    report = execute_report()
    assert report['route_measurements'] == [{'net': 'sense', 'length_um': 100.0}]
    measured = _a18_metrics(tmp_path, report)['metrics']
    assert measured['analog_sensitive_route_constraints']['status'] == 'PASS'



def test_declared_sensitive_net_survives_loss_of_both_length_fields(tmp_path, native_route):
    _, odb, directory = native_route
    declare(tmp_path, {})
    path = tmp_path / 'requirements/analog_top_route/analog_sensitive_route_constraints.json'
    declaration = json.loads(path.read_text())
    declaration['per_net_derivation'] = {'sense': {'max_wire_um': 50}}
    declaration['coupling_limits_fF'] = {'sense': 0.01}
    path.write_text(json.dumps(declaration))
    routes = producer._route_measurements(tmp_path, odb, directory)
    assert routes == [{'net': 'sense', 'length_um': 100.0}]
    measured = _a18_metrics(tmp_path, {'route_measurements': routes})
    screen = measured['metrics']['analog_sensitive_route_constraints']
    assert screen['length_status'] == 'NOT_MEASURED'
    assert screen['routes'][0]['net'] == 'sense'
    assert 'bound' in screen['routes'][0]['missing'] and 'unit' in screen['routes'][0]['missing']


def test_hardmacro_routes_keep_each_constraint_on_a_shared_wire(tmp_path, native_route):
    _, odb, directory = native_route
    declare(tmp_path, {"core__a": {"max": 150}, "b": {"max": 50}})
    ports = producer._ip_route_ports({"ports": [{"name": "a"}, {"name": "b"}], "instances": [],
                                      "ties": {"a": "b", "b": "sense"}})
    routes = producer._route_measurements(tmp_path, odb, directory, ports)
    assert {r["net"]: (r["routed_net"], r["length_um"]) for r in routes} == {
        "core__a": ("sense", 100.0), "b": ("sense", 100.0)}
    measured = _a18_metrics(tmp_path, {"route_measurements": routes})
    assert measured["metrics"]["analog_sensitive_route_constraints"]["status"] == "FAIL"


def test_redirected_terminal_cannot_borrow_a_wire_without_a_declared_tie(tmp_path, native_route):
    _, odb, directory = native_route
    declare(tmp_path, {"core__a": {"max": 150}, "b": {"max": 150}})
    l9 = {"ports": [{"name": "a"}, {"name": "b"}], "instances": [], "ties": {"a": "sense"}}
    routes = producer._route_measurements(tmp_path, odb, directory, producer._ip_route_ports(l9))
    assert routes == [{"net": "core__a", "routed_net": "sense", "length_um": 100.0}]
    measured = _a18_metrics(tmp_path, {"route_measurements": routes})
    assert measured["metrics"]["analog_sensitive_route_constraints"]["status"] == "NOT_MEASURED"


@pytest.mark.parametrize("literal", ["port", "internal"])
def test_absent_literal_wire_does_not_borrow_another_pins_route(tmp_path, native_route, literal):
    _, odb, directory = native_route
    declare(tmp_path, {"core__a": {"max": 150}, "a": {"max": 150}})
    l9 = {"ports": [{"name": "a"}], "instances": [], "ties": {"a": "sense"}}
    if literal == "port":
        l9["ports"].append({"name": "core__a"})
    else:
        l9["instances"].append({"connections": {"pin": "core__a"}})
    routes = producer._route_measurements(tmp_path, odb, directory, producer._ip_route_ports(l9))
    assert routes == [{"net": "a", "routed_net": "sense", "length_um": 100.0}]
    measured = _a18_metrics(tmp_path, {"route_measurements": routes})
    assert measured["metrics"]["analog_sensitive_route_constraints"]["status"] == "NOT_MEASURED"
