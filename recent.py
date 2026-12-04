"""Small UID-related raw chat excerpts for per-request memory injection."""

import re
from datetime import datetime, timedelta

from .storage_clock import CST, now

SCHEMA = """
CREATE TABLE IF NOT EXISTS message_links(session TEXT,mid TEXT,target TEXT,kind TEXT,ref TEXT,PRIMARY KEY(session,mid,target,kind,ref));
CREATE INDEX IF NOT EXISTS message_link_target ON message_links(target,session,mid);
CREATE INDEX IF NOT EXISTS message_recent_time ON messages(ts);
CREATE INDEX IF NOT EXISTS message_session_time ON messages(session,ts,seq);
"""


class RecentStore:
    def record_links(self, sid, mid, segments=(), components=(), response_to=""):
        mid = str(mid)
        if not self.db.execute(
            "SELECT 1 FROM messages WHERE session=? AND mid=?", (sid, mid)
        ).fetchone():
            return
        links = set()

        def add(target, kind, ref=""):
            target = str(target or "")
            if target.isdigit() and int(target) > 0:
                links.add((sid, mid, target, kind, str(ref or "")))

        add(response_to, "response")
        for segment in segments if isinstance(segments, list) else []:
            data = segment.get("data", {})
            if segment.get("type") == "at":
                add(data.get("qq"), "at")
            elif segment.get("type") == "reply":
                ref = str(data.get("id", ""))
                row = self.db.execute(
                    "SELECT sender FROM messages WHERE session=? AND mid=?", (sid, ref)
                ).fetchone()
                if row:
                    add(row[0], "reply", ref)
        for component in components:
            kind = str(getattr(component, "type", "")).lower()
            if kind.endswith("at") or kind == "at":
                add(getattr(component, "qq", None), "at")
            elif kind.endswith("reply"):
                add(
                    getattr(component, "sender_id", None),
                    "reply",
                    getattr(component, "id", ""),
                )
        if links:
            with self.db:
                self.db.executemany(
                    "INSERT OR IGNORE INTO message_links VALUES(?,?,?,?,?)", links
                )

    def remove_orphan_links(self):
        self.db.execute(
            "DELETE FROM message_links WHERE NOT EXISTS (SELECT 1 FROM messages m WHERE m.session=message_links.session AND m.mid=message_links.mid)"
        )

    def recent_person_chat(
        self,
        bot,
        uid,
        current_sid="",
        current_mid="",
        hours=24,
        count=8,
        chars=1200,
        current=None,
        include_current=True,
        terms=(),
        rank=None,
        excluded=None,
    ):
        current = current or now()
        end = current.timestamp()
        start = (current - timedelta(hours=hours)).timestamp()
        if not str(uid).isdigit() or str(uid) == str(bot) or chars < 80 or count < 1:
            return ""
        forgotten = self.forgot_cutoff(bot, uid)
        source_session = self.session(current_sid) if current_sid else None
        query = """SELECT m.*,s.kind,s.target,s.name AS session_name FROM messages m JOIN sessions s ON s.id=m.session
            WHERE s.self_id=? AND m.ts BETWEEN ? AND ? AND m.seq>? AND (s.kind='group' OR s.target=?) AND NOT (m.session=? AND m.mid=?)
            AND (m.sender=? OR (s.kind='private' AND s.target=?) OR EXISTS (SELECT 1 FROM message_links l WHERE l.session=m.session AND l.mid=m.mid AND l.target=?)
                OR m.text LIKE ? OR m.text LIKE ? OR m.text LIKE ?)"""
        params = [
            bot,
            start,
            end,
            forgotten,
            uid,
            current_sid,
            str(current_mid),
            uid,
            uid,
            uid,
            f"%[@{uid}]%",
            f"%@%({uid})%",
            f"%[CQ:at,qq={uid}]%",
        ]
        if source_session and not include_current:
            query += " AND NOT (s.kind=? AND s.target=?)"
            params.extend([source_session["kind"], source_session["target"]])
        if terms:
            query += (
                " AND (" + " OR ".join("instr(lower(m.text),?)>0" for _ in terms) + ")"
            )
            params.extend(terms)
        query += " ORDER BY "
        if source_session and source_session["kind"] == "private":
            query += "(s.kind='private' AND s.target=?) ASC,"
            params.append(source_session["target"])
        query += "m.ts DESC,m.seq DESC LIMIT ?"
        params.append(min(240, count * 12))
        anchors = [dict(r) for r in self.db.execute(query, params)]
        if rank:
            anchors.sort(key=lambda row: rank(row["text"]), reverse=True)
        picked, seen = [], set()
        used, seen_sources = 0, {}

        def take(row, relation):
            nonlocal used
            if row["seq"] <= forgotten:
                return False
            if row["session"] == current_sid and str(row["mid"]) == str(current_mid):
                return False
            if (
                source_session
                and str(row["mid"]) == str(current_mid)
                and (row["kind"], row["target"])
                == (source_session["kind"], source_session["target"])
            ):
                return False
            key = (row["kind"], row["target"], row["mid"], row["sender"])
            text = row["text"].strip()
            normalized = re.sub(r"\W+", "", text).lower()
            if excluded is not None and any(
                normalized and normalized in item for item in excluded
            ):
                return False
            if key in seen or not text or re.fullmatch(r"(?:\[[^\]]+\]\s*)+", text):
                return False
            source = f"{'群聊' if row['kind'] == 'group' else '私聊'} {row['session_name']}({row['target']})"
            role = (
                "机器人自己"
                if row["sender"] == str(bot)
                else f"{row['name']} UID {row['sender']}"
            )
            prefix = f"[{datetime.fromtimestamp(row['ts'], CST):%m-%d %H:%M} · {source} · {role} · {relation}] "
            available = min(240, chars - used - len(prefix) - 1)
            if available < 12 or len(picked) >= count:
                return False
            snippet = text if len(text) <= available else text[: available - 1] + "…"
            line = prefix + snippet
            picked.append((row["ts"], row["seq"], line))
            seen.add(key)
            if excluded is not None:
                excluded.add(normalized)
            used += len(line) + 1
            return True

        for anchor in anchors:
            conversation = (anchor["kind"], anchor["target"])
            if seen_sources.get(conversation, 0) >= 3:
                continue
            relation = (
                "本人发言"
                if anchor["sender"] == str(uid)
                else "发给本人的私聊"
                if anchor["kind"] == "private"
                else "明确@/引用/回复关联此UID"
            )
            if not take(anchor, relation):
                continue
            seen_sources[conversation] = seen_sources.get(conversation, 0) + 1
            # A quoted message supplies context even when it is not adjacent.
            for link in self.db.execute(
                "SELECT ref FROM message_links WHERE session=? AND mid=? AND target=? AND kind='reply'",
                (anchor["session"], anchor["mid"], uid),
            ):
                reference = self.db.execute(
                    "SELECT * FROM messages WHERE session=? AND mid=? AND ts BETWEEN ? AND ?",
                    (anchor["session"], link[0], start, end),
                ).fetchone()
                if reference:
                    take(
                        dict(
                            reference,
                            kind=anchor["kind"],
                            target=anchor["target"],
                            session_name=anchor["session_name"],
                        ),
                        "被引用原文",
                    )
            for direction, operator, order in (
                ("此前相邻上下文", "<", "DESC"),
                ("随后相邻上下文", ">", "ASC"),
            ):
                adjacent = self.db.execute(
                    f"SELECT * FROM messages WHERE session=? AND (ts,seq) {operator} (?,?) AND ts BETWEEN ? AND ? AND NOT (session=? AND mid=?) ORDER BY ts {order},seq {order} LIMIT 1",
                    (
                        anchor["session"],
                        anchor["ts"],
                        anchor["seq"],
                        max(start, anchor["ts"] - 60),
                        min(end, anchor["ts"] + 60),
                        current_sid,
                        str(current_mid),
                    ),
                ).fetchone()
                if adjacent:
                    if terms and rank and not rank(adjacent["text"]):
                        continue
                    take(
                        dict(
                            adjacent,
                            kind=anchor["kind"],
                            target=anchor["target"],
                            session_name=anchor["session_name"],
                        ),
                        direction + "，不等同于本人发言",
                    )
            if len(picked) >= count or chars - used < 100:
                break
        return "\n".join(item[2] for item in sorted(picked))[:chars]
