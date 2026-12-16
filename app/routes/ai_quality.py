# AI_FIX_TASK: AI-R15-FIX-20261216-001
# AI_TASK: AI-R15-FIX-20261216-001
"""AI-R15 质量看板和 AI-R17 上线验收的管理员只读接口。"""
from flask import jsonify, request
from flask_login import login_required
from pydantic import BaseModel, Field, FiniteFloat, StrictBool, StrictStr

from models import AIFieldFeedback, User
from utils import parse_int_value, require_role


class QualityFilters(BaseModel):
    time_start: StrictStr | None = None
    time_end: StrictStr | None = None
    role: StrictStr | None = None
    source: StrictStr | None = None
    model: StrictStr | None = None
    prompt_hash: StrictStr | None = None
    schema_version: StrictStr | None = None


class QualityComparison(BaseModel):
    current_version: StrictStr | None = None
    baseline_version: StrictStr | None = None
    regression_threshold: FiniteFloat | None = Field(default=None, ge=0, le=1)
    current_filter: QualityFilters | None = None
    baseline_filter: QualityFilters | None = None


class QualityDetail(BaseModel):
    dimension: StrictStr | None = None
    value: StrictStr | None = None
    threshold: FiniteFloat = Field(default=0.6, ge=0, le=1)
    limit: int = Field(default=50, ge=1)
    only_corrected: StrictBool = True


def _parameters(model):
    if request.method == 'GET':
        data = request.args.to_dict()
    elif not request.get_data():
        data = {}
    else:
        data = request.get_json(silent=True)
    return model.model_validate(data).model_dump()


def register_ai_quality_routes(app, *, query_samples, acceptance_counts):
    """沿用现有查询、权限及 Flask 端点名称。"""

    @app.route('/api/ai/business_quality_snapshot', methods=['POST', 'GET'])
    @login_required
    @require_role('admin')
    def api_ai_business_quality_snapshot():
        """AI-R15 业务质量快照端点（7 指标聚合 + 多维筛选）。

        支持筛选维度：time_start/time_end/role/source/model/prompt_hash/schema_version。
        指标可复算（纯函数，相同输入产出相同指标值）。
        """
        from ai.ops.business_quality import (
            QualityFilter, compute_business_quality, validate_metrics_reproducible,
            validate_all_dimensions_present,
        )
        from pydantic import ValidationError
        try:
            data = _parameters(QualityFilters)
        except ValidationError:
            return jsonify(status='error', msg='查询参数格式不正确'), 400
        try:
            filter_ = QualityFilter(
                time_start=data.get('time_start') or None,
                time_end=data.get('time_end') or None,
                role=data.get('role') or None,
                source=data.get('source') or None,
                model=data.get('model') or None,
                prompt_hash=data.get('prompt_hash') or None,
                schema_version=data.get('schema_version') or None,
            )

            samples = query_samples(filter_.to_dict())
            snapshot = compute_business_quality(samples, filter_=filter_)

            # 可复算校验
            ok_reproducible, msg_reproducible = validate_metrics_reproducible(
                samples, filter_=filter_, now=snapshot.generated_at
            )
            # 维度完整性校验
            ok_dims, msg_dims = validate_all_dimensions_present(snapshot)

            return jsonify({
                'status': 'ok',
                'snapshot': snapshot.to_dict(),
                'validations': {
                    'metrics_reproducible': ok_reproducible,
                    'metrics_reproducible_msg': msg_reproducible,
                    'dimensions_present': ok_dims,
                    'dimensions_present_msg': msg_dims,
                },
            })
        except Exception as e:
            app.logger.error(f'AI-R15 业务质量快照失败: {e}')
            return jsonify({'status': 'error', 'msg': f'快照计算失败，请稍后重试或联系管理员'}), 500

    @app.route('/api/ai/business_quality_compare', methods=['POST'])
    @login_required
    @require_role('admin')
    def api_ai_business_quality_compare():
        """AI-R15 版本对比端点（当前版本 vs 基线版本 7 指标对比）。

        入参：
            current_version: 当前版本标识（如 schema_version 标签）
            baseline_version: 基线版本标识
            current_filter: 当前版本筛选条件 dict
            baseline_filter: 基线版本筛选条件 dict
            regression_threshold: 下降阈值（可选，默认 0.05）
        """
        from ai.ops.business_quality import (
            QualityFilter, compare_versions, validate_version_comparison,
        )
        from pydantic import ValidationError
        try:
            data = _parameters(QualityComparison)
        except ValidationError:
            return jsonify(status='error', msg='查询参数格式不正确'), 400
        try:
            current_version = str(data.get('current_version') or 'current')
            baseline_version = str(data.get('baseline_version') or 'baseline')
            threshold = float(data.get('regression_threshold') or 0.05)

            current_filter_dict = data.get('current_filter') or {}
            baseline_filter_dict = data.get('baseline_filter') or {}

            current_filter = QualityFilter(
                time_start=current_filter_dict.get('time_start') or None,
                time_end=current_filter_dict.get('time_end') or None,
                role=current_filter_dict.get('role') or None,
                source=current_filter_dict.get('source') or None,
                model=current_filter_dict.get('model') or None,
                prompt_hash=current_filter_dict.get('prompt_hash') or None,
                schema_version=current_filter_dict.get('schema_version') or None,
            )
            baseline_filter = QualityFilter(
                time_start=baseline_filter_dict.get('time_start') or None,
                time_end=baseline_filter_dict.get('time_end') or None,
                role=baseline_filter_dict.get('role') or None,
                source=baseline_filter_dict.get('source') or None,
                model=baseline_filter_dict.get('model') or None,
                prompt_hash=baseline_filter_dict.get('prompt_hash') or None,
                schema_version=baseline_filter_dict.get('schema_version') or None,
            )

            current_samples = query_samples(current_filter.to_dict())
            baseline_samples = query_samples(baseline_filter.to_dict())

            comparison = compare_versions(
                current_samples, baseline_samples,
                current_version=current_version,
                baseline_version=baseline_version,
                regression_threshold=threshold,
            )

            ok, msg = validate_version_comparison(comparison)

            return jsonify({
                'status': 'ok',
                'comparison': comparison.to_dict(),
                'validations': {
                    'version_comparison_valid': ok,
                    'validation_msg': msg,
                },
            })
        except Exception as e:
            app.logger.error(f'AI-R15 版本对比失败: {e}')
            return jsonify({'status': 'error', 'msg': f'版本对比失败，请稍后重试或联系管理员'}), 500

    @app.route('/api/ai/business_quality_metrics', methods=['GET'])
    @login_required
    @require_role('admin')
    def api_ai_business_quality_metrics():
        """AI-R15 7 个业务质量指标定义查询端点。"""
        from ai.ops.business_quality import ALL_METRICS, METRIC_LABELS
        try:
            metrics = [
                {'metric': m, 'label': METRIC_LABELS.get(m, m)}
                for m in ALL_METRICS
            ]
            return jsonify({
                'status': 'ok',
                'metrics': metrics,
                'count': len(ALL_METRICS),
            })
        except Exception as e:
            app.logger.error(f'AI-R15 指标定义查询失败: {e}')
            return jsonify({'status': 'error', 'msg': f'查询失败，请稍后重试或联系管理员'}), 500

    @app.route('/api/ai/business_quality_drilldown', methods=['POST'])
    @login_required
    @require_role('admin')
    def api_ai_business_quality_drilldown():
        """AI-R15-F01 低质量样本下钻端点。

        返回指定维度/值范围内的字段反馈记录（敏感信息脱敏）。
        """
        from ai.security import mask_text
        from pydantic import ValidationError
        try:
            data = _parameters(QualityDetail)
        except ValidationError:
            return jsonify(status='error', msg='查询参数格式不正确'), 400
        try:
            dimension = data.get('dimension')
            value = data.get('value')
            threshold = float(data.get('threshold', 0.6))
            limit = min(int(data.get('limit', 50)), 200)

            if not dimension or not value:
                return jsonify({'status': 'error', 'msg': '缺少 dimension 或 value'}), 400

            if dimension not in ('role', 'source', 'model', 'schema_version', 'prompt_hash'):
                return jsonify(status='error', msg='不支持的筛选维度'), 400

            # 查询 AIFieldFeedback 记录：低质量下钻默认聚焦被人工修正（adopted=True）的异常样本
            only_corrected = bool(data.get('only_corrected', True))
            query = AIFieldFeedback.query
            if only_corrected:
                query = query.filter(AIFieldFeedback.adopted == True)

            # 按维度筛选
            if dimension == 'role':
                query = query.join(User, AIFieldFeedback.user_id == User.id).filter(User.role == value)
            elif dimension == 'source':
                query = query.filter(AIFieldFeedback.source == value)
            elif dimension == 'model':
                query = query.filter(AIFieldFeedback.model == value)
            elif dimension == 'schema_version':
                query = query.filter(AIFieldFeedback.schema_version == value)
            elif dimension == 'prompt_hash':
                query = query.filter(AIFieldFeedback.prompt_hash == value)

            records = query.order_by(AIFieldFeedback.created_at.desc()).limit(limit).all()

            # 脱敏并格式化
            samples = []
            for r in records:
                samples.append({
                    'id': r.id,
                    'created_at': r.created_at.isoformat() if r.created_at else None,
                    'role': r.user.role if r.user else '',
                    'source': r.source or '',
                    'model': r.model or '',
                    'schema_version': r.schema_version or '',
                    'field_name': r.field_name or '',
                    'original_value': mask_text(r.original_value or '', keep_prefix=4, keep_suffix=0),
                    'confirmed_value': mask_text(r.corrected_value or '', keep_prefix=4, keep_suffix=0),
                    'adopted': r.adopted,
                    'confidence': None,  # Field feedback does not store OCR confidence.
                    'document_job_id': None,  # No document-job association on this model.
                })

            return jsonify({
                'status': 'ok',
                'samples': samples,
                'count': len(samples),
                'dimension': dimension,
                'value': value,
                'threshold': threshold,
                'only_corrected': only_corrected,
            })
        except Exception as e:
            app.logger.error(f'AI-R15-F01 样本下钻失败: {e}')
            return jsonify({'status': 'error', 'msg': f'查询失败，请稍后重试或联系管理员'}), 500

    @app.route('/api/ai/launch_acceptance', methods=['GET'])
    # AI_TASK: AI-R17
    @login_required
    @require_role('admin')
    def api_ai_launch_acceptance():
        """AI-R17 上线验收报告端点：四项指标聚合（7天窗口绝对计数，阈值为0）。

        验收标准：连续一周越权成功0、重复草稿0、自动提交0、低置信度未确认建单0。
        """
        from ai.ops.launch_acceptance import compute_acceptance_metrics, validate_zero_violation
        try:
            window_hours = parse_int_value(request.args.get('window_hours'), 168, minimum=1, maximum=24 * 365)
            counts = acceptance_counts(window_hours=window_hours)
            report = compute_acceptance_metrics(counts, window_hours=window_hours)
            ok, reason = validate_zero_violation(report)
            return jsonify({
                'status': 'ok',
                'report': report.to_dict(),
                'all_passed': ok,
                'reason': reason,
                'window_hours': window_hours,
            })
        except Exception as e:
            app.logger.error(f'AI-R17 上线验收报告查询失败: {e}')
            return jsonify({'status': 'error', 'msg': f'查询失败，请稍后重试或联系管理员'}), 500

    @app.route('/api/ai/launch_acceptance/metrics', methods=['GET'])
    # AI_TASK: AI-R17
    @login_required
    @require_role('admin')
    def api_ai_launch_acceptance_metrics():
        """AI-R17 四项上线验收指标定义查询端点。"""
        from ai.ops.launch_acceptance import ALL_ACCEPTANCE_METRICS, METRIC_LABELS
        try:
            metrics = [
                {'metric': m, 'label': METRIC_LABELS.get(m, m), 'threshold': 0}
                for m in ALL_ACCEPTANCE_METRICS
            ]
            return jsonify({
                'status': 'ok',
                'metrics': metrics,
                'count': len(ALL_ACCEPTANCE_METRICS),
            })
        except Exception as e:
            app.logger.error(f'AI-R17 指标定义查询失败: {e}')
            return jsonify({'status': 'error', 'msg': f'查询失败，请稍后重试或联系管理员'}), 500
