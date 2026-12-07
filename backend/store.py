import json
import sqlite3
import hashlib
import time
import uuid
from decimal import Decimal as D


class Store:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("CREATE TABLE IF NOT EXISTS observations (strategy TEXT, block INTEGER, payload TEXT, PRIMARY KEY(strategy, block))")
        self.db.execute("CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, timestamp REAL, kind TEXT, detail TEXT)")
        self.db.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)")
        self.db.execute("CREATE TABLE IF NOT EXISTS attempts (id TEXT PRIMARY KEY, opportunity TEXT UNIQUE, strategy TEXT, status TEXT, sender TEXT, nonce INTEGER, tx_hash TEXT, reserved_wei TEXT, created REAL, updated REAL, payload TEXT)")
        self.db.execute("CREATE TABLE IF NOT EXISTS forecasts (id TEXT PRIMARY KEY, strategy TEXT, scope TEXT, block INTEGER, block_hash TEXT, lower_bound TEXT, expected TEXT, actual TEXT, breach INTEGER, outcome TEXT, payload TEXT)")
        self.db.execute("CREATE TABLE IF NOT EXISTS audit (seq INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT UNIQUE, payload TEXT, previous_hash TEXT, hash TEXT)")
        self.db.execute("CREATE TABLE IF NOT EXISTS mandates (version TEXT PRIMARY KEY, payload TEXT)")
        self.db.execute("CREATE TABLE IF NOT EXISTS equity (day INTEGER PRIMARY KEY, scope TEXT, start TEXT, current TEXT, flows TEXT, observed REAL)")
        self.db.execute("CREATE TABLE IF NOT EXISTS reservations (id TEXT PRIMARY KEY, sender TEXT, nonce INTEGER, notional TEXT, gas_wei TEXT, gas_usd TEXT, day INTEGER, state TEXT, actual_wei TEXT, actual_usd TEXT)")
        self.db.execute("CREATE UNIQUE INDEX IF NOT EXISTS reserved_nonce ON reservations(sender,nonce) WHERE state IN ('RESERVED','SIGNED','UNKNOWN')")
        self.config_version='unconfigured'
        self.db.commit()

    def history(self, strategy, limit=512):
        rows = self.db.execute("SELECT payload FROM observations WHERE strategy=? ORDER BY block DESC LIMIT ?", (strategy, limit)).fetchall()
        return [json.loads(row[0]) for row in reversed(rows)]

    def add(self, strategy, snapshot):
        self.db.execute("INSERT INTO observations VALUES(?,?,?)", (strategy, snapshot["block"], json.dumps(snapshot)))
        self.db.commit()

    def rewind(self, strategy, block):
        self.db.execute("DELETE FROM observations WHERE strategy=? AND block>=?", (strategy, block))
        self.db.commit()

    def _audit(self, kind, detail, **links):
        event_id=str(uuid.uuid4())
        row=self.db.execute('SELECT hash FROM audit ORDER BY seq DESC LIMIT 1').fetchone()
        previous=row[0] if row else '0'*64
        payload=json.dumps(dict(event_id=event_id,timestamp=time.time(),kind=kind,detail=detail,
            config_version=self.config_version,**links),sort_keys=True,separators=(',',':'))
        digest=hashlib.sha256((previous+payload).encode()).hexdigest()
        self.db.execute('INSERT INTO audit(event_id,payload,previous_hash,hash) VALUES(?,?,?,?)',(event_id,payload,previous,digest))
        return event_id

    def event(self, timestamp, kind, detail, **links):
        self.db.execute("INSERT INTO events(timestamp,kind,detail) VALUES(?,?,?)", (timestamp, kind, detail if isinstance(detail,str) else json.dumps(detail)))
        event_id=self._audit(kind,detail,**links)
        self.db.commit()
        return event_id

    def halted(self):
        row=self.db.execute("SELECT value FROM settings WHERE key='halted'").fetchone()
        return row[0] if row else None

    def halt(self,reason):
        self.db.execute("INSERT OR REPLACE INTO settings VALUES('halted',?)",(reason,))
        self._audit('HALTED',reason)
        self.db.commit()

    def register_mandate(self,version,payload):
        self.db.execute('INSERT OR IGNORE INTO mandates VALUES(?,?)',(version,json.dumps(payload,sort_keys=True)))
        self.config_version=version
        self.db.commit()

    def record_equity(self,scope,start,current,flows,observed):
        values=[D(str(x)) for x in (start,current,flows)]
        if any(not v.is_finite() for v in values) or values[0]<=0 or values[1]<0 or not scope:
            raise ValueError('INVALID_EQUITY')
        day=int(observed//86400)*86400
        old=self.db.execute('SELECT scope,start,observed FROM equity WHERE day=?',(day,)).fetchone()
        if old and (old[0]!=scope or D(old[1])!=values[0] or observed<old[2]): raise ValueError('EQUITY_BASELINE_IMMUTABLE')
        self.db.execute('INSERT OR REPLACE INTO equity VALUES(?,?,?,?,?,?)',(day,scope,*map(str,values),observed))
        self._audit('EQUITY_ATTESTATION',dict(day=day,scope=scope,start=str(start),current=str(current),flows=str(flows)))
        self.db.commit()

    def reserve(self,intent,sender,nonce,notional,gas_wei,eth_usd,mandate,now=None):
        now=time.time() if now is None else now
        day=int(now//86400)*86400
        n,price=D(str(notional)),D(str(eth_usd))
        if not mandate.ready(): raise ValueError('MANDATE_NOT_APPROVED')
        if not n.is_finite() or n<=0 or not price.is_finite() or price<=0 or gas_wei<=0: raise ValueError('INVALID_RESERVATION')
        try:
            self.db.execute('BEGIN IMMEDIATE')
            if self.halted(): raise ValueError('HALTED')
            e=self.db.execute('SELECT start,current,flows,observed FROM equity WHERE day=?',(day,)).fetchone()
            if not e or not 0<=now-e[3]<=mandate.equity_max_age_seconds: raise ValueError('EQUITY_MISSING_OR_STALE')
            start,current,flows=map(D,e[:3])
            if (start-(current-flows))/start>=mandate.daily_drawdown: raise ValueError('DRAWDOWN_LIMIT')
            if self.db.execute("SELECT 1 FROM reservations WHERE sender=? AND state IN ('RESERVED','SIGNED','UNKNOWN')",(sender.lower(),)).fetchone(): raise ValueError('OPERATOR_NONCE_RESERVED')
            pending=self.db.execute("SELECT notional FROM reservations WHERE state IN ('RESERVED','SIGNED','UNKNOWN')").fetchall()
            exposure=n+sum((D(r[0]) for r in pending),D(0))
            if exposure>mandate.max_notional_usd: raise ValueError('NOTIONAL_LIMIT')
            if mandate.collateral_required(exposure)>current: raise ValueError('COLLATERAL_OR_LEVERAGE_LIMIT')
            rows=self.db.execute("SELECT gas_wei,actual_wei,gas_usd,actual_usd,state FROM reservations WHERE day=? OR state IN ('RESERVED','SIGNED','UNKNOWN')",(day,)).fetchall()
            spent_wei=sum(int(a if a is not None else g) for g,a,u,v,s in rows if s!='RELEASED')
            spent_usd=sum((D(v if v is not None else u) for g,a,u,v,s in rows if s!='RELEASED'),D(0))
            cost=D(gas_wei)/D(10)**18*price
            if cost>D('1'): raise ValueError('PER_TX_USD_GAS_LIMIT')
            if spent_usd+cost>D('5'): raise ValueError('DAILY_GAS_LIMIT')
            if D(gas_wei)>mandate.per_tx_gas_eth*D(10)**18: raise ValueError('PER_TX_GAS_LIMIT')
            if spent_wei+gas_wei>mandate.absolute_daily_gas_eth*D(10)**18: raise ValueError('DAILY_GAS_LIMIT')
            # Percentage is a ceiling, never permission to exceed the absolute budget.
            if cost>n*mandate.gas_notional_fraction or spent_usd+cost>mandate.max_notional_usd*mandate.gas_notional_fraction:
                raise ValueError('GAS_PERCENTAGE_LIMIT')
            self.db.execute('INSERT INTO reservations VALUES(?,?,?,?,?,?,?,?,NULL,NULL)',(intent,sender.lower(),nonce,str(n),str(gas_wei),str(cost),day,'RESERVED'))
            self._audit('BUDGET_RESERVED',dict(notional=str(n),gas_wei=str(gas_wei)),attempt_id=intent)
            self.db.commit()
        except Exception as error:
            self.db.rollback()
            if str(error) in ('DRAWDOWN_LIMIT','DAILY_GAS_LIMIT','GAS_PERCENTAGE_LIMIT'): self.halt(str(error))
            raise

    def release_unsigned(self,intent):
        self.db.execute("UPDATE reservations SET state='RELEASED' WHERE id=? AND state='RESERVED'",(intent,))
        self._audit('UNSIGNED_RESERVATION_RELEASED','',attempt_id=intent)
        self.db.commit()

    def reservation_signed(self,intent,tx_hash):
        self.db.execute("UPDATE reservations SET state='SIGNED' WHERE id=? AND state='RESERVED'",(intent,))
        self._audit('SIGNATURE_ISSUED','',attempt_id=intent,transaction_hash=tx_hash)
        self.db.commit()

    def settle_reservation(self,intent,gas_wei,gas_usd,settled_at=None):
        self.db.execute("UPDATE reservations SET state='SETTLED',actual_wei=?,actual_usd=?,day=? WHERE id=?",(str(gas_wei),str(gas_usd),int((time.time() if settled_at is None else settled_at)//86400)*86400,intent))
        self._audit('BUDGET_SETTLED',dict(gas_wei=str(gas_wei),gas_usd=str(gas_usd)),attempt_id=intent)
        self.db.commit()

    def paused(self):
        row = self.db.execute("SELECT value FROM settings WHERE key='paused'").fetchone()
        return bool(row and row[0] == "1") or bool(self.halted())

    def pause(self, value):
        self.db.execute("INSERT OR REPLACE INTO settings VALUES('paused',?)", ("1" if value else "0",))
        self.db.commit()

    def claim(self, attempt):
        """One durable intent per opportunity and one outstanding nonce per operator."""
        try:
            self.db.execute("BEGIN IMMEDIATE")
            if attempt['sender'] and self.db.execute(
                    "SELECT 1 FROM attempts WHERE sender=? AND status IN ('PREPARED','SIGNED','SUBMITTED','UNKNOWN','MINED')",
                    (attempt['sender'],)).fetchone():
                self.db.rollback()
                return False
            self.db.execute("INSERT INTO attempts VALUES(?,?,?,?,?,?,?,?,?,?,?)", (
                attempt['id'], attempt['opportunity'], attempt['strategy'], 'PREPARED', attempt['sender'],
                attempt.get('nonce'), None, str(attempt.get('reserved_wei', 0)), attempt['created'], attempt['created'], json.dumps(attempt)))
            self.db.commit()
            return True
        except sqlite3.IntegrityError:
            self.db.rollback()
            return False

    def update_attempt(self, attempt_id, status, **fields):
        import time
        row = self.db.execute("SELECT payload FROM attempts WHERE id=?", (attempt_id,)).fetchone()
        data = json.loads(row[0])
        data.update(fields, status=status)
        self._audit('EXECUTION_'+status,fields.get('reason',''),attempt_id=attempt_id,
                    decision_id=data.get('snapshot',{}).get('decision_id'),transaction_hash=data.get('tx_hash'))
        self.db.execute("UPDATE attempts SET status=?,tx_hash=?,sender=?,nonce=?,reserved_wei=?,updated=?,payload=? WHERE id=?",
                        (status, data.get('tx_hash'),data.get('sender',''),data.get('nonce'),str(data.get('reserved_wei',0)),time.time(), json.dumps(data), attempt_id))
        self.db.commit()
        return data

    def attempts(self, limit=100, pending=False):
        where = "WHERE status IN ('SIGNED','SUBMITTED','UNKNOWN','MINED','CONFIRMED')" if pending else ""
        rows = self.db.execute(f"SELECT payload,status FROM attempts {where} ORDER BY created DESC LIMIT ?", (limit,)).fetchall()
        return [{**json.loads(row[0]), 'status':row[1]} for row in rows]

    def gas_committed(self, since, exclude=''):
        rows = self.db.execute("SELECT id,reserved_wei,payload,status FROM attempts WHERE created>=? OR status IN ('SIGNED','SUBMITTED','UNKNOWN','MINED')", (since,)).fetchall()
        return sum(int(json.loads(p).get('actual_gas_wei', r)) for i,r,p,s in rows
                   if i!=exclude and s not in ('REJECTED','SIMULATION_FAILED','SHADOW_READY','BLOCKED'))

    def forecast(self, item):
        self.db.execute("INSERT OR IGNORE INTO forecasts VALUES(?,?,?,?,?,?,?,?,?,?,?)", (
            item['id'],item['strategy'],item['scope'],item['block'],item['hash'],item['lower_bound'],item['expected'],
            None,None,'PENDING',json.dumps(item)))
        self.db.commit()

    def forecasts(self, strategy, scope, limit=500):
        rows = self.db.execute("SELECT payload,actual,breach,outcome FROM forecasts WHERE strategy=? AND scope=? ORDER BY block DESC LIMIT ?", (strategy,scope,limit)).fetchall()
        return [{**json.loads(p),'actual':a,'breach':b,'outcome':o} for p,a,b,o in rows]

    def resolve_forecast(self, forecast_id, actual, outcome):
        from decimal import Decimal
        row=self.db.execute("SELECT lower_bound FROM forecasts WHERE id=? AND outcome='PENDING'", (forecast_id,)).fetchone()
        if not row: return
        breach = None if actual is None else int(Decimal(str(actual)) < Decimal(row[0]))
        self.db.execute("UPDATE forecasts SET actual=?,breach=?,outcome=? WHERE id=?", (None if actual is None else str(actual),breach,outcome,forecast_id))
        self.db.commit()
