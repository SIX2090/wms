"""AI-C11 巡检和跟进任务的步骤、提交、失败记录及用户隔离。"""
import logging
from datetime import datetime
from db import db
from flask import g
from flask_login import current_user
from models.ai import AIAgentStep, AIAgentTask
from sqlalchemy.orm import joinedload


def _ai_create_agent_task(agent_type, objective):
    task = AIAgentTask(
        ai_run_id=getattr(g, 'ai_run_id', None),
        user_id=current_user.id,
        agent_type=agent_type,
        objective=objective[:300],
        status='running',
    )
    db.session.add(task)
    db.session.flush()
    return task


def _ai_add_agent_step(task, step_no, name, tool_name, data_scope, result_summary, action_label='', action_url='', status='completed', risk_level='read', error_message=''):
    step = AIAgentStep(
        task_id=task.id,
        step_no=step_no,
        name=name[:120],
        tool_name=(tool_name or '')[:100],
        risk_level=(risk_level or 'read')[:30],
        status=(status or 'completed')[:30],
        data_scope=(data_scope or '')[:300],
        result_summary=(result_summary or '')[:1000],
        action_label=(action_label or '')[:100],
        action_url=(action_url or '')[:300],
        error_message=(error_message or '')[:500] or None,
        completed_at=datetime.now(),
    )
    db.session.add(step)
    return step


def _ai_finish_agent_task(task, status, summary, next_action_url=''):
    task.status = status
    task.summary = (summary or '')[:1000]
    task.next_action_url = (next_action_url or '')[:300]
    task.completed_at = datetime.now()
    db.session.commit()
    return task


def _ai_fail_agent_task(task, label):
    # AI_FIX_TASK: AI-BROWSER-AUDIT-FIX-20261031-001
    """Keep a failed analysis task visible without reporting successful execution."""
    task_id = task.id
    values = {field: getattr(task, field) for field in ('ai_run_id', 'user_id', 'agent_type', 'objective', 'created_at')}
    db.session.rollback()
    logging.getLogger('app').exception('%s Agent 执行失败', label)
    failed = db.session.get(AIAgentTask, task_id)
    if failed is None or any(getattr(failed, field) != value for field, value in values.items()):
        failed = AIAgentTask(**values, status='failed')
        db.session.add(failed)
    _ai_finish_agent_task(failed, 'failed', f'{label}执行失败，请重试或联系管理员。')
    return failed, 'execution_failed'


def _ai_agent_task_query():
    query = AIAgentTask.query.options(joinedload(AIAgentTask.user))
    if current_user.role != 'admin':
        query = query.filter_by(user_id=current_user.id)
    return query
