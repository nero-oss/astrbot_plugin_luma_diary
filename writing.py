"""Server-owned diary jobs with persistent, reload-safe progress."""

import asyncio
import json
import uuid
from contextlib import asynccontextmanager
from datetime import timedelta

from .storage import now, parse_day

ACTIVE = {"queued", "running"}
KIND = "diary_write"


class WriteProgress:
    kind = KIND

    def __init__(self, store, sid, day, data):
        self.store, self.sid, self.day, self.data = store, sid, day, data

    def set(self, stage, message, percent=None, **values):
        self.data.update(values, stage=stage, message=message)
        if percent is not None:
            self.data["percent"] = percent
        self.store.mark(
            self.sid,
            self.kind,
            self.day,
            self.data["state"],
            json.dumps(self.data, ensure_ascii=False),
        )

    async def generate(self, owner, session, system, prompt):
        self.set(self.data["stage"], self.data["message"], calls=self.data["calls"] + 1)
        return await owner.generate(session, system, prompt)


class DiaryWriter:
    kind = KIND

    def __init__(self, owner):
        self.owner, self.tasks = owner, {}
        self.status()  # Interrupted jobs are never silently left "running".

    def status(self, sid=None):
        rows = self.owner.store.db.execute(
            "SELECT * FROM jobs WHERE kind=?"
            + (" AND session=?" if sid else "")
            + " ORDER BY CASE WHEN state IN ('queued','running') THEN 0 ELSE 1 END,updated DESC LIMIT 100",
            (self.kind, sid) if sid else (self.kind,),
        ).fetchall()
        result = []
        for row in rows:
            try:
                data = json.loads(row["detail"])
            except (ValueError, TypeError):
                continue
            if (
                not isinstance(data, dict)
                or not data.get("id")
                or not data.get("state")
            ):
                continue
            key = (row["session"], row["day"])
            task = self.tasks.get(key)
            if data["state"] in ACTIVE and (not task or task.done()):
                data.update(self.interruption(data), finished=now().isoformat())
                self.owner.store.mark(
                    key[0],
                    self.kind,
                    key[1],
                    data["state"],
                    json.dumps(data, ensure_ascii=False),
                )
            result.append(
                dict(data, day=row["day"], sid=row["session"], updated=row["updated"])
            )
        return result[:20] if sid else result

    def interruption(self, data):
        return {
            "state": "interrupted",
            "stage": "interrupted",
            "message": "上次写作因插件重载、重启或恢复备份而中断，可重新写作；已完成的分段会尽量复用。",
        }

    def start(self, sid, day, origin="web"):
        self.discard_finished()
        with self.owner.store.db:
            self.owner.store.db.execute(
                "DELETE FROM diary_notes WHERE updated<?",
                ((now() - timedelta(days=7)).isoformat(),),
            )
        self.owner.store.session(sid)
        day = parse_day(day)
        key = (sid, day)
        old = self.tasks.get(key)
        if old and not old.done():
            return next(item for item in self.status(sid) if item["day"] == day)
        data = {
            "id": uuid.uuid4().hex,
            "state": "queued",
            "stage": "queued",
            "message": "任务已提交，正在等待写作资源。关闭页面不会取消任务。",
            "percent": 0,
            "started": now().isoformat(),
            "calls": 0,
            "cache_hits": 0,
            "saved": False,
            "origin": origin,
            "warnings": [],
        }
        progress = WriteProgress(self.owner.store, sid, day, data)
        progress.set("queued", data["message"], 0)
        reserved = bool(self.owner.gate.depth.get())
        if reserved:
            self.owner.gate.active += 1
        task = asyncio.create_task(
            self.run(progress, reserved), name=f"diary:{sid}:{day}"
        )
        self.tasks[key] = task
        # Retrieve exceptions even when the user closes the WebUI.
        task.add_done_callback(lambda t: self.finished(t, reserved))
        return dict(data, day=day, sid=sid)

    async def wait(self, sid, day):
        job = self.start(sid, day, "command/auto")
        return await asyncio.shield(self.tasks[(sid, job["day"])])

    def finished(self, task, reserved):
        if not task.cancelled():
            task.exception()
        if reserved:
            self.owner.gate.active -= 1
            asyncio.create_task(self.notify_gate())

    async def notify_gate(self):
        async with self.owner.gate.condition:
            self.owner.gate.condition.notify_all()

    @asynccontextmanager
    async def lease(self, reserved):
        if reserved:
            yield
        else:
            async with self.owner.gate.operation():
                yield

    async def run(self, progress, reserved):
        owner = self.owner
        token = owner.gate.depth.set(1 if reserved else 0)
        try:
            async with self.lease(reserved):
                progress.set(
                    "waiting",
                    "正在排队；同会话可能正在进行写作或人物事实提取。",
                    3,
                    state="running",
                )
                async with owner.lock(progress.sid):
                    seconds = max(
                        300,
                        min(14400, int(owner.config.get("diary_task_timeout", 2400))),
                    )
                    result = await asyncio.wait_for(
                        owner._write(progress.sid, progress.day, progress),
                        timeout=seconds,
                    )
                state = "done" if progress.data["saved"] else "skipped"
                progress.set(
                    state, result, 100, state=state, finished=now().isoformat()
                )
                return result
        except asyncio.CancelledError:
            progress.set(
                "interrupted",
                "插件已停止，本次任务中断。"
                + ("日记正文已保存。" if progress.data["saved"] else "原日记保留。"),
                state="interrupted",
                finished=now().isoformat(),
            )
            raise
        except Exception as exc:
            reason = (
                "执行或模型请求超时，请检查模型服务后重试。"
                if isinstance(exc, (TimeoutError, asyncio.TimeoutError))
                else str(exc) or type(exc).__name__
            )
            message = (
                "日记已保存，后续步骤未完成："
                if progress.data["saved"]
                else "写作失败，原日记保留："
            ) + reason[:1000]
            progress.set("error", message, state="error", finished=now().isoformat())
            raise
        finally:
            owner.gate.depth.reset(token)

    async def shutdown(self):
        pending = [task for task in self.tasks.values() if not task.done()]
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    def discard_finished(self):
        self.tasks = {key: task for key, task in self.tasks.items() if not task.done()}
