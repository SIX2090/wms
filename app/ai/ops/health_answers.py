"""AI-C15 健康检查与修复清单只读取业务参数、账户、日志和备份元数据。"""
from ai.help_intents import _ai_is_system_fix_list_question, _ai_is_system_health_question
from ai.ops.assistant_status import _status
from ai.read_answers import can_query as _ai_capability_allowed
from ai.reply_cards import _ai_json_response, _ai_permission_denied_response
from core.settings import (
    allow_negative_location_stock, allow_negative_stock, inventory_alert_enabled,
    location_management_enabled, purchase_in_order_requires_order,
)
from datetime import datetime, timedelta
from flask import url_for
from models import LoginLog, OperationLog, User


def _ai_system_health_response(message, context=None, force=False):
    if not force and not _ai_is_system_health_question(message):
        return None
    if not _ai_capability_allowed('admin_insights'):
        return _ai_permission_denied_response('admin_insights')

    now_value = datetime.now()
    cutoff = now_value - timedelta(days=7)
    failed_login_count = LoginLog.query.filter(LoginLog.status == 'failed', LoginLog.login_time >= cutoff).count()
    locked_user_count = User.query.filter(User.locked_until.isnot(None), User.locked_until > now_value).count()
    inactive_user_count = User.query.filter(User.status.in_(('disabled', 'inactive'))).count()
    admin_count = User.query.filter(User.role == 'admin', User.status.notin_(('disabled', 'inactive'))).count()
    recent_operation_count = OperationLog.query.filter(OperationLog.created_at >= cutoff).count()
    recent_delete_count = OperationLog.query.filter(
        OperationLog.created_at >= cutoff,
        OperationLog.operation_type.like('%删除%'),
    ).count()

    backup_files = _status().backups()
    latest_backup = backup_files[0] if backup_files else None
    latest_backup_age_days = None
    if latest_backup:
        latest_backup_age_days = int((now_value.timestamp() - latest_backup.stat().st_mtime) // 86400)

    ai_ready = _status().configured()
    vision_ready = ai_ready and _status().vision_enabled()
    warnings = []
    if not ai_ready:
        warnings.append('AI大模型未完整配置')
    if not vision_ready:
        warnings.append('图片识别未就绪')
    if failed_login_count > 10:
        warnings.append('近7天登录失败偏多')
    if locked_user_count:
        warnings.append('存在锁定账号')
    if admin_count == 0:
        warnings.append('没有启用管理员账号')
    if not latest_backup:
        warnings.append('未发现数据库备份')
    elif latest_backup_age_days is not None and latest_backup_age_days > 7:
        warnings.append('最近备份超过7天')
    if allow_negative_stock():
        warnings.append('允许负库存已开启')
    if location_management_enabled() and allow_negative_location_stock():
        warnings.append('允许库位负库存已开启')
    if not purchase_in_order_requires_order():
        warnings.append('采购入库不强制来源采购订单')

    cards = [
        {'title': 'AI助手配置', 'meta': f'大模型 {"已就绪" if ai_ready else "未就绪"}；图片识别 {"已启用" if vision_ready else "未就绪"}；模型 {_status().model()}', 'url': url_for('system_settings_page')},
        {'title': '登录安全', 'meta': f'近7天登录失败 {failed_login_count} 次；锁定账号 {locked_user_count} 个；停用账号 {inactive_user_count} 个', 'url': url_for('user_list')},
        {'title': '数据库备份', 'meta': f'备份文件 {len(backup_files)} 个；最近 {latest_backup.name if latest_backup else "-"}；距今 {latest_backup_age_days if latest_backup_age_days is not None else "-"} 天', 'url': url_for('backup_page')},
        {'title': '业务控制参数', 'meta': f'负库存 {"允许" if allow_negative_stock() else "禁止"}；库位管理 {"启用" if location_management_enabled() else "未启用"}；采购入库来源订单 {"强制" if purchase_in_order_requires_order() else "未强制"}', 'url': url_for('system_settings_page')},
        {'title': '操作活跃度', 'meta': f'近7天操作 {recent_operation_count} 次；删除类操作 {recent_delete_count} 次', 'url': url_for('index')},
    ]
    level = '高' if len(warnings) >= 4 else ('中' if warnings else '低')
    lines = [
        f'**系统管理AI体检：风险 {level}**',
        f'- AI助手：大模型 {"已就绪" if ai_ready else "未就绪"}；图片识别 {"已就绪" if vision_ready else "未就绪"}。',
        f'- 登录安全：近7天失败 {failed_login_count} 次；锁定账号 {locked_user_count} 个；启用管理员 {admin_count} 个。',
        f'- 备份：发现 {len(backup_files)} 个备份；最近备份 {latest_backup.name if latest_backup else "-"}；距今 {latest_backup_age_days if latest_backup_age_days is not None else "-"} 天。',
        f'- 控制参数：负库存 {"允许" if allow_negative_stock() else "禁止"}；库位负库存 {"允许" if allow_negative_location_stock() else "禁止"}；采购入库来源采购订单 {"强制" if purchase_in_order_requires_order() else "未强制"}。',
        f'- 近7天操作：{recent_operation_count} 次；删除类操作 {recent_delete_count} 次。',
    ]
    if warnings:
        lines.append('')
        lines.append('需要关注：' + '；'.join(warnings) + '。')
    lines.extend([
        '',
        '建议：系统管理AI只做体检、解释和定位入口；用户权限、关键配置、备份删除/恢复必须由管理员手工确认。',
    ])
    return _ai_json_response(
        '\n'.join(lines),
        cards,
        [
            {'label': '系统设置', 'url': url_for('system_settings_page')},
            {'label': '用户管理', 'url': url_for('user_list')},
            {'label': '数据备份', 'url': url_for('backup_page')},
            {'label': '识图自检', 'url': '#', 'prompt': '识图能力自检'},
        ],
    )


def _ai_system_fix_list_response(message, context=None, force=False):
    if not force and not _ai_is_system_fix_list_question(message):
        return None
    if not _ai_capability_allowed('admin_insights'):
        return _ai_permission_denied_response('admin_insights')

    now_value = datetime.now()
    cutoff = now_value - timedelta(days=7)
    tasks = []
    cards = []

    def add_task(priority, title, detail, action_label, action_url):
        tasks.append({
            'priority': priority,
            'title': title,
            'detail': detail,
            'action_label': action_label,
            'action_url': action_url,
        })
        cards.append({
            'title': title,
            'meta': f'优先级 {priority}：{detail}',
            'url': action_url,
        })

    if not _status().configured():
        add_task(5, '配置AI大模型连接', 'AI助手当前不能稳定调用大模型，请检查启用状态、接口地址、模型名称和API Key。', '系统设置', url_for('system_settings_page'))
    if not _status().vision_enabled():
        add_task(4, '启用图片识别配置', '送货单、标签、拍照入库依赖图片识别，建议配置支持视觉的模型后做识图自检。', 'AI助手参数', url_for('system_settings_page'))

    backup_files = _status().backups()
    latest_backup = backup_files[0] if backup_files else None
    latest_backup_age_days = None
    if latest_backup:
        latest_backup_age_days = int((now_value.timestamp() - latest_backup.stat().st_mtime) // 86400)
    if not latest_backup:
        add_task(5, '创建数据库备份', '当前未发现数据库备份，升级、导入、批量维护前风险较高。', '数据备份', url_for('backup_page'))
    elif latest_backup_age_days is not None and latest_backup_age_days > 7:
        add_task(4, '更新数据库备份', f'最近备份距今 {latest_backup_age_days} 天，建议先创建新备份再做批量操作。', '数据备份', url_for('backup_page'))

    failed_login_count = LoginLog.query.filter(LoginLog.status == 'failed', LoginLog.login_time >= cutoff).count()
    locked_users = User.query.filter(User.locked_until.isnot(None), User.locked_until > now_value).order_by(User.locked_until.desc()).limit(5).all()
    if failed_login_count > 10:
        add_task(4, '排查登录失败', f'近7天登录失败 {failed_login_count} 次，建议核对账号、密码策略和异常IP。', '用户管理', url_for('user_list'))
    for user in locked_users:
        add_task(3, f'处理锁定账号 {user.username}', f'账号锁定至 {user.locked_until}，需要管理员确认是否解锁或重置密码。', '用户管理', url_for('user_list', search=user.username))

    admin_count = User.query.filter(User.role == 'admin', User.status.notin_(('disabled', 'inactive'))).count()
    if admin_count == 0:
        add_task(5, '恢复管理员账号', '当前没有启用状态的管理员账号，系统管理操作可能无法闭环。', '用户管理', url_for('user_list'))

    if allow_negative_stock():
        add_task(4, '复核允许负库存', '当前允许物料负库存，可能掩盖出库、盘点或入库滞后问题。', '系统设置', url_for('system_settings_page'))
    if location_management_enabled() and allow_negative_location_stock():
        add_task(4, '复核库位负库存', '已启用库位管理但允许库位负库存，库位账实一致性风险较高。', '系统设置', url_for('system_settings_page'))
    if not inventory_alert_enabled():
        add_task(3, '启用库存预警', '库存预警未启用，低库存补货、基础资料体检的预警能力会受限。', '系统设置', url_for('system_settings_page'))
    if not purchase_in_order_requires_order():
        add_task(3, '复核采购入库来源控制', '采购入库不强制关联采购订单，采购申请-订单-入库追踪会变弱。', '系统设置', url_for('system_settings_page'))

    delete_logs = (
        OperationLog.query
        .filter(OperationLog.created_at >= cutoff, OperationLog.operation_type.like('%删除%'))
        .order_by(OperationLog.created_at.desc())
        .limit(5)
        .all()
    )
    if delete_logs:
        add_task(2, '复核近期删除操作', f'近7天发现 {len(delete_logs)} 条删除类操作样本，建议确认是否为正常维护。', '首页', url_for('index'))

    tasks.sort(key=lambda item: item['priority'], reverse=True)
    cards.sort(key=lambda item: int(str(item.get('meta', '')).split('优先级 ')[1].split('：')[0]) if '优先级 ' in str(item.get('meta', '')) else 0, reverse=True)

    if not tasks:
        return _ai_json_response(
            '系统管理修复清单当前为空。AI配置、备份、登录安全和关键业务控制参数没有发现需要优先处理的问题。',
            [],
            [
                {'label': '系统体检', 'url': '#', 'prompt': '系统管理AI体检'},
                {'label': '系统设置', 'url': url_for('system_settings_page')},
                {'label': '数据备份', 'url': url_for('backup_page')},
            ],
        )

    lines = [
        '**系统管理修复清单**',
        f'- 待处理项：{len(tasks)} 项；高优先级 {sum(1 for item in tasks if item["priority"] >= 4)} 项。',
        '',
        '| 优先级 | 待办 | 说明 |',
        '|---:|---|---|',
    ]
    for item in tasks[:12]:
        lines.append(f'| {item["priority"]} | {item["title"]} | {item["detail"]} |')
    lines.extend([
        '',
        '处理边界：AI只生成清单和入口，不会自动改权限、改配置、删除备份或恢复数据库。',
    ])
    return _ai_json_response(
        '\n'.join(lines),
        cards[:16],
        [
            {'label': '系统体检', 'url': '#', 'prompt': '系统管理AI体检'},
            {'label': '系统设置', 'url': url_for('system_settings_page')},
            {'label': '用户管理', 'url': url_for('user_list')},
            {'label': '数据备份', 'url': url_for('backup_page')},
        ],
    )
