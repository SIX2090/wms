"""AI-C01 请求级助手、报表与只读问答绑定。"""


def bind_assistant(
    app, *,
    ai_prices_visible, ai_rollout_allowed, ai_can_query, ai_inventory_page, ai_consumption,
    ai_setting_int, check_draft, assistant, stream, knowledge, intent, today, exceptions,
    sales, health, tasks, roadmap, navigation, analysis,
):
    """AI-C01 保留每次请求的身份、价格和灰度检查。"""
    from ai.legacy import AssistantEndpoints

    # AI-C01 绑定操作而非策略结果，保留每次请求的实时价格、灰度与身份检查。
    app.extensions['wms_assistant'] = AssistantEndpoints(
        check_draft=check_draft,
        assistant=assistant,
        stream=stream,
    )
    app.extensions['wms_ai_prices_visible'] = ai_prices_visible
    app.extensions['wms_ai_rollout_allowed'] = ai_rollout_allowed
    from ai.read_answers import ReadAnswers

    app.extensions['wms_ai_can_query'] = ai_can_query
    app.extensions['wms_ai_inventory_page'] = ai_inventory_page
    app.extensions['wms_ai_consumption'] = ai_consumption
    app.extensions['wms_ai_setting_int'] = ai_setting_int
    app.extensions['wms_read_answers'] = ReadAnswers(
        knowledge=knowledge,
        intent=intent,
        today=today,
        exceptions=exceptions,
        sales=sales,
        health=health,
        tasks=tasks,
        roadmap=roadmap,
        navigation=navigation,
        analysis=analysis,
    )


def bind_speech(
    app, *,
    gateway, get_setting, current_endpoint,
):
    """AI-MOB-VOICE-F01 状态使用原端点，转写走请求时的端点。"""
    from ai.speech_recognition import _bind_asr, _bind_asr_endpoint

    endpoint = _bind_asr_endpoint(config=app.config, get_system_setting=get_setting)
    recognize = _bind_asr(gateway, logger=app.logger, _asr_tokenhub_endpoint=current_endpoint)
    app.extensions['wms_asr_endpoint'] = endpoint
    return endpoint, recognize


def bind_replenishment(
    app, *,
    create_draft, replenishment_threshold, replenishment_prices, replenishment_out,
):
    """AI-C12 补货建议只绑定已有草稿入口，价格及复核阈值按调用解析。"""
    app.extensions['wms_extracted_draft'] = create_draft
    app.extensions['wms_replenishment_threshold'] = replenishment_threshold
    app.extensions['wms_replenishment_prices'] = replenishment_prices
    app.extensions['wms_replenishment_out'] = replenishment_out


def bind_status(
    app, *,
    models, local_only, backups, skills,
):
    """助手展示的模型、备份和技能均使用最新配置。"""
    from ai.ops.assistant_status import AssistantStatus

    app.extensions['wms_assistant_status'] = AssistantStatus(
        configured=lambda: models.configured(),
        vision_enabled=lambda: models.vision_enabled(),
        model=lambda **kw: models.model(**kw),
        local_only=local_only,
        backups=backups,
        skills=skills,
    )


def bind_insights(
    app, *,
    fast_route, tool_call, router,
):
    """沿用查询路由器的库存和流水方法，快速分流与工具调用保留晚绑定。"""
    from ai.insights import InsightHandlers

    app.extensions['wms_insight_handlers'] = InsightHandlers(
        fast_route=fast_route,
        tool_call=tool_call,
        flow=router.flow,
        stock=router.stock,
    )
