import json
import sqlite3


class Store:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("CREATE TABLE IF NOT EXISTS observations (strategy TEXT, block INTEGER, payload TEXT, PRIMARY KEY(strategy, block))")
        self.db.execute("CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, timestamp REAL, kind TEXT, detail TEXT)")
        self.db.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)")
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
