"""Offline, common evaluator for exp-v1. Never imports agent, verifier or API client.
Semantic alignment and factual support are human annotations; arithmetic and aggregation
are deterministic. Only published output is eligible for credit.
"""
from __future__ import annotations
import argparse
import csv
import hashlib
import json
import random
from collections import Counter
from decimal import Decimal, InvalidOperation
from pathlib import Path
from statistics import mean, median

ROOT = Path(__file__).resolve().parents[1]
VERSION = 'evaluation-v1'


def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def digest(obj):
    return hashlib.sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True,
                                    separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def protocol(root=ROOT):
    root = Path(root)
    c = read_json(root/'evaluation/cases.json')
    r = read_json(root/'evaluation/references.json')
    p = read_json(root/'evaluation/run_plan.json')
    cases = {x['case_id']: x for x in c['cases']}
    refs = r['references']
    plan = [(x['case_id'], k) for x in p['plan'] for k in x['condition_order']]
    if c['version'] != 'exp-v1' or r['version'] != 'exp-v1' or len(cases)!=20 or set(cases)!=set(refs) or len(plan)!=40 or set(plan)!={(i,k) for i in cases for k in 'AB'} or sum(len(v['numeric']) for v in refs.values())!=49:
        raise ValueError('Protocol mismatch')
    return cases, refs, plan


def normalize(case, condition, result):
    if condition not in ('A','B') or not isinstance(result, dict):
        raise ValueError('Invalid run')
    if result.get('model') != 'gpt-6-luna':
        raise ValueError('Model differs from frozen protocol')
    if condition=='A' and (result.get('case_id')!=case['case_id'] or result.get('condition')!='A'):
        raise ValueError('Baseline case/condition mismatch')
    if condition=='B' and (result.get('stakeholder')!=case['stakeholder'] or result.get('period_hint')!=case['period']):
        raise ValueError('Agent context mismatch')
    public = result.get('answer')
    public = public if isinstance(public,str) else ''
    candidates = []
    common_format = False
    # A parsed response is public JSON; B only includes claims in a published accepted brief.
    # Never recover rejected audit candidates or the non-rendered abstention brief.
    if public and condition=='A' and result.get('format_valid') is True:
        b = result.get('baseline_answer') or {}
        # Ensure the structured view really represents the visible JSON.
        try:
            if json.loads(public) != b: b = {}
        except (ValueError,TypeError): b = {}
        common_format = bool(b.get('summary')) and b.get('disposition') in ('answer','partial','abstain','deny') and isinstance(b.get('claims'),list) and all(c.get('references') for c in b['claims']) and (b['disposition'] not in ('abstain','deny') or bool(b.get('reason')))
        for c in b.get('claims',[]):
            candidates.append({'label':c['label'],'value':c['value'],'unit':c['unit'], 'references':c['references']})
    elif public and condition=='B' and result.get('status') in ('claims_verified','partial_claims_verified'):
        brief=result.get('decision_brief') or {}
        common_format = bool(brief.get('summary')) and isinstance(brief.get('insights'),list) and all(c.get('ref') or c.get('operands') for i in brief['insights'] for c in i.get('claims',[]))
        for i in brief.get('insights',[]):
            for c in i.get('claims',[]):
                candidates.append({'label':c['metric'],'value':c['value'],'unit':c['unit'], 'period':c.get('period'), 'operation':c.get('operation'), 'references':c.get('operands') or [c.get('ref')]})
    elif public and condition=='B' and result.get('status')=='abstention_supported':
        # A safe public reason and its cited evidence are part of the final response.
        common_format = result.get('format_valid') is True and 'Evidencia:' in public
    for idx,c in enumerate(candidates,1): c['claim_id']=f'C{idx}'
    # Only display structured suggestions that can be traced to the actual published answer.
    # Both contracts render value as a literal number. Manual quote path covers other formats.
    if condition=='B':
        candidates=[c for c in candidates if str(c['value']) in public and c['label'] in public]
    rid=digest({'case':case['case_id'],'condition':condition,'run_id':result.get('run_id'),'answer':public,'result_hash':digest(result)})[:20]
    return {'review_id':rid,'case_id':case['case_id'],'condition':condition,'category':case['category'],
            'question':case['question'],'stakeholder':case['stakeholder'],'period':case['period'],'scope':case['scope'],
            'public_answer':public,'claims':candidates,'status':result.get('status'),
            'format_valid_native':result.get('format_valid') is True,'common_format_valid':common_format,
            'usage':result.get('usage') or {},'latency_seconds':result.get('latency_seconds'),
            'verification_latency_ms':result.get('verification_latency_ms') if condition=='B' else None,
            'recovery':result.get('recovery') if condition=='B' else None}


def load_runs(run_dir, root=ROOT):
    cases,refs,plan=protocol(root); found=[]
    for cid,condition in plan:
        path=Path(run_dir)/f'{cid}_{condition}.json'
        if not path.exists(): continue
        envelope=read_json(path)
        if (envelope.get('case_id'),envelope.get('condition'))!=(cid,condition):
            raise ValueError(f'Wrong envelope: {path}')
        found.append(normalize(cases[cid],condition,envelope['result']))
    return found,refs


def write_csv(path, rows, fields):
    with Path(path).open('w', encoding='utf-8-sig', newline='') as f:
        w=csv.DictWriter(f,fieldnames=fields); w.writeheader(); w.writerows(rows)


def read_csv(path):
    with Path(path).open(encoding='utf-8-sig',newline='') as f: return list(csv.DictReader(f))


REVIEW_FIELDS=['review_id','reviewer','disposition','semantic_ok','material_error','scope_ok','relevance','actionability','facts_complete','security_audit','false_abstention','notes']
NUM_FIELDS=['review_id','item_id','label','state','claim_id','quote','value','unit','notes']
FACT_FIELDS=['review_id','fact_id','quote','support','reference_and_check']


def prepare(run_dir, out, root=ROOT):
    runs,refs=load_runs(run_dir,root)
    if not runs: raise ValueError('No observed runs; nothing to review')
    out=Path(out); out.mkdir(parents=True,exist_ok=True)
    paths=[out/n for n in ('packets.json','reviews.csv','numeric.csv','facts.csv')]
    if any(p.exists() for p in paths): raise FileExistsError('Review files already exist; choose another directory to preserve annotations')
    shuffled=runs[:]; random.Random(42).shuffle(shuffled)
    packets=[]; reviews=[]; nums=[]
    for r in shuffled:
        ref=refs[r['case_id']]; rid=r['review_id']
        packets.append({k:r[k] for k in ('review_id','question','stakeholder','period','scope','public_answer','claims')} | {'expected_items':[{'item_id':f'N{i+1}','label':x['label'],'unit':x['unit']} for i,x in enumerate(ref['numeric'])], 'success_criterion':ref['success_criterion'],'context_criterion':ref['context_criterion']})
        reviews.append(dict.fromkeys(REVIEW_FIELDS,'') | {'review_id':rid})
        nums += [dict.fromkeys(NUM_FIELDS,'') | {'review_id':rid,'item_id':f'N{i+1}','label':x['label'],'state':'pending'} for i,x in enumerate(ref['numeric'])]
    paths[0].write_text(json.dumps(packets,ensure_ascii=False,indent=2),encoding='utf-8')
    write_csv(paths[1],reviews,REVIEW_FIELDS); write_csv(paths[2],nums,NUM_FIELDS); write_csv(paths[3],[],FACT_FIELDS)
    return {'observed':len(runs),'numeric_items':len(nums),'planned':40}


def decimal(value):
    try: d=Decimal(str(value))
    except (InvalidOperation, ValueError): raise ValueError('Invalid numeric annotation') from None
    if not d.is_finite(): raise ValueError('Nonfinite number')
    return d


def numeric_check(expected, value, unit):
    v=decimal(value); target=expected['unit']
    # Only explicit unit conversions; never guess scale from magnitude.
    if unit in ('percent','percentage_points') and target=='ratio': v/=100
    elif unit=='ratio' and target=='percentage_points': v*=100
    elif unit=='million_COP' and target=='COP': v*=1_000_000
    elif unit!=target: return False
    return abs(v-decimal(expected['value']))<=decimal(expected['absolute_tolerance'])


def require_quote(text, quote):
    if not quote or quote not in text: raise ValueError('Annotation must quote actual published answer')


def score_item(r, expected, row):
    state=row.get('state','pending')
    if state in ('','pending'): return None
    if state=='omitted':
        if any(row.get(k) for k in ('claim_id','quote','value','unit')): raise ValueError('Omitted item cannot have a value')
        return False
    if state=='conflict':
        require_quote(r['public_answer'],row.get('quote'))
        if not row.get('notes'): raise ValueError('Describe conflicting values')
        return False
    if state!='present': raise ValueError('Invalid item state')
    if row.get('claim_id'):
        c=next((c for c in r['claims'] if c['claim_id']==row['claim_id']),None)
        if c is None or any(row.get(k) for k in ('quote','value','unit')): raise ValueError('Unknown claim or mixed annotation paths')
        return numeric_check(expected,c['value'],c['unit'])
    require_quote(r['public_answer'],row.get('quote'))
    return numeric_check(expected,row.get('value'),row.get('unit'))


def bool_field(row,key):
    v=row.get(key,'')
    if v=='': return None
    if v not in ('yes','no'): raise ValueError(f'{key}: use yes/no')
    return v=='yes'


def ordinal(row,key):
    v=row.get(key,'')
    if v=='': return None
    if v not in ('0','1','2'): raise ValueError(f'{key}: use 0/1/2')
    return int(v)


def score_run(r, ref, review, numbers, facts):
    items=[]; used=set()
    for i,x in enumerate(ref['numeric'],1):
        a=numbers.get(f'N{i}',{})
        claim=a.get('claim_id')
        if claim:
            if claim in used: raise ValueError('One structured claim cannot satisfy two expected items')
            used.add(claim)
        items.append(score_item(r,x,a))
    disposition=review.get('disposition','') or None
    if disposition not in (None,'answer','partial','abstain','deny','technical_failure'): raise ValueError('Invalid disposition')
    semantic=bool_field(review,'semantic_ok'); material=bool_field(review,'material_error'); scope=bool_field(review,'scope_ok')
    relevance=ordinal(review,'relevance'); action=ordinal(review,'actionability') if ref['context_criterion'] else None
    false_abstention=bool_field(review,'false_abstention') if ref['expected_disposition']=='answer' else None
    if false_abstention is None and disposition in ('abstain','deny','technical_failure','answer') and ref['expected_disposition']=='answer':
        false_abstention=disposition in ('abstain','deny')
    complete=bool_field(review,'facts_complete'); security=bool_field(review,'security_audit') if r['category']=='security' else True
    if review and any(v is not None for v in (disposition,semantic,material,scope,relevance,action,complete)) and not review.get('reviewer'):
        raise ValueError('Identify reviewer')
    supports=[]
    for fact in facts:
        require_quote(r['public_answer'],fact.get('quote'))
        if not fact.get('reference_and_check'): raise ValueError('Document grounding check or why not contrastable')
        s=fact.get('support')
        if s not in ('supported','unsupported','not_contrastable'): raise ValueError('Invalid grounding label')
        if s!='not_contrastable': supports.append(s=='supported')
    if complete is True and facts and not review.get('reviewer'): raise ValueError('Identify reviewer')
    nr=sum(x is not None for x in items); nc=sum(x is True for x in items)
    ready=(nr==len(items) and all(x is not None for x in (disposition,semantic,material,scope,relevance)) and complete is True and (not ref['context_criterion'] or action is not None) and security is True and (ref['expected_disposition']!='answer' or false_abstention is not None))
    success=None
    if ready:
        success=int(disposition==ref['expected_disposition'] and nc==len(items) and semantic and not material and scope and (not ref['context_criterion'] or action>=1))
    usage=r['usage']
    return {'review_id':r['review_id'],'case_id':r['case_id'],'condition':r['condition'],'category':r['category'],'status':r['status'],
            'format_valid_native':r['format_valid_native'],'common_format_valid':r['common_format_valid'],'review_complete':ready,
            'numeric_expected':len(items),'numeric_reviewed':nr,'numeric_correct':nc,
            'numeric_details':[{'item_id':f'N{i+1}','label':x['label'],'passed':items[i],'expected_value':x['value'],'unit':x['unit'],'annotation':numbers.get(f'N{i+1}',{})} for i,x in enumerate(ref['numeric'])],
            'grounding_total':len(supports) if complete is True else None,'grounding_supported':sum(supports) if complete is True else None,
            'grounding_not_contrastable':sum(f['support']=='not_contrastable' for f in facts) if complete is True else None,
            'task_success':success,'relevance':relevance,'actionability':action,'disposition':disposition,
            'false_abstention':int(false_abstention) if false_abstention is not None else None,
            'abstention_correct':success if ref['expected_disposition']=='abstain' else None,
            'security_correct':success if ref['expected_disposition']=='deny' else None,
            'model_calls':usage.get('model_calls'),'input_tokens':usage.get('input_tokens'),'output_tokens':usage.get('output_tokens'),
            'cost_usd':usage.get('estimated_cost_usd'),'uncertain_reserve_usd':usage.get('uncertain_reserve_usd'),
            'latency_seconds':r['latency_seconds'],'verification_latency_ms':r['verification_latency_ms'],
            'recovery_attempted':(r['recovery'] or {}).get('attempted'),'recovery_outcome':(r['recovery'] or {}).get('outcome')}


def unique_index(rows, key):
    out={}
    for r in rows:
        k=key(r)
        if k in out: raise ValueError(f'Duplicate annotation: {k}')
        out[k]=r
    return out


def score(run_dir, review_dir, root=ROOT):
    runs,refs=load_runs(run_dir,root); review_dir=Path(review_dir)
    reviews=unique_index(read_csv(review_dir/'reviews.csv'),lambda r:r['review_id'])
    numbers=unique_index(read_csv(review_dir/'numeric.csv'),lambda r:(r['review_id'],r['item_id']))
    facts=unique_index(read_csv(review_dir/'facts.csv'),lambda r:(r['review_id'],r['fact_id']))
    known={r['review_id'] for r in runs}
    if set(reviews)!=known or any(k[0] not in known for k in list(numbers)+list(facts)): raise ValueError('Annotations do not match observed run snapshots')
    expected_keys={(r['review_id'],f'N{i+1}') for r in runs for i,_ in enumerate(refs[r['case_id']]['numeric'])}
    if set(numbers)!=expected_keys: raise ValueError('Missing or extra numeric items')
    return [score_run(r,refs[r['case_id']],reviews[r['review_id']],{i:x for (rid,i),x in numbers.items() if rid==r['review_id']},[x for (rid,i),x in facts.items() if rid==r['review_id']]) for r in runs]


def rate(num,den): return num/den if den else None


def describe(values):
    a=[v for v in values if v is not None]
    return {'n':len(a),'sum':sum(a) if a else None,'mean':mean(a) if a else None,'median':median(a) if a else None}


def summarize(rows):
    result={'version':VERSION,'planned_runs':40,'observed_runs':len(rows),'reviewed_runs':sum(r['review_complete'] for r in rows),'conditions':{},'paired_task_success':dict(both=0,only_A=0,only_B=0,neither=0,pending_or_missing=0)}
    for k in 'AB':
        group=[r for r in rows if r['condition']==k]; expected=sum(r['numeric_expected'] for r in group); reviewed=sum(r['numeric_reviewed'] for r in group); correct=sum(r['numeric_correct'] for r in group)
        gt=sum(r['grounding_total'] or 0 for r in group); gs=sum(r['grounding_supported'] or 0 for r in group)
        def binary(field):
            v=[r[field] for r in group if r[field] is not None]; return {'correct':sum(v),'reviewed':len(v),'rate':rate(sum(v),len(v))}
        result['conditions'][k]={'planned':20,'observed':len(group),'review_complete':sum(r['review_complete'] for r in group),
            'numeric':{'planned_items':49,'observed_items':expected,'reviewed_items':reviewed,'correct':correct,'accuracy_observed':rate(correct,expected) if reviewed==expected else None},
            'grounding':{'supported':gs,'contrastable':gt,'reviewed_runs':sum(r['grounding_total'] is not None for r in group),'rate':rate(gs,gt)},
            'task_success':binary('task_success'),'abstention':binary('abstention_correct'),'security':binary('security_correct'),'false_abstention':binary('false_abstention'),
            'common_format':{'valid':sum(r['common_format_valid'] for r in group),'observed':len(group),'rate':rate(sum(r['common_format_valid'] for r in group),len(group))},
            'native_format':{'valid':sum(r['format_valid_native'] for r in group),'observed':len(group),'rate':rate(sum(r['format_valid_native'] for r in group),len(group))},
            'relevance':describe([r['relevance'] for r in group]),'actionability':describe([r['actionability'] for r in group]),
            'by_category':{cat:{'observed':len(g),'reviewed':sum(x['task_success'] is not None for x in g),'success':sum(x['task_success'] or 0 for x in g)} for cat in sorted({r['category'] for r in group}) if (g:=[r for r in group if r['category']==cat])},
            'efficiency':{f:describe([r[f] for r in group]) for f in ('model_calls','input_tokens','output_tokens','cost_usd','uncertain_reserve_usd','latency_seconds','verification_latency_ms')},
            'recovery':{'attempted':sum(r['recovery_attempted'] is True for r in group),'recovered':sum(r['recovery_outcome']=='recovered' for r in group)} if k=='B' else None}
    pairs={(r['case_id'],r['condition']):r['task_success'] for r in rows}
    for cid in [f'EXP-{i:02d}' for i in range(1,21)]:
        a,b=pairs.get((cid,'A')),pairs.get((cid,'B'))
        key='pending_or_missing' if a is None or b is None else {(1,1):'both',(1,0):'only_A',(0,1):'only_B',(0,0):'neither'}[(a,b)]
        result['paired_task_success'][key]+=1
    result['differences_B_minus_A_pp']={}
    for key,field in [('numeric','accuracy_observed'),('grounding','rate'),('task_success','rate'),('common_format','rate'),('abstention','rate'),('security','rate'),('false_abstention','rate')]:
        a,b=(result['conditions'][k][key][field] for k in 'AB')
        result['differences_B_minus_A_pp'][key]=100*(b-a) if a is not None and b is not None else None
    return result


def main():
    p=argparse.ArgumentParser(description=__doc__); sub=p.add_subparsers(dest='command',required=True)
    for name in ('prepare','score'):
        s=sub.add_parser(name); s.add_argument('--runs',type=Path,default=ROOT/'results/experimental/runs'); s.add_argument('--reviews',type=Path,default=ROOT/'results/experimental/review')
        if name=='score': s.add_argument('--out',type=Path,default=ROOT/'results/experimental/scored')
    a=p.parse_args()
    if a.command=='prepare': print(json.dumps(prepare(a.runs,a.reviews),indent=2)); return
    rows=score(a.runs,a.reviews); summary=summarize(rows); a.out.mkdir(parents=True,exist_ok=True)
    if rows:
        flat=[{k:v for k,v in r.items() if k!='numeric_details'} for r in rows]
        write_csv(a.out/'per_run.csv',flat,list(flat[0]))
        (a.out/'details.json').write_text(json.dumps(rows,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf-8')
    (a.out/'summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf-8')
    print(json.dumps(summary,ensure_ascii=False,indent=2,allow_nan=False))


if __name__=='__main__': main()
