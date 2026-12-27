"""Synthetic transactions only. Earlier startup commits must survive repair failure."""
import pytest
import app as w


@pytest.mark.parametrize("failure", [None, "bootstrap", "second_update", "commit"])
def test_initialize_database(monkeypatch, failure):
    assert w.app.testing and w.app.config["SQLALCHEMY_DATABASE_URI"] == "sqlite:///:memory:"
    events = []
    steps = [
        "_register_sqlite_pragma_listener", "auto_migrate_database", "create_all",
        "ensure_bootstrap_admin_user", "ensure_admin_user_exists", "ensure_default_warehouses",
        "ensure_default_system_settings", "ensure_default_print_templates",
        "ensure_builtin_excel_doc_templates", "ensure_material_category_tree_defaults",
        "_wechat_share_default_config",
    ]

    with w.app.app_context():
        w.db.drop_all()
        w.db.create_all()
        session = w.db.session
        session.add_all([
            w.Unit(code="U-F", name="个"),
            w.MaterialCategory(code="C-F", name="默认分类"),
            w.Material(code="M-F", name="合成物料"),
        ])
        session.commit()
        commit, rollback = session.commit, session.rollback

        def record(name):
            events.append(name)
            if name == "ensure_default_warehouses":
                session.add(w.Warehouse(name="合成仓", code="WH-F"))
                commit()
            if name == "ensure_default_system_settings" and failure == "bootstrap":
                raise RuntimeError("bootstrap failed")

        for name in steps:
            target = w.db if name == "create_all" else w
            monkeypatch.setattr(target, name, lambda name=name: record(name))
        monkeypatch.setattr(w, "startup_db_upgrade_disabled", lambda: False)

        query_type = type(w.Material.query)
        update = query_type.update

        def tracked_update(query, values, **kwargs):
            events.append(next(iter(values)).key)
            if failure == "second_update" and events[-1] == "category_id":
                raise RuntimeError("second update failed")
            return update(query, values, **kwargs)

        def tracked_commit():
            events.append("commit")
            if failure == "commit":
                raise RuntimeError("commit failed")
            commit()

        def tracked_rollback():
            events.append("rollback")
            rollback()

        monkeypatch.setattr(query_type, "update", tracked_update)
        monkeypatch.setattr(session, "commit", tracked_commit)
        monkeypatch.setattr(session, "rollback", tracked_rollback)
        if failure == "bootstrap":
            with pytest.raises(RuntimeError, match="bootstrap failed"):
                w.initialize_database()
            assert events == steps[:7]
        else:
            w.initialize_database()
            end = ["rollback"] if failure == "second_update" else ["commit"]
            if failure == "commit":
                end.append("rollback")
            assert events == steps + ["unit_id", "category_id"] + end

        session.remove()
        assert w.Warehouse.query.filter_by(code="WH-F").count() == 1
        material = w.Material.query.filter_by(code="M-F").one()
        if failure:
            assert material.unit_id is None and material.category_id is None
        else:
            assert material.unit_id == w.Unit.query.one().id
            assert material.category_id == w.MaterialCategory.query.one().id
        session.remove()
