import json
import sys
from pathlib import Path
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
@pytest.mark.parametrize("round_limit", [None, 3])
def test_post_route_extraction_uses_repaired_rerouted_state_with_fillers(
        tmp_path, monkeypatch, grt_repair, changed, rules_changed, round_limit):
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
            assert events.count('rule_repair') <= rules_changed + 1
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

    class RedundantViasOff(NativeStep):
        # Off by default: no edit, so its re-extraction is skipped.
        def run(self, state):
            return {}, {'vibeic__redundant_vias__changed': 0}

    class NotReached(NativeStep):
        def run(self, state):
            raise AssertionError('re-extraction after an unchanged redundant-via pass')

    class GlitchRepairNone(NativeStep):
        # No glitch repair request: no edit, so its reroute and re-extraction are skipped.
        def run(self, state):
            return {}, {'vibeic__glitch_repair__changed': 0}

    registry = {
        'OpenROAD.RCX': Extract, 'OpenROAD.STAPostPNR': Timing,
        'Vibeic.RedundantVias': RedundantViasOff, 'Vibeic.RCXAfterRedundantVias': NotReached,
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
        'Vibeic.GlitchVictimRepair': GlitchRepairNone,
        'Vibeic.GlobalRoutingAfterGlitchRepair': NotReached,
        'Vibeic.DetailedRoutingAfterGlitchRepair': NotReached,
        'Vibeic.FillInsertionAfterGlitchRepair': NotReached,
        'Vibeic.RCXAfterGlitchRepair': NotReached,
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
    if round_limit is not None:
        row['tool']['repeat_while_changed']['rounds'] = round_limit
    result = chain.execute(tmp_path / 'step', row['tool'])
    assert result.exit_code == 0
    assert engine.evaluate(result, []) == 'PASS'
    # The closing design-rule pass always measures the final route; only its
    # own edits reopen routing, and timing reads whichever extraction is last.
    # Its reroute can load another net, so an uncapped caller waits for no edit.
    reroute = ['rule_global_route', 'rule_detail_route', 'rule_fill', 'rule_extract']
    rounds = rules_changed + 1 if round_limit is None else min(rules_changed + 1, round_limit)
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


@pytest.mark.parametrize("outcome", ["native-failure", "refused", "file-missing",
                                    "missing-class", "disabled", "no-flag", "no-flag-first"])
def test_uncapped_closing_repeat_uses_only_current_native_edits(tmp_path, monkeypatch, outcome):
    metric = 'vibeic__postroute__design_rules_changed'
    row = next(row for row in engine.read_json(engine.TABLE)['steps']
               if row['name'] == 'post_route_timing_repair')
    tool = row['tool']
    tool['repeat_while_changed'].pop('rounds', None)
    group = tool['repeat_while_changed']['steps']
    repair = group[0]
    timing = 'OpenROAD.STAPostPNR'
    tool['steps'] = ['Test.Seed', 'Test.DisabledPrefix', 'Test.UnchangedPrefix', *group, timing]
    tool['skip_when_unchanged'].append({'metric': 'prefix_changed', 'steps': ['Test.UnchangedPrefix']})
    calls = []
    extractions = []
    config = {'RUN_REPAIR': True, 'RUN_DISABLED_PREFIX': False}

    class State(dict):
        def __init__(self, values, overrides=None, metrics=None):
            super().__init__({**values, **(overrides or {})})
            self.metrics = {} if metrics is None else metrics

        def dumps(self):
            return json.dumps({**self, 'metrics': self.metrics})

    class NativeFailure(Exception):
        pass

    class Refused(Exception):
        pass

    incoming = State({'odb': 'original.odb', 'spef': 'original.spef', 'nl': 'original.v'},
                     metrics={metric: 1})

    def native_step(name):
        class NativeStep:
            inputs = ['odb']
            outputs = ['odb'] if name == repair else []

            def __init__(self, config, state):
                self.state = state

            def start(self, **kwargs):
                views, metrics = self.run(self.state)
                return State({**self.state, **views}, metrics={**self.state.metrics, **metrics})

            def run(self, state):
                if name == 'Test.Seed':
                    return {}, {metric: 1, 'prefix_changed': 0}
                assert name not in ['Test.DisabledPrefix', 'Test.UnchangedPrefix']
                if name == repair:
                    calls.append(state['odb'])
                    assert len(calls) <= (1 if outcome == 'no-flag-first' else 2), 'stale edit flag repeated repair'
                    if outcome == 'no-flag-first':
                        return {}, {}
                    if len(calls) == 1:
                        return {'odb': 'repaired.odb'}, {metric: 1}
                    if outcome == 'native-failure':
                        raise NativeFailure('native repair failed')
                    if outcome == 'refused':
                        raise Refused('native input refused')
                    if outcome == 'file-missing':
                        raise FileNotFoundError('original native input missing')
                    assert outcome == 'no-flag'
                    return {}, {}
                if name == group[-1]:
                    extractions.append(state['odb'])
                    assert len(extractions) <= 2, 'stale edit flag repeated rerouting'
                    if outcome == 'missing-class':
                        registry.pop(repair, None)
                    if outcome == 'disabled':
                        config['RUN_REPAIR'] = False
                    return {'spef': 'repaired.spef'}, {}
                return {}, {}

        return NativeStep

    registry = {name: native_step(name) for name in tool['steps']}
    steps = ModuleType('librelane.steps')
    steps.Step = SimpleNamespace(factory=SimpleNamespace(get=registry.get))
    steps.StepError = NativeFailure
    steps.StepException = Refused
    monkeypatch.setitem(sys.modules, 'librelane.steps', steps)
    monkeypatch.setattr(engine.importlib, 'import_module', lambda name: None)
    chain = engine.NativeChain(tmp_path, {'delivery_target': 'ip_hardmacro'})
    chain.config = config
    chain.owner = SimpleNamespace(config=config, gating_config_vars={
        repair: ['RUN_REPAIR'], 'Test.DisabledPrefix': ['RUN_DISABLED_PREFIX']})
    chain.state = incoming
    monkeypatch.setattr(chain, 'prepare', lambda **kwargs: None)
    result = chain.execute(tmp_path / 'repeat', tool)
    repair_calls = [call for call in result.native_steps if call['name'] == repair]
    prefix = {call['name']: call for call in result.native_steps if call['name'].startswith('Test.')}
    assert prefix['Test.DisabledPrefix']['native_config_disabled'] is True
    assert prefix['Test.UnchangedPrefix']['native_no_change'] is True
    assert len(repair_calls) == (1 if outcome == 'no-flag-first' else 2)
    if outcome in ['native-failure', 'refused', 'file-missing', 'missing-class']:
        assert dict(chain.state) == dict(incoming)
        assert chain.state.metrics == incoming.metrics
        saved = json.loads((tmp_path / 'repeat/state_out.json').read_text())
        assert saved == {**incoming, 'metrics': incoming.metrics}
        if outcome == 'native-failure':
            assert repair_calls[-1]['exit_code'] == result.exit_code == 1
        else:
            assert repair_calls[-1]['ran'] is False
            assert repair_calls[-1]['exit_code'] is None
    elif outcome == 'disabled':
        assert repair_calls[-1]['native_config_disabled'] is True
        assert chain.state['odb'] == 'repaired.odb'
        assert chain.state['spef'] == 'repaired.spef'
        assert result.metrics.get(metric) != 1
    else:
        assert result.metrics.get(metric) != 1
        assert chain.state.metrics[metric] == 1
        assert chain.state['odb'] == ('original.odb' if outcome == 'no-flag-first' else 'repaired.odb')


@pytest.mark.parametrize("eco", ["unchanged", "changed", "already-clean", "missing-extraction",
                                 "missing-flag", "invalid-flag"])
def test_glitch_reroute_closes_new_loads_before_sta(tmp_path, monkeypatch, eco):
    tool = next(row['tool'] for row in engine.read_json(engine.TABLE)['steps']
                if row['name'] == 'post_route_timing_repair')
    rules = tool['repeat_while_changed']
    block = rules['steps']
    seen = []
    netlist = tmp_path / 'routed.v'
    netlist.write_text('module routed; endmodule\n')
    edited = tmp_path / 'edited.v'
    edited.write_text('module routed; wire resized; endmodule\n')
    flag = 'vibeic__glitch_repair__changed'

    class State(dict):
        metrics = {flag: int(eco != 'changed')}

        def __init__(self, data, overrides=None, metrics=None):
            super().__init__(data, **(overrides or {}))

        def dumps(self):
            return json.dumps(self)

    def native_step(name):
        class Step:
            inputs = outputs = []

            def __init__(self, config, state):
                self.state = state

            def start(self, **kwargs):
                views, _ = self.run(self.state)
                return State(self.state, views)

            def run(self, state):
                if name == block[0]:
                    seen.append(state['spef'])
                    return {}, {rules['metric']: int(state['spef'] == 'glitch' and eco == 'changed')}
                if name == 'Vibeic.GlitchVictimRepair':
                    if eco == 'unchanged':
                        return {}, {flag: 0}
                    metrics = {} if eco == 'missing-flag' else {flag: 2 if eco == 'invalid-flag' else 1}
                    return {'nl': str(edited)}, metrics
                if name == 'Vibeic.RCXAfterGlitchRepair':
                    if eco == 'missing-extraction':
                        raise FileNotFoundError('missing glitch SPEF')
                    return {'spef': 'glitch'}, {}
                if name == block[-1]:
                    return {'spef': 'repaired'}, {}
                if name == 'OpenROAD.STAPostPNR':
                    assert state['spef'] == {'changed': 'repaired', 'already-clean': 'glitch'}.get(eco, 'initial')
                return {}, {}
        return Step

    monkeypatch.setitem(sys.modules, 'librelane.state', SimpleNamespace(DesignFormat=SimpleNamespace()))
    monkeypatch.setitem(sys.modules, 'librelane.steps', SimpleNamespace(
        Step=SimpleNamespace(factory=SimpleNamespace(get=native_step)),
        StepException=type('Refused', (Exception,), {}), StepError=type('Failed', (Exception,), {})))
    monkeypatch.setattr(engine.importlib, 'import_module', lambda name: None)
    chain = engine.NativeChain(tmp_path, {'delivery_target': 'ip_hardmacro'})
    chain.owner = SimpleNamespace(config={}, gating_config_vars={})
    chain.state = State({'nl': str(netlist), 'spef': 'initial'})
    monkeypatch.setattr(chain, 'prepare', lambda **kwargs: None)
    producer = tmp_path / 'steps/post_route_timing_repair'
    result = chain.execute(producer, tool)
    if eco in ('missing-flag', 'invalid-flag'):
        assert engine.evaluate(result, []) == 'NOT_MEASURED'
        assert flag in result.detail
        assert chain.state['nl'] == str(netlist)
        assert not result.power_netlist_sha256
        engine.write_json(producer / 'result.json', dict(tool_exit_code=result.exit_code,
                          native_steps=result.native_steps, native_metrics=result.metrics))
        assert not engine.routed_activity_input(tmp_path, engine.power_netlist_sha256(tmp_path, chain.state), tool)
        return
    assert seen == {'changed': ['initial', 'glitch', 'repaired'],
                    'already-clean': ['initial', 'glitch']}.get(eco, ['initial'])
    digest = result.power_netlist_sha256
    record = dict(tool_exit_code=result.exit_code, power_netlist_sha256=digest,
                  native_steps=result.native_steps, native_metrics=result.metrics)
    engine.write_json(producer / 'result.json', record)
    assert engine.routed_activity_input(tmp_path, digest, tool) == (eco != 'missing-extraction')
    if eco == 'changed':
        # A complete first closure cannot stand in for a missing second one.
        start = tool['steps'].index('Vibeic.RCXAfterGlitchRepair') + 1
        calls = record['native_steps']
        del calls[start:start + len(block)]
        engine.write_json(producer / 'result.json', record)
        assert not engine.routed_activity_input(tmp_path, digest, tool)
        del calls[start:start + len(block)]
        engine.write_json(producer / 'result.json', record)
        assert not engine.routed_activity_input(tmp_path, digest, tool)
        # Historical runs have only a row-level edit flag and the original plan.
        trigger = next(call for call in calls if call['name'] == 'Vibeic.GlitchVictimRepair')
        trigger['metrics'] = {}
        engine.write_json(producer / 'result.json', record)
        assert not engine.routed_activity_input(tmp_path, digest, tool)
        del trigger['metrics']
        engine.write_json(producer / 'result.json', record)
        assert engine.routed_activity_input(tmp_path, digest, tool)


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
    setup = script.index("if {!$rules_only || [worst_slack -max] < 0} {")
    hold = script.index("if {!$rules_only || [worst_slack -min] < 0} {")
    assert rules < script.index("log_cmd repair_timing {*}$power_args") < setup
    assert setup < script.index("log_cmd repair_timing {*}$setup_args") < hold
    assert hold < script.index("log_cmd repair_timing {*}$hold_args") < script.index("set changed")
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


@pytest.mark.parametrize('cycle', [True, False])
def test_changed_rounds_track_routing_and_setup_until_repeat(tmp_path, monkeypatch, cycle):
    repeat = next(row['tool']['repeat_while_changed'] for row in engine.read_json(engine.TABLE)['steps']
                  if row['name'] == 'post_route_timing_repair')
    group = repeat['steps']
    tool = {'steps': [*group, 'OpenROAD.STAPostPNR'], 'repeat_while_changed': repeat}
    # Flat violation count while slack improves, then a change in routing alone.
    rounds = [(n, 2) for n in range(-15, 0)] + [(-1, 1), (-1, 2) if cycle else (0, 0)]
    calls = []

    class State(dict):
        metrics = {}

        def dumps(self):
            return '{}'

    def native_step(name):
        class Step:
            def __init__(self, config, state):
                self.state = state

            def start(self, **kwargs):
                self.run(self.state)
                return self.state

            def run(self, state):
                if name == group[0]:
                    assert len(calls) < len(rounds), 'repeated a completed cycle'
                    calls.append(rounds[len(calls)])
                    Path('vibeic-routeddesignrulerepair.log').write_text(
                        f'    final | {calls[-1][0]} | 2\n')
                    metrics = {repeat['metric']: int(calls[-1][0] != 0)}
                elif name == group[1]:
                    metrics = {'global_route__fastroute__run_s': len(calls)}
                else:
                    metrics = {'route__drc_errors': calls[-1][1]}
                Path('or_metrics_out.json').write_text(json.dumps(metrics))
                return {}, metrics
        return Step

    steps = ModuleType('librelane.steps')
    steps.Step = SimpleNamespace(factory=SimpleNamespace(get=native_step))
    steps.StepError = type('StepError', (Exception,), {})
    steps.StepException = type('StepException', (Exception,), {})
    monkeypatch.setitem(sys.modules, 'librelane.steps', steps)
    chain = engine.NativeChain(tmp_path, {'delivery_target': 'ip_hardmacro'})
    chain.owner = SimpleNamespace(config={}, gating_config_vars={})
    chain.state = State()
    monkeypatch.setattr(chain, 'prepare', lambda **kwargs: None)
    result = chain.execute(tmp_path / 'repair', tool)
    assert calls == rounds
    assert result.native_steps[-1]['name'] == 'OpenROAD.STAPostPNR'
    assert result.metrics[repeat['metric']] == int(cycle)
    assert engine.evaluate(result, []) == ('NOT_MEASURED' if cycle else 'PASS')
    assert engine.evaluate(result, [{'status': 'FAIL'}]) == 'FAIL'
