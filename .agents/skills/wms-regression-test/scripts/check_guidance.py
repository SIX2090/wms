"""只读核对项目指令、技能和已有回归入口，不加载 WMS。"""
import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]


def read(path):
    return path.read_text(encoding="utf-8")


def check(root, query=""):
    guide = root / "AGENTS.md"
    errors = []
    size = guide.stat().st_size
    if size > 32768:
        errors.append(f"AGENTS.md 超出默认 32 KiB 上限，实际 {size} 字节")

    skills = sorted((root / ".agents/skills").glob("wms-*/SKILL.md"))
    if not skills:
        errors.append("未找到 WMS 项目技能")
    for skill in skills:
        name = skill.parent.name
        if not re.search(rf"^name: {re.escape(name)}$", read(skill), re.M):
            errors.append(f"{name} 与技能目录不符")
        meta = read(skill.parent / "agents/openai.yaml")
        title = re.search(r'^  display_name: "([^"]+)"$', meta, re.M)
        if not title or not re.search(r"[一-龥]", title[1]):
            errors.append(f"{name} 缺少中文显示名")
        elif f"[{title[1]}]({skill.relative_to(root).as_posix()})" not in read(guide):
            errors.append(f"项目指令未关联 {title[1]}")

    for doc in [guide, *skills, *(root / "docs/agent").glob("*.md")]:
        for link in re.findall(r"\]\(([^)]+)\)", read(doc)):
            path = link.split("#", 1)[0]
            if path and "://" not in path and not (doc.parent / path).is_file():
                errors.append(f"{doc.name} 引用失效 {path}")

    lessons = read(root / "docs/agent/LESSONS.md")
    rows = [line for line in lessons.splitlines() if line.startswith("| ")][1:]
    if not rows:
        errors.append("经验表为空")
    matches = []
    for row in rows:
        cells = [c.strip(" `") for c in row.strip("|").split("|")]
        if len(cells) != 4 or not re.fullmatch(r"BUG-\d{4}-\d{2}-\d{2}-\d{3}", cells[1]):
            errors.append(f"经验条目格式异常 {row[:50]}")
            continue
        topic, bug, _, node = cells
        ledger = root / f"docs/ledger/bugs/entries-{bug[4:11]}.md"
        if not ledger.is_file() or not re.search(rf"^### {bug}[:：]", read(ledger), re.M):
            errors.append(f"台账缺少 {bug}")
        path, _, test = node.partition("::")
        target = root / path
        if not target.is_file() or not any(
            isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) and fn.name == test
            for fn in ast.parse(read(target), filename=path).body
        ):
            errors.append(f"{bug} 用例入口失效 {node}")
        if query and query.casefold() in row.casefold():
            matches.append(f"{topic}  {bug}  {node}")
    if errors:
        raise ValueError("\n".join(errors))
    print(f"根规则 {size}/32768 字节，{len(skills)} 个技能，{len(rows)} 条经验引用检查通过。未运行应用测试。")
    if query:
        print("\n".join(matches) or "未匹配经验，请按调用链确定测试范围。")


if __name__ == "__main__":
    try:
        check(ROOT, " ".join(sys.argv[1:]).strip())
    except (OSError, SyntaxError, ValueError) as exc:
        sys.exit(str(exc))
