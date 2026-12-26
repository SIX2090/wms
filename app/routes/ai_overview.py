"""AI 运维、上线检查和业务质量页面。主程序仅注入尚未下沉到服务层的依赖。"""

from flask import render_template
from flask_login import login_required
from sqlalchemy.orm import joinedload

from models.ai import AIRun
from services.ai_retention_settings import _ai_data_retention_config
from utils import require_role


def register_ai_overview_routes(app, *,
        _ai_ops_metrics, _ai_prelaunch_checks,
):
    @app.route('/ai/ops')
    @login_required
    @require_role('admin')
    def ai_ops_dashboard():
        metrics_24h = _ai_ops_metrics(window_hours=24)
        metrics_7d = _ai_ops_metrics(window_hours=168)
        recent_runs = AIRun.query.options(joinedload(AIRun.user)).order_by(AIRun.started_at.desc()).limit(50).all()
        return render_template('ai_ops_dashboard.html', metrics_24h=metrics_24h, metrics_7d=metrics_7d, recent_runs=recent_runs)

    @app.route('/ai/data-retention')
    @login_required
    @require_role('admin')
    def ai_data_retention_page():
        """AI-R14-F01 数据保留管理页面（展示管理员已保存的保留策略）。"""
        from ai.ops.data_retention import CATEGORY_CONVERSATIONS, CATEGORY_IMAGES, CATEGORY_TASKS, CATEGORY_FEEDBACK, CATEGORY_AUDIT
        config_obj = _ai_data_retention_config(dry_run=True)

        def _days(category, fallback):
            policy = config_obj.get_policy(category)
            return policy.retention_days if policy else fallback

        config = {
            'conversations_days': _days(CATEGORY_CONVERSATIONS, 90),
            'images_days': _days(CATEGORY_IMAGES, 30),
            'tasks_days': _days(CATEGORY_TASKS, 180),
            'feedback_days': _days(CATEGORY_FEEDBACK, 365),
            'audit_days': _days(CATEGORY_AUDIT, 0),
            'dry_run': config_obj.dry_run,
            'enabled': config_obj.enabled,
        }
        return render_template('ai_data_retention.html', config=config)

    @app.route('/ai/prelaunch')
    @login_required
    @require_role('admin')
    def ai_prelaunch_page():
        report = _ai_prelaunch_checks()
        return render_template('ai_prelaunch.html', report=report)

    @app.route('/ai/acceptance')
    @login_required
    @require_role('admin')
    def ai_acceptance_page():
        """AI-R18-F02：管理员只读验收台和人工 go/no-go 签署入口。"""
        # AI_TASK: AI-R18-F02
        return render_template('ai_acceptance.html')

    @app.route('/ai/business_quality')
    @login_required
    @require_role('admin')
    def ai_business_quality_page():
        """AI-R15-F01 业务质量运营看板页面。"""
        return render_template('ai_business_quality.html')
