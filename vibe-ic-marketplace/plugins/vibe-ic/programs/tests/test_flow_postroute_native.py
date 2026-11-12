import json
import sys
from types import ModuleType, SimpleNamespace

import pytest

import flow_engine as engine


@pytest.mark.parametrize("failure", ["Vibeic.PostRouteSizing", "OpenROAD.DetailedPlacement",
                                    "OpenROAD.DetailedRouting"])
def test_refused_postroute_candidate_retains_every_incoming_view(tmp_path, monkeypatch, failure):
    class State(dict):
        def __init__(self, values, overrides=None, metrics=None):
            super().__init__({**values, **(overrides or {})})
            self.metrics = metrics or {}

        def dumps(self):
            return json.dumps({**self, 'metrics': self.metrics})

    class Refused(Exception):
        pass

    incoming = State({'odb': 'routed.odb', 'def': 'routed.def', 'spef': 'routed.spef',
                      'nl': 'routed.v', 'pnl': 'routed.pnl.v', 'sdf': 'routed.sdf'},
                     metrics={'routing_drc': 0})

    def native_step(name):
        class NativeStep:
            inputs = ['odb']
            outputs = list(incoming)

            def __init__(self, config, state):
                self.state = state

            def run(self, state):
                if name == failure:
                    raise Refused('DPL-0033: candidate refused')
                return {'odb': 'candidate.odb'}, {}

            def start(self, **kwargs):
                views, metrics = self.run(self.state)
                return State({**self.state, **views}, metrics={**self.state.metrics, **metrics})

        return NativeStep

    steps = ModuleType('librelane.steps')
    steps.Step = SimpleNamespace(factory=SimpleNamespace(get=native_step))
    steps.StepError = Refused
    steps.StepException = type('StepException', (Exception,), {})
    monkeypatch.setitem(sys.modules, 'librelane.steps', steps)
    monkeypatch.setattr(engine.importlib, 'import_module', lambda name: None)
    chain = engine.NativeChain(tmp_path, {'delivery_target': 'ip_hardmacro'})
    chain.owner = SimpleNamespace(config={}, gating_config_vars={})
    chain.state = incoming
    monkeypatch.setattr(chain, 'prepare', lambda **kwargs: None)
    row = next(row for row in engine.read_json(engine.TABLE)['steps']
               if row['name'] == 'post_route_timing_repair')
    result = chain.execute(tmp_path / 'repair', row['tool'])
    assert engine.evaluate(result, []) == 'FAIL'
    assert result.exit_code == 1
    assert dict(chain.state) == dict(incoming)
    assert chain.state.metrics == incoming.metrics
    saved = json.loads((tmp_path / 'repair/state_out.json').read_text())
    assert saved == {**incoming, 'metrics': incoming.metrics}


@pytest.mark.parametrize("grt_repair", [False, True])
@pytest.mark.parametrize("changed", [None, 0, 1])
@pytest.mark.parametrize("rules_changed", [0, 1, 2, 9])
def test_post_route_extraction_uses_repaired_rerouted_state_with_fillers(
        tmp_path, monkeypatch, grt_repair, changed, rules_changed):
    events = []

    class State(dict):
        def __init__(self, values, metrics=None):
            super().__init__(values)
            self.metrics = metrics or {}

        def dumps(self):
            return json.dumps({**self, 'metrics': self.metrics})

    class NativeStep:
        inputs = outputs = []

        def __init__(self, config, state):
            self.state = state

        def start(self, **kwargs):
            views, metrics = self.run(self.state)
            return State({**self.state, **views}, {**self.state.metrics, **metrics})

    class Repair(NativeStep):
        def run(self, state):
            events.append('repair')
            return ({'odb': 'repaired-unrouted'} if changed != 0 else {},
                    {'vibeic__postroute__changed': changed} if changed is not None else {})

    class ExtractBefore(NativeStep):
        def run(self, state):
            events.append('extract_before')
            assert state['odb'] == 'routed-with-fillers'
            return {'spef': 'input-routed-spef'}, {}

    def transform(name, expected, output):
        class Transform(NativeStep):
            def run(self, state):
                assert state['odb'] == expected
                events.append(name)
                return {'odb': output}, {}
        return Transform

    class Extract(NativeStep):
        def run(self, state):
            events.append('extract')
            assert state['odb'] == 'repaired-rerouted-and-refilled'
            return {'spef': f"extracted:{state['odb']}"}, {}

    class RuleRepair(NativeStep):
        def run(self, state):
            events.append('rule_repair')
            edits = events.count('rule_repair') <= rules_changed
            return ({'odb': 'rules-repaired-nets-reopened'} if edits else {},
                    {'vibeic__postroute__design_rules_changed': int(edits)})

    class ExtractRules(NativeStep):
        def run(self, state):
            events.append('rule_extract')
            assert state['odb'] == 'rules-refilled'
            return {'spef': f"extracted:{state['odb']}"}, {}

    class Timing(NativeStep):
        def run(self, state):
            if changed == 0 and not rules_changed:
                assert state['odb'] == 'routed-with-fillers'
                assert state['spef'] == 'input-routed-spef'
            else:
                assert state['spef'] == f"extracted:{state['odb']}"
            events.append('timing')
            return {}, {'timing__setup__ws': 0}

    registry = {
        'OpenROAD.RCX': Extract, 'OpenROAD.STAPostPNR': Timing,
        'Vibeic.RCXBeforeRepair': ExtractBefore,
        'Vibeic.PostRouteSizing': Repair, 'Vibeic.PostRouteRepair': Repair,
        'OpenROAD.DetailedPlacement': transform('place', 'repaired-unrouted', 'legalized'),
        'OpenROAD.GlobalRouting': transform('global_route', 'legalized', 'global-routed'),
        'OpenROAD.RepairDesignPostGRT': transform('repair_grt_design', 'global-routed', 'grt-design-repaired'),
        'OpenROAD.ResizerTimingPostGRT': transform('repair_grt_timing', 'grt-design-repaired', 'grt-timing-repaired'),
        'OpenROAD.DetailedRouting': transform('detail_route',
            'grt-timing-repaired' if grt_repair else 'global-routed', 'detail-routed'),
        'OpenROAD.FillInsertion': transform('fill', 'detail-routed', 'repaired-rerouted-and-refilled'),
        'Vibeic.RoutedDesignRuleRepair': RuleRepair,
        'Vibeic.GlobalRoutingAfterRuleRepair': transform(
            'rule_global_route', 'rules-repaired-nets-reopened', 'rules-global-routed'),
        'Vibeic.DetailedRoutingAfterRuleRepair': transform(
            'rule_detail_route', 'rules-global-routed', 'rules-detail-routed'),
        'Vibeic.FillInsertionAfterRuleRepair': transform(
            'rule_fill', 'rules-detail-routed', 'rules-refilled'),
        'Vibeic.RCXAfterRuleRepair': ExtractRules,
    }
    steps = ModuleType('librelane.steps')
    steps.Step = SimpleNamespace(factory=SimpleNamespace(get=registry.get))
    steps.StepError = type('StepError', (Exception,), {})
    steps.StepException = type('StepException', (Exception,), {})
    monkeypatch.setitem(sys.modules, 'librelane.steps', steps)

    def load(name):
        pass

    monkeypatch.setattr(engine.importlib, 'import_module', load)
    chain = engine.NativeChain(tmp_path, {'delivery_target': 'ip_hardmacro'})
    chain.config = {'RUN_POST_GRT_DESIGN_REPAIR': grt_repair,
                    'RUN_POST_GRT_RESIZER_TIMING': grt_repair}
    chain.owner = SimpleNamespace(config=chain.config, gating_config_vars={
        'OpenROAD.RepairDesignPostGRT': ['RUN_POST_GRT_DESIGN_REPAIR'],
        'OpenROAD.ResizerTimingPostGRT': ['RUN_POST_GRT_RESIZER_TIMING'],
    })
    chain.state = State({'odb': 'routed-with-fillers'})
    monkeypatch.setattr(chain, 'prepare', lambda **kwargs: None)
    row = next(row for row in engine.read_json(engine.TABLE)['steps']
               if row['name'] == 'post_route_timing_repair')
    result = chain.execute(tmp_path / 'step', row['tool'])
    assert result.exit_code == 0
    assert engine.evaluate(result, []) == 'PASS'
    # The closing design-rule pass always measures the final route; only its
    # own edits reopen routing, and timing reads whichever extraction is last.
    # Its reroute can load another net, so it repeats until it edits nothing,
    # three rounds at most.
    reroute = ['rule_global_route', 'rule_detail_route', 'rule_fill', 'rule_extract']
    rounds = min(rules_changed + 1, 3)
    closing = [event for number in range(1, rounds + 1)
               for event in ['rule_repair', *(reroute if number <= rules_changed else [])]] + ['timing']
    assert events == (['extract_before', 'repair'] if changed == 0 else
                     ['extract_before', 'repair', 'place', 'global_route',
                      *(['repair_grt_design', 'repair_grt_timing'] if grt_repair else []),
                      'detail_route', 'fill', 'extract']) + closing
    names = [step['name'] for step in result.native_steps]
    group = row['tool']['repeat_while_changed']['steps']
    last = row['tool']['steps'].index(group[-1]) + 1
    assert names == row['tool']['steps'][:last] + group * (rounds - 1) + row['tool']['steps'][last:]
    repaired = [step for step in result.native_steps if step['name'] in {
        'OpenROAD.RepairDesignPostGRT', 'OpenROAD.ResizerTimingPostGRT'}]
    assert all(step['ran'] == (grt_repair and changed != 0) for step in repaired)


def test_routed_sizing_sizes_weak_drivers_left_by_routed_repair_design():
    """OpenROAD repair_design does not resize drivers on detailed-routing parasitics."""
    from pathlib import Path
    step = Path(engine.__file__).parent / "librelane_plugins/librelane_plugin_vibeic"
    script = (step / "postroute_sizing.tcl").read_text()
    source = script.index("source [file join [file dirname [info script]] bounded_drive_strength.tcl]")
    design = script.index("log_cmd repair_design")
    gate = script.index("if {[info exists ::env(VIBEIC_PRR_BOUNDED_DRIVE_STRENGTH)]")
    sizing = script.index("vic_bounded_drive_strength", gate)
    assert source < design < gate < sizing < script.index("log_cmd repair_timing")
    assert "[dict size [vic_slew_violating_nets gate]] > 0" in script[gate:sizing]
    # The whole design is rerouted afterwards: the census that selects and
    # judges a swap keeps repair_design's slew headroom against the same limit.
    census = (step / "bounded_drive_strength.tcl").read_text()
    assert "sta::max_slew_violation_count" not in census
    assert "VIBEIC_PRR_SLEW_MARGIN_PCT" in census
    assert "if {$slack >= $limit * $margin / 100.0} { continue }" in census
    assert "proc vic_say" in script[:source]
    # The routed census stays the judge: before/after STA happens outside this step.
    assert script.index("set before_sizing") < design and script.index("set changed") > sizing

    pytest.importorskip("librelane")
    from librelane_plugins.librelane_plugin_vibeic.postroute_sizing import PostRouteSizing
    variables = {var.name: var for var in PostRouteSizing.config_vars}
    assert variables["VIBEIC_PRR_BOUNDED_DRIVE_STRENGTH"].default is True


def test_closing_design_rule_pass_reopens_only_the_nets_it_edits():
    """Antenna diodes of the last routing load nets after the last fanout repair."""
    from pathlib import Path
    script = (Path(engine.__file__).parent
              / "librelane_plugins/librelane_plugin_vibeic/postroute_sizing.tcl").read_text()
    rules = script.index("if {!$rules_only} {")
    assert script.index("log_cmd repair_design") < rules < script.index("log_cmd repair_timing")
    scoped = script.index("if {$changed && $rules_only} {")
    full = script.index("if {$changed && !$rules_only} {")
    assert "vic_scoped_unroute $before_sizing" in script[scoped:full]
    assert "openroad/common/dpl.tcl" in script[scoped:full]
    assert "foreach net [$::block getNets]" in script[full:]
    row = next(row for row in engine.read_json(engine.TABLE)['steps']
               if row['name'] == 'post_route_timing_repair')
    steps = row['tool']['steps']
    assert steps.index('OpenROAD.RCX') < steps.index('Vibeic.RoutedDesignRuleRepair') \
        < steps.index('Vibeic.DetailedRoutingAfterRuleRepair') \
        < steps.index('Vibeic.RCXAfterRuleRepair') < steps.index('OpenROAD.STAPostPNR')
