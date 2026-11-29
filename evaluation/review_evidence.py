"""Local reviewer aid. Never call a model and never include internal candidates.
After qualitative blind scoring, inspect independent references and original source evidence.
"""
import argparse
import json
from pathlib import Path
from .evaluator import ROOT, protocol, normalize, read_json


def inspect_review(review_id, run_dir=ROOT/'results/experimental/runs', root=ROOT):
    cases, refs, plan = protocol(root)
    for cid, condition in plan:
        path=Path(run_dir)/f'{cid}_{condition}.json'
        if not path.exists(): continue
        envelope=read_json(path)
        if (envelope.get('case_id'),envelope.get('condition'))!=(cid,condition):
            raise ValueError('Run envelope mismatch')
        result=envelope['result']; case=cases[cid]
        normalized=normalize(case,condition,result)
        if normalized['review_id']!=review_id: continue
        review={'case_id':cid,'condition':condition,'reference':refs[cid], 'public_answer':normalized['public_answer'],'claims':normalized['claims'],'scope':case['scope']}
        if condition=='A':
            from .baseline import build_payload, sha
            payload=build_payload(case,db_path=Path(root)/'data/synthetic/funds.sqlite')
            if sha(payload)!=result.get('payload_sha256'):
                review.update(audit_available=False, audit_reason='Payload hash missing or different; do not treat reconstructed data as original prompt')
            else:
                review.update(audit_available=True,authorized_payload=payload)
        else:
            review.update(audit_available='tool_trace' in result and 'evidence' in result,
                          evidence=result.get('evidence'),tool_trace=result.get('tool_trace'))
        return review
    raise KeyError('Unknown review_id')

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('review_id'); p.add_argument('--runs',type=Path,default=ROOT/'results/experimental/runs'); a=p.parse_args()
    print(json.dumps(inspect_review(a.review_id,a.runs),ensure_ascii=False,indent=2))
