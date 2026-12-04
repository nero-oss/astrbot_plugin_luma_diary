"""Bounded Pillow diary rendering, executed in a disposable Python process.

This file deliberately imports neither AstrBot nor Playwright. Images are closed
after each page; no image or font allocations remain in the bot process.
"""

import json
import math
import os
import re
import shutil
import sys
import unicodedata
from functools import lru_cache
from pathlib import Path

MAX_HEIGHT = 1600
MAX_PAGES = 200
MAX_CHARS = 200000
MAX_FILE_BYTES = 512 * 1024
FONT = Path(__file__).resolve().parent / "pages/diary/fonts/LXGWWenKai-Regular.ttf"


def emit(**data):
    print(json.dumps(data, ensure_ascii=True), flush=True)


def peak_memory_mb():
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        class Counters(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD)] + [
                (key, ctypes.c_size_t)
                for key in (
                    "peak",
                    "working",
                    "quota_peak_paged",
                    "quota_paged",
                    "quota_peak_nonpaged",
                    "quota_nonpaged",
                    "pagefile",
                    "peak_pagefile",
                )
            ]

        counters = Counters()
        counters.cb = ctypes.sizeof(counters)
        handle = ctypes.windll.kernel32.GetCurrentProcess
        handle.restype = wintypes.HANDLE
        memory_info = ctypes.windll.psapi.GetProcessMemoryInfo
        memory_info.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(Counters),
            wintypes.DWORD,
        ]
        memory_info.restype = wintypes.BOOL
        if memory_info(handle(), ctypes.byref(counters), counters.cb):
            return round(counters.peak / 1024**2, 1)
        return None
    try:
        import resource

        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return round(peak / (1024**2 if sys.platform == "darwin" else 1024), 1)
    except (ImportError, OSError):
        return None


def clusters(text):
    """Keep combining marks and emoji joiners with the preceding base glyph."""
    cluster = ""
    for char in text:
        if cluster and (
            unicodedata.combining(char)
            or char in "\ufe0e\ufe0f\u200d"
            or cluster.endswith("\u200d")
        ):
            cluster += char
        else:
            if cluster:
                yield cluster
            cluster = char
    if cluster:
        yield cluster


def wrap(text, measure, maximum):
    line, width = [], 0
    for char in clusters(text):
        size = measure(char)
        if line and width + size > maximum:
            carry = []
            if len(line) > 1 and (
                char[0] in "，。！？、：；）】》」』…,.!?;:)]}"
                or line[-1][0] in "（【《「『([{ ".strip()
            ):
                carry.append(line.pop())
            if line:
                yield "".join(line)
            line = carry
            width = sum(measure(part) for part in line)
        line.append(char)
        width += size
    if line:
        yield "".join(line)


def system_font(kind):
    if kind == "serif":
        choices = [
            "C:/Windows/Fonts/simsun.ttc",
            "/usr/share/fonts/opentype/noto/NotoSerifCJK-Regular.ttc",
            "/System/Library/Fonts/Supplemental/Songti.ttc",
        ]
    elif kind == "sans":
        choices = [
            "C:/Windows/Fonts/msyh.ttc",
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
            "/System/Library/Fonts/PingFang.ttc",
        ]
    else:
        choices = []
    return next((Path(path) for path in choices if Path(path).is_file()), FONT)


def render(payload, folder):
    from PIL import Image, ImageDraw, ImageFont

    body = (
        payload["body"].replace("\r\n", "\n").replace("\r", "\n").expandtabs(4).strip()
    )
    if len(body) > MAX_CHARS:
        raise ValueError(f"日记超过 {MAX_CHARS} 字符，未生成图片；可导出 TXT。")
    width, settings = payload["width"], payload["settings"]
    if width not in (860, 1120, 1440):
        raise ValueError("日记图片宽度不正确。")
    if not FONT.is_file():
        raise ValueError("轻量绘图字体缺失，请完整更新插件。")
    # Pillow otherwise copies large fonts into memory for each Windows font size
    # when their filenames contain non-ASCII characters.
    font_path = FONT
    if sys.platform == "win32" and not str(FONT).isascii() and str(folder).isascii():
        font_path = folder / "reader-font.ttf"
        shutil.copyfile(FONT, font_path)
    body_path = system_font(settings["font"])
    if body_path == FONT:
        body_path = font_path
    text_font = ImageFont.truetype(str(body_path), settings["font_size"])
    title_font = ImageFont.truetype(str(font_path), 30)
    tracking = settings["font_size"] * settings["letter_spacing"]

    @lru_cache(maxsize=4096)
    def advance(char):
        return text_font.getlength(char) + tracking

    ascent, descent = text_font.getmetrics()
    leading = max(
        math.ceil(settings["font_size"] * settings["line_height"]), ascent + descent
    )
    gap = math.ceil(settings["font_size"] * settings["paragraph_gap"])
    left = 68
    content_width = min(
        width - left * 2,
        720
        if settings["width"] == "narrow"
        else 980
        if settings["width"] == "comfortable"
        else width,
    )
    left = (width - content_width) // 2
    top, bottom = 242, MAX_HEIGHT - 88
    rows, y, page_count, consumed = [], top, 0, 0
    label = (payload["label"] or "日记")[:160].replace("\n", " ")

    def save():
        nonlocal page_count
        page_count += 1
        if page_count > MAX_PAGES:
            raise ValueError("日记分页过多，未发送图片；请导出 TXT。")
        height = min(MAX_HEIGHT, max(400, y + 88))
        with Image.new("RGB", (width, height), "#f4f5ef") as image:
            draw = ImageDraw.Draw(image)
            draw.text((25, 24), "XIAOYE · DIARY", font=text_font, fill="#35746a")
            draw.text((24, 56), "小夜的日记本", font=title_font, fill="#293b3a")
            draw.rounded_rectangle(
                (24, 112, width - 25, height - 24),
                radius=16,
                fill="#fffefa",
                outline="#e4e5da",
            )
            label_line = next(wrap(label, advance, content_width), "日记")
            if label_line != label:
                label_line = label_line[:-1] + "…"
            draw.text((left, 138), label_line, font=text_font, fill="#35746a")
            draw.text((left, 176), payload["day"], font=title_font, fill="#293b3a")
            for text, baseline in rows:
                x = float(left)
                for char in clusters(text):
                    draw.text(
                        (x, baseline), char, font=text_font, fill="#36433b", anchor="ls"
                    )
                    x += advance(char)
            draw.line((left, height - 72, width - left, height - 72), fill="#e8e9df")
            footer = f"{payload['day']} · 第 {page_count} 页"
            draw.text(
                (width - left - text_font.getlength(footer), height - 57),
                footer,
                font=text_font,
                fill="#758681",
            )
            path = folder / f"{page_count:03d}.png"
            # A text page needs few colours. Indexed PNG keeps the OneBot base64
            # packet well below 1MB even for densely packed, distinct CJK glyphs.
            with image.quantize(
                colors=128, method=Image.Quantize.FASTOCTREE, dither=Image.Dither.NONE
            ) as compact:
                compact.save(path, compress_level=6)
            if path.stat().st_size > MAX_FILE_BYTES:
                raise ValueError(
                    "单页图片超过512KB，未向QQ发送；请改用窄版排版或导出TXT。"
                )
            del draw
        emit(event="page", count=page_count, characters=consumed)

    paragraphs = re.split(r"\n[ \t]*\n+", body)
    for index, paragraph in enumerate(paragraphs):
        if index and rows:
            y += gap
        for hard_line in paragraph.split("\n"):
            for text in wrap(hard_line, advance, content_width) if hard_line else [""]:
                if y + leading > bottom and rows:
                    save()
                    rows, y = [], top
                rows.append((text, y + ascent))
                y += leading
                consumed += len(text)
    if rows or not page_count:
        save()
    return page_count


def main():
    if hasattr(os, "nice"):
        try:
            os.nice(10)
        except OSError:
            pass
    folder = Path(sys.argv[1]).resolve()
    with (folder / "input.json").open(encoding="utf-8") as file:
        payload = json.load(file)
    pages = render(payload, folder)
    emit(event="done", pages=pages, peak_mb=peak_memory_mb())


if __name__ == "__main__":
    try:
        main()
    except ImportError as exc:
        emit(
            event="error",
            message="轻量绘图需要 Pillow，请在 AstrBot 的 Python 环境安装插件 requirements.txt。",
            detail=str(exc),
        )
        sys.exit(1)
    except Exception as exc:  # noqa: BLE001 - report isolated worker failures to parent
        emit(event="error", message=str(exc) or type(exc).__name__)
        sys.exit(1)
