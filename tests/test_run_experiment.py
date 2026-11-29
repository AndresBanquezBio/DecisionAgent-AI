import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace as NS
from contextlib import closing
import sqlite3
from evaluation import run_experiment as r
from evaluation.evaluator import load_runs, prepare
from src.decision_agent import config
from src.decision_agent.budget import BudgetGuard
from src.decision_agent.metrics import AccessScope

CASES,_,PLAN=r.protocol()
CID,COND=PLAN[0]
CASE=CASES[CID]

class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name); self.out=self.root/'experiment'; self.ledger=self.root/'ledger.sqlite'
        BudgetGuard(self.ledger,'init')
    def fake(self,case,cond,ledger):
        run_id=f"mock-{case['case_id']}-{cond}"
        g=BudgetGuard(ledger,run_id,max_calls=1,run_limit=300_000_000)
        g.wrap(lambda **kw:NS(model=r.MODEL,usage=NS(prompt_tokens=100,completion_tokens=50)))(model=r.MODEL)
        return {'case_id':case['case_id'],'condition':cond,'model':r.MODEL,'stakeholder':case['stakeholder'],'period_hint':case['period'],
                'run_id':run_id,'status':'completed' if cond=='A' else 'verification_failed','answer':'example','format_valid':False,'verified':False,
                'evidence':{'test':{'scope':AccessScope()}},'usage':g.report(),'latency_seconds':0.01}
    def test_atomic_write_once(self):
        p=self.root/'x.json'; r.atomic_json(p,{'x':1}); self.assertEqual(r.read_json(p),{'x':1})
        with self.assertRaises(FileExistsError): r.atomic_json(p,{'x':2})
        self.assertEqual(r.read_json(p),{'x':1})
    def test_exclusive_lock(self):
        with r.lock(self.out):
            with self.assertRaises(RuntimeError):
                with r.lock(self.out): pass
        self.assertFalse((self.out/'.runner.lock').exists())
    def test_missing_ledger_not_created(self):
        p=self.root/'missing.sqlite'
        with self.assertRaises(ValueError): r.ledger_snapshot(p)
        self.assertFalse(p.exists())
    def test_inventory(self):
        inv=r.inventory(); self.assertTrue(inv['dataset_matches']); self.assertFalse(inv['missing'])
    def test_require_explicit_review(self):
        inv={'changes':[{'path':'evaluation/baseline.py'}],'missing':[],'dataset_matches':True}
        with self.assertRaises(ValueError): r.check_inventory(inv)
        r.check_inventory(inv,['evaluation/baseline.py'])
    def test_forbid_reference_changes(self):
        inv={'changes':[{'path':'evaluation/references.json'}],'missing':[],'dataset_matches':True}
        with self.assertRaises(ValueError): r.check_inventory(inv,['evaluation/references.json'])
    def test_wrong_dataset(self):
        with self.assertRaises(ValueError): r.check_inventory({'changes':[],'missing':[],'dataset_matches':False})
    def test_persist_and_resume_prefix(self):
        e=r.execute_one(CASE,COND,self.out,'hash',self.ledger,call=self.fake)
        self.assertEqual(e['result']['usage']['model_calls'],1)
        self.assertEqual(e['result']['evidence']['test']['scope'],{'organizations':None,'sources':None})
        states=r.plan_state(self.out,PLAN,'hash'); self.assertEqual(states[0][0],'done'); self.assertEqual(states[1][0],'pending')
        with self.assertRaises(ValueError): r.execute_one(CASE,COND,self.out,'hash',self.ledger,call=self.fake)
        self.assertEqual(r.ledger_snapshot(self.ledger)['last_id'],1)
    def test_agent_dataclass_serialization(self):
        cid,cond=PLAN[1]; self.assertEqual(cond,'B')
        e=r.execute_one(CASES[cid],cond,self.out,'hash',self.ledger,call=self.fake)
        self.assertEqual(e['result']['evidence']['test']['scope'],{'organizations':None,'sources':None})
        self.assertEqual(e['result']['status'],'verification_failed')
    def test_exception_retains_reserve(self):
        def fail(case,cond,ledger):
            g=BudgetGuard(ledger,'failed',run_limit=300_000_000)
            def sdk(**kw): raise TimeoutError('secret not serialized')
            g.wrap(sdk)(model=r.MODEL)
        e=r.execute_one(CASE,COND,self.out,'hash',self.ledger,call=fail)
        self.assertEqual(e['result']['status'],'error'); self.assertEqual(e['result']['error_type'],'TimeoutError')
        self.assertEqual(e['result']['usage']['uncertain_reserve_usd'],r.reservation_for(r.MODEL)/1e9)
        self.assertNotIn('secret',str(e))
    def test_interrupt_not_replayed(self):
        def interrupt(*args): raise KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt): r.execute_one(CASE,COND,self.out,'hash',self.ledger,call=interrupt)
        self.assertEqual(r.plan_state(self.out,PLAN,'hash')[0][0],'uncertain')
        with self.assertRaises(ValueError): r.execute_one(CASE,COND,self.out,'hash',self.ledger,call=self.fake)
        with patch.object(r,'validate_freeze',return_value=({},'hash')):
            r.seal_interrupted(self.out,self.ledger,reason='confirmed stopped in test')
        self.assertEqual(r.plan_state(self.out,PLAN,'hash')[0][0],'done')
        self.assertEqual(r.read_json(self.out/'runs'/f'{CID}_{COND}.json')['result']['error_type'],'InterruptedAttempt')
    def test_usage_mismatch_keeps_intent(self):
        def bad(*args):
            result=self.fake(*args); result['usage']['model_calls']=2; return result
        with self.assertRaises(ValueError): r.execute_one(CASE,COND,self.out,'hash',self.ledger,call=bad)
        self.assertEqual(r.plan_state(self.out,PLAN,'hash')[0][0],'uncertain')
    def test_external_ledger_change(self):
        before=r.ledger_snapshot(self.ledger); self.fake(CASE,COND,self.ledger)
        with self.assertRaises(ValueError): r.verify_cursor(r.ledger_snapshot(self.ledger),before)
    def test_budget_headroom_block(self):
        with closing(sqlite3.connect(self.ledger)) as db,db:
            db.execute("INSERT INTO calls(run_id,amount,status) VALUES ('old',3900000000,'reserved')")
        with self.assertRaises(ValueError): r.execute_one(CASE,COND,self.out,'hash',self.ledger,call=self.fake)
        self.assertFalse((self.out/'intents').exists())
    def test_wrong_sequence(self):
        cid,cond=PLAN[1]; r.execute_one(CASES[cid],cond,self.out,'hash',self.ledger,call=self.fake)
        with self.assertRaises(ValueError): r.plan_state(self.out,PLAN,'hash')
    def test_complete_mock_batch_and_resume(self):
        start=r.ledger_snapshot(self.ledger)
        real=r.execute_one
        visited=[]
        def execute(case,condition,directory,freeze_hash,ledger):
            visited.append((case['case_id'],condition))
            return real(case,condition,directory,freeze_hash,ledger,call=self.fake)
        with patch.object(r,'validate_freeze',return_value=({'ledger_start':start},'hash')), patch.object(config,'load_settings',return_value=NS(model_id=r.MODEL)), patch.object(r,'execute_one',side_effect=execute):
            with patch('builtins.print'):
                first=r.run_batch(self.out,self.ledger,limit=2)
                rest=r.run_batch(self.out,self.ledger)
                again=r.run_batch(self.out,self.ledger)
        self.assertEqual(first['observed'],2); self.assertEqual(rest['observed'],40); self.assertEqual(again['new_runs'],0)
        self.assertEqual(visited,PLAN)
        runs,_=load_runs(self.out/'runs'); self.assertEqual(len(runs),40)
        summary=prepare(self.out/'runs',self.out/'review')
        self.assertEqual(summary['observed'],40); self.assertEqual(summary['numeric_items'],98)
    def test_wrong_freeze(self):
        r.execute_one(CASE,COND,self.out,'hash',self.ledger,call=self.fake)
        with self.assertRaises(ValueError): r.plan_state(self.out,PLAN,'changed')

if __name__=='__main__': unittest.main()
