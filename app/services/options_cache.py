"""供候选池查询和基础资料编辑共用的进程内缓存和失效操作。"""
from threading import Lock

_POOL_CACHE: dict = {}
_POOL_LOCK = Lock()


def invalidate_options_pool(entity=None):
    """显式失效候选池缓存（BUG-2026-11-12-001 配套）。

    签名探测已覆盖一切改变行数的写入；本函数只用于补位「探测感知不到」
    的场景——目前唯一已知是物料编辑改 code/name/spec/brand 文本（行数与
    id 不变）。entity 传 None 清空全部实体（主数据极少变更，重建成本由
    _py_keys 记忆化承担，毫秒级），传实体名只清该实体。
    """
    with _POOL_LOCK:
        if entity:
            _POOL_CACHE.pop(entity, None)
            if entity == 'material':
                _POOL_CACHE.pop('material_all', None)
        else:
            _POOL_CACHE.clear()
