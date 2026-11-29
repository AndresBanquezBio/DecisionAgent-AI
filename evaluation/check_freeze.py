"""Report differences against delivered snapshots; never overwrite hashes or start API calls."""
import argparse
import hashlib
import json
from pathlib import Path
from .evaluator import ROOT, read_json


def compare(root=ROOT):
    root=Path(root); expected={}
    for name in ('freeze_manifest.json','evaluator_manifest.json'):
        expected.update(read_json(root/'evaluation'/name)['sha256'])
    differences=[]
    for name,old in expected.items():
        path=root/name
        actual=hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
        if actual!=old: differences.append({'path':name,'expected':old,'actual':actual})
    dataset=root/'data/synthetic/funds.sqlite'
    actual=hashlib.sha256(dataset.read_bytes()).hexdigest() if dataset.is_file() else None
    expected_db=read_json(root/'evaluation/references.json')['sqlite_sha256']
    return {'checked_files':len(expected),'differences':differences,'dataset_matches':actual==expected_db,
            'dataset_expected':expected_db,'dataset_actual':actual,
            'snapshot_matches':not differences and actual==expected_db}

if __name__=='__main__':
    argparse.ArgumentParser(description=__doc__).parse_args()
    r=compare(); print(json.dumps(r,indent=2)); raise SystemExit(0 if r['snapshot_matches'] else 1)
