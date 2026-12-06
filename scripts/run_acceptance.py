#!/usr/bin/env python3
"""Run the prompt's acceptance cases and the three cross-bar weighted submissions."""

from __future__ import annotations

import sys
import tempfile
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scoring_room.canonical import read_json  # noqa: E402
from scoring_room.room import ScoringRoom  # noqa: E402


def load(path: str):
    return read_json(ROOT / path)


def check(name: str, actual, expected) -> None:
    if actual != expected:
        raise AssertionError(f"{name}: expected {expected!r}, got {actual!r}")
    print(f"PASS {name}: {actual}")


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="score-room-accept-") as tmp:
        room = ScoringRoom(Path(tmp) / "room")

        # Case 1: the exact one-bar prompt example.
        room.add_market(load("examples/one_bar/market.json"))
        room.add_declarations(load("examples/one_bar/declarations.json"))
        room.build_index("mv-one-bar-oh")

        r1 = room.review_batch(load("examples/one_bar/batch_budget_1.json"), mode="index")
        e1 = r1["result"]
        check("one-bar budget1 signed", e1["signed"], True)
        check("one-bar worst loss", e1["worst_loss"], Decimal("1"))
        check("one-bar canonical route", e1["worst_case"]["route"]["bits"], "1")
        check(
            "one-bar exhaustive worst routes",
            set(e1["exhaustive_crosscheck"]["worst_route_ids"]),
            {"R-0", "R-1"},
        )
        v1 = room.verify_review(r1["review_id"])
        check("one-bar stored review verifies", v1["ok"], True)

        r_half = room.review_batch(load("examples/one_bar/batch_budget_half.json"), mode="index")
        check("half budget rejected", r_half["result"]["signed"], False)
        check("half budget reason", r_half["result"]["status"], "rejected_budget")

        # Case 2: second order already upper-first on previous bar; first is ambiguous now.
        room.add_market(load("examples/prior_bar/market.json"))
        room.add_declarations(load("examples/prior_bar/declarations.json"))
        r2 = room.review_batch(load("examples/prior_bar/batch.json"), mode="index")
        e2 = r2["result"]
        check("prior/current worst loss", e2["worst_loss"], Decimal("2"))
        check("prior/current rejected at budget1", e2["signed"], False)
        check("common worst route bits", e2["worst_case"]["route"]["bits"], "10")
        by_order = {x["order_id"]: x for x in e2["worst_case"]["per_order"]}
        check("second prior outcome upper", by_order["PV-SECOND-PRIOR-UP"]["worst_route_outcome"], 1)
        check("first current outcome lower", by_order["PV-FIRST-CURRENT-UP"]["worst_route_outcome"], 0)
        check(
            "prior/current only common worst route",
            e2["exhaustive_crosscheck"]["worst_route_ids"],
            ["R-10"],
        )
        check("prior/current review verifies", room.verify_review(r2["review_id"])["ok"], True)

        # Case 3: three new cross-bar orders with distinct weights.
        room.add_market(load("examples/cross_bar_three/market.json"))
        room.add_declarations(load("examples/cross_bar_three/declarations.json"))
        index = room.build_index("mv-three-crossbar")
        index_id = index["index_id"]

        m1 = room.review_batch(load("examples/cross_bar_three/batch_list_1_all.json"), mode="index")
        e31 = m1["result"]
        check("three-order list1 worst", e31["worst_loss"], Decimal("4.25"))
        check("three-order list1 signed", e31["signed"], True)
        check("three-order list1 route", e31["worst_case"]["route"]["bits"], "111")
        check("three-order exhaustive match", e31["exhaustive_crosscheck"]["matching_optimization"], True)
        check(
            "three-order exhaustive worst routes",
            set(e31["exhaustive_crosscheck"]["worst_route_ids"]),
            {"R-100", "R-101", "R-110", "R-111"},
        )
        check("three-order list1 index reused", m1["input_refs"]["index"]["index_id"], index_id)
        check("three-order list1 verifies", room.verify_review(m1["review_id"])["ok"], True)

        m2 = room.review_batch(load("examples/cross_bar_three/batch_list_2_pair.json"), mode="index")
        check("list2 pair worst", m2["result"]["worst_loss"], Decimal("3"))
        check("list2 pair equality budget signs", m2["result"]["signed"], True)
        check("list2 same index", m2["input_refs"]["index"]["index_id"], index_id)
        check("list2 verifies", room.verify_review(m2["review_id"])["ok"], True)

        m3 = room.review_batch(load("examples/cross_bar_three/batch_list_3_tight.json"), mode="index")
        check("list3 tight worst", m3["result"]["worst_loss"], Decimal("4.25"))
        check("list3 tight rejected", m3["result"]["signed"], False)
        check("list3 same index", m3["input_refs"]["index"]["index_id"], index_id)
        check("list3 verifies", room.verify_review(m3["review_id"])["ok"], True)

        m4 = room.review_batch(load("examples/cross_bar_three/batch_list_4_review_weights.json"), mode="index")
        check("review weights worst", m4["result"]["worst_loss"], Decimal("1.25"))
        check("review weights equality signs", m4["result"]["signed"], True)

        routes = room.query_routes("mv-three-crossbar", ["ACC-003"], limit=8)
        check("route query count", routes["returned_route_count"], 8)
        acc3_r111 = next(r for r in routes["routes"] if r["route_id"] == "R-111")
        check("ACC-003 replay hit bar", acc3_r111["orders"][0]["bar_id"], "b3-decision")

        # Gap and deadline are separately listed as undetermined.
        gap_market = {
            "version_id": "mv-gap-accept",
            "bars": [
                {"bar_id": "b1", "open": 10, "high": 10.5, "low": 9.5, "close": 10},
                {"bar_id": "b2", "open": 10, "high": 12, "low": 8, "close": 10},
            ],
            "gaps": [{"after_bar_id": "b1"}],
        }
        room.add_market(gap_market)
        room.add_declaration({
            "order_id": "O-GAP",
            "market_version_id": "mv-gap-accept",
            "start_bar_id": "b1",
            "upper": 11,
            "lower": 9,
            "prob_up": 0.5,
            "weight": 1,
        })
        gap_review = room.review_batch({
            "batch_id": "gap-batch",
            "market_version_id": "mv-gap-accept",
            "budget": 10,
            "selections": ["O-GAP"],
        }, mode="direct")
        check("gap status", gap_review["result"]["status"], "undetermined")
        check("gap reason", gap_review["result"]["undetermined_orders"][0]["reason"], "raw_market_gap")
        check("gap review verifies", room.verify_review(gap_review["review_id"])["ok"], True)

        deadline_market = {
            "version_id": "mv-deadline-accept",
            "bars": [{"bar_id": "b1", "open": 10, "high": 10.5, "low": 9.5, "close": 10}],
        }
        room.add_market(deadline_market)
        room.add_declaration({
            "order_id": "O-DEAD",
            "market_version_id": "mv-deadline-accept",
            "start_bar_id": "b1",
            "upper": 11,
            "lower": 9,
            "prob_up": 0.5,
            "weight": 1,
        })
        dead_review = room.review_batch({
            "batch_id": "deadline-batch",
            "market_version_id": "mv-deadline-accept",
            "budget": 10,
            "selections": ["O-DEAD"],
        }, mode="direct")
        check("deadline status", dead_review["result"]["status"], "undetermined")
        check("deadline reason", dead_review["result"]["undetermined_orders"][0]["reason"], "deadline_without_touch")

    print("\nACCEPTANCE OK: all prompt cases and three cross-bar weighted submissions passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
