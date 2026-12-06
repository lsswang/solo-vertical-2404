from __future__ import annotations

import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from scoring_room.canonical import read_json
from scoring_room.room import ScoringRoom

ROOT = Path(__file__).resolve().parents[1]


def example(path: str):
    return read_json(ROOT / path)


class ScoringRoomAcceptanceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="score-room-test-")
        self.room = ScoringRoom(Path(self.tmp.name) / "room")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_one_bar_shared_opposite_forecasts_budget_boundary(self) -> None:
        self.room.add_market(example("examples/one_bar/market.json"))
        self.room.add_declarations(example("examples/one_bar/declarations.json"))
        record = self.room.review_batch(
            example("examples/one_bar/batch_budget_1.json"), mode="index"
        )
        result = record["result"]
        self.assertTrue(result["signed"])
        self.assertEqual(result["worst_loss"], Decimal("1"))
        self.assertEqual(result["worst_case"]["route"]["bits"], "1")
        self.assertEqual(
            set(result["exhaustive_crosscheck"]["worst_route_ids"]),
            {"R-0", "R-1"},
        )
        self.assertTrue(self.room.verify_review(record["review_id"])["ok"])

        half = self.room.review_batch(
            example("examples/one_bar/batch_budget_half.json"), mode="direct"
        )
        self.assertFalse(half["result"]["signed"])
        self.assertEqual(half["result"]["worst_loss"], Decimal("1"))

    def test_prior_bar_and_current_bar_use_one_common_route(self) -> None:
        self.room.add_market(example("examples/prior_bar/market.json"))
        self.room.add_declarations(example("examples/prior_bar/declarations.json"))
        record = self.room.review_batch(example("examples/prior_bar/batch.json"))
        result = record["result"]
        self.assertFalse(result["signed"])
        self.assertEqual(result["worst_loss"], Decimal("2"))
        self.assertEqual(result["worst_case"]["route"]["bits"], "10")
        by_order = {x["order_id"]: x for x in result["worst_case"]["per_order"]}
        self.assertEqual(by_order["PV-SECOND-PRIOR-UP"]["worst_route_outcome"], 1)
        self.assertEqual(by_order["PV-FIRST-CURRENT-UP"]["worst_route_outcome"], 0)
        self.assertEqual(result["exhaustive_crosscheck"]["worst_route_ids"], ["R-10"])

    def test_three_cross_bar_weighted_orders_reuse_index(self) -> None:
        self.room.add_market(example("examples/cross_bar_three/market.json"))
        self.room.add_declarations(example("examples/cross_bar_three/declarations.json"))
        index = self.room.build_index("mv-three-crossbar")

        first = self.room.review_batch(
            example("examples/cross_bar_three/batch_list_1_all.json"), mode="index"
        )
        second = self.room.review_batch(
            example("examples/cross_bar_three/batch_list_2_pair.json"), mode="index"
        )
        third = self.room.review_batch(
            example("examples/cross_bar_three/batch_list_3_tight.json"), mode="index"
        )

        self.assertEqual(first["result"]["worst_loss"], Decimal("4.25"))
        self.assertTrue(first["result"]["signed"])
        self.assertEqual(second["result"]["worst_loss"], Decimal("3"))
        self.assertTrue(second["result"]["signed"])
        self.assertEqual(third["result"]["worst_loss"], Decimal("4.25"))
        self.assertFalse(third["result"]["signed"])

        index_id = index["index_id"]
        for record in (first, second, third):
            self.assertEqual(record["input_refs"]["index"]["index_id"], index_id)
            self.assertTrue(self.room.verify_review(record["review_id"])["ok"])

        changed_weights = self.room.review_batch(
            example("examples/cross_bar_three/batch_list_4_review_weights.json"),
            mode="direct",
        )
        self.assertEqual(changed_weights["result"]["worst_loss"], Decimal("1.25"))
        self.assertTrue(changed_weights["result"]["signed"])

    def test_gap_and_deadline_are_undetermined_separately(self) -> None:
        self.room.add_market(
            {
                "version_id": "mv-gap-test",
                "bars": [
                    {"bar_id": "b1", "open": 10, "high": 10.5, "low": 9.5, "close": 10},
                    {"bar_id": "b2", "open": 10, "high": 12, "low": 8, "close": 10},
                ],
                "gaps": [{"after_bar_id": "b1"}],
            }
        )
        self.room.add_declaration(
            {
                "order_id": "O-GAP",
                "market_version_id": "mv-gap-test",
                "start_bar_id": "b1",
                "upper": 11,
                "lower": 9,
                "prob_up": 0.5,
                "weight": 1,
            }
        )
        gap = self.room.review_batch(
            {
                "batch_id": "gap",
                "market_version_id": "mv-gap-test",
                "budget": 10,
                "selections": ["O-GAP"],
            }
        )
        self.assertEqual(gap["result"]["status"], "undetermined")
        self.assertEqual(
            gap["result"]["undetermined_orders"][0]["reason"], "raw_market_gap"
        )
        self.assertTrue(self.room.verify_review(gap["review_id"])["ok"])

        self.room.add_market(
            {
                "version_id": "mv-deadline-test",
                "bars": [
                    {"bar_id": "b1", "open": 10, "high": 10.5, "low": 9.5, "close": 10}
                ],
            }
        )
        self.room.add_declaration(
            {
                "order_id": "O-DEAD",
                "market_version_id": "mv-deadline-test",
                "start_bar_id": "b1",
                "upper": 11,
                "lower": 9,
                "prob_up": 0.5,
                "weight": 1,
            }
        )
        deadline = self.room.review_batch(
            {
                "batch_id": "deadline",
                "market_version_id": "mv-deadline-test",
                "budget": 10,
                "selections": ["O-DEAD"],
            },
            mode="direct",
        )
        self.assertEqual(deadline["result"]["status"], "undetermined")
        self.assertEqual(
            deadline["result"]["undetermined_orders"][0]["reason"],
            "deadline_without_touch",
        )

    def test_original_declaration_cannot_be_overwritten(self) -> None:
        self.room.add_market(example("examples/one_bar/market.json"))
        payload = example("examples/one_bar/declarations.json")[0]
        self.room.add_declaration(payload)
        changed = dict(payload, prob_up=0.25)
        with self.assertRaises(Exception):
            self.room.add_declaration(changed)


if __name__ == "__main__":
    unittest.main()
