"""Local browser screenshots using the same CSS and font as the diary reader."""

import asyncio
import base64
import html
import json
import logging
import math
import re
import shutil
import sys
import tempfile
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from .reading import validate_reading

ASSETS = Path(__file__).resolve().parent / "pages" / "diary"
ORIGIN = "https://diary.invalid/"
INSTALL_HINT = (
    "日记图片需要本地 Playwright/Chromium。请在 AstrBot 的 Python 环境安装插件依赖，"
    "再执行 python -m playwright install chromium；Linux/Docker 可使用 "
    "python -m playwright install --with-deps chromium。"
)
WIDTHS = {"narrow": 860, "comfortable": 1120, "wide": 1440}
log = logging.getLogger(__name__)
MAX_IMAGE_BYTES = 2 * 1024**2


def container_headroom():
    """Return Linux cgroup headroom when available; never guess host free RAM."""
    for limit_path, used_path, stat_path, cache_keys in (
        (
            "/sys/fs/cgroup/memory.max",
            "/sys/fs/cgroup/memory.current",
            "/sys/fs/cgroup/memory.stat",
            ("inactive_file",),
        ),
        (
            "/sys/fs/cgroup/memory/memory.limit_in_bytes",
            "/sys/fs/cgroup/memory/memory.usage_in_bytes",
            "/sys/fs/cgroup/memory/memory.stat",
            ("total_inactive_file", "inactive_file"),
        ),
    ):
        try:
            limit = int(Path(limit_path).read_text().strip())
            used = int(Path(used_path).read_text().strip())
            if 0 < limit < 2**60:
                reclaimable = 0
                try:
                    stats = {}
                    for line in Path(stat_path).read_text().splitlines():
                        parts = line.split()
                        if len(parts) == 2:
                            stats[parts[0]] = int(parts[1])
                    for key in cache_keys:
                        if key in stats:
                            reclaimable = stats[key]
                            break
                except (OSError, ValueError):
                    reclaimable = 0
                return min(limit, max(0, limit - used + reclaimable))
        except (OSError, ValueError):
            continue
    return None


def browser_crashed(exc):
    message = str(exc).lower()
    return any(
        reason in message
        for reason in (
            "page crashed",
            "target page, context or browser has been closed",
            "browser closed unexpectedly",
            "browser has disconnected",
        )
    )


def image_document(diary, session, preferences):
    settings = validate_reading(preferences)
    variables = ";".join(
        f"--diary-{name}:{value}"
        for name, value in (
            ("size", f"{settings['font_size']}px"),
            ("leading", settings["line_height"]),
            ("tracking", f"{settings['letter_spacing']}em"),
            ("paragraph-gap", f"{settings['paragraph_gap']}em"),
        )
    )
    paragraphs = "".join(
        f'<p class="diary-paragraph">{html.escape(part)}</p>'
        for part in re.split(
            r"\n[ \t]*\n+", diary["body"].replace("\r\n", "\n").strip()
        )
        if part.strip()
    )
    label = session["settings"].get("label") or session["name"]
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'self' 'unsafe-inline' https://diary.invalid; font-src 'self' https://diary.invalid">
<base href="{ORIGIN}">
<link rel="stylesheet" href="/style.css"><style>
body{{padding:24px;background:#f4f5ef}}header{{margin-bottom:18px}}
.reader{{padding:36px 44px;min-height:0}}.reader article{{min-height:0}}
.image-footer{{margin-top:24px;padding-top:18px;border-top:1px solid #e8e9df;
font-size:12px;letter-spacing:.04em;color:#758681;text-align:right}}
</style></head><body data-reading-font="{settings["font"]}" data-reading-width="{settings["width"]}" style="{variables}">
<header><div><small>XIAOYE · DIARY</small><h1>小夜的日记本</h1></div></header>
<section class="panel reader"><div class="section-head"><div>
<small>{html.escape(label)}</small><h2 id="title">{html.escape(diary["day"])}</h2>
</div></div><article id="body">{paragraphs}</article>
<div class="image-footer">小夜的日记本 · {html.escape(diary["day"])}</div></section>
</body></html>"""


def page_slices(height, line_boxes, maximum=2000):
    """Tile the entire document without cutting a rendered text line in half."""
    height = math.ceil(height)
    slices, start = [], 0
    while start < height:
        end = min(height, start + maximum)
        while end < height:
            crossing = [top for top, bottom in line_boxes if top - 2 < end < bottom + 2]
            if not crossing:
                break
            end = math.floor(min(crossing) - 2)
            if end <= start:
                raise ValueError("日记排版无法分页，请调小字号或行距后重试。")
        if end <= start:
            raise ValueError("日记排版无法分页，请调小字号或行距后重试。")
        slices.append((start, end - start))
        start = end
    return slices


async def launch_browser(playwright, compatible=False):
    attempts = [{}]
    for name in ("chromium", "chromium-browser", "google-chrome"):
        executable = shutil.which(name)
        if executable:
            attempts.append({"executable_path": executable})
    attempts.extend(({"channel": "chrome"}, {"channel": "msedge"}))
    last_error = None
    for options in attempts:
        try:
            return await playwright.chromium.launch(
                headless=True,
                timeout=15000,
                args=["--disable-dev-shm-usage"]
                + (["--disable-gpu"] if compatible else []),
                **options,
            )
        except Exception as exc:  # noqa: BLE001 - try another installed browser
            last_error = exc
    raise ValueError(INSTALL_HINT) from last_error


class DiaryImages:
    def __init__(self, low_memory=True, browser=False):
        self.lock = asyncio.Lock()
        self.low_memory = low_memory
        self.browser = browser

    @asynccontextmanager
    async def render(self, diary, session, preferences, progress=None):
        settings = validate_reading(preferences)
        async with self.lock:
            with tempfile.TemporaryDirectory(prefix="xiaoye-diary-") as temporary:
                try:
                    headroom = container_headroom()
                    if (
                        headroom is not None
                        and headroom < (384 if self.browser else 96) * 1024**2
                    ):
                        raise ValueError(
                            "容器剩余内存不足，已停止图片生成以保护机器人连接；请稍后重试或导出 TXT。"
                        )
                    if self.browser:
                        try:
                            from playwright.async_api import async_playwright
                        except ImportError as exc:
                            raise ValueError(INSTALL_HINT) from exc
                        capture = self.capture(
                            async_playwright,
                            image_document(diary, session, settings),
                            settings,
                            temporary,
                            progress,
                        )
                    else:
                        capture = self.draw(
                            diary, session, settings, temporary, progress
                        )
                    paths = await asyncio.wait_for(capture, 180)
                except asyncio.TimeoutError as exc:  # noqa: UP041 - Python 3.10 compatibility
                    raise ValueError("日记图片生成超时，请稍后重试。") from exc
                yield paths

    async def draw(self, diary, session, settings, temporary, progress):
        folder = Path(temporary)
        payload = {
            "body": diary["body"],
            "day": diary["day"],
            "label": session["settings"].get("label") or session["name"],
            "settings": settings,
            "width": WIDTHS[settings["width"]],
        }
        (folder / "input.json").write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8"
        )
        if progress:
            progress.set(
                "rendering",
                "正在轻量绘制日记，不启动 Chromium；完成后绘图进程会退出。",
                10,
                renderer="light",
            )
        options = {"creationflags": 0x08004000} if sys.platform == "win32" else {}
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-I",
            str(Path(__file__).with_name("draw_worker.py")),
            str(folder),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            **options,
        )
        result, errors = None, []
        try:
            while line := await process.stdout.readline():
                try:
                    data = json.loads(line)
                except (ValueError, UnicodeError):
                    errors.append(line.decode("utf-8", errors="replace")[:500])
                    errors = errors[-8:]
                    continue
                if data.get("event") == "page" and progress:
                    percent = 10 + min(
                        17, int(17 * data["characters"] / max(1, len(diary["body"])))
                    )
                    progress.set(
                        "rendering",
                        f"轻量绘制：已生成 {data['count']} 页，尚未向 QQ 发送。",
                        percent,
                        renderer="light",
                    )
                elif data.get("event") == "done":
                    result = data
                elif data.get("event") == "error":
                    errors.append(str(data.get("message", "绘图进程失败")))
            code = await process.wait()
            if code != 0 or not result:
                raise ValueError(
                    "轻量绘图失败："
                    + (
                        "；".join(errors)[-1200:]
                        or f"绘图进程退出（{code}），请检查容器资源和 Pillow 安装。"
                    )
                )
            count = result.get("pages")
            if type(count) is not int or not 1 <= count <= 200:
                raise ValueError("轻量绘图返回的分页数不正确。")
            paths = [folder / f"{index:03d}.png" for index in range(1, count + 1)]
            if any(
                not path.is_file() or path.stat().st_size > 512 * 1024 for path in paths
            ):
                raise ValueError("日记图片缺失或单张文件过大，未发起 QQ 发送。")
            if progress:
                progress.set(
                    "rendering",
                    f"轻量绘制完成，共 {count} 页；绘图进程已退出。",
                    29,
                    renderer="light",
                    render_peak_mb=result.get("peak_mb"),
                )
            return paths
        finally:
            if process.returncode is None:
                with suppress(ProcessLookupError):
                    process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), 5)
                except asyncio.TimeoutError:  # noqa: UP041 - Python 3.10 compatibility
                    with suppress(ProcessLookupError):
                        process.kill()
                    await process.wait()

    async def capture(
        self, async_playwright, document, settings, temporary, progress=None
    ):
        # All attempts finish before yielding files: a browser retry cannot resend QQ messages.
        for attempt in range(2):
            compatible = self.low_memory or attempt > 0
            scale = 1 if compatible else 2
            try:
                return await self.capture_once(
                    async_playwright, document, settings, temporary, scale, compatible
                )
            except Exception as exc:
                if not browser_crashed(exc):
                    raise
                log.warning(
                    "日记本地图片渲染崩溃（第 %s 次，倍率 %s）",
                    attempt + 1,
                    scale,
                    exc_info=True,
                )
                if attempt:
                    raise ValueError(
                        "本地浏览器连续两次崩溃，尚未发送图片。请检查容器可用内存、/dev/shm 和浏览器依赖；"
                        "Docker 可增大 shm_size 后重建容器。详细原因见 AstrBot 后台日志。"
                    ) from exc
                if progress:
                    progress.set(
                        "rendering",
                        "浏览器页面崩溃，正在重启浏览器并以省内存模式重试；尚未发送图片。",
                        12,
                    )
                for path in Path(temporary).glob("*.png"):
                    path.unlink(missing_ok=True)

    async def capture_once(
        self, async_playwright, document, settings, temporary, scale, compatible
    ):
        async with async_playwright() as playwright:
            browser = await launch_browser(playwright, compatible)
            try:
                page = await browser.new_page(
                    viewport={"width": WIDTHS[settings["width"]], "height": 200},
                    device_scale_factor=scale,
                    service_workers="block",
                )

                async def asset(route):
                    url = route.request.url
                    if url == ORIGIN + "style.css":
                        await route.fulfill(
                            path=ASSETS / "style.css", content_type="text/css"
                        )
                    elif url == ORIGIN + "fonts/LXGWWenKai-Regular.woff2":
                        await route.fulfill(
                            path=ASSETS / "fonts" / "LXGWWenKai-Regular.woff2",
                            content_type="font/woff2",
                        )
                    else:
                        await route.abort()

                await page.route("**/*", asset)
                # Load HTML directly; only CSS and font URLs are intercepted locally.
                await page.set_content(document, wait_until="load")
                await page.evaluate("document.fonts.ready")
                if not await page.evaluate(
                    "document.fonts.check('18px \"Diary WenKai\"')"
                ):
                    raise ValueError("内置日记字体加载失败，请完整重新安装插件。")
                layout = await page.evaluate("""() => {
                    const boxes = [];
                    for (const el of document.querySelectorAll('h1,h2,small,.diary-paragraph,.image-footer')) {
                        const range = document.createRange();
                        range.selectNodeContents(el);
                        for (const rect of range.getClientRects()) boxes.push([rect.top, rect.bottom]);
                    }
                    return {height:document.documentElement.scrollHeight, boxes};
                }""")
                paths = []
                for index, (y, height) in enumerate(
                    page_slices(layout["height"], layout["boxes"])
                ):
                    path = Path(temporary) / f"{index + 1:03d}.png"
                    # Capture a bounded viewport, rather than resizing Chromium to
                    # the full long document for every clipped screenshot.
                    await page.set_viewport_size(
                        {"width": WIDTHS[settings["width"]], "height": height}
                    )
                    await page.evaluate("offset => window.scrollTo(0, offset)", y)
                    await page.screenshot(
                        path=str(path),
                        type="png",
                        full_page=False,
                        animations="disabled",
                    )
                    paths.append(path)
                return paths
            finally:
                # Closing an already crashed browser must not hide the original error.
                with suppress(Exception):
                    await asyncio.wait_for(browser.close(), 5)


def image_segment(path):
    if path.stat().st_size > MAX_IMAGE_BYTES:
        raise ValueError(
            "单张图片超过 2MB，已停止编码和发送；请使用轻量绘图或导出 TXT。"
        )
    return {
        "type": "image",
        "data": {
            "file": "base64://" + base64.b64encode(path.read_bytes()).decode("ascii")
        },
    }
