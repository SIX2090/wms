"""AI-C12-FIX-CUTOFF-20261228-001 即时补货统计要包含刚提交且与查询时钟同刻的出库。"""
from datetime import datetime, timedelta

import pytest
from flask_login import login_user

from ai.analysis import consumption
from services.warehouse_stock_service import apply_stock_delta
from tests.test_ai_text_query_regressions import query_case, wms


def _freeze_consumption_clock(monkeypatch, at):
    class QueryClock(datetime):
        @classmethod
        def now(cls, tz=None):
            assert tz is None
            return at

    from ai.analysis import replenishment
    for module in (consumption, replenishment):
        monkeypatch.setattr(module, 'datetime', QueryClock)


@pytest.mark.parametrize('elapsed,latest,previous', [
    (timedelta(microseconds=-1), 0, 0),
    (timedelta(), 2, 0),
    (timedelta(microseconds=1), 2, 0),
    (timedelta(days=7), 2, 0),
    (timedelta(days=7, microseconds=1), 0, 2),
    (timedelta(days=14), 0, 2),
    (timedelta(days=14, microseconds=1), 0, 0),
])
def test_consumption_is_visible_at_commit_time_without_double_counting(query_case, monkeypatch,
                                                                       elapsed, latest, previous):
    _, actor, first, second, mat = query_case[:5]
    with wms.app.test_request_context('/'):
        assert wms.db.engine.url.database == ':memory:'
        assert login_user(actor)
        assert apply_stock_delta(mat, -2, transaction_type='out', reference_type='out_order', warehouse=first)[0]
        wms.db.session.commit()
        flow = wms.StockTransaction.query.filter_by(material_id=mat.id, transaction_type='out').one()
        assert flow.quantity == -2 and flow.warehouse_id == first.id
        assert mat.stock == 106
        at = flow.created_at + elapsed

        _freeze_consumption_clock(monkeypatch, at)
        recent = wms._ai_replenishment_out_qty_by_material(7, first)
        earlier = wms._ai_net_consumption_by_material(7, 7, first)
        assert recent.get(mat.id, 0) == latest, (flow.created_at, at, recent)
        assert earlier.get(mat.id, 0) == previous
        assert wms._ai_net_consumption_by_material(7, 0, second).get(mat.id, 0) == 0
        assert wms._ai_net_consumption_by_material(14).get(mat.id, 0) == latest + previous
        assert wms.db.session.get(wms.Material, mat.id).stock == 106
        assert wms.StockTransaction.query.filter_by(material_id=mat.id, transaction_type='out').count() == 1


@pytest.mark.parametrize('legacy', [False, True])
def test_cutoff_totals_include_other_warehouses_and_subtract_reversals(query_case, monkeypatch, legacy):
    _, actor, first, second, mat = query_case[:5]
    with wms.app.test_request_context('/'):
        assert wms.db.engine.url.database == ':memory:'
        assert login_user(actor)
        for wh, qty, key in [(first, -2, 711), (first, -1, 712), (first, 1, 712), (second, -5, 713)]:
            ok, reason = apply_stock_delta(
                mat, qty, transaction_type='out' if qty < 0 else 'revert_out', warehouse=wh,
                reference_type='out_order', reference_id=key)
            assert ok, reason
        wms.db.session.commit()
        query = wms.StockTransaction.query.filter_by(material_id=mat.id, reference_type='out_order')
        flows = query.order_by(wms.StockTransaction.id).all()
        assert [f.quantity for f in flows] == [-2, -1, 1, -5]
        if legacy:
            # 仅合成旧式仓库字段，不改数量。
            flows[-1].warehouse_id = None
            flows[-1].location = second.code
            wms.db.session.commit()
        _freeze_consumption_clock(monkeypatch, flows[-1].created_at)
        actual = []
        for wh in [first, second, None]:
            data = wms._ai_smart_replenishment_report(warehouse=wh, days=14, limit=None)
            assert data['summary']['total'] == len(data['rows'])
            row, = [r for r in data['rows'] if r['code'] == mat.code]
            actual.append(row['outbound_qty'])
        assert actual == [2, 5, 7] and actual[0] + actual[1] == actual[2]
        assert wms.db.session.get(wms.Material, mat.id).stock == 101
        assert sum(f.quantity for f in wms.StockTransaction.query.filter_by(material_id=mat.id)) == 101
        assert query.count() == 4


@pytest.mark.parametrize('screen', ['text', 'warehouse', 'all'])
def test_one_report_does_not_count_a_seven_day_old_issue_in_both_periods(query_case, monkeypatch, screen):
    from ai.analysis import inventory_answers, replenishment

    _, actor, first, _, mat = query_case[:5]
    with wms.app.test_request_context('/'):
        assert wms.db.engine.url.database == ':memory:'
        assert login_user(actor)
        assert apply_stock_delta(mat, -2, transaction_type='out', reference_type='out_order', warehouse=first)[0]
        wms.db.session.commit()
        flow = wms.StockTransaction.query.filter_by(material_id=mat.id, transaction_type='out').one()
        ready = flow.created_at + timedelta(days=7)
        reads = []

        class ReportClock(datetime):
            @classmethod
            def now(cls, tz=None):
                assert tz is None
                # 总量和当前七天的查询开始后，系统时钟向前走了一步。
                value = ready if len(reads) < 2 else ready + timedelta(microseconds=1)
                reads.append(value)
                return value

        for module in (consumption, inventory_answers, replenishment):
            monkeypatch.setattr(module, 'datetime', ReportClock)
        if screen == 'text':
            answer = wms._ai_analysis_consumption_trend(mat.code, days=14, warehouse=first.name)
            assert '近14天净消耗 2套' in answer, answer
            assert '近7天净消耗 2套，前7天 0套。' in answer, (answer, reads)
        else:
            order = wms._ai_smart_replenishment_report(days=14, warehouse=first if screen == 'warehouse' else None)
            row, = [r for r in order['rows'] if r['code'] == mat.code]
            assert row['outbound_qty'] == 2
            assert row['trend'] == 'increasing', (row['trend'], reads)
        assert wms.StockTransaction.query.filter_by(material_id=mat.id, transaction_type='out').count() == 1
        assert wms.db.session.get(wms.Material, mat.id).stock == 106


@pytest.mark.parametrize('all_warehouses', [False, True])
def test_inventory_health_uses_the_same_cutoff_for_both_ninety_day_totals(query_case, monkeypatch,
                                                                          all_warehouses):
    from ai.analysis import inventory_health

    _, actor, first, _, mat = query_case[:5]
    with wms.app.test_request_context('/'):
        assert wms.db.engine.url.database == ':memory:'
        assert login_user(actor)
        assert apply_stock_delta(mat, -2, transaction_type='out', reference_type='out_order', warehouse=first)[0]
        wms.db.session.commit()
        flow = wms.StockTransaction.query.filter_by(material_id=mat.id, transaction_type='out').one()
        ready = flow.created_at + timedelta(days=90)
        reads = []

        class HealthClock(datetime):
            @classmethod
            def now(cls, tz=None):
                assert tz is None
                value = ready if not reads else ready + timedelta(microseconds=1)
                reads.append(value)
                return value

        for module in (consumption, inventory_health):
            monkeypatch.setattr(module, 'datetime', HealthClock)
        report = wms._ai_inventory_health_report(days=90, warehouse=None if all_warehouses else first)
        row, = [r for r in report['rows'] if r['code'] == mat.code]
        assert row['outbound_qty'] == row['outbound_90'] == 2, (row['outbound_qty'], row['outbound_90'])
        assert report['summary']['generated_at'] == ready
        assert sum(r.quantity for r in wms.StockTransaction.query.filter_by(material_id=mat.id)) == 106
        assert wms.db.session.get(wms.Material, mat.id).stock == 106
