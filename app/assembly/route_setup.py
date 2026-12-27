"""登录管理器初始化后，按原顺序挂载蓝图和各业务域。"""

from dataclasses import dataclass
from typing import Any, Callable


@dataclass(frozen=True)
class RouteSetupInputs:
    """由入口按调用时的值构造，避免提前固定权限、配置和可替换的回调。"""
    ANDROID_APK_PATHS: Any
    INIT_CONFIRM_PHRASE: Any
    MOBILE_SCAN_MODES: Any
    SYSTEM_SETTING_DEFINITIONS: Any
    SecretEncryptionError: Any
    _ai_analysis_consumption_trend: Any
    _ai_benchmark_roadmap_response: Any
    _ai_call_llm_chat: Any
    _ai_call_llm_intent: Any
    _ai_call_llm_vision: Any
    _ai_capability_allowed: Any
    _ai_capability_allowed_by_rollout: Any
    _ai_draft_check_response: Any
    _ai_exception_workbench_response: Any
    _ai_execute_intent: Any
    _ai_handle_chat_stream_request: Any
    _ai_handle_warehouse_assistant_request: Any
    _ai_knowledge_response: Any
    _ai_llm_configured: Any
    _ai_llm_endpoint: Any
    _ai_llm_model: Any
    _ai_llm_vision_enabled: Any
    _ai_page_navigation_response: Any
    _ai_report_prices_visible: Any
    _ai_sales_workbench_response: Any
    _ai_stage4_deep_analysis_response: Any
    _ai_system_health_response: Any
    _ai_task_list_response: Any
    _ai_test_llm_vision: Any
    _ai_today_summary: Any
    _asr_call_tokenhub: Any
    _async_wechat_share_on_complete: Any
    _build_report_excel_download: Any
    _build_report_filters: Any
    _build_report_payload: Any
    _collect_report_export_rows: Any
    _init_business_data_keep_users_and_settings: Any
    _save_material_image_from_url: Any
    _search_material_images_online: Any
    _secret_decrypt: Any
    _secret_encrypt: Any
    _serialize_excel_value: Any
    _share_image_font: Any
    _sql_paged_inventory_analysis_report: Any
    _wechat_share_default_config: Any
    _wechat_share_get_helper_health: Any
    _wechat_share_helper_url_allowed: Any
    _wechat_share_output_dir: Any
    _wechat_share_send_image: Any
    _wechat_share_send_wecom: Any
    build_report_dashboard_context: Any
    create_sqlite_online_backup: Any
    find_material_dedupe_conflicts: Any
    format_file_size: Any
    get_bearer_user: Any
    get_system_setting_int: Any
    merge_material_duplicates: Any
    run_wechat_share_for_today: Any


def _assemble_route_setup(
    MAX_REASONABLE_PRICE, MAX_REASONABLE_STOCK, ModelCalls, app, bind_assistant, csrf,
    ensure_material_dedupe_unique_index, mount_blueprints, mount_catalog, mount_mobile, mount_operations,
    mount_reporting, mount_sales, current: Callable[[], RouteSetupInputs],
):
    """登录管理器初始化后，按原顺序挂载蓝图和各业务域。"""
    _route_models = ModelCalls(
        configured=lambda *a, **kw: current()._ai_llm_configured(*a, **kw),
        chat=lambda *a, **kw: current()._ai_call_llm_chat(*a, **kw),
        vision_enabled=lambda *a, **kw: current()._ai_llm_vision_enabled(*a, **kw),
        call_vision=lambda *a, **kw: current()._ai_call_llm_vision(*a, **kw),
        intent=lambda *a, **kw: current()._ai_call_llm_intent(*a, **kw),
        model=lambda *a, **kw: current()._ai_llm_model(*a, **kw),
        endpoint=lambda *a, **kw: current()._ai_llm_endpoint(*a, **kw),
    )
    mount_blueprints(
        app,
        csrf=csrf,
        decrypt_setting=lambda stored: current()._secret_decrypt(stored),
        bearer_user=lambda: current().get_bearer_user(),
        models=_route_models,
    )
    mount_catalog(
        app,
        MAX_REASONABLE_PRICE=MAX_REASONABLE_PRICE,
        MAX_REASONABLE_STOCK=MAX_REASONABLE_STOCK,
        ensure_material_dedupe_unique_index=ensure_material_dedupe_unique_index,
        save_material_image_from_url=lambda *a, **kw: current()._save_material_image_from_url(*a, **kw),
        search_material_images_online=lambda *a, **kw: current()._search_material_images_online(*a, **kw),
        find_material_dedupe_conflicts=lambda *a, **kw: current().find_material_dedupe_conflicts(*a, **kw),
        merge_material_duplicates=lambda *a, **kw: current().merge_material_duplicates(*a, **kw),
        format_file_size=lambda size: current().format_file_size(size),
        create_sqlite_online_backup=lambda source, dest: current().create_sqlite_online_backup(source, dest),
    )
    mount_mobile(
        app,
        csrf=csrf,
        models=_route_models,
        asr_call_tokenhub=lambda *a, **kw: current()._asr_call_tokenhub(*a, **kw),
        get_android_apk_paths=lambda: current().ANDROID_APK_PATHS,
        get_mobile_scan_modes=lambda: current().MOBILE_SCAN_MODES,
        wechat_share_helper_url_allowed=lambda url: current()._wechat_share_helper_url_allowed(url),
        wechat_share_get_helper_health=lambda *a, **kw: current()._wechat_share_get_helper_health(*a, **kw),
        wechat_share_output_dir=lambda *a, **kw: current()._wechat_share_output_dir(*a, **kw),
        wechat_share_send_image=lambda *a, **kw: current()._wechat_share_send_image(*a, **kw),
        wechat_share_send_wecom=lambda *a, **kw: current()._wechat_share_send_wecom(*a, **kw),
        format_file_size=lambda *a, **kw: current().format_file_size(*a, **kw),
        run_wechat_share_for_today=lambda *a, **kw: current().run_wechat_share_for_today(*a, **kw),
    )
    mount_sales(app)
    bind_assistant(
        app,
        ai_prices_visible=lambda: current()._ai_report_prices_visible(),
        ai_rollout_allowed=lambda capability, role, uid: current()._ai_capability_allowed_by_rollout(capability, role, uid),
        ai_can_query=lambda capability: current()._ai_capability_allowed(capability),
        ai_inventory_page=lambda *args, **kw: current()._sql_paged_inventory_analysis_report(*args, **kw),
        ai_consumption=lambda *args, **kw: current()._ai_analysis_consumption_trend(*args, **kw),
        ai_setting_int=lambda key, default: current().get_system_setting_int(key, default),
        check_draft=lambda message, context: current()._ai_draft_check_response(message, context),
        assistant=lambda payload: current()._ai_handle_warehouse_assistant_request(payload),
        stream=lambda payload: current()._ai_handle_chat_stream_request(payload),
        knowledge=lambda message, context: current()._ai_knowledge_response(message, context),
        intent=lambda message, payload, context: current()._ai_execute_intent(message, payload, context),
        today=lambda: current()._ai_today_summary(),
        exceptions=lambda message, context, force: current()._ai_exception_workbench_response(message, context, force=force),
        sales=lambda message, context, force: current()._ai_sales_workbench_response(message, context, force=force),
        health=lambda message, context, force: current()._ai_system_health_response(message, context, force=force),
        tasks=lambda message, context, force: current()._ai_task_list_response(message, context, force=force),
        roadmap=lambda message, context, force: current()._ai_benchmark_roadmap_response(message, context, force=force),
        navigation=lambda message, context: current()._ai_page_navigation_response(message, context),
        analysis=lambda message, context: current()._ai_stage4_deep_analysis_response(message, context),
    )
    mount_operations(
        app,
        models=_route_models,
        share_completed_receipt=lambda *a, **kw: current()._async_wechat_share_on_complete(*a, **kw),
    )
    mount_reporting(
        app,
        models=_route_models,
        build_report_excel_download=lambda *a, **kw: current()._build_report_excel_download(*a, **kw),
        build_report_filters=lambda *a, **kw: current()._build_report_filters(*a, **kw),
        build_report_payload=lambda *a, **kw: current()._build_report_payload(*a, **kw),
        collect_report_export_rows=lambda *a, **kw: current()._collect_report_export_rows(*a, **kw),
        serialize_excel_value=lambda *a, **kw: current()._serialize_excel_value(*a, **kw),
        build_report_dashboard_context=lambda *a, **kw: current().build_report_dashboard_context(*a, **kw),
        definitions=lambda: current().SYSTEM_SETTING_DEFINITIONS,
        encrypt=lambda value: current()._secret_encrypt(value),
        encryption_error=lambda: current().SecretEncryptionError,
        llm_test_vision=lambda *a, **kw: current()._ai_test_llm_vision(*a, **kw),
        init_confirm_phrase=lambda: current().INIT_CONFIRM_PHRASE,
        init_business_data=lambda *a, **kw: current()._init_business_data_keep_users_and_settings(*a, **kw),
        share_config=lambda: current()._wechat_share_default_config(),
        share_image=lambda *a, **kw: current()._wechat_share_send_image(*a, **kw),
        share_font=lambda *a, **kw: current()._share_image_font(*a, **kw),
        share_output_dir=lambda: current()._wechat_share_output_dir(),
    )

    return (
        _route_models,
    )
