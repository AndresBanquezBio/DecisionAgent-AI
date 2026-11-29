import json
from pathlib import Path

MANIFEST = Path(__file__).resolve().parents[2] / 'data/synthetic/manifest.json'
TOPICS = ('all', 'finance', 'operations', 'distribution')

# (unit, definition, time basis, aggregation, dimensions, topics)
METRICS = {
    'requested_amount': ('COP', 'Sum requested amounts for submitted requests; exclude drafts.', 'submitted_at', 'sum', ['organization', 'source', 'month'], ['finance', 'distribution']),
    'approved_amount': ('COP', 'Sum approved amounts once per approved request.', 'decided_at', 'sum', ['organization', 'source', 'month'], ['finance', 'distribution']),
    'disbursed_amount': ('COP', 'Sum actual payments; multiple payments per request are allowed.', 'effective_at', 'sum', ['organization', 'source', 'month'], ['finance', 'distribution']),
    'inflow_amount': ('COP', 'Sum actual funding inflows.', 'effective_at', 'sum', ['source', 'month'], ['finance']),
    'cash_balance': ('COP', 'Opening balance plus cumulative inflows minus cumulative payments before cutoff. Not profit or available unreserved cash.', 'cutoff', 'snapshot', ['source', 'month'], ['finance']),
    'pending_disbursement': ('COP', 'Approved amounts before cutoff minus associated payments before cutoff.', 'cutoff', 'snapshot', ['organization', 'source', 'month'], ['finance', 'distribution']),
    'commitment_coverage': ('ratio', 'Cash balance divided by pending disbursement at the same cutoff and source. Use for coverage of commitments, not pending amount alone. Below 1 means cash is insufficient to cover all pending commitments; above 1 is valid. Null if pending is zero. Not a forecast or unrestricted cash.', 'cutoff', 'snapshot', ['source', 'month'], ['finance']),
    'approval_time_days': ('days', 'Mean elapsed calendar days from submission to approval; report sample size.', 'decided_at', 'mean', ['organization', 'source', 'month'], ['operations']),
    'rejection_rate': ('ratio', 'Rejected requests divided by approved plus rejected requests; null if denominator zero.', 'decided_at', 'ratio', ['organization', 'source', 'month'], ['operations']),
}


def catalog_payload(topic='all'):
    """Build JSON-ready metadata, without accessing transaction records."""
    if not isinstance(topic, str) or topic not in TOPICS:
        return {'status': 'invalid_arguments', 'message': 'Unknown topic.', 'allowed_topics': list(TOPICS)}
    try:
        manifest = json.loads(MANIFEST.read_text(encoding='utf-8'))
        version, period = manifest['dataset_version'], manifest['period']
    except (OSError, ValueError, KeyError):
        return {'status': 'tool_error', 'message': 'Dataset metadata unavailable.'}
    metrics = []
    for name, (unit, definition, time_basis, aggregation, dimensions, topics) in METRICS.items():
        if topic == 'all' or topic in topics:
            metrics.append({'id': name, 'unit': unit, 'definition': definition, 'time_basis': time_basis,
                                'aggregation': aggregation, 'group_by': dimensions,
                                'filters': [d for d in dimensions if d != 'month']})
    return {
        'status': 'ok', 'dataset_version': version, 'coverage': period,
        'topic': topic, 'metrics': metrics,
        'dimensions': {'organization': 'organizations.id', 'source': 'funding_sources.id',
                       'month': 'YYYY-MM (metric time basis; month-end cutoff for snapshots)'},
        'query_rules': ['Use ISO dates: start inclusive, end exclusive.',
                        'Snapshot metrics accumulate from dataset start through the exclusive cutoff; do not sum monthly snapshots.',
                        'Maximum 3 metrics, 2 grouping dimensions, 20 rows.',
                        'Use organization/source identifiers, not arbitrary SQL. Scope is enforced by the analytical tools.',
                        'Rejection rate is between 0 and 1; commitment coverage can exceed 1. Zero denominator means null, not zero.',
                        'Do not infer causation, fraud or misallocation from aggregates alone.'],
        'warnings': ['Synthetic data; not calibrated to the client.',
                     'Catalog contains definitions, not numerical evidence.',
                     'State grouping/filtering is deferred until historical-state semantics are implemented.'],
    }
