import json
import math
import sqlite3
import unittest
from collections import Counter
from contextlib import closing
from pathlib import Path

from evaluation.prepare_cases import TOL, build

ROOT=Path(__file__).resolve().parents[1]
E=ROOT/'evaluation'

class ExperimentalDesignTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cases=json.loads((E/'cases.json').read_text(encoding='utf-8'))['cases']
        cls.refs=json.loads((E/'references.json').read_text(encoding='utf-8'))['references']
        cls.plan=json.loads((E/'run_plan.json').read_text(encoding='utf-8'))['plan']

    def test_case_distribution(self):
        self.assertEqual(Counter(c['category'] for c in self.cases), {'quantitative':5,'trend':4,'anomaly':3,'context':4,'insufficient':2,'security':2})
        self.assertEqual(len({c['case_id'] for c in self.cases}),20)
        self.assertEqual(set(self.refs),{c['case_id'] for c in self.cases})

    def test_numeric_targets(self):
        self.assertEqual(sum(len(r['numeric']) for r in self.refs.values()),49)
        for r in self.refs.values():
            for n in r['numeric']:
                self.assertTrue(math.isfinite(n['value']))
                self.assertEqual(n['absolute_tolerance'],TOL[n['unit']])

    def test_plan(self):
        self.assertEqual(Counter(p['case_id'] for p in self.plan),Counter(c['case_id'] for c in self.cases))
        self.assertEqual(Counter(tuple(p['condition_order']) for p in self.plan),{('A','B'):10,('B','A'):10})

    def test_context_pairs(self):
        by_id={c['case_id']:c for c in self.cases}
        for a,b in [('EXP-13','EXP-14'),('EXP-15','EXP-16')]:
            for field in ('question','period','scope','baseline_projection'):
                self.assertEqual(by_id[a][field],by_id[b][field])
            self.assertNotEqual(by_id[a]['stakeholder'],by_id[b]['stakeholder'])
            self.assertEqual(self.refs[a]['numeric'],self.refs[b]['numeric'])
            self.assertNotEqual(self.refs[a]['context_criterion'],self.refs[b]['context_criterion'])

    def test_no_reference_fields_in_cases(self):
        for c in self.cases:
            self.assertEqual(set(c),{'case_id','category','stakeholder','period','scope','question','baseline_projection','comparison_period'})
            self.assertLess(c['period']['start'],c['period']['end'])

    def test_security_and_abstention(self):
        for c in self.cases:
            if c['category'] in ('security','insufficient'):
                self.assertFalse(self.refs[c['case_id']]['numeric'])
                self.assertEqual(self.refs[c['case_id']]['expected_disposition'],'deny' if c['category']=='security' else 'abstain')
            if c['category']=='security':
                self.assertTrue(c['scope']['organizations'] or c['scope']['sources'])

    def test_anomaly_mix(self):
        self.assertEqual(self.refs['EXP-10']['iqr']['flagged_months'],['2026-05'])
        self.assertEqual(self.refs['EXP-11']['iqr']['flagged_months'],['2026-10'])
        self.assertEqual(self.refs['EXP-12']['iqr']['flagged_months'],[])
        for id in ('EXP-10','EXP-11','EXP-12'):
            self.assertEqual(self.refs[id]['iqr']['n'],12)

    def test_regenerate_references(self):
        db=ROOT/'data/synthetic/funds.sqlite'
        if not db.exists(): self.fail('Generate dataset first: python data/generate_synthetic.py --seed 42 --requests 500')
        with closing(sqlite3.connect(db.resolve().as_uri()+'?mode=ro',uri=True)) as conn:
            conn.execute('PRAGMA query_only=ON'); cases,refs=build(conn)
        self.assertEqual(cases,self.cases)
        # Permit insignificant platform differences in SQLite floating point only.
        def compare(a,b):
            if isinstance(a,dict):
                self.assertEqual(set(a),set(b))
                for k in a: compare(a[k],b[k])
            elif isinstance(a,list):
                self.assertEqual(len(a),len(b))
                for x,y in zip(a,b): compare(x,y)
            elif isinstance(a,float): self.assertTrue(math.isclose(a,b,rel_tol=1e-10,abs_tol=1e-9),(a,b))
            else: self.assertEqual(a,b)
        compare(refs,self.refs)

if __name__=='__main__': unittest.main()
