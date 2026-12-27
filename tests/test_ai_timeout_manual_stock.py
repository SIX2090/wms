"""AI-C01-FIX-MANUAL-ENTRY-20261227-001 模型超时只给人工入口，不猜测库存数量。"""
from unittest.mock import MagicMock
from urllib.parse import parse_qs, urlsplit

import pytest
import app as w
from tests.test_ai_text_query_regressions import ask, query_case


@pytest.mark.parametrize("stream", [False, True])
def test_stock_timeout_offers_manual_warehouse_link_without_answer(query_case, monkeypatch, stream):
    monkeypatch.setattr(w, "_ai_llm_configured", lambda: True)
    intent = MagicMock(side_effect=TimeoutError("PRIVATE"))
    monkeypatch.setattr(w, "_ai_call_llm_intent", intent)
    count = w.StockTransaction.query.count()
    answer = ask(query_case, "查原料仓A的A001库存", stream)
    assert intent.call_count == 1
    assert "超时" in answer["reply"] and "PRIVATE" not in str(answer)
    assert not answer["cards"] and "8套" not in str(answer) and "108套" not in str(answer)
    assert len(answer["actions"]) == 1, answer
    target = urlsplit(answer["actions"][0]["url"])
    assert not target.netloc and target.path == "/stock_query"
    assert parse_qs(target.query) == {"warehouse_id": [str(query_case[2].id)], "search": ["A001"]}
    assert query_case[0].get(target.geturl()).status_code == 200
    assert w.StockTransaction.query.count() == count


@pytest.mark.parametrize("case", ["无权", "未知仓", "未知码", "多料", "缺仓", "非库存"])
def test_stock_timeout_never_invents_query_parameters(query_case, monkeypatch, case):
    monkeypatch.setattr(w, "_ai_llm_configured", lambda: True)
    monkeypatch.setattr(w, "_ai_call_llm_intent", MagicMock(side_effect=TimeoutError("PRIVATE")))
    texts = {"无权": "查原料仓A的A001库存", "未知仓": "查北极仓的A001库存",
             "未知码": "原料仓A的物料编码UNKNOWN价格和库存", "多料": "原料仓A的A001和A004库存",
             "缺仓": "A001库存", "非库存": "怎样安排仓管交接班？"}
    if case == "无权":
        query_case[1].role = "viewer"
        w.db.session.commit()
        bounced = query_case[0].post("/api/ai/warehouse_assistant", json={"message": texts[case]})
        assert bounced.status_code == 403 and "只读" in bounced.get_json()["msg"]
        assert "8套" not in bounced.get_data(as_text=True) and not bounced.get_json().get("actions")
        return
    answer = ask(query_case, texts[case])
    assert "PRIVATE" not in str(answer) and not answer.get("cards") and not answer.get("actions"), answer
    assert "8套" not in str(answer)
    if case == "缺仓":
        assert "选择仓库" in answer["reply"] and "库存查询" in answer["reply"]
