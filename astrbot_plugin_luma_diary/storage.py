"""Independent storage; no dependency on AstrBot conversation tables.

SQLite is the source of truth. TXT files are materialized atomically and can
always be rebuilt from SQLite after an interrupted write.
"""

import hashlib
import json
import re
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path

from .global_store import GlobalStore
from .recent import RecentStore
from .storage_clock import CST, now

DEFAULTS = {
    "auto_write": False,
    "auto_share": False,
    "include_in_dynamic": True,
    "write_time": "23:50",
    "write_day": "today",
    "auto_publish": False,
    "publish_time": "23:55",
    "publish_every": 1,
    "publish_anchor": "2026-01-01",
    "qzone_right": 4,
    "label": "",
}


def parse_day(value, current=None):
    today = (current or now()).date()
    value = (value or "今天").strip()
    aliases = {"今天": 0, "今日": 0, "昨天": 1, "昨日": 1, "前天": 2}
    if value in aliases:
        return (today - timedelta(days=aliases[value])).isoformat()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError("日期请使用今天、昨天、前天或 YYYY-MM-DD。")
    parsed = date.fromisoformat(value)
    if parsed > today:
        raise ValueError("不能操作未来的日记。")
    return parsed.isoformat()


def validate_settings(payload):
    unknown = set(payload) - set(DEFAULTS)
    if unknown:
        raise ValueError("未知设置：" + ", ".join(sorted(unknown)))
    result = dict(DEFAULTS, **payload)
    for key in ("auto_write", "auto_publish", "auto_share", "include_in_dynamic"):
        if type(result[key]) is not bool:
            raise ValueError("开关必须是布尔值。")
    for key in ("write_time", "publish_time"):
        if not isinstance(result[key], str) or not re.fullmatch(
            r"(?:[01]\d|2[0-3]):[0-5]\d", result[key]
        ):
            raise ValueError("时间必须为东八区 HH:MM。")
    if (
        type(result["publish_every"]) is not int
        or not 1 <= result["publish_every"] <= 365
    ):
        raise ValueError("发布频率必须为 1～365 天。")
    date.fromisoformat(result["publish_anchor"])
    if result["qzone_right"] not in (1, 4, 64):
        raise ValueError("空间可见范围只能为所有人、好友或仅自己。")
    if result["write_day"] not in ("today", "yesterday"):
        raise ValueError("写作日期只能为当天或前一天。")
    if not isinstance(result["label"], str) or len(result["label"]) > 100:
        raise ValueError("会话名称最长 100 字。")
    return result


class Store(GlobalStore, RecentStore):
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.root / "diary.sqlite3")
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            PRAGMA secure_delete=ON;
            CREATE TABLE IF NOT EXISTS sessions (
                id TEXT PRIMARY KEY, platform TEXT, self_id TEXT, kind TEXT,
                target TEXT, umo TEXT, name TEXT, settings TEXT NOT NULL DEFAULT '{}'
            );
            CREATE TABLE IF NOT EXISTS messages (
                seq INTEGER PRIMARY KEY AUTOINCREMENT, session TEXT, mid TEXT,
                day TEXT, ts REAL, sender TEXT, name TEXT, text TEXT,
                UNIQUE(session, mid)
            );
            CREATE INDEX IF NOT EXISTS message_day ON messages(session, day, ts);
            CREATE TABLE IF NOT EXISTS diaries (
                session TEXT, day TEXT, body TEXT, profile TEXT, watermark INTEGER,
                updated TEXT, PRIMARY KEY(session, day)
            );
            CREATE TABLE IF NOT EXISTS jobs (
                session TEXT, kind TEXT, day TEXT, state TEXT, detail TEXT,
                updated TEXT, PRIMARY KEY(session, kind, day)
            );
            CREATE TABLE IF NOT EXISTS deleted_days (
                session TEXT, day TEXT, cutoff REAL, PRIMARY KEY(session,day)
            );
            CREATE TABLE IF NOT EXISTS plugin_meta (
                key TEXT PRIMARY KEY, value TEXT NOT NULL
            );
        """)
        self.db.commit()

        try:
            self.initialize_global()
        except BaseException:
            self.db.close()
            raise

    def touch(self, platform, self_id, kind, target, umo, name):
        sid = hashlib.sha256(
            json.dumps([platform, self_id, kind, target]).encode()
        ).hexdigest()[:24]
        with self.db:
            self.db.execute(
                "INSERT INTO sessions(id,platform,self_id,kind,target,umo,name) "
                "VALUES(?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET umo=excluded.umo, "
                "name=excluded.name",
                (sid, platform, self_id, kind, target, umo, name),
            )
        return sid

    def session(self, sid):
        row = self.db.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
        if row is None:
            raise ValueError("未找到会话，请先在该群聊/私聊发送一条消息。")
        obj = dict(row)
        obj["settings"] = dict(DEFAULTS, **json.loads(obj["settings"]))
        return obj

    def sessions(self):
        return [self.session(r[0]) for r in self.db.execute("SELECT id FROM sessions")]

    def settings(self, sid, payload):
        settings = validate_settings(dict(self.session(sid)["settings"], **payload))
        with self.db:
            self.db.execute(
                "UPDATE sessions SET settings=? WHERE id=?", (json.dumps(settings), sid)
            )
        return settings

    def record(self, sid, mid, ts, sender, name, text):
        if not text.strip():
            return
        day = datetime.fromtimestamp(ts, CST).date().isoformat()
        deleted = self.db.execute(
            "SELECT cutoff FROM deleted_days WHERE session=? AND day=?", (sid, day)
        ).fetchone()
        if deleted and ts <= deleted[0]:
            return
        with self.db:
            self.db.execute(
                "INSERT OR IGNORE INTO messages(session,mid,day,ts,sender,name,text) "
                "VALUES(?,?,?,?,?,?,?)",
                (sid, str(mid), day, ts, str(sender), name, text),
            )

    def record_history(self, sid, mid, ts, sender, name, text, self_id):
        if str(sender) == str(self_id):
            if self.db.execute(
                "SELECT 1 FROM messages WHERE session=? AND mid=?", (sid, str(mid))
            ).fetchone():
                return
            day = datetime.fromtimestamp(ts, CST).date().isoformat()
            deleted = self.db.execute(
                "SELECT cutoff FROM deleted_days WHERE session=? AND day=?", (sid, day)
            ).fetchone()
            if deleted and ts <= deleted[0]:
                return
            # Successful outgoing hooks have no OneBot message ID. Reconcile a
            # matching local capture with the protocol's real ID, one-to-one.
            row = self.db.execute(
                "SELECT seq,mid FROM messages WHERE session=? AND sender=? AND text=? "
                "AND mid LIKE 'bot:%' AND abs(ts-?)<=15 ORDER BY abs(ts-?),seq LIMIT 1",
                (sid, str(sender), text, ts, ts),
            ).fetchone()
            if row:
                with self.db:
                    self.db.execute(
                        "UPDATE messages SET mid=?,ts=?,day=?,name=? WHERE seq=?",
                        (str(mid), ts, day, name, row[0]),
                    )
                    self.db.execute(
                        "INSERT OR IGNORE INTO message_links SELECT session,?,target,kind,ref FROM message_links WHERE session=? AND mid=?",
                        (str(mid), sid, row[1]),
                    )
                    self.db.execute(
                        "DELETE FROM message_links WHERE session=? AND mid=?",
                        (sid, row[1]),
                    )
                return
        self.record(sid, mid, ts, sender, name, text)

    def meta(self, key, default=None):
        row = self.db.execute(
            "SELECT value FROM plugin_meta WHERE key=?", (key,)
        ).fetchone()
        return json.loads(row[0]) if row else default

    def set_meta(self, key, value):
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO plugin_meta VALUES(?,?)",
                (key, json.dumps(value, ensure_ascii=False)),
            )

    def cleanup_raw(self, days, clean_unwritten=False, current=None):
        if not days:
            return {
                "deleted": 0,
                "protected": 0,
                "cutoff": None,
                "at": now().isoformat(),
            }
        current = current or now()
        cutoff = (current.date() - timedelta(days=days - 1)).isoformat()
        condition = (
            ""
            if clean_unwritten
            else " AND EXISTS (SELECT 1 FROM diaries d WHERE d.session=m.session AND d.day=m.day)"
        )
        protected = self.db.execute(
            "SELECT count(*) FROM messages m WHERE day<? AND NOT EXISTS (SELECT 1 FROM diaries d WHERE d.session=m.session AND d.day=m.day)",
            (cutoff,),
        ).fetchone()[0]
        with self.db:
            # End-of-day tombstones stop history backfill from resurrecting the
            # exact raw records just removed by retention.
            for sid, day in self.db.execute(
                "SELECT session,day FROM messages m WHERE day<?"
                + condition
                + " GROUP BY session,day",
                (cutoff,),
            ).fetchall():
                end = (
                    datetime.combine(
                        date.fromisoformat(day) + timedelta(days=1),
                        datetime.min.time(),
                        CST,
                    ).timestamp()
                    - 0.000001
                )
                self.db.execute(
                    "INSERT INTO deleted_days VALUES(?,?,?) ON CONFLICT(session,day) DO UPDATE SET cutoff=max(cutoff,excluded.cutoff)",
                    (sid, day, end),
                )
            cursor = self.db.execute(
                "DELETE FROM messages AS m WHERE day<?" + condition, (cutoff,)
            )
            self.remove_orphan_links()
        return {
            "deleted": cursor.rowcount,
            "protected": 0 if clean_unwritten else protected,
            "cutoff": cutoff,
            "at": current.isoformat(),
        }

    def messages(self, sid, day):
        return [
            dict(r)
            for r in self.db.execute(
                "SELECT * FROM messages WHERE session=? AND day=? ORDER BY ts,seq",
                (sid, day),
            )
        ]

    def diary(self, sid, day):
        row = self.db.execute(
            "SELECT * FROM diaries WHERE session=? AND day=?", (sid, day)
        ).fetchone()
        return dict(row) if row else None

    def diaries(self, sid, query="", limit=100, offset=0):
        return [
            dict(r)
            for r in self.db.execute(
                "SELECT day,substr(body,1,180) AS preview,updated FROM diaries "
                "WHERE session=? AND (day LIKE ? OR body LIKE ?) ORDER BY day DESC LIMIT ? OFFSET ?",
                (sid, f"%{query}%", f"%{query}%", limit, offset),
            )
        ]

    def diary_neighbors(self, sid, day):
        previous = self.db.execute(
            "SELECT max(day) FROM diaries WHERE session=? AND day<?", (sid, day)
        ).fetchone()[0]
        following = self.db.execute(
            "SELECT min(day) FROM diaries WHERE session=? AND day>?", (sid, day)
        ).fetchone()[0]
        return {"previous_day": previous, "next_day": following}

    def save(self, sid, day, body, profile, watermark):
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO diaries VALUES(?,?,?,?,?,?)",
                (sid, day, body, profile, watermark, now().isoformat()),
            )
        return self.materialize(sid, day)

    def materialize(self, sid, day):
        # Validate before constructing a path, including calls from Web API.
        self.session(sid)
        day = parse_day(day)
        row = self.diary(sid, day)
        if not row:
            raise ValueError(f"{day} 还没有日记。")
        folder = self.root / "diaries" / sid
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{day}.txt"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(row["body"], encoding="utf-8")
        tmp.replace(path)
        return path

    def delete(self, sid, day):
        self.session(sid)
        day = parse_day(day)
        found = self.diary(sid, day) is not None
        self.delete_global_source(sid, day)
        # Purge raw inputs too so an automated job cannot resurrect a deleted day.
        with self.db:
            self.db.execute("DELETE FROM diaries WHERE session=? AND day=?", (sid, day))
            self.db.execute(
                "DELETE FROM diary_notes WHERE session=? AND day=?", (sid, day)
            )
            self.db.execute(
                "DELETE FROM jobs WHERE session=? AND day=? AND kind='diary_write'",
                (sid, day),
            )
            self.db.execute(
                "DELETE FROM messages WHERE session=? AND day=?", (sid, day)
            )
            self.remove_orphan_links()
            # Keep only delivery markers, removing cached drafts and result text.
            self.db.execute(
                "UPDATE jobs SET detail='' WHERE session=? AND kind!='diary_write'",
                (sid,),
            )
            self.db.execute(
                "INSERT OR REPLACE INTO deleted_days VALUES(?,?,?)",
                (sid, day, now().timestamp()),
            )
        for ext in ("txt", "tmp"):
            (self.root / "diaries" / sid / f"{day}.{ext}").unlink(missing_ok=True)
        self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return found

    def memory(self, sid, count, chars, query=""):
        # Profiles are derived per diary, so deletion removes them immediately.
        rows = self.db.execute(
            "SELECT day,body,profile FROM diaries WHERE session=? AND (body LIKE ? OR profile LIKE ?) "
            "ORDER BY day DESC LIMIT ?",
            (sid, f"%{query}%", f"%{query}%", count),
        ).fetchall()
        if not rows:
            return ""
        # Allocate equal space per date so a long latest entry cannot starve earlier memories.
        budget = max(100, chars // len(rows))
        return "\n\n".join(f"[{r['day']}]\n日记：{r['body']}"[:budget] for r in rows)[
            :chars
        ]

    def job(self, sid, kind, day):
        r = self.db.execute(
            "SELECT * FROM jobs WHERE session=? AND kind=? AND day=?", (sid, kind, day)
        ).fetchone()
        return dict(r) if r else None

    def mark(self, sid, kind, day, state, detail=""):
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO jobs VALUES(?,?,?,?,?,?)",
                (sid, kind, day, state, detail, now().isoformat()),
            )

    def jobs(self, sid):
        return [
            dict(r)
            for r in self.db.execute(
                "SELECT * FROM jobs WHERE session=? ORDER BY updated DESC LIMIT 30",
                (sid,),
            )
        ]

    def close(self):
        self.db.close()
