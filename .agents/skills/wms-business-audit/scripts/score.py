"""WMS 审计规则 v1.0（2026-12-23）。仅读写审计文件，不加载应用。"""
import argparse
import csv
import json
import re
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
CHECKLIST = ROOT / "docs/agent/AUDIT_CHECKLIST.md"
VERSION = "v1.0"
WEIGHTS = (15, 12, 8, 12, 8, 8, 7, 6, 5, 4, 5, 3, 3, 2, 2)
FIELDS = ["规则", "目标SHA", "编号", "维度", "权重%", "标记", "操作及可观察预期",
          "得分", "证据定位", "实测或未测原因", "额外限制"]
UNKNOWN = "未验证"
LIMITS = {"账": 60, "权": 60, "链": 70, "严重": Decimal("94.99")}
PROFILES = {"工程技术": (9, 11, 12, 13, 14), "操作易用性": (4, 5, 10),
            "制造业务适用性": (1, 2, 3, 6, 7, 8, 15)}


def catalog():
    rows = [tuple(part.strip() for part in line.strip("|").split("|"))
            for line in CHECKLIST.read_text(encoding="utf-8").splitlines()
            if line.startswith("| D")]
    if len(rows) != 300:
        raise ValueError("检查表必须恰好有300项")
    names = {}
    for i, (key, name, weight, flag, expected) in enumerate(rows):
        group, item = divmod(i, 20)
        if (key != f"D{group+1:02}-{item+1:02}" or weight != str(WEIGHTS[group])
                or not expected or flag not in ("-", "!", "账", "权", "链")
                or not name or names.setdefault(group, name) != name):
            raise ValueError(f"检查表定义错误 {key}")
    if len(set(names.values())) != 15 or sum(WEIGHTS) != 100:
        raise ValueError("维度或权重错误")
    return {row[0]: row for row in rows}


def template(path, sha):
    if not re.fullmatch("[0-9a-f]{40}", sha):
        raise ValueError("请提供40位小写目标提交SHA")
    items = catalog()
    with path.open("x", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(FIELDS)
        for item in items.values():
            writer.writerow([VERSION, sha, *item, UNKNOWN, "", "尚未执行", ""])


def evaluate(path):
    items = catalog()
    seen, unknown, reasons = set(), [], []
    groups = {}
    target = None
    ceiling = Decimal(100)
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.reader(stream, strict=True)
        if next(reader, None) != FIELDS:
            raise ValueError("表头不匹配，请使用原始模板")
        for row in reader:
            if len(row) != len(FIELDS):
                raise ValueError(f"第{reader.line_num}行列数错误")
            version, sha, key, name, weight, flag, _, score, ref, note, extra = row
            if (version != VERSION or not re.fullmatch("[0-9a-f]{40}", sha)
                    or target not in (None, sha)):
                raise ValueError(f"{key} 规则或目标版本不一致")
            target = sha
            if key in seen or items.get(key) != tuple(row[2:7]):
                raise ValueError(f"{key} 重复、未知或固定列被改动")
            seen.add(key)
            group = groups.setdefault(key[:3], {
                "维度": name, "权重": int(weight), "已验证": 0, "得分": 0,
            })
            if not note.strip() or extra not in ("", *LIMITS):
                raise ValueError(f"{key} 缺少实测说明或限制无效")
            if score == UNKNOWN:
                if extra:
                    raise ValueError(f"{key} 已确认限制须关联实测证据")
                unknown.append(key)
                if flag != "-":
                    ceiling = min(ceiling, LIMITS["严重"])
                    reasons.append(f"{key} 关键项未验证")
                continue
            grades = ("0", "100") if flag in LIMITS else ("0", "30", "60", "80", "100")
            if (score not in grades or not ref.strip()
                    or note.strip() == "尚未执行" or (extra and score == "100")):
                raise ValueError(f"{key} 分档、证据、实测说明或限制不符合规则")
            group["已验证"] += 1
            group["得分"] += int(score)
            limits = [extra] if extra else []
            if score == "0" and flag in LIMITS and flag not in limits:
                limits.append(flag)
            for kind in limits:
                ceiling = min(ceiling, LIMITS[kind])
                reasons.append(f"{key} {kind} 上限{LIMITS[kind]}")
    if seen != items.keys():
        raise ValueError("缺少检查项 " + ", ".join(sorted(items.keys() - seen)))
    total = Decimal(0)
    for group in groups.values():
        points = Decimal(group["得分"]) / 20
        contribution = points * group["权重"] / 100
        total += contribution
        group["得分"] = str(points)
        group["加权"] = str(contribution)
    count = 300 - len(unknown)
    result = min(total, ceiling)
    profiles = {}
    for label, indices in PROFILES.items():
        subset = [groups[f"D{i:02}"] for i in indices]
        verified = sum(g["已验证"] for g in subset)
        weighted = sum(Decimal(g["加权"]) for g in subset)
        points = weighted * 100 / sum(g["权重"] for g in subset)
        profiles[label] = {"覆盖": f"{verified}/{len(subset)*20}",
                           "原分": f"{points:.2f}" if verified else None}
    return {"规则": VERSION, "目标SHA": target, "已验证": count,
            "覆盖率": f"{count/3:.2f}%", "未验证": unknown, "维度": dict(sorted(groups.items())),
            "分项观察": profiles,
            "加权原分": str(total) if count else None,
            "封顶后得分": str(result) if count else None, "限制原因": sorted(reasons),
            "95分数值条件": bool(count and result >= 95),
            "说明": "仅复算分数，证据真实性及达标结论须独立复核"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv", type=Path, help="审计记录 CSV 路径")
    parser.add_argument("--init", metavar="SHA", help="按目标SHA新建空白记录，已有文件拒绝覆盖")
    args = parser.parse_args()
    try:
        if args.init is not None:
            template(args.csv, args.init)
        else:
            print(json.dumps(evaluate(args.csv), ensure_ascii=False, indent=2))
    except (OSError, ValueError, csv.Error) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
