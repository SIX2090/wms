"""移动端分页。调用方先完成仓库过滤、全集汇总和稳定排序。"""


def mobile_page_bounds(page, page_size, default, maximum):
    return max(1, page or 1), min(max(1, page_size or default), maximum)


def mobile_page_count(total, page_size):
    return (total + page_size - 1) // page_size if total > 0 else 0


def mobile_query_page(query, page, page_size, default, maximum):
    page, page_size = mobile_page_bounds(page, page_size, default, maximum)
    total = query.count()
    items = query.offset((page - 1) * page_size).limit(page_size).all()
    return {
        'items': items,
        'total': total,
        'page': page,
        'page_size': page_size,
        'total_pages': mobile_page_count(total, page_size),
    }
