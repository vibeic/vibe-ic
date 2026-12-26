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


def native_round_views(directory, geometry, date, *, parasitic=1):
    from librelane.state import DesignFormat
    directory.mkdir(parents=True, exist_ok=True)
    files = {
        DesignFormat.ODB: f"native-db {geometry}",
        DesignFormat.DEF: f"VERSION 5.8 ;\nCOMPONENTS 1 ;\n- u BUF + PLACED ( {geometry} 0 ) N ;\nEND COMPONENTS\nEND DESIGN\n",
        DesignFormat.NETLIST: "module neutral(input a, output z); assign z=a; endmodule\n",
        DesignFormat.POWERED_NETLIST: "module neutral(input a, output z); assign z=a; endmodule\n",
        DesignFormat.SDC: "create_clock -period 10 clk\n",
    }
    views = {}
    for fmt, contents in files.items():
        path = directory / fmt.id
        path.write_text(contents)
        views[fmt] = str(path)
    views[DesignFormat.SPEF] = {}
    for corner in ("fast", "slow"):
        path = directory / f"{corner}.spef"
        path.write_text(f'*SPEF "IEEE 1481-1998"\n*DESIGN "neutral"\n*DATE "{date}"\n*D_NET a {parasitic}\n*END\n')
        views[DesignFormat.SPEF][corner] = str(path)
    return views


@pytest.mark.parametrize('damage', ['log', 'metrics', 'empty_metrics', 'invalid_metrics',
                                   'odb', 'def', 'nl', 'pnl', 'sdc', 'spef_empty',
                                   'spef_file', 'spef_corner', 'spef_value', 'def_geometry',
                                   'connectivity', 'date_only', 'junk_table', 'unowned'])
def test_repair_round_key_requires_complete_native_state(tmp_path, damage):
    import librelane.steps
    from librelane.common import Path as NativePath
    from librelane.state import DesignFormat, State

    def native_state(views):
        return State({fmt: ({corner: NativePath(path) for corner, path in value.items()}
                            if isinstance(value, dict) else NativePath(value))
                      for fmt, value in views.items()})

    calls = [{"name": "Vibeic.RoutedDesignRuleRepair", "reports": str(tmp_path), "status": "PASS"}]
    log = tmp_path / "vibeic-routeddesignrulerepair.log"
    log.write_text("final | -1 | 2\n")
    metrics = tmp_path / "or_metrics_out.json"
    metrics.write_text('{"changed": 1}')
    state = native_round_views(tmp_path / "first", geometry=10, date="now")
    other = native_round_views(tmp_path / "second", geometry=10, date="later")
    corners = {"fast": "rule", "slow": "rule"}
    key = engine.repair_round_key(calls, native_state(state), state, corners)
    assert key is not None
    assert engine.repair_round_equal(key, engine.repair_round_key(calls, native_state(other), other, corners))
    if damage == 'log':
        log.write_text("no table\n")
    elif damage == 'junk_table':
        log.write_text("just | junk\n")
    elif damage == 'metrics':
        metrics.unlink()
    elif damage == 'empty_metrics':
        metrics.write_text('{}')
    elif damage == 'invalid_metrics':
        metrics.write_text('[1]')
    elif damage == 'spef_empty':
        other[DesignFormat.SPEF] = {}
    elif damage == 'spef_file':
        Path(other[DesignFormat.SPEF]["slow"]).unlink()
    elif damage == 'spef_corner':
        other[DesignFormat.SPEF].pop("slow")
    elif damage == 'date_only':
        Path(other[DesignFormat.SPEF]["slow"]).write_text('*DATE "later"\n')
    elif damage == 'unowned':
        assert engine.repair_round_key(calls, native_state(other), state, corners) is None
        return
    elif damage == 'spef_value':
        other = native_round_views(tmp_path / "third", geometry=10, date="later", parasitic=2)
    elif damage == 'def_geometry':
        Path(other[DesignFormat.DEF]).write_text("VERSION 5.8 ;\nEND DESIGN\n")
    elif damage == 'connectivity':
        Path(other[DesignFormat.NETLIST]).write_text("module neutral; endmodule\n")
    else:
        fmt = {'odb': DesignFormat.ODB, 'def': DesignFormat.DEF, 'nl': DesignFormat.NETLIST,
               'pnl': DesignFormat.POWERED_NETLIST, 'sdc': DesignFormat.SDC}[damage]
        Path(other[fmt]).write_bytes(b'')
    changed = engine.repair_round_key(calls, native_state(other), other, corners)
    if damage in {'spef_value', 'def_geometry', 'connectivity'}:
        assert changed is not None and not engine.repair_round_equal(key, changed)
    else:
        assert changed is None


@pytest.mark.parametrize("race", ["replacement_descriptor", "earlier_path_changed"])
def test_repair_round_equal_refuses_transient_view_changes(tmp_path, monkeypatch, race):
    import librelane.steps

    calls = [{"name": "Vibeic.RoutedDesignRuleRepair", "reports": str(tmp_path), "status": "PASS"}]
    (tmp_path / "or_metrics_out.json").write_text('{"changed": 1}')
    (tmp_path / "vibeic-routeddesignrulerepair.log").write_text("final | -1 | 2\n")
    corners = {"fast": "rule", "slow": "rule"}
    a = native_round_views(tmp_path / "first", geometry=10, date="now")
    b = native_round_views(tmp_path / "second", geometry=10, date="later")
    first = engine.repair_round_key(calls, a, a, corners)
    second = engine.repair_round_key(calls, b, b, corners)
    assert first is not None and second is not None
    assert engine.repair_round_equal(first, second)
    open_path = Path.open
    early = first[1][0][1]
    later = second[1][-1][1]
    replacement = tmp_path / "replacement"
    replacement.write_bytes(later.read_bytes())

    def opened(path, *args, **kwargs):
        if path == later:
            if race == "replacement_descriptor":
                # A different inode with identical bytes was opened while the
                # path itself still has its original stamp.
                return open_path(replacement, *args, **kwargs)
            with open_path(early, "ab") as stream:
                stream.write(b"changed")
        return open_path(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", opened)
    assert not engine.repair_round_equal(first, second)


def test_repair_round_key_native_geometry(tmp_path):
    import re
    import shutil
    import subprocess
    import librelane.steps
    from librelane.common import Path as NativePath
    from librelane.state import DesignFormat, State
    from _postroute_fanout_fixture import write_fixture

    openroad = shutil.which("openroad")
    if not openroad:
        pytest.skip("native OpenROAD required")
    calls = [{"name": "Vibeic.RoutedDesignRuleRepair", "reports": str(tmp_path), "status": "PASS"}]
    # Keep the reported counters and timing table identical to isolate the
    # question of whether the actual native state can distinguish the routes.
    (tmp_path / "or_metrics_out.json").write_text('{"changed": 1, "route__wirelength": 18}')
    (tmp_path / "vibeic-routeddesignrulerepair.log").write_text("final | -1 | 2\n")
    keys = []
    for number, shift in enumerate((0, 1000, 0)):
        directory = tmp_path / str(number)
        directory.mkdir()
        write_fixture(directory, 2, False)
        # Translate the equal-length routes, cells and pin locations together;
        # do not change the die, rows, pin rectangles or connectivity.
        original = (directory / "input.def").read_text()
        translated = "\n".join(re.sub(r"\( (\d+) (\d+) \)",
            lambda m: f"( {int(m[1]) + shift} {m[2]} )" if int(m[1]) >= 100 else m[0], line)
            if line.startswith("- ") else line for line in original.splitlines())
        (directory / "routed.def").write_text(translated + "\n")
        (directory / "export.tcl").write_text("""set_thread_count 1
read_lef cells.lef
read_liberty cells.lib
read_def routed.def
write_db native.odb
write_def native.def
write_verilog native.v
write_verilog -include_pwr_gnd native.pnl.v
create_clock -period 10 [get_ports input]
write_sdc -no_timestamp native.sdc
set_wire_rc -signal -layer M1
estimate_parasitics -placement -spef_file native.spef
""")
        run = subprocess.run([openroad, "-exit", "-no_splash", "export.tcl"], cwd=directory,
                             capture_output=True, text=True, timeout=30)
        assert run.returncode == 0, run.stdout + run.stderr
        native = {fmt: NativePath(directory / filename) for fmt, filename in (
            (DesignFormat.ODB, "native.odb"), (DesignFormat.DEF, "native.def"),
            (DesignFormat.NETLIST, "native.v"), (DesignFormat.POWERED_NETLIST, "native.pnl.v"),
            (DesignFormat.SDC, "native.sdc"))}
        native[DesignFormat.SPEF] = {"nom": NativePath(directory / "native.spef")}
        key = engine.repair_round_key(calls, State(native), native, {"nom": "rule"})
        assert key is not None
        keys.append(key)
    assert not engine.repair_round_equal(keys[0], keys[1])
    assert engine.repair_round_equal(keys[0], keys[2])
    # A second comparison must not use stale filecmp/cache identity, even
    # if a mutation was made without changing file length or its mtime.
    import os
    view = tmp_path / "2/native.def"
    before = view.stat()
    contents = view.read_bytes()
    view.write_bytes(contents.replace(b"neutral", b"changed", 1))
    os.utime(view, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert not engine.repair_round_equal(keys[0], keys[2])


@pytest.mark.parametrize("corners,patterns,expected_reads,coverage", [
    ("fast_tt fast_ss slow_tt", "fast* f.spef slow* s.spef",
     ["fast_tt f.spef", "fast_ss f.spef", "slow_tt s.spef"], 1),
    ("fast_tt", "fast* f.spef slow* s.spef", ["fast_tt f.spef"], 0),
    ("fast_tt slow_tt", "* first.spef slow* second.spef",
     ["fast_tt first.spef", "slow_tt first.spef"], 0),
    ("fast_tt slow_tt", "fast* f.spef", ["fast_tt f.spef"], None),
    ("fast_tt", "fast* INVALID", [], None),
])
def test_native_repair_spef_selection_coverage(tmp_path, corners, patterns, expected_reads, coverage):
    import shutil
    import subprocess

    tool = shutil.which("openroad")
    if not tool:
        pytest.skip("native OpenROAD Tcl required")
    tcl = (Path(__file__).parents[1] /
           "librelane_plugins/librelane_plugin_vibeic/postroute_sizing.tcl").read_text()
    selection = tcl[tcl.index("set used_spefs"):tcl.index("set sizing_args")]
    # Exercise the real selection/coverage block in the native Tcl interpreter,
    # substituting only the read callback to observe selection and read failure.
    script = tmp_path / "selection.tcl"
    script.write_text(f"""
namespace eval lln {{}}
proc lln::get_corner_names {{}} {{return {{{corners}}}}}
rename read_spef original_read_spef
proc read_spef {{selector corner path}} {{
    if {{$path eq "INVALID"}} {{error "native SPEF rejected"}}
    puts "read: $corner $path"
}}
rename utl::metric_integer original_metric_integer
proc utl::metric_integer {{name value}} {{puts "metric: $name $value"}}
set spef_selector -scene
set ::env(VIBEIC_ROUTED_SPEFS) {{{patterns}}}
{selection}
""")
    run = subprocess.run([tool, "-exit", "-no_splash", str(script)], cwd=tmp_path,
                         capture_output=True, text=True, timeout=30)
    reads = [line.removeprefix("read: ") for line in run.stdout.splitlines() if line.startswith("read: ")]
    assert reads == expected_reads
    metric = "metric: vibeic__postroute__spef_coverage"
    if coverage is None:
        assert run.returncode != 0
        assert metric not in run.stdout
    else:
        assert run.returncode == 0, run.stdout + run.stderr
        assert f"{metric} {coverage}" in run.stdout


@pytest.mark.parametrize('cycle', [True, False])
@pytest.mark.parametrize('evidence_fault', [None, 'partial', 'unowned', 'mutation', 'coverage_missing', 'coverage_invalid'])
def test_changed_rounds_track_routing_and_setup_until_repeat(tmp_path, monkeypatch, cycle, evidence_fault):
    import librelane.steps
    from librelane.state import DesignFormat
    repeat = next(row['tool']['repeat_while_changed'] for row in engine.read_json(engine.TABLE)['steps']
                  if row['name'] == 'post_route_timing_repair')
    group = repeat['steps']
    tool = {'steps': [*group, 'OpenROAD.STAPostPNR'], 'repeat_while_changed': repeat}
    # Flat violation count while slack improves, then a change in routing alone.
    rounds = [(n, 2, 10) for n in range(-15, 0)] + [
        (-1, 2, 20), (-1, 1, 20), (-1, 2, 10) if cycle else (0, 0, 20)]
    if evidence_fault:
        # Repeated metrics and route are insufficient when owner evidence is
        # consistently incomplete, or the accepted input no longer matches.
        rounds += [(0, 0, 20)] if cycle else []
    calls = []

    class State(dict):
        metrics = {}

        def dumps(self):
            return json.dumps({fmt.id: value for fmt, value in self.items()})

    def native_step(name):
        class Step:
            def __init__(self, config, state):
                self.state = state

            def start(self, **kwargs):
                Path('state_in.json').write_text(self.state.dumps())
                views, metrics = self.run(self.state)
                updated = State({**self.state, **views})
                Path('state_out.json').write_text(updated.dumps() if evidence_fault != 'unowned' else '{}')
                return updated

            def run(self, state):
                if name == group[0]:
                    assert len(calls) < len(rounds), 'repeated a completed cycle'
                    calls.append(rounds[len(calls)])
                    if evidence_fault == 'mutation' and state.get(DesignFormat.DEF):
                        Path(state[DesignFormat.DEF]).write_text("changed since prior emission")
                    Path('vibeic-routeddesignrulerepair.log').write_text(
                        f'    final | {calls[-1][0]} | 2\n')
                    metrics = {repeat['metric']: int(calls[-1][0] != 0)}
                    if evidence_fault != 'coverage_missing':
                        metrics['vibeic__postroute__spef_coverage'] = (
                            0 if evidence_fault == 'coverage_invalid' else 1)
                elif name == group[1]:
                    metrics = {'global_route__fastroute__run_s': len(calls)}
                else:
                    metrics = {'route__drc_errors': calls[-1][1]}
                if name not in group[-2:]:
                    Path('or_metrics_out.json').write_text(json.dumps(metrics))
                views = {}
                if name in group[-2:]:
                    views = native_round_views(Path.cwd() / "views", calls[-1][2], len(calls))
                    if name == group[-2]:
                        views.pop(DesignFormat.SPEF)
                    else:
                        spefs = views[DesignFormat.SPEF]
                        if evidence_fault == 'partial':
                            spefs.pop('slow')
                        views = {DesignFormat.SPEF: spefs}
                return views, metrics
        return Step

    steps = ModuleType('librelane.steps')
    steps.Step = SimpleNamespace(factory=SimpleNamespace(get=native_step))
    steps.StepError = type('StepError', (Exception,), {})
    steps.StepException = type('StepException', (Exception,), {})
    monkeypatch.setitem(sys.modules, 'librelane.steps', steps)
    chain = engine.NativeChain(tmp_path, {'delivery_target': 'ip_hardmacro'})
    chain.owner = SimpleNamespace(config={"RCX_RULESETS": {"fast": "rule", "slow": "rule"}}, gating_config_vars={})
    chain.state = State()
    monkeypatch.setattr(chain, 'prepare', lambda **kwargs: None)
    result = chain.execute(tmp_path / 'repair', tool)
    assert calls == rounds
    assert result.native_steps[-1]['name'] == 'OpenROAD.STAPostPNR'
    repeated = cycle and not evidence_fault
    assert result.metrics[repeat['metric']] == int(repeated)
    assert engine.evaluate(result, []) == ('NOT_MEASURED' if repeated else 'PASS')
    assert engine.evaluate(result, [{'status': 'FAIL'}]) == 'FAIL'
