"""SQLite persistence for projects, simulations and the audit log.

Only the server process writes to the database, on a local disk. The jobs report through files in their run folder
(see :mod:`nanoflipper.jobscript`), which is safe on the storage the compute machines share.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Iterable

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS projects (
    uid TEXT PRIMARY KEY,
    num INTEGER,
    title TEXT,
    description TEXT DEFAULT '',
    dir TEXT,
    owner TEXT DEFAULT '',
    members TEXT DEFAULT '[]',
    created_at REAL,
    updated_at REAL,
    sim_counter INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS simulations (
    project_uid TEXT NOT NULL,
    uid TEXT NOT NULL,
    num INTEGER,
    title TEXT,
    status TEXT,
    lane TEXT,
    spec TEXT DEFAULT '{}',
    resources TEXT DEFAULT '{}',
    steps TEXT DEFAULT '[]',
    pid INTEGER,
    cluster_job_id TEXT,
    gpus TEXT DEFAULT '[]',
    host TEXT DEFAULT '',
    message TEXT DEFAULT '',
    error TEXT DEFAULT '',
    created_by TEXT DEFAULT '',
    created_at REAL,
    queued_at REAL,
    launched_at REAL,
    started_at REAL,
    ended_at REAL,
    kill_requested_at REAL,
    launches INTEGER DEFAULT 0,
    progress TEXT DEFAULT '{}',
    PRIMARY KEY (project_uid, uid)
);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at REAL,
    username TEXT,
    via TEXT,
    action TEXT,
    target TEXT,
    detail TEXT
);
"""

PROJECT_JSON = ("members",)
SIM_JSON = ("spec", "resources", "steps", "gpus", "progress")
# Columns added since the first version: (table, column, declaration). They are added to the databases that lack them.
MIGRATIONS = (
    ("simulations", "progress", "TEXT DEFAULT '{}'"),
)


def _decode(row: sqlite3.Row | None, json_fields: Iterable[str]) -> dict[str, Any] | None:
    if row is None:
        return None
    out = dict(row)
    for name in json_fields:
        try:
            out[name] = json.loads(out[name]) if out.get(name) else None
        except ValueError:
            out[name] = None
    return out


def _encode(fields: dict[str, Any], json_fields: Iterable[str]) -> dict[str, Any]:
    return {k: json.dumps(v) if k in json_fields else v for k, v in fields.items()}


class Database:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        with self._lock:
            self._conn.executescript(SCHEMA)
            for table, column, declaration in MIGRATIONS:
                known = {row["name"] for row in self._conn.execute(f"PRAGMA table_info({table})")}
                if column not in known:
                    self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {declaration}")

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _all(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, args).fetchall()

    def _one(self, sql: str, args: tuple = ()) -> sqlite3.Row | None:
        with self._lock:
            return self._conn.execute(sql, args).fetchone()

    def _run(self, sql: str, args: tuple = ()) -> None:
        with self._lock:
            self._conn.execute(sql, args)

    # ------------------------------------------------------------ projects
    def create_project(self, title: str, description: str, root: Path, owner: str) -> dict[str, Any]:
        """A new project, with a number never given before: a deleted project keeps its folder on the disk, and a new
        one that took its number would write into it. The last number given is kept in ``meta``; a number whose
        folder exists (a database older than that counter, a folder made by hand) is skipped too."""
        with self._lock:
            row = self._one("SELECT COALESCE(MAX(num), 0) AS n FROM projects")
            given = self._one("SELECT value FROM meta WHERE key = 'last_project'")
            num = max(int(row["n"]), int(given["value"]) if given else 0) + 1
            while (root / f"P{num}").exists():
                num += 1
            uid = f"P{num}"
            now = time.time()
            self._run("INSERT INTO projects (uid, num, title, description, dir, owner, created_at, updated_at) "
                      "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (uid, num, title, description, str(root / uid), owner, now, now))
            self._run("INSERT INTO meta (key, value) VALUES ('last_project', ?) "
                      "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (str(num),))
            return self.get_project(uid)  # type: ignore[return-value]

    def get_project(self, uid: str) -> dict[str, Any] | None:
        return _decode(self._one("SELECT * FROM projects WHERE uid = ?", (uid,)), PROJECT_JSON)

    def list_projects(self) -> list[dict[str, Any]]:
        return [_decode(r, PROJECT_JSON) for r in self._all("SELECT * FROM projects ORDER BY num")]  # type: ignore[misc]

    def update_project(self, uid: str, **fields: Any) -> None:
        if not fields:
            return
        fields = _encode({**fields, "updated_at": time.time()}, PROJECT_JSON)
        sets = ", ".join(f"{k} = ?" for k in fields)
        self._run(f"UPDATE projects SET {sets} WHERE uid = ?", (*fields.values(), uid))

    def delete_project(self, uid: str) -> None:
        with self._lock:
            self._run("DELETE FROM simulations WHERE project_uid = ?", (uid,))
            self._run("DELETE FROM projects WHERE uid = ?", (uid,))

    # --------------------------------------------------------- simulations
    def create_simulation(self, project_uid: str, **fields: Any) -> dict[str, Any]:
        with self._lock:
            row = self._one("SELECT sim_counter, dir FROM projects WHERE uid = ?", (project_uid,))
            if row is None:
                raise KeyError(project_uid)
            num = int(row["sim_counter"]) + 1
            # a folder already there (left by a deleted project of the same number) is never written into
            while row["dir"] and (Path(row["dir"]) / f"S{num}").exists():
                num += 1
            uid = f"S{num}"
            self._run("UPDATE projects SET sim_counter = ?, updated_at = ? WHERE uid = ?", (num, time.time(), project_uid))
            data = _encode({"project_uid": project_uid, "uid": uid, "num": num, "created_at": time.time(),
                            "status": "building", **fields}, SIM_JSON)
            cols = ", ".join(data)
            marks = ", ".join("?" for _ in data)
            self._run(f"INSERT INTO simulations ({cols}) VALUES ({marks})", tuple(data.values()))
            return self.get_simulation(project_uid, uid)  # type: ignore[return-value]

    def get_simulation(self, project_uid: str, uid: str) -> dict[str, Any] | None:
        return _decode(self._one("SELECT * FROM simulations WHERE project_uid = ? AND uid = ?", (project_uid, uid)), SIM_JSON)

    def list_simulations(self, project_uid: str | None = None, statuses: Iterable[str] | None = None) -> list[dict[str, Any]]:
        sql, args = "SELECT * FROM simulations", []
        where = []
        if project_uid is not None:
            where.append("project_uid = ?")
            args.append(project_uid)
        if statuses is not None:
            statuses = list(statuses)
            where.append(f"status IN ({', '.join('?' for _ in statuses)})")
            args += statuses
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY COALESCE(queued_at, created_at), project_uid, num"
        return [_decode(r, SIM_JSON) for r in self._all(sql, tuple(args))]  # type: ignore[misc]

    def update_simulation(self, project_uid: str, uid: str, **fields: Any) -> None:
        if not fields:
            return
        fields = _encode(fields, SIM_JSON)
        sets = ", ".join(f"{k} = ?" for k in fields)
        self._run(f"UPDATE simulations SET {sets} WHERE project_uid = ? AND uid = ?", (*fields.values(), project_uid, uid))

    def delete_simulation(self, project_uid: str, uid: str) -> None:
        self._run("DELETE FROM simulations WHERE project_uid = ? AND uid = ?", (project_uid, uid))

    # --------------------------------------------------------------- audit
    def audit(self, username: str, via: str, action: str, target: str = "", detail: str = "") -> None:
        self._run("INSERT INTO audit (at, username, via, action, target, detail) VALUES (?, ?, ?, ?, ?, ?)",
                  (time.time(), username, via, action, target, detail[:2000]))

    def list_audit(self, limit: int = 200) -> list[dict[str, Any]]:
        return [dict(r) for r in self._all("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (max(1, min(limit, 5000)),))]
