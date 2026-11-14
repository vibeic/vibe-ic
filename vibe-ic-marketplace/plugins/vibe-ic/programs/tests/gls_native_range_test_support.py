import inspect
import json
import subprocess


def bind_with_ranges(bind, *args, port_ranges, **kwargs):
    if "port_ranges" in inspect.signature(bind).parameters:
        kwargs["port_ranges"] = port_ranges
    return bind(*args, **kwargs)


def yosys_ranges(tmp_path, model, top):
    source = tmp_path / "routed.v"
    script = tmp_path / "ranges.ys"
    result = tmp_path / "ranges.json"
    source.write_text(model)
    script.write_text(f'read_verilog -sv -lib -icells "{source}"\nwrite_json "{result}"\n')
    run = subprocess.run(["yosys", "-s", str(script)], capture_output=True, text=True)
    assert run.returncode == 0, run.stdout + run.stderr
    return json.loads(result.read_text())["modules"][top]["ports"]
