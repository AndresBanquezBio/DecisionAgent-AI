from copy import deepcopy
from statistics import quantiles
from uuid import uuid4

from .catalog import METRICS
from .metrics import _ACTIVE, _iso, _months, query_metrics_payload

GRANULARITIES = {'month': 1, 'quarter': 3, 'semester': 6}


def _query(metric, period, group_by, filters):
    return query_metrics_payload([metric], period, group_by, filters)


def _failed(result):
    return result['status'] not in ('ok', 'no_data')


def _register(tool, metric, period, filters, parents, rows, status, **extra):
    """Save a separate immutable-by-copy evidence record for derived observations."""
    session = _ACTIVE.get()
    evidence_id = 'ev_' + uuid4().hex[:16]
    result = {
        'status': status, 'tool': tool, 'evidence_id': evidence_id,
        'run_id': session.run_id, 'dataset_version': parents[0]['dataset_version'],
        'formula_version': 'v1', 'metrics': [metric], 'period': period,
        'filters': filters, 'parent_evidence_ids': [p['evidence_id'] for p in parents],
        'rows': rows, 'total_rows': len(rows), 'truncated': False, **extra,
    }
    session.evidence[evidence_id] = {'result': deepcopy(result), 'scope': session.scope}
    return result


def _bucket_periods(period, granularity):
    """Calendar-aligned intervals clipped to the query, never to future data."""
    width = GRANULARITIES[granularity]
    buckets = {}
    for _, a, b in _months(_iso(period['start']), _iso(period['end'])):
        number = (a.month - 1) // width + 1
        label = (a.strftime('%Y-%m') if width == 1 else
                 f'{a.year}-Q{number}' if width == 3 else f'{a.year}-H{number}')
        if label not in buckets:
            buckets[label] = {'start': a.isoformat(), 'end': b.isoformat()}
        else:
            buckets[label]['end'] = b.isoformat()
    return buckets


def _complete_bucket(period, granularity):
    a, b = _iso(period['start']), _iso(period['end'])
    width = GRANULARITIES[granularity]
    return (a.day == b.day == 1 and (a.month - 1) % width == 0
            and (b.year - a.year) * 12 + b.month - a.month == width)


def _change(metric, old, new):
    """Compare two observed values; never coerce missing values to zero."""
    a, b = old['value'], new['value']
    if a is None or b is None:
        return None, []
    delta = b - a
    relative = None if a == 0 else delta / abs(a)
    comparison = {'baseline': old, 'current': new, 'absolute_change': delta,
                  'relative_change': relative, 'direction': 'increase' if delta > 0 else 'decrease' if delta < 0 else 'unchanged'}
    # Unit of the difference is the original unit (ratio points for rejection_rate).
    derived = [{'row_key': 'change:absolute', 'metric': metric + '__absolute_change',
                'value': delta, 'unit': METRICS[metric][0]},
               {'row_key': 'change:relative', 'metric': metric + '__relative_change',
                'value': relative, 'unit': 'ratio'}]
    if metric == 'rejection_rate':
        comparison['percentage_point_change'] = delta * 100
        derived.append({'row_key': 'change:percentage_points', 'metric': metric + '__percentage_point_change',
                        'value': delta * 100, 'unit': 'percentage_points'})
    return comparison, derived


def analyze_trends_payload(metric, period, granularity, filters, comparison_period=None):
    """Calendar series and first/last or explicit period comparison, using T02."""
    if not isinstance(granularity, str) or granularity not in GRANULARITIES:
        return {'status': 'invalid_arguments', 'message': 'granularity must be month, quarter or semester.'}
    base = _query(metric, period, ['month'] if granularity == 'month' else [], filters)
    if _failed(base):
        return base
    if base['truncated']:
        return {'status': 'insufficient_data', 'message': 'Narrow the period; truncated series cannot be analyzed.'}
    parents = [base]
    warnings = list(base['warnings'])
    buckets = _bucket_periods(period, granularity)
    if len(buckets) > 20:
        return {'status': 'invalid_arguments', 'message': 'Maximum 20 calendar buckets.'}
    rows = []
    if granularity == 'month':
        rows = [{**r, 'bucket': r['month']} for r in base['rows']]
    else:
        for label, interval in buckets.items():
            result = _query(metric, interval, [], filters)
            if _failed(result):
                return result
            parents.append(result)
            rows.append({**result['rows'][0], 'row_key': f'{metric}|bucket={label}', 'bucket': label})
    partial = any(not _complete_bucket(r['period'], granularity) for r in rows)
    if partial:
        warnings.append('Boundary buckets are partial; compare like-for-like intervals. No automatic first-to-last trend for partial buckets.')
    if any(r['value'] is None for r in rows):
        warnings.append('Missing observations remain null; they are not zero or interpolated.')
    if metric in ('approval_time_days', 'rejection_rate'):
        warnings.append('Check sample sizes; averages and rates are recomputed from underlying events, not averaged across buckets.')
    if METRICS[metric][3] == 'snapshot':
        warnings.append('Compare closing snapshots; start dates do not reset the accumulated balance.')
    comparison, derived = None, []
    mode = 'first_last'
    if comparison_period is not None:
        mode = 'explicit_periods'
        reference = _query(metric, comparison_period, [], filters)
        if _failed(reference):
            return reference
        current = base if granularity != 'month' else _query(metric, period, [], filters)
        if _failed(current):
            return current
        parents.append(reference)
        if current is not base:
            parents.append(current)
        a, b = reference['rows'][0], current['rows'][0]
        if _iso(comparison_period['end']) > _iso(period['start']):
            warnings.append('Reference period is not entirely before current period; comparison is directional current minus reference, not necessarily chronological.')
        if (_iso(period['end']) - _iso(period['start'])) != (_iso(comparison_period['end']) - _iso(comparison_period['start'])):
            warnings.append('Comparison intervals have different durations; flow totals are not normalized.')
        comparison, derived = _change(metric, {**a, 'row_key': 'comparison:baseline'}, {**b, 'row_key': 'comparison:current'})
    elif len(rows) >= 2 and not partial:
        comparison, derived = _change(metric, rows[0], rows[-1])
    if comparison and comparison['relative_change'] is None:
        warnings.append('Relative change is undefined because baseline is zero.')
    if comparison is None:
        warnings.append('No valid endpoint comparison; return available observations only.')
    warnings.append('Endpoint change is descriptive, not a significance test, regression or causal explanation.')
    return _register('analyze_trends', metric, period, filters, parents, rows,
                     'ok' if comparison is not None else 'insufficient_data' if any(r['value'] is not None for r in rows) else 'no_data',
                     granularity=granularity, comparison_mode=mode, comparison_period=comparison_period,
                     comparison=comparison, derived_rows=derived, sample_size=sum(r['value'] is not None for r in rows),
                     warnings=list(dict.fromkeys(warnings)))


def detect_anomalies_payload(metric, period, group_by, filters):
    """Tukey 1.5 IQR fences over comparable aggregated observations, not transactions."""
    if not isinstance(group_by, list) or len(group_by) != 1 or group_by[0] not in ('month', 'organization', 'source'):
        return {'status': 'invalid_arguments', 'message': 'Use exactly one grouping dimension: month, organization or source.'}
    base = _query(metric, period, group_by, filters)
    if _failed(base):
        return base
    rows = [{**r, 'is_anomaly': None, 'anomaly_direction': None} for r in base['rows']]
    valid = [r for r in rows if r['value'] is not None]
    warnings = list(base['warnings'])
    reason = None
    if base['truncated']:
        reason = 'truncated_sample'
    elif group_by == ['month'] and any(not _complete_bucket(r['period'], 'month') for r in rows):
        reason = 'partial_months'
    elif len(valid) < 8:
        reason = 'fewer_than_8_observations'
    if metric in ('approval_time_days', 'rejection_rate'):
        warnings.append('Aggregated means/rates may have different denominators; inspect sample sizes before interpreting flags.')
    if METRICS[metric][3] == 'snapshot' and group_by == ['month']:
        warnings.append('Cumulative snapshots are dependent; growth over time can affect IQR flags.')
    if len(valid) != len(rows):
        warnings.append('Null observations excluded from IQR; no imputation.')
    thresholds = None
    derived = []
    if reason is None:
        q1, _, q3 = quantiles([r['value'] for r in valid], n=4, method='inclusive')
        iqr = q3 - q1
        lower, upper = q1 - 1.5 * iqr, q3 + 1.5 * iqr
        thresholds = {'q1': q1, 'q3': q3, 'iqr': iqr, 'lower': lower, 'upper': upper, 'multiplier': 1.5}
        derived = [{'row_key': 'iqr:' + k, 'metric': metric + '__' + k, 'value': thresholds[k], 'unit': METRICS[metric][0]} for k in ('q1','q3','iqr','lower','upper')]
        if iqr == 0:
            reason = 'zero_iqr'
        else:
            for r in valid:
                v = r['value']
                r['is_anomaly'] = v < lower or v > upper
                r['anomaly_direction'] = 'low' if v < lower else 'high' if v > upper else None
    if reason:
        warnings.append('No anomaly classification: ' + reason + '.')
    warnings.append('IQR flags unusual aggregate values, not fraud, cause or proof of operational failure. Seasonality and group size may explain differences.')
    anomalies = [r for r in rows if r['is_anomaly'] is True]
    return _register('detect_anomalies', metric, period, filters, [base], rows,
                     'no_data' if not valid else 'insufficient_data' if reason else 'ok',
                     group_by=group_by, method='tukey_iqr_inclusive', min_observations=8,
                     truncated=base['truncated'], total_rows=base['total_rows'],
                     sample_size=len(valid), thresholds=thresholds, derived_rows=derived,
                     anomaly_count=None if reason else len(anomalies), anomaly_row_keys=[r['row_key'] for r in anomalies],
                     reason=reason, warnings=list(dict.fromkeys(warnings)))
