"""AI-C01-FIX-EXPLICIT-MATERIAL-20261227-001 明确编码必须先匹配，名称不能把错误编码改成另一种物料。"""
import pytest
import app as w
from services.warehouse_stock_service import apply_stock_delta
from tests.test_ai_text_query_regressions import ask, query_case


def _add(query_case, code, name, stock, brand=""):
    mat = w.Material(code=code, name=name, unit_id=query_case[4].unit_id, stock=0, brand=brand)
    w.db.session.add(mat)
    w.db.session.flush()
    with w.app.test_request_context("/"):
        ok, err = apply_stock_delta(mat, stock, transaction_type="in", reference_type="qa_query",
                                    warehouse=query_case[2])
        assert ok, err
    w.db.session.commit()
    return mat


@pytest.fixture
def bearing(query_case):
    assert w.db.engine.url.database == ":memory:"
    first = _add(query_case, "BEAR41", "滚针轴承", 23, "NX")
    second = _add(query_case, "STAT", "合成电机", 17)
    return first, second


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("key", ["物料编码ZZNOTFOUND", "编码：zznotfound", "物料编号 ZZNOTFOUND", "料号=ZZ999", "物料编码 STAT"])
def test_code_cannot_disappear_behind_another_name(query_case, bearing, key, stream):
    before = w.StockTransaction.query.count()
    reply = ask(query_case, f"原料仓A的{key}，品名滚针轴承，库存有多少", stream)
    assert "核对" in reply["reply"] and "编码" in reply["reply"], reply
    assert not reply["cards"] and "23套" not in reply["reply"] and "17套" not in reply["reply"]
    assert w.StockTransaction.query.count() == before


@pytest.mark.parametrize("stream", [False, True])
def test_explicit_material_code_survives_a_name_matching_the_question_itself(query_case, bearing, stream):
    _add(query_case, "INTERFERENCE", "库存还有", 43)
    before = w.StockTransaction.query.count()
    for code, amount in [("ZZNOTFOUND", None), ("STAT", 17), ("BEAR41", 23)]:
        result = ask(query_case, f"原料仓A物料编码{code}库存还有多少？", stream)
        assert "43套" not in result["reply"] and "INTERFERENCE" not in str(result), result
        if amount is None:
            assert "核对" in result["reply"] and not result["cards"]
        else:
            assert code in result["reply"] and f"库存 {amount}套" in result["reply"], result
    assert w.StockTransaction.query.count() == before


def test_literal_code_lookup_preserves_valid_brand_and_scope(query_case, bearing):
    for text in ("物料编码bear41，品名滚针轴承", "NX滚针轴承", "编码是BEAR41，品牌NX"):
        result = ask(query_case, f"原料仓A的{text}库存有多少")
        assert "BEAR41" in result["reply"] and "23套" in result["reply"], result
    other = ask(query_case, "成品仓B的物料编码STAT库存还有多少？")
    assert "STAT" in other["reply"] and "库存 0套" in other["reply"], other


@pytest.mark.parametrize("message", [
    "原料仓A物料编码ZZNOTFOUND今天入库了多少",
    "原料仓A物料编码ZZNOTFOUND，编码A001，库存有多少",
    "原料仓A物料编码ZZNOTFOUND，品名轴承，库存多少",
])
def test_unresolved_code_never_broadens_a_query_to_other_stock(query_case, bearing, message):
    answer = ask(query_case, message)
    assert not answer["cards"] and "编码" in answer["reply"], answer
    assert "8套" not in answer["reply"] and "A001" not in answer["reply"]
