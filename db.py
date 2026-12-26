"""SQLite storage, with transactional backup import and a separate credentials store."""
from contextlib import contextmanager
import datetime as dt
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import uuid

from engine import text
from optimizer_context import options as optimization_options
from sqlite_util import SqliteHandle

KINDS = ("favorite", "template", "history")
IDENTIFIER = re.compile(r"[a-f0-9]{32}|[a-f0-9]{64}")
SOURCE_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,79}")


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="microseconds")


def serialized(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def clean_draft(draft):
    if not isinstance(draft, dict):
        return {}
    answers = draft.get("answers", {})
    opt = draft.get("optimization")
    extra_opt = {}
    if isinstance(opt, dict) and opt:
        try:
            extra_opt = {"optimization": optimization_options(opt)}
            for field in ("local_first","allow_methods"):
                if field not in opt:
                    extra_opt["optimization"].pop(field, None)
        except ValueError:
            extra_opt = {}
    return {
        "requirement": text(draft.get("requirement")),
        **({"target":text(draft.get("target"),40)} if draft.get("target") else {}),
        **extra_opt,
        "tool": text(draft.get("tool"), 40),
        "scenario": text(draft.get("scenario"), 40),
        "answers": {key: text(answers.get(key), 1500) for key in
                    ("goal", "scope", "limits", "edge", "accept", "align")} if isinstance(answers, dict) else {},
        "principles": [text(key, 60) for key in draft.get("principles", [])[:20]]
                       if isinstance(draft.get("principles"), list) else [],
        "terms": [text(key, 60) for key in draft.get("terms", [])[:40]]
                 if isinstance(draft.get("terms"), list) else [],
    }


def checked_entry(data, required_kind=None):
    if not isinstance(data, dict):
        raise ValueError("记录格式有误。")
    kind = data.get("kind", required_kind)
    body, title = text(data.get("body"), 32000), text(data.get("title"), 150)
    if kind not in KINDS or (required_kind and kind != required_kind) or not title or not body:
        raise ValueError("请填写记录标题和内容。")
    return kind, title, body, clean_draft(data.get("draft"))


def _clone_draft(draft):
    if not isinstance(draft, dict):
        return {}
    out = dict(draft)
    for k in ("answers", "optimization"):
        if isinstance(out.get(k), dict):
            out[k] = dict(out[k])
    for k in ("principles", "terms"):
        if isinstance(out.get(k), list):
            out[k] = list(out[k])
    return out


def _clone_entry(row):
    return {**row, "draft": _clone_draft(row["draft"])}


class Store:
    def __init__(self, root):
        root = Path(root)
        root.mkdir(parents=True, exist_ok=True)
        self.path = root / "xv.sqlite3"
        self._db = SqliteHandle(self.path)
        self._cache_version = None
        self._list_cache = {}
        self._notes_cache = None
        self._settings_cache = None
        with self.connection() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS entries (
                    id TEXT PRIMARY KEY, kind TEXT NOT NULL, title TEXT NOT NULL,
                    body TEXT NOT NULL, draft TEXT NOT NULL, updated TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS entries_kind_updated ON entries(kind, updated DESC);
                CREATE TABLE IF NOT EXISTS notes (
                    source_id TEXT PRIMARY KEY, note TEXT NOT NULL, bookmarked INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS compile_runs (
                    id TEXT PRIMARY KEY, parent_id TEXT, requirement TEXT NOT NULL,
                    target TEXT NOT NULL, result TEXT NOT NULL, created TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY, value TEXT NOT NULL
                );
            """)

    def connection(self):
        return self._db.connection()

    def close(self):
        self._db.close()

    def _sync_cache(self):
        ver = self._db.version()
        if ver is None or ver != self._cache_version:
            self._cache_version = ver
            self._list_cache.clear()
            self._notes_cache = None
            self._settings_cache = None
        return ver

    @staticmethod
    def entry(row):
        result = dict(row)
        result["draft"] = json.loads(result["draft"])
        return result

    def list(self, kind="", query="", offset=0):
        if kind and kind not in KINDS:
            raise ValueError("无效的记录类型。")
        terms = text(query, 200).casefold().split()
        key = (kind, tuple(terms), offset)
        with self._db.lock:
            ver = self._sync_cache()
            cached = self._list_cache.get(key) if ver is not None else None
            if cached is None:
                with self.connection() as conn:
                    if not terms:
                        rows = conn.execute("""
                            SELECT * FROM entries WHERE (? = '' OR kind = ?)
                            ORDER BY updated DESC, id LIMIT 101 OFFSET ?
                        """, (kind, kind, offset)).fetchall()
                        entries = [self.entry(row) for row in rows]
                    else:
                        rows = conn.execute("""
                            SELECT * FROM entries WHERE (? = '' OR kind = ?)
                            ORDER BY updated DESC, id
                        """, (kind, kind))
                        filtered = (row for row in rows if all(
                            word in (row["title"] + " " + row["body"]).casefold() for word in terms
                        ))
                        from itertools import islice
                        entries = [self.entry(row) for row in islice(filtered, offset, offset + 101)]
                cached = {"items": entries[:100], "more": len(entries) > 100}
                if ver is not None:
                    if len(self._list_cache) >= 64:
                        self._list_cache.clear()
                    self._list_cache[key] = cached
            return {"items": [_clone_entry(row) for row in cached["items"]], "more": cached["more"]}

    def save(self, data):
        kind, title, body, draft = checked_entry(data)
        entry_id = data.get("id")
        if kind == "history":
            entry_id = hashlib.sha256(serialized([body, draft]).encode("utf-8")).hexdigest()
        if entry_id is not None and (not isinstance(entry_id, str) or not IDENTIFIER.fullmatch(entry_id)):
            raise ValueError("无效的记录编号。")
        updated = now()
        with self.connection() as conn:
            if kind == "history":
                conn.execute("INSERT OR IGNORE INTO entries VALUES (?, ?, ?, ?, ?, ?)",
                             (entry_id, kind, title, body, serialized(draft), updated))
            elif entry_id:
                changed = conn.execute("""
                    UPDATE entries SET title=?,body=?,draft=?,updated=? WHERE id=? AND kind=?
                """, (title, body, serialized(draft), updated, entry_id, kind))
                if changed.rowcount != 1:
                    raise ValueError("该记录已不存在。")
            else:
                entry_id = uuid.uuid4().hex
                conn.execute("INSERT INTO entries VALUES (?,?,?,?,?,?)",
                             (entry_id, kind, title, body, serialized(draft), updated))
            row = conn.execute("SELECT * FROM entries WHERE id=?", (entry_id,)).fetchone()
            return self.entry(row)

    def compile_run(self, entry_id):
        if not isinstance(entry_id,str) or not IDENTIFIER.fullmatch(entry_id):
            return None
        with self.connection() as conn:
            row=conn.execute("SELECT * FROM compile_runs WHERE id=?",(entry_id,)).fetchone()
        if row is None:
            return None
        return {**dict(row),"result":json.loads(row["result"])}

    def save_compile(self, requirement, target, result, parent_id=None):
        entry_id=uuid.uuid4().hex
        created=now()
        title=requirement.splitlines()[0][:100]
        draft={"requirement":requirement,"target":target,"revision_id":entry_id}
        if "optimization" in result:
            draft["optimization"] = result["optimization"]
        with self.connection() as conn:
            conn.execute("INSERT INTO compile_runs VALUES (?,?,?,?,?,?)",
                         (entry_id,parent_id,requirement,target,serialized(result),created))
            conn.execute("INSERT INTO entries VALUES (?,?,?,?,?,?)",
                         (entry_id,"history",title,result["compiled_prompt"],serialized(draft),created))
        return entry_id

    def delete(self, entry_id):
        if not isinstance(entry_id, str) or not IDENTIFIER.fullmatch(entry_id):
            raise ValueError("无效的记录编号。")
        with self.connection() as conn:
            conn.execute("DELETE FROM entries WHERE id=?", (entry_id,))
            conn.execute("DELETE FROM compile_runs WHERE id=?", (entry_id,))

    def notes(self):
        with self._db.lock:
            ver = self._sync_cache()
            if ver is None or self._notes_cache is None:
                with self.connection() as conn:
                    rows = conn.execute("SELECT * FROM notes").fetchall()
                data = {
                    row["source_id"]: {"note": row["note"], "bookmarked": bool(row["bookmarked"])} for row in rows
                }
                if ver is not None:
                    self._notes_cache = data
                return {k: dict(v) for k, v in data.items()}
            return {k: dict(v) for k, v in self._notes_cache.items()}

    def set_note(self, source_id, note, bookmarked):
        if not isinstance(source_id, str) or not SOURCE_ID.fullmatch(source_id):
            raise ValueError("无效的知识条目。")
        if not isinstance(note, str) or not isinstance(bookmarked, bool):
            raise ValueError("无效的笔记格式。")
        with self.connection() as conn:
            conn.execute("""
                INSERT INTO notes VALUES (?,?,?)
                ON CONFLICT(source_id) DO UPDATE SET note=excluded.note, bookmarked=excluded.bookmarked
            """, (source_id, text(note, 8000), int(bookmarked)))

    @staticmethod
    def read_profiles(conn):
        keys = {"cli_path","codex_network","endpoint","model","effort","thinking","currency","input_price","cache_price","output_price"}
        row = conn.execute("SELECT value FROM settings WHERE key='ai'").fetchone()
        value = json.loads(row["value"]) if row else {}
        active = value.get("active_provider",value.get("provider","codex"))
        raw = value.get("profiles")
        if not isinstance(raw,dict):
            raw = {active:value} if row else {}
        return {"active_provider":active,"enabled":value.get("enabled") is True,
                "profiles":{name:{key:config[key] for key in keys & config.keys()}
                            for name,config in raw.items() if isinstance(config,dict)}}

    def settings_profiles(self):
        with self._db.lock:
            ver = self._sync_cache()
            if ver is None or self._settings_cache is None:
                with self.connection() as conn:
                    c = self.read_profiles(conn)
                if ver is not None:
                    self._settings_cache = c
            else:
                c = self._settings_cache
            return {"active_provider": c["active_provider"], "enabled": c["enabled"],
                    "profiles": {k: dict(v) for k, v in c["profiles"].items()}}

    def settings(self):
        value = self.settings_profiles()
        active = value["active_provider"]
        return {"provider":active,"enabled":value["enabled"],**value["profiles"].get(active,{})}

    def set_settings(self, value):
        with self.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            settings = self.read_profiles(conn)
            active = value["provider"]
            settings["active_provider"],settings["enabled"] = active,value["enabled"]
            settings["profiles"][active] = {key:entry for key,entry in value.items() if key not in ("provider","enabled")}
            conn.execute("INSERT OR REPLACE INTO settings VALUES ('ai',?)",(serialized(settings),))
            self._db.bump()

    def backup(self):
        with self.connection() as conn:
            conn.execute("BEGIN")
            rows = conn.execute("SELECT * FROM entries ORDER BY updated, id").fetchall()
            notes = conn.execute("SELECT * FROM notes ORDER BY source_id").fetchall()
        return {"schema": 1, "app": "XvPromptStudio", "entries": [self.entry(row) for row in rows],
                "notes": [dict(row) for row in notes]}

    def import_backup(self, backup):
        if not isinstance(backup, dict) or backup.get("schema") != 1 or backup.get("app") != "XvPromptStudio":
            raise ValueError("请选择 Xv 导出的版本 1 JSON 备份。")
        entries = backup.get("entries")
        notes = backup.get("notes")
        if not isinstance(entries, list) or not isinstance(notes, list):
            raise ValueError("备份中的记录或笔记格式有误。")
        if len(entries) > 50_000 or len(notes) > 10_000:
            raise ValueError("备份的记录数量超出支持范围。")

        validated = []
        checked_notes = []
        for item in entries:
            kind, title, body, draft = checked_entry(item)
            entry_id = item.get("id")
            updated = item.get("updated")
            if not isinstance(entry_id, str) or not IDENTIFIER.fullmatch(entry_id) or not isinstance(updated, str):
                raise ValueError("备份记录的编号或时间格式有误。")
            try:
                timestamp = dt.datetime.fromisoformat(updated)
                if timestamp.tzinfo is None:
                    raise ValueError()
                updated = timestamp.astimezone(dt.timezone.utc).isoformat(timespec="microseconds")
            except (ValueError, OverflowError):
                raise ValueError("备份中的记录时间有误。") from None
            validated.append((entry_id, kind, title, body, serialized(draft), updated))
        for item in notes:
            if not isinstance(item, dict):
                raise ValueError("备份中的笔记格式有误。")
            sid, note, marked = item.get("source_id"), item.get("note"), item.get("bookmarked")
            if not isinstance(sid, str) or not SOURCE_ID.fullmatch(sid) or not isinstance(note, str) or marked not in (0, 1):
                raise ValueError("备份中的笔记格式有误。")
            checked_notes.append((sid, text(note, 8000), int(marked)))

        with self.connection() as conn:
            before = conn.total_changes
            conn.executemany("INSERT OR IGNORE INTO entries VALUES (?,?,?,?,?,?)", validated)
            conn.executemany("INSERT OR IGNORE INTO notes VALUES (?,?,?)", checked_notes)
            return conn.total_changes - before
