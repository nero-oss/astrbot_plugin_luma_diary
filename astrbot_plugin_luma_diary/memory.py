"""Bounded, local topic retrieval; no LLM calls or persisted request state."""

import re
from datetime import timedelta

from .storage_clock import now

RECALL = re.compile(
    r"记得|记不记|还记|回忆|想起|之前|以前|上次|昨天|前天|最近|近况|往事|曾经|日记|画像|记忆|了解我|认识我|我是谁|remember|recall|last time",
    re.IGNORECASE,
)
FOLLOWUP = re.compile(r"^(那|这个|那个|这件|那件|后来|然后|接着|继续|它|他|她|还有呢)")
STABLE = re.compile(r"称呼|名字|职业|身份|语言|偏好|喜好|习惯|兴趣|爱好|口味|饮食")
QUESTION = re.compile(
    r"[？?]|什么|哪|怎么|多少|几[点时号日天次个]|何时|谁|是否|吗|么|有没有|还在|能否|when|what|where|who|do you",
    re.IGNORECASE,
)
MEMORY_REQUEST = re.compile(
    r"还记得|记不记得|你.{0,8}记得|记得吗|记得我|请.{0,4}回忆|帮我.{0,4}回忆|回忆(?:一下|下|起|我们|我|之前|以前|上次|昨天|前天|最近)|帮我想起|想起.{0,8}吗|翻.{0,6}日记|查.{0,8}(?:记录|日记|画像|记忆)|看看.{0,8}(?:日记|画像|记忆)|根据.{0,8}(?:记忆|画像)|了解我|认识我|我是谁|remember|recall",
    re.IGNORECASE,
)
PERSONAL = re.compile(
    r"我(?:们|的|平时|一般|通常|最|更|喜欢|爱喝|爱吃|习惯|讨厌|偏好)|我的.{0,12}(?:口味|偏好|喜好|习惯|兴趣|爱好|名字|职业|称呼)"
)
PERSONAL_QUESTION = re.compile(
    r"我(?:们)?(?:平时|一般|通常|最|更)?(?:喜欢|爱喝|爱吃|习惯|讨厌|偏好|喜不喜欢|爱不爱|喝不喝)[^，,。！？?]{0,12}(?:什么|哪|多少|吗|么|[?？])|我的.{0,12}(?:什么|哪|多少|谁|如何|有哪些|怎么样|[?？])|我(?:们)?(?:叫|是做|学).{0,8}(?:什么|谁|吗|[？?])"
)
PAST = re.compile(
    r"之前|以前|上次|昨天|前天|最近|近况|当时|刚才|刚刚|曾经|聊过|说过|约.{0,8}(?:哪|几|何时|什么时候)"
)
SCOPE = re.compile(r"群里|群聊|其他群|别的群|另一个群|私聊|别的会话|其他会话")


def needs_memory(text, contexts=(), *, followup=True):
    """Conservative local intent gate; topic overlap alone is insufficient."""
    text = text[:1000].strip()
    if re.match(
        r"^(?:这次|本轮|现在|请)?(?:不用|不要|不需要|别)(?:调用|读取|检索|使用|查|翻|回忆|想起)",
        text,
    ):
        return False
    if (text == "回忆" or MEMORY_REQUEST.search(text)) and (
        not re.match(r"我(?:还)?记得", text) or QUESTION.search(text)
    ):
        return True
    if re.search(r"日记|画像|记忆|聊天记录", text) and (
        re.search(r"看|读|查|翻|导出|总结|\d{4}-\d{2}-\d{2}", text)
        or (
            QUESTION.search(text)
            and re.search(r"我|我们|你写|之前|昨天|前天|今天|上次", text)
        )
    ):
        return True
    if QUESTION.search(text) and (
        PERSONAL_QUESTION.search(text)
        or SCOPE.search(text)
        or (
            PAST.search(text)
            and re.search(r"我|我们|你|聊|说|约|那件|这件|的事|发生|做了", text)
        )
    ):
        return True
    if PERSONAL.search(text) and re.search(r"按|根据|结合|参考|推荐", text):
        return True
    if followup and len(text) <= 16 and FOLLOWUP.search(text):
        previous = next(
            (
                content_text(m.get("content"))
                for m in reversed((contexts or [])[-12:])
                if isinstance(m, dict) and m.get("role") == "user"
            ),
            "",
        )
        return bool(previous and needs_memory(previous, followup=False))
    return False


FILLERS = re.compile(
    r"你还记得我吗|你还记得我|之前聊了什么|最近发生了什么|最近发生什么|发生了什么|聊过什么|聊了什么|你觉得呢|你觉得|你怎么看|那你|觉得呢|那呢|后来呢|接着呢|"
    r"你还记得吗|你还记得|你记得|记不记得|还记得|记得吗|回忆一下|告诉我|帮我|请问|你知道|我想问|我想知道|有没有|怎么样|怎么了|是什么|为什么|之前|以前|上次|昨天|前天|今天|最近|群聊|群里|私聊|日记|画像|记忆|的事|说过|说的|那个|这个|一下|什么|哈哈+|嘿嘿+|你好|早上好|晚上好|早安|晚安|谢谢|嗯嗯|好的|好吧|在吗|你是谁|我是谁|了解我|认识我",
    re.IGNORECASE,
)
STOP = {
    "我的",
    "你的",
    "我们",
    "你们",
    "这个",
    "那个",
    "了吗",
    "的吗",
    "的呢",
    "吗我",
    "我在",
    "你在",
    "是我",
    "我是",
    "还是",
    "可以",
    "一下",
    "事情",
    "时候",
    "现在",
    "当时",
    "今天",
    "明天",
    "最近",
    "然后",
    "就是",
    "怎么",
    "关于",
    "还有",
    "我吗",
    "please",
    "what",
    "about",
    "remember",
    "recall",
    "the",
    "you",
    "are",
    "and",
    "that",
    "this",
    "was",
    "is",
    "me",
    "my",
}


def normalized(text):
    return re.sub(r"\W+", "", text).lower()


def content_text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            p.get("text", "")
            for p in content
            if isinstance(p, dict) and p.get("type") == "text"
        )
    return ""


def keywords(text):
    text = re.sub(r"\d{4}-\d{2}-\d{2}", " ", text[:1000].lower())
    text = FILLERS.sub(" ", text)
    candidates = []
    for run in re.findall(r"[\u4e00-\u9fff]+|[a-z0-9_]{2,}", text):
        candidates.extend(
            [run]
            if not re.fullmatch(r"[\u4e00-\u9fff]+", run) or len(run) <= 2
            else [run[i : i + 2] for i in range(len(run) - 1)]
        )
    return tuple(
        dict.fromkeys(
            term for term in candidates if len(term) >= 2 and term not in STOP
        )
    )[:32]


def score(text, terms):
    text = text.lower()
    return sum(len(term) for term in terms if term in text)


def limit(config, key, default, low, high):
    return max(low, min(high, int(config.get(key, default))))


def select_memory(
    store,
    bot,
    uid,
    sid,
    mid,
    text,
    contexts,
    config,
    *,
    had_context=False,
    current=None,
):
    """Retrieve only on explicit need by default; topic-only mode is optional."""
    explicit_only = config.get("memory_explicit_only", True)
    if explicit_only and not needs_memory(text, contexts):
        return ""
    current = current or now()
    messages = [
        m
        for m in (contexts or [])[-12:]
        if isinstance(m, dict) and m.get("role") in ("user", "assistant")
    ]
    existing = {normalized(content_text(m.get("content"))[-4000:]) for m in messages}
    existing.discard("")
    terms = keywords(text)
    if not terms and FOLLOWUP.search(text):
        previous = next(
            (
                content_text(m.get("content"))
                for m in reversed(messages)
                if m.get("role") == "user"
            ),
            "",
        )
        terms = keywords(previous)
    recall = bool(RECALL.search(text) or re.search(r"\d{4}-\d{2}-\d{2}", text))
    total = limit(config, "memory_chars", 3000, 500, 50000)
    budget = min(
        total,
        limit(
            config,
            "memory_recall_chars" if recall else "memory_chat_chars",
            2600 if recall else 1000,
            200,
            10000,
        ),
    )
    selected, used = [], 0

    def known(value):
        value = normalized(value)
        return not value or any(value in item for item in existing)

    def add(label, value, cap):
        nonlocal used
        if known(value):
            return
        cap = min(cap, budget - used - len(label) - 4)
        if cap < 24:
            return
        value = value if len(value) <= cap else value[: cap - 1] + "…"
        selected.append(f"[{label}] {value}")
        used += len(selected[-1]) + 1
        existing.add(normalized(value.rstrip("…")))

    # Deduplicate attributes before topic ranking so an old preference cannot
    # displace its newer correction just because it matches the current query.
    rows, seen = [], set()
    for row in store.db.execute(
        "SELECT * FROM profile_facts WHERE bot=? AND uid=? ORDER BY (origin='manual') DESC,day DESC,updated DESC,rowid DESC LIMIT 300",
        (bot, uid),
    ):
        key = (
            row["fact"]
            if row["topic"] in ("旧画像", "其他", "日记画像")
            else row["topic"]
        )
        if key not in seen:
            rows.append(dict(row))
            seen.add(key)
    core_cap = min(limit(config, "memory_core_chars", 300, 0, 1000), budget // 3)
    start = used
    core = set()
    for row in rows:
        if (
            row["origin"] != "legacy"
            and (row["origin"] == "manual" or STABLE.search(row["topic"]))
            and (
                not explicit_only
                or (recall and not terms)
                or score(row["topic"] + row["fact"], terms)
            )
            and used - start < core_cap
        ):
            before = used
            label = f"核心画像 UID {uid} · {row['topic']}"
            add(
                label,
                row["fact"],
                min(150, core_cap - (used - start) - len(label) - 4),
            )
            if used > before:
                core.add(row["id"])
        if len(core) >= 3:
            break
    # Raw excerpts retain the existing UID/instance/privacy/deletion guards.
    if (terms or recall) and config.get("recent_chat_enabled", True):
        cap = min(
            limit(config, "recent_chat_chars", 1200, 200, 8000),
            budget // 2,
            budget - used,
        )
        raw = store.recent_person_chat(
            bot,
            uid,
            sid,
            mid,
            hours=limit(config, "recent_chat_hours", 24, 1, 168),
            count=limit(config, "recent_chat_count", 8, 1, 30),
            chars=max(0, cap - 18),
            current=current,
            include_current=not had_context,
            terms=terms,
            rank=lambda value: score(value, terms),
            excluded=existing,
        )
        if raw:
            selected.append("[近期相关聊天]\n" + raw)
            used += len(selected[-1]) + 1
    ranked = sorted(
        rows, key=lambda row: score(row["topic"] + row["fact"], terms), reverse=True
    )
    fact_start = used
    for row in ranked:
        if row["id"] in core or (
            not score(row["topic"] + row["fact"], terms) and not (recall and not terms)
        ):
            continue
        if used - fact_start >= budget // 3:
            break
        add(
            f"人物事实 UID {uid} · {row['day']} · {row['topic']}"
            + (" · 旧画像待核验" if row["origin"] == "legacy" else ""),
            row["fact"],
            min(240, budget // 3 - (used - fact_start)),
        )
    if terms or recall:
        days = limit(config, "memory_days", 7, 1, 50)
        diaries = [
            dict(row)
            for row in store.db.execute(
                "SELECT day,body FROM diaries WHERE session=? ORDER BY day DESC LIMIT ?",
                (sid, days),
            )
        ]
        date_match = re.search(r"\d{4}-\d{2}-\d{2}", text)
        target = (
            date_match[0]
            if date_match
            else (
                current.date() - timedelta(days=2 if "前天" in text else 1)
            ).isoformat()
            if "昨天" in text or "前天" in text
            else ""
        )
        if target:
            row = store.db.execute(
                "SELECT day,body FROM diaries WHERE session=? AND day=?", (sid, target)
            ).fetchone()
            diaries = [dict(row)] if row else []
        snippets = []
        for row in diaries:
            for fragment in re.split(r"\n\s*\n|(?<=[。！？!?])", row["body"]):
                fragment = fragment.strip()
                relevance = score(fragment, terms)
                if fragment and (relevance or (recall and not terms)):
                    # Center the snippet on a match instead of always including
                    # an unrelated opening paragraph of a long diary.
                    positions = [
                        fragment.lower().find(t) for t in terms if t in fragment.lower()
                    ]
                    begin = max(0, min(positions) - 40) if positions else 0
                    snippets.append(
                        (relevance, row["day"], fragment[begin : begin + 300])
                    )
        snippets.sort(key=lambda item: (item[0], item[1]), reverse=True)
        for _, day, fragment in snippets[:8]:
            add(f"会话日记 {day}", fragment, 300)
    return "\n".join(selected)[:budget]
