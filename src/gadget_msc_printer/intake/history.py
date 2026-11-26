from __future__ import annotations
import json
import sqlite3
import time
from pathlib import Path


class History:
    def __init__(self, path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        path.chmod(0o600)
        self.db.execute('''CREATE TABLE IF NOT EXISTS recognition (
            capture_id TEXT PRIMARY KEY, profile TEXT, state TEXT, created REAL,
            updated REAL, fields TEXT, timings TEXT, error TEXT)''')
        self.db.execute("UPDATE recognition SET state='interrupted',error='process_restarted',updated=? WHERE state='entering'", (time.time(),))
        self.db.commit()

    def record(self, capture_id, profile, state, fields=None, timings=None, error=''):
        now = time.time()
        self.db.execute('''INSERT INTO recognition VALUES(?,?,?,?,?,?,?,?)
            ON CONFLICT(capture_id) DO UPDATE SET state=excluded.state,updated=excluded.updated,
            fields=excluded.fields,timings=excluded.timings,error=excluded.error''',
            (capture_id, profile, state, now, now, json.dumps(fields or {}, ensure_ascii=False), json.dumps(timings or {}), error))
        self.db.commit()

    def claim(self, capture_id):
        # Persistent claim prevents replay after service restart or a repeated key.
        with self.db:
            return self.db.execute("UPDATE recognition SET state='entering',updated=? WHERE capture_id=? AND state='waiting_entry'", (time.time(), capture_id)).rowcount == 1

    def get(self, capture_id):
        row = self.db.execute('SELECT state FROM recognition WHERE capture_id=?', (capture_id,)).fetchone()
        return row[0] if row else None

    def listing(self, limit=50, offset=0):
        self.db.row_factory = sqlite3.Row
        rows = self.db.execute('SELECT * FROM recognition ORDER BY created DESC LIMIT ? OFFSET ?', (min(max(limit, 1), 100), max(offset, 0))).fetchall()
        return [{**dict(r), 'fields': json.loads(r['fields']), 'timings': json.loads(r['timings'])} for r in rows]

    def close(self): self.db.close()
