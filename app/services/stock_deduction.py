"""旧扣减接口的返回值适配，沿用注入的原子扣减与调用方事务。"""


def _bind_deduction(deduct_stock_atomic):
    def deduct_stock(material, quantity, transaction_type=None, reference_type=None, reference_id=None, remark=None, warehouse=None):
        """扣减库存，返回(是否成功, 错误信息)"""
        if not material:
            return False, '物料不存在'
        ok, error_msg, _ = deduct_stock_atomic(
            material.id,
            quantity,
            transaction_type=transaction_type,
            reference_type=reference_type,
            reference_id=reference_id,
            remark=remark,
            warehouse=warehouse,
        )
        return ok, error_msg

    return deduct_stock
