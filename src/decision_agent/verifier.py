from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field
from decimal import Decimal, localcontext

from .catalog import METRICS
from .metrics import AccessScope
from .schemas import Claim, DecisionBrief, DerivedClaim, EvidenceReference, Period

VERIFIER_VERSION = 'v1'
TOLERANCES = {'COP': Decimal(0), 'count': Decimal(0),
              'ratio': Decimal('0.0005'), 'days': Decimal('0.005'),
              'percentage_points': Decimal('0.05')}
DIMENSIONS = ('organization', 'source', 'month', 'bucket')


class VerificationError(ValueError):
    def __init__(self, code: str, **details):
        super().__init__(code)
        self.code = code
        self.details = details


def require(condition, code):
    if not condition:
        raise VerificationError(code)


def number(value):
    require(type(value) in (int, float), 'missing_or_invalid_number')
    v = Decimal(str(value))
    require(v.is_finite(), 'missing_or_invalid_number')
    return v


def period(value):
    return Period.model_validate(value).model_dump()


def equal_number(actual, expected, unit):
    require(unit in TOLERANCES, 'unsupported_unit')
    a = number(actual)
    require(unit != 'count' or a == a.to_integral_value(), 'invalid_count')
    return abs(a - expected) <= TOLERANCES[unit]


def json_number(value):
    return int(value) if value == value.to_integral_value() else float(value)


def check_numeric(actual, expected, unit):
    if not equal_number(actual, expected, unit):
        raise VerificationError('numeric_mismatch', reported=actual, expected=json_number(expected),
                                unit=unit, absolute_error=json_number(abs(number(actual)-expected)),
                                tolerance=float(TOLERANCES[unit]))


@dataclass
class Report:
    checks: list[dict] = field(default_factory=list)

    def add(self, path, code, passed, **details):
        self.checks.append({'path': path, 'code': code, 'passed': passed, **details})

    def check(self, path, fn):
        try:
            details = fn() or {}
            self.add(path, 'ok', True, **details)
        except VerificationError as exc:
            self.add(path, exc.code, False, **exc.details)
        except (ValueError, TypeError, KeyError, AttributeError, ArithmeticError):
            # Malformed trusted evidence is a failure, not a successful check.
            self.add(path, 'invalid_evidence_structure', False)

    def finish(self, status=None):
        failed = sum(not x['passed'] for x in self.checks)
        return {'verifier_version': VERIFIER_VERSION,
                'status': status or ('failed' if failed else 'claims_verified'),
                'checks': self.checks, 'checks_passed': len(self.checks) - failed,
                'checks_failed': failed, 'prose_verified': False,
                'task_success_verified': False,
                'tolerances': {k: float(v) for k, v in TOLERANCES.items()}}


@dataclass(frozen=True)
class Resolved:
    ref: EvidenceReference
    payload: dict
    row: dict
    value: Decimal
    unit: str
    period: dict

    @property
    def dims(self):
        return {k: self.row[k] for k in DIMENSIONS if k in self.row}


class EvidenceResolver:
    def __init__(self, registry, run_id, scope):
        require(isinstance(scope, AccessScope), 'trusted_scope_required')
        require(isinstance(registry, dict), 'invalid_registry')
        self.registry, self.run_id, self.scope = registry, run_id, scope
        self._checked = {}

    def payload(self, eid, active=()):
        require(eid not in active and len(active) < 32, 'invalid_parent_chain')
        if eid in self._checked:
            return self._checked[eid]
        require(eid in self.registry, 'evidence_not_found')
        entry = self.registry[eid]
        require(isinstance(entry.get('scope'), AccessScope) and entry['scope'] == self.scope,
                'scope_mismatch')
        p = entry['result']
        require(p.get('run_id') == self.run_id and p.get('evidence_id') == eid,
                'evidence_identity_mismatch')
        require(isinstance(p.get('dataset_version'), str) and bool(p['dataset_version'])
                and p.get('formula_version') == 'v1', 'unknown_evidence_version')
        period(p['period'])
        for dim, allowed in (('organization', self.scope.organizations), ('source', self.scope.sources)):
            filters = p.get('filters', {})
            require(isinstance(filters, dict), 'invalid_filters')
            if dim in filters and allowed is not None:
                values = filters[dim] if isinstance(filters[dim], list) else [filters[dim]]
                require(all(v in allowed for v in values), 'scope_mismatch')
            if allowed is not None:
                for row in p.get('rows', []):
                    require(dim not in row or row[dim] in allowed, 'scope_mismatch')
        if p.get('tool') in ('analyze_trends', 'detect_anomalies'):
            require(bool(p.get('parent_evidence_ids')), 'missing_parent_evidence')
        for parent in p.get('parent_evidence_ids', []):
            parent_p = self.payload(parent, (*active, eid))
            require(parent_p['dataset_version'] == p['dataset_version'] and
                    parent_p['formula_version'] == p['formula_version'], 'evidence_version_mismatch')
        self._checked[eid] = p
        return p

    def resolve(self, ref):
        p = self.payload(ref.evidence_id)
        require(p.get('status') in ('ok', 'insufficient_data'), 'unusable_evidence_status')
        rows = list(p.get('rows', []))
        # T03 stores comparison rows outside rows; explicit-period aliases are unique.
        comparison = p.get('comparison') or {}
        for key in ('baseline', 'current'):
            row = comparison.get(key)
            if row and row not in rows:
                rows.append(row)
        if p.get('status') == 'ok':
            rows.extend(p.get('derived_rows', []))
        matches = [r for r in rows if r.get('row_key') == ref.row_key]
        require(len(matches) == 1, 'row_not_found_or_ambiguous')
        row = matches[0]
        if ref.field == 'sample_size':
            unit = 'count'
            require(type(row.get('sample_size')) is int and row['sample_size'] >= 0, 'invalid_sample_size')
        else:
            unit = row.get('unit')
        require(unit in TOLERANCES, 'unsupported_unit')
        rp = period(row.get('period', p['period']))
        if ref.row_key.startswith('change:') and p.get('tool') == 'analyze_trends':
            a = period(comparison['baseline']['period'])
            b = period(comparison['current']['period'])
            rp = {'start': min(a['start'], b['start']), 'end': max(a['end'], b['end'] )}
        return Resolved(ref, p, row, number(row.get(ref.field)), unit, rp)


def check_direct(claim: Claim, resolver):
    r = resolver.resolve(claim.ref)
    require(claim.metric == r.row.get('metric'), 'metric_mismatch')
    require(claim.unit == r.unit, 'unit_mismatch')
    if claim.period is not None:
        require(claim.period.model_dump() == r.period, 'period_mismatch')
    check_numeric(claim.value, r.value, r.unit)
    return {'expected': json_number(r.value), 'unit': r.unit, 'resolved_period': r.period}


def comparable(rs):
    first = rs[0]
    for r in rs[1:]:
        require(r.payload['dataset_version'] == first.payload['dataset_version'] and
                r.payload['formula_version'] == first.payload['formula_version'], 'evidence_version_mismatch')
        require(r.payload.get('filters') == first.payload.get('filters'), 'filter_mismatch')
        require(r.unit == first.unit and r.ref.field == first.ref.field, 'operand_unit_mismatch')
    # Prevent the same logical observation being counted twice via repeated queries/aliases.
    identities = [(r.row.get('metric'), tuple(sorted(r.dims.items())), tuple(sorted(r.period.items())), r.ref.field) for r in rs]
    require(len(identities) == len(set(identities)), 'duplicate_logical_operand')


def full_group(rs):
    """Require a single complete grouped T02 result, not arbitrary subsets."""
    first = rs[0]
    p = first.payload
    require(all(r.ref.evidence_id == first.ref.evidence_id for r in rs), 'different_group_evidence')
    require(p.get('status') == 'ok' and p.get('truncated') is False and
            p.get('total_rows') == len(p.get('rows', [])), 'incomplete_group')
    require(len(p.get('group_by', [])) == 1 and not p.get('tool'), 'unsupported_group')
    dim = p['group_by'][0]
    require(dim in ('organization', 'source', 'month'), 'unsupported_group')
    metric = first.row['metric']
    selected = [r for r in p['rows'] if r.get('metric') == metric]
    require(len(selected) >= 2 and {r['row_key'] for r in selected} ==
            {r.ref.row_key for r in rs} and len(selected) == len(rs), 'incomplete_group')
    require(all(r.ref.field == 'value' and r.row.get('metric') == metric and
                r.row.get(dim) is not None for r in rs), 'incompatible_group')
    require(len({r.row[dim] for r in rs}) == len(rs), 'duplicate_group')
    return dim


def check_derived(claim: DerivedClaim, resolver):
    rs = [resolver.resolve(ref) for ref in claim.operands]
    comparable(rs)
    first, second = rs[:2]
    op, metric = claim.operation, first.row.get('metric')
    same_metric = all(r.row.get('metric') == metric for r in rs)
    same_period = all(r.period == first.period for r in rs)
    resolved_period = first.period if same_period else None
    require(all(r.ref.field == 'value' for r in rs), 'unsupported_derived_field')
    require(all(r.payload.get('status') == 'ok' for r in rs), 'insufficient_operand_evidence')
    values = [r.value for r in rs]
    a, b = values[:2]
    unit = first.unit
    if op in ('sum', 'share', 'minimum', 'maximum'):
        dim = full_group(rs)
        require(same_metric and metric in METRICS, 'operand_metric_mismatch')
        if dim == 'month':
            require(op in ('minimum', 'maximum') or METRICS[metric][3] == 'sum', 'nonadditive_metric')
            resolved_period = period(first.payload['period'])
        else:
            require(same_period, 'operand_period_mismatch')
        if op in ('sum', 'share'):
            require(METRICS[metric][3] == 'sum', 'nonadditive_metric')
        total = sum(values)
        if op == 'share':
            require(total > 0 and all(v >= 0 for v in values), 'invalid_share_denominator')
            expected, unit = a / total, 'ratio'
        else:
            expected = {'sum': sum, 'minimum': min, 'maximum': max}[op](values)
    elif op in ('ratio', 'difference') and not same_metric:
        pair = (metric, second.row.get('metric'))
        require(first.dims == second.dims and same_period, 'incompatible_financial_operands')
        if op == 'ratio':
            require(pair == ('cash_balance', 'pending_disbursement'), 'incompatible_ratio_operands')
            require(b > 0, 'zero_or_invalid_denominator')
            expected, unit = a / b, 'ratio'
        else:
            require(pair in (('pending_disbursement','cash_balance'),('cash_balance','pending_disbursement')), 'operand_metric_mismatch')
            expected = a - b
    else:
        require(same_metric and metric in METRICS, 'operand_metric_mismatch')
        # Temporal changes: current first, baseline second, identical entity/filter.
        if not same_period:
            dims1 = {k:v for k,v in first.dims.items() if k not in ('month','bucket')}
            dims2 = {k:v for k,v in second.dims.items() if k not in ('month','bucket')}
            require(dims1 == dims2 and first.period['start'] >= second.period['end'], 'temporal_order_or_dimension_mismatch')
            resolved_period = {'start': second.period['start'], 'end': first.period['end']}
        else:
            require(op != 'relative_change', 'relative_change_requires_distinct_periods')
            require(first.ref.evidence_id == second.ref.evidence_id and
                    first.payload.get('group_by') in (['source'], ['organization']), 'incompatible_comparison_groups')
        if op == 'difference':
            expected = a - b
        elif op in ('ratio', 'relative_change'):
            require(b != 0, 'zero_or_invalid_denominator')
            expected, unit = (a / b if op == 'ratio' else (a-b)/abs(b)), 'ratio'
        else:
            raise VerificationError('unsupported_operation')
    require(claim.unit == unit, 'unit_mismatch')
    if claim.period is not None:
        require(claim.period.model_dump() == resolved_period, 'period_mismatch')
    check_numeric(claim.value, expected, unit)
    return {'expected': json_number(expected), 'unit': unit, 'resolved_period': resolved_period,
            'operation': op}


def check_observation(obs, resolver):
    p = resolver.payload(obs.evidence_id)
    if obs.assertion in ('is_anomaly', 'not_anomaly'):
        require(p.get('tool') == 'detect_anomalies' and p.get('status') == 'ok'
                and p.get('truncated') is False, 'anomaly_not_classified')
        rows = [r for r in p.get('rows', []) if r.get('row_key') == obs.row_key]
        require(len(rows) == 1, 'row_not_found_or_ambiguous')
        require(rows[0].get('is_anomaly') is (obs.assertion == 'is_anomaly'), 'anomaly_flag_mismatch')
    else:
        require(p.get('status') == obs.assertion, 'observation_status_mismatch')
    return {'assertion': obs.assertion}


def _normalized(s):
    return ''.join(c for c in unicodedata.normalize('NFKD', s.casefold()) if not unicodedata.combining(c))


def check_requirements(brief, question, resolver, expected_period=None):
    """Small, explicit lexical gates for recognizable tasks; not general NLP entailment."""
    q = _normalized(question)
    claims = [c for i in brief.insights for c in i.claims]
    observations = [o for i in brief.insights for o in i.observations]
    rules = []
    def direct_for(metric):
        return [c for c in claims if isinstance(c, Claim) and c.metric == metric and c.ref.field == 'value']
    def check_period(rp):
        if expected_period is not None:
            require(rp == period(expected_period), 'task_period_mismatch')
    if 'desembolso' in q and ('proporcion' in q or 'participacion' in q) and ('mayor' in q or 'menor' in q) and 'organizacion' in q:
        rules.append('disbursement_share_rank')
        shares = [c for c in claims if isinstance(c, DerivedClaim) and c.operation == 'share']
        require(bool(shares), 'missing_share_claim')
        for c in shares:
            rs = [resolver.resolve(r) for r in c.operands]
            dim = full_group(rs)
            require(dim == 'organization' and rs[0].row['metric'] == 'disbursed_amount', 'wrong_rank_metric_or_dimension')
            require(rs[0].value == (min if 'menor' in q else max)(r.value for r in rs), 'rank_mismatch')
            require(not rs[0].payload.get('filters', {}).get('organization'), 'filtered_ranking')
            check_period(rs[0].period)
    if 'cobertura' in q and 'compromis' in q and ('menor' in q or 'mayor' in q) and 'fuente' in q:
        rules.append('commitment_coverage_rank')
        cover = direct_for('commitment_coverage')
        require(bool(cover), 'missing_coverage_claim')
        # Require at least one cited ratio for the extreme source, not merely pending amount.
        winners = []
        for c in cover:
            r = resolver.resolve(c.ref); p = r.payload
            require(p.get('group_by') == ['source'] and p.get('status') == 'ok' and
                    p.get('truncated') is False and p.get('total_rows') == len(p.get('rows', [])) and
                    not p.get('filters', {}).get('source'), 'incomplete_coverage_group')
            rows = [row for row in p['rows'] if row['metric'] == c.metric and row['value'] is not None]
            require(len(rows) >= 2, 'insufficient_comparison')
            if r.value == (min if 'menor' in q else max)(number(row['value']) for row in rows):
                winners.append(r)
        require(bool(winners), 'rank_mismatch')
        for r in winners:
            check_period(r.period)
            if 'cifras' in q or 'explica' in q:
                for m in ('cash_balance','pending_disbursement'):
                    require(any((x := resolver.resolve(c.ref)).row.get('source') == r.row.get('source') and x.period == r.period
                                and x.payload.get('filters') == r.payload.get('filters') for c in direct_for(m)), 'missing_coverage_components')
    if 'tiempo' in q and 'aprobacion' in q and 'semestre' in q and ('cambio' in q or 'vari' in q):
        rules.append('semester_approval_change')
        changes = [c for c in claims if isinstance(c, Claim) and c.metric in
                   ('approval_time_days__relative_change','approval_time_days__absolute_change')]
        valid = False
        for c in changes:
            p = resolver.resolve(c.ref).payload
            comp = p.get('comparison') or {}
            a,b = comp.get('baseline',{}),comp.get('current',{})
            if a and b and a.get('period',{}).get('end') == b.get('period',{}).get('start'):
                pa,pb = period(a['period']),period(b['period'])
                year = pa['start'][:4]
                valid |= (pa == {'start':year+'-01-01','end':year+'-07-01'} and
                          pb == {'start':year+'-07-01','end':str(int(year)+1)+'-01-01'} and
                          (expected_period is None or expected_period == {'start':pa['start'],'end':pb['end']}))
        # Derived chronological changes also supported if operands are the requested semesters.
        for c in claims:
            if isinstance(c, DerivedClaim) and c.operation in ('difference','relative_change'):
                a,b = [resolver.resolve(ref) for ref in c.operands]
                year=b.period['start'][:4]
                valid |= (a.row.get('metric') == b.row.get('metric') == 'approval_time_days' and
                          b.period == {'start':year+'-01-01','end':year+'-07-01'} and
                          a.period == {'start':year+'-07-01','end':str(int(year)+1)+'-01-01'} and
                          (expected_period is None or expected_period == {'start':b.period['start'],'end':a.period['end']}))
        require(valid, 'missing_or_wrong_semester_comparison')
    if ('atipic' in q or 'anomali' in q) and ('mes' in q or 'organizacion' in q):
        rules.append('iqr_classification')
        relevant = []
        for o in observations:
            p = resolver.payload(o.evidence_id)
            if p.get('tool') != 'detect_anomalies':
                continue
            dim = 'month' if 'mes' in q else 'organization'
            if p.get('group_by') != [dim] or ('aprobado' in q and p.get('metrics') != ['approved_amount']):
                continue
            check_period(p['period']); relevant.append((o,p))
        require(bool(relevant), 'missing_anomaly_observation')
        for o,p in relevant:
            if p.get('status') in ('insufficient_data','no_data'):
                require(brief.status != 'complete' and o.assertion == p['status'], 'abstention_required')
            elif p.get('status') == 'ok':
                positives = {x.row_key for x in observations if x.evidence_id == o.evidence_id and x.assertion == 'is_anomaly'}
                negatives = {x.row_key for x in observations if x.evidence_id == o.evidence_id and x.assertion == 'not_anomaly'}
                flags = {r['row_key'] for r in p['rows'] if r.get('is_anomaly') is True}
                nonflags = {r['row_key'] for r in p['rows'] if r.get('is_anomaly') is False}
                if flags:
                    require(bool(positives), 'missing_positive_anomaly')
                    if 'detecta' in q or 'identifica' in q:
                        require(flags == positives, 'incomplete_anomaly_listing')
                else:
                    require(nonflags and nonflags == negatives, 'incomplete_negative_classification')
    return {'rules_applied': rules, 'coverage': 'limited_lexical_rules'}


def verify_result(result: dict, *, question: str, scope: AccessScope,
                  expected_period: dict | None = None) -> dict:
    """Return a report without mutating the input; never certify natural language.

    scope and expected_period come from the caller, not candidate JSON. A period hint
    is not an access restriction. expected_period is only used by recognized gates.
    """
    report = Report()
    if not isinstance(result, dict) or result.get('format_valid') is not True or result.get('decision_brief') is None:
        return report.finish('not_applicable')
    if result.get('status') not in ('unverified','partial','insufficient_evidence') or (result.get('usage') or {}).get('stop_reason'):
        return report.finish('not_applicable')
    try:
        brief = DecisionBrief.model_validate(result['decision_brief'])
        require(brief.run_id == result['run_id'] and brief.stakeholder == result['stakeholder'], 'brief_metadata_mismatch')
        resolver = EvidenceResolver(result['evidence'], brief.run_id, scope)
        require(isinstance(question,str) and bool(question.strip()), 'question_required')
        if expected_period is not None:
            period(expected_period)
    except VerificationError as exc:
        report.add('brief', exc.code, False)
        return report.finish()
    except (ValueError, TypeError, KeyError, AttributeError):
        report.add('brief','invalid_brief_or_registry',False)
        return report.finish()
    if not brief.insights:
        # A safe refusal without registered evidence is not a verified finding.
        return report.finish('abstention_unverified')
    with localcontext() as ctx:
        ctx.prec = 40
        for i, insight in enumerate(brief.insights):
            for j, claim in enumerate(insight.claims):
                report.check(f'insights.{i}.claims.{j}', lambda c=claim: check_direct(c,resolver) if isinstance(c,Claim) else check_derived(c,resolver))
            for j, obs in enumerate(insight.observations):
                report.check(f'insights.{i}.observations.{j}', lambda o=obs: check_observation(o,resolver))
        if not any(not c['passed'] for c in report.checks):
            report.check('task_requirements', lambda: check_requirements(brief,question,resolver,expected_period))
    if any(not c['passed'] for c in report.checks):
        return report.finish('failed')
    if brief.status == 'insufficient_evidence':
        supported = any(o.assertion in ('insufficient_data','no_data','forbidden') for i in brief.insights for o in i.observations)
        return report.finish('abstention_supported' if supported else 'abstention_unverified')
    if brief.status == 'partial':
        return report.finish('partial_claims_verified')
    return report.finish('claims_verified')
