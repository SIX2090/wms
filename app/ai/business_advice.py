"""业务建议转模型前的只读问题判定。"""
# AI_TASK: AI-C01



def _bind_business_advice(*,
        _ai_llm_configured):
    def _ai_should_try_business_chat(message):
        compact = (message or '').strip().replace(' ', '').lower()
        if not compact or not _ai_llm_configured():
            return False

        action_words = (
            '生成', '创建', '新增', '开一张', '做一张', '提交', '审核', '删除', '作废', '完成',
            '查库存', '查询库存', '查物料', '查单号', '查单据', '找单据', '待办', '待处理',
            '今天', '今日', '报表', '清单', '排行', '金额', '价值', '导出',
        )
        if any(word in compact for word in action_words):
            return False

        advice_words = (
            '怎么办', '怎么处理', '如何处理', '怎么解决', '如何解决', '怎么查', '如何查',
            '为什么', '原因', '分析', '建议', '流程', '规范', '应该', '能不能', '可不可以',
            '风险', '注意事项', '最佳', '优化',
        )
        business_words = (
            '库存', '物料', '入库', '出库', '领料', '采购', '盘点', '调拨', '调整',
            '仓库', '库位', '供应商', '客户', '扫码', '条码', '单据', '审核',
        )
        return any(word in compact for word in advice_words) and any(word in compact for word in business_words)

    return _ai_should_try_business_chat
