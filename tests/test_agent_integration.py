import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

try:
    from src.decision_agent import agent as module
except ModuleNotFoundError as exc:
    if exc.name != 'smolagents':
        raise
    module = None

from src.decision_agent.metrics import query_metrics_payload

MODEL = 'gpt-6-luna'
YEAR = {'start':'2026-01-01','end':'2027-01-01'}
QUESTION = '¿Qué organización concentra la mayor proporción de desembolsos durante 2026?'


@unittest.skipIf(module is None, 'smolagents not installed')
class AgentIntegrationTests(unittest.TestCase):
    def execute(self, wrong=False, repair_wrong=False, timeout=False):
        calls, clients = [], []
        candidate = {}

        class FakeModel:
            def __init__(self, **kwargs):
                def create(**kw):
                    calls.append(kw)
                    if timeout and len(calls) == 3:
                        raise TimeoutError()
                    return SimpleNamespace(model=MODEL, usage=SimpleNamespace(prompt_tokens=100,completion_tokens=20),
                        choices=[SimpleNamespace(finish_reason='stop',message=SimpleNamespace(content=json.dumps(candidate)))])
                self.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)), closed=False)
                def close(): self.client.closed = True
                self.client.close = close
                clients.append(self.client)

        class FakeAgent:
            def __init__(self, **kwargs):
                self.model=kwargs['model']; self.tool_trace=[]
            def run(self, question, reset):
                self.model.client.chat.completions.create(model=MODEL)
                p=query_metrics_payload(['disbursed_amount'],YEAR,['organization'],{})
                rows=sorted(p['rows'],key=lambda r:r['value'],reverse=True)
                self.tool_trace.append({'tool':'query_metrics','status':'ok','evidence_id':p['evidence_id']})
                self.model.client.chat.completions.create(model=MODEL)
                self.tool_trace.append({'tool':'final_answer'})
                claim={'kind':'derived','metric':'participacion','unit':'ratio','operation':'share',
                       'value': rows[0]['value']/sum(r['value'] for r in rows),
                       'operands':[{'evidence_id':p['evidence_id'],'row_key':r['row_key']} for r in rows]}
                candidate.update(status='complete',summary='Concentración.',limitations=['Datos sintéticos.'],
                    insights=[{'finding':'Mayor participación.','interpretation':'Descriptivo.','claims':[claim]}])
                if repair_wrong: claim['value']=0.584
                raw=json.dumps(candidate)
                if wrong:
                    import copy
                    c=copy.deepcopy(candidate); c['insights'][0]['claims'][0]['value']=0.584; raw=json.dumps(c)
                return SimpleNamespace(output=raw,state='success')

        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(module,'OpenAIModel',FakeModel), \
             patch.object(module,'SessionAgent',FakeAgent), \
             patch.object(module,'load_settings',return_value=SimpleNamespace(model_id=MODEL,api_key='mock')), \
             patch.object(module,'version',return_value='mock'):
            result=module.run_agent(QUESTION,period=YEAR,ledger_path=Path(tmp)/'budget.sqlite')
        self.assertTrue(clients[0].closed)
        return result,calls

    def test_valid_first_attempt(self):
        r,calls=self.execute(); self.assertTrue(r['verified']); self.assertEqual(len(calls),2)
        self.assertEqual(r['status'],'claims_verified'); self.assertEqual(r['recovery']['model_calls'],0)

    def test_repair_once(self):
        r,calls=self.execute(wrong=True); self.assertTrue(r['verified']); self.assertEqual(len(calls),3)
        self.assertEqual(r['recovery']['outcome'],'recovered'); self.assertNotIn('tools',calls[-1]); self.assertEqual(r['usage']['model_calls'],3)
        self.assertEqual(len(r['audit_attempts']),2)

    def test_failed_repair(self):
        r,calls=self.execute(wrong=True,repair_wrong=True); self.assertFalse(r['verified']); self.assertEqual(len(calls),3)
        self.assertEqual(r['status'],'verification_failed'); self.assertIsNone(r['decision_brief'])

    def test_timeout_repair(self):
        r,calls=self.execute(wrong=True,timeout=True); self.assertFalse(r['verified']); self.assertEqual(len(calls),3)
        self.assertEqual(r['status'],'error'); self.assertGreater(r['usage']['uncertain_reserve_usd'],0)
