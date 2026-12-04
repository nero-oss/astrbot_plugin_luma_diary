"""Editable task instructions; identity/schema checks remain in application code."""

DEFAULTS = {
    "diary": "请以你的人格、口吻和第一人称写 {{date}} 的日记。总结本会话全天有记录的聊天，叙事自然、有细节和情感，不写流水账，不冒充用户。开头写日期，直接输出纯文本。",
    "dynamic": "综合 {{date}} 所有参与会话的公开要点，以机器人第一人称写80～180字的一天感想，去重并自然融合，不逐个介绍群聊，直接输出动态文字。",
    "profile": "只为实际发言的用户提取简短、有长期价值的画像。关注兴趣、偏好、持续事项及明确纠正。用户事实必须有该用户自己的原话依据；机器人建议、玩笑和猜测不作为用户事实。不推断敏感身份。topic 使用稳定属性名，新事实明确纠正时更新相应属性。",
}


def validate_prompts(payload):
    if not isinstance(payload, dict) or set(payload) - set(DEFAULTS):
        raise ValueError("提示词包含未知字段。")
    result = dict(DEFAULTS, **payload)
    if any(
        not isinstance(v, str) or not v.strip() or len(v) > 12000
        for v in result.values()
    ):
        raise ValueError("每组提示词需要1～12000字。")
    return result


def instruction(store, kind, day):
    values = validate_prompts(store.meta("task_prompts", DEFAULTS))
    return values[kind].replace("{{date}}", day)
