"""AI 巡检及跟进任务。主程序仅注入尚未下沉到服务层的依赖。"""

from flask import flash, redirect, render_template, request, url_for
from flask_login import login_required
from sqlalchemy.orm import selectinload

from models.ai import AIAgentTask
from utils import require_role


def register_ai_agent_tasks_routes(app, *,
        _ai_agent_task_query, _ai_capability_allowed, _ai_run_purchase_followup_agent,
        _ai_run_sales_followup_agent, _ai_run_warehouse_patrol_agent,
):
    @app.route('/ai/agent_tasks')
    @login_required
    def ai_agent_task_list():
        agent_type = (request.args.get('agent_type') or '').strip()
        query = _ai_agent_task_query()
        if agent_type:
            query = query.filter_by(agent_type=agent_type)
        tasks = query.order_by(AIAgentTask.created_at.desc(), AIAgentTask.id.desc()).limit(200).all()
        stats_base = _ai_agent_task_query()
        stats = {
            'total': stats_base.count(),
            'warehouse_patrol': stats_base.filter_by(agent_type='warehouse_patrol').count(),
            'purchase_followup': stats_base.filter_by(agent_type='purchase_followup').count(),
            'completed': stats_base.filter_by(status='completed').count(),
        }
        return render_template(
            'ai_agent_tasks.html', tasks=tasks, stats=stats, agent_type=agent_type,
            can_run_warehouse_patrol=_ai_capability_allowed('warehouse_patrol_agent', source='page', audit=False),
            can_run_purchase_followup=_ai_capability_allowed('purchase_followup_agent', source='page', audit=False),
        )

    @app.route('/ai/agent_tasks/<int:id>')
    @login_required
    def ai_agent_task_detail(id):
        task = _ai_agent_task_query().options(selectinload(AIAgentTask.steps)).filter(AIAgentTask.id == id).first_or_404()
        steps = sorted(task.steps or [], key=lambda step: (step.step_no or 0, step.id or 0))
        return render_template('ai_agent_task_detail.html', task=task, steps=steps)

    @app.route('/ai/agent_tasks/run/warehouse_patrol', methods=['POST'])
    @require_role('warehouse')
    @login_required
    def ai_agent_run_warehouse_patrol():
        from pydantic import ValidationError
        from services.route_inputs import validate_command_body
        try:
            validate_command_body()
        except (ValidationError, ValueError):
            flash('此操作不接受额外参数。', 'danger')
            return redirect(url_for('ai_agent_task_list'))
        task, error = _ai_run_warehouse_patrol_agent()
        if error:
            if error == 'execution_failed':
                flash('仓库巡检执行失败，请查看详情后重试。', 'danger')
            else:
                flash('当前账号没有权限运行仓库巡检 Agent。', 'danger')
            return redirect(url_for('ai_agent_task_detail', id=task.id) if task is not None else url_for('ai_agent_task_list'))
        flash('仓库巡检 Agent 已完成。', 'success')
        return redirect(url_for('ai_agent_task_detail', id=task.id))

    @app.route('/ai/agent_tasks/run/purchase_followup', methods=['POST'])
    @require_role('purchase')
    @login_required
    def ai_agent_run_purchase_followup():
        from pydantic import ValidationError
        from services.route_inputs import validate_command_body
        try:
            validate_command_body()
        except (ValidationError, ValueError):
            flash('此操作不接受额外参数。', 'danger')
            return redirect(url_for('ai_agent_task_list'))
        task, error = _ai_run_purchase_followup_agent()
        if error:
            if error == 'execution_failed':
                flash('采购跟进执行失败，请查看详情后重试。', 'danger')
            else:
                flash('当前账号没有权限运行采购跟进 Agent。', 'danger')
            return redirect(url_for('ai_agent_task_detail', id=task.id) if task is not None else url_for('ai_agent_task_list'))
        flash('采购跟进 Agent 已完成。', 'success')
        return redirect(url_for('ai_agent_task_detail', id=task.id))

    @app.route('/ai/agent_tasks/run/sales_followup', methods=['POST'])
    @require_role('sales')
    @login_required
    def ai_agent_run_sales_followup():
        from pydantic import ValidationError
        from services.route_inputs import validate_command_body
        try:
            validate_command_body()
        except (ValidationError, ValueError):
            flash('此操作不接受额外参数。', 'danger')
            return redirect(url_for('ai_agent_task_list'))
        task, error = _ai_run_sales_followup_agent()
        if error:
            flash('当前账号没有权限运行销售跟进 Agent。', 'danger')
            return redirect(url_for('ai_agent_task_list'))
        flash('销售跟进 Agent 已完成。', 'success')
        return redirect(url_for('ai_agent_task_detail', id=task.id))
