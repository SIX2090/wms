"""SQL IN 查询按去重后的键分批，为仓库、状态等固定参数留出空间。"""


def iter_id_batches(ids):
    """相同键只进一个批次，保证按键分组的合计无需跨批去重。"""
    values = list(dict.fromkeys(ids))
    for start in range(0, len(values), 500):
        yield values[start:start + 500]
