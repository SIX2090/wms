"""AI tool registry package."""


class QueryUnavailable(RuntimeError):
    """查询执行失败。调用方不得把它转换为零库存或空业务结果。"""
