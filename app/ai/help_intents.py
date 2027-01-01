"""WMS-AI-THINK-001-ROUTING 系统帮助、资料维护与导航的问法识别。仅匹配文本。"""


def _ai_is_vision_status_question(message):
    compact = (message or '').replace(' ', '').lower()
    if not compact:
        return False
    vision_words = (
        '识图', '识字', 'ocr', '图片识别', '图像识别', '视觉识别', '视觉模型',
        '送货单识别', '送货单入库', '图片入库', '拍照入库', '扫描送货单',
    )
    status_words = (
        '状态', '配置', '能不能', '可以吗', '能力', '自检', '检查', '测试',
        '怎么配', '如何配', '要求', '规范', '清晰', '准确',
    )
    return any(word in compact for word in vision_words) and any(word in compact for word in status_words)


def _ai_is_system_api_question(message):
    compact = (message or '').strip().replace(' ', '').lower()
    if not compact:
        return False
    if any(word in compact for word in ('apikey', 'api_key', 'api密钥', 'api-key')):
        return False

    explicit_words = (
        '接口清单', '接口列表', 'api清单', 'api列表', '路由清单', '路由列表',
        '系统接口', '系统api', '当前接口', '当前api', '有哪些接口', '有什么接口',
        '哪些接口', '哪些api', '识别api', '识别接口',
    )
    if any(word in compact for word in explicit_words):
        return True

    api_words = ('api', '接口', '路由', 'endpoint', 'url_map')
    system_words = (
        '当前系统', '本系统', '仓库管理系统', '仓库系统', 'wms', 'c盘', 'c:\\wms',
        '本机', '已注册', '真实', '现有', '所有', '全部', '识别',
    )
    return any(word in compact for word in api_words) and any(word in compact for word in system_words)


def _ai_is_master_data_health_question(message):
    compact = (message or '').replace(' ', '').lower()
    if not compact:
        return False
    return any(word in compact for word in (
        '基础资料体检', '基础资料检查', '主数据体检', '主数据检查', '档案体检', '档案检查',
        '资料健康', '物料体检', '物料档案体检', '供应商资料检查', '客户资料检查',
        '基础资料ai', '基础资料AI', '主数据ai', '主数据AI',
    ))


def _ai_is_master_data_fix_list_question(message):
    compact = (message or '').replace(' ', '').lower()
    if not compact:
        return False
    return any(word in compact for word in (
        '基础资料修复清单', '主数据修复清单', '资料修复清单', '基础资料待办',
        '主数据待办', '物料修复清单', '缺失资料清单', '基础资料要修哪些',
        '哪些资料要补', '资料补全清单', '档案修复清单',
    ))


def _ai_is_system_health_question(message):
    compact = (message or '').replace(' ', '').lower()
    if not compact:
        return False
    return any(word in compact for word in (
        '系统管理体检', '系统体检', '系统检查', '系统管理检查', 'ai配置检查', 'AI配置检查',
        '配置体检', '登录安全检查', '备份检查', '启动检查', '系统健康', '管理体检',
    ))


def _ai_is_system_fix_list_question(message):
    compact = (message or '').replace(' ', '').lower()
    if not compact:
        return False
    return any(word in compact for word in (
        '系统管理修复清单', '系统修复清单', '系统待办', '系统管理待办',
        '配置修复清单', '登录安全修复', '备份修复清单', '系统要修哪些',
        '管理修复清单', '系统风险清单',
    ))


def _ai_is_master_data_import_question(message):
    compact = (message or '').replace(' ', '').lower()
    if not compact:
        return False
    return any(word in compact for word in (
        '基础资料导入', '主数据导入', '物料导入', '供应商导入', '客户导入',
        '单位导入', '仓库导入', '导入模板', 'excel导入', 'Excel导入',
        '批量导入资料', '导入前检查', '导入清洗', '资料导入助手',
    ))


def _ai_is_user_permission_question(message):
    compact = (message or '').replace(' ', '').lower()
    if not compact:
        return False
    return any(word in compact for word in (
        '权限助手', '账号助手', '用户权限', '角色权限', '权限体检', '账号体检',
        '用户管理ai', '用户管理AI', '谁有权限', '角色说明', '账号风险',
        '锁定账号', '登录失败', '权限检查',
    ))


def _ai_is_operation_audit_question(message):
    compact = (message or '').replace(' ', '').lower()
    if not compact:
        return False
    return any(word in compact for word in (
        '操作日志审计', '日志审计', '操作日志分析', '日志分析', '操作风险',
        '删除操作', '谁删除', '最近谁操作', '最近操作', '操作记录',
        '管理员审计', '审计助手', '系统审计',
    ))


def _ai_is_product_suggestion_question(message):
    compact = (message or '').replace(' ', '').lower()
    if not compact:
        return False
    return any(word in compact for word in (
        '软件建议', '功能建议', '改进建议', '产品建议', '系统建议', '优化建议',
        '仓库管理软件建议', '这个软件建议', '这个系统建议', '还需要什么功能',
        '下一步开发什么', '功能规划', '产品规划', '开发建议', 'AI建议功能',
        'ai建议功能', '软件改进',
    ))


def _ai_is_ai_benchmark_roadmap_question(message):
    compact = (message or '').replace(' ', '').lower()
    if not compact:
        return False
    return any(word in compact for word in (
        'ai路线图', 'AI路线图', 'ai能力路线图', 'AI能力路线图', 'ai对标',
        'AI对标', 'copilot', 'joule', 'oracleagent', 'oracle ai agent',
        '金蝶用友', 'erp ai对标', 'ERP AI对标', 'ai标杆', 'AI标杆',
    ))


def _ai_is_task_list_question(message):
    compact = (message or '').replace(' ', '').lower()
    if not compact:
        return False
    return any(word in compact for word in (
        'ai任务清单', '任务清单', '执行清单', '待办清单', '建议转任务',
        'ai任务中心', '任务中心', '下一步任务', '把建议变任务',
        '改进任务', '处理清单', '闭环清单',
    ))


def _ai_is_page_navigation_question(message):
    compact = (message or '').replace(' ', '').lower()
    if not compact:
        return False
    nav_words = (
        '打开', '进入', '跳转', '去', '访问', '查看', '页面', '在哪',
        '在哪里', '入口', '菜单', '功能', '帮我打开', '带我去',
    )
    page_words = (
        '采购', '入库', '出库', '领料', '销售', '盘点', '调拨', '调整',
        '物料', '供应商', '客户', '仓库', '单位', '分类', '部门', '员工',
        '报表', '台账', '审计', '日志', '用户', '权限', '设置', '备份',
        '审批', '微信', '扫码', '别名', '任务清单', '异常工作台', '委外', '外协', 'bom',
    )
    return any(word in compact for word in nav_words) and any(word in compact for word in page_words)
