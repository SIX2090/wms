"""AI-R12 知识库版本查询、状态持久化与记录转换。"""
import logging
from datetime import datetime
from db import db
from models.ai import AIKnowledgeVersion

_logger = logging.getLogger('app')


# AI-R12: 知识库版本生命周期状态机
# draft -> in_review -> published -> deprecated -> archived
AI_KNOWLEDGE_VERSION_STATUSES = ('draft', 'in_review', 'published', 'deprecated', 'archived')
AI_KNOWLEDGE_VERSION_STATUS_LABELS = {
    'draft': '草稿',
    'in_review': '待审核',
    'published': '已发布',
    'deprecated': '已失效',
    'archived': '已归档',
}
AI_KNOWLEDGE_VERSION_SOURCES = ('manual', 'system', 'imported', 'ai_generated')


def _ai_kv_to_dataclass(kv: 'AIKnowledgeVersion') -> 'KnowledgeVersion':
    """ORM AIKnowledgeVersion 转纯数据 KnowledgeVersion。"""
    from ai.knowledge_lifecycle import KnowledgeVersion
    keywords = tuple(k.strip() for k in (kv.keywords or '').split(',') if k.strip())
    allowed_roles = tuple(r.strip() for r in (kv.allowed_roles or '').split(',') if r.strip())
    return KnowledgeVersion(
        id=kv.id,
        knowledge_key=kv.knowledge_key,
        version=kv.version or 1,
        title=kv.title or '',
        summary=kv.summary or '',
        content=kv.content or '',
        rule=kv.rule or '',
        page_endpoint=kv.page_endpoint or '',
        page_label=kv.page_label or '',
        keywords=keywords,
        source=kv.source or 'manual',
        status=kv.status or 'draft',
        allowed_roles=allowed_roles,
        published_by=kv.published_by,
        published_at=kv.published_at.isoformat() if kv.published_at else None,
        updated_at=kv.updated_at.isoformat() if kv.updated_at else '',
        created_at=kv.created_at.isoformat() if kv.created_at else '',
        superseded_by=kv.superseded_by,
    )


def _ai_kv_query_all_versions():
    """AI-R12 查询所有知识版本（含未发布）。返回 list[KnowledgeVersion]。"""
    try:
        rows = AIKnowledgeVersion.query.order_by(
            AIKnowledgeVersion.knowledge_key,
            AIKnowledgeVersion.version.desc(),
        ).all()
        return [_ai_kv_to_dataclass(r) for r in rows]
    except Exception as exc:  # noqa: BLE001
        _logger.warning(f'查询知识版本异常: {exc}')
        return []


def _ai_kv_query_published():
    """AI-R12 查询所有已发布版本（供检索用）。返回 list[KnowledgeVersion]。"""
    try:
        rows = (
            AIKnowledgeVersion.query
            .filter_by(status='published')
            .order_by(AIKnowledgeVersion.knowledge_key)
            .all()
        )
        return [_ai_kv_to_dataclass(r) for r in rows]
    except Exception as exc:  # noqa: BLE001
        _logger.warning(f'查询已发布知识异常: {exc}')
        return []


def _ai_kv_query_published_by_key(knowledge_key: str):
    """AI-R12 按 key 查询已发布版本（唯一）。返回 KnowledgeVersion 或 None。"""
    try:
        row = (
            AIKnowledgeVersion.query
            .filter_by(knowledge_key=knowledge_key, status='published')
            .first()
        )
        return _ai_kv_to_dataclass(row) if row else None
    except Exception as exc:  # noqa: BLE001
        _logger.warning(f'按 key 查询已发布知识异常: {exc}')
        return None


def _ai_kv_query_versions_by_key(knowledge_key: str):
    """AI-R12 按 key 查询全部版本（含历史）。返回 list[KnowledgeVersion]。"""
    try:
        rows = (
            AIKnowledgeVersion.query
            .filter_by(knowledge_key=knowledge_key)
            .order_by(AIKnowledgeVersion.version.desc())
            .all()
        )
        return [_ai_kv_to_dataclass(r) for r in rows]
    except Exception as exc:  # noqa: BLE001
        _logger.warning(f'按 key 查询知识版本异常: {exc}')
        return []


def _ai_kv_update_status(version_id: int, status: str, published_by=None, published_at=None, superseded_by=None):
    """AI-R12 更新版本状态（draft/in_review/published/deprecated/archived）。

    published_by/published_at 仅 published 状态写入；
    superseded_by 仅 deprecated 状态写入（被哪个版本替代）。
    """
    row = AIKnowledgeVersion.query.get(version_id)
    if row is None:
        raise ValueError(f'知识版本 {version_id} 不存在')
    row.status = status
    row.updated_at = datetime.now()
    if status == 'published':
        row.published_by = published_by
        row.published_at = published_at or datetime.now()
    elif status == 'deprecated':
        row.superseded_by = superseded_by
    db.session.commit()
    return _ai_kv_to_dataclass(row)


def _ai_kv_next_version_number(knowledge_key: str) -> int:
    """计算同 key 下一版本号。"""
    try:
        max_version = db.session.query(db.func.max(AIKnowledgeVersion.version)).filter_by(
            knowledge_key=knowledge_key
        ).scalar() or 0
        return int(max_version) + 1
    except Exception:
        return 1
