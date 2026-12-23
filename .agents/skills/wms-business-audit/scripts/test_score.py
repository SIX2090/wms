"""统一审计规则 v1.0 合成算例，2026-12-23。无需 WMS、数据库或网络。"""
import csv
import hashlib
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

import score


class AuditScoreTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.file = Path(folder.name) / "审计.csv"
        score.template(self.file, "a" * 40)
        with self.file.open(encoding="utf-8-sig", newline="") as stream:
            self.header, *self.rows = csv.reader(stream)
        for row in self.rows:
            row[-4:] = ["100", "合成算例/" + row[2], "模拟完整满足预期", ""]

    def calculate(self):
        with self.file.open("w", encoding="utf-8-sig", newline="") as stream:
            csv.writer(stream).writerows([self.header, *self.rows])
        return score.evaluate(self.file)

    def test_frozen_v1_catalog(self):
        raw = score.CHECKLIST.read_text(encoding="utf-8")
        self.assertEqual(hashlib.sha256(raw.encode()).hexdigest(),
                         "1ed4eb8df1151f1c3c6e50f1b56147c567adf425fe16e4f4eb2a210616ea9d12")
        self.assertEqual(len({r[6] for r in self.rows}), 300)
        self.assertEqual(sorted(i for group in score.PROFILES.values() for i in group),
                         list(range(1, 16)))
        standard = score.CHECKLIST.with_name("AUDIT_STANDARD.md").read_text(encoding="utf-8")
        for row in self.rows[::20]:
            self.assertIn(f"| {row[2][:3]} | {row[3]} | {row[4]}% |", standard)

    def test_blank_and_no_overwrite(self):
        result = score.evaluate(self.file)
        self.assertEqual(len(result["未验证"]), 300)
        self.assertIsNone(result["封顶后得分"])
        self.assertFalse(result["95分数值条件"])
        with self.assertRaises(FileExistsError):
            score.template(self.file, "b" * 40)
        with self.assertRaises(ValueError):
            score.template(self.file, "no-sha")

    def test_full_and_reordered(self):
        self.rows.reverse()
        result = self.calculate()
        self.assertEqual(result["覆盖率"], "100.00%")
        self.assertEqual(result["封顶后得分"], "100")
        self.assertTrue(result["95分数值条件"])
        self.assertEqual(len(result["维度"]), 15)
        self.assertEqual(result["限制原因"], [])

    def test_profiles_and_partial(self):
        for row in self.rows:
            if row[2].startswith("D04"):
                row[-4] = "60"
            if row[2].startswith("D10"):
                row[-4:] = ["未验证", "", "无设备", ""]
        result = self.calculate()
        self.assertEqual(result["覆盖率"], "93.33%")
        self.assertEqual(result["维度"]["D04"]["加权"], "7.2")
        self.assertEqual(result["加权原分"], "91.2")
        self.assertEqual(result["分项观察"]["操作易用性"], {"覆盖": "40/60", "原分": "63.33"})

    def test_unknown_critical_no_false_error(self):
        self.rows[1][-4:] = ["未验证", "", "缺数据库", ""]
        result = self.calculate()
        self.assertEqual(result["加权原分"], "99.25")
        self.assertEqual(result["限制原因"], ["D01-02 关键项未验证"])
        self.assertEqual(result["封顶后得分"], "94.99")
        self.assertFalse(result["95分数值条件"])

    def test_auto_caps_and_strictest(self):
        for index, cap in [(20, "70"), (160, "60"), (1, "60")]:
            self.rows[index][-4] = "0"
            result = self.calculate()
            self.assertEqual(result["封顶后得分"], cap)
            self.assertFalse(result["95分数值条件"])
        self.assertEqual(len(result["限制原因"]), 3)
        self.assertEqual(result["已验证"], 300)

    def test_external_severity(self):
        self.rows[61][-4] = "30"
        for kind, expected in [("严重", "94.99"), ("链", "70"), ("账", "60"), ("权", "60")]:
            self.rows[61][-1] = kind
            self.assertEqual(self.calculate()["封顶后得分"], expected)

    def test_unrounded_threshold(self):
        # 权重和为 11×12 + 7 + 4 = 143，每项扣掉该权重的 70/2000。
        for index in [*range(60, 71), 132, 180]:
            self.rows[index][-4] = "30"
        result = self.calculate()
        self.assertEqual(Decimal(result["加权原分"]), Decimal("94.995"))
        self.assertFalse(result["95分数值条件"])

    def test_exact_threshold(self):
        for row in self.rows[60:68]:
            row[-4] = "0"
        for row in self.rows[200:202]:
            row[-4] = "60"
        result = self.calculate()
        self.assertEqual(Decimal(result["加权原分"]), Decimal("95"))
        self.assertTrue(result["95分数值条件"])

    def test_invalid_records(self):
        for column, value in [(0, "v2"), (1, "b" * 40), (2, "D88-01"), (4, "99"),
                              (5, "-"), (6, "改写预期"), (7, "95"), (7, "80"), (8, " "), (9, ""),
                              (9, "尚未执行"), (10, "严重"), (10, "忽略")]:
            with self.subTest(column=column, value=value):
                old = self.rows[0][column]
                self.rows[0][column] = value
                with self.assertRaises(ValueError):
                    self.calculate()
                self.rows[0][column] = old
        self.rows.pop()
        with self.assertRaisesRegex(ValueError, "缺少"):
            self.calculate()
        self.rows.append(self.rows[0])
        with self.assertRaisesRegex(ValueError, "重复"):
            self.calculate()
