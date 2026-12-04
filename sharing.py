"""Detached image delivery jobs; reuse writing job leases and durable status."""

import asyncio
import uuid

from .storage import now, parse_day
from .writing import DiaryWriter, WriteProgress


class ShareProgress(WriteProgress):
    kind = "image_share"


class ImageSender(DiaryWriter):
    kind = ShareProgress.kind

    def __init__(self, plugin):
        self.plugin = plugin
        self.stopping = False
        super().__init__(plugin.service)

    def interruption(self, data):
        uncertain = data.get("stage") == "sending"
        state = "unknown" if uncertain else "interrupted"
        return {
            "state": state,
            "stage": state,
            "message": (
                (
                    "插件正在停止，本次图片任务已取消。"
                    if self.stopping
                    else "后台图片任务已停止或失去追踪，无法继续。"
                )
                + f"已确认发送 {data.get('sent', 0)} 张。"
                + (
                    "后续发送结果待核实，请先检查 QQ 会话，不会自动重发。"
                    if uncertain
                    else (
                        "尚未发起后续图片发送；重试会从第一张发送。"
                        if data.get("sent", 0)
                        else "图片尚未发送，可重新提交。"
                    )
                )
            ),
        }

    def start(self, sid, day):
        self.discard_finished()
        session = self.owner.store.session(sid)
        day = parse_day(day)
        key = (sid, day)
        task = self.tasks.get(key)
        if task and not task.done():
            return next(item for item in self.status(sid) if item["day"] == day)
        if not self.owner.store.diary(sid, day):
            raise ValueError(f"{day} 还没有日记。")
        data = {
            "id": uuid.uuid4().hex,
            "state": "queued",
            "stage": "queued",
            "message": "图片发送任务已提交，关闭页面不会取消。",
            "percent": 0,
            "started": now().isoformat(),
            "sent": 0,
            "total": 0,
            "destination": session["settings"].get("label")
            or session["name"]
            or session["target"],
        }
        progress = ShareProgress(self.owner.store, sid, day, data)
        progress.set("queued", data["message"], 0)
        reserved = bool(self.owner.gate.depth.get())
        if reserved:
            self.owner.gate.active += 1
        task = asyncio.create_task(
            self.run(progress, reserved), name=f"diary-image:{sid}:{day}"
        )
        self.tasks[key] = task
        task.add_done_callback(lambda task: self.finished(task, reserved))
        return dict(data, day=day, sid=sid)

    async def run(self, progress, reserved):
        token = self.owner.gate.depth.set(1 if reserved else 0)
        try:
            async with self.lease(reserved):
                progress.set("waiting", "正在等待图片发送资源。", 3, state="running")
                result = await self.plugin.send_diary_images(
                    progress.sid, progress.day, progress=progress
                )
                progress.set(
                    "done", result, 100, state="done", finished=now().isoformat()
                )
                return result
        except asyncio.CancelledError:
            interrupted = self.interruption(progress.data)
            stage = interrupted.pop("stage")
            message = interrupted.pop("message")
            progress.set(stage, message, **interrupted, finished=now().isoformat())
            raise
        except Exception as exc:
            state = "unknown" if progress.data["stage"] == "sending" else "error"
            progress.set(
                state,
                (str(exc) or type(exc).__name__)[:1000],
                state=state,
                finished=now().isoformat(),
            )
            raise
        finally:
            self.owner.gate.depth.reset(token)

    async def shutdown(self):
        self.stopping = True
        try:
            await super().shutdown()
        finally:
            self.stopping = False
