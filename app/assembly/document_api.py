"""单据查阅、打印和分享的原有接口。"""

from dataclasses import dataclass
from typing import Any, Callable

from services.document_watch import (
    _build_pending_document_rows, _document_nav_matches, _document_nav_material_terms,
    _document_nav_related, _document_nav_value, _format_document_nav_date,
    _pending_action_label, _pending_document_search_text, _pending_status_label,
    _serialize_document_nav_item, DOCUMENT_NAVIGATION_MODULES, PENDING_DOCUMENT_MODULES,
)
from models import MrpRun, SalesQuotation, SalesShipment, WorkOrder
from services.document_filters import (
    _apply_header_or_item_contract_filters, _apply_in_order_search, _apply_order_partner_text_filter,
    _apply_out_order_search, _apply_purchase_request_search, _apply_status_date_filters,
    _apply_subcontract_issue_search, _apply_subcontract_receive_search, _apply_subcontract_search,
    _document_status_terms, _get_order_list_filters, _status_from_search_keyword,
)
from services.document_print_context import (
    _fmt_date, _material_row_common, _material_unit_name,
    _normalize_html_template_content, _operator_name, _print_status_label,
    _render_generic_document_print, _render_html_print_content,
    _subcontract_issue_status_label,
    _subcontract_receive_status_label, _subcontract_status_label,
)
from services.document_share_render import _render_order_image, _render_order_pdf, _share_pdf_text
from services.wechat_config import (
    _share_image_font, _wechat_share_default_config,
    _wechat_share_log_message_summary, _wechat_share_log_status_label,
    _wechat_share_log_trigger_label, _wechat_share_master_enabled, _wechat_share_time_is_valid,
    _wechat_share_today_in_orders,
)
from core.wecom import (
    _WECOM_WEBHOOK_HOST, _WECOM_WEBHOOK_PATH,
    _wechat_share_wecom_webhook, _wechat_share_wecom_webhook_allowed,
)
from services.wechat_share_images import (
    _WECHAT_SHARE_IMAGE_RETENTION_DAYS, _WECHAT_SHARE_IMAGE_NAME_RE, _WECHAT_SHARE_CLEANUP_STATE,
    _wechat_share_output_dir, _wechat_share_safe_filename, _bind_image_cleanup, _bind_daily_cleanup,
)
from services.wechat_transport import (
    _LOOPBACK_NO_PROXY, _WECOM_IMAGE_MAX_BYTES, _WECHAT_SHARE_HEALTH_CACHE,
    _WECHAT_SHARE_HEALTH_CACHE_TTL_SECONDS, _wechat_share_wecom_image_bytes,
    _wechat_share_helper_url_allowed, _wechat_share_helper_health_url,
    _bind_helper_sender, _bind_wecom_sender, _bind_delivery, _bind_helper_health,
    _bind_helper_auth, _wechat_helper_task_payload,
)
from services.wechat_share_jobs import (
    _bind_completion_share, _bind_order_share, _bind_daily_share, _bind_scheduled_share,
)
from services.document_share_queries import _share_order_labels, _load_share_order


@dataclass(frozen=True)
class DocumentInputs:
    """由入口按调用时的值构造，避免提前固定权限、配置和可替换的回调。"""
    _build_order_share_image: Any
    _render_order_image: Any
    _render_order_pdf: Any
    _share_image_font: Any
    _share_order_labels: Any
    _wechat_share_cleanup_old_images: Any
    _wechat_share_cleanup_old_images_daily: Any
    _wechat_share_default_config: Any
    _wechat_share_deliver: Any
    _wechat_share_master_enabled: Any
    _wechat_share_order: Any
    _wechat_share_output_dir: Any
    _wechat_share_send_image: Any
    _wechat_share_send_wecom: Any
    _wechat_share_today_in_orders: Any
    _wechat_share_wecom_webhook: Any
    price_dimension_enabled: Any
    run_wechat_share_for_today: Any


def _assemble_document(
    app, current: Callable[[], DocumentInputs],
):
    """单据查阅、打印和分享的原有接口。"""
    _wechat_share_cleanup_old_images = _bind_image_cleanup(
        app, _wechat_share_output_dir=lambda: current()._wechat_share_output_dir(),
    )
    _wechat_share_cleanup_old_images_daily = _bind_daily_cleanup(
        app, _wechat_share_cleanup_old_images=lambda: current()._wechat_share_cleanup_old_images(),
    )
    _wechat_share_send_image = _bind_helper_sender(app)
    _wechat_share_send_wecom = _bind_wecom_sender(app)
    _wechat_share_deliver = _bind_delivery(
        lambda: current()._wechat_share_wecom_webhook(),
        lambda *a, **kw: current()._wechat_share_send_wecom(*a, **kw),
        lambda *a, **kw: current()._wechat_share_send_image(*a, **kw),
    )
    _wechat_share_get_helper_health = _bind_helper_health(app)
    _async_wechat_share_on_complete = _bind_completion_share(
        _wechat_share_master_enabled=lambda: current()._wechat_share_master_enabled(),
        _wechat_share_order=lambda *a, **kw: current()._wechat_share_order(*a, **kw),
    )
    _wechat_share_order = _bind_order_share(
        _build_order_share_image=lambda *a: current()._build_order_share_image(*a),
        _wechat_share_output_dir=lambda: current()._wechat_share_output_dir(),
        _wechat_share_deliver=lambda *a, **kw: current()._wechat_share_deliver(*a, **kw),
    )
    run_wechat_share_for_today = _bind_daily_share(
        app, _wechat_share_master_enabled=lambda: current()._wechat_share_master_enabled(),
        _wechat_share_default_config=lambda: current()._wechat_share_default_config(),
        _wechat_share_today_in_orders=lambda: current()._wechat_share_today_in_orders(),
        _wechat_share_wecom_webhook=lambda: current()._wechat_share_wecom_webhook(),
        _wechat_share_order=lambda *a, **kw: current()._wechat_share_order(*a, **kw),
    )
    run_due_wechat_share_jobs = _bind_scheduled_share(
        app, _wechat_share_cleanup_old_images_daily=lambda: current()._wechat_share_cleanup_old_images_daily(),
        _wechat_share_master_enabled=lambda: current()._wechat_share_master_enabled(),
        run_wechat_share_for_today=lambda **kw: current().run_wechat_share_for_today(**kw),
    )

    def _build_order_share_pdf(order, module_key):
        return current()._render_order_pdf(order, module_key, order_labels=current()._share_order_labels,
                                 price_dimension_enabled=current().price_dimension_enabled)


    def _build_order_share_image(order, module_key):
        return current()._render_order_image(order, module_key, order_labels=current()._share_order_labels,
                                   price_dimension_enabled=current().price_dimension_enabled, _share_image_font=current()._share_image_font)

    _wechat_helper_authorized = _bind_helper_auth(app)

    return (
        _wechat_share_cleanup_old_images, _wechat_share_cleanup_old_images_daily, _wechat_share_send_image,
        _wechat_share_send_wecom, _wechat_share_deliver, _wechat_share_get_helper_health,
        _async_wechat_share_on_complete, _wechat_share_order, run_wechat_share_for_today, run_due_wechat_share_jobs,
        _build_order_share_pdf, _build_order_share_image, _wechat_helper_authorized,
    )
