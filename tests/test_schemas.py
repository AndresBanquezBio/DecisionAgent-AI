import json
import unittest

from pydantic import ValidationError

from src.decision_agent.schemas import (
    DecisionBrief,
    attach_decision_brief,
    brief_instructions,
    parse_candidate,
)

EID = 'ev_0123456789abcdef'
REF = {'evidence_id': EID, 'row_key': 'disbursed_amount|organization=ORG_A'}
REF2 = {'evidence_id': EID, 'row_key': 'disbursed_amount|organization=ORG_B'}


def candidate():
    return {'status': 'complete', 'summary': 'Concentración de desembolsos.',
            'insights': [{'finding': 'ORG_A concentra el mayor importe.',
                          'claims': [{'kind': 'direct', 'metric': 'disbursed_amount',
                                      'value': 1523219000, 'unit': 'COP', 'ref': REF.copy(),
                                      'period': {'start': '2026-01-01', 'end': '2027-01-01'}}],
                          'interpretation': 'Revisar la distribución sin inferir inequidad.',
                          'recommendation': {'action': 'Revisar criterios de asignación.', 'priority': 'medium'}}],
            'limitations': ['Datos sintéticos.']}


def envelope(data, status='unverified', evidence=True):
    return {'run_id': 'run_test', 'stakeholder': 'direction', 'status': status,
            'answer': json.dumps(data), 'evidence': {EID: {'result': {'rows': []}}} if evidence else {},
            'usage': {'model_calls': 2}, 'tool_trace': [], 'verified': False}


class TestSchemas(unittest.TestCase):
    def test_valid_direct(self):
        c = parse_candidate(json.dumps(candidate()))
        self.assertEqual(c.insights[0].claims[0].value, 1523219000)

    def test_valid_share(self):
        c = candidate()
        c['insights'][0]['claims'].append({'kind': 'derived', 'metric': 'disbursement_share',
            'operation': 'share', 'value': .58, 'unit': 'ratio', 'operands': [REF, REF2]})
        self.assertEqual(parse_candidate(json.dumps(c)).insights[0].claims[1].operation, 'share')

    def test_bad_numeric(self):
        for v in ('1523219000', True, None, float('nan'), float('inf')):
            with self.subTest(v=v):
                c = candidate(); c['insights'][0]['claims'][0]['value'] = v
                with self.assertRaises(ValueError): parse_candidate(json.dumps(c))

    def test_duplicate_json_key(self):
        with self.assertRaises(ValueError): parse_candidate('{"status":"complete","status":"partial"}')

    def test_no_free_text_or_fence(self):
        for s in ('respuesta', '```json\n' + json.dumps(candidate()) + '\n```', '[]'):
            with self.assertRaises(ValueError): parse_candidate(s)

    def test_metadata_forgery(self):
        for k,v in [('verified',True),('run_id','x'),('stakeholder','treasury'),('verification_status','numeric_verified')]:
            c = candidate(); c[k]=v
            with self.assertRaises(ValidationError): parse_candidate(json.dumps(c))

    def test_invalid_period(self):
        c=candidate(); c['insights'][0]['claims'][0]['period']['end']='2025-01-01'
        with self.assertRaises(ValidationError): parse_candidate(json.dumps(c))

    def test_bad_ref(self):
        c=candidate(); c['insights'][0]['claims'][0]['ref']['evidence_id']='fake'
        with self.assertRaises(ValidationError): parse_candidate(json.dumps(c))

    def test_sample_size(self):
        c=candidate(); claim=c['insights'][0]['claims'][0]; claim['ref']['field']='sample_size'; claim['unit']='count'; claim['value']=12
        self.assertEqual(parse_candidate(json.dumps(c)).insights[0].claims[0].value,12)
        claim['value']=12.5
        with self.assertRaises(ValidationError): parse_candidate(json.dumps(c))

    def test_bad_operands(self):
        for op,refs,unit in [('share',[REF,REF],'ratio'),('ratio',[REF,REF2],'COP'),('difference',[REF,REF2,dict(REF2,row_key='c')],'COP')]:
            c=candidate(); c['insights'][0]['claims']=[{'kind':'derived','metric':'x','operation':op,'value':1,'unit':unit,'operands':refs}]
            with self.assertRaises(ValidationError): parse_candidate(json.dumps(c))

    def test_empty_complete(self):
        c=candidate(); c['insights']=[]
        with self.assertRaises(ValidationError): parse_candidate(json.dumps(c))
        c=candidate(); c['insights'][0]['claims']=[]
        with self.assertRaises(ValidationError): parse_candidate(json.dumps(c))

    def test_abstention_with_status_observation(self):
        c={'status':'insufficient_evidence','summary':'Muestra insuficiente.','insights':[{'finding':'No se pudo clasificar.','interpretation':'No implica ausencia de anomalías.','observations':[{'evidence_id':EID,'assertion':'insufficient_data'}]}],'limitations':['Muestra insuficiente.']}
        out=attach_decision_brief(envelope(c)); self.assertTrue(out['format_valid']); self.assertEqual(out['status'],'insufficient_evidence')
        c['insights'][0]['observations'][0]['assertion']='is_anomaly'
        c['insights'][0]['observations'][0]['row_key']='approved_amount|month=2026-12'
        with self.assertRaises(ValidationError): parse_candidate(json.dumps(c))

    def test_observation_location(self):
        c=candidate(); c['insights'][0]['observations']=[{'evidence_id':EID,'assertion':'is_anomaly'}]
        with self.assertRaises(ValidationError): parse_candidate(json.dumps(c))

    def test_envelope_trusted_metadata(self):
        original=envelope(candidate()); out=attach_decision_brief(original)
        self.assertTrue(out['format_valid']); self.assertFalse(out['verified']); self.assertEqual(out['status'],'unverified')
        b=DecisionBrief.model_validate(out['decision_brief']); self.assertEqual(b.run_id,'run_test'); self.assertEqual(b.stakeholder,'direction')
        self.assertEqual(out['usage'],original['usage']); self.assertEqual(out['evidence'],original['evidence']); self.assertNotIn('decision_brief',original)
        self.assertIn('1523219000',out['answer'])

    def test_invalid_output_quarantined(self):
        original=envelope(candidate()); original['answer']='not JSON'; out=attach_decision_brief(original)
        self.assertFalse(out['format_valid']); self.assertIsNone(out['answer']); self.assertIsNone(out['decision_brief']); self.assertEqual(out['status'],'invalid_format'); self.assertEqual(out['raw_candidate'],'not JSON')

    def test_preserve_safety_status(self):
        for status in ('budget_exceeded','error','insufficient_evidence','partial'):
            original=envelope(candidate(),status=status); out=attach_decision_brief(original)
            self.assertEqual(out['status'],status); self.assertIsNone(out['decision_brief']); self.assertIsNone(out['format_valid'])
            if status=='partial': self.assertIsNone(out['answer'])

    def test_no_evidence(self):
        out=attach_decision_brief(envelope(candidate(),status='no_numeric_evidence',evidence=False)); self.assertEqual(out['status'],'invalid_format')
        c={'status':'insufficient_evidence','summary':'No hay evidencia.','insights':[],'limitations':['Sin datos autorizados.']}
        out=attach_decision_brief(envelope(c,status='no_numeric_evidence',evidence=False)); self.assertTrue(out['format_valid']); self.assertEqual(out['status'],'insufficient_evidence')

    def test_valid_format_not_verification(self):
        c=candidate(); c['insights'][0]['claims'][0]['value']=1
        out=attach_decision_brief(envelope(c)); self.assertTrue(out['format_valid']); self.assertFalse(out['verified'])
        self.assertIn('final_answer',brief_instructions())

if __name__ == '__main__': unittest.main()
