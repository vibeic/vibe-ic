import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

import flow_ppa_spool as spool
import flow_explore


@pytest.mark.parametrize('measured', [False, True])
def test_spool_driver_collects_after_dispatcher_consumed_the_outbox(tmp_path, monkeypatch, measured):
    project = tmp_path / 'project'
    project.mkdir()
    outbox, results = tmp_path / 'outbox', tmp_path / 'returned'
    outbox.mkdir()
    published = []
    averages = []
    requests = []

    def publish(project, output, variant, **kwargs):
        name, overrides = variant
        job = 'job-' + name
        published.append(name)
        averages.append(kwargs['avg_cpus'])
        requests.append({key: kwargs[key] for key in ('disk_gb', 'memory_gib') if key in kwargs})
        # A dispatcher may consume the author copy before returning a result.
        folder = output / job
        folder.mkdir()
        folder.rmdir()
        return job

    def collect(job, directory, destination):
        returned = directory / job / 'reports'
        returned.mkdir(parents=True)
        (returned / 'project.tar.gz').write_bytes(b'collected native project')
        return {'name': job.removeprefix('job-'), 'project': str(destination),
                'overrides': {}, 'exit_code': 0, 'all_pass': True, 'state': 'COMPLETED',
                'cpu_seconds': 3, 'wall_seconds': 2,
                'resource_usage': {'disk_bytes': 1_600_000_000,
                    'memory_peak_bytes': 3 * 2**30} if measured else {},
                'rows': [{'name': 'native_mapping', 'status': 'PASS'}], 'metrics': {},
                'resolved_settings': {}, 'native_activity': {}}

    monkeypatch.setattr(spool, 'publish', publish)
    monkeypatch.setattr(spool, 'collect', collect)
    monkeypatch.setattr(flow_explore, 'variants', lambda *args, **kwargs:
                        [('reference', {}), ('candidate', {})])
    monkeypatch.setattr(flow_explore, 'compare_native', lambda *args:
                        {'eligible': True, 'score': 0})
    report = flow_explore.explore(project, tmp_path / 'output', cpus=2,
                                  ppa_level=2, spool=(outbox, results))
    assert report['state'] == 'COMPLETE'
    assert report['public_invocations'] == 2
    assert report['selected'] == 'reference'
    assert published == ['reference', 'candidate']
    assert averages == [None, 1.5]
    assert requests == [{}, {'disk_gb': 6, 'memory_gib': 6} if measured else {}]
    assert list(outbox.iterdir()) == []
    assert list(results.iterdir()) == []


@pytest.mark.parametrize("native_exit", [0, 2])
def test_self_contained_trial_returns_native_failure_and_relocates_views(tmp_path, native_exit):
    project = tmp_path / "inputs"
    docs = project / "input/docs"
    docs.mkdir(parents=True)
    (docs / "requirements.md").write_text("Synchronous counter macro.\n")
    outbox, results = tmp_path / "jobs", tmp_path / "returned"
    job = spool.publish(project, outbox, ("candidate", {}), cpus=2,
                        flow_args=["--route", "ip"], level=2, image="local/eda:unit")
    folder = outbox / job
    assert not list(outbox.glob(".*"))
    spec = json.loads((folder / "job.json").read_text())
    assert spec == {"cpus": 2, "label": "Native PPA trial candidate", "container": job,
                    "avg_cpus": 1.5, "memory_gib": 8, "disk_gb": 60,
                    "priority": 0, "keep_run": False}
    subprocess.run(["bash", "-n", str(folder / "run.sh")], check=True)
    entry = folder / "plugin/programs/vibe_ic_one_shot_runner.py"
    entry.write_text('''import json,sys
from pathlib import Path
project=Path(sys.argv[1])
reports=project/'reports';reports.mkdir()
step=project/'steps/native_mapping';step.mkdir(parents=True)
view=step/'unit.odb';view.write_text('neutral native view')
(step/'config.json').write_text(json.dumps({'CLOCK_PERIOD':10,'PDK':'process',
 'STD_CELL_LIBRARY':'cells','STA_CORNERS':['typical']}))
(step/'state_out.json').write_text(json.dumps({'odb':str(view)}))
(step/'state_out.json').chmod(0o444)
report={'steps':[{'name':'native_mapping','status':STATUS,
 'native_metrics':{'design__instance__area':100,'power__total':1,'timing__setup__ws':2},
 'native_steps':[{'name':'Yosys.Synthesis','ran':True,'exit_code':CODE,'reports':str(step)}]}]}
(reports/'flow_engine.json').write_text(json.dumps(report))
sys.exit(CODE)
'''.replace("STATUS", repr("PASS" if native_exit == 0 else "FAIL")).replace("CODE", str(native_exit)))
    env = {**os.environ, "VIBEIC_TMP": str(tmp_path / "scratch"), "PYTHONDONTWRITEBYTECODE": "1"}
    command = [sys.executable, str(folder / "plugin/programs/flow_ppa_spool.py"), "worker"]
    run = subprocess.run(command, cwd=folder, env=env, capture_output=True, text=True)
    assert run.returncode == native_exit, run.stderr
    spool.finish(folder, run.returncode)
    returned = results / job
    returned.mkdir(parents=True)
    shutil.copyfile(folder / "metrics.json", returned / "metrics.json")
    shutil.copytree(folder / "reports", returned / "reports")
    (returned / "exit-code.txt").write_text(str(run.returncode))
    payload = returned / "reports/project.tar.gz"
    complete = payload.read_bytes()
    payload.write_bytes(complete[:len(complete) // 2])
    output = tmp_path / "candidate"
    assert spool.collect(job, results, output) is None
    assert not output.exists()
    payload.write_bytes(complete)
    row = spool.collect(job, results, output)
    assert row["exit_code"] == native_exit
    assert row["all_pass"] == (native_exit == 0)
    assert row["metrics"]["power__total"] == 1
    assert row["cpu_seconds"] > 0
    assert row['resource_usage']['disk_bytes'] > len(complete)
    assert row['resource_request'] == {'cpus': 2, 'avg_cpus': 1.5, 'disk_gb': 60, 'memory_gib': 8}
    assert row['resource_usage'] == json.loads((returned / 'reports/trial.json').read_text())['resource_usage']
    assert row["project"] == str(output)
    state = json.loads((output / "steps/native_mapping/state_out.json").read_text())
    assert Path(state["odb"]).read_text() == "neutral native view"
    assert str(folder) not in state["odb"]
    assert Path(row['spool_result'], 'trial.json').is_file()


def test_container_launch_failure_stays_unmeasured(tmp_path):
    (tmp_path / "config.json").write_text(json.dumps({
        "name": "reference", "overrides": {}, "ppa_level": 2}))
    spool.finish(tmp_path, 125)
    row = json.loads((tmp_path / "metrics.json").read_text())
    assert row["exit_code"] == 125 and row["all_pass"] is False
    assert row["state"] == "NOT_MEASURED" and row["metrics"] == {}


def test_missing_trial_stops_waiting_without_a_retry(tmp_path, monkeypatch):
    """An unfinished remote trial stays pending until its terminal result."""
    project = tmp_path / 'project'
    project.mkdir()
    published = []
    pending_polls = []

    def publish(project, outbox, variant, **kwargs):
        published.append(variant[0])
        return variant[0]

    def collect(job, results, destination):
        if job != 'reference':
            pending_polls.append(job)
            if len(pending_polls) == 1:
                return None
            return {'name': job, 'project': str(destination),
                    'overrides': {'FP_CORE_UTIL': 35}, 'exit_code': 125,
                    'all_pass': False, 'state': 'NOT_MEASURED', 'rows': [],
                    'metrics': {}, 'detail': 'worker returned a launch failure'}
        return {'name': job, 'project': str(destination), 'overrides': {},
                'exit_code': 0, 'all_pass': True, 'state': 'COMPLETED',
                'rows': [{'name': 'native_mapping', 'status': 'PASS'}], 'metrics': {},
                'resolved_settings': {}, 'native_activity': {}}

    monkeypatch.setattr(spool, 'publish', publish)
    monkeypatch.setattr(spool, 'collect', collect)
    monkeypatch.setenv('VIBEIC_PPA_SPOOL_TIMEOUT_SECONDS', '0')
    monkeypatch.setattr(flow_explore, 'variants', lambda *a, **kw:
                        [('reference', {}), ('missing', {'FP_CORE_UTIL': 35})])
    report = flow_explore.explore(project, tmp_path / 'output', ppa_level=2,
                                  spool=(tmp_path / 'outbox', tmp_path / 'returned'))
    row = report['variants'][1]
    assert report['state'] == 'COMPLETE' and report['planned_trials'] == 2
    assert row['state'] == 'NOT_MEASURED' and not row['all_pass']
    assert row['overrides'] == {'FP_CORE_UTIL': 35}
    assert row['detail'] == 'worker returned a launch failure'
    assert pending_polls == ['missing', 'missing']
    assert published == ['reference', 'missing']


def test_native_worker_does_not_rerun_level2_and_returns_search_artifacts(tmp_path, monkeypatch):
    import flow_ppa_native as native

    project = tmp_path / 'source'
    reports = project / 'reports'
    reports.mkdir(parents=True)
    (reports / 'flow_engine.json').write_text(json.dumps({'route': {'delivery_target': 'ip_hardmacro'}}))
    job = spool.publish(project, tmp_path / 'outbox', ('native-level3', {}), cpus=2,
                        flow_args=(), level=3, image='eda:unit', entry_level=3, native_samples=7)
    folder = tmp_path / 'outbox' / job

    def search(reference, output, **kwargs):
        assert json.loads((reference / 'reports/flow_engine.json').read_text())['route']
        assert kwargs == {'cpus': 2, 'samples': 7}
        output.mkdir()
        (output / 'native.rpt').write_text('native search report')
        return {'native_searches': [{'backend': 'orfs', 'state': 'COMPLETE'}],
                'variants': [{'project': str(output), 'state': 'COMPLETE'}]}

    monkeypatch.setattr(native, 'search_native', search)
    monkeypatch.setattr(flow_explore, 'run_variant', lambda *a, **kw: pytest.fail('Level 2 reran'))
    assert spool.worker(folder) == 0
    spool.finish(folder, 0)
    returned = tmp_path / 'returned' / job
    shutil.copytree(folder / 'reports', returned / 'reports')
    shutil.copyfile(folder / 'metrics.json', returned / 'metrics.json')
    (returned / 'exit-code.txt').write_text('0')
    row = spool.collect(job, tmp_path / 'returned', tmp_path / 'collected')
    artifact = Path(row['native_report']['variants'][0]['project']) / 'native.rpt'
    assert artifact.read_text() == 'native search report'
    assert artifact.is_relative_to(tmp_path / 'collected')


@pytest.mark.parametrize('fleet_scratch', [False, True])
def test_spool_launch_uses_the_callers_scratch_directory(tmp_path, monkeypatch, fleet_scratch):
    project = tmp_path / 'source'
    project.mkdir()
    job = spool.publish(project, tmp_path / 'outbox', ('reference', {}), cpus=2,
                        flow_args=(), level=2, image='eda:unit', disk_gb=9, memory_gib=6)
    folder = tmp_path / 'outbox' / job
    spec = json.loads((folder / 'job.json').read_text())
    assert (spec['disk_gb'], spec['memory_gib']) == (9, 6)
    binaries = tmp_path / 'bin'
    binaries.mkdir()
    docker = binaries / 'docker'
    docker.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$DOCKER_CAPTURE"\nexit 125\n')
    docker.chmod(0o755)
    capture = tmp_path / 'docker-args.txt'
    scratch = tmp_path / 'caller-scratch'
    scratch.mkdir()
    monkeypatch.setenv('DOCKER_CAPTURE', str(capture))
    monkeypatch.setenv('TMPDIR', str(scratch))
    monkeypatch.delenv('FLEET_SCRATCH', raising=False)
    if fleet_scratch:
        scratch = tmp_path / 'fleet-scratch'
        scratch.mkdir()
        monkeypatch.setenv('FLEET_SCRATCH', str(scratch))
    monkeypatch.setenv('PATH', str(binaries) + os.pathsep + os.environ['PATH'])
    result = subprocess.run(['bash', str(folder / 'run.sh')], capture_output=True, text=True)
    assert result.returncode == 125
    assert f'{scratch}:/scratch:rw' in capture.read_text().splitlines()
    assert capture.read_text().splitlines().count('6g') == 2
    assert (folder / 'exit-code.txt').read_text().strip() == '125'
    assert (folder / 'reports/project.tar.gz').is_file()
    assert json.loads((folder / 'reports/trial.json').read_text())['state'] == 'NOT_MEASURED'


def test_disk_measurement_does_not_invent_a_missing_memory_peak():
    request = spool.trial_resources({'resource_usage': {'disk_bytes': 3_200_000_000}})
    assert request == {'disk_gb': 9}


@pytest.mark.parametrize('counter,kills', [('low 0\noom 3\noom_kill 2\n', 2), ('oom_kill 0\n', 0), (None, None)])
def test_worker_reports_a_memory_limit_kill_as_not_measured(tmp_path, monkeypatch, counter, kills):
    project = tmp_path / 'source'
    project.mkdir()
    job = spool.publish(project, tmp_path / 'outbox', ('candidate', {}), cpus=2,
                        flow_args=(), level=2, image='eda:unit', disk_gb=9, memory_gib=6)
    folder = tmp_path / 'outbox' / job
    events = tmp_path / 'memory.events'
    if counter is not None:
        events.write_text(counter)
    monkeypatch.setattr(spool, 'OOM_COUNTERS', (events,))
    failed = [{'name': 'final_adopted_netlist_equivalence', 'status': 'FAIL'}]
    monkeypatch.setattr(flow_explore, 'run_variant', lambda *a, **kw: {
        'exit_code': 1, 'all_pass': False, 'state': 'COMPLETED', 'rows': list(failed), 'metrics': {}})
    assert spool.worker(folder) == 1
    row = json.loads((folder / 'metrics.json').read_text())
    assert row['resource_usage'].get('memory_kills') == kills
    if kills:
        assert row['state'] == 'NOT_MEASURED' and row['rows'] == [] and row['killed_rows'] == failed
        assert '6 GiB' in row['detail']
        assert spool.memory_killed(row)
    else:
        assert row['state'] == 'COMPLETED' and row['rows'] == failed
        assert not spool.memory_killed(row)


@pytest.mark.parametrize('first', ['counter', 'sigkill', 'clean'])
@pytest.mark.parametrize('measured', [False, True])
def test_memory_limit_kill_reruns_once_at_the_reference_request(tmp_path, monkeypatch, first, measured):
    project = tmp_path / 'project'
    project.mkdir()
    published = []

    def publish(project, outbox, variant, **kwargs):
        published.append((variant[0], kwargs.get('memory_gib')))
        return f'{variant[0]}-{len(published)}'

    def collect(job, results, destination):
        row = {'name': job.rsplit('-', 1)[0], 'project': str(destination), 'overrides': {},
               'exit_code': 0, 'all_pass': True, 'state': 'COMPLETED',
               'resource_usage': {'disk_bytes': 10**9, 'memory_peak_bytes': 3 * 2**30} if measured else {},
               'rows': [{'name': 'native_mapping', 'status': 'PASS'}], 'metrics': {},
               'resolved_settings': {}, 'native_activity': {}}
        if job == 'candidate-2' and first == 'counter':
            row.update(exit_code=1, all_pass=False, state='NOT_MEASURED', rows=[],
                       resource_usage={'memory_kills': 1})
        if job == 'candidate-2' and first == 'sigkill':
            row.update(exit_code=137, all_pass=False, state='NOT_MEASURED', rows=[], resource_usage={})
        return row

    monkeypatch.setattr(spool, 'publish', publish)
    monkeypatch.setattr(spool, 'collect', collect)
    monkeypatch.setattr(flow_explore, 'variants', lambda *a, **kw:
                        [('reference', {}), ('candidate', {'FP_CORE_UTIL': 35})])
    report = flow_explore.explore(project, tmp_path / 'output', ppa_level=2,
                                  spool=(tmp_path / 'outbox', tmp_path / 'returned'))
    row = report['variants'][1]
    limit = 6 if measured else None
    if measured and first != 'clean':
        # The kill came from the measured declaration: one rerun at the reference's request.
        assert published == [('reference', None), ('candidate', limit), ('candidate', None)]
        assert row['all_pass'] and row['rows']
        assert row['memory_limit_first_attempt']['spool_job'] == 'candidate-2'
    else:
        # Already at the reference's request (or no kill): the returned result stands.
        assert published == [('reference', None), ('candidate', limit)]
        assert 'memory_limit_first_attempt' not in row
        assert row['all_pass'] == (first == 'clean')
        if first != 'clean':
            assert row['state'] == 'NOT_MEASURED'


def killed(request, peak_gib, kills=1):
    return {'resource_request': {'memory_gib': request},
            'resource_usage': {'memory_kills': kills, 'memory_peak_bytes': int(peak_gib * 2**30)}}


def test_a_job_that_filled_its_own_limit_asks_for_twice_the_memory():
    assert spool.larger_memory(killed(32, 32)) == 64
    assert spool.larger_memory(killed(32, 20)) is None  # the host ran out below our limit
    assert spool.larger_memory(killed(32, 32, kills=0)) is None
    assert spool.larger_memory({'exit_code': 137}) is None


@pytest.mark.parametrize('subject', ['reference', 'candidate'])
def test_a_kill_at_our_memory_limit_is_run_again_with_twice_the_memory(tmp_path, monkeypatch, subject):
    project = tmp_path / 'project'
    project.mkdir()
    published = []

    def publish(project, outbox, variant, **kwargs):
        published.append((variant[0], kwargs.get('memory_gib')))
        return f'{variant[0]}-{len(published)}'

    def collect(job, results, destination):
        name, attempt = job.rsplit('-', 1)
        request = published[int(attempt) - 1][1] or 8
        row = {'name': name, 'project': str(destination), 'overrides': {}, 'exit_code': 0,
               'all_pass': True, 'state': 'COMPLETED', 'resource_request': {'memory_gib': request},
               'resource_usage': {'disk_bytes': 10**9, 'memory_peak_bytes': 3 * 2**30},
               'rows': [{'name': 'native_mapping', 'status': 'PASS'}], 'metrics': {},
               'resolved_settings': {}, 'native_activity': {}}
        if name == subject and request < 32:
            row.update(exit_code=1, all_pass=False, state='NOT_MEASURED', rows=[], **killed(request, request))
        return row

    monkeypatch.setattr(spool, 'publish', publish)
    monkeypatch.setattr(spool, 'collect', collect)
    monkeypatch.setattr(flow_explore, 'variants', lambda *a, **kw:
                        [('reference', {}), ('candidate', {'FP_CORE_UTIL': 35})])
    report = flow_explore.explore(project, tmp_path / 'output', ppa_level=2,
                                  spool=(tmp_path / 'outbox', tmp_path / 'returned'))
    requests = [memory for name, memory in published if name == subject]
    first = requests[0] or 8
    assert len(requests) > 2 and requests[1:] == [first * 2**n for n in range(1, len(requests))]
    assert requests[-1] >= 32 > requests[-2]
    assert all(row['all_pass'] and row['rows'] for row in report['variants'])


def test_the_engine_names_a_kill_at_our_memory_limit_and_does_not_call_it_a_failure(tmp_path, monkeypatch):
    import flow_engine as engine
    events, limit = tmp_path / 'memory.events', tmp_path / 'memory.max'
    events.write_text('oom_kill 0\n')
    limit.write_text(str(32 * 2**30))
    monkeypatch.setattr(spool, 'OOM_COUNTERS', (events,))
    monkeypatch.setattr(spool, 'memory_limit', lambda: int(limit.read_text()))
    monkeypatch.setattr(engine, '_MEMORY_KILLS_SEEN', None)
    assert engine.memory_budget_stop() == ''
    events.write_text('oom_kill 2\n')
    words = engine.memory_budget_stop()
    assert words.startswith('Not measured: 2 process(es) were stopped by our budget')
    assert '32.0 GiB' in words and 'programs/flow_ppa_spool.py' in words
    assert engine.memory_budget_stop() == ''
