"""从施耐德 PL / NL 官方目录生成只含订货号、完整 CVS 规格和包装级别的查询索引。"""
import argparse
import gzip
import json
import sys
from collections import defaultdict
from pathlib import Path

from openpyxl import load_workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
from services.schneider_barcode import cvs_model, normalize_gtin  # noqa: E402


def catalog_rows(path, sheet):
    book = load_workbook(path, read_only=True, data_only=True, keep_links=False, keep_vba=False)
    try:
        if sheet == 'Sheet1':
            rows = book[sheet].iter_rows(values_only=True, max_col=4)
            header = next(rows)
            if header[0] != 'Material' or header[3] != 'EAN/UPC':
                raise ValueError('物流表需包含 Material 和 EAN/UPC 列')
            for ref, _, _, barcode in rows:
                key = normalize_gtin(barcode)
                if key and ref and str(ref).strip() not in ('', '-'):
                    yield key, str(ref).strip(), '', '商品码'
            return
        pl = sheet == 'Cennik'
        for row in book[sheet].iter_rows(values_only=True, max_col=16 if pl else 3):
            ref, desc, codes = (row[0], row[1], row[13:16]) if pl else (row[1], row[2], row[:1])
            reference = str(ref or '').strip()
            if not reference or reference == '-':
                continue
            model = str(desc or '').strip().removeprefix('Wyłącznik ').strip()
            for raw, package in zip(codes, ('单品', '箱', '托盘')):
                key = normalize_gtin(raw)
                if key:
                    yield key, reference, model, package
    finally:
        book.close()


def build_catalog(rows):
    entries = {}
    models = defaultdict(set)
    for key, ref, desc, pack in rows:
        signature = cvs_model(desc)
        if signature:
            models[signature].add(ref)
        if key not in entries:
            entries[key] = [ref, desc if signature else '', pack]
        else:
            item = entries[key]
            if not item or item[0] != ref:
                entries[key] = None
                continue
            if item[2] != pack and pack != '商品码':
                item[2] = '包装级别待核对'
            if signature:
                item[1] = desc
    for item in entries.values():
        if item and item[1] and len(models[cvs_model(item[1])]) != 1:
            item[1] = ''
    return entries


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('pl', type=Path)
    parser.add_argument('nl', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--logistics', type=Path, help='可选物流表，Sheet1 的 A 列为 Material，D 列为 EAN/UPC')
    args = parser.parse_args()
    sources = [(args.pl, 'Cennik'), (args.nl, 'Prijslijst')]
    if args.logistics:
        sources.append((args.logistics, 'Sheet1'))
    index = build_catalog(row for path, sheet in sources for row in catalog_rows(path, sheet))
    if not any(index.values()):
        raise SystemExit('没有有效记录，请检查目录版式')
    args.output.parent.mkdir(parents=True, exist_ok=True)
    blob = json.dumps(index, ensure_ascii=False, separators=(',', ':')).encode()
    args.output.write_bytes(gzip.compress(blob, mtime=0))
    print('可识别条码', sum(bool(v) for v in index.values()), '冲突', list(index.values()).count(None))


if __name__ == '__main__':
    main()
