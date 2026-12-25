"""Selected containers run tools without a software image authenticity gate."""
from __future__ import annotations

import json
import os
import sys
import subprocess

import pytest

import _container_exec as ce
import _docker_watchdog as dw
import _eda_pin


@pytest.fixture
def native_exec(monkeypatch, tmp_path):
    calls = tmp_path / "docker_calls.jsonl"
    docker = tmp_path / "docker"
    docker.write_text(
        f"#!{sys.executable}\n"
        "import json,os,sys\n"
        "with open(os.environ['DOCKER_CALLS'], 'a') as stream:\n"
        "    stream.write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "args = sys.argv[1:]\n"
        "if len(args) < 3 or args[0] != 'exec': sys.exit(1)\n"
        "index = 1\n"
        "while args[index].startswith('-'):\n"
        "    flag, value = args[index:index+2]\n"
        "    if flag in ('-e', '--env'): key, val = value.split('=', 1); os.environ[key] = val\n"
        "    elif flag in ('-w', '--workdir'): os.chdir(value)\n"
        "    index += 2\n"
        "command = args[index+1:]\n"
        "os.execvp(command[0], command)\n"
    )
    docker.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("DOCKER_CALLS", str(calls))
    monkeypatch.delenv("VIBEIC_A4_FRESH_PROBES", raising=False)

    def refuse_if_consulted(*args, **kwargs):
        raise AssertionError("image authentication must not decide whether a tool runs")

    monkeypatch.setattr(_eda_pin, "container_image_digest", refuse_if_consulted)
    return calls


def test_selected_container_and_exec_options_are_preserved(native_exec):
    assert ce.docker_exec_argv("selected", "cat", "/work/result", opts=("-w", "/work")) == [
        "docker", "exec", *ce._vtmp.container_env(),
        "-w", "/work", "selected", "cat", "/work/result"
    ]


@pytest.mark.parametrize("flag", ["-w", "--workdir"])
def test_explicit_workdir_runs_native_command_with_one_cwd(native_exec, tmp_path, flag):
    explicit = tmp_path / "caller"
    explicit.mkdir()
    argv = ce.docker_exec_argv("selected", "pwd", opts=("-u", "1000:1000", flag, str(explicit)))
    assert sum(token in {"-w", "--workdir"} for token in argv) == 1
    completed = subprocess.run(argv, capture_output=True, text=True, check=True)
    assert completed.stdout.strip() == str(explicit)


@pytest.mark.parametrize("option", ["--workdir=/work", "-w=/work", "-w/work"])
def test_explicit_workdir_inline_form_keeps_caller_option(native_exec, option):
    argv = ce.docker_exec_argv("selected", "pwd", opts=(option,))
    assert argv[-3:] == [option, "selected", "pwd"]
    assert "-w" not in argv


def test_no_explicit_workdir_keeps_scratch_default(native_exec):
    argv = ce.docker_exec_argv("selected", "pwd", opts=("-e", "MARK=-w"))
    assert argv[argv.index("-w") + 1] == str(ce._vtmp.scratch())
    assert argv.count("-w") == 1


def test_other_option_value_is_not_workdir_flag(native_exec):
    argv = ce.docker_exec_argv("selected", "pwd", opts=("--env-file", "-w"))
    assert argv[-6:] == ["-w", str(ce._vtmp.scratch()), "--env-file", "-w", "selected", "pwd"]


@pytest.mark.parametrize("opts", [
    ("-iw", "/work"),
    ("-itw/work",),
    ("-ditw=/work",),
    ("-di", "-tw", "/work"),
    ("-ie", "MARK=-w", "-uwho", "-tw", "/work"),
])
def test_clustered_workdir_suppresses_only_scratch_default(native_exec, opts):
    argv = ce.docker_exec_argv("selected", "pwd", opts=opts)
    assert argv == ["docker", "exec", *ce._vtmp.container_env(), *opts, "selected", "pwd"]


@pytest.mark.parametrize("opts", [
    ("-ie", "-w"),
    ("-ite-w",),
    ("-iu", "-w"),
    ("--env=-w",),
    ("--env-file", "-w"),
    ("--", "-w"),
])
def test_workdir_like_values_and_terminator_keep_scratch_default(native_exec, opts):
    argv = ce.docker_exec_argv("selected", "pwd", opts=opts)
    assert argv == ["docker", "exec", *ce._vtmp.container_env(), "-w", str(ce._vtmp.scratch()),
                    *opts, "selected", "pwd"]


def test_multiple_caller_workdirs_remain_ordered(native_exec):
    opts = ("-w", "/first", "-itw/second")
    assert ce.docker_exec_argv("selected", "pwd", opts=opts) == [
        "docker", "exec", *ce._vtmp.container_env(), *opts, "selected", "pwd"]


def test_command_arguments_do_not_choose_docker_exec_workdir(native_exec):
    assert ce.docker_exec_argv("selected", "printf", "-w", "/work") == [
        "docker", "exec", *ce._vtmp.container_env(), "-w", str(ce._vtmp.scratch()),
        "selected", "printf", "-w", "/work"]


@pytest.mark.parametrize("native_rc", [0, 7, 125])
def test_native_stdout_stderr_and_exit_code_are_returned(native_exec, native_rc):
    result = ce.run_in_container(
        "selected", f"printf 'native output'; printf 'native stderr' >&2; exit {native_rc}",
        deadline_s=5, shell=("bash", "-c"))
    assert result.returncode == native_rc
    assert result.stdout == "native output"
    assert result.stderr == "native stderr"
    assert ce.describe_result(result, 5) is None
    commands = [json.loads(line) for line in native_exec.read_text().splitlines()]
    assert any(command[command.index("selected"):][:5] == ["selected", "timeout", "-k", "5", "5"]
               for command in commands)


def test_deadline_still_stops_the_native_process(native_exec):
    result = ce.run_in_container("selected", "sleep 20", deadline_s=1,
                                 kill_grace_s=1, shell=("bash", "-c"))
    assert result.returncode == ce.TIMEOUT_EXPIRED_RC
    assert "deadline of 1s expired" in ce.describe_result(result, 1)


@pytest.mark.parametrize("native_rc", [0, 7, 125])
def test_supervised_native_result_and_pidfile_cleanup(native_exec, monkeypatch, tmp_path, native_rc):
    pidfile = tmp_path / "native-job.pid"
    monkeypatch.setattr(dw, "new_job_pidfile", lambda: str(pidfile))
    result = ce.run_in_container_supervised(
        "selected", f"printf 'native supervised output'; exit {native_rc}",
        ceiling_s=5, poll_s=0.05, stall_looks=20, shell=("bash", "-c"))
    assert result.returncode == native_rc
    assert result.stdout == "native supervised output"
    assert not pidfile.exists()
    commands = [json.loads(line) for line in native_exec.read_text().splitlines()]
    assert any(command[command.index("selected"):][:3] == ["selected", "bash", "-c"] for command in commands)
    assert any("rm -f" in command[-1] for command in commands)
