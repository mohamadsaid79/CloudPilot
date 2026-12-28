"""Single-worker local history. No cookies, credentials, SSH material or request bodies."""
import hashlib
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path


class Store:
    def __init__(self, path=None):
        if path is None:
            scope = "|".join(os.getenv(k, "") for k in ("OS_AUTH_URL", "OS_APPLICATION_CREDENTIAL_ID"))
            directory = Path(os.getenv("LOCALAPPDATA") or Path.home()) / "CloudPilot"
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            path = directory / (hashlib.sha256(scope.encode()).hexdigest()[:20] + ".sqlite3")
        self.path = path
        with closing(sqlite3.connect(path)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("""CREATE TABLE IF NOT EXISTS history(
                scope TEXT PRIMARY KEY, payload TEXT NOT NULL, saved INTEGER NOT NULL)""")

    def load(self, scope, default):
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("SELECT payload FROM history WHERE scope=?", (scope,)).fetchone()
            return json.loads(row[0]) if row else default

    def save(self, scope, data):
        payload = json.dumps(data, ensure_ascii=False)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT OR REPLACE INTO history VALUES(?,?,strftime('%s','now'))", (scope, payload))
