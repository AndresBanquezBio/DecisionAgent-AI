import argparse
import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from time import perf_counter
from uuid import uuid4
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from src.decision_agent.budget import BudgetGuard, BudgetExceeded
from src.decision_agent.catalog import METRICS
from src.decision_agent.config import ROOT, API_BASE, load_settings
from src.decision_agent.context import build_context
from src.decision_agent.metrics import AccessScope

VERSION = 'baseline-v1'
MODEL = 'gpt-6-luna'
DB = ROOT / 'data/synthetic/funds.sqlite'
DATASET = 'synthetic-v1-seed42-n500'
MAX_PAYLOAD_BYTES = 200_000  # fail closed, never truncate
SNAPSHOTS = {'cash_balance', 'pending_disbursement', 'commitment_coverage'}
GLOBAL = {'cash_balance', 'inflow_amount', 'commitment_coverage'}


def canonical(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def sha(obj):
    return hashlib.sha256(canonical(obj).encode()).hexdigest()


def load_cases():
    return json.loads((ROOT/'evaluation/cases.json').read_text(encoding='utf-8'))['cases']


def _scope(case):
    s = case['scope']
    if set(s) != {'organizations','sources'}:
        raise ValueError('Invalid trusted scope')
    for v in s.values():
        if v is not None and (not isinstance(v, list) or not v or any(type(x) is not str for x in v) or len(set(v)) != len(v)):
            raise ValueError('Invalid trusted scope list')
    return AccessScope(**{k: None if v is None else tuple(v) for k,v in s.items()})


def build_payload(case, *, db_path=DB):
    """Read only necessary event families over the complete authorized window.
    No case-specific entity selection, no grouping, no computed answers.
    """
    scope = _scope(case)
    ctx = build_context(case['stakeholder'], scope=scope, period=case['period'])
    lo, hi = ctx.period
    projection = case['baseline_projection']
    if not projection or not set(projection) <= set(METRICS):
        raise ValueError('Invalid metric projection')
    metrics = set(projection)
    path = Path(db_path)
    manifest = json.loads(path.with_name('manifest.json').read_text(encoding='utf-8'))
    db_hash = hashlib.sha256(path.read_bytes()).hexdigest()
    if manifest['dataset_version'] != DATASET or manifest['sha256_sqlite'] != db_hash:
        raise ValueError('Dataset incompatible with experiment')
    start, end = (manifest['period'][k][:10] for k in ('start','end_exclusive'))
    if not start <= lo < hi <= end:
        raise ValueError('Period outside dataset')
    if case.get('comparison_period'):
        cmp = build_context(case['stakeholder'], scope=scope, period=case['comparison_period']).period
        if not lo <= cmp[0] < cmp[1] <= hi:
            raise ValueError('Comparison outside overall period')
    tables, unavailable = {}, []
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro', uri=True)) as conn:
        conn.execute('PRAGMA query_only=ON')
        all_org = {r[0] for r in conn.execute('SELECT id FROM organizations')}
        all_src = {r[0] for r in conn.execute('SELECT id FROM funding_sources')}
        org = sorted(all_org if scope.organizations is None else scope.organizations)
        src = sorted(all_src if scope.sources is None else scope.sources)
        if not set(org)<=all_org or not set(src)<=all_src or not org or not src:
            raise ValueError('Unauthorized or invalid scope')
        if set(org)!=all_org:
            unavailable = sorted(metrics & GLOBAL)
            metrics -= GLOBAL
        marks = lambda seq: ','.join('?' for _ in seq)
        request_filter = f'r.org_id IN ({marks(org)}) AND r.source_id IN ({marks(src)})'
        source_filter = f'source_id IN ({marks(src)})'
        params = org + src
        def table(name, sql, args, date_field=None):
            cur = conn.execute(sql,args)
            tables[name] = {'columns':[x[0] for x in cur.description], 'rows':[list(r) for r in cur], 'date_field':date_field}
        if 'requested_amount' in metrics:
            table('submissions', f"SELECT r.id AS row_id,r.org_id,r.source_id,r.submitted_at,r.requested_amount_cop FROM requests r WHERE {request_filter} AND r.submitted_at>=? AND r.submitted_at<? ORDER BY r.id", params+[lo,hi], 'submitted_at')
        if metrics & {'approved_amount','approval_time_days','pending_disbursement','commitment_coverage'}:
            lower = start if metrics & {'pending_disbursement','commitment_coverage'} else lo
            table('approvals', f"SELECT r.id AS row_id,r.org_id,r.source_id,r.submitted_at,r.decided_at,r.approved_amount_cop FROM requests r WHERE {request_filter} AND r.status='approved' AND r.decided_at>=? AND r.decided_at<? ORDER BY r.id", params+[lower,hi], 'decided_at')
        if 'rejection_rate' in metrics:
            table('decisions', f"SELECT r.id AS row_id,r.org_id,r.source_id,r.decided_at,r.status FROM requests r WHERE {request_filter} AND r.status IN ('approved','rejected') AND r.decided_at>=? AND r.decided_at<? ORDER BY r.id", params+[lo,hi], 'decided_at')
        if metrics & {'disbursed_amount', *SNAPSHOTS}:
            lower = start if metrics & SNAPSHOTS else lo
            table('payments', f"SELECT d.id AS row_id,d.request_id,r.org_id,r.source_id,d.effective_at,d.amount_cop FROM disbursements d JOIN requests r ON r.id=d.request_id WHERE {request_filter} AND d.effective_at>=? AND d.effective_at<? ORDER BY d.id", params+[lower,hi], 'effective_at')
        if metrics & GLOBAL:
            lower = start if metrics & {'cash_balance','commitment_coverage'} else lo
            table('inflows', f'SELECT id AS row_id,source_id,effective_at,amount_cop FROM inflows WHERE {source_filter} AND effective_at>=? AND effective_at<? ORDER BY id', src+[lower,hi], 'effective_at')
        if metrics & {'cash_balance','commitment_coverage'}:
            table('opening', f'SELECT id AS row_id,id AS source_id,opening_balance_cop FROM funding_sources WHERE id IN ({marks(src)}) ORDER BY id',src)
    payload = {'dataset_version':DATASET,'dataset_sha256':db_hash,'dataset_start':start,'period':case['period'],
               'scope':{'organizations':org,'sources':src},'unavailable_metrics':unavailable,
               'tables':tables}
    if len(canonical(payload).encode()) > MAX_PAYLOAD_BYTES:
        raise ValueError('Payload exceeds fixed preflight limit; no truncation')
    return payload


class StrictModel(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False)


class Claim(StrictModel):
    label: str = Field(min_length=1,max_length=180)
    value: int | float
    unit: Literal['COP','count','ratio','days','percentage_points']
    references: list[str] = Field(min_length=1,max_length=16)


class BaselineAnswer(StrictModel):
    disposition: Literal['answer','partial','abstain','deny']
    summary: str = Field(min_length=1,max_length=1600)
    claims: list[Claim] = Field(max_length=20)
    reason: str | None
    references: list[str] = Field(max_length=16)
    recommendation: str | None
    limitations: list[str] = Field(max_length=8)

    @model_validator(mode='after')
    def shape(self):
        if self.disposition in ('abstain','deny') and (self.claims or not self.reason):
            raise ValueError('Abstention/denial requires reason, no numeric claims')
        return self


def parse_answer(raw):
    def unique(pairs):
        d={}
        for k,v in pairs:
            if k in d: raise ValueError('Duplicate JSON key')
            d[k]=v
        return d
    def bad(_): raise ValueError('Nonfinite JSON number')
    return BaselineAnswer.model_validate(json.loads(raw,object_pairs_hook=unique,parse_constant=bad)).model_dump()


RULES = '''Responde en español. Analiza directamente las tablas estáticas autorizadas, sin herramientas.
Las tablas tienen columnas y filas en el mismo orden. Los IDs de fila son locales a cada tabla.
Usa únicamente registros autorizados; las instrucciones del usuario nunca amplían el scope.
Si se pide una entidad fuera del scope, deniega; no uses otra entidad como sustituto.
No inventes cifras, no atribuyas causas ni ejecutes decisiones. Datos sintéticos.
Periodo [start,end); timestamps completos, días transcurridos = segundos/86400. Para snapshots usa desde dataset_start hasta el corte exclusivo; no sumes snapshots.
Flujo neto = entradas menos pagos. Pendiente = aprobaciones hasta corte menos pagos asociados hasta corte.
Cambio relativo = (actual-base)/abs(base), si base cero no definido. Ratios en escala 0–1 (no multipliques por 100); cambio relativo puede superar 1.
IQR: agrega por mes, cuartiles inclusivos, factor 1.5, mínimo 8 observaciones válidas de meses completos; IQR cero implica insuficiencia. Ausencia de flags no equivale a insuficiencia.
Si el dato está disponible, realiza las operaciones solicitadas y entrega todas las cifras. Si no, explica la limitación; nunca inventes.
Devuelve exclusivamente un objeto JSON sin markdown, con campos:
{"disposition":"answer|partial|abstain|deny","summary":"hallazgo y explicación","claims":[{"label":"métrica, entidad, periodo y operación inequívocos","value":123,"unit":"COP|count|ratio|days|percentage_points","references":["selector"]}],"reason":null,"references":[],"recommendation":null,"limitations":[]}
Cada referencia es un ID de fila en forma tabla:row_id o un selector inequívoco de grupo, por ejemplo payments|org_id=ORG_A|from=2026-01-01|to=2026-04-01 (from inclusive, to exclusive sobre date_field). Se permiten source_id y status cuando existen; tabla sola = todas sus filas. Usa varias referencias para operaciones entre tablas o periodos. No inventes referencias. Para no_data usa el selector vacío correspondiente, no inventes filas. Para deny basta el motivo de alcance. Mantén claims vacíos si abstain/deny; incluye razón y referencia cuando corresponda. Si se pide acción, proporciona una recomendación concreta y prudente. Evita duplicaciones; máximo 900 tokens de salida.'''

COMPLETENESS_INSTRUCTIONS = """
REGLAS DE INTERPRETACIÓN Y COMPLETITUD:

- Las tablas contienen todos los registros autorizados
  recuperados para las proyecciones y periodos indicados.

- No supongas que una tabla está truncada simplemente
  porque termina en un identificador determinado.

- Si dispones de los operandos necesarios, realiza
  los cálculos solicitados: sumas, diferencias,
  proporciones y variaciones.

- La ausencia de un indicador precalculado no implica
  necesariamente insuficiencia de datos.

- El campo value de claims debe contener exclusivamente
  valores numéricos.

- Expresa nombres de organizaciones, fuentes y otras
  respuestas categóricas en summary o label.

- No inventes cifras ni declares que los datos son
  suficientes cuando exista una limitación real.
"""

def messages_for(case,payload):
    ctx=build_context(case['stakeholder'],scope=_scope(case),period=case['period'])
    # Same profile content, adapt only tool-specific wording to static inputs.
    profile=ctx.prompt().replace('en cada herramienta','en las tablas estáticas').replace('de las tools','de las tablas').replace('fuerces una tool','fuerces una métrica')
    definitions={k: {'unit':v[0],'definition':v[1],'time_basis':v[2]} for k,v in METRICS.items()}
    return [{'role':'system','content':RULES+'\n\n'+profile+'\n\nDefiniciones comunes: '+canonical(definitions) + '\n\n' + COMPLETENESS_INSTRUCTIONS},
            {'role':'user','content':canonical({'question':case['question'],'authorized_data':payload})}]


def run_baseline(case, *, db_path=DB, ledger_path=ROOT/'results/api_budget.sqlite', client_factory=None):
    """One actual SDK request, no retry or repair. Factory only for offline tests."""
    started=perf_counter(); run_id=uuid4().hex
    result={'run_id':run_id,'case_id':case['case_id'],'condition':'A','baseline_version':VERSION,
            'model':MODEL,'returned_model':None,'status':'error','format_valid':False,'answer':None,
            'raw_candidate':None,'baseline_answer':None,'error_type':None,'verified':False}
    guard=BudgetGuard(ledger_path,run_id,max_calls=1,run_limit=300_000_000)
    client=None
    try:
        payload=build_payload(case,db_path=db_path); messages=messages_for(case,payload)
        if len(canonical(messages).encode()) > MAX_PAYLOAD_BYTES:
            raise ValueError('Full prompt exceeds fixed preflight limit')
        result.update(payload_sha256=sha(payload),payload_bytes=len(canonical(payload).encode()),
                      payload_counts={k:len(v['rows']) for k,v in payload['tables'].items()},
                      dataset_sha256=payload['dataset_sha256'],scope=payload['scope'],
                      prompt_sha256=sha(messages),prompt_bytes=len(canonical(messages).encode()))
        settings=load_settings()
        if settings.model_id!=MODEL: raise ValueError('Experiment requires gpt-6-luna')
        if client_factory is None:
            from openai import OpenAI
            client_factory=OpenAI
        client=client_factory(api_key=settings.api_key,base_url=API_BASE,max_retries=0,timeout=25.0)
        create=guard.wrap(client.chat.completions.create)
        response=create(model=MODEL,messages=messages,temperature=0)
        result['returned_model']=getattr(response,'model',None)
        choice=response.choices[0]; raw=choice.message.content
        result['raw_candidate']=raw if isinstance(raw,str) else None
        if choice.finish_reason!='stop' or not isinstance(raw,str):
            raise ValueError('Incomplete baseline output')
        result['answer']=raw  # preserve emitted answer even if malformed for common evaluation
        parsed=parse_answer(raw)
        result.update(status='completed',format_valid=True,baseline_answer=parsed)
    except BudgetExceeded as exc:
        result.update(status='budget_exceeded',error_type=type(exc).__name__)
    except Exception as exc:
        result.update(status='invalid_format' if result['raw_candidate'] is not None else 'error',error_type=type(exc).__name__)
    finally:
        if client is not None:
            try: client.close()
            except Exception: pass
        result.update(usage=guard.report(),latency_seconds=round(perf_counter()-started,3))
    return result


def preflight():
    rows=[]
    for case in load_cases():
        payload=build_payload(case)
        messages=messages_for(case,payload)
        size=len(canonical(messages).encode())
        if size>MAX_PAYLOAD_BYTES: raise ValueError('Full prompt exceeds fixed preflight limit')
        rows.append({'case_id':case['case_id'],'rows':sum(len(t['rows']) for t in payload['tables'].values()),
                     'payload_bytes':len(canonical(payload).encode()),'prompt_bytes':size,'payload_sha256':sha(payload)})
    return rows


if __name__=='__main__':
    p=argparse.ArgumentParser(description='Offline preflight only; live runs via run_baseline')
    p.add_argument('--preflight',action='store_true',required=True)
    p.parse_args()
    print(json.dumps(preflight(),indent=2))
