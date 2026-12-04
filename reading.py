"""Reading preferences are stored server-side: Pages sandboxes lack localStorage."""

import math

DEFAULTS = {
    "font": "wenkai",
    "font_size": 18,
    "line_height": 2.0,
    "letter_spacing": 0.035,
    "paragraph_gap": 0.9,
    "width": "comfortable",
}


def validate_reading(payload):
    if not isinstance(payload, dict) or set(payload) - set(DEFAULTS):
        raise ValueError("阅读设置包含未知字段。")
    result = dict(DEFAULTS, **payload)
    if result["font"] not in ("wenkai", "serif", "sans") or result["width"] not in (
        "comfortable",
        "wide",
        "narrow",
    ):
        raise ValueError("字体或版心选项不正确。")
    for key, lower, upper in (
        ("font_size", 14, 28),
        ("line_height", 1.4, 2.8),
        ("letter_spacing", 0, 0.15),
        ("paragraph_gap", 0.3, 2),
    ):
        value = result[key]
        if (
            type(value) not in (int, float)
            or not math.isfinite(value)
            or not lower <= value <= upper
        ):
            raise ValueError("阅读设置数值超出允许范围。")
    return result
