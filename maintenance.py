"""Retention and verified SQLite snapshots. TXT files are derived from the DB."""

import asyncio
import contextvars
import hashlib
import json
import re
import shutil
import sqlite3
import uuid
import zipfile
from contextlib import asynccontextmanager, closing
from datetime import date
from pathlib import Path

from .global_store import SCHEMA
from .recent import SCHEMA as RECENT_SCHEMA
from .storage import now

GLOBAL_TABLES = {
    "diary_notes": {"session", "day", "key", "note", "updated"},
    "message_links": {"session", "mid", "target", "kind", "ref"},
    "account_settings": {"bot", "settings"},
    "day_sources": {"session", "day", "watermark", "summary", "updated"},
    "profile_facts": {
        "id",
        "bot",
        "uid",
        "session",
        "day",
        "name",
        "topic",
        "fact",
        "evidence",
        "origin",
        "updated",
    },
    "forgotten_facts": {"id"},
    "profile_forget": {"bot", "uid", "cutoff"},
    "daily_posts": {"bot", "day", "draft", "state", "error", "sources", "updated"},
    "post_deliveries": {"id", "bot", "day", "slot", "state", "error", "updated"},
}

DEFAULTS = {
    "raw_days": 90,
    "clean_unwritten": False,
    "auto_backup": True,
    "backup_time": "04:00",
    "cleanup_time": "04:30",
    "backup_keep": 7,
}
MAX_DB = 2 * 1024**3
BACKUP_NAME = re.compile(r"(?:auto|manual|safety|import)-\d{8}-\d{6}-[a-f0-9]{8}\.zip")
REQUIRED = {
    "sessions": {
        "id",
        "platform",
        "self_id",
        "kind",
        "target",
        "umo",
        "name",
        "settings",
    },
    "messages": {"seq", "session", "mid", "day", "ts", "sender", "name", "text"},
    "diaries": {"session", "day", "body", "profile", "watermark", "updated"},
    "jobs": {"session", "kind", "day", "state", "detail", "updated"},
    "deleted_days": {"session", "day", "cutoff"},
    "plugin_meta": {"key", "value"},
}


class OperationGate:
    """Concurrent normal operations, exclusive maintenance, reentrant per task."""

    def __init__(self):
        self.condition = asyncio.Condition()
        self.active = 0
        self.paused = False
        self.depth = contextvars.ContextVar(f"diary_gate_{id(self)}", default=0)

    @asynccontextmanager
    async def operation(self):
        if self.depth.get():
            yield
            return
        async with self.condition:
            await self.condition.wait_for(lambda: not self.paused)
            self.active += 1
        token = self.depth.set(1)
        try:
            yield
        finally:
            self.depth.reset(token)
            async with self.condition:
                self.active -= 1
                self.condition.notify_all()

    @asynccontextmanager
    async def exclusive(self):
        async with self.condition:
            await self.condition.wait_for(lambda: not self.paused)
            self.paused = True
            try:
                await self.condition.wait_for(lambda: self.active == 0)
            except BaseException:
                self.paused = False
                self.condition.notify_all()
                raise
        try:
            yield
        finally:
            async with self.condition:
                self.paused = False
                self.condition.notify_all()


async def worker(fn, *args):
    # Finish filesystem/database work even if the plugin is being unloaded.
    task = asyncio.create_task(asyncio.to_thread(fn, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await task
        raise


def validate_settings(payload):
    if not isinstance(payload, dict) or set(payload) - set(DEFAULTS):
        raise ValueError("维护设置包含未知字段。")
    result = dict(DEFAULTS, **payload)
    for key in ("auto_backup", "clean_unwritten"):
        if type(result[key]) is not bool:
            raise ValueError("维护开关必须为布尔值。")
    for key, lower, upper in (("raw_days", 0, 36500), ("backup_keep", 1, 365)):
        if type(result[key]) is not int or not lower <= result[key] <= upper:
            raise ValueError("保留天数须为 0～36500，备份份数须为 1～365。")
    for key in ("backup_time", "cleanup_time"):
        if not isinstance(result[key], str) or not re.fullmatch(
            r"(?:[01]\d|2[0-3]):[0-5]\d", result[key]
        ):
            raise ValueError("维护时间须为东八区 HH:MM。")
    return result


def digest(path):
    result = hashlib.sha256()
    with Path(path).open("rb") as file:
        for block in iter(lambda: file.read(1024**2), b""):
            result.update(block)
    return result.hexdigest()


def checked_database(path):
    """Reject corrupt, foreign or executable-schema databases before restore."""
    with closing(
        sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
    ) as db:
        db.execute("PRAGMA query_only=ON")
        if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("备份数据库完整性校验失败。")
        objects = db.execute(
            "SELECT type,name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
        ).fetchall()
        if any(
            kind in ("trigger", "view")
            or (kind == "table" and name not in (REQUIRED | GLOBAL_TABLES))
            for kind, name, _ in objects
        ):
            raise ValueError("备份数据库包含不支持的结构。")
        tables = {name for kind, name, _ in objects if kind == "table"}
        if not set(REQUIRED) <= tables:
            raise ValueError("不是完整的小夜日记数据库。")
        for table, columns in (
            REQUIRED | {k: v for k, v in GLOBAL_TABLES.items() if k in tables}
        ).items():
            if not columns <= {r[1] for r in db.execute(f"PRAGMA table_info({table})")}:
                raise ValueError(f"备份表结构不兼容：{table}")
        if db.execute(
            "SELECT 1 FROM sessions WHERE length(id)!=24 OR id GLOB '*[^0-9a-f]*' LIMIT 1"
        ).fetchone():
            raise ValueError("备份包含无效的会话标识。")
        for table in ("diaries", "messages", "jobs", "deleted_days"):
            if db.execute(
                f"SELECT 1 FROM {table} t LEFT JOIN sessions s ON s.id=t.session WHERE s.id IS NULL LIMIT 1"
            ).fetchone():
                raise ValueError("备份包含孤立的会话数据。")
        from .storage import validate_settings as session_settings

        for (settings,) in db.execute("SELECT settings FROM sessions"):
            session_settings(json.loads(settings))
        row = db.execute(
            "SELECT value FROM plugin_meta WHERE key='maintenance_settings'"
        ).fetchone()
        if row:
            validate_settings(json.loads(row[0]))
        if "account_settings" in tables:
            from .global_store import validate_post

            for (settings,) in db.execute("SELECT settings FROM account_settings"):
                validate_post(json.loads(settings))
        row = db.execute(
            "SELECT value FROM plugin_meta WHERE key='task_prompts'"
        ).fetchone()
        if row:
            from .prompts import validate_prompts

            validate_prompts(json.loads(row[0]))
        for (day,) in db.execute("SELECT DISTINCT day FROM diaries"):
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
                raise ValueError("备份日期格式不合法。")
            date.fromisoformat(day)
        return {
            "sessions": db.execute("SELECT count(*) FROM sessions").fetchone()[0],
            "diaries": db.execute("SELECT count(*) FROM diaries").fetchone()[0],
            "messages": db.execute("SELECT count(*) FROM messages").fetchone()[0],
        }


class Maintenance:
    def __init__(self, store, gate):
        self.store, self.gate = store, gate
        self.root = store.root.resolve()
        self.backups = self.root / "backups"
        self.staging = self.root / ".maintenance"
        self.backups.mkdir(exist_ok=True)
        self.staging.mkdir(exist_ok=True)
        self.lock = asyncio.Lock()
        self.busy = ""

    def settings(self):
        return validate_settings(self.store.meta("maintenance_settings", DEFAULTS))

    def save_settings(self, payload):
        result = validate_settings(dict(self.settings(), **payload))
        self.store.set_meta("maintenance_settings", result)
        return result

    def path(self, name):
        if not isinstance(name, str) or not BACKUP_NAME.fullmatch(name):
            raise ValueError("无效备份名称。")
        path = self.backups / name
        if path.resolve().parent != self.backups.resolve() or path.is_symlink():
            raise ValueError("无效备份路径。")
        return path

    def new_name(self, kind):
        return f"{kind}-{now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:8]}.zip"

    def remove_stage(self, path):
        # Only remove a generated direct child of this plugin's staging directory.
        if path.resolve().parent != self.staging.resolve() or path.is_symlink():
            raise ValueError("暂存目录路径不合法。")
        shutil.rmtree(path)

    def create_backup(self, kind="manual"):
        name = self.new_name(kind)
        stage = self.staging / uuid.uuid4().hex
        stage.mkdir()
        temp = self.path(name).with_suffix(".tmp")
        try:
            snapshot = stage / "diary.sqlite3"
            with (
                closing(sqlite3.connect(self.store.root / "diary.sqlite3")) as source,
                closing(sqlite3.connect(snapshot)) as target,
            ):
                source.backup(target)
            counts = checked_database(snapshot)
            manifest = {
                "format": 1,
                "plugin": "astrbot_plugin_luma_diary",
                "created": now().isoformat(),
                "sha256": digest(snapshot),
                "counts": counts,
            }
            with zipfile.ZipFile(temp, "w", zipfile.ZIP_DEFLATED) as archive:
                archive.write(snapshot, "diary.sqlite3")
                archive.writestr(
                    "manifest.json", json.dumps(manifest, ensure_ascii=False)
                )
            # Verify the actual archive, rather than trusting only its source DB.
            self.verify_file(temp)
            temp.replace(self.path(name))
            return {"name": name, "bytes": self.path(name).stat().st_size, **manifest}
        finally:
            temp.unlink(missing_ok=True)
            self.remove_stage(stage)

    def unpack(self, path, stage):
        try:
            with zipfile.ZipFile(path) as archive:
                if sorted(archive.namelist()) != ["diary.sqlite3", "manifest.json"]:
                    raise ValueError("备份包须仅包含数据库和清单。")
                if (
                    archive.getinfo("diary.sqlite3").file_size > MAX_DB
                    or archive.getinfo("manifest.json").file_size > 65536
                ):
                    raise ValueError("备份包过大（数据库上限 2 GB）。")
                manifest = json.loads(archive.read("manifest.json"))
                if not isinstance(manifest, dict):
                    raise TypeError("备份清单格式不正确。")
                if (
                    manifest.get("format") != 1
                    or manifest.get("plugin") != "astrbot_plugin_luma_diary"
                ):
                    raise ValueError("备份格式或插件不匹配。")
                target = stage / "diary.sqlite3"
                with (
                    archive.open("diary.sqlite3") as source,
                    target.open("wb") as output,
                ):
                    shutil.copyfileobj(source, output, 1024**2)
                if digest(target) != manifest.get("sha256"):
                    raise ValueError("备份校验码不匹配，文件可能损坏。")
                counts = checked_database(target)
                if counts != manifest.get("counts"):
                    raise ValueError("备份数据统计与清单不匹配。")
                return manifest
        except (
            zipfile.BadZipFile,
            sqlite3.Error,
            KeyError,
            TypeError,
            json.JSONDecodeError,
        ) as exc:
            raise ValueError("备份文件损坏或格式不正确。") from exc

    def verify_file(self, path):
        stage = self.staging / uuid.uuid4().hex
        stage.mkdir()
        try:
            return self.unpack(path, stage)
        finally:
            self.remove_stage(stage)

    def list_backups(self):
        return [
            {"name": p.name, "bytes": p.stat().st_size, "modified": p.stat().st_mtime}
            for p in sorted(self.backups.glob("*.zip"), reverse=True)
            if BACKUP_NAME.fullmatch(p.name) and not p.is_symlink()
        ]

    def prune(self, prefix, keep):
        files = sorted(
            (
                self.path(r["name"])
                for r in self.list_backups()
                if r["name"].startswith(prefix + "-")
            ),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for file in files[keep:]:
            file.unlink()

    async def backup(self, kind="manual"):
        async with self.lock, self.gate.operation():
            self.busy = "正在创建并校验备份"
            try:
                result = await worker(self.create_backup, kind)
                self.store.set_meta("last_backup", result)
                await worker(self.prune, "auto", self.settings()["backup_keep"])
                await worker(self.prune, "safety", 3)
                return result
            finally:
                self.busy = ""

    def cleanup_worker(self, settings, current):
        # A separate connection keeps disk work off the AstrBot event loop.
        from .storage import Store

        store = Store(self.root)
        try:
            return store.cleanup_raw(
                settings["raw_days"], settings["clean_unwritten"], current
            )
        finally:
            store.close()

    async def cleanup(self, current=None):
        async with self.lock, self.gate.exclusive():
            self.busy = "正在清理过期原始聊天"
            try:
                settings = self.settings()
                # Never purge the only copy without first saving a checked snapshot.
                if settings["raw_days"]:
                    await worker(self.create_backup, "safety")
                result = await worker(self.cleanup_worker, settings, current or now())
                self.store.set_meta("last_cleanup", result)
                await worker(self.prune, "safety", 3)
                return result
            finally:
                self.busy = ""

    async def compact(self):
        async with self.lock, self.gate.exclusive():
            self.busy = "正在整理数据库空间"
            try:
                await worker(self.create_backup, "safety")

                def compact_db():
                    with closing(sqlite3.connect(self.root / "diary.sqlite3")) as db:
                        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                        db.execute("VACUUM")
                        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")

                await worker(compact_db)
                await worker(self.prune, "safety", 3)
                return "数据库空间整理完成。"
            finally:
                self.busy = ""

    def restore_worker(self, name):
        stage = self.staging / uuid.uuid4().hex
        stage.mkdir()
        try:
            manifest = self.unpack(self.path(name), stage)
            candidate = stage / "diary.sqlite3"
            # Preserve delivery markers from the live DB to avoid reposting QQ
            # Space entries when an older snapshot is restored.
            with (
                closing(sqlite3.connect(self.root / "diary.sqlite3")) as live,
                closing(sqlite3.connect(candidate)) as source,
            ):
                live.row_factory = sqlite3.Row
                source.executescript(SCHEMA + RECENT_SCHEMA)
                if live.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='post_deliveries'"
                ).fetchone():
                    for delivery in live.execute("SELECT * FROM post_deliveries"):
                        source.execute(
                            "INSERT OR REPLACE INTO post_deliveries VALUES(?,?,?,?,?,?,?)",
                            tuple(delivery),
                        )
                if live.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='daily_posts'"
                ).fetchone():
                    for daily in live.execute(
                        "SELECT * FROM daily_posts WHERE state IN ('done','sending','unknown')"
                    ):
                        source.execute(
                            "INSERT OR REPLACE INTO daily_posts VALUES(?,?,?,?,?,?,?)",
                            tuple(daily),
                        )
                for row in live.execute(
                    "SELECT * FROM jobs WHERE kind IN ('publish','published_diary','share') AND state IN ('done','sending','unknown')"
                ):
                    session = live.execute(
                        "SELECT * FROM sessions WHERE id=?", (row["session"],)
                    ).fetchone()
                    if session:
                        source.execute(
                            "INSERT OR IGNORE INTO sessions VALUES(?,?,?,?,?,?,?,?)",
                            tuple(session),
                        )
                    old = source.execute(
                        "SELECT state FROM jobs WHERE session=? AND kind=? AND day=?",
                        (row["session"], row["kind"], row["day"]),
                    ).fetchone()
                    if row["kind"] == "share" or not old or old[0] != "done":
                        source.execute(
                            "INSERT OR REPLACE INTO jobs VALUES(?,?,?,?,?,?)",
                            (
                                row["session"],
                                row["kind"],
                                row["day"],
                                row["state"],
                                row["detail"] if row["kind"] == "share" else "",
                                row["updated"],
                            ),
                        )
                source.commit()
                # SQLite's backup API replaces destination data transactionally.
                source.backup(live)
            return manifest
        finally:
            self.remove_stage(stage)

    def rebuild_txt(self):
        # Export always regenerates from SQLite too. Remove stale cached files
        # after restoration so the filesystem reflects the restored diary set.
        folder = self.root / "diaries"
        if folder.is_symlink() or not folder.resolve().is_relative_to(self.root):
            raise ValueError("日记缓存目录路径不合法。")
        if folder.exists():
            for file in folder.glob("*/*.txt"):
                if (
                    file.resolve().is_relative_to(folder.resolve())
                    and not file.is_symlink()
                ):
                    file.unlink()
        from .storage import Store

        store = Store(self.root)
        try:
            for sid, day in store.db.execute(
                "SELECT session,day FROM diaries"
            ).fetchall():
                store.materialize(sid, day)
        finally:
            store.close()

    async def restore(self, name):
        self.path(name)
        async with self.lock, self.gate.exclusive():
            self.busy = "正在等待任务结束并恢复全部会话数据"
            try:
                # Validate before generating a safety snapshot or touching live data.
                await worker(self.verify_file, self.path(name))
                safety = await worker(self.create_backup, "safety")
                try:
                    result = await worker(self.restore_worker, name)
                    await worker(self.rebuild_txt)
                except Exception:
                    await worker(self.restore_worker, safety["name"])
                    await worker(self.rebuild_txt)
                    raise
                self.store.set_meta(
                    "last_restore",
                    {"source": name, "safety": safety["name"], "at": now().isoformat()},
                )
                # Do not rerun old scheduled slots immediately following restore.
                self.store.set_meta("maintenance_backup_day", now().date().isoformat())
                self.store.set_meta("maintenance_cleanup_day", now().date().isoformat())
                await worker(self.prune, "safety", 3)
                return {"restored": result["counts"], "safety": safety["name"]}
            finally:
                self.busy = ""

    async def tick(self, current=None):
        current = current or now()
        today = current.date().isoformat()
        settings = self.settings()
        if (
            settings["auto_backup"]
            and current.strftime("%H:%M") >= settings["backup_time"]
            and self.store.meta("maintenance_backup_day") != today
        ):
            await self.backup("auto")
            self.store.set_meta("maintenance_backup_day", today)
        if (
            settings["raw_days"]
            and current.strftime("%H:%M") >= settings["cleanup_time"]
            and self.store.meta("maintenance_cleanup_day") != today
        ):
            await self.cleanup(current)
            self.store.set_meta("maintenance_cleanup_day", today)

    async def scheduler(self):
        while True:
            try:
                await self.tick()
                self.store.set_meta("maintenance_error", "")
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - isolate maintenance failures
                self.store.set_meta("maintenance_error", str(exc)[:500])
            await asyncio.sleep(300)

    def status(self):
        def size(path):
            return path.stat().st_size if path.exists() else 0

        return {
            "settings": self.settings(),
            "busy": self.busy,
            "database_bytes": size(self.root / "diary.sqlite3"),
            "wal_bytes": size(self.root / "diary.sqlite3-wal"),
            "migration_backup_bytes": size(self.root / "before-global-v2.sqlite3"),
            "txt_bytes": sum(
                p.stat().st_size for p in (self.root / "diaries").glob("*/*.txt")
            ),
            "backups": self.list_backups(),
            "counts": {
                table: self.store.db.execute(
                    f"SELECT count(*) FROM {table}"
                ).fetchone()[0]
                for table in ("sessions", "diaries", "messages")
            },
            "last_cleanup": self.store.meta("last_cleanup"),
            "last_restore": self.store.meta("last_restore"),
            "error": self.store.meta("maintenance_error", ""),
        }
