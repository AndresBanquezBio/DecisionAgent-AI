import json
import sqlite3
import unittest
from contextlib import closing
from unittest.mock import patch

from src.decision_agent.analytics import (
    _change,
    analyze_trends_payload,
    detect_anomalies_payload,
)
from src.decision_agent.metrics import DB_PATH, AccessScope, analysis_session

YEAR = {'start':'2026-01-01','end':'2027-01-01'}
H1 = {'start':'2026-01-01','end':'2026-07-01'}
H2 = {'start':'2026-07-01','end':'2027-01-01'}

class AnalyticsTests(unittest.TestCase):
    def sql(self, sql, args=()):
        with closing(sqlite3.connect(DB_PATH.resolve().as_uri()+'?mode=ro', uri=True)) as conn:
            return conn.execute(sql,args).fetchall()

    def test_trends_semester_weighted_mean(self):
        with analysis_session():
            r = analyze_trends_payload('approval_time_days',YEAR,'semester',{})
        self.assertEqual(r['status'],'ok')
        expected = [self.sql("SELECT AVG(julianday(decided_at)-julianday(submitted_at)) FROM requests WHERE status='approved' AND decided_at>=? AND decided_at<?",(p['start'],p['end']))[0][0] for p in (H1,H2)]
        for a,b in zip(r['rows'],expected): self.assertAlmostEqual(a['value'],b,places=7)
        self.assertAlmostEqual(r['comparison']['relative_change'],(expected[1]-expected[0])/expected[0],places=7)

    def test_explicit_comparison(self):
        with analysis_session():
            r = analyze_trends_payload('inflow_amount',H2,'month',{'source':'F02'},H1)
        self.assertEqual(r['status'],'ok')
        self.assertEqual(r['comparison']['baseline']['value'],532998000)
        self.assertEqual(r['comparison']['current']['value'],228211000)
        self.assertEqual(r['comparison']['absolute_change'],-304787000)
        self.assertEqual(len(r['rows']),6)

    def test_quarter_snapshots(self):
        with analysis_session():
            r = analyze_trends_payload('cash_balance',YEAR,'quarter',{})
        self.assertEqual([a['bucket'] for a in r['rows']],['2026-Q1','2026-Q2','2026-Q3','2026-Q4'])
        self.assertEqual(r['rows'][-1]['value'],885780000)
        self.assertEqual(r['rows'][1]['value'],827178000)

    def test_partial_period_abstention(self):
        p={'start':'2026-01-10','end':'2026-11-20'}
        with analysis_session():
            r = analyze_trends_payload('disbursed_amount',p,'month',{})
            a = detect_anomalies_payload('disbursed_amount',p,['month'],{})
        self.assertEqual(r['status'],'insufficient_data'); self.assertIsNone(r['comparison'])
        self.assertEqual(a['reason'],'partial_months'); self.assertIsNone(a['anomaly_count'])

    def test_zero_baseline_and_ratio(self):
        old={'value':0}; new={'value':0.25}
        r, derived = _change('rejection_rate',old,new)
        self.assertIsNone(r['relative_change']); self.assertEqual(r['percentage_point_change'],25)
        self.assertEqual(derived[-1]['value'],25)
        self.assertEqual(_change('rejection_rate',{'value':None},new),(None,[]))

    def test_iqr_independent(self):
        with analysis_session():
            r = detect_anomalies_payload('approved_amount',YEAR,['month'],{})
        expected = self.sql("SELECT substr(decided_at,1,7), SUM(approved_amount_cop) FROM requests WHERE status='approved' GROUP BY 1 ORDER BY 1")
        self.assertEqual([(a['month'],a['value']) for a in r['rows']],expected)
        vals=sorted(x[1] for x in expected)
        def percentile(p):
            i=p*(len(vals)-1); lo=int(i); return vals[lo]+(i-lo)*(vals[min(lo+1,len(vals)-1)]-vals[lo])
        q1,q3=percentile(.25),percentile(.75)
        self.assertEqual(r['thresholds']['q1'],q1); self.assertEqual(r['thresholds']['q3'],q3)
        lower,upper=q1-1.5*(q3-q1),q3+1.5*(q3-q1)
        self.assertEqual([a['month'] for a in r['rows'] if a['is_anomaly']],[m for m,v in expected if v<lower or v>upper])
        self.assertEqual(r['anomaly_count'],1)

    def test_small_sample_and_no_data(self):
        with analysis_session():
            r=detect_anomalies_payload('approved_amount',YEAR,['organization'],{})
            a=detect_anomalies_payload('rejection_rate',{'start':'2026-01-01','end':'2026-01-02'},['month'],{})
        self.assertEqual(r['reason'],'fewer_than_8_observations'); self.assertIsNone(r['anomaly_count'])
        self.assertTrue(all(x['is_anomaly'] is None for x in r['rows']))
        self.assertEqual(a['status'],'no_data')

    def test_zero_iqr(self):
        # Controlled payload isolates the statistical rule without changing the DB.
        rows=[{'value':5,'row_key':str(i),'period':{'start':f'2026-{i:02d}-01','end':f'2026-{i+1:02d}-01'}} for i in range(1,9)]
        base={'status':'ok','rows':rows,'truncated':False,'total_rows':len(rows),'warnings':[], 'dataset_version':'fixture','evidence_id':'fixture'}
        with analysis_session(), patch('src.decision_agent.analytics._query',return_value=base):
            r=detect_anomalies_payload('approved_amount',YEAR,['month'],{})
        self.assertEqual(r['reason'],'zero_iqr'); self.assertIsNone(r['anomaly_count'])

    def test_permissions_and_validation(self):
        self.assertEqual(analyze_trends_payload('approved_amount',YEAR,'month',{})['status'],'forbidden')
        with analysis_session(AccessScope(organizations=('ORG_A',))):
            self.assertEqual(detect_anomalies_payload('approved_amount',YEAR,['month'],{'organization':'ORG_B'})['status'],'forbidden')
            self.assertEqual(analyze_trends_payload('cash_balance',YEAR,'month',{})['status'],'forbidden')
            self.assertEqual(analyze_trends_payload('approved_amount',YEAR,'week',{})['status'],'invalid_arguments')
            self.assertEqual(detect_anomalies_payload('approved_amount',YEAR,['month','organization'],{})['status'],'invalid_arguments')
            self.assertEqual(analyze_trends_payload('approved_amount',YEAR,'month',{}, {'start':'2025-01-01','end':'2026-01-01'})['status'],'invalid_arguments')

    def test_evidence(self):
        with analysis_session() as s:
            r=analyze_trends_payload('approval_time_days',YEAR,'semester',{})
            a=detect_anomalies_payload('approved_amount',YEAR,['month'],{})
            for x in (r,a):
                self.assertEqual(x['run_id'],s.run_id)
                self.assertTrue(all(e in s.evidence for e in x['parent_evidence_ids']))
                json.dumps(x,allow_nan=False)
                original=x['rows'][0]['value']; x['rows'][0]['value']=0
                self.assertEqual(s.evidence[x['evidence_id']]['result']['rows'][0]['value'],original)

    def test_native_tools(self):
        try:
            from smolagents import Tool
        except ImportError:
            self.skipTest('smolagents not installed')
        from src.decision_agent.tools import analyze_trends, detect_anomalies
        for t in (analyze_trends,detect_anomalies): self.assertIsInstance(t,Tool)
        with analysis_session():
            self.assertEqual(json.loads(analyze_trends(metric='approval_time_days',period=YEAR,granularity='semester',filters={}))['status'],'ok')
            self.assertEqual(json.loads(detect_anomalies(metric='approved_amount',period=YEAR,group_by=['month'],filters={}))['anomaly_count'],1)

if __name__=='__main__': unittest.main()
