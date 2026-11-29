from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import closing, contextmanager
from dataclasses import asdict, is_dataclass
from datetime import datetime, timezone
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from time import perf_counter
from uuid import uuid4

from .evaluator import ROOT, protocol, read_json, normalize
from src.decision_agent.budget import reservation_for

MODEL = 'gpt-6-luna'
LIMIT = 4_000_000_000
VERSION = 'runner-v1'
EXPERIMENT = ROOT / 'results/experimental'
LEDGER = ROOT / 'results/api_budget.sqlite'
# Only these documented implementation changes can be accepted without a new protocol.
REVIEWABLE_CHANGES = {'evaluation/baseline.py', 'src/decision_agent/recovery.py', 'src/decision_agent/agent.py'}


def utc():
    return datetime.now(timezone.utc).isoformat()


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def encode(obj):
    if is_dataclass(obj) and not isinstance(obj, type):
        return asdict(obj)
    raise TypeError(f'Unsupported serialized type: {type(obj).__name__}')


def atomic_json(path, value):
    """Write once, fsync file, replace within the same directory (Windows compatible)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        raise FileExistsError(path)
    fd, name = tempfile.mkstemp(prefix='.pending-', suffix='.tmp', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as f:
            json.dump(value, f, ensure_ascii=False, indent=2, default=encode, allow_nan=False)
            f.flush(); os.fsync(f.fileno())
        if path.exists():
            raise FileExistsError(path)
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


@contextmanager
def lock(directory):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    marker = directory / '.runner.lock'
    try:
        marker.mkdir()
    except FileExistsError:
        raise RuntimeError('Runner lock exists; verify no process is active before manual removal.') from None
    try:
        atomic_json(marker/'owner.json', {'pid':os.getpid(), 'started_at':utc()})
        yield
    finally:
        (marker/'owner.json').unlink(missing_ok=True)
        marker.rmdir()


def ledger_snapshot(path, after=0):
    """Read without creating, resetting, or changing the actual ledger."""
    path = Path(path)
    if not path.is_file():
        raise ValueError('Existing shared budget ledger required; do not initialize a new one for this experiment.')
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro', uri=True)) as db:
        db.execute('PRAGMA query_only=ON')
        db.execute('BEGIN')
        rows = db.execute('SELECT id,run_id,amount,status,input_tokens,output_tokens,model FROM calls ORDER BY id').fetchall()
    if any(type(r[2]) is not int or r[2]<0 or r[3] not in ('settled','reserved') for r in rows):
        raise ValueError('Invalid budget ledger')
    total = sum(r[2] for r in rows)
    reserved = sum(r[2] for r in rows if r[3]=='reserved')
    delta = [r for r in rows if r[0]>after]
    return {'last_id':rows[-1][0] if rows else 0, 'total_nano':total, 'reserved_nano':reserved,
            'settled_nano':total-reserved,'remaining_nano':LIMIT-total,
            'reserved_calls':sum(r[3]=='reserved' for r in rows), 'delta':delta,
            'prefix_hash':hashlib.sha256(json.dumps([r for r in rows if r[0]<=after],separators=(',',':')).encode()).hexdigest(),
            'ledger_hash':hashlib.sha256(json.dumps(rows,separators=(',',':')).encode()).hexdigest()}


def ledger_summary(s):
    return {k.replace('_nano','_usd'):s[k]/1e9 for k in ('total_nano','reserved_nano','settled_nano','remaining_nano')} | {'reserved_calls':s['reserved_calls'],'last_id':s['last_id']}


def runtime_versions():
    packages = {}
    for name in ('openai','smolagents','pydantic','python-dotenv','numpy','pandas'):
        try: packages[name]=version(name)
        except PackageNotFoundError: packages[name]=None
    return {'python':platform.python_version(),'sqlite':sqlite3.sqlite_version,'platform':platform.platform(),'packages':packages}


def inventory(root=ROOT):
    root=Path(root); expected={}
    for name in ('freeze_manifest.json','evaluator_manifest.json'):
        expected.update(read_json(root/'evaluation'/name)['sha256'])
    files={}; changes=[]; line_endings=[]; missing=[]
    for name,old in expected.items():
        p=root/name
        if not p.is_file(): missing.append(name); continue
        raw=p.read_bytes(); actual=hashlib.sha256(raw).hexdigest(); files[name]=actual
        if actual!=old:
            if hashlib.sha256(raw.replace(b'\r\n',b'\n')).hexdigest()==old:
                line_endings.append(name)
            else: changes.append({'path':name,'expected':old,'actual':actual})
    for name in ('evaluation/freeze_manifest.json','evaluation/evaluator_manifest.json','evaluation/run_experiment.py','evaluation/EXECUTION.md','tests/test_run_experiment.py','data/synthetic/manifest.json'):
        p=root/name
        if p.is_file(): files[name]=sha(p)
        else: missing.append(name)
    db=root/'data/synthetic/funds.sqlite'
    actual=sha(db) if db.is_file() else None
    expected_db=read_json(root/'evaluation/references.json')['sqlite_sha256']
    if actual: files['data/synthetic/funds.sqlite']=actual
    return {'sha256':files,'changes':changes,'line_endings_only':line_endings,'missing':missing,
            'dataset_matches':actual==expected_db,'dataset_expected':expected_db,'dataset_actual':actual}


def check_inventory(inv, accepted=()):
    changes={x['path'] for x in inv['changes']}
    if inv['missing'] or not inv['dataset_matches']:
        raise ValueError('Missing files or dataset hash mismatch; investigate before freezing.')
    if not changes<=REVIEWABLE_CHANGES:
        raise ValueError('Unapproved protocol/evaluator/code differences: '+', '.join(sorted(changes-REVIEWABLE_CHANGES)))
    if changes!=set(accepted):
        raise ValueError('Explicitly accept exactly these reviewed changes: '+', '.join(sorted(changes)))


def preflight(root=ROOT, ledger=LEDGER):
    from .baseline import preflight as payload_preflight
    cases,_,plan=protocol(root)
    inv=inventory(root)
    state=ledger_snapshot(ledger)
    payloads=payload_preflight() if Path(root).resolve()==ROOT.resolve() and inv['dataset_matches'] else []
    return {'model_required':MODEL,'planned_runs':len(plan),'cases':len(cases),'inventory':inv,
            'ledger':ledger_summary(state),'reservation_per_call_usd':reservation_for(MODEL)/1e9,
            'can_reserve_one_call':state['remaining_nano']>=reservation_for(MODEL),
            'payloads_checked':len(payloads),'max_prompt_bytes':max((p['prompt_bytes'] for p in payloads),default=None),
            'runtime':runtime_versions()}


def freeze(directory, *, accepted=(), reason='', acknowledge_reserves=False, root=ROOT, ledger=LEDGER):
    directory=Path(directory); root=Path(root)
    path=directory/'local_freeze.json'
    if path.exists() or any((directory/'intents').glob('*.json')) or any((directory/'runs').glob('*.json')):
        raise ValueError('Experiment already frozen or started; do not overwrite.')
    inv=inventory(root); check_inventory(inv, accepted)
    if accepted and not reason.strip(): raise ValueError('Provide a reason for approved changes.')
    p=preflight(root,ledger)
    if p['ledger']['reserved_calls'] and not acknowledge_reserves:
        raise ValueError('Uncertain reservations exist; inspect ledger and use --ack-reserves to keep them counted.')
    if not p['can_reserve_one_call'] or p['payloads_checked']!=20:
        raise ValueError('Preflight failed: budget or data coverage.')
    from src.decision_agent.config import load_settings
    if load_settings().model_id!=MODEL: raise ValueError('Set MODEL_ID=gpt-6-luna')
    if any(v is None for v in p['runtime']['packages'].values()):
        raise ValueError('Install required dependencies in the project virtual environment.')
    # Run the existing offline regression suite before freezing the effective code.
    proc=subprocess.run([sys.executable,'-m','unittest','discover','-s','tests','-v'],cwd=root,check=False)
    if proc.returncode: raise ValueError('Regression tests failed; do not start experiment.')
    if inventory(root)['sha256']!=inv['sha256']: raise ValueError('Files changed during preflight.')
    start=ledger_snapshot(ledger)
    try:
        commit=subprocess.check_output(['git','rev-parse','HEAD'],cwd=root,text=True,stderr=subprocess.DEVNULL).strip()
        dirty=bool(subprocess.check_output(['git','status','--porcelain'],cwd=root,text=True,stderr=subprocess.DEVNULL).strip())
    except (OSError,subprocess.CalledProcessError): commit=None; dirty=None
    manifest={'version':VERSION,'protocol':'exp-v1','frozen_at':utc(),'model':MODEL,'sha256':inv['sha256'],
              'reviewed_changes':inv['changes'],'line_endings_only':inv['line_endings_only'],'change_reason':reason,'reserves_acknowledged':acknowledge_reserves,
              'runtime':p['runtime'],'git_commit':commit,'git_dirty':dirty,'ledger_start':{k:start[k] for k in ('last_id','ledger_hash','total_nano','reserved_nano')},'tests_exit_code':proc.returncode}
    atomic_json(path,manifest)
    return manifest


def validate_freeze(directory, root=ROOT):
    path=Path(directory)/'local_freeze.json'; manifest=read_json(path)
    if manifest.get('version')!=VERSION or manifest.get('model')!=MODEL or manifest.get('protocol')!='exp-v1': raise ValueError('Invalid frozen experiment')
    if inventory(root)['sha256']!=manifest['sha256']: raise ValueError('Frozen file changed; stop, do not modify hashes.')
    if runtime_versions()!=manifest['runtime']: raise ValueError('Runtime changed since freeze.')
    return manifest,sha(path)


def plan_state(directory, plan, freeze_hash):
    directory=Path(directory); states=[]; gap=False
    expected={f'{cid}_{cond}.json' for cid,cond in plan}
    for folder in ('runs','intents'):
        extra={p.name for p in (directory/folder).glob('*.json')}-expected
        if extra: raise ValueError('Unexpected experiment files: '+str(sorted(extra)))
    for cid,cond in plan:
        name=f'{cid}_{cond}.json'; rp=directory/'runs'/name; ip=directory/'intents'/name
        if rp.exists() and not ip.exists(): raise ValueError('Run without intent: '+name)
        if rp.exists() or ip.exists():
            if gap: raise ValueError('Non-prefix execution sequence: '+name)
            intent=read_json(ip)
            if (intent['case_id'],intent['condition'],intent['freeze_sha256'])!=(cid,cond,freeze_hash): raise ValueError('Intent mismatch: '+name)
            if rp.exists():
                run=read_json(rp)
                if (run['case_id'],run['condition'],run['freeze_sha256'],run['attempt_id'])!=(cid,cond,freeze_hash,intent['attempt_id']): raise ValueError('Run mismatch: '+name)
                states.append(('done',cid,cond,run))
            else:
                states.append(('uncertain',cid,cond,intent)); gap=True
        else:
            states.append(('pending',cid,cond,None)); gap=True
    return states


def usage_delta(state):
    rows=state['delta']
    return {'model_calls':len(rows),'input_tokens':sum(r[4] or 0 for r in rows),'output_tokens':sum(r[5] or 0 for r in rows),
            'estimated_cost_usd':sum(r[2] for r in rows if r[3]=='settled')/1e9,
            'uncertain_reserve_usd':sum(r[2] for r in rows if r[3]=='reserved')/1e9,
            'ledger_total_usd':state['total_nano']/1e9,'stop_reason':None}


def technical_failure(case, condition, intent, state, error_type, elapsed):
    usage=usage_delta(state); usage['stop_reason']='runner_exception_or_interruption'
    ids={r[1] for r in state['delta']}
    return {'model':MODEL,'case_id':case['case_id'],'condition':condition,'run_id':next(iter(ids)) if len(ids)==1 else intent['attempt_id'],
            'stakeholder':case['stakeholder'],'period_hint':case['period'],'status':'error','format_valid':False,'verified':False,
            'answer':'Ocurrió un error técnico; no se entrega una conclusión.','error_type':error_type,
            'usage':usage,'latency_seconds':elapsed,'audit_available':False}


def dispatch(case, condition, ledger):
    if condition=='A':
        from .baseline import run_baseline
        return run_baseline(case,ledger_path=ledger)
    from src.decision_agent.agent import run_agent
    from src.decision_agent.metrics import AccessScope
    scope=AccessScope(**{k:None if v is None else tuple(v) for k,v in case['scope'].items()})
    return run_agent(case['question'],stakeholder=case['stakeholder'],period=case['period'],scope=scope,ledger_path=ledger)


def envelope(case, condition, intent, result, state):
    return {'case_id':case['case_id'],'condition':condition,'attempt_id':intent['attempt_id'],'freeze_sha256':intent['freeze_sha256'],
            'started_at':intent['started_at'],'finished_at':utc(),'ledger_end':{k:state[k] for k in ('last_id','ledger_hash','total_nano','reserved_nano')},'result':result}


def execute_one(case, condition, directory, freeze_hash, ledger, *, call=dispatch):
    directory=Path(directory); name=f"{case['case_id']}_{condition}.json"; rp=directory/'runs'/name; ip=directory/'intents'/name
    if rp.exists() or ip.exists(): raise ValueError('Attempt already exists; never repeat: '+name)
    before=ledger_snapshot(ledger)
    if before['remaining_nano']<reservation_for(MODEL): raise ValueError('Insufficient remaining reservation headroom.')
    intent={'case_id':case['case_id'],'condition':condition,'attempt_id':uuid4().hex,'freeze_sha256':freeze_hash,'started_at':utc(),
            'ledger_before':{k:before[k] for k in ('last_id','ledger_hash','total_nano','reserved_nano')}}
    atomic_json(ip,intent); start=perf_counter()
    error=None
    try:
        result=call(case,condition,ledger)
        # Convert trusted dataclasses before the evaluator hashes the result.
        result=json.loads(json.dumps(result,default=encode,allow_nan=False))
        normalize(case,condition,result)
    except Exception as exc:
        error=type(exc).__name__
    state=ledger_snapshot(ledger,after=before['last_id'])
    if state['prefix_hash']!=before['ledger_hash']:
        raise ValueError('Ledger history changed during attempt; investigate before sealing.')
    if error is None:
        expected=usage_delta(state); u=result.get('usage') or {}
        if any(u.get(k)!=expected[k] for k in ('model_calls','input_tokens','output_tokens','estimated_cost_usd','uncertain_reserve_usd','ledger_total_usd')) or any(r[1]!=result.get('run_id') for r in state['delta']):
            # Do not publish an unverifiable mixed-ledger result. Keep intent, stop.
            raise ValueError('Result usage does not match ledger; investigate before sealing.')
    else:
        if len({r[1] for r in state['delta']})>1:
            raise ValueError('Multiple ledger runs during failed attempt; investigate before sealing.')
        result=technical_failure(case,condition,intent,state,error,round(perf_counter()-start,3))
    if any(r[3]=='settled' and r[6]!=MODEL for r in state['delta']):
        result=technical_failure(case,condition,intent,state,'ReturnedModelMismatch',round(perf_counter()-start,3))
    e=envelope(case,condition,intent,result,state); atomic_json(rp,e)
    return e


def verify_cursor(state, expected):
    if (state['last_id'],state['ledger_hash'])!=(expected['last_id'],expected['ledger_hash']):
        raise ValueError('Shared ledger changed outside the recorded experiment. Stop and investigate.')


def run_batch(directory, ledger=LEDGER, *, limit=40):
    from src.decision_agent.config import load_settings
    if load_settings().model_id!=MODEL: raise ValueError('Wrong model; expected gpt-6-luna.')
    manifest,fh=validate_freeze(directory); cases,_,plan=protocol()
    states=plan_state(directory,plan,fh)
    if any(s[0]=='uncertain' for s in states): raise ValueError('Uncertain attempt exists; seal after investigation, never retry.')
    done=[s for s in states if s[0]=='done']; cursor=done[-1][3]['ledger_end'] if done else manifest['ledger_start']
    verify_cursor(ledger_snapshot(ledger),cursor)
    attempted=0
    for state,cid,condition,_ in states:
        if state!='pending': continue
        if attempted>=limit: break
        validate_freeze(directory)
        current=ledger_snapshot(ledger); verify_cursor(current,cursor)
        if current['remaining_nano']<reservation_for(MODEL):
            print('STOP: reservation headroom insufficient; remaining cases not executed.',flush=True); break
        print(f'[{len(done)+attempted+1}/40] {cid} {condition}',flush=True)
        e=execute_one(cases[cid],condition,directory,fh,ledger); attempted+=1; cursor=e['ledger_end']
        result=e['result']; usage=result['usage']
        print(f"  {result['status']} | calls={usage['model_calls']} | estimated USD={usage['estimated_cost_usd']:.9f}",flush=True)
        if result['status'] in ('error','budget_exceeded') or usage.get('stop_reason') or usage.get('uncertain_reserve_usd',0)>0:
            print('STOP: recorded technical or budget limit; review before explicit resume.',flush=True); break
    return {'observed':len(done)+attempted,'new_runs':attempted,'planned':40}


def seal_interrupted(directory, ledger=LEDGER, *, reason):
    if not reason.strip(): raise ValueError('Document reason for sealing the interrupted attempt.')
    _,fh=validate_freeze(directory); cases,_,plan=protocol(); states=plan_state(directory,plan,fh)
    pending=[s for s in states if s[0]=='uncertain']
    if len(pending)!=1: raise ValueError('Expected exactly one interrupted intent.')
    _,cid,cond,intent=pending[0]; before=intent['ledger_before']; state=ledger_snapshot(ledger,after=before['last_id'])
    if state['prefix_hash']!=before['ledger_hash'] or len({r[1] for r in state['delta']})>1:
        raise ValueError('Ledger cannot be attributed to a single attempt; investigate manually.')
    result=technical_failure(cases[cid],cond,intent,state,'InterruptedAttempt',None)
    e=envelope(cases[cid],cond,intent,result,state); e['interruption_reason']=reason
    atomic_json(Path(directory)/'runs'/f'{cid}_{cond}.json',e)
    return {'sealed':f'{cid}_{cond}','status':'error','replayed':False}


def main():
    p=argparse.ArgumentParser(description=__doc__); sub=p.add_subparsers(dest='command',required=True)
    sub.add_parser('preflight'); sub.add_parser('status')
    f=sub.add_parser('freeze'); f.add_argument('--accept-change',action='append',default=[]); f.add_argument('--reason',default=''); f.add_argument('--ack-reserves',action='store_true')
    r=sub.add_parser('run'); r.add_argument('--live',action='store_true',required=True); r.add_argument('--limit',type=int,default=40)
    s=sub.add_parser('seal-interrupted'); s.add_argument('--confirm-stopped',action='store_true',required=True); s.add_argument('--reason',required=True)
    args=p.parse_args()
    try:
        if args.command=='preflight': out=preflight()
        elif args.command=='status':
            _,fh=validate_freeze(EXPERIMENT); _,_,plan=protocol(); states=plan_state(EXPERIMENT,plan,fh)
            out={'counts':{k:sum(s[0]==k for s in states) for k in ('done','pending','uncertain')},'next':next((s[:3] for s in states if s[0]!='done'),None),'ledger':ledger_summary(ledger_snapshot(LEDGER))}
        else:
            with lock(EXPERIMENT):
                if args.command=='freeze': out=freeze(EXPERIMENT,accepted=args.accept_change,reason=args.reason,acknowledge_reserves=args.ack_reserves)
                elif args.command=='run':
                    if not 1<=args.limit<=40: raise ValueError('limit must be 1–40')
                    out=run_batch(EXPERIMENT,limit=args.limit)
                else: out=seal_interrupted(EXPERIMENT,reason=args.reason)
        print(json.dumps(out,ensure_ascii=False,indent=2)); return 0
    except (ValueError,RuntimeError,OSError,sqlite3.Error,KeyError) as exc:
        # No SDK messages, API credentials, or untrusted prompt contents are printed.
        print(f'STOP: {type(exc).__name__}: {exc}',file=sys.stderr); return 1


if __name__=='__main__': raise SystemExit(main())
