import argparse
import csv
import hashlib
import json
import math
import random
import sqlite3
from collections import defaultdict, Counter
from datetime import date, datetime, timedelta
from pathlib import Path

START = datetime(2026, 1, 1)
END = datetime(2027, 1, 1)  # año simulado, no observaciones reales
ORGS = [('ORG_A', 'Consorcio A'), ('ORG_B', 'Empresa B'),
        ('ORG_C', 'Consorcio C'), ('ORG_D', 'Empresa D')]
SOURCES = [('F01', 'Fuente A', 65_000_000), ('F02', 'Fuente B', 35_000_000),
           ('F03', 'Fuente C', 45_000_000)]
SCHEMA = '''
CREATE TABLE organizations (id TEXT PRIMARY KEY, alias TEXT NOT NULL);
CREATE TABLE funding_sources (id TEXT PRIMARY KEY, alias TEXT NOT NULL,
 opening_balance_cop INTEGER NOT NULL CHECK(opening_balance_cop>=0));
CREATE TABLE requests (id TEXT PRIMARY KEY, org_id TEXT NOT NULL REFERENCES organizations(id),
 source_id TEXT NOT NULL REFERENCES funding_sources(id), created_at TEXT NOT NULL,
 submitted_at TEXT, decided_at TEXT,
 status TEXT NOT NULL CHECK(status IN ('draft','pending','approved','rejected')),
 requested_amount_cop INTEGER NOT NULL CHECK(requested_amount_cop>0),
 approved_amount_cop INTEGER NOT NULL CHECK(approved_amount_cop>=0 AND approved_amount_cop<=requested_amount_cop),
 revision_count INTEGER NOT NULL CHECK(revision_count>=0),
 CHECK(submitted_at IS NULL OR submitted_at>=created_at),
 CHECK(decided_at IS NULL OR decided_at>=submitted_at),
 CHECK((status='draft' AND submitted_at IS NULL AND decided_at IS NULL AND approved_amount_cop=0)
 OR (status='pending' AND submitted_at IS NOT NULL AND decided_at IS NULL AND approved_amount_cop=0)
 OR (status='rejected' AND submitted_at IS NOT NULL AND decided_at IS NOT NULL AND approved_amount_cop=0)
 OR (status='approved' AND submitted_at IS NOT NULL AND decided_at IS NOT NULL AND approved_amount_cop>0)));
CREATE TABLE inflows (id TEXT PRIMARY KEY, source_id TEXT NOT NULL REFERENCES funding_sources(id),
 amount_cop INTEGER NOT NULL CHECK(amount_cop>0), effective_at TEXT NOT NULL);
CREATE TABLE disbursements (id TEXT PRIMARY KEY, request_id TEXT NOT NULL REFERENCES requests(id),
 amount_cop INTEGER NOT NULL CHECK(amount_cop>0), effective_at TEXT NOT NULL, unique_reference TEXT NOT NULL UNIQUE);
CREATE INDEX idx_requests_org ON requests(org_id);
CREATE INDEX idx_requests_source ON requests(source_id);
CREATE INDEX idx_disbursements_request ON disbursements(request_id);
'''
TABLES = ['organizations','funding_sources','requests','inflows','disbursements']

def iso(value):
    return value.isoformat(sep=' ', timespec='seconds') if value is not None else None

def money(value):
    return max(10_000, round(value / 1000) * 1000)

def simulate(n=500, seed=42):
    """Generate requests first, then process cash events in chronological order."""
    rng = random.Random(seed)
    requests, inflows, payments = [], [], []
    events = []
    # Monthly cash receipts: source B has a sustained reduction in the second half.
    for month in range(1, 13):
        for j, (source, _, _) in enumerate(SOURCES):
            baseline = [145e6, 85e6, 75e6][j] * n / 500
            factor = .43 if source == 'F02' and month >= 7 else 1.0
            amount = money(baseline * factor * rng.uniform(.88, 1.12))
            when = datetime(2026, month, rng.randint(1, 3), 8)
            row = (f'IN{len(inflows)+1:04}', source, amount, iso(when))
            inflows.append(row)
            events.append((when, 0, row))
    # Non-uniform volumes by organization, and modest monthly seasonality.
    for i in range(n):
        org = rng.choices([x[0] for x in ORGS], [40, 25, 20, 15])[0]
        month = rng.choices(range(1, 13), [7,8,8,8,8,9,9,10,10,10,11,12])[0]
        first = datetime(2026, month, 1)
        next_month = datetime(2026+(month==12), month%12+1, 1)
        created = first + timedelta(days=rng.randrange((next_month-first).days), hours=rng.randint(8,17))
        source = rng.choices(['F01','F02','F03'], {'ORG_A':[.7,.15,.15], 'ORG_B':[.15,.7,.15], 'ORG_C':[.3,.2,.5], 'ORG_D':[.3,.2,.5]}[org])[0]
        median = {'ORG_A':7.5e6,'ORG_B':4.5e6,'ORG_C':3.5e6,'ORG_D':2.8e6}[org]
        requested = money(min(65e6, max(150_000, rng.lognormvariate(math.log(median), .75))))
        rid = f'REQ{i+1:04}'
        submitted = created + timedelta(hours=rng.randint(2,40))
        decided = None
        approved = 0
        revisions = 0
        status = 'draft'
        if submitted < END and rng.random() >= .035:
            status = 'pending'
            # More revisions and longer review in the second half.
            revisions = rng.choices([0,1,2,3], [65,24,9,2] if month<=6 else [49,32,15,4])[0]
            base_days = {'ORG_A':2.2,'ORG_B':3.4,'ORG_C':2.6,'ORG_D':1.9}[org]
            delay = rng.gammavariate(2.5, base_days/2.5) * (1+.12*(month-1)) + .55*revisions
            if rng.random() < .025: delay += rng.uniform(12,22)
            candidate = submitted + timedelta(hours=max(1, round(delay*24)))
            if candidate < END and rng.random() >= .025:
                decided = candidate
                rejection_probability = .06 + (.17 if org=='ORG_B' and month>=7 else .03 if month>=7 else 0) + .025*revisions
                if rng.random() < rejection_probability:
                    status = 'rejected'
                else:
                    status = 'approved'
                    approved = min(requested, money(requested * (rng.uniform(.75,.98) if rng.random()<.13 else 1)))
                    if rng.random() >= .09:
                        payment_date = decided + timedelta(days=rng.randint(1,12), hours=rng.randint(0,6))
                        partial = rng.random() < .20
                        first_payment = min(approved, money(approved*rng.uniform(.35,.75))) if partial else approved
                        events.append((payment_date, 1, (rid,source,first_payment)))
                        if partial and approved>first_payment and rng.random()<.72:
                            events.append((payment_date+timedelta(days=rng.randint(5,25)), 1, (rid,source,approved-first_payment)))
        else:
            submitted = None
        requests.append((rid,org,source,iso(created),iso(submitted),iso(decided),status,requested,approved,revisions))
    # Cash ledger: payments wait if source does not have funds. No fictional overdrafts.
    balance = {s: money(b*n/500) for s,_,b in SOURCES}
    sources = [(s,a,balance[s]) for s,a,_ in SOURCES]
    waiting = defaultdict(list)
    def pay(when, rid, source, amount):
        if balance[source] < amount:
            return False
        balance[source] -= amount
        idx = len(payments)+1
        payments.append((f'PAY{idx:04}',rid,amount,iso(when),f'REF{idx:06}'))
        return True
    for when, kind, row in sorted(events, key=lambda x:(x[0],x[1],x[2][0])):
        if when>=END: continue
        if kind==0:
            _,source,amount,_ = row
            balance[source]+=amount
            remaining=[]
            for rid, amt in waiting[source]:
                if not pay(when,rid,source,amt): remaining.append((rid,amt))
            waiting[source]=remaining
        else:
            rid,source,amount=row
            if not pay(when,rid,source,amount): waiting[source].append((rid,amount))
    return dict(zip(TABLES, [ORGS,sources,requests,inflows,payments]))

def validate(db):
    """Independent SQL integrity checks; raises on any failed check."""
    checks = {
        'sqlite_integrity': db.execute('PRAGMA integrity_check').fetchone()[0]=='ok',
        'foreign_keys': not db.execute('PRAGMA foreign_key_check').fetchall(),
        'payment_after_approval': not db.execute("SELECT d.id FROM disbursements d JOIN requests r ON r.id=d.request_id WHERE r.status!='approved' OR d.effective_at<r.decided_at").fetchall(),
        'no_overpayment': not db.execute('SELECT r.id FROM requests r JOIN disbursements d ON r.id=d.request_id GROUP BY r.id HAVING SUM(d.amount_cop)>r.approved_amount_cop').fetchall(),
        'chronology': not db.execute('SELECT id FROM requests WHERE submitted_at<created_at OR decided_at<submitted_at').fetchall(),
        'no_duplicate_payment_reference': not db.execute('SELECT unique_reference FROM disbursements GROUP BY unique_reference HAVING COUNT(*)>1').fetchall(),
    }
    for table, cols in {'requests':['created_at','submitted_at','decided_at'],'inflows':['effective_at'],'disbursements':['effective_at']}.items():
        for col in cols:
            checks[f'{table}.{col}_in_range'] = not db.execute(f'SELECT 1 FROM {table} WHERE {col} < ? OR {col} >= ?', (iso(START),iso(END))).fetchall()
    # Independent reconstruction of each source's cash timeline, including opening balance.
    cash = []
    for sid, opening in db.execute('SELECT id, opening_balance_cop FROM funding_sources'):
        movements = db.execute('''SELECT effective_at, amount_cop FROM inflows WHERE source_id=?
          UNION ALL SELECT d.effective_at,-d.amount_cop FROM disbursements d JOIN requests r ON r.id=d.request_id WHERE r.source_id=?
          ORDER BY 1,2 DESC''',(sid,sid)).fetchall()
        running=opening
        minimum=opening
        for _,delta in movements:
            running+=delta; minimum=min(minimum,running)
        checks[f'nonnegative_cash_{sid}']=minimum>=0
        pending=db.execute('''SELECT COALESCE(SUM(r.approved_amount_cop-COALESCE(p.paid,0)),0) FROM requests r
          LEFT JOIN (SELECT request_id,SUM(amount_cop) paid FROM disbursements GROUP BY request_id) p ON p.request_id=r.id
          WHERE r.source_id=? AND r.status='approved' ''',(sid,)).fetchone()[0]
        cash.append({'source_id':sid,'opening_balance_cop':opening,'closing_balance_cop':running,'pending_disbursement_cop':pending,'minimum_cash_cop':minimum})
    if not all(checks.values()): raise ValueError(f'Validation failed: {[k for k,v in checks.items() if not v]}')
    return checks,cash

def ground_truth(db):
    """Observed aggregate results, not assumed scenario labels. Keep away from agent."""
    half=[]
    for a,b in [('2026-01-01','2026-07-01'),('2026-07-01','2027-01-01')]:
        delay,n=db.execute("SELECT AVG(julianday(decided_at)-julianday(submitted_at)),COUNT(*) FROM requests WHERE status='approved' AND decided_at>=? AND decided_at<?",(a,b)).fetchone()
        reject,total=db.execute("SELECT SUM(status='rejected'),COUNT(*) FROM requests WHERE decided_at>=? AND decided_at<?",(a,b)).fetchone()
        br,bt=db.execute("SELECT SUM(status='rejected'),COUNT(*) FROM requests WHERE org_id='ORG_B' AND decided_at>=? AND decided_at<?",(a,b)).fetchone()
        funding=db.execute("SELECT COALESCE(SUM(amount_cop),0) FROM inflows WHERE source_id='F02' AND effective_at>=? AND effective_at<?",(a,b)).fetchone()[0]
        half.append(dict(start=a,end=b,approval_time_days=delay,approved_count=n,rejection_rate=reject/total if total else None,decisions=total,org_b_rejection_rate=br/bt if bt else None,org_b_decisions=bt,source_b_inflows_cop=funding))
    shares=dict(db.execute('SELECT r.org_id,SUM(d.amount_cop) FROM disbursements d JOIN requests r ON r.id=d.request_id GROUP BY r.org_id'))
    total=sum(shares.values())
    return {'semesters':half,'disbursed_by_org_cop':shares,'disbursement_share':{k:v/total for k,v in shares.items()} if total else {},'status_counts':dict(db.execute('SELECT status, COUNT(*) FROM requests GROUP BY status'))}

def build(out, n=500, seed=42):
    out=Path(out); out.mkdir(parents=True,exist_ok=True)
    # Write to a temporary DB first, so failed validation never replaces a good DB.
    tmp=out/'funds.tmp.sqlite'; tmp.unlink(missing_ok=True)
    data=simulate(n,seed)
    with sqlite3.connect(tmp) as db:
        db.execute('PRAGMA foreign_keys=ON'); db.executescript(SCHEMA)
        for table,rows in data.items():
            if rows: db.executemany(f'INSERT INTO {table} VALUES ({",".join("?" for _ in rows[0])})',rows)
        checks,cash=validate(db); truth=ground_truth(db)
        counts={t:db.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0] for t in TABLES}
        assert counts['requests']==n
        for table in TABLES:
            cur=db.execute(f'SELECT * FROM {table} ORDER BY id')
            with (out/f'{table}.csv').open('w',newline='',encoding='utf-8-sig') as f:
                w=csv.writer(f); w.writerow([c[0] for c in cur.description]); w.writerows(cur)
    db.close(); target=out/'funds.sqlite'; tmp.replace(target)
    # Ground truth belongs to evaluation, not the agent's allowed data source.
    review=out/'validation'; review.mkdir(exist_ok=True)
    manifest={'dataset_version':f'synthetic-v1-seed{seed}-n{n}','seed':seed,'period':{'start':iso(START),'end_exclusive':iso(END)},'currency':'COP','synthetic':True,'counts':counts,'sha256_sqlite':hashlib.sha256(target.read_bytes()).hexdigest(),'assumptions':['One source per request; single approval stage; final state at year end','English status codes: draft, pending, approved, rejected','Simulated amounts and rates; not calibrated to client','Opening balances and inflows scaled by request count; insufficient cash delays disbursements','No detailed versions, taxes, real identities, banking details or post-approval corrections']}
    (out/'manifest.json').write_text(json.dumps(manifest,indent=2,ensure_ascii=False),encoding='utf-8')
    (review/'ground_truth.json').write_text(json.dumps(truth,indent=2),encoding='utf-8')
    (review/'integrity_report.json').write_text(json.dumps({'checks':checks,'cash_by_source':cash},indent=2),encoding='utf-8')
    print(json.dumps({'counts':counts,'checks_passed':sum(checks.values()),'cash_by_source':cash,'observed_patterns':truth},indent=2))
    return target

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--seed',type=int,default=42)
    p.add_argument('--requests',type=int,default=500)
    p.add_argument('--out',type=Path,default=Path(__file__).resolve().parent/'synthetic')
    args=p.parse_args()
    if args.requests<1: p.error('--requests must be positive')
    build(args.out,args.requests,args.seed)
