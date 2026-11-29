import json
import sqlite3
import unittest
from contextlib import closing

from src.decision_agent.metrics import (
    DB_PATH,
    AccessScope,
    analysis_session,
    query_metrics_payload,
)

YEAR = {'start':'2026-01-01','end':'2027-01-01'}
H1 = {'start':'2026-01-01','end':'2026-07-01'}

class MetricsTests(unittest.TestCase):
    def q(self, metrics, period=YEAR, group=None, filters=None, limit=20):
        with analysis_session():
            return query_metrics_payload(metrics, period, group or [], filters or {}, limit)

    def sql(self, statement, params=()):
        with closing(sqlite3.connect(DB_PATH.resolve().as_uri()+'?mode=ro',uri=True)) as conn:
            return conn.execute(statement, params).fetchall()

    def test_all_eight_against_independent_sql(self):
        queries = {
            'requested_amount': 'SELECT SUM(requested_amount_cop) FROM requests WHERE submitted_at IS NOT NULL',
            'approved_amount': "SELECT SUM(approved_amount_cop) FROM requests WHERE status='approved'",
            'disbursed_amount': 'SELECT SUM(amount_cop) FROM disbursements',
            'inflow_amount': 'SELECT SUM(amount_cop) FROM inflows',
            'cash_balance': 'SELECT (SELECT SUM(opening_balance_cop) FROM funding_sources)+(SELECT SUM(amount_cop) FROM inflows)-(SELECT SUM(amount_cop) FROM disbursements)',
            'pending_disbursement': "SELECT (SELECT SUM(approved_amount_cop) FROM requests WHERE status='approved')-(SELECT SUM(amount_cop) FROM disbursements)",
            'approval_time_days': "SELECT AVG(julianday(decided_at)-julianday(submitted_at)) FROM requests WHERE status='approved'",
            'rejection_rate': "SELECT 1.0*SUM(status='rejected')/COUNT(*) FROM requests WHERE status IN ('approved','rejected')",
        }
        for metric, sql in queries.items():
            with self.subTest(metric=metric):
                r = self.q([metric]); self.assertEqual(r['status'],'ok')
                self.assertAlmostEqual(r['rows'][0]['value'],self.sql(sql)[0][0],places=7)

    def test_disbursements_by_org(self):
        result = self.q(['disbursed_amount'],group=['organization'])
        expected = dict(self.sql('SELECT r.org_id,SUM(d.amount_cop) FROM disbursements d JOIN requests r ON r.id=d.request_id GROUP BY r.org_id'))
        self.assertEqual({r['organization']:r['value'] for r in result['rows']},expected)

    def test_approved_not_duplicated_by_payments(self):
        r = self.q(['approved_amount','disbursed_amount'])['rows']
        self.assertEqual(r[0]['sample_size'],417)
        self.assertEqual(r[1]['sample_size'],421)
        self.assertEqual(r[0]['value'],2891225000)

    def test_pending_at_historical_cutoff(self):
        value = self.q(['pending_disbursement'],H1)['rows'][0]['value']
        sql = "SELECT (SELECT SUM(approved_amount_cop) FROM requests WHERE status='approved' AND decided_at < '2026-07-01')-(SELECT SUM(amount_cop) FROM disbursements WHERE effective_at < '2026-07-01')"
        self.assertEqual(value,self.sql(sql)[0][0])

    def test_cash_snapshot_and_partial_month(self):
        a = self.q(['cash_balance'],{'start':'2026-06-10','end':'2026-06-20'},['month'],{'source':'F02'})['rows'][0]
        b = self.q(['cash_balance'],{'start':'2026-01-01','end':'2026-06-20'},filters={'source':'F02'})['rows'][0]
        self.assertEqual(a['value'],b['value']); self.assertEqual(a['period']['end'],'2026-06-20')
        self.assertEqual(a['month'],'2026-06')
        monthly = self.q(['cash_balance'],group=['month'])['rows']
        self.assertEqual(len(monthly),12)
        self.assertEqual(monthly[-1]['value'],self.q(['cash_balance'])['rows'][0]['value'])

    def test_source_cash(self):
        result = self.q(['cash_balance','pending_disbursement'],group=['source'])
        self.assertEqual({(r['source'],r['metric']):r['value'] for r in result['rows']}[('F02','cash_balance')],49943000)
        self.assertEqual(sum(r['value'] for r in result['rows'] if r['metric']=='cash_balance'),885780000)

    def test_filters_and_time(self):
        r = self.q(['rejection_rate'],H1,filters={'organization':'ORG_B'})['rows'][0]
        self.assertEqual(r['sample_size'],44)
        self.assertAlmostEqual(r['value'],2/44)
        r = self.q(['inflow_amount'],H1,filters={'source':['F02']})['rows'][0]
        self.assertEqual(r['value'],532998000)

    def test_invalid_arguments(self):
        cases = [(['x'],YEAR,[],{},20), (['cash_balance'],YEAR,['organization'],{},20),
                 (['inflow_amount'],YEAR,[],{'organization':'ORG_A'},20),
                 (['approved_amount'],{'start':'2025-01-01','end':'2026-01-01'},[],{},20),
                 (['approved_amount'],YEAR,[],{'source':"F01' OR 1=1"},20),
                 (['approved_amount'],YEAR,[],{},21), (['approved_amount'],YEAR,[],{},True),
                 (['approved_amount'],YEAR,['month','month'],{},20)]
        with analysis_session():
            for args in cases:
                self.assertEqual(query_metrics_payload(*args)['status'],'invalid_arguments')

    def test_truncation(self):
        r = self.q(['approved_amount'],group=['organization','month'])
        self.assertTrue(r['truncated']); self.assertEqual(len(r['rows']),20); self.assertEqual(r['total_rows'],48)

    def test_empty_observations_not_zero(self):
        r = self.q(['rejection_rate'],{'start':'2026-01-01','end':'2026-01-02'})
        self.assertEqual(r['status'],'no_data'); self.assertIsNone(r['rows'][0]['value']); self.assertEqual(r['rows'][0]['sample_size'],0)

    def test_access_scope(self):
        with analysis_session(AccessScope(organizations=('ORG_A',),sources=('F01',))):
            r = query_metrics_payload(['approved_amount'],YEAR,['organization','source'],{})
            self.assertEqual([(x['organization'],x['source']) for x in r['rows']],[('ORG_A','F01')])
            self.assertEqual(query_metrics_payload(['approved_amount'],YEAR,[],{'organization':'ORG_B'})['status'],'forbidden')
            self.assertEqual(query_metrics_payload(['cash_balance'],YEAR,[],{})['status'],'forbidden')
        self.assertEqual(query_metrics_payload(['approved_amount'],YEAR,[],{})['status'],'forbidden')

    def test_evidence_isolation_and_copy(self):
        with analysis_session() as a:
            r = query_metrics_payload(['approved_amount'],YEAR,[],{})
            key = r['evidence_id']; r['rows'][0]['value']=0
            self.assertEqual(a.evidence[key]['result']['rows'][0]['value'],2891225000)
            with analysis_session() as b:
                self.assertNotIn(key,b.evidence)
                self.assertNotEqual(a.run_id,b.run_id)

    def test_native_tool(self):
        try:
            from smolagents import Tool
        except ImportError:
            self.skipTest('smolagents not installed')
        from src.decision_agent.tools import query_metrics
        self.assertIsInstance(query_metrics,Tool)
        with analysis_session():
            r = json.loads(query_metrics(metrics=['cash_balance'],period=YEAR,group_by=[],filters={'source':'F02'}))
        self.assertEqual(r['rows'][0]['value'],49943000)

if __name__=='__main__': unittest.main()
