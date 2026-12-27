#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
lint_wms_rules.py
=================

WMS 防 BUG 多规则静态检查器
统一扫描 14 条最常见的"招 BUG 写法"，每条规则可独立开关。

14 条规则一览
------------
* **A1** 模板 ``<form method="post">`` 必须有 csrf_token
* **A2** Python POST 路由必须有 ``@csrf.exempt`` / ``@login_required`` / ``@csrf_protect``
* **A3** 业务 JS 不能有 ``console.log``
* **A4** 业务 JS 不能有 ``debugger;`` / ``alert(``
* **A5** 业务 JS 不能有裸 ``eval(`` / ``new Function(``（严格禁止，无白名单）
* **A6** 业务 Python 不能有 ``print(``
* **A7** SQL 字符串拼接（f-string / %s / text 拼接）禁止
* **A8** 新增 POST/PUT/DELETE 路由必须用 pydantic 输入模型（防数据校验 BUG）
* **A9** 新增业务函数必须在 ``tests/`` 至少有 1 个失败测试（防未测试代码上线）
* **A10** ``app/app.py`` 禁止新增 ``@app.route`` 路由（防 app.py 重新膨胀，强制走 ``app/routes/`` 模块）
* **A11** 禁止裸用 ``material.stock``（总账）做库存校验，必须用仓库级 ``get_warehouse_stock_quantities()``（R2 机械化，CI ``--full-a11`` 全量）
* **A12** 测试文件模块顶层禁止裸 app context ``.push()``/``.pop()``（R7 机械化）
* **A13** 台账 ``WMS_BUG_BASELINE.md`` 新增 BUG 条目必须含「生效确认」字段（R3 机械化）
* **A14** ``scripts/`` 下新增 app 引用脚本必须显式放行生产硬门禁（R6 机械化）

A8/A9/A10/A13/A14 是"新增代码生效"规则：仅对 git staged 的新增行强制，不会对存量代码一次性报几百条违规。

设计要点
--------
* **零依赖**：仅使用 Python 3 标准库（re / pathlib / argparse / sys）。
* **类继承**：每条规则一个 ``Rule`` 子类，统一接口 ``scan()`` / ``format()``。
* **配置驱动**：每条规则的开关、扫描路径、白名单都放在 ``RULES`` 常量字典里，
  增加新规则只需写子类 + 加字典项。
* **可分级运行**：支持 ``--rule a1,a3`` 单跑 / 多跑，``--staged`` 只扫 git staged 文件。
* **CI 友好**：退出码 0/1/2，输出统一格式。

退出码
------
* ``0``：所有启用的规则均通过
* ``1``：发现至少一处违规
* ``2``：参数错误 / 文件无法读取

用法
----
::

    python3 scripts/lint_wms_rules.py                  # 跑所有规则
    python3 scripts/lint_wms_rules.py --rule a1        # 只跑 A1
    python3 scripts/lint_wms_rules.py --rule a1,a2     # 跑 A1 和 A2
    python3 scripts/lint_wms_rules.py --list           # 列出所有规则
    python3 scripts/lint_wms_rules.py --staged         # 只扫描 git staged 的文件
    python3 scripts/lint_wms_rules.py --verbose        # 详细输出（每条规则的扫描文件数）
    python3 scripts/lint_wms_rules.py --help           # 帮助

扩展一条新规则
--------------
1. 写一个 ``class RuleXxx(Rule)`` 子类，实现 ``name`` / ``description`` / ``scan()``。
2. 在 ``RULES`` 字典里注册：``RULES["ax"] = RuleXxx()``。
3. 更新 ``DEVELOPMENT_RULES.md`` 文档"防 BUG 规则清单"。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from abc import ABC, abstractmethod
from datetime import date
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Set, Tuple


# BUG-2026-10-17-010：中文 Windows 控制台（cp936/GBK）无法编码 ✓/✗/✘/⚠ 等符号，
# print 直接抛 UnicodeEncodeError。pre-commit 只看退出码，脚本崩溃＝"发现违规"，
# 于是**所有提交被拒**。修法同 BUG-2026-10-17-006（check_ci_green）：
#   _configure_stdio() 兜底 errors=replace；_glyph() 在编码不支持时降级 ASCII。
def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if not callable(reconfigure):
            continue
        try:
            reconfigure(errors="replace")
        except (ValueError, OSError):
            pass


def _glyph(unicode_text: str, ascii_text: str) -> str:
    encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
    try:
        unicode_text.encode(encoding)
    except (UnicodeEncodeError, LookupError):
        return ascii_text
    return unicode_text

# ---------------------------------------------------------------------------
# 仓库根与路径常量
# ---------------------------------------------------------------------------

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
APP_DIR = REPO_ROOT / "app"
TEMPLATES_DIR = APP_DIR / "templates"
JS_DIR = APP_DIR / "static" / "js"
TESTS_DIR = REPO_ROOT / "tests"


# ---------------------------------------------------------------------------
# 工具：行号 / 片段 / 注释剔除
# ---------------------------------------------------------------------------

def line_number_at(text: str, pos: int) -> int:
    """``pos`` 之前（含 ``pos`` 之前）的换行数 + 1，行号从 1 开始。"""
    return text.count("\n", 0, pos) + 1


def line_snippet(text: str, pos: int, max_len: int = 120) -> str:
    """取 ``pos`` 所在行的原文片段（strip + 截断）。"""
    line_start = text.rfind("\n", 0, pos) + 1
    line_end = text.find("\n", pos)
    if line_end == -1:
        line_end = len(text)
    snippet = text[line_start:line_end].strip()
    if len(snippet) > max_len:
        snippet = snippet[: max_len - 3] + "..."
    return snippet


# 通用注释剔除（行 + 块），保持字符串长度不变（用空格填充），方便行号映射。
_PY_COMMENT_BLOCK = re.compile(r"\"\"\".*?\"\"\"|'''.*?'''", re.DOTALL)
_PY_COMMENT_LINE = re.compile(r"#[^\n\r]*")

_JS_COMMENT_BLOCK = re.compile(r"/\*.*?\*/", re.DOTALL)
_JS_COMMENT_LINE = re.compile(r"//[^\n\r]*")

_HTML_COMMENT_BLOCK = re.compile(r"<!--.*?-->", re.DOTALL)


def _space_filler(m):
    """把匹配内容替换为等长空格，但保留换行符（保证行号映射不漂移）。

    直接用 ``" " * len(m.group(0))`` 会把多行 docstring / 块注释里的换行也
    一并吞掉，导致 ``stripped`` 的行号相对原始文件偏移，进而让 A8/A9 等
    依赖行号定位的规则失效（新增路由豁免注释检测不到）。
    """
    return re.sub(r"[^\n]", " ", m.group(0))


def strip_py_comments(text: str) -> str:
    """去掉 Python 注释（行 + 块），保持字符串长度与换行结构不变。"""
    text = _PY_COMMENT_BLOCK.sub(_space_filler, text)
    text = _PY_COMMENT_LINE.sub(_space_filler, text)
    return text


def strip_js_comments(text: str) -> str:
    """去掉 JS 注释，但保持字符串长度。"""
    text = _JS_COMMENT_BLOCK.sub(lambda m: " " * len(m.group(0)), text)
    text = _JS_COMMENT_LINE.sub(lambda m: " " * len(m.group(0)), text)
    return text


def strip_html_comments(text: str) -> str:
    """去掉 HTML 注释，但保持字符串长度。"""
    return _HTML_COMMENT_BLOCK.sub(lambda m: " " * len(m.group(0)), text)


# ---------------------------------------------------------------------------
# 工具：git diff staged 新增行
# ---------------------------------------------------------------------------

# 解析 hunk header: "@@ -<old_start>,<old_count> +<new_start>,<new_count> @@"
_HUNK_HEADER = re.compile(
    r"^@@\s+-(?P<old_start>\d+)(?:,(?P<old_count>\d+))?\s+\+(?P<new_start>\d+)(?:,(?P<new_count>\d+))?\s+@@"
)


def _parse_added_lines_for_file(diff_text: str) -> Set[int]:
    """从「单个文件的 ``git diff --cached --unified=0`` 输出」解析新增行号。

    抽成独立函数是为了让 :func:`_load_staged_index` 能复用同一套 hunk 解析逻辑
    ——批量与逐文件两条路径必须给出完全一致的行号集合，否则「同一个文件在
    --staged 与 --full 两条路径下判定结果不同」这类不一致会极难排查。
    """
    added: Set[int] = set()
    new_line = 0
    for line in diff_text.split("\n"):
        m = _HUNK_HEADER.match(line)
        if m:
            new_line = int(m.group("new_start"))
            continue
        if not new_line:
            continue
        if line.startswith("+"):
            added.add(new_line)
            new_line += 1
        elif line.startswith("-"):
            # 删除行不增加 new_line
            continue
        elif line.startswith(" "):
            # 上下文行；“\\ No newline at end of file”不占文件行号。
            new_line += 1
    return added


# 全仓 staged 批量缓存：(index 指纹, 新增文件集合, {rel: 新增行号})
# 定义在 _load_staged_index 的 docstring 之后使用，故先于它声明。
_STAGED_INDEX_CACHE: Optional[Tuple[Tuple[str, int, int], Set[str], Dict[str, Set[int]]]] = None
_STAGED_RENAMES: Dict[str, str] = {}


def _parse_staged_raw_patch(data: bytes) -> Tuple[List[Tuple[str, str, str]], Dict[str, Set[int]]]:
    """Pair NUL-delimited Git raw records with patch sections in the same diff.

    A textual ``diff --git`` header is ambiguous for legal paths containing
    `` b/``.  Never infer identity from it: use the raw destination path, and
    require one patch section per raw record before using any added line.
    """
    if not data:
        return [], {}
    records: List[Tuple[str, str, str]] = []
    offset = 0

    def field() -> bytes:
        nonlocal offset
        end = data.find(b"\0", offset)
        if end < 0:
            raise ValueError("暂存原始差异缺少 NUL 分隔符")
        value = data[offset:end]
        offset = end + 1
        return value

    while True:
        header = field()
        if not header:
            break
        parts = header.split(b" ")
        if (len(parts) != 5 or not re.fullmatch(rb":[0-7]{6}", parts[0])
                or not re.fullmatch(rb"[0-7]{6}", parts[1])
                or not re.fullmatch(rb"[0-9a-f]+", parts[2])
                or not re.fullmatch(rb"[0-9a-f]+", parts[3])
                or not re.fullmatch(rb"[A-Z][0-9]*", parts[4])):
            raise ValueError("暂存原始差异头无效")
        status = parts[4].decode("ascii")
        source = field().decode("utf-8", errors="strict")
        if not source:
            raise ValueError("暂存原始差异路径为空")
        target = field().decode("utf-8", errors="strict") if status[0] in ("R", "C") else source
        if not target:
            raise ValueError("暂存重命名目标为空")
        records.append((status, source, target))

    if not records:
        raise ValueError("非空暂存差异没有原始记录")
    sections: List[List[str]] = []
    for line in data[offset:].split(b"\n"):
        if line.startswith(b"diff --git "):
            sections.append([])
        elif sections:
            sections[-1].append(line.decode("utf-8", errors="replace"))
        elif line:
            raise ValueError("暂存补丁缺少文件头")
    if len(sections) != len(records):
        raise ValueError("暂存路径数与补丁文件数不一致")
    per_file: Dict[str, Set[int]] = {}
    for (_, _, target), lines in zip(records, sections):
        if target in per_file:
            raise ValueError("暂存差异目标重复")
        per_file[target] = _parse_added_lines_for_file("\n".join(lines))
    return records, per_file


def _load_staged_index(repo_root: Path) -> Tuple[Set[str], Dict[str, Set[int]]]:
    """一次性读取全仓 staged 数据，返回 (新增文件集合, {rel_path: 新增行号})。

    ## 为什么要批量

    旧实现 :func:`get_staged_added_lines` 对**每个文件** fork 两次 git
    （一次 ``--diff-filter=A`` 判是否新增、一次 ``--unified=0`` 取 hunk）。
    A8/A9/A10/A11/A13/A14 六条规则逐文件调用它，全仓 300+ 文件 → 600+ 次
    子进程，实测 ``lint --rule a11`` 单条规则就要 46s。

    这带来两个实际问题：

    1. **超时**：``tests/verify_inventory_truth_contract.py`` 的 T10 会 fork
       一次 ``lint --rule a11``，总耗时 52s，逼近 run_verify_parallel.py 的
       单文件 60s 超时线；CI 上 4 进程并行抢 IO 时必然超时（实测 rc=124）。
    2. **pre-commit 体验**：钩子每次提交都要等这条路径。

    改为**一次** ``git diff --cached --raw -z --patch --unified=0``
    （不带 pathspec）获取 NUL 分隔的真实路径与同一差异的补丁，按顺序配对。
    不从存在歧义的 ``diff --git`` 文本头推断路径，子进程数从 2N 降到 1。

    ## 缓存与正确性

    缓存键是 ``(repo_root, git index 的 mtime+size)``。同一次 lint 运行内
    index 不会变，所以同文件被多次询问时复用缓存；运行之间若 index 变了
    （新提交 / 新的 staged），键随之变化自动失效——不会出现「改了暂存区
    但读到旧结果」。显式传入 ``fresh=True`` 可跳过缓存。
    """
    global _STAGED_INDEX_CACHE

    try:
        st = os.stat(os.path.join(str(repo_root), ".git", "index"))
        key: Tuple[str, int, int] = (str(repo_root), st.st_mtime_ns, st.st_size)
    except OSError:
        key = (str(repo_root), -1, -1)

    if _STAGED_INDEX_CACHE is not None and _STAGED_INDEX_CACHE[0] == key:
        return _STAGED_INDEX_CACHE[1], _STAGED_INDEX_CACHE[2]

    new_files: Set[str] = set()
    per_file: Dict[str, Set[int]] = {}
    _STAGED_RENAMES.clear()

    try:
        result = subprocess.run(
            ["git", "diff", "--cached", "--raw", "-z", "--patch", "--unified=0",
             "--find-renames", "--no-color", "--no-ext-diff", "--no-textconv"],
            cwd=str(repo_root),
            capture_output=True,
            check=False,
        )
        if result.returncode != 0:
            raise RuntimeError("无法读取暂存差异")
        records, per_file = _parse_staged_raw_patch(result.stdout or b"")
        for status, source, target in records:
            if _STAGED_SCAN_ACTIVE and status == "M" and target == "app/app.py":
                # Git treats CRLF conversion as all lines added (including old A9 defs).
                # Only suppress a proven encoding/EOL-only diff, never a rename or copy.
                prior = subprocess.run(["git", "cat-file", "blob", "HEAD:" + target],
                                       cwd=str(repo_root), capture_output=True)
                if prior.returncode:
                    raise RuntimeError("无法读取 HEAD 入口")
                old = prior.stdout.decode("utf-8-sig")
                new = _read_index_text(repo_root, repo_root / target).removeprefix("\ufeff")
                if old.replace("\r\n", "\n").removesuffix("\n") == new.replace("\r\n", "\n").removesuffix("\n"):
                    per_file[target] = set()
            if status.startswith("R"):
                _STAGED_RENAMES[target] = source
                def ledger(path):
                    return path == "WMS_BUG_BASELINE.md" or path.startswith("docs/ledger/bugs/")
                if ledger(target) and not ledger(source):
                    new_files.add(target)
                if target.startswith("scripts/") and not source.startswith("scripts/"):
                    new_files.add(target)
                if target.startswith("app/") and (
                    not source.startswith("app/")
                    or (source.startswith(("app/ai/", "app/migrations/"))
                        and not target.startswith(("app/ai/", "app/migrations/")))
                ):
                    new_files.add(target)
            elif status == "A" or status.startswith("C"):
                new_files.add(target)
    except (OSError, UnicodeError, ValueError, RuntimeError):
        if _STAGED_SCAN_ACTIVE:
            raise RuntimeError("无法读取完整暂存差异，已拒绝扫描")
        new_files, per_file = set(), {}

    _STAGED_INDEX_CACHE = (key, new_files, per_file)
    return new_files, per_file


# "diff --git a/<path> b/<path>"。
#
# ⚠️ 非 ASCII 路径的形态不是 "a/说明.txt b/说明.txt"，而是**整个带前缀的路径
# 一起被引号包住**（core.quotePath=true 时）：
#     diff --git "a/\350\257\264\346\230\216.txt" "b/\350\257\264\346\230\216.txt"
# 所以引号既可能落在 ``a/`` 之后，也可能落在 ``a/`` 之前。正则按两种形态
# 分别匹配，否则中文文件名会被整体漏掉（该规则对中文文件静默失效）。
_DIFF_HEADER = re.compile(
    r'^diff --git (?:"(?P<qpath_a>a/(?:[^"\\]|\\.)*)"|a/(?P<path>.+?)) '
    r'(?:"(?P<qpath_b>b/(?:[^"\\]|\\.)*)"|b/(?P<path2>.+))'
)


def _unquote_git_path(p: str) -> str:
    """还原 git 在 ``core.quotePath=true`` 下对非 ASCII 路径的八进制转义。

    push_mcp.py 场景已踩过同样的坑（``git -c core.quotePath=false diff-tree``）。
    这里做等价的字符串还原，避免中文路径文件（``说明.txt`` 等）的 staged
    新增行被解析成转义串而**静默丢行**——那会让规则对中文文件名整体失效。

    入参**允许带引号也可不带**：``_DIFF_HEADER`` 的引号分支已把外层引号剥掉
    （剩下 ``a/\\350\\257...``），而 ``--name-only`` 分支是整行带引号的
    （``"\\350\\257\\264\\346\\230\\216.txt"``）。两条路径共用本函数，故这里
    必须同时接受两种形态——只处理带引号的那种会让 diff 头路径解码失败。
    """
    p = p.strip()
    if p.startswith('"') and p.endswith('"'):
        p = p[1:-1]
    if "\\" not in p:
        return p
    # git 把非 ASCII 路径的**原始字节**逐个八进制化，而 subprocess 已用
    # text=True 按 UTF-8 解码——所以这里拿到的 \350 是一个字符而非一个字节。
    # 必须先把八进制序列还原成 bytes 再整体按 UTF-8 解码；直接在 str 上
    # chr() 会得到 Latin-1 乱码（实测 "说明.txt" → "è¯´æ\x98\x8e.txt"），
    # 该串永远匹配不上 rel，导致中文文件被静默漏判。
    raw = bytearray()
    i = 0
    while i < len(p):
        ch = p[i]
        if ch == "\\" and i + 1 < len(p):
            oct_digits = p[i + 1 : i + 4]
            if len(oct_digits) == 3 and all(c in "01234567" for c in oct_digits):
                raw.append(int(oct_digits, 8))
                i += 4
                continue
            esc = {"n": b"\n", "t": b"\t", "r": b"\r", '"': b'"', "\\": b"\\"}
            if p[i + 1] in esc:
                raw += esc[p[i + 1]]
                i += 2
                continue
        # 非转义字符：编码回 UTF-8 字节，与转义字节拼成完整序列
        raw += ch.encode("utf-8", errors="surrogateescape")
        i += 1
    return raw.decode("utf-8", errors="replace")


def _strip_side_prefix(p: str) -> str:
    """去掉 git 路径的 ``a/`` / ``b/`` 前缀。"""
    return p[2:] if p[:2] in ("a/", "b/") else p


def _split_diff_by_file(diff_text: str) -> Dict[str, Set[int]]:
    """把全仓 ``git diff --cached --unified=0`` 输出按文件切成 {rel: 新增行号}。

    按 ``diff --git`` 头分桶后逐桶复用 :func:`_parse_added_lines_for_file`，
    保证与逐文件路径的解析结果一致。
    """
    buckets: Dict[str, List[str]] = {}
    order: List[str] = []
    current: Optional[str] = None

    for line in diff_text.splitlines(keepends=True):
        stripped = line.rstrip("\n")
        m = _DIFF_HEADER.match(stripped)
        if m:
            # 三种形态取第一个非空分组；两侧不一致时以 b/ 侧为准（git 的真实目标）
            raw = m.group("qpath_b") or m.group("path2") or ""
            current = _strip_side_prefix(_unquote_git_path(raw))
            if not current:
                continue
            if current not in buckets:
                buckets[current] = []
                order.append(current)
            continue
        if current is None:
            continue
        buckets[current].append(stripped)

    return {path: _parse_added_lines_for_file("\n".join(buckets[path])) for path in order}


def get_staged_added_lines(repo_root: Path, file_path: Path) -> Set[int]:
    """返回 staged 文件相对 HEAD 新增行（在新文件中的行号集合）。

    - 对新增文件（A），所有行都算"新增"。
    - 对修改文件（M），从 ``git diff --cached --unified=0`` 解析 hunk，仅取 ``+`` 行。
    - 解析失败 / 不在 git 中：返回空集（不报错，让规则"沉默"地放行）。

    实现走 :func:`_load_staged_index` 的全仓批量结果（每次 lint 运行只 fork
    2 次 git，而非每文件 2 次）；详见该函数的「为什么要批量」说明。
    """
    try:
        rel = str(file_path.relative_to(repo_root)).replace("\\", "/")
    except ValueError:
        return set()

    new_files, per_file = _load_staged_index(repo_root)
    if rel in new_files:
        try:
            text = (_read_index_text(repo_root, file_path) if _STAGED_SCAN_ACTIVE
                    else file_path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            return set()
        return set(range(1, text.count("\n") + 2))

    lines = per_file.get(rel)
    if lines is None:
        return set()
    return set(lines)


def clear_staged_index_cache() -> None:
    """清空 staged 批量缓存。

    仅测试与「同一进程内多次改动 index 后需要重新取数」的场景需要；
    ``git add`` 之后 index 的 mtime/size 变化会自动使缓存失效，正常流程
    不需要显式调用。
    """
    global _STAGED_INDEX_CACHE
    _STAGED_INDEX_CACHE = None
    _STAGED_RENAMES.clear()
_STAGED_SCAN_ACTIVE = False
_STAGED_TEXT_CACHE: Dict[Tuple[str, str], str] = {}
_STAGED_TEST_PATHS: Set[str] = set()


def _prime_staged_texts(repo_root: Path, staged: Sequence[Path], include_tests: bool) -> None:
    """Load selected index blobs in one batch; never inspect untracked tests."""
    global _STAGED_TEST_PATHS
    _STAGED_TEXT_CACHE.clear()
    _STAGED_TEST_PATHS = set()
    selected = {p.relative_to(repo_root).as_posix() for p in staged}
    try:
        listing = subprocess.run(
            ["git", "ls-files", "--stage", "-z"], cwd=str(repo_root),
            capture_output=True, check=False,
        )
        if listing.returncode != 0:
            raise ValueError("git ls-files 失败")
        blobs: Dict[str, str] = {}
        for record in listing.stdout.split(b"\0"):
            if not record:
                continue
            metadata, raw_path = record.split(b"\t", 1)
            mode, oid, stage = metadata.split(b" ")
            path = raw_path.decode("utf-8", errors="strict")
            is_test = include_tests and path.startswith("tests/") and path.endswith(".py")
            if path not in selected and not is_test:
                continue
            if stage != b"0" or mode not in (b"100644", b"100755"):
                raise ValueError(f"暂存文件不是普通文件或存在冲突: {path}")
            blob_id = oid.decode("ascii")
            if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", blob_id):
                raise ValueError("无效暂存对象")
            blobs[path] = blob_id
            if is_test:
                _STAGED_TEST_PATHS.add(path)
        if selected - blobs.keys():
            raise ValueError("暂存文件缺少索引对象")
        object_ids = list(dict.fromkeys(blobs.values()))
        contents: Dict[str, str] = {}
        if object_ids:
            result = subprocess.run(
                ["git", "cat-file", "--batch"], cwd=str(repo_root),
                input=("\n".join(object_ids) + "\n").encode("ascii"),
                capture_output=True, check=False,
            )
            if result.returncode != 0:
                raise ValueError("git cat-file 失败")
            output = result.stdout
            offset = 0
            for oid in object_ids:
                end = output.find(b"\n", offset)
                if end < 0:
                    raise ValueError("暂存对象头不完整")
                fields = output[offset:end].split(b" ")
                if len(fields) != 3 or fields[0].decode("ascii") != oid or fields[1] != b"blob":
                    raise ValueError("暂存对象无效")
                size = int(fields[2])
                start, end = end + 1, end + 1 + size
                if size < 0 or end >= len(output) or output[end:end + 1] != b"\n":
                    raise ValueError("暂存对象内容不完整")
                contents[oid] = output[start:end].decode("utf-8", errors="strict")
                offset = end + 1
            if offset != len(output):
                raise ValueError("暂存对象响应多余内容")
        for path, oid in blobs.items():
            _STAGED_TEXT_CACHE[(str(repo_root), path)] = contents[oid]
    except (OSError, UnicodeError, ValueError) as exc:
        raise RuntimeError(f"无法读取完整暂存快照: {exc}") from exc


def _read_index_text(repo_root: Path, file_path: Path) -> str:
    """Read the content being committed, even if the worktree has changed."""
    rel = file_path.relative_to(repo_root).as_posix()
    cached = _STAGED_TEXT_CACHE.get((str(repo_root), rel))
    if cached is not None:
        return cached
    try:
        result = subprocess.run(
            ["git", "show", ":" + rel], cwd=str(repo_root), capture_output=True,
            encoding="utf-8", errors="strict", check=False,
        )
    except (OSError, UnicodeError) as exc:
        raise RuntimeError(f"无法读取暂存文件 {rel}: {exc}") from exc
    if result.returncode != 0:
        raise RuntimeError(f"无法读取暂存文件 {rel}: git show 失败")
    return result.stdout


def _read_rule_text(repo_root: Path, file_path: Path) -> str:
    if _STAGED_SCAN_ACTIVE:
        return _read_index_text(repo_root, file_path)
    return file_path.read_text(encoding="utf-8", errors="replace")


def _all_lines(repo_root: Path, file_path: Path) -> Set[int]:
    """全量模式替身：返回文件**全部**行号（等价于"整个文件都是新增行"）。

    用于 ``--full``：把 A8/A9/A10/A13/A14 这五条"仅 staged 新增行生效"的规则
    在 CI 里切到全量语义。读取失败时返回空集，与 ``get_staged_added_lines``
    的失败语义保持一致（沉默放行，不误报）。
    """
    try:
        text = _read_rule_text(repo_root, file_path)
    except OSError:
        return set()
    return set(range(1, text.count("\n") + 2))


# 全量模式开关：monkey-patch 模块级函数。规则内部以 `get_staged_added_lines(...)`
# 的**全局名**调用，因此替换本模块的全局绑定即可对所有规则同时生效。
_FULL_SCAN_ACTIVE = False


def set_full_scan_for_staged_rules(active: bool = True) -> None:
    """切换「staged 新增行」类规则到全量扫描（CI 用）。

    BUG-2026-09-25-005：A8/A9/A10/A13/A14 只扫 ``git diff --cached``，
    CI 全新 checkout 没有 staged 文件，导致这五条规则在 CI 里恒为 0 违规。
    A11 已通过 ``--full-a11`` 单独修好；本函数用统一机制覆盖其余五条，
    避免"每条规则各配一个 flag、新增规则又漏配"的老问题复发。
    """
    global _FULL_SCAN_ACTIVE, get_staged_added_lines
    if active:
        if not _FULL_SCAN_ACTIVE:
            get_staged_added_lines = _all_lines  # type: ignore[assignment]
            _FULL_SCAN_ACTIVE = True
    else:
        if _FULL_SCAN_ACTIVE:
            get_staged_added_lines = _ORIG_GET_STAGED_ADDED_LINES  # type: ignore[assignment]
            _FULL_SCAN_ACTIVE = False


_ORIG_GET_STAGED_ADDED_LINES = get_staged_added_lines


# ---------------------------------------------------------------------------
# 抽象规则基类
# ---------------------------------------------------------------------------

class Violation:
    """一条违规记录。"""

    __slots__ = ("file", "line", "snippet", "extra")

    def __init__(self, file: str, line: int, snippet: str = "", extra: str = ""):
        self.file = file
        self.line = line
        self.snippet = snippet
        self.extra = extra  # 附加信息（如路由路径）

    def __str__(self) -> str:
        # 形如：app/templates/xxx.html:42  <form method="post" ...>
        if self.extra:
            return f"{self.file}:{self.line}  {self.snippet}  [{self.extra}]"
        return f"{self.file}:{self.line}  {self.snippet}"


class Rule(ABC):
    """所有规则基类。"""

    #: 规则编号（短码）：a1 / a2 / ...
    name: str = ""
    #: 规则描述（一行）
    description: str = ""
    #: 默认是否启用
    enabled: bool = True
    #: 扫描路径（相对仓库根）
    scan_paths: Tuple[str, ...] = ()
    #: 排除路径前缀（相对仓库根）
    exclude_paths: Tuple[str, ...] = ()
    #: 文件后缀（用于过滤 glob 结果）
    extensions: Tuple[str, ...] = ()

    @abstractmethod
    def scan(self, files: Sequence[Path], repo_root: Path) -> List[Violation]:
        """扫描给定文件列表，返回违规列表。"""
        raise NotImplementedError

    def discover_files(self, repo_root: Path) -> List[Path]:
        """根据 ``scan_paths`` / ``exclude_paths`` / ``extensions`` 找出要扫的文件。"""
        result: List[Path] = []
        for rel in self.scan_paths:
            base = repo_root / rel
            if not base.exists():
                continue
            for p in base.rglob("*"):
                if not p.is_file():
                    continue
                if self.extensions and p.suffix not in self.extensions:
                    continue
                rel_str = str(p.relative_to(repo_root)).replace("\\", "/")
                if any(rel_str.startswith(ex) for ex in self.exclude_paths):
                    continue
                result.append(p)
        return sorted(result)


# ---------------------------------------------------------------------------
# A1：HTML <form method="post"> 必须有 csrf_token
# ---------------------------------------------------------------------------

class RuleA1FormCsrf(Rule):
    """模板里所有 POST form 必须包含 csrf_token。"""

    name = "a1"
    description = "模板 <form method=\"post\"> 必须有 csrf_token"
    enabled = True
    scan_paths = ("app/templates",)
    exclude_paths = ()  # 不过滤 csrf_error.html（它确实没有 form 标签）
    extensions = (".html", ".htm", ".jinja", ".jinja2", ".j2", ".tmpl")

    # 匹配 ``<form`` 开始标签，宽松匹配属性顺序
    _FORM_OPEN = re.compile(
        r"<form\b[^>]*\bmethod\s*=\s*['\"]?\s*post\b",
        re.IGNORECASE,
    )
    _FORM_CLOSE = re.compile(r"</form\s*>", re.IGNORECASE)

    def scan(self, files: Sequence[Path], repo_root: Path) -> List[Violation]:
        violations: List[Violation] = []
        for f in files:
            rel = str(f.relative_to(repo_root)).replace("\\", "/")
            try:
                text = _read_rule_text(repo_root, f)
            except OSError:
                continue
            rel = str(f.relative_to(repo_root)).replace("\\", "/")
            stripped = strip_html_comments(text)
            for m in self._FORM_OPEN.finditer(stripped):
                # 1. 同一行是否是 HTML 注释块（极少见） - 跳过
                line_start = text.rfind("\n", 0, m.start()) + 1
                line_end = text.find("\n", m.start())
                if line_end == -1:
                    line_end = len(text)
                line_text = text[line_start:line_end]
                if line_text.strip().startswith("<!--"):
                    continue
                # 2. form 之前最近的 600 字符窗口内出现 ``nocsrf:reason`` 标记 - 跳过
                lookahead_start = max(0, m.start() - 600)
                pre_window = text[lookahead_start:m.start()]
                if "nocsrf:reason" in pre_window.lower():
                    continue
                # 找匹配的 </form>
                end_m = self._FORM_CLOSE.search(stripped, m.end())
                if not end_m:
                    end = len(stripped)
                else:
                    end = end_m.end()
                body = stripped[m.start():end]
                # 检查 form 体内是否有 csrf_token
                if "csrf_token" not in body:
                    ln = line_number_at(text, m.start())
                    snippet = line_snippet(text, m.start())
                    violations.append(Violation(rel, ln, snippet))
        return violations


# ---------------------------------------------------------------------------
# A2：Python POST 路由必须 @csrf.exempt / @login_required / @csrf_protect
# ---------------------------------------------------------------------------

class RuleA2PostRouteCsrf(Rule):
    """Python 路由 POST 端点必须有 CSRF 处理装饰器。"""

    name = "a2"
    description = "Python POST 路由必须 @login_required 或 @csrf.exempt"
    enabled = True
    scan_paths = ("app",)
    # BUG-2026-10-17-011-F07：原实现整体豁免 app/ai，且只认 @app.route，
    # 导致 74 个 AI 文件与 24 条 blueprint 路由脱管。现在全量覆盖，
    # 同时识别 @bp.post/@bp.put/@bp.delete/@bp.patch 写法。
    exclude_paths = ()
    extensions = (".py",)

    _ROUTE_POST = re.compile(
        r"@\w+\.route\(\s*['\"](?P<path1>[^'\"]+)['\"][^)]{0,300}?methods\s*=\s*\[[^\]]*['\"](?:POST|PUT|DELETE|PATCH)['\"]"
        r"|@\w+\.(?:post|put|delete|patch)\(\s*['\"](?P<path2>[^'\"]+)['\"]",
        re.IGNORECASE | re.DOTALL,
    )

    # 已知豁免：登录前的端点、webhook 等
    KNOWN_EXEMPT_PATHS: Tuple[str, ...] = (
        "/api/login",
        "/api/csrf_refresh",
        "/api/webhook",
        "/wechat",
        "/login",  # login 页面
    )

    # 已知鉴权/权限装饰器：装饰器直接放在路由下方即视为"已处理"。
    # 把项目里所有等价的鉴权/权限装饰器都列上,避免误报。
    KNOWN_DECORATOR_HINTS: Tuple[str, ...] = (
        "@csrf.exempt",          # 标准 Flask-WTF CSRF 豁免
        "@login_required",       # Flask-Login 登录要求
        "@csrf_protect",         # 显式 CSRF 保护
        "@web_or_api_required",  # 项目自定义:Web 会话或 Bearer Token 任一通过即可
        "@web_or_api_role_required",  # 项目自定义:Web 会话/Bearer Token + 角色权限
        "@_web_or_api_required",  # 项目自定义(mobile.py):Web 会话或 Bearer Token 任一通过即可
        "@_web_or_api_role_required",  # 项目自定义(mobile.py):Web 会话/Bearer Token + 角色权限
        "@role_required",        # 项目自定义:角色权限
        "@admin_required",       # 项目自定义:管理员权限
    )

    def scan(self, files: Sequence[Path], repo_root: Path) -> List[Violation]:
        violations: List[Violation] = []
        for f in files:
            rel = str(f.relative_to(repo_root)).replace("\\", "/")
            try:
                text = _read_rule_text(repo_root, f)
            except OSError:
                continue
            rel = str(f.relative_to(repo_root)).replace("\\", "/")
            stripped = strip_py_comments(text)
            lines = stripped.split("\n")
            for m in self._ROUTE_POST.finditer(stripped):
                path = m.group("path1") or m.group("path2")
                if any(path.startswith(p) for p in self.KNOWN_EXEMPT_PATHS):
                    continue
                ln = line_number_at(text, m.start())
                line_idx = stripped[:m.start()].count("\n")
                window = "\n".join(lines[line_idx:line_idx + 30])
                # 命中任何已知鉴权/权限装饰器即视为合法
                if any(hint in window for hint in self.KNOWN_DECORATOR_HINTS):
                    continue
                # 兼容老逻辑:保留 csrf_token 字符串识别
                if "csrf_token" in window:
                    continue
                snippet = line_snippet(text, m.start())
                violations.append(Violation(rel, ln, snippet, extra=path))
        return violations


# ---------------------------------------------------------------------------
# A3：业务 JS 不能有 console.log
# ---------------------------------------------------------------------------

class RuleA3NoConsoleLog(Rule):
    """业务 JS 禁止 ``console.log``。"""

    name = "a3"
    description = "业务 JS 不能 console.log"
    enabled = True
    scan_paths = ("app/static/js",)
    exclude_paths = ()
    extensions = (".js",)

    # 视为第三方/库的文件（白名单，不扫描）
    THIRD_PARTY_FILES: Tuple[str, ...] = (
        "xlsx.full.min.js",
    )

    _PATTERN = re.compile(r"\bconsole\s*\.\s*log\s*\(")
    _ALLOW_HINT = re.compile(r"//\s*allow-console\b", re.IGNORECASE)

    def _is_third_party(self, rel: str) -> bool:
        if "/lib/" in rel or rel.startswith("lib/"):
            return True
        return any(rel.endswith(f) for f in self.THIRD_PARTY_FILES)

    def scan(self, files: Sequence[Path], repo_root: Path) -> List[Violation]:
        violations: List[Violation] = []
        for f in files:
            rel = str(f.relative_to(repo_root)).replace("\\", "/")
            if self._is_third_party(rel):
                continue
            try:
                text = _read_rule_text(repo_root, f)
            except OSError:
                continue
            stripped = strip_js_comments(text)
            for m in self._PATTERN.finditer(stripped):
                pos = m.start()
                # 检查原文行尾是否有 ``// allow-console`` 注释
                line_end = text.find("\n", pos)
                if line_end == -1:
                    line_end = len(text)
                line_start = text.rfind("\n", 0, pos) + 1
                line_text = text[line_start:line_end]
                if self._ALLOW_HINT.search(line_text):
                    continue
                ln = line_number_at(text, pos)
                snippet = line_snippet(text, pos)
                violations.append(Violation(rel, ln, snippet))
        return violations


# ---------------------------------------------------------------------------
# A4：业务 JS 不能有 debugger / alert
# ---------------------------------------------------------------------------

class RuleA4NoDebuggerAlert(Rule):
    """业务 JS 禁止 ``debugger;`` 和 ``alert(``。"""

    name = "a4"
    description = "业务 JS 不能 debugger / alert"
    enabled = True
    scan_paths = ("app/static/js",)
    exclude_paths = ()
    extensions = (".js",)

    THIRD_PARTY_FILES: Tuple[str, ...] = (
        "xlsx.full.min.js",
    )

    # ``debugger;`` 关键字 - 避免误匹配变量名
    _DEBUGGER = re.compile(r"\bdebugger\b\s*;?")
    _ALERT = re.compile(r"\balert\s*\(")
    _ALLOW_DEBUGGER = re.compile(r"//\s*allow-debugger\b", re.IGNORECASE)
    _ALLOW_ALERT = re.compile(r"//\s*allow-alert\b", re.IGNORECASE)

    def _is_third_party(self, rel: str) -> bool:
        if "/lib/" in rel or rel.startswith("lib/"):
            return True
        return any(rel.endswith(f) for f in self.THIRD_PARTY_FILES)

    def scan(self, files: Sequence[Path], repo_root: Path) -> List[Violation]:
        violations: List[Violation] = []
        for f in files:
            rel = str(f.relative_to(repo_root)).replace("\\", "/")
            if self._is_third_party(rel):
                continue
            try:
                text = _read_rule_text(repo_root, f)
            except OSError:
                continue
            stripped = strip_js_comments(text)
            for m in self._DEBUGGER.finditer(stripped):
                pos = m.start()
                line_start = text.rfind("\n", 0, pos) + 1
                line_end = text.find("\n", pos)
                if line_end == -1:
                    line_end = len(text)
                line_text = text[line_start:line_end]
                if self._ALLOW_DEBUGGER.search(line_text):
                    continue
                ln = line_number_at(text, pos)
                snippet = line_snippet(text, pos)
                violations.append(Violation(rel, ln, snippet))
            for m in self._ALERT.finditer(stripped):
                pos = m.start()
                line_start = text.rfind("\n", 0, pos) + 1
                line_end = text.find("\n", pos)
                if line_end == -1:
                    line_end = len(text)
                line_text = text[line_start:line_end]
                if self._ALLOW_ALERT.search(line_text):
                    continue
                ln = line_number_at(text, pos)
                snippet = line_snippet(text, pos)
                violations.append(Violation(rel, ln, snippet))
        return violations


# ---------------------------------------------------------------------------
# A5：业务 JS 不能有 eval / new Function
# ---------------------------------------------------------------------------

class RuleA5NoEvalFunction(Rule):
    """业务 JS 禁止 ``eval(`` / ``new Function(``。严格：无白名单。"""

    name = "a5"
    description = "业务 JS 不能 eval / new Function（严格）"
    enabled = True
    scan_paths = ("app/static/js",)
    exclude_paths = ()
    extensions = (".js",)

    THIRD_PARTY_FILES: Tuple[str, ...] = (
        "xlsx.full.min.js",
    )

    _EVAL = re.compile(r"(?<!\w)eval\s*\(")
    _NEW_FUNCTION = re.compile(r"\bnew\s+Function\s*\(")

    def _is_third_party(self, rel: str) -> bool:
        if "/lib/" in rel or rel.startswith("lib/"):
            return True
        return any(rel.endswith(f) for f in self.THIRD_PARTY_FILES)

    def scan(self, files: Sequence[Path], repo_root: Path) -> List[Violation]:
        violations: List[Violation] = []
        for f in files:
            rel = str(f.relative_to(repo_root)).replace("\\", "/")
            if self._is_third_party(rel):
                continue
            try:
                text = _read_rule_text(repo_root, f)
            except OSError:
                continue
            stripped = strip_js_comments(text)
            for pat in (self._EVAL, self._NEW_FUNCTION):
                for m in pat.finditer(stripped):
                    pos = m.start()
                    ln = line_number_at(text, pos)
                    snippet = line_snippet(text, pos)
                    violations.append(Violation(rel, ln, snippet))
        return violations


# ---------------------------------------------------------------------------
# A6：业务 Python 不能有 print(
# ---------------------------------------------------------------------------

class RuleA6NoPrint(Rule):
    """业务 Python 禁止 ``print(``。"""

    name = "a6"
    description = "业务 Python 不能 print"
    enabled = True
    scan_paths = ("app",)
    # 排除 AI 子包（动态/单文件脚本式）
    exclude_paths = (
        "app/ai",
    )
    # 顶层 CLI / 启动 / 辅助脚本：这些文件里的 print 是合法的运维输出
    TOP_LEVEL_RUNNER_FILES: Tuple[str, ...] = (
        "app/run_server.py",
        "app/auto_update.py",
        "app/restart.py",
        "app/notifications.py",
        "app/wechat_helper.py",
    )
    extensions = (".py",)

    # scripts 路径前缀允许 print
    _SCRIPT_PATH_ALLOW_PREFIX = re.compile(
        r"^scripts/(?:audit/|benchmark_|verify_)"
    )

    _PRINT = re.compile(r"(?<![\w.])print\s*\(")
    _ALLOW_HINT = re.compile(r"#\s*allow-print\b", re.IGNORECASE)

    def scan(self, files: Sequence[Path], repo_root: Path) -> List[Violation]:
        violations: List[Violation] = []
        for f in files:
            rel = str(f.relative_to(repo_root)).replace("\\", "/")
            # 跳过 scripts/audit scripts/benchmark scripts/verify
            if rel.startswith("scripts/") and self._SCRIPT_PATH_ALLOW_PREFIX.match(rel):
                continue
            # 跳过 app/ai/
            if rel.startswith("app/ai/"):
                continue
            # 跳过顶层 CLI 脚本
            if rel in self.TOP_LEVEL_RUNNER_FILES:
                continue
            try:
                text = _read_rule_text(repo_root, f)
            except OSError:
                continue
            stripped = strip_py_comments(text)
            # 简单判断 ``if __name__ == '__main__':`` 块
            main_block_ranges = self._find_main_blocks(stripped)
            for m in self._PRINT.finditer(stripped):
                pos = m.start()
                if self._in_any_range(pos, main_block_ranges):
                    continue
                # 检查原文行尾是否有 ``# allow-print``
                line_start = text.rfind("\n", 0, pos) + 1
                line_end = text.find("\n", pos)
                if line_end == -1:
                    line_end = len(text)
                line_text = text[line_start:line_end]
                if self._ALLOW_HINT.search(line_text):
                    continue
                ln = line_number_at(text, pos)
                snippet = line_snippet(text, pos)
                violations.append(Violation(rel, ln, snippet))
        return violations

    @staticmethod
    def _find_main_blocks(text: str) -> List[Tuple[int, int]]:
        """找出 ``if __name__ == '__main__':`` 块的字符范围。"""
        blocks: List[Tuple[int, int]] = []
        for m in re.finditer(
            r"^if\s+__name__\s*==\s*['\"]__main__['\"]\s*:",
            text,
            re.MULTILINE,
        ):
            start = m.end()
            rest = text[start:]
            lines = rest.split("\n")
            offset = 0
            for i, line in enumerate(lines):
                if i == 0:
                    offset += len(line) + 1
                    continue
                if line and not line.startswith((" ", "\t")):
                    end = start + offset
                    blocks.append((start, end))
                    break
                offset += len(line) + 1
            else:
                blocks.append((start, len(text)))
        return blocks

    @staticmethod
    def _in_any_range(pos: int, ranges: List[Tuple[int, int]]) -> bool:
        for s, e in ranges:
            if s <= pos < e:
                return True
        return False


# ---------------------------------------------------------------------------
# A7：SQL 字符串拼接禁止
# ---------------------------------------------------------------------------

class RuleA7NoSqlConcat(Rule):
    """禁止 SQL 字符串拼接（f-string / %s / text 拼接）。"""

    name = "a7"
    description = "SQL 必须参数化，禁止字符串拼接（严格）"
    enabled = True
    scan_paths = ("app",)
    exclude_paths = ()
    extensions = (".py",)

    # 真正危险的模式：text(f"...SQL...{var}...") 或 db.session.execute(f"...SQL...{var}...")
    # 关键：字符串必须紧跟 ``text(`` 或 ``execute(`` 之类的 SQL 执行函数
    _FSTRING_SQL_IN_TEXT = re.compile(
        r"""\btext\s*\(\s*f?['"][^'"]*\b(?:SELECT|INSERT\s+INTO|UPDATE\s+\w+\s+SET|DELETE\s+FROM|FROM\s+\w+)\b[^'"]*\{[^}]+\}"""
    )
    _FSTRING_SQL_IN_EXECUTE = re.compile(
        r"""\bexecute\s*\(\s*f['"][^'"]*\b(?:SELECT|INSERT\s+INTO|UPDATE\s+\w+\s+SET|DELETE\s+FROM|FROM\s+\w+)\b[^'"]*\{[^}]+\}"""
    )
    # text("...%s...") - 简单粗暴的占位符
    _PERCENT_SQL_IN_TEXT = re.compile(
        r"""\btext\s*\(\s*['"][^'"]*\b(?:SELECT|INSERT\s+INTO|UPDATE\s+\w+\s+SET|DELETE\s+FROM|FROM\s+\w+)\b[^'"]*%s"""
    )

    def scan(self, files: Sequence[Path], repo_root: Path) -> List[Violation]:
        violations: List[Violation] = []
        for f in files:
            rel = str(f.relative_to(repo_root)).replace("\\", "/")
            try:
                text = _read_rule_text(repo_root, f)
            except OSError:
                continue
            stripped = strip_py_comments(text)
            seen_pos: set = set()
            for pat in (
                self._FSTRING_SQL_IN_TEXT,
                self._FSTRING_SQL_IN_EXECUTE,
                self._PERCENT_SQL_IN_TEXT,
            ):
                for m in pat.finditer(stripped):
                    pos = m.start()
                    if pos in seen_pos:
                        continue
                    seen_pos.add(pos)
                    ln = line_number_at(text, pos)
                    snippet = line_snippet(text, pos)
                    violations.append(Violation(rel, ln, snippet))
        return violations


# ---------------------------------------------------------------------------
# A8：新增 POST/PUT/DELETE 路由必须用 pydantic 输入模型
# ---------------------------------------------------------------------------

class RuleA8NewRoutePydantic(Rule):
    """新增 POST/PUT/DELETE 路由必须用 pydantic BaseModel 做输入校验。

    这是一条"新增代码生效"规则：仅检查 git staged 中**新增**的写路由，
    不会对存量代码一次性报几百条违规。

    强制要求（满足任一即可）：
    - 在同一文件、路由下方 30 行窗口内出现 ``BaseModel`` / ``Field(`` /
      ``from pydantic`` 等 pydantic 痕迹。
    - 同文件（任何位置）已存在 ``class Xxx(BaseModel)`` 定义。
    - 新增行中有 ``# pydantic:reason=...`` 豁免注释。

    为什么强制 pydantic:
    - 手工 ``if not x: return error`` 容易漏掉类型校验（数字/字符串混淆）。
    - 没有契约文档，前端 / 后端字段名/类型漂移。
    - pydantic 一次给出 422 + 详细错误，避免脏数据进库。
    """

    name = "a8"
    description = "新增 POST/PUT/DELETE 路由必须用 pydantic 输入模型"
    enabled = True
    scan_paths = ("app",)
    exclude_paths = ()
    extensions = (".py",)

    # 匹配写路由: methods=[..., 'POST'/'PUT'/'DELETE', ...]
    _WRITE_ROUTE = re.compile(
        r"@app\.route\(\s*['\"]([^'\"]+)['\"]\s*,\s*methods\s*=\s*\[[^\]]*['\"](?:POST|PUT|DELETE)['\"]",
        re.IGNORECASE,
    )

    # 已知豁免：登录/刷新 csrf/webhook/wechat（与 A2 一致）
    KNOWN_EXEMPT_PATHS: Tuple[str, ...] = (
        "/api/login",
        "/api/csrf_refresh",
        "/api/webhook",
        "/wechat",
        "/login",
    )

    # 豁免注释: # pydantic:reason=...
    _ALLOW_HINT = re.compile(r"#\s*pydantic\s*:\s*reason\s*=", re.IGNORECASE)

    # pydantic 痕迹模式（任一命中即视为"已用 pydantic"）
    _PYDANTIC_HINTS = (
        re.compile(r"\bBaseModel\b"),
        re.compile(r"pydantic\s*\.\s*BaseModel"),
        re.compile(r"from\s+pydantic"),
        re.compile(r"\bField\s*\("),
    )

    def _file_has_pydantic(
        self, text: str, around_line: int, window: int = 30
    ) -> bool:
        """检查 text 中 ``around_line`` 附近 ``window`` 行窗口内是否出现 pydantic 痕迹。"""
        lines = text.split("\n")
        start = max(0, around_line - window - 1)
        end = min(len(lines), around_line + window)
        snippet = "\n".join(lines[start:end])
        return any(p.search(snippet) for p in self._PYDANTIC_HINTS)

    def _route_function_has_pydantic(
        self, text: str, route_match_span: Tuple[int, int]
    ) -> bool:
        """检查新增路由**函数体内部**是否出现 pydantic 痕迹。

        ``route_match_span`` 是 ``@app.route(...)`` 装饰器的 (start, end)。
        函数体范围：从装饰器下方 ``def func_name(`` 行 之后开始，到下个 ``def`` / 顶层
        ``@app.route`` 装饰器之前结束。
        """
        start_pos, _ = route_match_span
        lines = text.split("\n")
        # 找装饰器所在行索引
        deco_line_idx = text.count("\n", 0, start_pos)
        # 找 def 所在行索引（紧随装饰器的下一行起，扫描 5 行内）
        def_line_idx = None
        for i in range(deco_line_idx + 1, min(deco_line_idx + 6, len(lines))):
            if re.match(r"^\s*def\s+\w+\s*\(", lines[i]):
                def_line_idx = i
                break
        if def_line_idx is None:
            return False
        # 函数体结束：下一个"def"或顶层"@app.route"或装饰器行
        end_idx = len(lines)
        for i in range(def_line_idx + 1, len(lines)):
            stripped_line = lines[i].lstrip()
            if re.match(r"^(def |@app\.|@login_required|@csrf|@admin|@role|@web_or)", stripped_line):
                end_idx = i
                break
        body = "\n".join(lines[def_line_idx:end_idx])
        return any(p.search(body) for p in self._PYDANTIC_HINTS)

    def scan(self, files: Sequence[Path], repo_root: Path) -> List[Violation]:
        violations: List[Violation] = []
        for f in files:
            rel = str(f.relative_to(repo_root)).replace("\\", "/")
            try:
                text = _read_rule_text(repo_root, f)
            except OSError:
                continue
            stripped = strip_py_comments(text)
            # 1) 必须处于 staged 新增行集合
            added_lines = get_staged_added_lines(repo_root, f)
            if not added_lines:
                # 非 staged 修改 -> 跳过（A8 是新增代码生效规则）
                continue

            # 注释行号检查用 text 原始字符串(strip_py_comments 把 # 替换为空格)
            lines_raw = text.split("\n")
            lines = stripped.split("\n")
            for m in self._WRITE_ROUTE.finditer(stripped):
                path = m.group(1)
                if any(path.startswith(p) for p in self.KNOWN_EXEMPT_PATHS):
                    continue
                ln = line_number_at(text, m.start())
                if ln not in added_lines:
                    continue  # 这是旧路由，不强制
                # 2) 装饰器行 / 上一行 / def 行（含注释跨行情况）有无豁免注释
                line_idx = stripped[: m.start()].count("\n")
                found_allow = False
                for offset in (-1, 0, 1, 2):
                    check_idx = line_idx + offset
                    if 0 <= check_idx < len(lines_raw) and self._ALLOW_HINT.search(
                        lines_raw[check_idx]
                    ):
                        found_allow = True
                        break
                if found_allow:
                    continue
                # 3) 路由函数体内部是否出现 pydantic 痕迹
                if self._route_function_has_pydantic(
                    stripped, (m.start(), m.end())
                ):
                    continue
                # 4) 紧邻下方 3 行内（紧跟装饰器/函数定义）出现 pydantic 痕迹
                #    也放行（用于处理"路由函数被 pass / 仅调用 validate() "
                #    这种紧凑合法布局）
                if self._file_has_pydantic(stripped, ln, window=3):
                    continue
                snippet = line_snippet(text, m.start())
                violations.append(
                    Violation(rel, ln, snippet, extra=f"route={path}")
                )
        return violations


# ---------------------------------------------------------------------------
# A9：新增业务函数必须在 tests/ 至少有 1 个失败测试
# ---------------------------------------------------------------------------

class RuleA9NewFuncMustTest(Rule):
    """新增业务函数必须在 ``tests/`` 至少 1 个对应测试。

    这是一条"新增代码生效"规则：仅检查 git staged 中**新增**的 def，避免对存量
    函数一次性报几百条违规。

    强制要求（满足任一即可）：
    - tests/ 下存在 ``test_<func_name>.py`` 或 ``test_<module>_<func_name>.py``
      包含 ``test_<func_name>`` 形式的测试函数。
    - 同文件新增行中有 ``def test_<name>`` 这种 pytest 函数。
    - 新增行包含 ``# no-test:reason=...`` 豁免注释。

    排除范围（不算"业务函数"，不强制测试）：
    - 单下划线开头 ``_xxx``（内部 helper）
    - ``test_xxx``（本来就是测试）
    - dunder ``__xxx__``（魔术方法）
    - 顶层 ``main()`` 入口
    - 包含 ``@app.route`` 的路由函数（按 A2 走，不重复强制）
    - 包含 ``@property`` / ``@staticmethod`` / ``@classmethod`` 的属性/类方法
    """

    name = "a9"
    description = "新增业务函数必须在 tests/ 至少有 1 个失败测试"
    enabled = True
    scan_paths = ("app",)
    exclude_paths = ("app/ai", "app/migrations")
    extensions = (".py",)

    # 匹配 ``def function_name(``，行首可有空白。
    # 注意：前导空白用 [ \t]* 而非 \s*，否则 \s* 会跨行匹配到 def 之前的空行，
    # 导致 m.start() 指向空行、行号偏移、no-test 豁免注释检测失效。
    _DEF = re.compile(r"^[ \t]*def\s+([A-Za-z_]\w*)\s*\(", re.MULTILINE)
    _ALLOW_HINT = re.compile(r"#\s*no-test\s*:\s*reason\s*=", re.IGNORECASE)
    _ROUTE_DECORATOR = re.compile(r"@app\.route\b")

    # 排除的函数名前缀 / 模式
    _EXCLUDED_PREFIXES = ("_",)  # 以单下划线开头一律豁免
    _EXCLUDED_NAMES = {"main", "setUp", "tearDown", "setUpClass", "tearDownClass"}

    def _is_excluded(self, name: str) -> bool:
        if name.startswith(self._EXCLUDED_PREFIXES):
            return True
        if name.startswith("test_"):
            return True  # 测试函数本身不需要测试
        if name.startswith("__") and name.endswith("__"):
            return True
        if name in self._EXCLUDED_NAMES:
            return True
        return False

    def _function_has_test(self, name: str, text: str) -> bool:
        """同文件新增行中是否已包含 ``def test_<name>`` 或测试同名。"""
        return bool(
            re.search(
                rf"^\s*def\s+test_{re.escape(name)}\s*\(", text, re.MULTILINE
            )
        )

    def _tests_dir_has_test(self, name: str, tests_dir: Path) -> bool:
        """tests/ 下是否有 test_<name>.py 或包含 test_<name> 函数。"""
        if _STAGED_SCAN_ACTIVE:
            return (f"tests/test_{name}.py" in _STAGED_TEST_PATHS
                    or f"tests/test_app_{name}.py" in _STAGED_TEST_PATHS
                    or name in self._staged_test_names)
        if hasattr(self, '_worktree_test_names'):
            return (f"tests/test_{name}.py" in self._worktree_test_paths
                    or f"tests/test_app_{name}.py" in self._worktree_test_paths
                    or name in self._worktree_test_names)
        if not tests_dir.exists():
            return False
        # 1) 命名匹配的文件
        for fname in (f"test_{name}.py", f"test_app_{name}.py"):
            if (tests_dir / fname).exists():
                return True
        # 2) 任意文件含 test_<name>
        for p in tests_dir.rglob("*.py"):
            try:
                txt = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if re.search(rf"\bdef\s+test_{re.escape(name)}\s*\(", txt):
                return True
        return False

    def scan(self, files: Sequence[Path], repo_root: Path) -> List[Violation]:
        violations: List[Violation] = []
        tests_dir = repo_root / "tests"
        if _STAGED_SCAN_ACTIVE:
            self._staged_test_names = set()
            for path in _STAGED_TEST_PATHS:
                txt = _read_index_text(repo_root, repo_root / path)
                self._staged_test_names.update(re.findall(
                    r"\bdef\s+test_([A-Za-z_]\w*)\s*\(", txt))
        else:
            # Snapshot worktree test names once per scan. Full A9 used to reread
            # every test for each unmatched function and could time out on Windows.
            self._worktree_test_names = set()
            self._worktree_test_paths = set()
            if tests_dir.exists():
                for path in tests_dir.rglob("*.py"):
                    self._worktree_test_paths.add(path.relative_to(repo_root).as_posix())
                    try:
                        txt = path.read_text(encoding="utf-8", errors="replace")
                    except OSError:
                        continue
                    self._worktree_test_names.update(re.findall(
                        r"\bdef\s+test_([A-Za-z_]\w*)\s*\(", txt))
        for f in files:
            rel = str(f.relative_to(repo_root)).replace("\\", "/")
            if rel.startswith("app/ai/"):
                continue
            # 1) 必须处于 staged 新增行集合
            added_lines = get_staged_added_lines(repo_root, f)
            if not added_lines:
                continue
            try:
                text = _read_rule_text(repo_root, f)
            except OSError:
                continue
            stripped = strip_py_comments(text)
            # 注释行号检查用 text 原始字符串（strip_py_comments 把 # 替换为空格）
            lines_raw = text.split("\n")
            lines = stripped.split("\n")

            # 路由装饰器所在行集合（用于排除路由函数）
            route_line_nos: Set[int] = set()
            for m in self._ROUTE_DECORATOR.finditer(stripped):
                route_line_nos.add(line_number_at(text, m.start()))

            for m in self._DEF.finditer(stripped):
                name = m.group(1)
                if self._is_excluded(name):
                    continue
                ln = line_number_at(text, m.start())
                if ln not in added_lines:
                    continue
                # 排除路由函数（@app.route 装饰器与 def 之间可叠多层装饰器，
                # 如 @app.route + @require_role + @login_required + def 共跨 3 行；
                # 窗口放宽到 6 行，避免误报路由函数需单独测试）
                if any(ln - 6 <= rl <= ln for rl in route_line_nos):
                    continue
                # 排除属性/类方法
                if ln >= 2 and re.search(
                    r"@property|@staticmethod|@classmethod", lines[ln - 2]
                ):
                    continue
                # 同行 / 上一行 / 上两行（覆盖"def 行上一行是装饰器"情况）豁免注释
                found_allow = False
                for offset in (-2, -1, 0):
                    check_idx = ln - 1 + offset  # ln 是 1-indexed
                    if 0 <= check_idx < len(lines_raw) and self._ALLOW_HINT.search(
                        lines_raw[check_idx]
                    ):
                        found_allow = True
                        break
                if found_allow:
                    continue
                # 命中条件：同文件已有 test_<name> 或 tests/ 目录已有对应测试
                if self._function_has_test(name, stripped):
                    continue
                if self._tests_dir_has_test(name, tests_dir):
                    continue
                snippet = line_snippet(text, m.start())
                violations.append(
                    Violation(rel, ln, snippet, extra=f"def {name}()")
                )
        return violations


# ---------------------------------------------------------------------------
# A10：app/app.py 禁止新增 @app.route 路由（防 app.py 重新膨胀）
# ---------------------------------------------------------------------------

class RuleA10NoNewRouteInApp(Rule):
    """禁止在 ``app/app.py`` 新增 ``@app.route`` 路由。

    这是一条"新增代码生效"规则：仅检查 git staged 中 ``app/app.py`` **新增**的
    ``@app.route(...)`` 装饰器，强制新增路由走 ``app/routes/`` 独立模块
    （register-on-app 模式），防止 app.py 重新膨胀；存量路由不强制。

    豁免（任一命中即放行）：
    - 装饰器行 / 上一行 / 下一行出现 ``# route-in-app:reason=...`` 豁免注释
      （用于确有必要留在 app.py 的极少数路由，如启动期注册的特殊端点）。

    为什么强制走 routes/：
    - app.py 曾达约 3.6 万行，已按业务域拆到 ``app/routes/`` 38 个模块。
    - 若新路由直接写回 app.py，单文件膨胀风险会复发，可维护性下滑。
    - routes/ 模块 + register-on-app 模式完全不改变 endpoint 名 / URL，
      与 app.py 内既有 url_for 引用兼容。
    """

    name = "a10"
    description = "app.py 禁止新增 @app.route 路由（强制走 app/routes/）"
    enabled = True
    scan_paths = ("app",)
    exclude_paths = ()
    extensions = (".py",)

    # 匹配 ``@app.route(`` 装饰器（不限 methods，GET/POST 等一律强制走 routes/）
    _ROUTE = re.compile(r"@app\.route\s*\(")

    # 豁免注释: # route-in-app:reason=...
    _ALLOW_HINT = re.compile(r"#\s*route-in-app\s*:\s*reason\s*=", re.IGNORECASE)

    def scan(self, files: Sequence[Path], repo_root: Path) -> List[Violation]:
        violations: List[Violation] = []
        for f in files:
            rel = str(f.relative_to(repo_root)).replace("\\", "/")
            # 仅针对 app 主文件 app.py；其他文件（models/、routes/ 等）不适用
            if rel != "app/app.py":
                continue
            try:
                text = _read_rule_text(repo_root, f)
            except OSError:
                continue
            # 仅对 git staged 的新增行强制（存量路由不报）
            added_lines = get_staged_added_lines(repo_root, f)
            if _STAGED_SCAN_ACTIVE and rel == "app/app.py" and rel in _STAGED_RENAMES:
                added_lines = set(range(1, text.count("\n") + 2))
            if not added_lines:
                continue
            stripped = strip_py_comments(text)
            lines_raw = text.split("\n")
            for m in self._ROUTE.finditer(stripped):
                ln = line_number_at(text, m.start())
                if ln not in added_lines:
                    continue  # 存量路由不强制
                # 装饰器行 / 上一行 / 下一行（含注释跨行）有无豁免注释
                line_idx = stripped[: m.start()].count("\n")
                found_allow = False
                for offset in (-1, 0, 1):
                    check_idx = line_idx + offset
                    if 0 <= check_idx < len(lines_raw) and self._ALLOW_HINT.search(
                        lines_raw[check_idx]
                    ):
                        found_allow = True
                        break
                if found_allow:
                    continue
                snippet = line_snippet(text, m.start())
                violations.append(
                    Violation(
                        rel,
                        ln,
                        snippet,
                        extra="app.py 新增路由，请移入 app/routes/ 模块",
                    )
                )
        return violations


class RuleA11NoRawGlobalStockCheck(Rule):
    """禁止业务代码裸用 ``material.stock``（总账）做**库存校验**。

    这是一条"新增代码生效"规则：默认仅检查 git staged 中**新增**的违规行，
    不对存量代码一次性报错（存量用 ``_BASELINE_ALLOW`` 豁免）。
    传 ``--full-a11`` 时切换为**全量模式**：不过滤 staged 新增行，对全部行生效
    （P0-1 存量清零后的 CI 硬门禁用，2026-09-20 新增）。

    ## 为什么有这条规则

    系统里"库存"有三个口径（详见 INVENTORY_TRUTH.md）：

    - ``material.stock``            —— 全系统合计（总账）
    - ``location_inventory.quantity`` —— 仓库 × 库位（库位账）
    - ``stock_transaction.quantity``  —— 流水净额（事实来源）

    业务校验（够不够扣）**必须**用仓库级口径 ``get_warehouse_stock_quantities()``，
    否则多仓库下会把"A仓+B仓合计"当成"A仓可用"，导致：
    - 用 B 仓库存掩护 A 仓超发（``BUG-2026-08-16-009`` 语义）
    - 盘点算出错误的盘盈盘亏并生成错误调整单（``BUG-2026-09-02-001``）
    - 同一根因在 native_api / Excel导入 / mobile / Android 四处复发
      （``BUG-2026-09-02-001`` / ``09-03-001`` / ``09-03-002`` / ``09-03-004``）

    这条规则是 AGENTS.md R6「同根因必须排查所有消费点」的**机械化版本**：
    把"靠人记住去查"变成"工具不让写"。

    ## 判定口径（只抓"校验"，放过"展示"）

    仅当 ``material.stock``（含 ``mat.stock`` / ``item.material.stock`` 等）
    出现在**校验语境**时报违规：

    1. 与比较运算符同现：``<`` / ``>`` / ``<=`` / ``>=`` / ``==`` / ``!=``
    2. 作为 ``is_stock_sufficient(`` / ``check_stock_sufficient(`` 的实参
    3. 赋值给名为 ``*_stock`` / ``*_qty`` / ``*_quantity`` 的局部变量后用于比较

    以下属于**展示用途**，不报：
    - ``'stock': material.stock or 0``（序列化输出）
    - f-string 里的 ``{material.stock:.0f}``（报表文案）
    - 排序 / 聚合（``Material.stock.desc()``、``func.sum(Material.stock)``）

    ## 豁免

    - 行内或上一行出现 ``# stock-truth:reason=<说明>`` 注释。
    - 位于 ``_BASELINE_ALLOW`` 白名单中的存量行（行号 + 文件）。
    - ``app/utils.py`` 是库存工具模块本身，整体豁免。
    """

    name = "a11"
    description = "禁止裸用 material.stock（总账）做库存校验（改用仓库级口径）"
    enabled = True
    scan_paths = ("app",)
    exclude_paths = ("app/tests", "app/android-native-wms")
    extensions = (".py",)

    # 全量模式开关：True 时不过滤 staged 新增行，对存量同样生效（CI 硬门禁用，
    # 由 CLI ``--full-a11`` 置位；默认 False 保持 pre-commit"新增行生效"行为）。
    full_scan: bool = False

    # 匹配 material.stock / mat.stock / item.material.stock / m.stock ...
    _STOCK_REF = re.compile(
        r"\b(?:[A-Za-z_][A-Za-z0-9_]*\.)*"
        r"(?:material|mat|m|item\.material)\.stock\b"
        r"|\b[A-Za-z_][A-Za-z0-9_]*\.material\.stock\b"
    )

    # 比较 / 充分性判定语境
    _COMPARE_CTX = re.compile(r"[<>]=?|==|!=")
    _SUFFICIENT_CALL = re.compile(r"\b(?:is|check)_stock_sufficient\s*\(")

    # 豁免注释: # stock-truth:reason=...
    _ALLOW_HINT = re.compile(r"#\s*stock-truth\s*:\s*reason\s*=", re.IGNORECASE)

    # 存量白名单：文件 -> 行号集合（当前基线，新增代码不应落入此集合）
    _BASELINE_ALLOW: Dict[str, Set[int]] = {}

    def _is_check_context(self, stripped_text: str, pos: int, line_start: int) -> bool:
        """判断 pos 处的 material.stock 是否处于校验语境。"""
        line_end = stripped_text.find("\n", pos)
        if line_end == -1:
            line_end = len(stripped_text)
        line = stripped_text[line_start:line_end]

        # 1) 同一行有比较运算符
        if self._COMPARE_CTX.search(line):
            return True
        # 2) 同一行是 is_stock_sufficient(...) / check_stock_sufficient(...)
        if self._SUFFICIENT_CALL.search(line):
            return True
        # 3) 跨行：往上回溯 2 行看是否处于 if / assert / return 校验块
        pre_start = max(0, pos - 400)
        pre = stripped_text[pre_start:pos]
        pre_tail = pre.split("\n")[-3:]
        for pl in pre_tail:
            if self._COMPARE_CTX.search(pl) or self._SUFFICIENT_CALL.search(pl):
                return True
        # 4) 间接场景：赋值给局部变量后，在后续行用该变量做比较。
        #    这是存量代码最常见的写法（requisition.py:188、transfer.py:186、
        #    subcontract.py:320 等均为此形态）。若不做这一层追踪，
        #    规则会漏掉绝大多数真实违规，形同虚设。
        assign_m = re.search(
            r"([A-Za-z_][A-Za-z0-9_]*)\s*=\s*[^\n]*$", line
        )
        if assign_m:
            var = assign_m.group(1)
            # 往下方看 6 行内是否有该变量的比较
            after = stripped_text[line_end + 1: line_end + 600]
            for fl in after.split("\n")[:6]:
                if re.search(
                    rf"\b{re.escape(var)}\b\s*(?:[<>]=?|==|!=)", fl
                ) or self._SUFFICIENT_CALL.search(fl):
                    return True
        return False

    def scan(self, files: Sequence[Path], repo_root: Path) -> List[Violation]:
        violations: List[Violation] = []
        for f in files:
            rel = str(f.relative_to(repo_root)).replace("\\", "/")
            # app/utils.py 是库存工具模块本身（normalize_stock_quantity 等定义处）
            if rel == "app/utils.py":
                continue
            try:
                text = _read_rule_text(repo_root, f)
            except OSError:
                continue
            if self.full_scan:
                added_lines = None  # None = 全量模式：不过滤 staged 新增行
            else:
                added_lines = get_staged_added_lines(repo_root, f)
                if not added_lines:
                    continue
            baseline = self._BASELINE_ALLOW.get(rel, set())
            stripped = strip_py_comments(text)
            lines_raw = text.split("\n")
            for m in self._STOCK_REF.finditer(stripped):
                ln = line_number_at(text, m.start())
                if added_lines is not None and ln not in added_lines:
                    continue  # 存量行不强制（默认模式）
                if ln in baseline:
                    continue  # 已登记白名单
                line_idx = stripped[: m.start()].count("\n")
                # 豁免注释：本行 / 上一行
                found_allow = False
                for offset in (0, -1):
                    check_idx = line_idx + offset
                    if 0 <= check_idx < len(lines_raw) and self._ALLOW_HINT.search(
                        lines_raw[check_idx]
                    ):
                        found_allow = True
                        break
                if found_allow:
                    continue
                line_start = text.rfind("\n", 0, m.start()) + 1
                if not self._is_check_context(stripped, m.start(), line_start):
                    continue  # 展示用途，放过
                snippet = line_snippet(text, m.start())
                violations.append(
                    Violation(
                        rel,
                        ln,
                        snippet,
                        extra="库存校验应用仓库级口径 get_warehouse_stock_quantities()",
                    )
                )
        return violations


# ---------------------------------------------------------------------------
# A12：测试文件顶层禁止裸 app context .push()（R7 机械化，2026-09-19 新增）
# ---------------------------------------------------------------------------

class RuleA12NoTopLevelCtxPush(Rule):
    """测试文件模块顶层禁止裸调用 app context ``.push()`` / ``.pop()``。

    R7（DEVELOPMENT_RULES §七，实证：全量 pytest 81~221 项顺序依赖假失败）：
    pytest 先收集（import）全部模块、再执行。测试文件模块顶层写
    ``_ctx = app.app_context(); _ctx.push()`` 会在收集期把所有模块的 ctx 全部
    压栈，执行时再各自 pop 会把栈弹乱，残留 ctx 导致后续模块的请求内事务/
    系统设置读取异常，全量失败项随顺序漂移。

    合规写法：顶层只保留 ``_ctx = app.app_context()``，push/pop 包在模块级
    autouse fixture 内（函数体内必然有缩进）。因此本规则只抓「列 0（无缩进）
    的 ctx/context 变量 .push()/.pop() 调用」；有缩进的同名调用必在函数/fixture
    内，属合规，不误报。行尾加 ``# allow-ctx-push`` 注释可豁免（极少数确有必要）。
    """

    name = "a12"
    description = "测试文件顶层禁止裸 app context .push()/.pop()（R7）"
    enabled = True
    scan_paths = ("tests",)
    exclude_paths = ()
    extensions = (".py",)

    # ctx/context 变量（含 _ctx / app_ctx / _context 等）的 .push()/.pop() 调用
    _PATTERN = re.compile(r"\b\w*(?:ctx|context)\w*\.(?:push|pop)\s*\(", re.IGNORECASE)
    _ALLOW_HINT = re.compile(r"#\s*allow-ctx-push\b", re.IGNORECASE)

    def scan(self, files: Sequence[Path], repo_root: Path) -> List[Violation]:
        violations: List[Violation] = []
        for f in files:
            rel = str(f.relative_to(repo_root)).replace("\\", "/")
            try:
                text = (_read_index_text(repo_root, f) if _STAGED_SCAN_ACTIVE
                        else f.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                continue
            in_dq = False  # 三双引号（\"\"\"）字符串块内
            in_sq = False  # 三单引号（\'\'\'）字符串块内
            for ln, raw_line in enumerate(text.split("\n"), start=1):
                # 三引号字符串状态：同一行内成对出现=单行字符串，净效果为 0。
                # 嵌入的子进程脚本（如 CHILD = r\"\"\"...\"\"\"）里的 push 不是 pytest
                # 收集的测试模块顶层代码，必须跳过，避免误报。
                inside = in_dq or in_sq
                if raw_line.count('"""') % 2 == 1:
                    in_dq = not in_dq
                if raw_line.count("'''") % 2 == 1:
                    in_sq = not in_sq
                if inside:
                    continue
                # 空行 / 缩进行跳过：缩进的 .push()/.pop() 必在函数或 fixture 内（合规）
                if not raw_line or raw_line[:1].isspace():
                    continue
                # 列 0 注释行跳过
                if raw_line.startswith("#"):
                    continue
                if not self._PATTERN.search(raw_line):
                    continue
                if self._ALLOW_HINT.search(raw_line):
                    continue
                violations.append(Violation(rel, ln, raw_line.strip()[:120]))
        return violations


# ---------------------------------------------------------------------------
# A13：台账新增 BUG 条目必须含「生效确认」字段（R3 机械化）
# ---------------------------------------------------------------------------

class RuleA13BaselineEffectConfirmation(Rule):
    """``WMS_BUG_BASELINE.md`` 及其分片（docs/ledger/bugs/）新增条目必须含「生效确认」字段。

    R3（修复→生效无确认回路，台账 23+ 条「改了没重启/没装新包」）的机械化：
    「生效条件」只写"重启生效"不够，登记时必须强制填「生效确认」（确认人/
    时间/核对方式，允许先写「待确认」占位，但字段不得缺席）。

    与 A8/A9/A10/A11 同为"新增代码生效"规则：仅检查 git staged 新增行里
    出现的条目头（``### BUG-…`` 等），要求该条目块内（至下一个同级标题
    或文件尾）含「生效确认」字样；编辑存量条目、计数行不触发。
    F4.4 拆分后 BUG 详情小节登记到 ``docs/ledger/bugs/entries-*.md``，
    本规则同步覆盖该目录下全部分片。
    """

    name = "a13"
    description = "台账新增 BUG 条目必须含「生效确认」字段（R3）"
    enabled = True
    scan_paths = ("WMS_BUG_BASELINE.md", "docs/ledger/bugs")
    exclude_paths = ()
    extensions = (".md",)

    # BUG-2026-10-17-011-F07：原实现只认 ### 标题，台账里 12/74 条用 ## 绕过。
    _ENTRY_HEAD = re.compile(
        r"^#{2,4}\s+(?:BUG|WECOM|INV|PUR|SALES|SYS|AUDIT)-")

    _LEDGER_TARGETS = ("WMS_BUG_BASELINE.md", "docs/ledger/bugs/")

    def scan(self, files: Sequence[Path], repo_root: Path) -> List[Violation]:
        violations: List[Violation] = []
        for f in files:
            rel = str(f.relative_to(repo_root)).replace("\\", "/")
            if rel != "WMS_BUG_BASELINE.md" and not rel.startswith("docs/ledger/bugs/"):
                continue
            added_lines = get_staged_added_lines(repo_root, f)
            if not added_lines:
                continue
            try:
                text = (_read_index_text(repo_root, f) if _STAGED_SCAN_ACTIVE
                        else f.read_text(encoding="utf-8", errors="replace"))
                lines = text.split("\n")
            except OSError:
                continue
            for ln in sorted(added_lines):
                if ln > len(lines):
                    continue
                if not self._ENTRY_HEAD.match(lines[ln - 1]):
                    continue
                # 条目块：条目头至下一个任何级别标题（##/###/####）或文件尾。
                block_end = len(lines)
                for j in range(ln, len(lines)):
                    if re.match(r"^#{2,4}\s", lines[j]):
                        block_end = j
                        break
                block = "\n".join(lines[ln - 1:block_end])
                if "生效确认" not in block:
                    violations.append(Violation(rel, ln, lines[ln - 1].strip()[:120]))
        return violations


# ---------------------------------------------------------------------------
# A14：生产硬门禁消费点必须显式 opt-in（R6 机械化）
# ---------------------------------------------------------------------------

class RuleA14ProductionGateConsumerOptIn(Rule):
    """CI/验证脚本（以 production 导入 app 或启服务）必须显式放行生产硬门禁。

    R6（同根因必须排查所有消费点）的机械化，实证 BUG-2026-09-20-004：
    BUG-2026-09-19-003 引入 ``validate_production_security_config`` 生产硬门禁
    （未显式放行时 ``raise RuntimeError`` 拒绝导入/启动）后，只给
    ``tests/conftest.py`` 补了 ``WMS_ALLOW_INSECURE_COOKIE=1``，漏排查
    ``scripts/`` 下同样以 production 导入 app 的消费点，直接导致
    ``WMS CI`` 与 ``WMS AI Verification`` 在 main 上变红。

    规则：``scripts/`` 下**本次改动引入** app 引用（``from app import app`` /
    ``import app``）且未切到 testing 环境的脚本，必须显式设置
    ``WMS_ALLOW_INSECURE_COOKIE``（与 conftest 同口径），否则 pre-commit 拦截。

    判定粒度（与 A8-A11 同为"新增代码生效"）：只看 **staged 新增行里是否出现
    app 引用**，而非"文件被改过就整份合规"——否则改一行空行也会把存量
    （历史上已合规或已豁免的）脚本判违规，误报不可接受。
    行尾 ``# allow-no-optin`` 可豁免（用于确实不触达该门禁的脚本）。
    """

    name = "a14"
    description = "CI 脚本以 production 导入 app 必须显式放行生产硬门禁（R6）"
    enabled = True
    scan_paths = ("scripts/",)
    exclude_paths = ()
    extensions = (".py",)

    # 该门禁的 opt-in 环境变量名（未来新增生产硬门禁时在此追加）
    _GATE_OPTIN_VARS = ("WMS_ALLOW_INSECURE_COOKIE",)

    # 单行内是否出现 app 引用（用于判定 staged 新增行）
    _IMPORTS_APP_LINE = re.compile(
        r"^\s*(?:from\s+app\s+import\s+app|import\s+app)\b")
    _USES_TESTING = re.compile(
        r"""['"]?FLASK_ENV['"]?\s*[\]:]*\s*[=:]\s*['"]testing"""
        r"""|TestingConfig""", re.IGNORECASE)
    _ALLOW_HINT = re.compile(r"#\s*allow-no-optin\b", re.IGNORECASE)

    def scan(self, files: Sequence[Path], repo_root: Path) -> List[Violation]:
        violations: List[Violation] = []
        for f in files:
            rel = str(f.relative_to(repo_root)).replace("\\", "/")
            if not rel.startswith("scripts/") or not rel.endswith(".py"):
                continue
            added_lines = get_staged_added_lines(repo_root, f)
            if not added_lines:
                continue
            try:
                lines = _read_rule_text(repo_root, f).split("\n")
            except OSError:
                continue
            # 判定粒度：只看 staged 新增行里是否引入 app 引用。
            # 这样"改空行/改注释"不会把存量脚本判违规（避免误报）。
            hit_line = None
            for ln in sorted(added_lines):
                if ln <= len(lines) and self._IMPORTS_APP_LINE.match(lines[ln - 1]):
                    hit_line = ln
                    break
            if hit_line is None:
                continue
            text = "\n".join(lines)
            if self._ALLOW_HINT.search(text):
                continue
            if self._USES_TESTING.search(text):
                continue  # 切到 testing 环境不走生产门禁
            if any(v in text for v in self._GATE_OPTIN_VARS):
                continue
            violations.append(Violation(
                rel, hit_line,
                f"新增行引入 app 引用（{lines[hit_line - 1].strip()[:60]}）但脚本未显式设置 "
                f"{self._GATE_OPTIN_VARS[0]}=1（生产硬门禁将拒绝导入，参见 BUG-2026-09-20-004）"))
        return violations


# ---------------------------------------------------------------------------
# 规则注册表
# ---------------------------------------------------------------------------

RULES: Dict[str, Rule] = {
    "a1": RuleA1FormCsrf(),
    "a2": RuleA2PostRouteCsrf(),
    "a3": RuleA3NoConsoleLog(),
    "a4": RuleA4NoDebuggerAlert(),
    "a5": RuleA5NoEvalFunction(),
    "a6": RuleA6NoPrint(),
    "a7": RuleA7NoSqlConcat(),
    "a8": RuleA8NewRoutePydantic(),
    "a9": RuleA9NewFuncMustTest(),
    "a10": RuleA10NoNewRouteInApp(),
    "a11": RuleA11NoRawGlobalStockCheck(),
    "a12": RuleA12NoTopLevelCtxPush(),
    "a13": RuleA13BaselineEffectConfirmation(),
    "a14": RuleA14ProductionGateConsumerOptIn(),
}

RULE_DISPLAY_ORDER: Tuple[str, ...] = (
    "a1", "a2", "a3", "a4", "a5", "a6", "a7", "a8", "a9", "a10", "a11", "a12", "a13", "a14",
)


# ---------------------------------------------------------------------------
# Git staged 文件收集
# ---------------------------------------------------------------------------

def get_staged_files(repo_root: Path) -> List[Path]:
    """获取 git staged 的文件路径（相对 repo_root）。"""
    try:
        result = subprocess.run(
            ["git", "diff", "--cached", "--name-only", "--diff-filter=ACMRTU", "--find-renames", "-z"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="strict",
            check=False,
        )
    except (OSError, UnicodeError) as exc:
        raise RuntimeError("无法读取暂存文件列表") from exc
    if result.returncode != 0:
        raise RuntimeError("无法读取暂存文件列表")
    files: List[Path] = []
    for line in result.stdout.split("\0"):
        if not line:
            continue
        p = repo_root / line
        files.append(p)
    return files


def filter_staged_to_rule(
    staged: Sequence[Path], rule: Rule, repo_root: Path
) -> List[Path]:
    """只保留属于某条规则扫描范围 + extensions 的 staged 文件。"""
    out: List[Path] = []
    for f in staged:
        rel = str(f.relative_to(repo_root)).replace("\\", "/")
        in_scope = False
        for sp in rule.scan_paths:
            sp_norm = sp.rstrip("/")
            if rel == sp_norm or rel.startswith(sp_norm + "/"):
                in_scope = True
                break
        if not in_scope:
            continue
        if rule.extensions and f.suffix not in rule.extensions:
            continue
        if any(rel.startswith(ex) for ex in rule.exclude_paths):
            continue
        out.append(f)
    return out


# ---------------------------------------------------------------------------
# 输出格式化
# ---------------------------------------------------------------------------

def format_report(
    results: Dict[str, List[Violation]],
    files_scanned: Dict[str, int],
    verbose: bool,
) -> str:
    """把违规结果格式化为人类可读的字符串。"""
    lines: List[str] = []
    total = 0
    for rid in RULE_DISPLAY_ORDER:
        if rid not in results:
            continue
        v = results[rid]
        rule = RULES[rid]
        if not v:
            if verbose:
                lines.append(
                    f"[{rid.upper()}] {_glyph('✓', '[OK]')} 通过  ({rule.description})  "
                    f"扫描 {files_scanned.get(rid, 0)} 个文件"
                )
            continue
        lines.append(f"[{rid.upper()}] {rule.description} ({len(v)} 处)")
        for vio in v:
            lines.append(f"  {vio}")
        total += len(v)
    lines.append("─" * 64)
    active_with_violation = sum(1 for rid, vs in results.items() if vs)
    lines.append(f"总计 {total} 处违规，分布于 {active_with_violation} 条规则")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

HELP_TEXT = """\
WMS 防 BUG 多规则静态检查器（14 条规则）

用法：
  python3 scripts/lint_wms_rules.py                  跑所有规则
  python3 scripts/lint_wms_rules.py --rule a1        只跑 A1
  python3 scripts/lint_wms_rules.py --rule a1,a2     跑 A1 和 A2
  python3 scripts/lint_wms_rules.py --list           列出所有规则
  python3 scripts/lint_wms_rules.py --staged         只扫描 git staged 文件（pre-commit 用）
  python3 scripts/lint_wms_rules.py --rule a11 --full-a11   A11 全量扫描（CI 硬门禁用）
  python3 scripts/lint_wms_rules.py --verbose        详细输出（每条规则的扫描文件数）

退出码：0 = 通过，1 = 有违规，2 = 参数错误。
"""


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="lint_wms_rules.py",
        description=HELP_TEXT,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--rule",
        type=str,
        default="",
        help="只跑指定规则（逗号分隔），如 --rule a1,a3",
    )
    parser.add_argument(
        "--list",
        action="store_true",
        help="列出所有规则及说明，然后退出",
    )
    parser.add_argument(
        "--staged",
        action="store_true",
        help="只扫描 git staged 的文件（pre-commit 用）",
    )
    parser.add_argument(
        "--full-a11",
        action="store_true",
        help="A11 全量扫描：不过滤 staged 新增行，存量代码同样强制（CI 硬门禁用）",
    )
    parser.add_argument(
        "--full",
        action="store_true",
        help=(
            "全量扫描：把所有『仅对 staged 新增行生效』的规则（A8/A9/A10/A13/A14）"
            "切到全量模式。CI 是全新 checkout、没有任何 staged 文件，不加本开关这五条"
            "规则在 CI 里形同虚设（BUG-2026-09-25-005）"
        ),
    )
    parser.add_argument(
        "--full-gate",
        action="store_true",
        help=(
            "棘轮门禁（CI 用，需与 --full 同用）：把 A8/A9/A10/A13/A14 的全量违规数"
            "与 scripts/lint_full_scan_baseline.json 比对，只允许减少、不允许增加。"
            "任何新增违规使退出码为 1 并打印具体文件行号；存量下降也会提示可收紧基线。"
        ),
    )
    parser.add_argument(
        "--update-full-baseline",
        action="store_true",
        help="（人工复核后使用）把当前全量违规数写回 scripts/lint_full_scan_baseline.json",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="详细输出（每条规则的扫描文件数 + 通过规则也显示）",
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=REPO_ROOT,
        help="仓库根目录（默认取脚本所在目录的上一级）",
    )
    return parser.parse_args(argv)


# 棘轮门禁覆盖的规则（即"原本只在 staged 上生效"的那五条）。
# A11 有独立的 --full-a11 且存量已清零，不走本机制。
_FULL_GATE_RULES: Tuple[str, ...] = ("a8", "a9", "a10", "a13", "a14")
_FULL_BASELINE_REL = "scripts/lint_full_scan_baseline.json"

# F4.3 季度棘轮 SLA：基线文件里的 _ratchet 块声明"每过一个季度，
# 各规则允许上限至少再降 reduction_pct%"。存量快照因此不会长期停在
# 一个固定数字上——每季度自动收紧，直到清零。
_RATCHET_DEFAULT_PCT = 10


def _quarter_start(d: date) -> date:
    """返回 d 所在季度的首日（Q1→01-01, Q2→04-01, Q3→07-01, Q4→10-01）。"""
    return date(d.year, ((d.month - 1) // 3) * 3 + 1, 1)


def _quarters_elapsed(established: date, today: date) -> int:
    """从 established 所在季度到 today 所在季度经过的整季度数（恒 ≥ 0）。"""
    s, t = _quarter_start(established), _quarter_start(today)
    return max(0, (t.year - s.year) * 4 + (t.month - s.month) // 3)


def _ratchet_target(baseline_count: int, quarters: int, pct: int) -> int:
    """季度下降目标 = baseline × (1 - pct/100)^quarters，向下取整。

    向下取整（而非 ceil）确保实际降幅 ≥ pct%：217 → 195（降 10.1%），
    若用 ceil 得 196（仅降 9.7%），不满足"至少 -10%"。
    quarters ≤ 0（基线刚建立当季）时目标等于基线，不收紧。
    """
    if quarters <= 0 or pct <= 0:
        return baseline_count
    factor = (100 - pct) / 100.0
    return int(baseline_count * (factor ** quarters))


def _load_ratchet_policy(repo_root: Path) -> Optional[Tuple[date, int]]:
    """读取基线文件的 _ratchet 块，返回 (established, reduction_pct)。

    块缺失 / 字段损坏时返回 None —— 此时退化为纯"只减不增"门禁，
    与 F4.3 之前的行为一致（既有测试与老基线文件不受影响）。
    """
    path = repo_root / _FULL_BASELINE_REL
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    block = raw.get("_ratchet")
    if not isinstance(block, dict):
        return None
    established = block.get("established")
    pct = block.get("reduction_pct", _RATCHET_DEFAULT_PCT)
    if not isinstance(established, str) or not isinstance(pct, int) or pct <= 0:
        return None
    try:
        est_date = date.fromisoformat(established)
    except ValueError:
        return None
    return est_date, pct


def _load_full_scan_baseline(repo_root: Path) -> Dict[str, int]:
    """读取全量扫描存量快照；文件缺失或损坏时返回空 dict（视作基线全 0）。"""
    path = repo_root / _FULL_BASELINE_REL
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    rules = raw.get("rules")
    if not isinstance(rules, dict):
        return {}
    out: Dict[str, int] = {}
    for rid, entry in rules.items():
        if isinstance(entry, dict) and isinstance(entry.get("count"), int):
            out[rid] = entry["count"]
    return out


def write_full_scan_baseline(repo_root: Path, counts: Dict[str, int]) -> None:
    """把当前全量违规数写回快照文件（保留既有说明性字段）。"""
    path = repo_root / _FULL_BASELINE_REL
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raw = {}
    except (OSError, ValueError):
        raw = {}
    rules = raw.get("rules")
    if not isinstance(rules, dict):
        rules = {}
    for rid in _FULL_GATE_RULES:
        if rid not in counts:
            continue
        entry = rules.get(rid)
        if not isinstance(entry, dict):
            entry = {"description": RULES[rid].description if rid in RULES else ""}
        entry["count"] = counts[rid]
        rules[rid] = entry
    raw["rules"] = rules
    # F4.3 季度棘轮：刷新基线时把起点重置为当前季度首日——当季不额外收紧，
    # 从下一季度起按 reduction_pct 自动下降，避免"刚更新就被卡住"。
    existing_ratchet = raw.get("_ratchet")
    if not isinstance(existing_ratchet, dict):
        existing_ratchet = {}
    raw["_ratchet"] = {
        "policy": "季度棘轮：每过一个季度，各规则允许上限至少再降 reduction_pct%",
        "established": _quarter_start(date.today()).isoformat(),
        "reduction_pct": existing_ratchet.get("reduction_pct", _RATCHET_DEFAULT_PCT),
        "note": "由 --update-full-baseline 自动重置为当前季度首日；当季不收紧，次季起自动下降",
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(raw, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def check_full_scan_baseline(
    repo_root: Path,
    results: Dict[str, List[Violation]],
    today: Optional[date] = None,
) -> int:
    """棘轮比对：存量违规不得增加，且不得高于季度下降目标。

    F4.3：允许上限 = min(基线值, 季度目标)。季度目标由基线文件 _ratchet 块
    声明（每季至少再降 reduction_pct%）。_ratchet 缺失时退化为纯"只减不增"。
    返回 0（通过）或 1（超限）。
    """
    baseline = _load_full_scan_baseline(repo_root)
    policy = _load_ratchet_policy(repo_root)
    if today is None:
        today = date.today()
    quarters = 0
    pct = 0
    if policy:
        established, pct = policy
        quarters = _quarters_elapsed(established, today)
    regressions: List[str] = []
    improvements: List[str] = []
    for rid in _FULL_GATE_RULES:
        current = len(results.get(rid, []))
        allowed = baseline.get(rid, 0)
        target = _ratchet_target(allowed, quarters, pct) if policy else allowed
        effective = min(allowed, target)
        if current > effective:
            if current > allowed:
                detail = f"新增 {current - allowed} 处"
            else:
                detail = f"超季度下降目标（基线 {allowed} → 目标 {target}）"
            regressions.append(
                f"  [{rid.upper()}] {current} 处 > 允许 {effective} 处（{detail}）"
            )
        elif current < effective:
            improvements.append(
                f"  [{rid.upper()}] {current} 处 < 允许 {effective} 处"
                f"（已消除 {effective - current} 处，建议收紧基线）"
            )
    print(_glyph("─", "-") * 64)
    print("全量棘轮门禁（--full-gate）：存量违规只减不增")
    if policy:
        print(
            f"  季度棘轮：建立于 {policy[0].isoformat()}，每季 -{pct}%，"
            f"已过 {quarters} 个季度"
        )
    print(_glyph("─", "-") * 64)
    if improvements:
        print("存量下降（正向）：")
        print("\n".join(improvements))
    if regressions:
        print(_glyph("✗", "[FAIL]") + " 新增违规（阻塞）：")
        print("\n".join(regressions))
        print("")
        print(f"新增了规则违规。请修掉上面的{sum(1 for _ in regressions)}条规则下的新增项。")
        print("如确有必要放宽，必须人工复核后用下面命令显式更新基线：")
        print("  python3 scripts/lint_wms_rules.py --full --update-full-baseline")
        return 1
    print(_glyph("✓", "[OK]") + " 通过：无新增违规")
    if improvements:
        print(f"提示：{len(improvements)} 条规则存量已下降，可将基线收紧为当前值。")
    return 0


def list_rules() -> int:
    print("WMS 防 BUG 规则清单：")
    for rid in RULE_DISPLAY_ORDER:
        r = RULES[rid]
        marker = _glyph("✓", "[OK]") if r.enabled else _glyph("✗", "[OFF]")
        print(f"  [{rid.upper()}] {marker} {r.description}")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    global _STAGED_SCAN_ACTIVE
    _configure_stdio()
    args = parse_args(argv)
    _STAGED_SCAN_ACTIVE = args.staged
    repo_root: Path = args.repo_root.resolve()

    if args.list:
        return list_rules()

    # --full-a11：把 A11 从"staged 新增行"模式切换为全量扫描（CI 硬门禁）
    if args.full_a11 or args.full:
        RULES["a11"].full_scan = True  # type: ignore[attr-defined]

    # --full（BUG-2026-09-25-005）：A8/A9/A10/A13/A14 五条规则都是"仅对 staged
    # 新增行生效"——它们内部一律先调 get_staged_added_lines()，拿不到 staged
    # 行就 `continue` 跳过整个文件。CI 是全新 checkout，git 索引里没有任何
    # staged 变更 → 这五条规则每次都在空集上扫描，永远 0 违规，等于从未在 CI
    # 生效过。修复方式不是给每条规则各加一个开关（容易漏、且未来新增同类规则
    # 会再犯），而是在 --full 时把模块级的 get_staged_added_lines 临时替换为
    # "返回文件全部行号"，使所有以它为判据的规则自动切到全量语义。
    #
    # 语义边界：全量扫描会把存量违规一并报出。因此本开关**只在 CI 里使用**；
    # 若某条规则存量未清零，CI 会立即亮红——这正是我们要的"让问题可见"，
    # 而不是继续静默跳过。
    if args.full:
        set_full_scan_for_staged_rules()

    # 决定要跑的规则
    if args.rule:
        wanted = [s.strip().lower() for s in args.rule.split(",") if s.strip()]
        for w in wanted:
            if w not in RULES:
                print(
                    f"{_glyph('✗', '[FAIL]')} 未知规则：{w}（可用：{','.join(RULE_DISPLAY_ORDER)}）",
                    file=sys.stderr,
                )
                return 2
    else:
        wanted = list(RULES.keys())

    # 决定要扫的文件范围
    staged_files: List[Path] = []
    if args.staged:
        staged_files = get_staged_files(repo_root)
        selected = {f for rid in wanted
                    for f in filter_staged_to_rule(staged_files, RULES[rid], repo_root)}
        _prime_staged_texts(repo_root, list(selected), "a9" in wanted)

    results: Dict[str, List[Violation]] = {}
    files_scanned: Dict[str, int] = {}

    for rid in wanted:
        rule = RULES[rid]
        if args.staged:
            files = filter_staged_to_rule(staged_files, rule, repo_root)
        else:
            files = rule.discover_files(repo_root)
        files_scanned[rid] = len(files)
        results[rid] = rule.scan(files, repo_root)

    # 输出报告
    report = format_report(results, files_scanned, args.verbose)
    print(report)

    # --update-full-baseline：把当前全量违规数写回快照文件，然后退出 0。
    # 只允许在人工复核后使用；CI 里绝不调用这个开关。
    if args.update_full_baseline:
        counts = {rid: len(v) for rid, v in results.items() if rid in _FULL_GATE_RULES}
        write_full_scan_baseline(repo_root, counts)
        print(f"{_glyph('✓', '[OK]')} 已更新 {_FULL_BASELINE_REL}：{counts}")
        return 0

    # --full-gate：棘轮门禁 —— 存量违规数不得增加，任何新增违规亮红。
    if args.full_gate:
        return check_full_scan_baseline(repo_root, results)

    # 退出码
    total = sum(len(v) for v in results.values())
    return 1 if total > 0 else 0


if __name__ == "__main__":
    sys.exit(main())
