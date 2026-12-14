"""SQLite persistence for the apply queue, the actions log and local overrides."""

from __future__ import annotations

import dataclasses
import json
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

from ..models import Series

# queued -> preparing -> building -> ready -> applying -> (removed)
#             |             |          |
#             +-> failed <--+          +-> stale -> queued
STATES = ("queued", "preparing", "building", "ready", "failed", "stale", "applying")
TESTING_STATES = ("queued", "preparing", "building", "stale")


@dataclass
class QueueEntry:
    series_id: int
    tree: str
    position: float = 0.0
    state: str = "queued"
    title: str = ""
    msgid: str = ""
    version: int | None = None
    author: str = ""
    series_json: str = ""
    mbox_path: str = ""
    base_sha: str = ""
    head_sha: str = ""
    upstream_sha: str = ""
    job_id: str = ""
    step: str = ""
    results_json: str = ""
    error: str = ""
    note: str = ""
    created: float = 0.0
    updated: float = 0.0

    @property
    def results(self) -> dict:
        return json.loads(self.results_json) if self.results_json else {}

    @property
    def series(self) -> Series | None:
        return Series.from_json(json.loads(self.series_json)) if self.series_json else None

    @classmethod
    def for_series(cls, s: Series, tree: str) -> "QueueEntry":
        return cls(series_id=s.id, tree=tree, title=s.title, msgid=s.msgid,
                   version=s.version, author=s.author or "", series_json=json.dumps(s.raw))


_FIELDS = [f.name for f in dataclasses.fields(QueueEntry)]
_COLS = {
    "series_id": "INTEGER PRIMARY KEY", "position": "REAL", "version": "INTEGER",
    "created": "REAL", "updated": "REAL",
}


class Store:
    def __init__(self, path: Path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path))
        self.db.row_factory = sqlite3.Row
        cols = ", ".join(f"{f} {_COLS.get(f, 'TEXT')}" for f in _FIELDS)
        self.db.executescript(f"""
            CREATE TABLE IF NOT EXISTS queue ({cols});
            CREATE TABLE IF NOT EXISTS actions (
                id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, series_id INTEGER,
                action TEXT, detail TEXT, ok INTEGER, dry_run INTEGER);
            CREATE TABLE IF NOT EXISTS handled (
                series_id INTEGER PRIMARY KEY, state TEXT, ts REAL);
        """)
        self.db.commit()

    # -- queue ---------------------------------------------------------------
    def _row(self, row: sqlite3.Row) -> QueueEntry:
        return QueueEntry(**{k: row[k] for k in row.keys()})

    def next_position(self) -> float:
        r = self.db.execute("SELECT MAX(position) FROM queue").fetchone()
        return (r[0] or 0.0) + 1.0

    def add(self, e: QueueEntry) -> QueueEntry:
        now = time.time()
        e.created = e.created or now
        e.updated = now
        if not e.position:
            e.position = self.next_position()
        d = dataclasses.asdict(e)
        self.db.execute(
            f"INSERT INTO queue ({', '.join(d)}) VALUES ({', '.join('?' * len(d))})",
            list(d.values()))
        self.db.commit()
        return e

    def get(self, series_id: int) -> QueueEntry | None:
        r = self.db.execute("SELECT * FROM queue WHERE series_id=?", (series_id,)).fetchone()
        return self._row(r) if r else None

    def list(self, tree: str | None = None, states: tuple[str, ...] | None = None) -> list[QueueEntry]:
        q, args = "SELECT * FROM queue WHERE 1=1", []
        if tree:
            q += " AND tree=?"
            args.append(tree)
        if states:
            q += f" AND state IN ({', '.join('?' * len(states))})"
            args.extend(states)
        q += " ORDER BY position"
        return [self._row(r) for r in self.db.execute(q, args)]

    def update(self, series_id: int, **kw) -> QueueEntry:
        bad = set(kw) - set(_FIELDS)
        if bad:
            raise KeyError(f"unknown queue fields {bad}")
        if "state" in kw and kw["state"] not in STATES:
            raise ValueError(f"bad state {kw['state']}")
        kw["updated"] = time.time()
        sets = ", ".join(f"{k}=?" for k in kw)
        self.db.execute(f"UPDATE queue SET {sets} WHERE series_id=?", [*kw.values(), series_id])
        self.db.commit()
        e = self.get(series_id)
        if e is None:
            raise KeyError(series_id)
        return e

    def delete(self, series_id: int) -> None:
        self.db.execute("DELETE FROM queue WHERE series_id=?", (series_id,))
        self.db.commit()

    # -- actions log ---------------------------------------------------------
    def log_action(self, series_id: int | None, action: str, detail: str = "",
                   ok: bool = True, dry_run: bool = False) -> None:
        self.db.execute(
            "INSERT INTO actions (ts, series_id, action, detail, ok, dry_run) VALUES (?,?,?,?,?,?)",
            (time.time(), series_id, action, detail, int(ok), int(dry_run)))
        self.db.commit()

    def actions(self, limit: int = 200) -> list[dict]:
        rows = self.db.execute("SELECT * FROM actions ORDER BY id DESC LIMIT ?", (limit,))
        return [dict(r) for r in rows]

    # -- local overrides (series we acted on, until Suie catches up) ---------
    def mark_handled(self, series_id: int, state: str) -> None:
        self.db.execute("INSERT OR REPLACE INTO handled VALUES (?,?,?)",
                        (series_id, state, time.time()))
        self.db.commit()

    def handled_ids(self, max_age_days: float = 7) -> set[int]:
        cutoff = time.time() - max_age_days * 86400
        return {r[0] for r in self.db.execute("SELECT series_id FROM handled WHERE ts>?", (cutoff,))}

    def close(self) -> None:
        self.db.close()
