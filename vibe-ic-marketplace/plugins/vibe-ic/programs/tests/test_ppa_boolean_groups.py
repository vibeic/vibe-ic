import pytest

import ppa_area_threshold_check as area


@pytest.mark.parametrize("prompt,cells,wires,expected", [
    ("Reduce either wires or cells by at least 10%.", 10, 3, "PASS"),
    ("Reduce by 10% for either cells or wires.", 3, 10, "PASS"),
    ("Reduce wires or cells by 10%.", 9, 9, "BLOCK"),
    ("Reduce wires by 10%. Cells must drop by 12%.", 12, 3, "BLOCK"),
    ("Reduce either wires or cells by >=10%.", 10, 3, "PASS"),
    ("Reduce (wires or cells) by 10%.", 10, 3, "PASS"),
    ("Reduce wires and cells by 10%.", 9, 10, "BLOCK"),
    ("Reduce (wires by 10% or cells by 12%) and wires by 20%.", 13, 10, "BLOCK"),
    ("Reduce (wires by 10% or cells by 12%) and wires by 20%.", 1, 20, "PASS"),
    ("Reduce cells by 10% or (wires by 12% and cells by 5%).", 4, 12, "BLOCK"),
    ("Reduce cells by 10% or (wires by 12% and cells by 5%).", 5, 12, "PASS"),
    ("Reduce wires by 10% or cells by 12%. Separately reduce wires by 20%.", 12, 2, "BLOCK"),
    ("Reduce (wires by 10% or cells by 12%) and wires by 10%.", 12, 2, "BLOCK"),
    ("Reduce either wires or cells by 10% and wires by 20%.", 12, 2, "BLOCK"),
    ("Reduce wires by 10% or cells by 12%.", -1, 20, "BLOCK"),
])
def test_source_groups(prompt, cells, wires, expected):
    parsed = area.parse_threshold_clauses_from_prompt(prompt)
    assert area.decide_clauses(cells, wires, *parsed)[0] == expected


@pytest.mark.parametrize("cells,wires,expected", [
    (0, 0, "BLOCK"),
    (12, 20, "PASS"),
    (0, 10, "NOT_APPLICABLE"),
    (-1, 20, "BLOCK"),
])
def test_unclear_grouping(monkeypatch, cells, wires, expected):
    prompt = "Reduce wires by 10% or cells by 12% and wires by 20%."
    monkeypatch.setattr(area, "_docker_available", lambda: True)
    monkeypatch.setattr(area, "_container_running", lambda _: True)
    stats = iter(["100 cells\n100 wires", f"{100 - cells} cells\n{100 - wires} wires"])
    monkeypatch.setattr(area, "synth_stat_in_container", lambda *a, **kw: (next(stats), ""))
    rc, report = area.run_ppa_area_threshold("a", "b", "unit", prompt, None, None, "unused")
    assert report["verdict"] == expected
    assert rc == int(expected == "BLOCK")
    assert ("clarif" in report["reason"]) == (expected == "NOT_APPLICABLE")
    assert [row["threshold_pct"] for row in report["clauses"]] == [10, 12, 20]


def test_grouped_report_keeps_each_limit(monkeypatch):
    monkeypatch.setattr(area, "_docker_available", lambda: True)
    monkeypatch.setattr(area, "_container_running", lambda _: True)
    stats = iter(["100 cells\n100 wires", "100 cells\n90 wires"])
    monkeypatch.setattr(area, "synth_stat_in_container", lambda *a, **kw: (next(stats), ""))
    rc, report = area.run_ppa_area_threshold(
        "a", "b", "unit", "Reduce (wires by 10% or cells by 12.5%) and cells by 20%.",
        None, None, "unused")
    assert rc == 1 and report["verdict"] == "BLOCK"
    assert [(row["threshold_pct"], row["metric"]) for row in report["clauses"]] == [
        (10, "wires"), (12.5, "cells"), (20, "cells")]


def test_nested_unmeasured_and_growth():
    parsed = area.parse_threshold_clauses_from_prompt(
        "Reduce (wires by 10% or cells by 12%) and cells by 20%.")
    assert area.decide_clauses(None, 10, *parsed)[0] == "NOT_APPLICABLE"
    assert area.decide_clauses(20, -1, *parsed)[0] == "BLOCK"
