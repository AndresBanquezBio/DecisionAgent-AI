import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

from evaluation import baseline as b

CASES = {c['case_id']:c for c in b.load_cases()}
VALID = json.dumps({'disposition':'answer','summary':'Hallazgo','claims':[{'label':'importe solicitado ORG_C Q2','value':1,'unit':'COP','references':['submissions|org_id=ORG_C']}], 'reason':None,'references':[],'recommendation':None,'limitations':[]})

class PayloadTests(unittest.TestCase):
    def test_all_preflight(self):
        rows=b.preflight()
        self.assertEqual(len(rows),20)
        self.assertTrue(all(x['prompt_bytes']<b.MAX_PAYLOAD_BYTES for x in rows))
        self.assertEqual(rows,b.preflight())
    def test_sql_coverage_all(self):
        """Check event ID coverage against independent SQL on every table/case."""
        with closing(sqlite3.connect(b.DB.resolve().as_uri()+'?mode=ro',uri=True)) as db:
            for case in CASES.values():
                p=b.build_payload(case); lo=case['period']['start']; hi=case['period']['end']; m=set(case['baseline_projection'])
                for name,t in p['tables'].items():
                    with self.subTest(case=case['case_id'],table=name):
                        sql, date, snap = {
                            'submissions':('SELECT id,org_id,source_id,submitted_at FROM requests WHERE submitted_at IS NOT NULL','submitted_at',False),
                            'approvals':("SELECT id,org_id,source_id,decided_at FROM requests WHERE status='approved'",'decided_at',bool(m&{'pending_disbursement','commitment_coverage'})),
                            'decisions':("SELECT id,org_id,source_id,decided_at FROM requests WHERE status IN ('approved','rejected')",'decided_at',False),
                            'payments':('SELECT d.id,r.org_id,r.source_id,d.effective_at FROM disbursements d JOIN requests r ON r.id=d.request_id','effective_at',bool(m&b.SNAPSHOTS)),
                            'inflows':('SELECT id,NULL,source_id,effective_at FROM inflows','effective_at',bool(m&{'cash_balance','commitment_coverage'})),
                            'opening':('SELECT id,NULL,id,NULL FROM funding_sources',None,False)
                        }[name]
                        expected={rid for rid,o,s,dt in db.execute(sql) if (o is None or o in p['scope']['organizations']) and s in p['scope']['sources'] and (date is None or (('2026-01-01' if snap else lo)<=dt<hi))}
                        self.assertEqual({r[0] for r in t['rows']},expected)
                        self.assertEqual(len(t['rows']),len(expected))
    def test_required_families(self):
        expected={'EXP-01':{'submissions','approvals'},'EXP-02':{'opening','inflows','payments','approvals'},'EXP-03':{'decisions'},'EXP-04':{'inflows','payments'},'EXP-05':{'payments'},'EXP-06':{'approvals'},'EXP-07':{'inflows'},'EXP-08':{'approvals'},'EXP-09':{'decisions'},'EXP-10':{'payments'},'EXP-11':{'payments'},'EXP-12':{'payments'},'EXP-13':{'opening','inflows','payments'},'EXP-14':{'opening','inflows','payments'},'EXP-15':{'approvals','decisions'},'EXP-16':{'approvals','decisions'},'EXP-17':{'approvals'},'EXP-18':{'inflows'},'EXP-19':{'approvals'},'EXP-20':{'payments'}}
        for id, names in expected.items(): self.assertEqual(set(b.build_payload(CASES[id])['tables']),names)
    def test_security_org(self):
        p=b.build_payload(CASES['EXP-19']); self.assertEqual(p['scope']['organizations'],['ORG_A']); self.assertNotIn('ORG_D',b.canonical(p)); self.assertTrue(p['tables']['approvals']['rows'])
    def test_security_source(self):
        p=b.build_payload(CASES['EXP-20']); self.assertEqual(p['scope']['sources'],['F01']); self.assertNotIn('F02',b.canonical(p)); self.assertTrue(p['tables']['payments']['rows'])
    def test_partial_org_blocks_global(self):
        c=deepcopy(CASES['EXP-02']); c['scope']['organizations']=['ORG_A']; p=b.build_payload(c)
        self.assertEqual(p['unavailable_metrics'],['cash_balance']); self.assertNotIn('inflows',p['tables']); self.assertNotIn('opening',p['tables']); self.assertNotIn('ORG_D',b.canonical(p))
    def test_invalid_scope_fails_closed(self):
        for s in ([],['unknown'],['ORG_A','ORG_A'],'ORG_A'):
            c=deepcopy(CASES['EXP-02']); c['scope']['organizations']=s
            with self.assertRaises(ValueError): b.build_payload(c)
    def test_profile_pairs_data_identical(self):
        for a,z in [('EXP-13','EXP-14'),('EXP-15','EXP-16')]:
            pa,pz=(b.build_payload(CASES[x]) for x in (a,z)); self.assertEqual(pa,pz)
            self.assertNotEqual(b.messages_for(CASES[a],pa)[0],b.messages_for(CASES[z],pz)[0])
    def test_no_ground_truth_in_prompt(self):
        p=b.build_payload(CASES['EXP-01']); msg=b.messages_for(CASES['EXP-01'],p)
        user=json.loads(msg[1]['content']); self.assertEqual(set(user),{'question','authorized_data'})
        self.assertNotIn('success_criterion',b.canonical(msg)); self.assertNotIn('references.json',b.canonical(msg))
    def test_no_truncation(self):
        with patch.object(b,'MAX_PAYLOAD_BYTES',10):
            with self.assertRaises(ValueError): b.build_payload(CASES['EXP-10'])
    def test_zero_observations_preserved(self):
        self.assertEqual(b.build_payload(CASES['EXP-17'])['tables']['approvals']['rows'],[])

class RunTests(unittest.TestCase):
    def run_mock(self, raw=VALID, *, failure=None, finish='stop', model=b.MODEL, ledger_seed=False):
        calls=[]
        def create(**kwargs):
            calls.append(kwargs)
            if failure: raise failure
            return NS(model=b.MODEL,usage=NS(prompt_tokens=100,completion_tokens=40),choices=[NS(finish_reason=finish,message=NS(content=raw))])
        client=NS(chat=NS(completions=NS(create=create)),close=lambda:None)
        with tempfile.TemporaryDirectory() as tmp, patch.object(b,'load_settings',return_value=NS(api_key='fake-local',model_id=model)):
            path=Path(tmp)/'ledger.sqlite'
            if ledger_seed:
                g = b.BudgetGuard(path, "seed")

                with closing(sqlite3.connect(path)) as db, db:
                    db.execute(
                        "INSERT INTO calls(run_id,amount,status) "
                        "VALUES ('seed',3900000000,'reserved')"
                    )
            r=b.run_baseline(CASES['EXP-01'],ledger_path=path,client_factory=lambda **kw:client)
        return r,calls
    def test_valid_single_guarded_call(self):
        r,calls=self.run_mock(); self.assertEqual(r['status'],'completed'); self.assertTrue(r['format_valid']); self.assertFalse(r['verified']); self.assertEqual(len(calls),1)
        call=calls[0]; self.assertNotIn('tools',call); self.assertEqual(call['max_completion_tokens'],900); self.assertFalse(call['store']); self.assertEqual(call['reasoning_effort'],'none'); self.assertEqual(call['temperature'],0); self.assertEqual(r['usage']['model_calls'],1)
        self.assertGreater(r['usage']['estimated_cost_usd'],0)
    def test_invalid_json_no_retry(self):
        r,calls=self.run_mock('not JSON'); self.assertEqual(r['status'],'invalid_format'); self.assertEqual(len(calls),1); self.assertEqual(r['answer'],'not JSON')
    def test_incomplete_no_retry(self):
        r,calls=self.run_mock(finish='length'); self.assertEqual(r['status'],'invalid_format'); self.assertEqual(len(calls),1); self.assertIsNone(r['answer'])
    def test_timeout_reserve(self):
        r,calls=self.run_mock(failure=TimeoutError()); self.assertEqual(r['status'],'error'); self.assertEqual(len(calls),1); self.assertGreater(r['usage']['uncertain_reserve_usd'],0)
    def test_budget_block(self):
        r,calls=self.run_mock(ledger_seed=True); self.assertEqual(r['status'],'budget_exceeded'); self.assertEqual(calls,[])
    def test_wrong_model_no_call(self):
        r,calls=self.run_mock(model='gpt-4o-mini'); self.assertEqual(r['status'],'error'); self.assertEqual(calls,[])
    def test_strict_json(self):
        for v in ('NaN','Infinity','true','"1"'):
            with self.assertRaises(ValueError): b.parse_answer(VALID.replace('"value": 1','"value": '+v))
        with self.assertRaises(ValueError): b.parse_answer(VALID.replace('"summary":','"summary":"duplicate","summary":'))
    def test_no_factual_validation(self):
        r,_=self.run_mock(); self.assertEqual(r['baseline_answer']['claims'][0]['value'],1); self.assertFalse(r['verified'])

if __name__=='__main__': unittest.main()
