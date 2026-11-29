import itertools
import json
import sqlite3
from contextlib import closing, contextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import date
from uuid import uuid4

from .catalog import MANIFEST, METRICS

DB_PATH = MANIFEST.with_name('funds.sqlite')
DIMENSIONS = ('organization', 'source', 'month')
FORMULA_VERSION = 'v1'


class QueryError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class AccessScope:
    """Trusted configuration; None means all in this synthetic dataset."""
    organizations: tuple[str, ...] | None = None
    sources: tuple[str, ...] | None = None


@dataclass
class AnalysisSession:
    scope: AccessScope
    run_id: str = field(default_factory=lambda: uuid4().hex)
    evidence: dict = field(default_factory=dict)


_ACTIVE = ContextVar('decisionagent_session', default=None)


@contextmanager
def analysis_session(scope=None):
    """One session per run. Default full access ONLY for the local synthetic demo."""
    session = AnalysisSession(scope if scope is not None else AccessScope())
    token = _ACTIVE.set(session)
    try:
        yield session
    finally:
        _ACTIVE.reset(token)


def _invalid(message):
    raise QueryError('invalid_arguments', message)


def _iso(value):
    if not isinstance(value, str):
        _invalid('Dates must be YYYY-MM-DD strings.')
    try:
        result = date.fromisoformat(value)
    except ValueError:
        _invalid('Dates must be YYYY-MM-DD strings.')
    if result.isoformat() != value:
        _invalid('Dates must be YYYY-MM-DD strings.')
    return result


def _timestamp(day):
    return day.isoformat() + ' 00:00:00'


def _months(start, end):
    cursor = start.replace(day=1)
    while cursor < end:
        next_month = date(cursor.year + (cursor.month == 12), cursor.month % 12 + 1, 1)
        yield cursor.strftime('%Y-%m'), max(start, cursor), min(end, next_month)
        cursor = next_month


def _list(value, name, allowed, minimum, maximum):
    if not isinstance(value, list) or not minimum <= len(value) <= maximum:
        _invalid(f'{name} must be a list with {minimum} to {maximum} items.')
    if any(not isinstance(x, str) or x not in allowed for x in value) or len(set(value)) != len(value):
        _invalid(f'Invalid or repeated {name}; allowed: {list(allowed)}.')
    return value


def _ids(conn, table):
    # table is a private constant, never an LLM argument.
    return tuple(row[0] for row in conn.execute(f'SELECT id FROM {table} ORDER BY id'))


def _allowed(actual, configured):
    if configured is None:
        return actual
    if not isinstance(configured, tuple) or any(x not in actual for x in configured):
        raise QueryError('forbidden', 'Invalid trusted access scope.')
    return tuple(x for x in actual if x in configured)


def _pred(column, values):
    if not values:
        return '0=1', []
    return f'{column} IN ({",".join("?" for _ in values)})', list(values)


def _request_scope(orgs, sources):
    a, pa = _pred('r.org_id', orgs)
    b, pb = _pred('r.source_id', sources)
    return a + ' AND ' + b, pa + pb


def _compute(conn, metric, start, end, orgs, sources):
    """Each formula uses its own event grain, preventing fan-out joins."""
    lo, hi = _timestamp(start), _timestamp(end)
    scope, args = _request_scope(orgs, sources)
    source_pred, source_args = _pred('source_id', sources)
    if metric == 'requested_amount':
        sql = f'SELECT SUM(r.requested_amount_cop), COUNT(*) FROM requests r WHERE {scope} AND r.submitted_at >= ? AND r.submitted_at < ?'
    elif metric == 'approved_amount':
        sql = f"SELECT SUM(r.approved_amount_cop), COUNT(*) FROM requests r WHERE {scope} AND r.status='approved' AND r.decided_at >= ? AND r.decided_at < ?"
    elif metric == 'approval_time_days':
        sql = f"SELECT AVG((CAST(strftime('%s',r.decided_at) AS INTEGER)-CAST(strftime('%s',r.submitted_at) AS INTEGER))/86400.0), COUNT(*) FROM requests r WHERE {scope} AND r.status='approved' AND r.decided_at >= ? AND r.decided_at < ?"
    elif metric == 'rejection_rate':
        sql = f"SELECT AVG(CASE WHEN r.status='rejected' THEN 1.0 ELSE 0.0 END), COUNT(*) FROM requests r WHERE {scope} AND r.status IN ('approved','rejected') AND r.decided_at >= ? AND r.decided_at < ?"
    elif metric == 'disbursed_amount':
        sql = f'SELECT SUM(d.amount_cop), COUNT(*) FROM disbursements d JOIN requests r ON r.id=d.request_id WHERE {scope} AND d.effective_at >= ? AND d.effective_at < ?'
    elif metric == 'inflow_amount':
        return tuple(conn.execute(f'SELECT SUM(amount_cop), COUNT(*) FROM inflows WHERE {source_pred} AND effective_at >= ? AND effective_at < ?', [*source_args, lo, hi]).fetchone())
    elif metric == 'cash_balance':
        opening_pred, opening_args = _pred('id', sources)
        opening, n = conn.execute(f'SELECT COALESCE(SUM(opening_balance_cop),0), COUNT(*) FROM funding_sources WHERE {opening_pred}', opening_args).fetchone()
        if not n:
            return None, 0
        incoming = conn.execute(f'SELECT COALESCE(SUM(amount_cop),0) FROM inflows WHERE {source_pred} AND effective_at < ?', [*source_args, hi]).fetchone()[0]
        outgoing = conn.execute(f'SELECT COALESCE(SUM(d.amount_cop),0) FROM disbursements d JOIN requests r ON r.id=d.request_id WHERE {scope} AND d.effective_at < ?', [*args, hi]).fetchone()[0]
        return opening + incoming - outgoing, n
    elif metric == 'commitment_coverage':
        cash, _ = _compute(conn, 'cash_balance', start, end, orgs, sources)
        pending, n = _compute(conn, 'pending_disbursement', start, end, orgs, sources)
        return (cash / pending if cash is not None and pending > 0 else None), n
    elif metric == 'pending_disbursement':
        # Correlated payment sum per approved request, as of the same cutoff.
        sql = f'''SELECT COALESCE(SUM(r.approved_amount_cop - COALESCE(
                   (SELECT SUM(d.amount_cop) FROM disbursements d WHERE d.request_id=r.id AND d.effective_at < ?),0)),0), COUNT(*)
                   FROM requests r WHERE {scope} AND r.status='approved' AND r.decided_at < ?'''
        return tuple(conn.execute(sql, [hi, *args, hi]).fetchone())
    else:
        _invalid('Unknown metric.')
    return tuple(conn.execute(sql, [*args, lo, hi]).fetchone())


def query_metrics_payload(metrics, period, group_by, filters, limit=20):
    """Validate arguments, evaluate metrics and register exact returned evidence."""
    session = _ACTIVE.get()
    if session is None:
        return {'status': 'forbidden', 'message': 'Start a trusted analysis_session before invoking analytical tools.'}
    try:
        metrics = _list(metrics, 'metrics', METRICS, 1, 3)
        group_by = _list(group_by, 'group_by', DIMENSIONS, 0, 2)
        if not isinstance(period, dict) or set(period) != {'start', 'end'}:
            _invalid('period must contain exactly start and end.')
        start, end = _iso(period['start']), _iso(period['end'])
        if start >= end:
            _invalid('start must precede end.')
        if type(limit) is not int or not 1 <= limit <= 20:
            _invalid('limit must be an integer between 1 and 20.')
        if not isinstance(filters, dict) or any(k not in ('organization', 'source') for k in filters):
            _invalid('filters may contain only organization and source.')
        for metric in metrics:
            if any(d not in METRICS[metric][4] for d in [*group_by, *filters]):
                _invalid(f'Incompatible dimension for {metric}; use get_catalog.')
        manifest = json.loads(MANIFEST.read_text(encoding='utf-8'))
        first = _iso(manifest['period']['start'][:10])
        last = _iso(manifest['period']['end_exclusive'][:10])
        if start < first or end > last:
            _invalid(f'Period outside coverage: {first} to {last} (exclusive).')
        with closing(sqlite3.connect(DB_PATH.resolve().as_uri() + '?mode=ro', uri=True, timeout=5)) as conn:
            conn.execute('PRAGMA query_only=ON')
            actual = {'organization': _ids(conn, 'organizations'), 'source': _ids(conn, 'funding_sources')}
            allowed = {'organization': _allowed(actual['organization'], session.scope.organizations),
                       'source': _allowed(actual['source'], session.scope.sources)}
            if not all(allowed.values()):
                raise QueryError('forbidden', 'No authorized data scope.')
            # Source-level cash/inflows cannot be allocated to organizations.
            if allowed['organization'] != actual['organization'] and any(m in ('cash_balance','inflow_amount','commitment_coverage') for m in metrics):
                raise QueryError('forbidden', 'Source-level funding metrics require full organization scope.')
            for dim, raw in filters.items():
                vals = [raw] if isinstance(raw, str) else raw
                vals = _list(vals, dim, actual[dim], 1, len(actual[dim]))
                if any(v not in allowed[dim] for v in vals):
                    raise QueryError('forbidden', 'Requested filter exceeds authorized scope.')
                allowed[dim] = tuple(v for v in allowed[dim] if v in vals)
            options = {**allowed, 'month': [m for m, _, _ in _months(start, end)]}
            month_ranges = {m: (a,b) for m,a,b in _months(start,end)}
            groups = list(itertools.product(*(options[d] for d in group_by)))
            rows = []
            total_rows = len(groups) * len(metrics)
            for group in groups:
                dims = dict(zip(group_by, group))
                a,b = month_ranges[dims['month']] if 'month' in dims else (start,end)
                orgs = (dims['organization'],) if 'organization' in dims else allowed['organization']
                sources = (dims['source'],) if 'source' in dims else allowed['source']
                for metric in metrics:
                    if len(rows) >= limit:
                        break
                    value, n = _compute(conn, metric, a,b,orgs,sources)
                    rows.append({'row_key': '|'.join([metric, *(f'{d}={dims[d]}' for d in group_by)]),
                                 'metric': metric, **dims, 'value': value, 'unit': METRICS[metric][0],
                                 'sample_size': n, 'period': {'start': a.isoformat(), 'end': b.isoformat()}})
                if len(rows) >= limit:
                    break
        warnings = ['Synthetic data; not calibrated to client.']
        if any(METRICS[m][3] == 'snapshot' for m in metrics):
            warnings.append('Snapshots accumulate before each exclusive end; do not sum monthly balances.')
        if 'commitment_coverage' in metrics:
            warnings.append('Coverage = cash / pending commitments at same cutoff; can exceed 1. Null if pending is zero; not a liquidity forecast.')
        if any(r['value'] is None for r in rows):
            warnings.append('Null means no observations or denominator; not zero.')
        if total_rows > len(rows):
            warnings.append('Truncated in group order then metric order, not a ranking; narrow period or filters.')
        evidence_id = 'ev_' + uuid4().hex[:16]
        result = {'status': 'ok' if any(r['value'] is not None for r in rows) else 'no_data',
                  'evidence_id': evidence_id, 'run_id': session.run_id, 'dataset_version': manifest['dataset_version'],
                  'formula_version': FORMULA_VERSION, 'metrics': metrics, 'period': period,
                  'group_by': group_by, 'filters': filters, 'rows': rows, 'total_rows': total_rows,
                  'truncated': total_rows > len(rows), 'warnings': warnings}
        session.evidence[evidence_id] = {'result': deepcopy(result), 'scope': session.scope}
        return result
    except QueryError as exc:
        return {'status': exc.status, 'message': str(exc)}
    except (OSError, sqlite3.Error, ValueError, KeyError):
        return {'status': 'tool_error', 'message': 'Unable to read dataset or execute metric.'}
