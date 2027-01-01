"""主档、备份与移动扫码入口。"""
import os

MOBILE_SCAN_MODES = {
    'in': {'title': '手机入库', 'icon': 'bi-box-arrow-in-down'},
    'out': {'title': '手机出库', 'icon': 'bi-box-arrow-up'},
    'query': {'title': '手机查询', 'icon': 'bi-search'},
    'check': {'title': '手机盘点', 'icon': 'bi-clipboard-check'},
    'confirm': {'title': '待确认', 'icon': 'bi-inbox'},
}

ANDROID_APK_PATHS = (
    # Packaged APK shipped beside the repository entrypoints.
    os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), 'app-release.apk'),
    # Backward-compatible Android project build output.
    os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        'android-native-wms', 'app', 'build', 'outputs', 'apk', 'release', 'app-release.apk'
    ),
)

from routes.supplier import register_supplier_routes
from routes.category import register_category_routes
from routes.employee import register_employee_routes
from routes.material import register_material_routes
from routes.brand_barcode import register_brand_barcode_routes
from routes.customer import register_customer_routes
from routes.warehouse import register_warehouse_routes
from routes.department import register_department_routes
from routes.contract import register_contract_routes
from routes.backup import register_backup_routes
from routes.approval import register_approval_routes
from routes.mobile import register_mobile_routes, _recognize_rate_limited
from routes.wechat_share import register_wechat_share_routes
from routes.health import register_health_routes


def mount_catalog(
    app, *,
    MAX_REASONABLE_PRICE, MAX_REASONABLE_STOCK, save_material_image_from_url,
    search_material_images_online, ensure_material_dedupe_unique_index,
    find_material_dedupe_conflicts, merge_material_duplicates,
    format_file_size, create_sqlite_online_backup,
):
    """保留供应商之后的匿名探活路由。合并索引仅在确认合并时执行。"""
    register_supplier_routes(app)
    # 进程级健康检查：/healthz 免认证探活端点（F1.4），注册于最前，业务路由加载失败不影响其语义。
    register_health_routes(app)
    register_category_routes(app)
    register_employee_routes(app)
    register_material_routes(
        app,
        MAX_REASONABLE_PRICE=MAX_REASONABLE_PRICE,
        MAX_REASONABLE_STOCK=MAX_REASONABLE_STOCK,
        _save_material_image_from_url=save_material_image_from_url,
        _search_material_images_online=search_material_images_online,
        # Route registration takes an operation reference; index work belongs to confirmed merge.
        ensure_material_dedupe_unique_index=ensure_material_dedupe_unique_index,
        find_material_dedupe_conflicts=find_material_dedupe_conflicts,
        merge_material_duplicates=merge_material_duplicates,
    )
    register_brand_barcode_routes(app)
    register_customer_routes(app)
    register_warehouse_routes(app)
    register_department_routes(app)
    register_contract_routes(app)
    register_backup_routes(
        app,
        format_file_size=format_file_size,
        create_sqlite_online_backup=create_sqlite_online_backup,
    )
    register_approval_routes(app)


def mount_mobile(
    app, *,
    csrf, models, asr_call_tokenhub, get_android_apk_paths, get_mobile_scan_modes,
    wechat_share_helper_url_allowed, wechat_share_get_helper_health, wechat_share_output_dir,
    wechat_share_send_image, wechat_share_send_wecom, format_file_size,
    run_wechat_share_for_today,
):
    """H5、Bearer 双通道扫码与微信分享。"""
    from routes.scan_enrollment import register_scan_enrollment
    register_scan_enrollment(app, csrf, models, rate_limited=_recognize_rate_limited)
    register_mobile_routes(
        app,
        _ai_call_llm_vision=models.call_vision,
        _ai_llm_configured=models.configured,
        _ai_llm_vision_enabled=models.vision_enabled,
        _asr_call_tokenhub=asr_call_tokenhub,
        get_android_apk_paths=get_android_apk_paths,
        get_mobile_scan_modes=get_mobile_scan_modes,
    )

    # 这些端点接受不携带 CSRF 的 Bearer 请求，双通道鉴权会另行验证网页会话的 CSRF。
    for _endpoint in (
        'mobile_scan_submit', 'mobile_check_scan_void', 'mobile_scan_batch_draft',
        'mobile_scan_draft_confirm', 'mobile_recognize_material', 'mobile_asr',
        'mobile_material_archive_upload', 'mobile_material_archive_delete_image',
    ):
        csrf.exempt(app.view_functions[_endpoint])
    register_wechat_share_routes(
        app,
        _wechat_share_helper_url_allowed=wechat_share_helper_url_allowed,
        _wechat_share_get_helper_health=wechat_share_get_helper_health,
        _wechat_share_output_dir=wechat_share_output_dir,
        _wechat_share_send_image=wechat_share_send_image,
        _wechat_share_send_wecom=wechat_share_send_wecom,
        format_file_size=format_file_size,
        run_wechat_share_for_today=run_wechat_share_for_today,
    )
