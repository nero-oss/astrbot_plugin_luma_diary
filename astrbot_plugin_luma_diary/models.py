"""Task-specific model selection without changing AstrBot's chat provider."""


def model_value(value):
    return value.strip() if isinstance(value, str) else ""


def selected_provider(config, session):
    override = model_value(session.get("provider_id_override"))
    if override:
        return override
    task = session.get(
        "generation_task", "dynamic" if "provider_id_override" in session else "diary"
    )
    if task == "summary":
        return model_value(config.get("summary_provider_id")) or model_value(
            config.get("provider_id")
        )
    key = {
        "diary": "provider_id",
        "facts": "facts_provider_id",
        "dynamic": "dynamic_provider_id",
    }.get(task)
    if key is None:
        raise ValueError("未知的模型调用任务。")
    return model_value(config.get(key))


def provider_options(context):
    """Expose only public identifiers and model names, never provider config."""
    result = []
    for provider in getattr(context, "get_all_providers", list)():
        config = getattr(provider, "provider_config", {})
        identity = model_value(config.get("id"))
        if not identity:
            continue
        result.append({"id": identity, "model": str(provider.get_model() or "")})
    return sorted(result, key=lambda item: item["id"])
