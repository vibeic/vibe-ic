import pytest

from test_glitch_noise import SPEF, engine, glitch, library, pdk_holding


@pytest.mark.parametrize("renamed", [False, True])
def test_distributed_endpoints_cannot_pass_either_bound(tmp_path, renamed):
    text = SPEF.replace("4 *1:1 *2:1 0.004", "4 *1:1 *2:1 0.002\n5 *1:1 *2:2 0.002")
    text = text.replace("2 *2:1 *1:1 0.004", "2 *2:1 *1:1 0.002\n3 *2:2 *1:1 0.002")
    text = text.replace("1 *5:Y *2:1 10", "1 *5:Y *2:1 10\n2 *2:1 *2:2 1000")
    if renamed:
        text = text.replace("aggr", "source_far").replace("victim", "wire_new")
    path = tmp_path / "fixture.spef"
    path.write_text(text)
    libs = [library(tmp_path, vil=1.5, vih=3.5)]

    def run(argv, cwd):
        assert argv[0] != "ngspice", "collapsed linear deck must not run for this case"
        return engine(argv, cwd)

    _, cases, report = glitch.analyze_corner(path, libs, run, tmp_path / "run", pdk_holding(100.0))
    core = [c for c in cases if c["scope"] == "core"]
    assert {c["state"] for c in core} == {"high", "low"}
    assert report["safe_by_bound"] == 0
    assert all(c["reason"] == "pending" for c in core)
    assert all(c["bound_v"] < 1.5 for c in core)  # an estimate is still useful
