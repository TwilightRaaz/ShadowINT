"""ShadowINT SQLite: jobs, findings, global deduped graph, artifacts."""
import json
from typing import Optional

import aiosqlite

from . import config

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS jobs(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL,
  target TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'queued',
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  t0 REAL, t1 REAL,
  mods_done INTEGER NOT NULL DEFAULT 0,
  mods_total INTEGER NOT NULL DEFAULT 0,
  last_note TEXT NOT NULL DEFAULT '',
  error TEXT
);
CREATE TABLE IF NOT EXISTS findings(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  cat TEXT NOT NULL,
  type TEXT NOT NULL,
  value TEXT NOT NULL,
  attrs TEXT NOT NULL DEFAULT '{}',
  entity_id INTEGER,
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS entities(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  type TEXT NOT NULL,
  value TEXT NOT NULL,
  label TEXT,
  attrs TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  UNIQUE(type, value)
);
CREATE TABLE IF NOT EXISTS edges(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  src INTEGER NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
  dst INTEGER NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
  rel TEXT NOT NULL,
  conf REAL NOT NULL DEFAULT 0.7,
  flag TEXT,
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  UNIQUE(src, dst, rel)
);
CREATE TABLE IF NOT EXISTS artifacts(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  job_id INTEGER,
  kind TEXT NOT NULL,
  path TEXT NOT NULL,
  meta TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_f_job ON findings(job_id);
CREATE INDEX IF NOT EXISTS idx_e_type ON entities(type);
"""

_conn: Optional[aiosqlite.Connection] = None


async def init() -> None:
    global _conn
    config.ensure_dirs()
    _conn = await aiosqlite.connect(config.DB_PATH)
    _conn.row_factory = aiosqlite.Row
    await _conn.execute("PRAGMA foreign_keys=ON")
    await _conn.executescript(SCHEMA)
    await _conn.commit()


def conn() -> aiosqlite.Connection:
    assert _conn is not None
    return _conn


async def close() -> None:
    if _conn:
        await _conn.close()


def _dec(row: dict, *fields: str) -> dict:
    for f in fields:
        if f in row and isinstance(row[f], str):
            try:
                row[f] = json.loads(row[f])
            except Exception:
                row[f] = {}
    return row


# ---------- jobs ----------
async def create_job(kind: str, target: str, mods_total: int) -> dict:
    cur = await conn().execute(
        "INSERT INTO jobs(kind, target, mods_total) VALUES(?,?,?)", (kind, target, mods_total))
    await conn().commit()
    return await get_job(cur.lastrowid)


async def get_job(jid: int) -> Optional[dict]:
    cur = await conn().execute("SELECT * FROM jobs WHERE id=?", (jid,))
    r = await cur.fetchone()
    return dict(r) if r else None


async def list_jobs(limit: int = 100) -> list[dict]:
    cur = await conn().execute("SELECT * FROM jobs ORDER BY id DESC LIMIT ?", (limit,))
    return [dict(r) for r in await cur.fetchall()]


async def update_job(jid: int, **kw) -> Optional[dict]:
    cols, vals = [], []
    for k, v in kw.items():
        cols.append(f"{k}=?")
        vals.append(v)
    if not cols:
        return await get_job(jid)
    vals.append(jid)
    await conn().execute(f"UPDATE jobs SET {', '.join(cols)} WHERE id=?", vals)
    await conn().commit()
    return await get_job(jid)


async def delete_job(jid: int) -> None:
    await conn().execute("DELETE FROM jobs WHERE id=?", (jid,))
    await conn().commit()


# ---------- findings ----------
async def add_finding(job_id: int, cat: str, type_: str, value: str,
                      attrs: dict, entity_id: Optional[int]) -> dict:
    cur = await conn().execute(
        "INSERT INTO findings(job_id,cat,type,value,attrs,entity_id) VALUES(?,?,?,?,?,?)",
        (job_id, cat, type_, str(value)[:500], json.dumps(attrs, ensure_ascii=False), entity_id))
    await conn().commit()
    cur = await conn().execute("SELECT * FROM findings WHERE id=?", (cur.lastrowid,))
    return _dec(dict(await cur.fetchone()), "attrs")


async def job_findings(job_id: int) -> list[dict]:
    cur = await conn().execute(
        "SELECT * FROM findings WHERE job_id=? ORDER BY id", (job_id,))
    return [_dec(dict(r), "attrs") for r in await cur.fetchall()]


# ---------- graph ----------
async def upsert_entity(type_: str, value: str, label: Optional[str], attrs: dict) -> dict:
    value = str(value)[:300]
    cur = await conn().execute("SELECT * FROM entities WHERE type=? AND value=?", (type_, value))
    row = await cur.fetchone()
    if row:
        old = _dec(dict(row), "attrs")
        merged = {**old["attrs"], **attrs}
        await conn().execute("UPDATE entities SET attrs=?, label=COALESCE(?, label) WHERE id=?",
                             (json.dumps(merged, ensure_ascii=False), label, old["id"]))
        await conn().commit()
        cur = await conn().execute("SELECT * FROM entities WHERE id=?", (old["id"],))
        return _dec(dict(await cur.fetchone()), "attrs")
    cur = await conn().execute(
        "INSERT INTO entities(type,value,label,attrs) VALUES(?,?,?,?)",
        (type_, value, label, json.dumps(attrs, ensure_ascii=False)))
    await conn().commit()
    cur = await conn().execute("SELECT * FROM entities WHERE id=?", (cur.lastrowid,))
    return _dec(dict(await cur.fetchone()), "attrs")


async def upsert_edge(src: int, dst: int, rel: str, conf: float, flag: Optional[str]) -> dict:
    cur = await conn().execute(
        "SELECT * FROM edges WHERE src=? AND dst=? AND rel=?", (src, dst, rel))
    row = await cur.fetchone()
    if row:
        old = dict(row)
        await conn().execute("UPDATE edges SET conf=MAX(conf,?), flag=COALESCE(?, flag) WHERE id=?",
                             (conf, flag, old["id"]))
        await conn().commit()
        cur = await conn().execute("SELECT * FROM edges WHERE id=?", (old["id"],))
        return dict(await cur.fetchone())
    cur = await conn().execute(
        "INSERT INTO edges(src,dst,rel,conf,flag) VALUES(?,?,?,?,?)", (src, dst, rel, conf, flag))
    await conn().commit()
    cur = await conn().execute("SELECT * FROM edges WHERE id=?", (cur.lastrowid,))
    return dict(await cur.fetchone())


async def graph() -> dict:
    cap = config.NODE_CAP
    cur = await conn().execute("SELECT * FROM entities ORDER BY id LIMIT ?", (cap,))
    nodes = [_dec(dict(r), "attrs") for r in await cur.fetchall()]
    ids = {n["id"] for n in nodes}
    if nodes:
        qmarks = ",".join("?" * len(ids))
        cur = await conn().execute(f"SELECT * FROM edges WHERE src IN ({qmarks}) AND dst IN ({qmarks})",
                                   (*ids, *ids))
        edges = [dict(r) for r in await cur.fetchall()]
    else:
        edges = []
    cur = await conn().execute("SELECT COUNT(*) c FROM entities")
    total = (await cur.fetchone())["c"]
    return {"nodes": nodes, "edges": edges, "total": total, "cap": cap}


# ---------- artifacts / settings ----------
async def add_artifact(kind: str, path: str, meta: dict, job_id: Optional[int]) -> dict:
    cur = await conn().execute(
        "INSERT INTO artifacts(job_id,kind,path,meta) VALUES(?,?,?,?)",
        (job_id, kind, path, json.dumps(meta, ensure_ascii=False)))
    await conn().commit()
    cur = await conn().execute("SELECT * FROM artifacts WHERE id=?", (cur.lastrowid,))
    return _dec(dict(await cur.fetchone()), "meta")


async def get_artifact(aid: int) -> Optional[dict]:
    cur = await conn().execute("SELECT * FROM artifacts WHERE id=?", (aid,))
    r = await cur.fetchone()
    return _dec(dict(r), "meta") if r else None


async def list_artifacts(limit: int = 60) -> list[dict]:
    cur = await conn().execute(
        "SELECT * FROM artifacts WHERE kind='image' ORDER BY id DESC LIMIT ?", (limit,))
    return [_dec(dict(r), "attrs" if False else "meta") for r in await cur.fetchall()]


async def update_artifact_meta(aid: int, meta: dict) -> None:
    await conn().execute("UPDATE artifacts SET meta=? WHERE id=?",
                         (json.dumps(meta, ensure_ascii=False), aid))
    await conn().commit()


async def get_setting(key: str, default: str = "") -> str:
    cur = await conn().execute("SELECT value FROM settings WHERE key=?", (key,))
    r = await cur.fetchone()
    return r["value"] if r else default


async def set_setting(key: str, value: str) -> None:
    await conn().execute(
        "INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value))
    await conn().commit()
