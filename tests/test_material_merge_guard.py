# -*- coding: utf-8 -*-
"""物料合并关键电气与型号参数冲突安全保护回归测试。"""
from __future__ import annotations

import pytest

from tests import test_material_merge as legacy

app_module, db, Material = legacy.app_module, legacy.db, legacy.Material


@pytest.fixture
def client():
    with app_module.app.app_context():
        assert db.engine.url.get_backend_name() == 'sqlite'
        assert db.engine.url.database in (None, '', ':memory:')
    return legacy._reset()


def _insert_raw(code: str, name: str, spec: str = '', brand: str = '施耐德') -> int:
    """绕过新增判重直接写入历史测试物料（模拟历史误填相同订货号的存量档案）。"""
    with app_module.app.app_context():
        row = db.session.execute(
            Material.__table__.insert().values(
                code=code, name=name, spec=spec, brand=brand, status='active', stock=0
            )
        )
        db.session.commit()
        return row.inserted_primary_key[0]


def test_extract_material_critical_params():
    from services.material_merge_guard import extract_material_critical_params

    p60 = extract_material_critical_params('PRO iC65H 2P D6A', 'A9F28206')
    assert p60['poles'] == '2P'
    assert p60['trip_curve'] == 'D'
    assert p60['rated_current'] == '6A'
    assert p60['model'] == 'IC65H'

    p78 = extract_material_critical_params('Pro iC65H 4P D63A', 'A9F28206')
    assert p78['poles'] == '4P'
    assert p78['trip_curve'] == 'D'
    assert p78['rated_current'] == '63A'

    p_compact = extract_material_critical_params('iC65H 小型断路器', 'PRO IC65H 2PC16A A91HC216')
    assert p_compact['poles'] == '2P'
    assert p_compact['trip_curve'] == 'C'
    assert p_compact['rated_current'] == '16A'

    p_rev = extract_material_critical_params('iC65H 2P 32A C', 'A9F28232')
    assert p_rev['poles'] == '2P'
    assert p_rev['rated_current'] == '32A'
    assert p_rev['trip_curve'] == 'C'

    p_mits = extract_material_critical_params('可编程控制器', 'FX5U-32MT/ES DC24V')
    assert p_mits['model'] == 'FX5U-32MT/ES'
    assert p_mits['voltage'] == 'DC24V'

    p_leak = extract_material_critical_params('微型漏电开关', 'Pro IC65H-Vigi-2PC50-30MA-ELE')
    assert p_leak['leakage_current'] == '30mA'


def test_detect_material_merge_critical_conflicts(client):
    from services.material_merge_guard import detect_material_merge_critical_conflicts

    t_id = _insert_raw('102060', 'PRO iC65H 2P D6A', 'A9F28206', '施耐德')
    s61_id = _insert_raw('102061', 'PRO iC65H 3P D10A', 'A9F28206', '施耐德')
    s78_id = _insert_raw('102078', 'Pro iC65H 4P D63A', 'A9F28206', '施耐德')

    with app_module.app.app_context():
        t = db.session.get(Material, t_id)
        s61 = db.session.get(Material, s61_id)
        s78 = db.session.get(Material, s78_id)

        c61 = detect_material_merge_critical_conflicts(t, s61)
        assert any('极数冲突' in x and '3P' in x and '2P' in x for x in c61), c61
        assert any('额定电流冲突' in x and '10A' in x and '6A' in x for x in c61), c61

        c78 = detect_material_merge_critical_conflicts(t, s78)
        assert any('极数冲突' in x and '4P' in x and '2P' in x for x in c78), c78
        assert any('额定电流冲突' in x and '63A' in x and '6A' in x for x in c78), c78


@pytest.mark.parametrize('t_args,s_args,expect_keyword', [
    (('102060', 'PRO iC65H 2P D6A', 'A9F28206', '施耐德'),
     ('102061', 'PRO iC65H 3P D10A', 'A9F28206', '施耐德'), '极数冲突'),
    (('102060', 'PRO iC65H 2P D6A', 'A9F28206', '施耐德'),
     ('102078', 'Pro iC65H 4P D63A', 'A9F28206', '施耐德'), '额定电流冲突'),
    (('102060', 'PRO iC65H 2P D6A', 'A9F28206', '施耐德'),
     ('102007', 'iC65H 2P C6A', 'A9F28206', '施耐德'), '脱扣曲线冲突'),
    (('101023', 'NF125-LXV 3P 50A', '', '三菱电机'),
     ('101016', 'NF125-LXV 3P 100A', '', '三菱电机'), '额定电流冲突'),
    (('101023', 'NF125-LXV 3P 50A', '', '三菱电机'),
     ('101034', 'NF125-LXV 2P 50A', '', '三菱电机'), '极数冲突'),
    (('101081', 'PLC FX5U-32MR/ES', 'FX5U-32MR/ES', '三菱电机'),
     ('101082', 'PLC FX5U-32MT/ES', 'FX5U-32MT/ES', '三菱电机'), '产品型号/系列冲突'),
    (('121001', '小型断路器', 'NXB-63 2P C16', '正泰'),
     ('120001', '小型断路器', 'NXB-63 2P C16', '德力西电气'), '标准品牌冲突'),
    (('112001', '中间继电器 MY2N-GS', 'MY2N-GS AC220V', '欧姆龙'),
     ('112002', '中间继电器 MY2N-GS', 'MY2N-GS DC24V', '欧姆龙'), '额定/线圈电压冲突'),
    (('102901', '漏电保护器', 'Pro IC65H 2P C32 30mA', '施耐德'),
     ('102902', '漏电保护器', 'Pro IC65H 2P C32 300mA', '施耐德'), '漏电动作电流冲突'),
])
def test_merge_preview_and_execute_hard_block_critical_conflicts(client, t_args, s_args, expect_keyword):
    t_id = _insert_raw(*t_args)
    s_id = _insert_raw(*s_args)

    # 1. 预览接口即使 manual_review=True 也必须直接拒绝
    r_prev = client.post(
        '/material/merge_preview',
        json={'source_code': s_args[0], 'target_code': t_args[0], 'manual_review': True},
        headers=legacy.AJAX_HEADERS,
    )
    assert r_prev.status_code == 400
    body = r_prev.get_json()
    assert body['status'] == 'error'
    assert expect_keyword in body['msg'], body['msg']

    # 2. 执行接口即使 identity_confirmed=True 也必须硬阻断
    r_exec = client.post(
        f'/material/{s_id}/merge',
        json={
            'target_code': t_args[0], 'confirm': True, 'identity_confirmed': True,
            'keep_alias': True, 'preview_token': 'ANY', 'admin_password': 'admin',
        },
        headers=legacy.AJAX_HEADERS,
    )
    assert r_exec.status_code == 400
    assert expect_keyword in r_exec.get_json()['msg']

    # 3. 直调服务函数也必须硬阻断
    with app_module.app.app_context():
        with pytest.raises(ValueError, match=expect_keyword):
            app_module.merge_material_duplicates(t_id, s_id, identity_confirmed=True)
        assert Material.query.count() == 2


@pytest.mark.parametrize('t_args,s_args', [
    (('102054', 'LC1D交接触器', 'LC1D95M7C', '施耐德'),
     ('102118', 'TeSys 交流三极接触器', 'LC1D95M7C', '施耐德')),
    (('102057', 'D3N辅助触点模块 1NO+1NC', 'LANN11N', '施耐德'),
     ('102082', 'D3N辅助触点模块', 'LANN11N', '施耐德')),
    (('102070', '按钮', 'XA2AA51', '施耐德'),
     ('102314', '按钮（黄)', 'XA2AA51', '施耐德')),
    (('101004', 'NF630-SEW 3P 630A (CH)', '', '三菱电机'),
     ('101073', 'NF630-SEW 3P 630A(CH)', '', '三菱电机')),
])
def test_true_duplicates_still_allowed_after_human_confirmation(client, t_args, s_args):
    t_id = _insert_raw(*t_args)
    s_id = _insert_raw(*s_args)

    r = legacy._post_merge_with_preview(
        client,
        f'/material/{s_id}/merge',
        json={'target_code': t_args[0], 'confirm': True, 'identity_confirmed': True},
        headers=legacy.AJAX_HEADERS,
    )
    assert r.status_code == 200, r.get_json()
    assert r.get_json()['status'] == 'success'
    with app_module.app.app_context():
        assert db.session.get(Material, s_id) is None
        assert db.session.get(Material, t_id) is not None
