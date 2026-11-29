from __future__ import annotations

import json
from datetime import date
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictFloat,
    StrictInt,
    StringConstraints,
    ValidationError,
    model_validator,
)

SCHEMA_VERSION = 'v1'
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=600)]
Key = Annotated[str, StringConstraints(min_length=1, max_length=180)]
EvidenceID = Annotated[str, StringConstraints(pattern=r'^ev_[0-9a-f]{16}$')]
Number = StrictInt | StrictFloat
Unit = Literal['COP', 'days', 'ratio', 'percentage_points', 'count']
Role = Literal['direction', 'treasury', 'administration']


class StrictModel(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False, frozen=True)


class Period(StrictModel):
    start: str
    end: str

    @model_validator(mode='after')
    def valid_dates(self):
        a, b = date.fromisoformat(self.start), date.fromisoformat(self.end)
        if a.isoformat() != self.start or b.isoformat() != self.end or a >= b:
            raise ValueError('Expected ISO dates and start < exclusive end.')
        return self


class EvidenceReference(StrictModel):
    evidence_id: EvidenceID
    row_key: Key
    field: Literal['value', 'sample_size'] = 'value'


class Claim(StrictModel):
    kind: Literal['direct']
    metric: Key
    value: Number
    unit: Unit
    ref: EvidenceReference
    period: Period | None = None

    @model_validator(mode='after')
    def check_count(self):
        if self.ref.field == 'sample_size' and (self.unit != 'count' or type(self.value) is not int or self.value < 0):
            raise ValueError('Sample size must be a nonnegative integer in count.')
        return self


class DerivedClaim(StrictModel):
    kind: Literal['derived']
    metric: Key
    value: Number
    unit: Unit
    operation: Literal['sum', 'difference', 'ratio', 'relative_change', 'share', 'minimum', 'maximum']
    operands: Annotated[list[EvidenceReference], Field(min_length=2, max_length=20)]
    period: Period | None = None

    @model_validator(mode='after')
    def check_operands(self):
        keys = [(r.evidence_id, r.row_key, r.field) for r in self.operands]
        if len(keys) != len(set(keys)):
            raise ValueError('Duplicate operands.')
        if self.operation in ('difference', 'ratio', 'relative_change') and len(keys) != 2:
            raise ValueError('Operation requires exactly two operands.')
        if self.operation in ('ratio', 'relative_change', 'share') and self.unit != 'ratio':
            raise ValueError('Relative operations must use ratio.')
        return self


NumericClaim = Annotated[Claim | DerivedClaim, Field(discriminator='kind')]


class EvidenceObservation(StrictModel):
    """Non-numeric claim: tool-level status or row-level anomaly classification."""
    evidence_id: EvidenceID
    assertion: Literal['insufficient_data', 'no_data', 'forbidden', 'is_anomaly', 'not_anomaly']
    row_key: Key | None = None

    @model_validator(mode='after')
    def check_location(self):
        row_level = self.assertion in ('is_anomaly', 'not_anomaly')
        if row_level != (self.row_key is not None):
            raise ValueError('Anomaly assertions require row_key; statuses refer to the result.')
        return self


class Recommendation(StrictModel):
    action: Text
    priority: Literal['high', 'medium', 'low'] = 'medium'


class Insight(StrictModel):
    finding: Text
    claims: Annotated[list[NumericClaim], Field(max_length=12)] = Field(default_factory=list)
    observations: Annotated[list[EvidenceObservation], Field(max_length=12)] = Field(default_factory=list)
    interpretation: Text
    recommendation: Recommendation | None = None
    limitations: Annotated[list[Text], Field(max_length=5)] = Field(default_factory=list)

    @model_validator(mode='after')
    def evidence_required(self):
        if not self.claims and not self.observations:
            raise ValueError('Each insight needs at least one structured claim or observation.')
        return self


class BriefCandidate(StrictModel):
    status: Literal['complete', 'partial', 'insufficient_evidence']
    summary: Text
    insights: Annotated[list[Insight], Field(max_length=3)]
    limitations: Annotated[list[Text], Field(min_length=1, max_length=6)]
    follow_up_questions: Annotated[list[Text], Field(max_length=3)] = Field(default_factory=list)

    @model_validator(mode='after')
    def check_status(self):
        if self.status != 'insufficient_evidence' and not self.insights:
            raise ValueError('Complete/partial briefs require insights.')
        if self.status == 'insufficient_evidence':
            for insight in self.insights:
                if insight.recommendation or any(o.assertion in ('is_anomaly', 'not_anomaly') for o in insight.observations):
                    raise ValueError('Abstentions cannot classify anomalies or prescribe actions.')
        return self


class DecisionBrief(BriefCandidate):
    run_id: Key
    stakeholder: Role
    schema_version: Literal['v1'] = SCHEMA_VERSION
    verification_status: Literal['unverified'] = 'unverified'


def _reject_constant(value):
    raise ValueError('Non-finite JSON number.')


def _unique_keys(pairs):
    result = {}
    for k, v in pairs:
        if k in result:
            raise ValueError('Duplicate JSON key.')
        result[k] = v
    return result


def parse_candidate(raw: str) -> BriefCandidate:
    """Strict JSON object only: no regex extraction, repair, or LLM calls."""
    if not isinstance(raw, str) or len(raw) > 40_000:
        raise ValueError('Expected bounded JSON string.')
    value = json.loads(raw, object_pairs_hook=_unique_keys, parse_constant=_reject_constant)
    return BriefCandidate.model_validate(value)


def brief_instructions() -> str:
    """Compact format instructions, compatible with existing final_answer string."""
    return '''FORMATO FINAL OBLIGATORIO (sustituye cualquier formato anterior de respuesta).
Llama final_answer con answer = UN STRING JSON válido, sin Markdown ni texto externo.
Objeto raíz: status (complete, partial, insufficient_evidence), summary, insights (0-3), limitations (lista no vacía), follow_up_questions (opcional).
Cada insight: finding, interpretation, claims (lista), observations (lista opcional), recommendation (objeto action y priority high/medium/low, o null), limitations (lista opcional).
Claim directo: {"kind":"direct","metric":"nombre exacto de fila","value":123,"unit":"COP","ref":{"evidence_id":"ev_...","row_key":"clave exacta"}}. Para n de una fila, añade field:"sample_size" en ref, unit:"count", metric igual al de la fila. Copia valores exactos; usa ratio decimal, no porcentaje. period opcional: {"start":"YYYY-MM-DD","end":"YYYY-MM-DD"} si consta en fila.
Claim derivado: {"kind":"derived","metric":"nombre de derivación","value":0.5,"unit":"ratio","operation":"share","operands":[{"evidence_id":"ev_...","row_key":"..."},{"evidence_id":"ev_...","row_key":"..."}]}. Operaciones: sum, difference (primero menos segundo), ratio (primero/segundo), relative_change (actual menos base dividido por abs(base), orden actual,base), share (primero dividido por suma de TODOS los operandos, cada fila una vez), minimum, maximum. Para sum/share/ranking incluye todos los grupos comparables autorizados sin truncar; no mezcles cortes, unidades ni métricas incompatibles. No sumes saldos de distintos cortes ni medias/tasas. Usa resultados derivados de tools directamente cuando existan (derived_rows, comparison.baseline/current).
Observation: {"evidence_id":"ev_...","assertion":"insufficient_data"} para estado de tool (también no_data, forbidden); para clasificación IQR assertion is_anomaly/not_anomaly y row_key exacta obligatoria. No clasifiques si hay muestra insuficiente.
Cada insight requiere claims u observations. Todas las cifras del análisis van en claims, no en prosa; no escribas cifras nuevas en summary, finding, interpretation, action o limitations. En prosa identifica entidad y sentido; para comparaciones y rankings incluye referencias de los grupos relevantes. Prioriza un insight conciso y las cifras esenciales. Usa COP, days, ratio, percentage_points o count. No inventes claves; no incluyas run_id, stakeholder, verified, verification_status ni otros campos. Si falta evidencia, status insufficient_evidence, insights vacíos o descriptivos sin recommendation ni clasificación IQR. Indica límites y no supongas causas. No afirmes que verificaste el contenido. Datos sintéticos; revisión humana.

REGLAS DE COMPLETITUD ANALÍTICA:

- Si la pregunta solicita una proporción, participación,
  diferencia, variación o total, y las evidencias contienen
  los operandos necesarios, utiliza DerivedClaim.

- No confundas la ausencia de una métrica precalculada
  con la insuficiencia de datos para calcularla.

- No inventes operandos ni valores.

- Para calcular participaciones, utiliza un conjunto
  completo de observaciones comparables y no truncadas.

- No declares la respuesta como complete cuando hayas
  omitido una operación indispensable para responder
  plenamente a la pregunta.

- No repitas consultas que ya proporcionaron evidencia
  suficiente, salvo que exista una necesidad analítica
  concreta.
'''


def render_brief(brief: DecisionBrief) -> str:
    """Human-readable view derived from structured candidate, not independently verified."""
    lines = [brief.summary]
    for insight in brief.insights:
        lines.append(f'\nHallazgo: {insight.finding}')
        for claim in insight.claims:
            refs = [claim.ref] if isinstance(claim, Claim) else claim.operands
            refs_text = '; '.join(f'{r.evidence_id}/{r.row_key}' + (f'/{r.field}' if r.field != 'value' else '') for r in refs)
            lines.append(f'- {claim.metric}: {claim.value} {claim.unit} [{refs_text}]')
        for o in insight.observations:
            lines.append(f'- {o.assertion}: {o.evidence_id}' + (f'/{o.row_key}' if o.row_key else ''))
        lines.append(f'Interpretación: {insight.interpretation}')
        if insight.recommendation:
            lines.append(f'Acción sugerida: {insight.recommendation.action} (prioridad {insight.recommendation.priority})')
        lines.extend(f'Limitación: {s}' for s in insight.limitations)
    lines.extend(f'Limitación: {s}' for s in brief.limitations)
    lines.extend(f'Pregunta de seguimiento: {s}' for s in brief.follow_up_questions)
    return '\n'.join(lines)


def attach_decision_brief(result: dict) -> dict:
    """Adapt existing run_agent result, preserving telemetry and safety gates.

    Call only after run_agent has assembled trusted metadata and status.
    Fail closed on invalid formats. No semantic or evidence verification here.
    """
    out = dict(result)
    out.update(decision_brief=None, format_valid=None, schema_errors=[], verified=False)
    if out.get('status') not in ('unverified', 'no_numeric_evidence'):
        if out.get('status') == 'partial':
            out['raw_candidate'] = out.get('answer')
            out['answer'] = None  # max steps: do not present incomplete candidate as a brief
        return out
    raw = out.get('answer')
    out['raw_candidate'] = raw
    try:
        candidate = parse_candidate(raw)
        if (not out.get('evidence') or out['status'] == 'no_numeric_evidence') and (candidate.status != 'insufficient_evidence' or candidate.insights):
            raise ValueError('Without evidence, only an abstention without insights is allowed.')
        brief = DecisionBrief.model_validate({**candidate.model_dump(), 'run_id': out['run_id'], 'stakeholder': out['stakeholder']})
    except (ValueError, TypeError, KeyError, RecursionError) as exc:
        out.update(status='invalid_format', answer=None, format_valid=False)
        if isinstance(exc, ValidationError):
            out['schema_errors'] = [{'loc': list(e['loc']), 'type': e['type']} for e in exc.errors(include_input=False, include_url=False, include_context=False)]
        else:
            out['schema_errors'] = [{'type': type(exc).__name__}]
        return out
    out.update(decision_brief=brief.model_dump(mode='json'), format_valid=True,
               answer=render_brief(brief),
               status='unverified' if brief.status == 'complete' else brief.status)
    return out
