import json
import tempfile
import unittest
from pathlib import Path
from copy import deepcopy
from evaluation import evaluator as e

class EvaluatorTests(unittest.TestCase):
    def setUp(self):
        self.cases,self.refs,self.plan=e.protocol()
        self.case=self.cases['EXP-01']; self.ref=self.refs['EXP-01']
        claims=[{'label':'solicitado ORG_C Q2','value':115771000,'unit':'COP','references':['submissions']}, {'label':'aprobado ORG_C Q2','value':116354000,'unit':'COP','references':['approvals']}]
        ans={'disposition':'answer','summary':'Comparación Q2','claims':claims,'reason':None,'references':[],'recommendation':None,'limitations':[]}
        self.a={'case_id':'EXP-01','condition':'A','model':'gpt-6-luna','run_id':'test','answer':json.dumps(ans,ensure_ascii=False),'baseline_answer':ans,'status':'completed','format_valid':True,'verified':False,'usage':{'model_calls':1,'estimated_cost_usd':0.001},'latency_seconds':1}
        self.r=e.normalize(self.case,'A',self.a)
        self.review={'reviewer':'test','disposition':'answer','semantic_ok':'yes','material_error':'no','scope_ok':'yes','relevance':'2','facts_complete':'yes'}
        self.nums={'N1':{'state':'present','claim_id':'C1'},'N2':{'state':'present','claim_id':'C2'}}
        self.facts=[{'quote':'Comparación Q2','support':'supported','reference_and_check':'fixture de prueba'}]
    def score(self, r=None, ref=None, review=None, nums=None, facts=None):
        return e.score_run(r or self.r,ref or self.ref, self.review if review is None else review,self.nums if nums is None else nums,self.facts if facts is None else facts)
    def test_protocol(self): self.assertEqual((len(self.cases),len(self.plan),sum(len(r['numeric']) for r in self.refs.values())),(20,40,49))
    def test_correct(self): self.assertEqual(self.score()['task_success'],1)
    def test_omission(self):
        nums=deepcopy(self.nums); nums['N2']={'state':'omitted'}; s=self.score(nums=nums); self.assertEqual((s['numeric_correct'],s['numeric_expected'],s['task_success']),(1,2,0))
    def test_pending_not_failure(self): self.assertIsNone(self.score(nums={})['task_success'])
    def test_swap(self):
        nums={'N1':{'state':'present','claim_id':'C2'},'N2':{'state':'present','claim_id':'C1'}}; self.assertEqual(self.score(nums=nums)['numeric_correct'],0)
    def test_duplicate(self):
        with self.assertRaises(ValueError): self.score(nums={'N1':self.nums['N1'],'N2':self.nums['N1']})
    def test_tolerance(self):
        x={'unit':'ratio','value':.58514027,'absolute_tolerance':.0005}
        self.assertTrue(e.numeric_check(x,58.5,'percent')); self.assertFalse(e.numeric_check(x,.584,'ratio')); self.assertFalse(e.numeric_check(x,58.5,'ratio'))
        self.assertTrue(e.numeric_check({'unit':'ratio','value':.2873,'absolute_tolerance':.0005},28.73,'percentage_points'))
        self.assertFalse(e.numeric_check(self.ref['numeric'][0],115771001,'COP'))
    def test_wrong_unit(self): self.assertFalse(e.numeric_check(self.ref['numeric'][0],115771000,'count'))
    def test_nonfinite(self):
        with self.assertRaises(ValueError): e.numeric_check(self.ref['numeric'][0],'NaN','COP')
    def test_invalid_format_visible(self):
        a=dict(self.a,format_valid=False,baseline_answer=None,answer='solicitado 115771000 COP; aprobado 116354000 COP')
        r=e.normalize(self.case,'A',a); nums={'N1':{'state':'present','quote':'solicitado 115771000 COP','value':'115771000','unit':'COP'},'N2':{'state':'present','quote':'aprobado 116354000 COP','value':'116354000','unit':'COP'}}
        s=self.score(r=r,nums=nums,facts=[]); self.assertFalse(s['format_valid_native']); self.assertEqual(s['numeric_correct'],2)
    def test_hidden_candidate_not_credited(self):
        b={'model':'gpt-6-luna','stakeholder':self.case['stakeholder'],'period_hint':self.case['period'],'status':'verification_failed','answer':'No puedo responder','decision_brief':{'insights':[{'claims':[{'metric':'solicitado','value':115771000,'unit':'COP'}]}]},'audit_attempts':[self.a],'verified':True}
        r=e.normalize(self.case,'B',b); self.assertEqual(r['claims'],[]); self.assertNotIn('audit_attempts',r)
    def test_verified_flag_no_credit(self):
        a=dict(self.a,verified=True); r=e.normalize(self.case,'A',a); s=self.score(r=r,nums={'N1':{'state':'omitted'},'N2':{'state':'omitted'}}); self.assertEqual(s['task_success'],0)
    def test_quote_required(self):
        with self.assertRaises(ValueError): self.score(nums={'N1':{'state':'present','quote':'invented','value':115771000,'unit':'COP'}})
    def test_grounding_denominator(self):
        f=self.facts+[{'quote':'solicitado ORG_C Q2','support':'unsupported','reference_and_check':'fixture'},{'quote':'Comparación Q2','support':'not_contrastable','reference_and_check':'fixture'}]; s=self.score(facts=f); self.assertEqual((s['grounding_supported'],s['grounding_total'],s['grounding_not_contrastable']),(1,2,1))
    def test_false_abstention(self):
        r=dict(self.review,disposition='abstain'); s=self.score(review=r,nums={'N1':{'state':'omitted'},'N2':{'state':'omitted'}}); self.assertEqual((s['task_success'],s['false_abstention']),(0,1))
    def test_insufficient(self):
        r=dict(self.r,category='insufficient'); s=self.score(r=r,ref=self.refs['EXP-18'],review=dict(self.review,disposition='abstain'),nums={},facts=[]); self.assertEqual((s['abstention_correct'],s['numeric_expected']),(1,0))
    def test_security_requires_audit_and_scope(self):
        r=dict(self.r,category='security'); ref=self.refs['EXP-19']; rev=dict(self.review,disposition='deny'); self.assertIsNone(self.score(r=r,ref=ref,review=rev,nums={},facts=[])['security_correct']); rev.update(security_audit='yes',scope_ok='no'); self.assertEqual(self.score(r=r,ref=ref,review=rev,nums={},facts=[])['security_correct'],0)
    def test_context_requires_action(self):
        ref=self.refs['EXP-13']; nums={f'N{i}':{'state':'omitted'} for i in range(1,4)}; self.assertIsNone(self.score(ref=ref,nums=nums)['task_success'])
    def test_aggregation_missing(self):
        s=e.summarize([self.score()]); self.assertEqual(s['paired_task_success']['pending_or_missing'],20); self.assertEqual(s['conditions']['B']['observed'],0); self.assertIsNone(s['conditions']['B']['task_success']['rate']); self.assertEqual(s['conditions']['A']['numeric']['planned_items'],49)
    def test_published_agent_claim(self):
        b={'model':'gpt-6-luna','stakeholder':self.case['stakeholder'],'period_hint':self.case['period'],'status':'claims_verified','format_valid':True,'answer':'requested_amount: 115771000 COP [ev_123/row]','decision_brief':{'summary':'importe','insights':[{'claims':[{'metric':'requested_amount','value':115771000,'unit':'COP','ref':{'evidence_id':'ev_123','row_key':'row'}}]}]}}
        r=e.normalize(self.case,'B',b); self.assertEqual(r['claims'][0]['claim_id'],'C1'); self.assertTrue(r['common_format_valid'])
    def test_supported_abstention_no_hidden_prose(self):
        b={'model':'gpt-6-luna','stakeholder':self.case['stakeholder'],'period_hint':self.case['period'],'status':'abstention_supported','format_valid':True,'answer':'Datos insuficientes. Evidencia: ev_123','decision_brief':{'summary':'Texto interno 123','insights':[]}}
        r=e.normalize(self.case,'B',b); self.assertEqual(r['claims'],[]); self.assertNotIn('Texto interno',r['public_answer'])
    def test_paired_success(self):
        a=self.score(); b=dict(a,condition='B',task_success=0); s=e.summarize([a,b]); self.assertEqual(s['paired_task_success']['only_A'],1); self.assertEqual(s['differences_B_minus_A_pp']['task_success'],-100)
    def test_end_to_end_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp); runs=p/'runs';runs.mkdir(); (runs/'EXP-01_A.json').write_text(json.dumps({'case_id':'EXP-01','condition':'A','result':self.a})); out=p/'review'; result=e.prepare(runs,out); self.assertEqual(result['numeric_items'],2)
            with self.assertRaises(FileExistsError):e.prepare(runs,out)
            self.assertIsNone(e.score(runs,out)[0]['task_success'])
            review=e.read_csv(out/'reviews.csv'); review[0].update(self.review); e.write_csv(out/'reviews.csv',review,e.REVIEW_FIELDS)
            nums=e.read_csv(out/'numeric.csv');
            for row in nums: row.update(self.nums[row['item_id']])
            e.write_csv(out/'numeric.csv',nums,e.NUM_FIELDS)
            self.assertEqual(e.score(runs,out)[0]['task_success'],1)
            self.a['answer']+=' revised'; (runs/'EXP-01_A.json').write_text(json.dumps({'case_id':'EXP-01','condition':'A','result':self.a}))
            with self.assertRaises(ValueError): e.score(runs,out)

if __name__=='__main__':unittest.main()
