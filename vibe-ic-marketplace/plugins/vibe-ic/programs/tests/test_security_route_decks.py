"""Security decks: shared decks on both routes, <route>/ decks only on their own route."""

import pytest

import flow_native_adapters
import flow_security


@pytest.mark.parametrize("target,expected", [
    ("shippable_gds", {"shared.sby", "chip.sby"}),
    ("gds", {"shared.sby", "chip.sby"}),
    ("ip_hardmacro", {"shared.sby", "macro.sby"}),
    (None, {"shared.sby"}),
])
def test_route_decks(tmp_path, monkeypatch, target, expected):
    shipped = tmp_path / "input/verification/formal/security"
    (shipped / "ic").mkdir(parents=True)
    (shipped / "ip").mkdir()
    (shipped / "shared.sby").write_text("")
    (shipped / "ic/chip.sby").write_text("")
    (shipped / "ip/macro.sby").write_text("")
    seen = {}

    def formal(project, directory, tool, commands):
        seen["paths"] = {p.name for p in tool["properties"]}
        return {"metrics": {}, "detail": "", "native_steps": []}
    monkeypatch.setattr(flow_native_adapters, "formal", formal)
    flow_security.requirements(tmp_path, tmp_path / "work", {"adapter": "security_requirements"},
                               {"delivery_target": target} if target else None)
    assert seen["paths"] == expected
