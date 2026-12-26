"""AI-C04 角色、账号和操作审计的只读应答。敏感数据查询前先核实管理员能力。"""
from ai.help_intents import _ai_is_operation_audit_question, _ai_is_user_permission_question
from ai.read_answers import can_query as _ai_capability_allowed
from ai.reply_cards import _ai_json_response, _ai_permission_denied_response
from datetime import datetime, timedelta
from db import db
from flask import url_for
from models import LoginLog, OperationLog, User
from sqlalchemy import func
from sqlalchemy.orm import joinedload


def _ai_role_label(role):
    return {
        'admin': '管理员',
        'warehouse': '仓库',
        'purchase': '采购',
        'production': '生产',
        'sales': '销售',
        # AI-WMS-FINANCE-ROLE：财务为只读角色，只能看报表/单据/导出，不能做任何录入
        'finance': '财务',
        'user': '普通用户',
    }.get(role or '', role or '未设置')


def _ai_user_permission_response(message, context=None, force=False):
    if not force and not _ai_is_user_permission_question(message):
        return None
    if not _ai_capability_allowed('admin_insights'):
        return _ai_permission_denied_response('admin_insights')

    now_value = datetime.now()
    cutoff = now_value - timedelta(days=7)
    role_rows = db.session.query(User.role, func.count(User.id)).group_by(User.role).all()
    role_counts = {role or '未设置': count or 0 for role, count in role_rows}
    active_admin_count = User.query.filter(User.role == 'admin', User.status.notin_(('disabled', 'inactive'))).count()
    locked_users = User.query.filter(User.locked_until.isnot(None), User.locked_until > now_value).order_by(User.locked_until.desc()).limit(8).all()
    inactive_users = User.query.filter(User.status.in_(('disabled', 'inactive'))).order_by(User.created_at.desc()).limit(8).all()
    failed_login_count = LoginLog.query.filter(LoginLog.status == 'failed', LoginLog.login_time >= cutoff).count()
    failed_user_rows = (
        db.session.query(LoginLog.username, func.count(LoginLog.id).label('cnt'))
        .filter(LoginLog.status == 'failed', LoginLog.login_time >= cutoff)
        .group_by(LoginLog.username)
        .order_by(func.count(LoginLog.id).desc())
        .limit(5)
        .all()
    )

    cards = []
    for role in ('admin', 'warehouse', 'purchase', 'production', 'sales', 'finance', 'user'):
        cards.append({
            'title': f'{_ai_role_label(role)}账号',
            'meta': f'{role_counts.get(role, 0)} 个；建议只授予实际需要的最小权限',
            'url': url_for('user_list', role=role),
        })
    for user in locked_users[:4]:
        cards.append({
            'title': f'锁定账号 {user.username}',
            'meta': f'锁定至 {user.locked_until}；角色 {_ai_role_label(user.role)}',
            'url': url_for('user_list', search=user.username),
        })
    for row in failed_user_rows[:4]:
        cards.append({
            'title': f'登录失败 {row.username or "-"}',
            'meta': f'近7天失败 {row.cnt} 次',
            'url': url_for('user_list', search=row.username or ''),
        })

    warnings = []
    if active_admin_count == 0:
        warnings.append('没有启用管理员账号')
    if role_counts.get('admin', 0) > 3:
        warnings.append('管理员账号偏多，建议复核最小权限')
    if locked_users:
        warnings.append(f'存在 {len(locked_users)} 个锁定账号')
    if failed_login_count > 10:
        warnings.append('近7天登录失败偏多')

    lines = [
        '**权限账号助手**',
        f'- 启用管理员：{active_admin_count} 个；近7天登录失败：{failed_login_count} 次；当前锁定账号：{len(locked_users)} 个。',
        '',
        '| 角色 | 账号数 | 建议边界 |',
        '|---|---:|---|',
        f'| 管理员 | {role_counts.get("admin", 0)} | 用户、系统设置、备份等高风险管理操作，人数要少 |',
        f'| 仓库 | {role_counts.get("warehouse", 0)} | 物料、仓库、出入库、盘点、调拨、调整 |',
        f'| 采购 | {role_counts.get("purchase", 0)} | 采购申请、采购订单、采购入库协同 |',
        f'| 生产 | {role_counts.get("production", 0)} | 生产领料、BOM、委外相关流程 |',
        f'| 销售 | {role_counts.get("sales", 0)} | 销售出库、客户对账相关流程 |',
        # AI-WMS-FINANCE-ROLE：财务只读，系统层面已拦截其所有写操作
        f'| 财务 | {role_counts.get("finance", 0)} | 只读：看报表、查单据、导 Excel，不能录入 |',
        f'| 普通用户 | {role_counts.get("user", 0)} | 查询和基础使用，避免授予高风险操作 |',
    ]
    if locked_users:
        lines.append('')
        lines.append('**锁定账号**')
        for user in locked_users[:5]:
            lines.append(f'- {user.username}：{_ai_role_label(user.role)}，锁定至 {user.locked_until}')
    if failed_user_rows:
        lines.append('')
        lines.append('**登录失败TOP**')
        for row in failed_user_rows:
            lines.append(f'- {row.username or "-"}：{row.cnt} 次')
    if warnings:
        lines.append('')
        lines.append('需要关注：' + '；'.join(warnings) + '。')
    lines.append('')
    lines.append('AI只做权限说明和风险定位，不自动启停账号、不重置密码、不调整角色。')

    return _ai_json_response(
        '\n'.join(lines),
        cards[:16],
        [
            {'label': '用户管理', 'url': url_for('user_list')},
            {'label': '系统体检', 'url': '#', 'prompt': '系统管理AI体检'},
            {'label': '系统清单', 'url': '#', 'prompt': '系统管理修复清单'},
        ],
    )


def _ai_operation_audit_response(message, context=None, force=False):
    if not force and not _ai_is_operation_audit_question(message):
        return None
    if not _ai_capability_allowed('admin_insights'):
        return _ai_permission_denied_response('admin_insights')

    now_value = datetime.now()
    cutoff = now_value - timedelta(days=7)
    total_count = OperationLog.query.filter(OperationLog.created_at >= cutoff).count()
    delete_count = OperationLog.query.filter(
        OperationLog.created_at >= cutoff,
        OperationLog.operation_type.like('%删除%'),
    ).count()
    complete_count = OperationLog.query.filter(
        OperationLog.created_at >= cutoff,
        db.or_(
            OperationLog.operation_type.like('%完成%'),
            OperationLog.operation_type.like('%审核%'),
            OperationLog.operation_type.like('%反审%'),
        ),
    ).count()
    backup_count = OperationLog.query.filter(
        OperationLog.created_at >= cutoff,
        db.or_(
            OperationLog.operation_type.like('%备份%'),
            OperationLog.target_type == 'backup',
        ),
    ).count()

    user_rows = (
        db.session.query(User.username, User.role, func.count(OperationLog.id).label('cnt'))
        .join(OperationLog, OperationLog.user_id == User.id)
        .filter(OperationLog.created_at >= cutoff)
        .group_by(User.id)
        .order_by(func.count(OperationLog.id).desc())
        .limit(8)
        .all()
    )
    type_rows = (
        db.session.query(OperationLog.operation_type, func.count(OperationLog.id).label('cnt'))
        .filter(OperationLog.created_at >= cutoff)
        .group_by(OperationLog.operation_type)
        .order_by(func.count(OperationLog.id).desc())
        .limit(8)
        .all()
    )
    target_rows = (
        db.session.query(OperationLog.target_type, func.count(OperationLog.id).label('cnt'))
        .filter(OperationLog.created_at >= cutoff, OperationLog.target_type.isnot(None), OperationLog.target_type != '')
        .group_by(OperationLog.target_type)
        .order_by(func.count(OperationLog.id).desc())
        .limit(8)
        .all()
    )
    recent_risk_logs = (
        OperationLog.query.options(joinedload(OperationLog.user))
        .filter(
            OperationLog.created_at >= cutoff,
            db.or_(
                OperationLog.operation_type.like('%删除%'),
                OperationLog.operation_type.like('%反审%'),
                OperationLog.operation_type.like('%恢复%'),
                OperationLog.operation_type.like('%备份%'),
            )
        )
        .order_by(OperationLog.created_at.desc())
        .limit(8)
        .all()
    )

    cards = [
        {'title': '近7天操作总览', 'meta': f'操作 {total_count} 次；删除 {delete_count} 次；审核/完成/反审 {complete_count} 次；备份相关 {backup_count} 次', 'url': url_for('operation_audit_page')},
        {'title': '权限账号助手', 'meta': '结合角色分布、锁定账号和登录失败一起判断操作风险', 'url': '#', 'prompt': '权限账号助手'},
        {'title': '系统管理修复清单', 'meta': '查看AI配置、备份、登录安全和危险参数待办', 'url': '#', 'prompt': '系统管理修复清单'},
    ]
    for row in user_rows[:5]:
        cards.append({
            'title': f'活跃用户 {row.username}',
            'meta': f'{_ai_role_label(row.role)}；近7天操作 {row.cnt} 次',
            'url': url_for('user_list', search=row.username or ''),
        })
    for log in recent_risk_logs[:5]:
        cards.append({
            'title': f'{log.operation_type} {log.target_type or ""}'.strip(),
            'meta': f'{log.created_at}；用户 {log.user.username if log.user else "-"}；{(log.operation_content or "")[:80]}',
            'url': url_for('operation_audit_page', username=log.user.username if log.user else '', risk='1'),
        })

    warnings = []
    if delete_count:
        warnings.append(f'近7天有 {delete_count} 次删除类操作')
    if complete_count > 30:
        warnings.append('审核/完成/反审类操作较多，建议抽查来源单据')
    if backup_count == 0:
        warnings.append('近7天没有备份相关操作记录')
    if total_count == 0:
        warnings.append('近7天没有操作日志，需确认系统是否正常记录日志')

    lines = [
        '**操作日志审计助手**',
        f'- 近7天操作：{total_count} 次；删除类 {delete_count} 次；审核/完成/反审 {complete_count} 次；备份相关 {backup_count} 次。',
        '',
    ]
    if user_rows:
        lines.append('| 用户 | 角色 | 操作次数 |')
        lines.append('|---|---|---:|')
        for row in user_rows[:8]:
            lines.append(f'| {row.username or "-"} | {_ai_role_label(row.role)} | {row.cnt} |')
    if type_rows:
        lines.append('')
        lines.append('**操作类型TOP**')
        for row in type_rows[:8]:
            lines.append(f'- {row.operation_type or "-"}：{row.cnt} 次')
    if target_rows:
        lines.append('')
        lines.append('**对象类型TOP**')
        for row in target_rows[:8]:
            lines.append(f'- {row.target_type or "-"}：{row.cnt} 次')
    if recent_risk_logs:
        lines.append('')
        lines.append('**近期风险操作样本**')
        for log in recent_risk_logs[:6]:
            lines.append(f'- {log.created_at} {log.user.username if log.user else "-"}：{log.operation_type} / {log.target_type or "-"} / {(log.operation_content or "")[:60]}')
    if warnings:
        lines.append('')
        lines.append('需要关注：' + '；'.join(warnings) + '。')
    lines.append('')
    lines.append('AI只做日志审计和风险提示，不自动删除日志、不撤销操作、不修改单据。')

    return _ai_json_response(
        '\n'.join(lines),
        cards[:16],
        [
            {'label': '操作审计', 'url': url_for('operation_audit_page')},
            {'label': '权限助手', 'url': '#', 'prompt': '权限账号助手'},
            {'label': '系统体检', 'url': '#', 'prompt': '系统管理AI体检'},
            {'label': '用户管理', 'url': url_for('user_list')},
        ],
    )
