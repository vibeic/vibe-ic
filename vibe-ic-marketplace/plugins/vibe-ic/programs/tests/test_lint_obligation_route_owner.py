"""Explicit warning requirements only enter routes whose native owner enforces them."""
import pytest

import flow_engine as engine
import flow_engine_frontend as frontend
import task_nature_route as router


OBLIGATIONS = [{"category": "WIDTH", "excerpt": "Correct all width mismatches."}]


@pytest.mark.parametrize("target", ["ip_hardmacro", "gds", "shippable_gds", "foundry_handoff"])
def test_structured_physical_rejects_unconsumed_lint_requirement(tmp_path, target):
    prompt = "Correct all width mismatches. Deliver a physical design."
    ordinary = router.route_decision_receipt(prompt, nature="spec_generation", delivery_target=target)
    explicit = router.route_decision_receipt(prompt, nature="spec_generation", delivery_target=target,
                                              lint_obligations=OBLIGATIONS)
    table = engine.read_json(engine.TABLE)
    features = engine.design_features(tmp_path, ordinary, table)
    rows = engine.select_steps(table, ordinary, features, None, None)
    lint = next(row for row in rows if row["name"] == "rtl_validation_and_lint")
    native = engine.route_tool(lint["tool"], features, ordinary)
    assert native["kind"] == "librelane"
    assert native["steps"] == ["Verilator.Lint", "Checker.LintTimingConstructs",
                               "Checker.LintErrors", "Checker.LintWarnings"]
    for route in (explicit, {**ordinary, "lint_error_categories": ["WIDTH"]}):
        with pytest.raises(ValueError, match="unsupported by the selected native lint tool"):
            engine.select_steps(table, route, features, None, None)


@pytest.mark.parametrize("target,route_flag", [("ip_hardmacro", "ip"), ("shippable_gds", "ic")])
@pytest.mark.parametrize("input_contract", ["original", "structured"])
def test_public_physical_lint_option_cannot_silently_pass(tmp_path, capsys, target, route_flag, input_contract):
    rc = frontend.phase_main([str(tmp_path), "--route", route_flag, "--delivery-target", target,
                             "--rtl-input", input_contract, "--entry-step", "2", "--exit-step", "2",
                             "--lint-error-categories", "WIDTH"])
    assert rc == 2
    assert "unsupported by the selected native lint tool" in capsys.readouterr().err
    assert not (tmp_path / "steps/rtl_validation_and_lint/result.json").exists()


def test_structured_rtl_retains_category_aware_owner(tmp_path):
    prompt = "Correct all width mismatches. Deliver RTL."
    route = router.route_decision_receipt(prompt, nature="spec_generation", delivery_target="rtl",
                                           lint_obligations=OBLIGATIONS)
    table = engine.read_json(engine.TABLE)
    features = engine.design_features(tmp_path, route, table)
    rows = engine.select_steps(table, route, features, None, None)
    lint = next(row for row in rows if row["name"] == "rtl_validation_and_lint")
    assert engine.route_tool(lint["tool"], features, route) == {"kind": "adapter", "function": "rtl_validate"}
