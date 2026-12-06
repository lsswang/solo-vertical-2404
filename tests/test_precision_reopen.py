"""D1_REOPEN 回归：极端预算门槛落盘后必须按当时的精确门槛复查。

对应随附重开例 ``known_issues/rounding.py``（预算 0.99999999999999999 < 1）。
任何把 Decimal 写成 float 再读回的实现都会把门槛抹成 1.0，从而让落盘后的
verify 把“首次判退”翻成“可签”。
"""

from __future__ import annotations

import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from scoring_room.canonical import json_dumps_exact, read_json, write_json
from scoring_room.room import ScoringRoom

ROOT = Path(__file__).resolve().parents[1]


class PrecisionReopenTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="d1-reopen-test-")
        self.root = Path(self.tmp.name) / "store"
        self.room = ScoringRoom(self.root)
        self.room.add_market(read_json(ROOT / "examples/one_bar/market.json"))
        self.room.add_declarations(read_json(ROOT / "examples/one_bar/declarations.json"))

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_extreme_decimal_survives_json_round_trip_exactly(self) -> None:
        threshold = Decimal("0.99999999999999999")
        path = Path(self.tmp.name) / "decimal.json"
        write_json(path, {"budget": threshold, "loss": Decimal("4.25"), "one": Decimal("1")})
        raw = path.read_text(encoding="utf-8")
        self.assertIn('"budget": 0.99999999999999999', raw)
        reopened = read_json(path)
        self.assertEqual(reopened["budget"], threshold)
        self.assertEqual(reopened["loss"], Decimal("4.25"))
        self.assertEqual(reopened["one"], 1)  # 整数字面量保持 int，D() 可消费
        # 裸 JSON 数字经标准 float 解析确实会漂移——所以台账必须走 read_json。
        self.assertEqual(float(threshold), 1.0)

    def test_first_rejection_stays_rejected_after_persistence_and_verify(self) -> None:
        budget_text = "0.99999999999999999"
        record = self.room.review_batch(
            {
                "batch_id": "near-one-d1-test",
                "market_version_id": "mv-one-bar-oh",
                "budget": budget_text,
                "selections": ["OB-UP-1", "OB-DOWN-0"],
            },
            mode="direct",
        )
        result = record["result"]
        self.assertEqual(result["worst_loss"], Decimal("1"))
        self.assertFalse(result["signed"])
        self.assertEqual(result["status"], "rejected_budget")
        self.assertEqual(result["budget"], Decimal(budget_text))

        # 从磁盘重新打开成绩并按原门槛重算核对。
        verification = self.room.verify_review(record["review_id"])
        self.assertTrue(verification["ok"], json.dumps(verification, ensure_ascii=False))
        decision_check = next(c for c in verification["checks"] if c["check"] == "decision")
        self.assertTrue(decision_check["ok"])
        self.assertEqual(decision_check["detail"]["stored"], "do_not_sign_over_budget")
        self.assertEqual(decision_check["detail"]["recomputed"], "do_not_sign_over_budget")

        # 磁盘上的预算字面量保持全部精度。
        stored_path = self.root / "reviews" / f"{record['review_id']}.json"
        raw = stored_path.read_text(encoding="utf-8")
        self.assertIn(budget_text, raw)

    def test_equality_threshold_still_signs(self) -> None:
        record = self.room.review_batch(
            read_json(ROOT / "examples/one_bar/batch_budget_1.json"), mode="index"
        )
        self.assertTrue(record["result"]["signed"])
        self.assertTrue(self.room.verify_review(record["review_id"])["ok"])


if __name__ == "__main__":
    unittest.main()
