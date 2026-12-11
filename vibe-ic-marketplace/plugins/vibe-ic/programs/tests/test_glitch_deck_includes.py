"""Step 70 decks include only the cells and device models they reach (same circuit, a fraction of the parse)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import glitch_noise as glitch

CELLS = """* NGSPICE file created from cells
.subckt inv_1 A VGND VPWR Y
 X0 Y A VGND VGND nfet w=650000u l=150000u
 X1 Y A VPWR VPWR pfet w=1e+06u l=150000u
.ends

.subckt buf_1 A VGND VPWR X
 X0 m A VGND VGND nfet w=420000u l=150000u
 X1 m A VPWR VPWR pfet w=420000u l=150000u
 X2 X m VGND VGND nfet w=650000u l=150000u
 X3 X m VPWR VPWR pfet w=1e+06u l=150000u
.ends

.subckt nand_1 A B VGND VPWR Y
 X0 Y A VGND VGND wide w=650000u l=150000u
.ends
"""
MODELS = """* device models
.param mc_switch=0
.param slope_n=2e-3
.param slope_wide = {slope_n*2}
.param slope_unused = 5
.temp 25
.subckt nfet d g s b
+
.param  l = 1 w = 1
mn d g s b nfet_model l = {l} w = {w}
.model nfet_model.1 nmos
* flag parameters
+ lmin = 1e-7 lmax = 2e-7 wmin = 4e-7 wmax = 7e-7
+ vth0 = {0.5+mc_switch*slope_n}
.model nfet_model.2 nmos
+ lmin = 1e-7 lmax = 2e-7 wmin = 7e-7 wmax = 9e-7
+ vth0 = 0.4
.ends nfet
.subckt pfet d g s b
mp d g s b pfet_model l = 1 w = 1
.model pfet_model.1 pmos
+ vth0 = -0.5
.ends pfet
.subckt wide d g s b
mw d g s b wide_model l = 1 w = 1
.model wide_model.1 nmos
+ vth0 = {slope_wide}
.ends wide
.subckt other d g s b
mo d g s b other_model l = 1 w = 1
.model other_model.1 nmos
+ vth0 = {slope_unused}
.ends other
"""


def _deck(tmp_path, cells="cells.sp", models="models.sp", body=None):
    (tmp_path / "cells.sp").write_text(CELLS)
    (tmp_path / "models.sp").write_text(MODELS)
    body = body or "Xvic a 0 vdd y inv_1\nXrcv y 0 vdd z buf_1\nR1 z 0 1k\n.control\ntran 2p 20n\n.endc\n.end\n"
    return (f"* title\n.include {tmp_path / models}\n.include {tmp_path / cells}\n.option wnflag=1\n{body}")


def test_deck_includes_keep_only_the_cells_the_deck_names_and_what_they_reach(tmp_path):
    text = _deck(tmp_path)
    cut = glitch.deck_includes(text, tmp_path / "deck")
    models, cells = [Path(line.split()[1]).read_text() for line in cut.splitlines()[1:3]]
    assert cut.splitlines()[0] == "* title" and cut.splitlines()[3:] == text.splitlines()[3:]
    assert ".subckt inv_1" in cells and ".subckt buf_1" in cells and "nand_1" not in cells
    assert ".subckt nfet" in models and ".subckt pfet" in models
    assert ".subckt wide" not in models and ".subckt other" not in models
    # every bin of a reached model stays, and so does the chain of parameters its cards use
    assert ".model nfet_model.1" in models and ".model nfet_model.2" in models
    assert ".param mc_switch=0" in models and ".param slope_n=2e-3" in models
    assert "slope_wide" not in models and "slope_unused" not in models
    assert ".temp 25" in models
    # a '+' line after a comment still belongs to its card
    assert "+ lmin = 1e-7 lmax = 2e-7 wmin = 4e-7 wmax = 7e-7" in models and "flag parameters" not in models


def test_deck_includes_follow_a_param_through_the_cell_a_deck_reaches(tmp_path):
    cut = glitch.deck_includes(_deck(tmp_path, body="Xv a 0 vdd y nand_1\n.end\n"), tmp_path / "deck")
    models = Path(cut.splitlines()[1].split()[1]).read_text()
    assert ".subckt wide" in models and ".param slope_wide = {slope_n*2}" in models and ".param slope_n=2e-3" in models
    assert ".subckt nfet" not in models and "slope_unused" not in models


def test_deck_includes_are_written_once_per_content_and_cached(tmp_path):
    text = _deck(tmp_path)
    first = glitch.deck_includes(text, tmp_path / "deck")
    stamp = {p.name: p.stat().st_mtime_ns for p in (tmp_path / "deck").iterdir()}
    assert glitch.deck_includes(text, tmp_path / "deck") == first
    assert {p.name: p.stat().st_mtime_ns for p in (tmp_path / "deck").iterdir()} == stamp


def test_deck_includes_leave_a_deck_alone_when_it_cannot_cut_it(tmp_path):
    text = _deck(tmp_path)
    (tmp_path / "models.sp").write_text(".lib /somewhere/sky130.lib tt\n" + MODELS)
    assert glitch.deck_includes(text, tmp_path / "deck") == text
    (tmp_path / "models.sp").write_text(MODELS)
    (tmp_path / "cells.sp").write_text(CELLS + ".include extra.sp\n")
    assert glitch.deck_includes(text, tmp_path / "deck") == text
    (tmp_path / "cells.sp").write_text(CELLS.replace(".ends\n\n.subckt buf_1", ".subckt buf_1", 1))
    assert glitch.deck_includes(text, tmp_path / "deck") == text  # a nested subcircuit
    assert glitch.deck_includes(text.replace(str(tmp_path / "cells.sp"), "/missing/cells.sp"), tmp_path / "deck") \
        == text.replace(str(tmp_path / "cells.sp"), "/missing/cells.sp")
    plain = "* title\n.option wnflag=1\nR1 a 0 1k\n.end\n"
    assert glitch.deck_includes(plain, tmp_path / "deck") == plain


def test_every_deck_of_a_case_names_the_cut_files_and_keeps_its_circuit(monkeypatch, tmp_path):
    import re
    from types import SimpleNamespace

    cut = tmp_path / "views"
    cut.mkdir()
    (cut / "cells.sp").write_text(CELLS)
    (cut / "models.sp").write_text(MODELS)

    def make_deck(case, spef, libs, cells, models, *args, shifts, **kwargs):
        shifted = "6.1e-09" if any(shifts.values()) else "6e-09"
        text = (f"* glitch\n.include {models}\n.include {cells}\n.option wnflag=1\nVSUP vdd 0 1.8\n"
                f"Xv a 0 vdd y inv_1\nVS1 a 0 PWL(0 0 {shifted} 0 7e-09 1.8)\nVS2 b 0 PWL(0 0 6e-09 0 7e-09 1.8)\n")
        return text, ["n_y"], ["a", "b"]
    monkeypatch.setattr(glitch, "deck", make_deck)
    decks = {}

    def run(argv, cwd):
        path = Path(argv[-1])
        text = path.read_text()
        decks[path.name] = text
        wave = Path(re.search(r"wrdata (\S+)", text)[1])
        rows = [f"{20e-9 * i / 200:.6g} {0.1 if i > 60 else 0.0} {1.8 if i > 60 else 0.0} {1.8 if i > 80 else 0.0} {i}"
                for i in range(201)]
        wave.write_text("\n".join(rows) + "\n")
        return SimpleNamespace(returncode=0, stdout="No. of Data Rows : 201\n", stderr="")
    case = {"net": "v", "state": "low", "aggressors": [{"net": "a"}, {"net": "b"}]}
    spef = {"nets": {"v": {"sinks": [{"inst": "u_rx", "pin": "A", "node": "y"}]}}}
    result = glitch.simulate_case(case, spef, [{"voltage": 1.8}], str(cut / "cells.sp"), str(cut / "models.sp"),
                                  "VPWR", "VGND", {}, tmp_path / "case", run, tmp_path)
    assert result.get("receiver_max_v") is not None, result
    assert set(decks) == {"probe.sp", "aligned.sp"}
    for text in decks.values():
        head = text.splitlines()
        assert head[1] == f".include {tmp_path / 'case' / 'include' / 'models_deck.sp'}"
        assert head[2] == f".include {tmp_path / 'case' / 'include' / 'cells_deck.sp'}"
    assert "nand_1" not in (tmp_path / "case" / "include" / "cells_deck.sp").read_text()
    assert "6.1e-09" in decks["aligned.sp"] and "6.1e-09" not in decks["probe.sp"]
