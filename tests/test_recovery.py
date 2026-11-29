import copy
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from src.decision_agent.budget import BudgetGuard, reservation_for
from src.decision_agent.metrics import (
    AccessScope,
    analysis_session,
    query_metrics_payload,
)
from src.decision_agent.recovery import finalize_result, repair_messages
from src.decision_agent.schemas import attach_decision_brief

YEAR = {'start':'2026-01-01','end':'2027-01-01'}
QUESTION = '¿Qué organización concentra la mayor proporción de desembolsos durante 2026?'
MODEL = 'gpt-6-luna'


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.scope = AccessScope()
        with analysis_session(self.scope) as session:
            p = query_metrics_payload(['disbursed_amount'], YEAR, ['organization'], {})
            self.assertEqual(p['status'], 'ok')
            self.run_id = session.run_id
            self.evidence = copy.deepcopy(session.evidence)
        rows = sorted(p['rows'], key=lambda r: r['value'], reverse=True)
        self.candidate = {'status':'complete', 'summary':'Concentración.', 'limitations':['Datos sintéticos.'],
            'insights':[{'finding':'Mayor participación.', 'interpretation':'Descriptivo.', 'claims':[
                {'kind':'derived','metric':'participacion','unit':'ratio','operation':'share',
                 'value':rows[0]['value']/sum(r['value'] for r in rows),
                 'operands':[{'evidence_id':p['evidence_id'],'row_key':r['row_key']} for r in rows]}]}]}
        self.guard = BudgetGuard(Path(self.tmp.name)/'budget.sqlite', self.run_id, run_limit=300_000_000)
        self.calls = []
        self.repair_output = json.dumps(self.candidate)
        def sdk(**kw):
            self.calls.append(kw)
            return SimpleNamespace(model=MODEL, usage=SimpleNamespace(prompt_tokens=100,completion_tokens=20),
                                   choices=[SimpleNamespace(finish_reason='stop',message=SimpleNamespace(content=self.repair_output))])
        self.create = self.guard.wrap(sdk)
        # Simulate the original two guarded completions.
        for _ in range(2): self.create(model=MODEL)

    def envelope(self, raw=None, status='unverified', evidence=None, trace=None):
        return attach_decision_brief({'run_id':self.run_id,'stakeholder':'direction','status':status,
            'answer':json.dumps(self.candidate) if raw is None else raw,
            'evidence':copy.deepcopy(self.evidence if evidence is None else evidence),
            'tool_trace':trace or [],'usage':self.guard.report()})

    def repair(self, payload):
        r = self.create(model=MODEL,messages=repair_messages(payload,'Trusted instructions'))
        return r.choices[0].message.content

    def finalize(self, out, scope=None, repair=True):
        return finalize_result(out,question=QUESTION,scope=self.scope if scope is None else scope,
            expected_period=YEAR,repair=self.repair if repair else None,usage_report=self.guard.report)

    def wrong(self):
        c=copy.deepcopy(self.candidate); c['insights'][0]['claims'][0]['value']=0.584
        return json.dumps(c)

    def test_valid_no_extra_call(self):
        out=self.finalize(self.envelope()); self.assertEqual(out['status'],'claims_verified'); self.assertTrue(out['verified'])
        self.assertEqual(len(self.calls),2); self.assertFalse(out['recovery']['attempted']); self.assertEqual(len(out['audit_attempts']),1)
        self.assertFalse(out['verification_report']['prose_verified'])

    def test_numeric_recovered_one_call_same_budget(self):
        out=self.finalize(self.envelope(self.wrong())); self.assertTrue(out['verified']); self.assertEqual(out['recovery']['outcome'],'recovered')
        self.assertEqual(out['usage']['model_calls'],3); self.assertEqual(out['recovery']['model_calls'],1)
        self.assertEqual(len(out['audit_attempts']),2); self.assertEqual(out['audit_attempts'][0]['verification_report']['status'],'failed')
        self.assertEqual(out['run_id'],self.run_id); self.assertEqual(out['evidence'],self.evidence)
        self.assertNotIn('tools',self.calls[-1]); self.assertEqual(self.calls[-1]['model'],MODEL)
        self.assertEqual(self.calls[-1]['max_completion_tokens'],900)
        self.assertGreater(out['recovery']['cost_usd'],0)

    def test_second_failure_abstains(self):
        self.repair_output=self.wrong(); out=self.finalize(self.envelope(self.wrong()))
        self.assertFalse(out['verified']); self.assertEqual(out['status'],'verification_failed'); self.assertIsNone(out['decision_brief'])
        self.assertNotIn('0.584',out['answer']); self.assertEqual(len(self.calls),3)

    def test_invalid_json_repaired(self):
        out=self.finalize(self.envelope('not JSON')); self.assertTrue(out['verified']); self.assertEqual(len(self.calls),3)
        self.assertFalse(out['audit_attempts'][0]['format_valid'])

    def test_repair_invalid_json(self):
        self.repair_output='not JSON'; out=self.finalize(self.envelope(self.wrong()))
        self.assertFalse(out['verified']); self.assertIsNone(out['decision_brief']); self.assertEqual(len(self.calls),3)

    def test_scope_mismatch_no_repair(self):
        out=self.finalize(self.envelope(),scope=AccessScope(organizations=('ORG_B',)))
        self.assertFalse(out['verified']); self.assertEqual(len(self.calls),2); self.assertFalse(out['recovery']['attempted'])

    def test_denied_trace_no_repair(self):
        out=self.finalize(self.envelope(self.wrong(),trace=[{'status':'forbidden'}]))
        self.assertFalse(out['verified']); self.assertEqual(len(self.calls),2)

    def test_untrusted_unused_registry_no_repair(self):
        evidence=copy.deepcopy(self.evidence); evidence['ev_0000000000000000']=copy.deepcopy(next(iter(evidence.values())))
        out=self.finalize(self.envelope(self.wrong(),evidence=evidence)); self.assertFalse(out['verified']); self.assertEqual(len(self.calls),2)

    def test_call_limit_no_network(self):
        self.guard.max_calls=2; out=self.finalize(self.envelope(self.wrong())); self.assertFalse(out['verified'])
        self.assertEqual(out['status'],'budget_exceeded'); self.assertEqual(len(self.calls),2)
        self.assertEqual(out['usage']['stop_reason'],'max_model_calls')

    def test_reservation_limit_no_network(self):
        self.guard.run_limit=reservation_for(MODEL); out=self.finalize(self.envelope(self.wrong()))
        self.assertEqual(out['status'],'budget_exceeded'); self.assertEqual(len(self.calls),2)

    def test_api_error_retains_reserve(self):
        def fail(payload):
            def sdk(**kwargs): raise TimeoutError()
            return self.guard.wrap(sdk)(model=MODEL)
        out=finalize_result(self.envelope(self.wrong()),question=QUESTION,scope=self.scope,
                            repair=fail,usage_report=self.guard.report)
        self.assertEqual(out['status'],'error'); self.assertGreater(out['usage']['uncertain_reserve_usd'],0)
        self.assertFalse(out['verified']); self.assertEqual(out['usage']['model_calls'],3)

    def test_disable_repair(self):
        out=self.finalize(self.envelope(self.wrong()),repair=False); self.assertFalse(out['verified']); self.assertEqual(len(self.calls),2)

    def test_empty_abstention_no_repair(self):
        c={'status':'insufficient_evidence','summary':'Sin respaldo.','insights':[],'limitations':['Sin evidencia.']}
        out=self.finalize(self.envelope(json.dumps(c),status='no_numeric_evidence',evidence={}))
        self.assertEqual(out['status'],'abstention_unverified'); self.assertFalse(out['verified']); self.assertEqual(len(self.calls),2)

    def test_original_unchanged(self):
        initial=self.envelope(self.wrong()); snapshot=copy.deepcopy(initial); self.finalize(initial); self.assertEqual(initial,snapshot)

    def test_partial_is_not_complete(self):
        c=copy.deepcopy(self.candidate); c['status']='partial'; out=self.finalize(self.envelope(json.dumps(c)))
        self.assertEqual(out['status'],'partial_claims_verified'); self.assertFalse(out['verified']); self.assertEqual(len(self.calls),2)

    def test_preliminary_gate_not_bypassed(self):
        out=self.finalize(self.envelope(status='insufficient_evidence')); self.assertFalse(out['verified']); self.assertEqual(len(self.calls),2)
        self.assertEqual(out['status'],'abstention_unverified')

    def test_supported_abstention_reason(self):
        from src.decision_agent.analytics import detect_anomalies_payload
        with analysis_session(self.scope) as session:
            p=detect_anomalies_payload('approved_amount',YEAR,['organization'],{})
            self.assertEqual(p['status'],'insufficient_data')
            evidence=copy.deepcopy(session.evidence)
        c={'status':'insufficient_evidence','summary':'Sin respaldo.','limitations':['Datos sintéticos.'],
           'insights':[{'finding':'Muestra insuficiente.','interpretation':'No implica ausencia de anomalías.',
                        'observations':[{'evidence_id':p['evidence_id'],'assertion':'insufficient_data'}]}]}
        out=attach_decision_brief({'run_id':session.run_id,'stakeholder':'direction','status':'unverified',
              'answer':json.dumps(c),'evidence':evidence,'tool_trace':[], 'usage':{}})
        out=finalize_result(out,question='Detecta valores atípicos entre las cuatro organizaciones según su importe aprobado anual utilizando IQR.',
                            scope=self.scope,expected_period=YEAR)
        self.assertEqual(out['status'],'abstention_supported'); self.assertFalse(out['verified'])
        self.assertIn('insuficientes',out['answer']); self.assertIn(p['evidence_id'],out['answer'])
        self.assertIsNotNone(out['decision_brief'])
