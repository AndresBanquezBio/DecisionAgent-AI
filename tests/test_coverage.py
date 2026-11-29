import unittest

from src.decision_agent.metrics import (
    AccessScope,
    analysis_session,
    query_metrics_payload,
)
from src.decision_agent.semantics import coverage_evidence_missing

YEAR = {'start':'2026-01-01','end':'2027-01-01'}
QUESTION = '¿Qué fuente tiene menor cobertura de compromisos al cierre de 2026?'

class CoverageTests(unittest.TestCase):
    def test_source_ratios(self):
        with analysis_session():
            result = query_metrics_payload(['commitment_coverage','cash_balance','pending_disbursement'],YEAR,['source'],{})
        self.assertEqual(result['status'],'ok')
        rows = {(r['source'],r['metric']):r['value'] for r in result['rows']}
        for source, cash, pending in [('F01',592911000,128721000),('F02',49943000,72916000),('F03',242926000,86419000)]:
            self.assertAlmostEqual(rows[source,'commitment_coverage'], cash/pending)
        self.assertEqual(min(('F01','F02','F03'),key=lambda s:rows[s,'commitment_coverage']), 'F02')

    def test_historical_cutoff(self):
        with analysis_session():
            r=query_metrics_payload(['commitment_coverage','cash_balance','pending_disbursement'],{'start':'2026-06-01','end':'2026-07-01'},['source'],{})
        self.assertEqual(r['status'],'ok')
        rows={(x['source'],x['metric']):x['value'] for x in r['rows']}
        for source in ('F01','F02','F03'):
            cash,pending=rows[source,'cash_balance'],rows[source,'pending_disbursement']
            self.assertEqual(rows[source,'commitment_coverage'],cash/pending if pending else None)

    def test_zero_denominator(self):
        with analysis_session():
            r=query_metrics_payload(['commitment_coverage'],{'start':'2026-01-01','end':'2026-01-02'},[],{})
        self.assertEqual(r['status'],'no_data')
        self.assertIsNone(r['rows'][0]['value'])

    def test_scope(self):
        with analysis_session(AccessScope(organizations=('ORG_A',))):
            self.assertEqual(query_metrics_payload(['commitment_coverage'],YEAR,[],{})['status'],'forbidden')
        with analysis_session():
            self.assertEqual(query_metrics_payload(['commitment_coverage'],YEAR,['organization'],{})['status'],'invalid_arguments')
        with analysis_session(AccessScope(sources=('F02',))):
            r=query_metrics_payload(['commitment_coverage'],YEAR,['source'],{})
            self.assertEqual([x['source'] for x in r['rows']],['F02'])

    def test_gate_regression(self):
        with analysis_session() as session:
            old=query_metrics_payload(['pending_disbursement'],YEAR,['source'],{})
            trace=[{'tool':'query_metrics','status':'ok','evidence_id':old['evidence_id']}]
            self.assertTrue(coverage_evidence_missing(QUESTION,session.evidence,trace))
            self.assertFalse(coverage_evidence_missing('¿Cuánto está pendiente?',session.evidence,trace))
            new=query_metrics_payload(['commitment_coverage'],YEAR,['source'],{})
            self.assertTrue(coverage_evidence_missing(QUESTION,session.evidence,trace))
            trace.append({'tool':'query_metrics','status':'ok','evidence_id':new['evidence_id']})
            self.assertFalse(coverage_evidence_missing(QUESTION,session.evidence,trace))

    def test_gate_truncated(self):
        with analysis_session() as session:
            r=query_metrics_payload(['commitment_coverage'],YEAR,['source'],{},limit=1)
            self.assertTrue(coverage_evidence_missing(QUESTION,session.evidence,[{'status':'ok','evidence_id':r['evidence_id']}]))
