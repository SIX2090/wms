"""Track business assets relative to the Flask entry directory."""
import os

# 静态资源缓存破坏：业务 JS/CSS 的 mtime 拼成版本号，
# 文件一旦修改，base.html 引用的 ?v= 即变化，浏览器立即获取新版本
# （Flask 静态文件默认缓存 12 小时，固定版本号会导致修复无法及时到达用户）
#
# AI-WMS-FILTER-004：原清单只有 app.js / api.js / custom.css，
# quick-select.js 的修复改完、服务器文件也更新了，?v= 版本号却纹丝不动，
# 浏览器一直拿缓存里的旧 JS，用户侧表现就是「改了但完全没生效」。
# 遍历业务 JS/CSS（包括按页拆分的子目录，排除第三方压缩库）。
_STATIC_VERSION_EXCLUDE = ('xlsx.full.min.js',)


def _compute_static_version():
    static_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static')
    watch = ['js/app.js', 'js/api.js', 'js/quick-select.js', 'css/custom.css']
    for folder, suffix in (('js', '.js'), ('css', '.css')):
        for directory, subdirs, names in os.walk(os.path.join(static_dir, folder)):
            subdirs.sort()
            for name in sorted(names):
                if not name.endswith(suffix) or name in _STATIC_VERSION_EXCLUDE:
                    continue
                rel = os.path.relpath(os.path.join(directory, name), static_dir).replace(os.sep, '/')
                if rel not in watch:
                    watch.append(rel)
    mtimes = []
    max_mtime = 0
    for rel in watch:
        try:
            mt = int(os.path.getmtime(os.path.join(static_dir, rel)))
            mtimes.append(f'{rel}:{mt}')
            if mt > max_mtime:
                max_mtime = mt
        except OSError:
            continue
    if not mtimes:
        return '1.0.0'
    import hashlib as _hashlib
    digest = _hashlib.sha256('|'.join(mtimes).encode('utf-8')).hexdigest()[:12]
    return f'{max_mtime}-{digest}'


def _asset_version(app, cache, filename):
    """按单个静态文件 mtime+size 生成 10 位独立短哈希（避免改单文件导致全站缓存失效）。"""
    rel = (filename or '').lstrip('/').replace('\\', '/')
    if not rel:
        return app.config.get('STATIC_VERSION', '1.0.0')
    static_root = app.static_folder or os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static')
    target = os.path.join(static_root, rel)
    try:
        st = os.stat(target)
        sig = (int(st.st_mtime), int(st.st_size))
    except OSError:
        return app.config.get('STATIC_VERSION', '1.0.0')
    cached = cache.get(rel)
    if cached and cached[0] == sig:
        return cached[1]
    import hashlib as _hashlib
    digest = _hashlib.sha256(f'{rel}:{sig[0]}:{sig[1]}'.encode('utf-8')).hexdigest()[:10]
    cache[rel] = (sig, digest)
    return digest
