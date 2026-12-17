"""AI 反馈评分与错误标签。"""

AI_FEEDBACK_RATING_LABELS = {
    'helpful': '有帮助',
    'not_helpful': '无帮助',
}


AI_FEEDBACK_ERROR_TYPE_LABELS = {
    'ocr_error': 'OCR识别错误',
    'material_match_error': '物料匹配错误',
    'quantity_error': '数量错误',
    'purchase_order_error': '采购订单匹配错误',
    'draft_error': '草稿生成错误',
    # AI-FEEDBACK-LOOP-001：助手页 👍👎 按钮的 error_type 取值（修复字段错配后真正入库）
    'recognition_error': '识别错误',
    'match_error': '匹配错误',
    'permission_error': '权限错误',
    'other': '其他',
}
