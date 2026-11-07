import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
try:
    from librelane.state import DesignFormat
except ModuleNotFoundError as exc:
    if exc.name == "librelane":
        raise unittest.SkipTest("Requires the native LibreLane SDK") from exc
    raise
from librelane_plugins.librelane_plugin_vibeic.postroute_si import PostRouteSIClosure


class MeasuredState:
    def __init__(self, label, setup, **metrics):
        self.label = label
        self.metrics = {"si_setup_slack_ns": setup, "si_hold_slack_ns": .7,
                        "timing__setup__ws": .8, "timing__hold__ws": .07,
                        "route__drc_errors": 0, "route__antenna_violation__count": 0,
                        **metrics}

    def get_by_df(self, fmt):
        return self.label if fmt == DesignFormat.ODB else None


class ControlledClosure(PostRouteSIClosure):
    def __init__(self, moves):
        self.moves = iter(moves)
        self.calls = []

    def _measure(self, state, folder):
        return state, {"corner": state.label}, min(
            state.metrics["si_setup_slack_ns"], state.metrics["si_hold_slack_ns"])

    def _repair(self, state, spefs, iteration):
        self.calls.append((state.label, spefs["corner"]))
        return next(self.moves)


class ClosureTests(unittest.TestCase):
    def run_case(self, initial, moves):
        closure = ControlledClosure(moves)
        views, metrics = closure.run(initial)
        return closure, views[DesignFormat.ODB], metrics

    def test_pass_needs_no_repair(self):
        closure, label, _ = self.run_case(MeasuredState("clean", .01), [])
        self.assertEqual((closure.calls, label), ([], "clean"))

    def test_fresh_window_follows_each_improved_state(self):
        closure, label, metrics = self.run_case(MeasuredState("initial", -.2),
            [MeasuredState("first", -.1), MeasuredState("pass", .01)])
        self.assertEqual(closure.calls, [("initial", "initial"), ("first", "first")])
        self.assertEqual((label, metrics["si_setup_slack_ns"]), ("pass", .01))

    def test_regression_or_plateau_keeps_best(self):
        for value in (-.1, -.11):
            with self.subTest(value=value):
                closure, label, _ = self.run_case(MeasuredState("initial", -.2),
                    [MeasuredState("best", -.1), MeasuredState("worse", value)])
                self.assertEqual((label, len(closure.calls)), ("best", 2))

    def test_no_change_stops_without_rerouting(self):
        closure, label, _ = self.run_case(MeasuredState("initial", -.2), [None])
        self.assertEqual((label, len(closure.calls)), ("initial", 1))

    def test_original_limits_remain_required(self):
        for key, value in [("timing__hold__ws", -.001), ("timing__setup__ws", -.001),
                           ("route__drc_errors", 1), ("route__antenna_violation__count", 1)]:
            with self.subTest(key=key):
                _, label, _ = self.run_case(MeasuredState("initial", -.2),
                    [MeasuredState("invalid", .01, **{key: value})])
                self.assertEqual(label, "initial")

    def test_three_iteration_bound_retains_native_failure(self):
        closure, label, metrics = self.run_case(MeasuredState("initial", -.4),
            [MeasuredState("one", -.3), MeasuredState("two", -.2),
             MeasuredState("three", -.1), MeasuredState("four", .01)])
        self.assertEqual((len(closure.calls), label), (3, "three"))
        self.assertLess(metrics["si_setup_slack_ns"], 0)


if __name__ == "__main__":
    unittest.main()
