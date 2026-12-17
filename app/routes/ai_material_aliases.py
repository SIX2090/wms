"""AI 物料别名。主程序仅注入尚未下沉到服务层的依赖。"""

from flask import flash, redirect, render_template, request, url_for
from flask_login import login_required
from sqlalchemy.orm import joinedload

from core.audit import log_operation
from db import db
from models import Material
from models.ai import AIMaterialAlias
from utils import require_role


def register_ai_material_aliases_routes(app, *,
        _ai_learn_material_alias, _clean_int,
):
    @app.route('/ai/material_alias')
    @require_role('warehouse', 'purchase')
    @login_required
    def ai_material_alias_list():
        search = (request.args.get('search') or '').strip()
        # AI_TASK: AI-R07：默认仅展示未禁用的别名（disabled=False）
        show_disabled = request.args.get('show_disabled') == '1'
        query = AIMaterialAlias.query.options(
            joinedload(AIMaterialAlias.material).joinedload(Material.unit),
            joinedload(AIMaterialAlias.creator),
        )
        if not show_disabled:
            query = query.filter(AIMaterialAlias.disabled == False)  # noqa: E712
        if search:
            like = f'%{search}%'
            query = query.join(Material).filter(db.or_(
                AIMaterialAlias.alias.ilike(like),
                Material.code.ilike(like),
                Material.name.ilike(like),
                Material.spec.ilike(like),
            ))
        aliases = query.order_by(AIMaterialAlias.updated_at.desc().nullslast(), AIMaterialAlias.id.desc()).limit(300).all()
        materials = Material.query.options(joinedload(Material.unit)).order_by(Material.code.asc()).limit(1000).all()
        return render_template('ai_material_alias.html', aliases=aliases, materials=materials, search=search)

    @app.route('/ai/material_alias/add', methods=['POST'])
    @require_role('warehouse', 'purchase')
    @login_required
    def ai_material_alias_add():
        from pydantic import ValidationError
        from services.route_inputs import MaterialAliasInput
        try:
            form = MaterialAliasInput.model_validate(request.form.to_dict())
        except ValidationError:
            flash('物料别名格式无效。', 'danger')
            return redirect(url_for('ai_material_alias_list'))
        alias = form.alias.strip()
        material_id = _clean_int(form.material_id)
        if not alias:
            flash('请输入外部叫法。', 'danger')
            return redirect(url_for('ai_material_alias_list'))
        if not material_id:
            flash('请选择系统物料。', 'danger')
            return redirect(url_for('ai_material_alias_list', search=alias))
        row = _ai_learn_material_alias(alias, material_id, source='manual')
        if not row:
            flash('别名没有写入，可能与物料编码/名称相同或物料不存在。', 'warning')
            return redirect(url_for('ai_material_alias_list', search=alias))
        try:
            db.session.commit()
            log_operation('AI物料别名维护', f'{alias} -> {row.material.code if row.material else material_id}', 'ai_material_alias', row.id)
            flash('AI物料别名已保存。', 'success')
        except Exception as exc:
            db.session.rollback()
            app.logger.exception('AI material alias add failed: %s', exc)
            flash('保存失败，请稍后重试。', 'danger')
        return redirect(url_for('ai_material_alias_list', search=alias))

    @app.route('/ai/material_alias/<int:id>/delete', methods=['POST'])
    @require_role('warehouse', 'purchase')
    @login_required
    def ai_material_alias_delete(id):
        from pydantic import ValidationError
        from services.route_inputs import validate_command_body
        try:
            validate_command_body()
        except (ValidationError, ValueError):
            flash('此操作不接受额外参数。', 'danger')
            return redirect(url_for('ai_material_alias_list'))
        row = AIMaterialAlias.query.get_or_404(id)
        alias = row.alias
        try:
            db.session.delete(row)
            db.session.commit()
            log_operation('AI物料别名删除', alias, 'ai_material_alias', id)
            flash('AI物料别名已删除。', 'success')
        except Exception as exc:
            db.session.rollback()
            app.logger.exception('AI material alias delete failed: %s', exc)
            flash('删除失败，请稍后重试。', 'danger')
        return redirect(url_for('ai_material_alias_list', search=request.args.get('search', '')))
