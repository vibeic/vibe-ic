import json
import subprocess
from pathlib import Path


MODULE = Path(__file__).parents[1] / "src" / "container_runtime.mjs"


def test_bootstrap_pulls_latest_and_pins_the_digest_without_host_paths(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBEIC_TMP", str(tmp_path))
    script = r'''
const { ensureContainerRuntime } = await import(process.argv[1]);
const calls = [];
const digest = "sha256:" + "8".repeat(64);
const repoDigest = "ghcr.io/vibeic/vibeic-eda@" + digest;
function result(status, stdout = "", stderr = "") { return { status, stdout, stderr }; }
function run(_cmd, args, options) {
  calls.push(args);
  const inspect = args[0] === "inspect" || args[1] === "inspect";
  if (inspect !== Object.hasOwn(options, "timeout")) {
    throw new Error("unexpected Docker timeout option for " + args.join(" "));
  }
  if (args[0] === "pull") return result(0);
  if (args[0] === "image" && args[1] === "inspect") return result(0, JSON.stringify([{
    Id: digest, RepoDigests: [repoDigest]
  }]));
  if (args[0] === "inspect") return result(1, "", "error: no such object: vibeic-eda");
  if (args[0] === "run") return result(0, "container-id");
  if (args[0] === "exec") return result(0);
  throw new Error("unexpected docker call " + JSON.stringify(args));
}
const env = {
  VIBEIC_EDA_AUTO_BOOTSTRAP: "1",
  VIBEIC_EDA_IMAGE: "ghcr.io/vibeic/vibeic-eda:latest",
  EDA_CONTAINER: "vibeic-eda"
};
const out = ensureContainerRuntime({ env, run });
console.log(JSON.stringify({ out, env, calls }));
'''
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script, MODULE.as_uri()],
        text=True, capture_output=True, check=True,
    )
    record = json.loads(result.stdout)
    assert record["env"]["VIBEIC_EDA_IMAGE"].startswith(
        "ghcr.io/vibeic/vibeic-eda@sha256:"
    )
    flat = json.dumps(record["calls"])
    assert '"pull", "ghcr.io/vibeic/vibeic-eda:latest"' in flat
    assert "--label" in flat and "org.vibeic.mcp-managed=true" in flat
    created = next(call for call in record["calls"] if call[0] == "run")
    mounts = {created[index + 1] for index, flag in enumerate(created[:-1]) if flag == "-v"}
    assert mounts == {f"{Path.home()}:{Path.home()}", f"{tmp_path.resolve()}:{tmp_path}"}
    assert "docker.sock" not in flat
    assert not Path(record["env"]["TMPDIR"]).exists()
    assert not Path(record["env"]["VIBEIC_RUN_DIR"]).exists()


def test_bootstrap_refuses_to_replace_an_unmanaged_container():
    script = r'''
const { ensureContainerRuntime } = await import(process.argv[1]);
const newest = "sha256:" + "8".repeat(64), old = "sha256:" + "7".repeat(64);
function result(status, stdout = "", stderr = "") { return { status, stdout, stderr }; }
function run(_cmd, args) {
  if (args[0] === "pull") return result(0);
  if (args[0] === "image") return result(0, JSON.stringify([{
    Id: newest, RepoDigests: ["ghcr.io/vibeic/vibeic-eda@" + newest]
  }]));
  if (args[0] === "inspect") return result(0, JSON.stringify([{
    Image: old, Config: {Labels: {}}, State: {Running: true}
  }]));
  throw new Error("mutation reached: " + JSON.stringify(args));
}
try {
  ensureContainerRuntime({env: {VIBEIC_EDA_AUTO_BOOTSTRAP: "1"}, run});
  process.exit(2);
} catch (error) {
  console.log(error.message);
}
'''
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script, MODULE.as_uri()],
        text=True, capture_output=True,
    )
    assert result.returncode == 0
    assert "refusing to replace an unmanaged container" in result.stdout


def test_existing_nonroot_runtime_initializes_paths_without_recreation():
    script = r'''
const { ensureContainerRuntime } = await import(process.argv[1]);
const digest = 'sha256:' + '8'.repeat(64), calls = [];
function run(_cmd, args) {
  calls.push(args);
  const ok = stdout => ({status: 0, stdout: stdout || ''});
  if (args[0] === 'pull') return ok();
  if (args[0] === 'image') return ok(JSON.stringify([{
    Id: digest, RepoDigests: ['neutral.invalid/eda@' + digest]
  }]));
  if (args[0] === 'inspect') return ok(JSON.stringify([{
    Image: digest, Config: {User: '1000', Labels: {}}, State: {Running: true}
  }]));
  if (args[0] === 'exec') {
    if (args.slice(1, 3).join(' ') === '--user 0') return ok();
    return {status: 1, stderr: 'mkdir: cannot create directory /foss/tools: Permission denied'};
  }
  throw Error('unexpected container mutation ' + JSON.stringify(args));
}
const env = {VIBEIC_EDA_AUTO_BOOTSTRAP: '1', VIBEIC_EDA_IMAGE: 'neutral.invalid/eda:latest'};
ensureContainerRuntime({env, run});
console.log(JSON.stringify(calls));
'''
    result = subprocess.run(
        ['node', '--input-type=module', '-e', script, MODULE.as_uri()],
        text=True, capture_output=True, check=True,
    )
    calls = json.loads(result.stdout)
    assert [call[0] for call in calls] == ['pull', 'image', 'inspect', 'exec']


def test_managed_runtime_gets_the_new_temporary_mount_even_when_image_is_current(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBEIC_TMP", str(tmp_path))
    script = r'''
const { ensureContainerRuntime } = await import(process.argv[1]);
const digest = 'sha256:' + '8'.repeat(64), calls = [];
function run(_cmd, args) {
  calls.push(args);
  const ok = stdout => ({status: 0, stdout: stdout || ''});
  if (args[0] === 'pull') return ok();
  if (args[0] === 'image') return ok(JSON.stringify([{
    Id: digest, RepoDigests: ['neutral.invalid/eda@' + digest]
  }]));
  if (args[0] === 'inspect') return ok(JSON.stringify([{
    Image: digest, Config: {Labels: {'org.vibeic.mcp-managed': 'true'}},
    State: {Running: true}, Mounts: []
  }]));
  if (['rm', 'run', 'exec'].includes(args[0])) return ok();
  throw Error('unexpected call ' + JSON.stringify(args));
}
ensureContainerRuntime({env: {VIBEIC_EDA_AUTO_BOOTSTRAP: '1'}, run});
console.log(JSON.stringify(calls));
'''
    result = subprocess.run(['node', '--input-type=module', '-e', script, MODULE.as_uri()],
                            text=True, capture_output=True, check=True)
    calls = json.loads(result.stdout)
    assert [call[0] for call in calls] == ['pull', 'image', 'inspect', 'rm', 'run', 'exec']
    created = next(call for call in calls if call[0] == 'run')
    assert f'{tmp_path.resolve()}:{tmp_path}' in created


def recreated_run_call(host_config, tmp_path):
    script = r"""
const { ensureContainerRuntime } = await import(process.argv[1]);
const newest = 'sha256:' + '8'.repeat(64), old = 'sha256:' + '7'.repeat(64), calls = [];
function run(_cmd, args) {
  calls.push(args);
  const ok = stdout => ({status: 0, stdout: stdout || ''});
  if (args[0] === 'pull') return ok();
  if (args[0] === 'image') return ok(JSON.stringify([{
    Id: newest, RepoDigests: ['neutral.invalid/eda@' + newest]
  }]));
  if (args[0] === 'inspect') return ok(JSON.stringify([{
    Image: old, Config: {Labels: {'org.vibeic.mcp-managed': 'true'}},
    State: {Running: true}, Mounts: [], HostConfig: JSON.parse(process.argv[2])
  }]));
  if (['rm', 'run', 'exec'].includes(args[0])) return ok();
  throw Error('unexpected call ' + JSON.stringify(args));
}
ensureContainerRuntime({env: {VIBEIC_EDA_AUTO_BOOTSTRAP: '1', VIBEIC_TMP: process.argv[3]}, run});
console.log(JSON.stringify(calls));
"""
    result = subprocess.run(['node', '--input-type=module', '-e', script, MODULE.as_uri(),
                             json.dumps(host_config), str(tmp_path)],
                            text=True, capture_output=True, check=True)
    calls = json.loads(result.stdout)
    assert [call[0] for call in calls] == ['pull', 'image', 'inspect', 'rm', 'run', 'exec']
    return next(call for call in calls if call[0] == 'run')


def flag(call, name):
    return call[call.index(name) + 1] if name in call else None


def test_a_recreated_runtime_keeps_the_ceilings_of_the_one_it_replaces(tmp_path):
    created = recreated_run_call({'Memory': 34359738368, 'MemorySwap': 34359738368,
                                  'NanoCpus': 8000000000, 'CpusetCpus': '0-7'}, tmp_path)
    assert flag(created, '--memory') == '34359738368'
    assert flag(created, '--memory-swap') == '34359738368'
    assert flag(created, '--cpus') == '8'
    assert flag(created, '--cpuset-cpus') == '0-7'
    assert created[-3:] == ['neutral.invalid/eda@sha256:' + '8' * 64, 'sleep', 'infinity']


def test_a_recreated_runtime_gets_no_ceiling_the_old_one_did_not_have(tmp_path):
    created = recreated_run_call({'Memory': 0, 'MemorySwap': 0, 'NanoCpus': 0, 'CpusetCpus': ''}, tmp_path)
    for name in ('--memory', '--memory-swap', '--cpus', '--cpuset-cpus'):
        assert name not in created
    only_memory = recreated_run_call({'Memory': 2147483648, 'MemorySwap': -1}, tmp_path)
    assert flag(only_memory, '--memory') == '2147483648' and flag(only_memory, '--memory-swap') == '-1'
    assert '--cpus' not in only_memory and '--cpuset-cpus' not in only_memory


def test_a_new_runtime_keeps_nothing_from_the_execution_that_creates_it(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBEIC_TMP", str(tmp_path))
    script = r'''
const { ensureContainerRuntime } = await import(process.argv[1]);
const digest = 'sha256:' + '8'.repeat(64), calls = [];
function run(_cmd, args) {
  calls.push(args);
  const ok = stdout => ({status: 0, stdout: stdout || ''});
  if (args[0] === 'pull') return ok();
  if (args[0] === 'image') return ok(JSON.stringify([{
    Id: digest, RepoDigests: ['neutral.invalid/eda@' + digest], Config: {WorkingDir: '/work'}
  }]));
  if (args[0] === 'inspect') return {status: 1, stderr: 'error: no such object: vibeic-eda'};
  if (['run', 'exec'].includes(args[0])) return ok();
  throw Error('unexpected call ' + JSON.stringify(args));
}
const env = {VIBEIC_EDA_AUTO_BOOTSTRAP: '1'};
ensureContainerRuntime({env, run});
console.log(JSON.stringify({calls, env}));
'''
    result = subprocess.run(['node', '--input-type=module', '-e', script, MODULE.as_uri()],
                            text=True, capture_output=True, check=True)
    record = json.loads(result.stdout)
    created = next(call for call in record["calls"] if call[0] == "run")
    own = [record["env"]["VIBEIC_EXEC_TMP"], record["env"]["VIBEIC_RUN_DIR"]]
    # The creating execution's directories are removed when it exits; a
    # container that kept one as its working directory or environment fails
    # every later `docker exec` with "chdir to cwd ... no such file".
    assert not any(directory in item for item in created for directory in own)
    assert not Path(own[0]).exists() and not Path(own[1]).exists()
    assert f"{tmp_path.resolve()}:{tmp_path}" in created
    assert flag(created, "--user")


def test_a_runtime_left_on_a_removed_working_directory_is_recreated(tmp_path):
    script = r"""
const { ensureContainerRuntime } = await import(process.argv[1]);
const digest = 'sha256:' + '8'.repeat(64), calls = [];
function run(_cmd, args) {
  calls.push(args);
  const ok = stdout => ({status: 0, stdout: stdout || ''});
  if (args[0] === 'pull') return ok();
  if (args[0] === 'image') return ok(JSON.stringify([{
    Id: digest, RepoDigests: ['neutral.invalid/eda@' + digest], Config: {WorkingDir: '/work'}
  }]));
  const root = process.argv[2];
  if (args[0] === 'inspect') return ok(JSON.stringify([{
    Image: digest, Config: {WorkingDir: root + '/tmp/removed-run',
                            Labels: {'org.vibeic.mcp-managed': 'true'}},
    State: {Running: true}, HostConfig: {Memory: 34359738368, MemorySwap: 34359738368},
    Mounts: [{Type: 'bind', Source: root, Destination: root}]
  }]));
  if (['rm', 'run', 'exec'].includes(args[0])) return ok();
  throw Error('unexpected call ' + JSON.stringify(args));
}
ensureContainerRuntime({env: {VIBEIC_EDA_AUTO_BOOTSTRAP: '1', VIBEIC_TMP: process.argv[2]}, run});
console.log(JSON.stringify(calls));
"""
    root = str(tmp_path.resolve())
    result = subprocess.run(['node', '--input-type=module', '-e', script, MODULE.as_uri(), root],
                            text=True, capture_output=True, check=True)
    calls = json.loads(result.stdout)
    assert [call[0] for call in calls] == ['pull', 'image', 'inspect', 'rm', 'run', 'exec']
    created = next(call for call in calls if call[0] == 'run')
    assert flag(created, '--memory') == '34359738368'
    assert flag(created, '--memory-swap') == '34359738368'
    assert '--workdir' not in created
