"""Account-wide daily posts and UID memories, with source-aware migration."""

import hashlib
import json
import re
import sqlite3
from contextlib import closing, nullcontext

from .recent import SCHEMA as RECENT_SCHEMA
from .storage_clock import now

POST_DEFAULTS = {
    "auto_publish": False,
    "publish_time": "00:10",
    "publish_every": 1,
    "publish_unit": "day",
    "publish_anchor": "2026-01-01",
    "day": "yesterday",
    "qzone_right": 4,
    "persona_id": "",
    "provider_id": "",
    "context_session": "",
}
SCHEMA = """
CREATE TABLE IF NOT EXISTS account_settings(bot TEXT PRIMARY KEY,settings TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS day_sources(session TEXT,day TEXT,watermark INTEGER,summary TEXT,updated TEXT,PRIMARY KEY(session,day));
CREATE TABLE IF NOT EXISTS profile_facts(id TEXT PRIMARY KEY,bot TEXT,uid TEXT,session TEXT,day TEXT,name TEXT,topic TEXT,fact TEXT,evidence TEXT,origin TEXT,updated TEXT);
CREATE INDEX IF NOT EXISTS profile_uid ON profile_facts(bot,uid,day);
CREATE INDEX IF NOT EXISTS profile_source ON profile_facts(session,day);
CREATE TABLE IF NOT EXISTS forgotten_facts(id TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS profile_forget(bot TEXT,uid TEXT,cutoff INTEGER,PRIMARY KEY(bot,uid));
CREATE TABLE IF NOT EXISTS daily_posts(bot TEXT,day TEXT,draft TEXT,state TEXT,error TEXT,sources TEXT,updated TEXT,PRIMARY KEY(bot,day));
CREATE TABLE IF NOT EXISTS post_deliveries(id TEXT PRIMARY KEY,bot TEXT,day TEXT,slot TEXT,state TEXT,error TEXT,updated TEXT,UNIQUE(bot,slot));
CREATE INDEX IF NOT EXISTS post_delivery_account ON post_deliveries(bot,updated);
CREATE TABLE IF NOT EXISTS diary_notes(session TEXT,day TEXT,key TEXT,note TEXT,updated TEXT,PRIMARY KEY(session,day,key));
CREATE INDEX IF NOT EXISTS diary_note_updated ON diary_notes(updated);
"""


def validate_post(payload):
    from datetime import date

    if not isinstance(payload, dict) or set(payload) - set(POST_DEFAULTS):
        raise ValueError("动态设置包含未知字段。")
    p = dict(POST_DEFAULTS, **payload)
    if type(p["auto_publish"]) is not bool:
        raise ValueError("自动发布开关必须是布尔值。")
    if not isinstance(p["publish_time"], str) or not re.fullmatch(
        r"(?:[01]\d|2[0-3]):[0-5]\d", p["publish_time"]
    ):
        raise ValueError("发布时间必须为东八区 HH:MM。")
    if p["publish_unit"] not in ("minute", "hour", "day"):
        raise ValueError("发布间隔单位必须为分钟、小时或天。")
    maximum = {"minute": 525600, "hour": 8760, "day": 365}[p["publish_unit"]]
    if type(p["publish_every"]) is not int or not 1 <= p["publish_every"] <= maximum:
        raise ValueError(
            f"发布间隔须为 1～{maximum} { {'minute': '分钟', 'hour': '小时', 'day': '天'}[p['publish_unit']] }。"
        )
    date.fromisoformat(p["publish_anchor"])
    if (
        p["day"] not in ("today", "yesterday")
        or type(p["qzone_right"]) is not int
        or p["qzone_right"] not in (1, 4, 64)
    ):
        raise ValueError("动态日期或可见范围无效。")
    for key in ("persona_id", "provider_id", "context_session"):
        if not isinstance(p[key], str) or len(p[key]) > 200:
            raise ValueError("模型、人格或上下文会话 ID 无效。")
    return p


class GlobalStore:
    def initialize_global(self):
        if (
            not self.db.execute(
                "SELECT 1 FROM sqlite_master WHERE name='account_settings'"
            ).fetchone()
            and self.db.execute("SELECT count(*) FROM diaries").fetchone()[0]
        ):
            path = self.root / "before-global-v2.sqlite3"
            if not path.exists():
                temporary = path.with_suffix(".tmp")
                temporary.unlink(missing_ok=True)
                try:
                    with closing(sqlite3.connect(temporary)) as backup:
                        self.db.backup(backup)
                        if (
                            backup.execute("PRAGMA integrity_check").fetchone()[0]
                            != "ok"
                        ):
                            raise ValueError("升级前数据库备份校验失败。")
                    temporary.replace(path)
                finally:
                    temporary.unlink(missing_ok=True)
        self.db.executescript(SCHEMA + RECENT_SCHEMA)
        self.db.commit()
        self.migrate_global(100)

    def accounts(self):
        result = []
        for row in self.db.execute(
            "SELECT DISTINCT self_id FROM sessions ORDER BY self_id"
        ).fetchall():
            bot = row[0]
            settings = self.post_settings(bot)
            result.append({"bot": bot, "settings": settings})
        return result

    def post_settings(self, bot, payload=None):
        if not self.db.execute(
            "SELECT 1 FROM sessions WHERE self_id=?", (bot,)
        ).fetchone():
            raise ValueError("未找到该机器人账号。")
        row = self.db.execute(
            "SELECT settings FROM account_settings WHERE bot=?", (bot,)
        ).fetchone()
        settings = dict(POST_DEFAULTS, **(json.loads(row[0]) if row else {}))
        if payload is not None:
            settings = validate_post(dict(settings, **payload))
            context = settings["context_session"]
            if context and self.session(context)["self_id"] != bot:
                raise ValueError("动态上下文会话必须属于该机器人账号。")
        if not row or payload is not None:
            with self.db:
                self.db.execute(
                    "INSERT OR REPLACE INTO account_settings VALUES(?,?)",
                    (bot, json.dumps(settings)),
                )
        return settings

    def migrate_global(self, limit=20):
        cursor = self.meta("global_profiles_cursor", 0)
        rows = self.db.execute(
            "SELECT rowid AS rid,* FROM diaries WHERE rowid>? ORDER BY rowid LIMIT ?",
            (cursor, limit),
        ).fetchall()
        for row in rows:
            session = self.session(row["session"])
            if (
                not self.source(session["id"], row["day"])
                and not self.db.execute(
                    "SELECT 1 FROM profile_facts WHERE session=? AND day=? AND origin='diary' LIMIT 1",
                    (session["id"], row["day"]),
                ).fetchone()
            ):
                self.import_profile(session, row["day"], row["profile"], "legacy")
            self.set_meta("global_profiles_cursor", row["rid"])
        # Import delivery markers so an upgrade cannot repost an old daily entry.
        if self.meta("global_delivery_migrated", False):
            return
        for row in self.db.execute(
            "SELECT j.*,s.self_id FROM jobs j JOIN sessions s ON s.id=j.session WHERE j.kind='published_diary' AND j.state IN ('done','sending','unknown')"
        ).fetchall():
            with self.db:
                self.db.execute(
                    "INSERT OR IGNORE INTO daily_posts VALUES(?,?,?,?,?,?,?)",
                    (
                        row["self_id"],
                        row["day"],
                        row["detail"],
                        row["state"],
                        "从旧版发布记录迁移",
                        "[]",
                        row["updated"],
                    ),
                )
        self.set_meta("global_delivery_migrated", True)

    def import_profile(self, session, day, profile, origin):
        blocks = re.findall(
            r"([^\n]+)（用户 UID：(\d+)）\n(.*?)(?=\n\n[^\n]+（用户 UID：\d+）\n|\Z)",
            profile,
            re.DOTALL,
        )
        for name, uid, fact in blocks:
            if uid != session["self_id"] and not self.has_forgotten(
                session["self_id"], uid
            ):
                self.add_fact(
                    session,
                    day,
                    uid,
                    name.strip(),
                    "旧画像" if origin == "legacy" else "日记画像",
                    fact[:1000],
                    "日记画像摘要，原始依据见来源日记",
                    origin,
                )

    def forgot_cutoff(self, bot, uid):
        row = self.db.execute(
            "SELECT cutoff FROM profile_forget WHERE bot=? AND uid=?", (bot, uid)
        ).fetchone()
        return row[0] if row else 0

    def has_forgotten(self, bot, uid):
        return bool(
            self.db.execute(
                "SELECT 1 FROM profile_forget WHERE bot=? AND uid=?", (bot, uid)
            ).fetchone()
        )

    def add_fact(
        self,
        session,
        day,
        uid,
        name,
        topic,
        fact,
        evidence,
        origin="observed",
        commit=True,
    ):
        bot = session["self_id"]
        if str(uid) == str(bot) or not re.fullmatch(r"\d+", str(uid)):
            return
        normalized = re.sub(r"\s+", "", fact).casefold()
        identity = hashlib.sha256(
            json.dumps(
                [bot, str(uid), session["id"], day, topic, normalized],
                ensure_ascii=False,
            ).encode()
        ).hexdigest()
        if (
            origin != "manual"
            and self.db.execute(
                "SELECT 1 FROM forgotten_facts WHERE id=?", (identity,)
            ).fetchone()
        ):
            return
        with self.db if commit else nullcontext():
            self.db.execute(
                "INSERT OR REPLACE INTO profile_facts VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (
                    identity,
                    bot,
                    str(uid),
                    session["id"],
                    day,
                    name[:100],
                    topic[:80],
                    fact[:1000],
                    evidence[:300],
                    origin,
                    now().isoformat(),
                ),
            )
        return identity

    def profiles(self, bot, query="", uid="", offset=0):
        params = [bot, f"%{query}%", f"%{query}%", f"%{query}%"]
        where = "bot=? AND (uid LIKE ? OR name LIKE ? OR fact LIKE ?)"
        if uid:
            where += " AND uid=?"
            params.append(uid)
        return [
            dict(r)
            for r in self.db.execute(
                "SELECT * FROM profile_facts WHERE "
                + where
                + " ORDER BY (origin='manual') DESC,day DESC,updated DESC LIMIT 100 OFFSET ?",
                (*params, offset),
            )
        ]

    def people(self, bot, query=""):
        rows = self.db.execute(
            "SELECT uid,count(*) AS count FROM profile_facts WHERE bot=? GROUP BY uid HAVING uid LIKE ? OR max(name LIKE ? OR fact LIKE ?) ORDER BY max(updated) DESC,uid LIMIT 200",
            (bot, f"%{query}%", f"%{query}%", f"%{query}%"),
        ).fetchall()
        result = []
        for row in rows:
            latest = self.db.execute(
                "SELECT name,fact,origin FROM profile_facts WHERE bot=? AND uid=? ORDER BY (origin='manual') DESC,day DESC,updated DESC LIMIT 1",
                (bot, row["uid"]),
            ).fetchone()
            result.append(
                {
                    "uid": row["uid"],
                    "name": latest["name"],
                    "count": row["count"],
                    "preview": latest["fact"][:100],
                    "origin": latest["origin"],
                }
            )
        return result

    def person_memory(self, bot, uid, query="", chars=2500):
        rows = self.profiles(bot, query, uid)
        seen, facts = set(), []
        for row in rows:
            key = (
                row["topic"] if row["topic"] not in ("旧画像", "其他") else row["fact"]
            )
            if key in seen:
                continue
            seen.add(key)
            facts.append(
                f"[{row['day']} · {'待验证旧画像' if row['origin'] == 'legacy' else row['topic']}] {row['fact']}"
            )
        if not facts:
            return ""
        return (
            f"用户 UID：{uid}；跨会话人物记忆。优先采用较新事实和管理员修正，不主动在群聊复述私聊细节。\n"
            + "\n".join(facts)
        )[:chars]

    def diary_people(self, sid, day, snapshot):
        """Find that day's speakers, but preview their current shared facts."""
        session = self.session(sid)
        bot = session["self_id"]
        records = [
            dict(r)
            for r in self.db.execute(
                "SELECT m.sender,m.name FROM messages m JOIN (SELECT sender,max(seq) AS latest FROM messages WHERE session=? AND day=? GROUP BY sender) u ON m.seq=u.latest",
                (sid, day),
            )
        ]
        people = {
            r["sender"]: r["name"]
            for r in records
            if r["sender"] != bot and re.fullmatch(r"\d+", r["sender"])
        }
        if not records:
            for name, uid in re.findall(r"([^\n]+)（用户 UID：(\d+)）", snapshot or ""):
                if uid != bot:
                    people.setdefault(uid, name.strip())
            for row in self.db.execute(
                "SELECT uid,name FROM profile_facts WHERE session=? AND day=?",
                (sid, day),
            ):
                if row["uid"] != bot:
                    people.setdefault(row["uid"], row["name"])
        names = {s["id"]: s["settings"]["label"] or s["name"] for s in self.sessions()}
        previews = []
        for uid, name in sorted(people.items())[:30]:
            facts = self.profiles(bot, uid=uid)
            for fact in facts[:10]:
                fact["source_name"] = names.get(fact["session"], "来源会话已不存在")
            previews.append(
                {
                    "uid": uid,
                    "name": name,
                    "facts": facts[:10],
                    "has_more": len(facts) > 10,
                }
            )
        return {"account": bot, "people": previews, "total": len(people)}

    def change_fact(self, bot, identity, value=None):
        if value is not None and (
            not isinstance(value, str) or not value.strip() or len(value) > 1000
        ):
            raise ValueError("修正内容需要 1～1000 字。")
        row = self.db.execute(
            "SELECT * FROM profile_facts WHERE bot=? AND id=?", (bot, identity)
        ).fetchone()
        if not row:
            raise ValueError("画像事实不存在。")
        with self.db:
            self.db.execute(
                "INSERT OR IGNORE INTO forgotten_facts VALUES(?)", (identity,)
            )
            self.db.execute("DELETE FROM profile_facts WHERE id=?", (identity,))
            if value is not None:
                session = self.session(row["session"])
                identity = self.add_fact(
                    session,
                    now().date().isoformat(),
                    row["uid"],
                    row["name"],
                    row["topic"],
                    value.strip(),
                    "管理员修正",
                    "manual",
                    commit=False,
                )
                return dict(
                    self.db.execute(
                        "SELECT * FROM profile_facts WHERE id=?", (identity,)
                    ).fetchone()
                )

    def forget_person(self, bot, uid):
        if not re.fullmatch(r"\d+", uid) or uid == bot:
            raise ValueError("请填写非机器人自身的明确QQ UID。")
        cutoff = self.db.execute(
            "SELECT coalesce(max(seq),0) FROM messages"
        ).fetchone()[0]
        with self.db:
            self.db.execute(
                "INSERT OR IGNORE INTO forgotten_facts SELECT id FROM profile_facts WHERE bot=? AND uid=?",
                (bot, uid),
            )
            self.db.execute(
                "DELETE FROM profile_facts WHERE bot=? AND uid=?", (bot, uid)
            )
            self.db.execute(
                "INSERT OR REPLACE INTO profile_forget VALUES(?,?,?)",
                (bot, uid, cutoff),
            )

    def source(self, sid, day):
        row = self.db.execute(
            "SELECT * FROM day_sources WHERE session=? AND day=?", (sid, day)
        ).fetchone()
        return dict(row) if row else None

    def save_source(self, sid, day, watermark, summary, commit=True):
        with self.db if commit else nullcontext():
            self.db.execute(
                "INSERT OR REPLACE INTO day_sources VALUES(?,?,?,?,?)",
                (sid, day, watermark, summary, now().isoformat()),
            )

    def post(self, bot, day):
        row = self.db.execute(
            "SELECT * FROM daily_posts WHERE bot=? AND day=?", (bot, day)
        ).fetchone()
        return dict(row) if row else None

    def deliveries(self, bot, day):
        return [
            dict(row)
            for row in self.db.execute(
                "SELECT * FROM post_deliveries WHERE bot=? AND day=? ORDER BY rowid DESC LIMIT 20",
                (bot, day),
            )
        ]

    def scheduled_delivery(self, bot, slot):
        row = self.db.execute(
            "SELECT * FROM post_deliveries WHERE bot=? AND slot=?", (bot, slot)
        ).fetchone()
        return dict(row) if row else None

    def last_delivery(self, bot):
        row = self.db.execute(
            "SELECT * FROM post_deliveries WHERE bot=? AND state IN ('done','sending','unknown') ORDER BY rowid DESC LIMIT 1",
            (bot,),
        ).fetchone()
        return dict(row) if row else None

    def last_post_attempt(self, bot):
        row = self.db.execute(
            "SELECT * FROM post_deliveries WHERE bot=? ORDER BY rowid DESC LIMIT 1",
            (bot,),
        ).fetchone()
        return dict(row) if row else None

    def mark_delivery(self, identity, bot, day, slot, state, error="", current=None):
        with self.db:
            self.db.execute(
                "INSERT INTO post_deliveries VALUES(?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET state=excluded.state,error=excluded.error,updated=excluded.updated",
                (
                    identity,
                    bot,
                    day,
                    slot,
                    state,
                    error,
                    (current or now()).isoformat(),
                ),
            )
            # Only recent attempts are needed for feedback and interval deduplication.
            self.db.execute(
                "DELETE FROM post_deliveries WHERE bot=? AND state NOT IN ('sending','unknown') AND id NOT IN (SELECT id FROM post_deliveries WHERE bot=? ORDER BY rowid DESC LIMIT 500)",
                (bot, bot),
            )

    def save_post(self, bot, day, draft, state="draft", error="", sources=None):
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO daily_posts VALUES(?,?,?,?,?,?,?)",
                (
                    bot,
                    day,
                    draft,
                    state,
                    error,
                    json.dumps(sources or [], ensure_ascii=False),
                    now().isoformat(),
                ),
            )

    def delete_global_source(self, sid, day):
        bot = self.session(sid)["self_id"]
        with self.db:
            self.db.execute(
                "DELETE FROM profile_facts WHERE session=? AND day=? AND origin!='manual'",
                (sid, day),
            )
            self.db.execute(
                "DELETE FROM day_sources WHERE session=? AND day=?", (sid, day)
            )
            self.db.execute(
                "UPDATE daily_posts SET draft='',error='来源日记已删除，请重新生成草稿',sources='[]' WHERE bot=? AND day=?",
                (bot, day),
            )
