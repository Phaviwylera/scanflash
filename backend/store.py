import json
import sqlite3


class Store:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("CREATE TABLE IF NOT EXISTS observations (strategy TEXT, block INTEGER, payload TEXT, PRIMARY KEY(strategy, block))")
        self.db.execute("CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, timestamp REAL, kind TEXT, detail TEXT)")
        self.db.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)")
        self.db.execute("CREATE TABLE IF NOT EXISTS attempts (id TEXT PRIMARY KEY, opportunity TEXT UNIQUE, strategy TEXT, status TEXT, sender TEXT, nonce INTEGER, tx_hash TEXT, reserved_wei TEXT, created REAL, updated REAL, payload TEXT)")
        self.db.execute("CREATE TABLE IF NOT EXISTS forecasts (id TEXT PRIMARY KEY, strategy TEXT, scope TEXT, block INTEGER, block_hash TEXT, lower_bound TEXT, expected TEXT, actual TEXT, breach INTEGER, outcome TEXT, payload TEXT)")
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

    def event(self, timestamp, kind, detail):
        self.db.execute("INSERT INTO events(timestamp,kind,detail) VALUES(?,?,?)", (timestamp, kind, detail))
        self.db.commit()

    def paused(self):
        row = self.db.execute("SELECT value FROM settings WHERE key='paused'").fetchone()
        return bool(row and row[0] == "1")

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
