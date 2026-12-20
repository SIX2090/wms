#!/usr/bin/env python3
"""检查 git core.hooksPath 是否指向仓库自带的 .githooks 目录。

设计目的：
  - 在 CI 上 clone 后立即跑一遍，验证 install-hooks.sh 的可重现性
  - CI 自身是 ephemeral 的，clone 出来没有 .git/config，所以本检查设为
    continue-on-error: true，仅作为"开发者本地指引"的可达性证明
  - 本地开发者手动跑：python3 scripts/check_hooks_installed.py

退出码：
  0 = 已正确设置 hooksPath
  1 = 未设置或设置错误（提示用户跑 install-hooks.sh）
  2 = 仓库根目录找不到（不在 git 仓库里）
"""
import os
import subprocess
import sys
from pathlib import Path

EXPECTED_HOOKS_SUFFIX = ".githooks"
REPO_ROOT = Path(__file__).resolve().parent.parent


def get_current_hooks_path():
    """读取 git config core.hooksPath，未设置返回 None。"""
    try:
        result = subprocess.run(
            ["git", "config", "--get", "core.hooksPath"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            encoding='utf-8',
            timeout=5,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return None
    if result.returncode != 0:
        return None
    value = result.stdout.strip()
    return value or None


def in_git_repo():
    """当前目录是否在 git 仓库内。"""
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            timeout=5,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return False
    return result.returncode == 0


def main():
    if not in_git_repo():
        print("✗ 不在 git 仓库内（找不到 .git）", file=sys.stderr)
        return 2

    githooks_dir = REPO_ROOT / ".githooks"
    if not githooks_dir.exists():
        print(f"✗ 仓库缺少 {githooks_dir}（本检查无意义）", file=sys.stderr)
        return 2

    current = get_current_hooks_path()
    if current is None:
        print("✗ core.hooksPath 未设置")
        print("  说明: 提交时不会跑 .githooks/pre-commit 的 14 条防 BUG 规则")
        print("  修复: bash .githooks/install-hooks.sh")
        return 1

    # Git resolves relative hook directories from the worktree root.
    if (REPO_ROOT / current).resolve() == githooks_dir.resolve():
        # install-hooks.sh chmods local files, which can conceal a lost Git mode.
        try:
            listing = subprocess.run(
                ['git', 'ls-files', '--stage', '--', '.githooks/pre-commit', '.githooks/pre-push'],
                cwd=REPO_ROOT, capture_output=True, text=True, timeout=5, check=True,
            )
        except (OSError, subprocess.SubprocessError):
            print("✗ 无法读取 Git 索引中的钩子模式")
            return 1
        entries = [line.split() for line in listing.stdout.splitlines()]
        executable = {entry[3] for entry in entries
                      if len(entry) == 4 and entry[0] == '100755' and entry[2] == '0'}
        if executable != {'.githooks/pre-commit', '.githooks/pre-push'}:
            print("✗ Git 索引未完整记录 pre-commit 和 pre-push 的 100755 模式")
            return 1
        print(f"✓ core.hooksPath 已正确指向 {EXPECTED_HOOKS_SUFFIX}")
        # BUG-2026-09-29-001：hooksPath 正确不代表钩子会执行——git 要求钩子文件
        # 带可执行位，否则静默跳过（只打一行 ignored 提示）。这里显式校验。
        not_exec = [h.name for h in (githooks_dir / "pre-commit", githooks_dir / "pre-push") if not os.access(h, os.X_OK)]
        if not_exec:
            print(f"✗ 以下钩子缺少可执行位，git 会静默跳过：{', '.join(not_exec)}")
            print("  修复: chmod +x .githooks/pre-commit .githooks/pre-push")
            return 1
        print("✓ 钩子文件均可执行（pre-commit / pre-push）")
        print(f"  当前值: {current}")
        return 0

    print(f"✗ core.hooksPath 未指向当前仓库的钩子目录: {current}")
    print(f"  期望路径: {githooks_dir}")
    print("  修复: bash .githooks/install-hooks.sh")
    return 1


if __name__ == "__main__":
    # 旧 Windows 控制台可能不能表示钩子状态符号或路径中的字符。
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(errors='backslashreplace')
    sys.exit(main())
