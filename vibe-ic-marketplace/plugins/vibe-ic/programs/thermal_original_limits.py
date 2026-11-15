"""Read quantity-specific thermal bounds from L-docs and the selected PDK.

No temperature, power, density, cooling coefficient or PDK is defaulted here.
A temperature range does not turn ambient temperature into junction temperature.
The PDK registry's thermal authorities retain their original source and scope.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

from l_doc_consumer_contract import load_l_doc

# Explicit quantities, not a recursive search for arbitrary min/max numbers.
_RANGES = {
    'junction_temperature_range_c': 'tj_c',
    'junction_temperature_range_C': 'tj_c',
    'ambient_temperature_range_c': 'ambient_temperature_c',
    'operating_temperature_range_c': 'operating_temperature_c',
    'operating_temperature_range_C': 'operating_temperature_c',
    'temp_range': 'operating_temperature_c',  # canonical L25 field
}
_UPPER = {
    'tj_max_c': 'tj_c',
    'max_junction_temperature_c': 'tj_c',
    'max_power_w': 'total_power_w',
    'power_density_limit_w_per_mm2': 'power_density_w_per_mm2',
}


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _bound(metric, raw, source, *, upper=False):
    if upper and not isinstance(raw, dict):
        raw = {'max': raw}
    if isinstance(raw, list) and len(raw) == 2:
        raw = dict(zip(('min', 'max'), raw))
    if not isinstance(raw, dict):
        return {'metric': metric, 'source': source, 'invalid': 'bound is not a range or number'}
    edges = {edge: raw.get(edge, raw.get(edge + '_c') if metric.endswith('_c') else None)
             for edge in ('min', 'max')}
    edges = {edge: value for edge, value in edges.items() if value is not None}
    # Null skeletons declare nothing. Non-numeric explicit values are not silence.
    if not edges:
        return None
    result = {'metric': metric, 'source': source, **edges}
    for edge in edges:
        if raw.get(edge + '_exclusive') is True:
            result[edge + '_exclusive'] = True
    if (any(not _number(v) for v in edges.values()) or
            ('min' in edges and 'max' in edges and edges['min'] > edges['max'])):
        result['invalid'] = 'declared bounds must be finite numbers in increasing order'
    return result


def read_limits(project: Path | None, pdk: str | None = None) -> list[dict]:
    """Return all applicable original bounds, retaining each citation separately."""
    bounds = []
    if project is not None:
        project = Path(project)
        for code in ('L1', 'L25'):
            path, doc = load_l_doc(project, code)
            if not isinstance(doc, dict):
                continue
            payloads = [("", doc)]
            if isinstance(doc.get('fields'), dict):
                payloads.append(('fields.', doc['fields']))
            scopes = []
            for prefix, payload in payloads:
                scopes.append((prefix, payload))
                for key in ('thermal', 'operating_conditions', 'package_info', 'package_thermal_limits'):
                    if isinstance(payload.get(key), dict):
                        scopes.append((prefix + key + '.', payload[key]))
            for location, scope in scopes:
                if scope.get('informational') is True or scope.get('gating') is False:
                    continue
                for key, metric in {**_RANGES, **_UPPER}.items():
                    raw = scope.get(key)
                    if raw is None or (isinstance(raw, dict) and
                            (raw.get('informational') is True or raw.get('gating') is False)):
                        continue
                    source = {'file': str(path.relative_to(project)), 'field': location + key}
                    if isinstance(raw, dict) and raw.get('source'):
                        source['declaration_source'] = raw['source']
                    bound = _bound(metric, raw, source, upper=key in _UPPER)
                    if bound:
                        bounds.append(bound)
    # Resolve no PDK by default. A declared target is usable only when no caller
    # selected a PDK; the actual selected PDK always owns its applicable limits.
    if not pdk and project is not None:
        from declared_pdk_is_the_pdk_used_check import declared_target
        pdk, _ = declared_target(project)
    if pdk:
        registry = json.loads(Path(__file__).with_name('pdk_registry.json').read_text())
        for entry in registry['pdks']:
            if entry['name'] != pdk:
                continue
            for row in entry.get('thermal_limits', []):
                source = {**row['source'], 'pdk': pdk, 'kind': row['kind']}
                bound = _bound(row['metric'], row, source)
                if bound:
                    bounds.append(bound)
    return bounds


def compare(bounds: list[dict], measured: dict) -> list[dict]:
    """Missing/invalid remains unmeasured; any available violation stays FAIL."""
    results = []
    for bound in bounds:
        value = measured.get(bound['metric'])
        row = {**bound, 'value': value, 'status': 'NOT_MEASURED'}
        if not bound.get('invalid') and _number(value):
            fails = []
            for edge in ('min', 'max'):
                if edge not in bound:
                    continue
                threshold = bound[edge]
                violation = value < threshold if edge == 'min' else value > threshold
                if bound.get(edge + '_exclusive') and value == threshold:
                    violation = True
                if violation:
                    fails.append(edge)
            row['status'] = 'FAIL' if fails else 'PASS'
            row['violated_edges'] = fails
        results.append(row)
    return results
