"""AI-C01、FEATURE-2026-10-08-EXCEL 的共享模型操作与早期蓝图。"""
from collections.abc import Callable
from dataclasses import dataclass

from ai.routes import ai_bp
from routes.unit import unit_bp


@dataclass(frozen=True)
class ModelCalls:
    # 多端共用的操作，绝不在注册时求值或保存用户、开关和模型配置。
    configured: Callable
    chat: Callable
    vision_enabled: Callable
    call_vision: Callable
    intent: Callable
    model: Callable
    endpoint: Callable


def mount_blueprints(
    app, *,
    csrf, decrypt_setting, bearer_user, models,
):
    """先配置 OCR 操作，再挂蓝图，最后只豁免指定 Bearer 端点。"""
    app.register_blueprint(ai_bp)

    # 阶段1：AI v2 兼容层（使用新 Provider + 工具模块）
    from ai.v2_routes import register_ai_v2_routes
    register_ai_v2_routes(app, decrypt_setting=decrypt_setting)

    # 业务域 Blueprint（试点）：单位域。url_prefix='' 保持原 URL 路径不变。
    app.register_blueprint(unit_bp)
    # AI 反馈域路由：AI-FEEDBACK-LOOP-001 待修清单页（admin 只读，无 LLM）。
    from routes.ai_feedback import ai_feedback_bp
    app.register_blueprint(ai_feedback_bp)
    # 单据 OCR 导出 Excel：FEATURE-2026-10-08-EXCEL（拍照→提取→xlsx 下载）。
    from routes.ai_excel import ai_excel_bp, configure_ocr_excel_actions, OcrExcelActions
    configure_ocr_excel_actions(
        app,
        OcrExcelActions(
            bearer_user=bearer_user,
            llm_configured=lambda: models.configured(),
            vision_enabled=lambda: models.vision_enabled(),
            call_vision=models.call_vision,
        ),
    )
    app.register_blueprint(ai_excel_bp)
    # FEATURE-2026-10-08-EXCEL：App 原生端走 Bearer Token（无 CSRF token），
    # 豁免导出接口的 CSRF 检查；权限由 _web_or_api_role_required 独立校验。
    csrf.exempt(app.view_functions['ai_excel.api_document_ocr_excel'])
