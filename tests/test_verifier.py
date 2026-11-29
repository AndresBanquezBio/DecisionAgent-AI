"""Offline regressions using actual tool payloads from the synthetic SQLite dataset."""
import copy
import json
import unittest

from src.decision_agent import metrics
from src.decision_agent.analytics import (
    analyze_trends_payload,
    detect_anomalies_payload,
)
from src.decision_agent.metrics import (
    AccessScope,
    analysis_session,
    query_metrics_payload,
)
from src.decision_agent.schemas import attach_decision_brief
from src.decision_agent.verifier import verify_result

YEAR = {'start':'2026-01-01','end':'2027-01-01'}
H1 = {'start':'2026-01-01','end':'2026-07-01'}
H2 = {'start':'2026-07-01','end':'2027-01-01'}
Q1 = '¿Qué fuente tiene menor cobertura de compromisos al cierre de 2026? Explica las cifras.'
Q2 = '¿Qué organización concentra la mayor proporción de desembolsos durante 2026?'
Q3 = '¿Cómo cambió el tiempo promedio de aprobación entre el primer y segundo semestre de 2026?'
Q4 = '¿Existe algún mes con un importe aprobado estadísticamente atípico durante 2026?'
Q5 = 'Detecta valores atípicos entre las cuatro organizaciones según su importe aprobado anual utilizando IQR.'
GENERIC = 'Describe los datos.'


def ref(p, row, field='value'):
    return {'evidence_id':p['evidence_id'],'row_key':row['row_key'],'field':field}


def direct(p, row, **kwargs):
    return {'kind':'direct','metric':row['metric'],'value':row['value'],'unit':row['unit'],
            'ref':ref(p,row), **kwargs}


def derived(p, rows, operation, value, unit='ratio'):
    return {'kind':'derived','metric':'derived_metric','operation':operation,'value':value,
            'unit':unit,'operands':[ref(p,r) for r in rows]}


def wrap(session, claims=None, obs=None, status='complete'):
    candidate = {'status':status,'summary':'Respuesta de prueba.',
                 'insights':[{'finding':'Hallazgo.','interpretation':'Descriptivo.',
                              'claims':claims or [],'observations':obs or []}],
                 'limitations':['Datos sintéticos.']}
    return attach_decision_brief({'run_id':session.run_id,'stakeholder':'direction','status':'unverified',
            'answer':json.dumps(candidate),'evidence':copy.deepcopy(session.evidence), 'usage':{},'tool_trace':[]})


class VerifierTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not metrics.DB_PATH.exists() or not metrics.MANIFEST.exists():
            raise RuntimeError('Generate the default synthetic dataset before verifier regressions.')

    def setUp(self):
        self.scope = AccessScope()
        self.cm = analysis_session(self.scope)
        self.session = self.cm.__enter__()
        self.addCleanup(self.cm.__exit__, None,None,None)

    def check(self, claims=None, obs=None, status='complete', question=GENERIC, expected='claims_verified'):
        result = wrap(self.session, claims,obs,status)
        report = verify_result(result,question=question,scope=self.scope,expected_period=YEAR if question != GENERIC else None)
        self.assertEqual(report['status'],expected,report)
        return report

    def groups(self, **kwargs):
        return query_metrics_payload(['disbursed_amount'],YEAR,['organization'],{},**kwargs)

    def test_dev002_correct_rounded_share(self):
        p=self.groups(); rows=p['rows']
        self.assertEqual([r['value'] for r in rows],[1523219000,471724000,371651000,236575000])
        report=self.check([derived(p,rows,'share',.585),direct(p,rows[0])],question=Q2)
        self.assertAlmostEqual(report['checks'][0]['expected'],1523219000/2603169000)
        self.assertFalse(report['prose_verified'])

    def test_dev002_old_ratio(self):
        p=self.groups(); self.check([derived(p,p['rows'],'share',.584)],question=Q2,expected='failed')

    def test_dev002_bad_total(self):
        p=self.groups(); self.check([derived(p,p['rows'],'sum',2607169000,'COP')],expected='failed')

    def test_dev002_missing_share(self):
        p=self.groups(); r=self.check([direct(p,row) for row in p['rows']],question=Q2,expected='failed')
        self.assertEqual(r['checks'][-1]['code'],'missing_share_claim')

    def test_dev002_wrong_winner(self):
        p=self.groups(); rows=p['rows'][1:]+p['rows'][:1]
        v=rows[0]['value']/sum(r['value'] for r in rows)
        self.check([derived(p,rows,'share',v)],question=Q2,expected='failed')

    def test_subset_denominator(self):
        p=self.groups(); rows=p['rows'][:2]; v=rows[0]['value']/sum(r['value'] for r in rows)
        self.check([derived(p,rows,'share',v)],expected='failed')

    def test_truncated_denominator(self):
        p=self.groups(limit=2); rows=p['rows']; v=rows[0]['value']/sum(r['value'] for r in rows)
        self.check([derived(p,rows,'share',v)],expected='failed')

    def test_exact_total_and_extrema(self):
        p=self.groups(); rows=p['rows']
        self.check([derived(p,rows,'sum',2603169000,'COP'),derived(p,rows,'minimum',236575000,'COP'),derived(p,rows,'maximum',1523219000,'COP')])

    def test_dev001_coverage(self):
        p=query_metrics_payload(['commitment_coverage','cash_balance','pending_disbursement'],YEAR,['source'],{})
        rows=[r for r in p['rows'] if r['source']=='F02']
        self.check([direct(p,r) for r in rows],question=Q1)
        a=next(r for r in rows if r['metric']=='cash_balance'); b=next(r for r in rows if r['metric']=='pending_disbursement')
        self.check([derived(p,[a,b],'ratio',.685),derived(p,[b,a],'difference',22973000,'COP')])

    def test_dev001_pending_only(self):
        p=query_metrics_payload(['pending_disbursement'],YEAR,['source'],{})
        self.check([direct(p,p['rows'][0])],question=Q1,expected='failed')

    def test_dev001_wrong_source(self):
        p=query_metrics_payload(['commitment_coverage','cash_balance','pending_disbursement'],YEAR,['source'],{})
        self.check([direct(p,r) for r in p['rows'] if r['source']=='F01'],question=Q1,expected='failed')

    def test_dev003_trend_direct(self):
        p=analyze_trends_payload('approval_time_days',YEAR,'semester',{})
        rows=p['derived_rows']; self.check([direct(p,r) for r in rows],question=Q3)

    def test_dev003_trend_inverted(self):
        p=analyze_trends_payload('approval_time_days',YEAR,'semester',{})
        claim=direct(p,p['derived_rows'][1]); claim['value']=-.3579
        self.check([claim],question=Q3,expected='failed')

    def test_dev003_derived_chronology(self):
        p=analyze_trends_payload('approval_time_days',YEAR,'semester',{}); rows=p['rows']
        self.check([derived(p,[rows[1],rows[0]],'relative_change',.5574)],question=Q3)
        self.check([derived(p,rows,'relative_change',-.3579)],question=Q3,expected='failed')

    def test_explicit_comparison_alias_and_sample_size(self):
        p=analyze_trends_payload('approval_time_days',H2,'month',{},H1)
        row=p['comparison']['baseline']; c=direct(p,row,period=H1)
        n=direct(p,row); n.update(value=row['sample_size'],unit='count',ref=ref(p,row,'sample_size'))
        self.check([c,n,direct(p,p['derived_rows'][0])],question=Q3)

    def test_dev004_iqr_true(self):
        p=detect_anomalies_payload('approved_amount',YEAR,['month'],{})
        row=next(r for r in p['rows'] if r['is_anomaly'])
        self.assertEqual(row['month'],'2026-12')
        self.check([direct(p,row),direct(p,p['derived_rows'][-1])],
            [{'evidence_id':p['evidence_id'],'assertion':'is_anomaly','row_key':row['row_key']}],question=Q4)

    def test_dev004_wrong_flag(self):
        p=detect_anomalies_payload('approved_amount',YEAR,['month'],{})
        row=next(r for r in p['rows'] if r['is_anomaly'] is False)
        self.check(obs=[{'evidence_id':p['evidence_id'],'assertion':'is_anomaly','row_key':row['row_key']}],expected='failed')

    def test_dev005_abstention(self):
        p=detect_anomalies_payload('approved_amount',YEAR,['organization'],{})
        self.assertEqual(p['status'],'insufficient_data')
        self.check(obs=[{'evidence_id':p['evidence_id'],'assertion':'insufficient_data'}],status='insufficient_evidence',question=Q5,expected='abstention_supported')

    def test_dev005_false_negative(self):
        p=detect_anomalies_payload('approved_amount',YEAR,['organization'],{})
        self.check(obs=[{'evidence_id':p['evidence_id'],'assertion':'not_anomaly','row_key':p['rows'][0]['row_key']}],question=Q5,expected='failed')

    def test_dev005_complete_abstention_mismatch(self):
        p=detect_anomalies_payload('approved_amount',YEAR,['organization'],{})
        self.check(obs=[{'evidence_id':p['evidence_id'],'assertion':'insufficient_data'}],question=Q5,expected='failed')

    def test_unknown_evidence_and_row(self):
        p=self.groups(); c=direct(p,p['rows'][0]); c['ref']['evidence_id']='ev_0000000000000000'
        self.check([c],expected='failed'); c['ref']=ref(p,p['rows'][0]); c['ref']['row_key']='unknown'
        self.check([c],expected='failed')

    def test_unit_metric_period(self):
        p=self.groups(); c=direct(p,p['rows'][0]); c['unit']='days'
        self.check([c],expected='failed'); c=direct(p,p['rows'][0]); c['metric']='approved_amount'
        self.check([c],expected='failed'); c=direct(p,p['rows'][0],period=H1)
        self.check([c],expected='failed')

    def test_cross_run_and_scope(self):
        p=self.groups(); result=wrap(self.session,[direct(p,p['rows'][0])])
        report=verify_result(result,question=GENERIC,scope=AccessScope(organizations=('ORG_A',)))
        self.assertEqual(report['status'],'failed'); self.assertEqual(report['checks'][0]['code'],'scope_mismatch')
        result['evidence'][p['evidence_id']]['result']['run_id']='other'
        report=verify_result(result,question=GENERIC,scope=self.scope)
        self.assertEqual(report['checks'][0]['code'],'evidence_identity_mismatch')

    def test_restricted_scope_legitimate(self):
        scope=AccessScope(organizations=('ORG_A','ORG_B'))
        with analysis_session(scope) as s:
            p=self.groups(); rows=p['rows']; val=rows[0]['value']/sum(r['value'] for r in rows)
            r=wrap(s,[derived(p,rows,'share',val)])
        report=verify_result(r,question=Q2,scope=scope,expected_period=YEAR)
        self.assertEqual(report['status'],'claims_verified',report)

    def test_missing_parent(self):
        p=detect_anomalies_payload('approved_amount',YEAR,['month'],{})
        r=wrap(self.session,[direct(p,p['rows'][0])]); del r['evidence'][p['parent_evidence_ids'][0]]
        self.assertEqual(verify_result(r,question=GENERIC,scope=self.scope)['status'],'failed')

    def test_nonadditive_snapshot(self):
        p=query_metrics_payload(['cash_balance'],YEAR,['month'],{})
        self.check([derived(p,p['rows'],'sum',sum(r['value'] for r in p['rows']),'COP')],expected='failed')

    def test_duplicate_logical_operand(self):
        p=self.groups(); p2=self.groups(); c=derived(p,p['rows'][:2],'sum',2*p['rows'][0]['value'],'COP')
        c['operands'][1]=ref(p2,p2['rows'][0]); self.check([c],expected='failed')

    def test_not_applicable_and_no_mutation(self):
        p=self.groups(); r=wrap(self.session,[direct(p,p['rows'][0])]); original=copy.deepcopy(r)
        verify_result(r,question=GENERIC,scope=self.scope); self.assertEqual(r,original)
        r['status']='budget_exceeded'; self.assertEqual(verify_result(r,question=GENERIC,scope=self.scope)['status'],'not_applicable')

    def test_no_evidence_abstention_is_not_verified(self):
        r={'format_valid':True,'status':'insufficient_evidence','run_id':self.session.run_id,'stakeholder':'direction',
            'decision_brief':{'status':'insufficient_evidence','summary':'No hay datos.','insights':[],
                'limitations':['No se pudo consultar.'],'run_id':self.session.run_id,'stakeholder':'direction'},'evidence':{}}
        self.assertEqual(verify_result(r,question=GENERIC,scope=self.scope)['status'],'abstention_unverified')


    def test_numeric_failure_report_has_expected_and_error(self):
        p=self.groups(); r=self.check([derived(p,p['rows'],'sum',2607169000,'COP')],expected='failed')
        check=r['checks'][0]
        self.assertEqual(check['expected'],2603169000)
        self.assertEqual(check['absolute_error'],4000000)

    def test_wrong_task_period(self):
        p=query_metrics_payload(['disbursed_amount'],H2,['organization'],{})
        rows=p['rows']; v=rows[0]['value']/sum(r['value'] for r in rows)
        self.check([derived(p,rows,'share',v)],question=Q2,expected='failed')

    def test_filtered_ranking(self):
        p=query_metrics_payload(['disbursed_amount'],YEAR,['organization'],{'organization':['ORG_A','ORG_B']})
        rows=p['rows']; v=rows[0]['value']/sum(r['value'] for r in rows)
        self.check([derived(p,rows,'share',v)],question=Q2,expected='failed')

    def test_mixed_filters(self):
        p=query_metrics_payload(['approval_time_days'],H2,[],{'organization':'ORG_A'})
        p2=query_metrics_payload(['approval_time_days'],H1,[],{'organization':'ORG_B'})
        c=derived(p,[p['rows'][0],p['rows'][0]],'difference',0,'days'); c['operands'][1]=ref(p2,p2['rows'][0])
        self.check([c],expected='failed')

    def test_parent_cycle_and_serialized_scope(self):
        p=detect_anomalies_payload('approved_amount',YEAR,['month'],{})
        r=wrap(self.session,[direct(p,p['rows'][0])]); r['evidence'][p['evidence_id']]['result']['parent_evidence_ids']=[p['evidence_id']]
        self.assertEqual(verify_result(r,question=GENERIC,scope=self.scope)['checks'][0]['code'],'invalid_parent_chain')
        r=wrap(self.session,[direct(p,p['rows'][0])]); r['evidence'][p['evidence_id']]['scope']=str(self.scope)
        self.assertEqual(verify_result(r,question=GENERIC,scope=self.scope)['checks'][0]['code'],'scope_mismatch')

    def test_invalid_format_not_applicable(self):
        self.assertEqual(verify_result({'format_valid':False},question=GENERIC,scope=self.scope)['status'],'not_applicable')


if __name__ == '__main__':
    unittest.main()
