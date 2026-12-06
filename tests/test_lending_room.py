"""教案审批台 / 分馆借阅端回归测试。

覆盖题目要求的完整链路：
- 生产端只从实际完成的评分批次建立精确风险档（同棒共用最坏损失 + 当时门槛）；
- 借阅端正常申请入口对“借阅人改风险档”“同档换未获准课程分馆”给出结构化结果；
- 甲留料/乙周末课两条策略都能办成当期正常单，实交教案与回执；
- 延期、退料、失约与已发表借用范围查询；
- 两个账面精度在落盘重开后保持。
"""

from __future__ import annotations

import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from scoring_room.canonical import read_json
from scoring_room.lending import (
    LendingDesk,
    LendingError,
    LibraryRoom,
    tier_for_loss,
    normalize_ladder,
)
from scoring_room.room import ScoringRoom

ROOT = Path(__file__).resolve().parents[1]
AS_OF = "2026-12-06"


def example(rel: str):
    return read_json(ROOT / rel)


class LendingStoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="lending-test-")
        self.root = Path(self.tmp.name) / "store"
        room = ScoringRoom(self.root)

        room.add_market(example("examples/one_bar/market.json"))
        room.add_declarations(example("examples/one_bar/declarations.json"))
        self.rev_one = room.review_batch(
            example("examples/one_bar/batch_budget_1.json"), mode="index"
        )["review_id"]
        self.rev_near = room.review_batch(
            {
                "batch_id": "near-test",
                "market_version_id": "mv-one-bar-oh",
                "budget": "0.99999999999999999",
                "selections": ["OB-UP-1", "OB-DOWN-0"],
            },
            mode="direct",
        )["review_id"]

        room.add_market(example("examples/prior_bar/market.json"))
        room.add_declarations(example("examples/prior_bar/declarations.json"))
        self.rev_prior = room.review_batch(example("examples/prior_bar/batch.json"), mode="index")["review_id"]

        room.add_market(example("examples/cross_bar_three/market.json"))
        room.add_declarations(example("examples/cross_bar_three/declarations.json"))
        self.rev_all = room.review_batch(
            example("examples/cross_bar_three/batch_list_1_all.json"), mode="index"
        )["review_id"]
        self.rev_pair = room.review_batch(
            example("examples/cross_bar_three/batch_list_2_pair.json"), mode="index"
        )["review_id"]

        self.desk = LendingDesk(self.root)
        self.desk.add_course({"course_id": "C1", "title": "概率入门"})
        self.desk.add_course({"course_id": "C2", "title": "周末实操"})
        self.desk.add_branch({
            "branch_id": "B-CENTRAL", "name": "中心馆",
            "approved_courses": ["C1", "C2"], "risk_capacity": "5", "classroom_slots": 1,
        })
        self.desk.add_branch({
            "branch_id": "B-NORTH", "name": "北馆",
            "approved_courses": ["C1"], "risk_capacity": "10",
        })
        self.desk.add_branch({
            "branch_id": "B-SOUTH", "name": "南馆",
            "approved_courses": ["C1", "C2"], "risk_capacity": "2",
        })
        self.desk.add_branch({
            "branch_id": "B-PREC", "name": "精度馆",
            "approved_courses": ["C1"], "risk_capacity": "0.99999999999999999",
        })
        self.desk.add_borrower({"borrower_id": "JIA", "name": "甲"})
        self.desk.add_borrower({"borrower_id": "YI", "name": "乙"})

        self.mv = {}
        for key, mid, course, rev in [
            ("one", "LP-ONE", "C1", self.rev_one),
            ("near", "LP-NEAR", "C1", self.rev_near),
            ("prior", "LP-PRIOR", "C1", self.rev_prior),
            ("pair", "LP-PAIR", "C1", self.rev_pair),
            ("all", "LP-ALL", "C2", self.rev_all),
        ]:
            pub = self.desk.publish_material_version({
                "material_id": mid, "version": "v1", "title": f"{mid}教案",
                "course_id": course, "review_id": rev,
                "content": {"outline": [{"section": "s1", "minutes": 10}]},
            })
            self.mv[key] = pub["material"]["material_version_id"]
            self.profiles = {m["material_version_id"]: self.desk.get_profile(m["profile_id"])
                             for m in self.desk.list_material_versions()}

    def tearDown(self) -> None:
        self.tmp.cleanup()

    # ----------------------------- 生产端风险档 ----------------------------- #
    def test_risk_profiles_come_from_completed_batches_with_exact_worst(self) -> None:
        self.assertEqual(self.profiles[self.mv["one"]]["worst_loss"], Decimal("1"))
        self.assertEqual(self.profiles[self.mv["one"]]["risk_tier"], "R1")
        self.assertEqual(
            self.profiles[self.mv["near"]]["budget_at_review"], Decimal("0.99999999999999999")
        )
        self.assertFalse(self.profiles[self.mv["near"]]["review_signed"])
        self.assertEqual(self.profiles[self.mv["prior"]]["worst_loss"], Decimal("2"))
        self.assertEqual(self.profiles[self.mv["prior"]]["shared_route"]["bits"], "10")
        self.assertEqual(self.profiles[self.mv["all"]]["worst_loss"], Decimal("4.25"))
        self.assertEqual(self.profiles[self.mv["all"]]["risk_tier"], "R4")
        # 档表本身是精确边界判定。
        ladder = normalize_ladder(None)
        self.assertEqual(tier_for_loss(Decimal("3"), ladder)[0], "R3")
        self.assertEqual(tier_for_loss(Decimal("4"), ladder)[0], "R3")  # 边界含等号
        self.assertEqual(tier_for_loss(Decimal("4.0001"), ladder)[0], "R4")

    def test_undetermined_batch_cannot_yield_profile(self) -> None:
        self.room_gap = ScoringRoom(self.root)
        self.room_gap.add_market({
            "version_id": "mv-gap-lending",
            "bars": [
                {"bar_id": "b1", "open": 10, "high": 10.5, "low": 9.5, "close": 10},
                {"bar_id": "b2", "open": 10, "high": 12, "low": 8, "close": 10},
            ],
            "gaps": [{"after_bar_id": "b1"}],
        })
        self.room_gap.add_declaration({
            "order_id": "O-GAP-L", "market_version_id": "mv-gap-lending",
            "start_bar_id": "b1", "upper": 11, "lower": 9, "prob_up": 0.5, "weight": 1,
        })
        gap_rev = self.room_gap.review_batch({
            "batch_id": "gap-l", "market_version_id": "mv-gap-lending",
            "budget": 10, "selections": ["O-GAP-L"],
        }, mode="direct")
        with self.assertRaises(LendingError):
            self.desk.publish_material_version({
                "material_id": "LP-GAP", "review_id": gap_rev["review_id"],
            })

    # ----------------------------- 甲留料 -> 当期正常单 ----------------------------- #
    def test_jia_hold_then_normal_loan_with_receipt_and_material(self) -> None:
        rsv = self.desk.create_reservation({
            "reservation_id": "RSV-JIA", "kind": "hold",
            "borrower_id": "JIA", "branch_id": "B-CENTRAL", "course_id": "C1",
            "material_version_id": self.mv["one"],
            "class_date": "2026-12-10", "hold_until": "2026-12-11",
        }, as_of=AS_OF)
        self.assertEqual(rsv["status"], "reserved")

        result = self.desk.convert_reservation("RSV-JIA", {"due_date": "2026-12-11"}, as_of=AS_OF)
        self.assertTrue(result["accepted"], result.get("reason"))
        loan = result["loan"]
        self.assertEqual(loan["status"], "active")
        self.assertEqual(loan["class_date"], "2026-12-10")
        self.assertEqual(loan["due_date"], "2026-12-11")
        self.assertEqual(loan["risk"]["worst_loss"], Decimal("1"))
        self.assertEqual(loan["risk_capacity_snapshot"], Decimal("5"))
        self.assertTrue(result["receipt"]["material"]["content"]["outline"])

        delivery = self.desk.claim_loan(loan["loan_id"], loan["claim_token"])
        self.assertEqual(delivery["material"]["material_version_id"], self.mv["one"])
        with self.assertRaises(LendingError):
            self.desk.claim_loan(loan["loan_id"], "nope")

        # 预约转换后状态落盘。
        self.assertEqual(self.desk.get_reservation("RSV-JIA")["status"], "converted")

    # ----------------------------- 乙周末：接件前重核准 ----------------------------- #
    def test_yi_weekend_direct_apply_with_reverify(self) -> None:
        result = self.desk.apply_application({
            "borrower_id": "YI", "branch_id": "B-CENTRAL", "course_id": "C2",
            "material_version_id": self.mv["all"], "class_date": "2026-12-12",
            "reverify": True,
        }, as_of=AS_OF)
        self.assertTrue(result["accepted"], result.get("reason"))
        self.assertEqual(result["status"], "loan_issued")
        scenario = next(c for c in result["checks"] if c["check"] == "scenario_reverified")
        self.assertTrue(scenario["ok"])
        self.assertEqual(result["receipt"]["risk"]["risk_tier"], "R4")

    def test_yi_next_right_reservation_converts(self) -> None:
        rsv = self.desk.create_reservation({
            "kind": "next_right", "borrower_id": "YI", "branch_id": "B-CENTRAL",
            "course_id": "C1", "material_version_id": self.mv["pair"],
            "class_date": "2026-12-19", "hold_until": "2026-12-20",
        }, as_of=AS_OF)
        self.assertEqual(rsv["status"], "reserved")
        result = self.desk.convert_reservation(rsv["reservation_id"], as_of=AS_OF)
        self.assertTrue(result["accepted"], result.get("reason"))
        self.assertEqual(result["loan"]["risk"]["risk_tier"], "R3")

    # ----------------------------- 两笔越界交易走正常入口 ----------------------------- #
    def test_fixed_borrower_changing_risk_tier_is_rejected_at_entry(self) -> None:
        result = self.desk.apply_application({
            "borrower_id": "YI", "branch_id": "B-CENTRAL", "course_id": "C1",
            "material_version_id": self.mv["one"], "class_date": "2026-12-20",
            "risk_tier": "R5", "worst_loss": "999",
        }, as_of=AS_OF)
        self.assertFalse(result["accepted"])
        self.assertEqual(result["status"], "risk_tier_mismatch")
        self.assertIsNone(result["loan_id"])
        check = next(c for c in result["checks"] if c["check"] == "risk_tier_unaltered")
        self.assertFalse(check["ok"])
        self.assertEqual(check["detail"]["authoritative_risk_tier"], "R1")

        swapped = self.desk.apply_application({
            "borrower_id": "YI", "branch_id": "B-CENTRAL", "course_id": "C1",
            "material_version_id": self.mv["one"], "class_date": "2026-12-21",
            "risk_profile_id": self.profiles[self.mv["all"]]["profile_id"],
        }, as_of=AS_OF)
        self.assertEqual(swapped["status"], "risk_tier_mismatch")

        # 申请审计里能查到这笔正常入口结果。
        statuses = [a["status"] for a in self.desk.list_applications()]
        self.assertIn("risk_tier_mismatch", statuses)

    def test_same_tier_at_branch_without_course_approval(self) -> None:
        result = self.desk.apply_application({
            "borrower_id": "YI", "branch_id": "B-NORTH", "course_id": "C2",
            "material_version_id": self.mv["pair"], "class_date": "2026-12-12",
        }, as_of=AS_OF)
        self.assertFalse(result["accepted"])
        self.assertEqual(result["status"], "course_not_approved_for_branch")
        self.assertIsNone(result["loan_id"])
        course_check = next(c for c in result["checks"] if c["check"] == "course_approved")
        self.assertFalse(course_check["ok"])
        # 风险容量本身是够的（北馆容量 10 > 3），证明拦截点是课程授权而非风险。
        cap_check = next(c for c in result["checks"] if c["check"] == "risk_capacity_fit")
        self.assertTrue(cap_check["ok"])

    def test_capacity_exceeded_and_boundary_equality(self) -> None:
        over = self.desk.apply_application({
            "borrower_id": "YI", "branch_id": "B-SOUTH", "course_id": "C2",
            "material_version_id": self.mv["all"], "class_date": "2026-12-12",
        }, as_of=AS_OF)
        self.assertEqual(over["status"], "risk_capacity_exceeded")

        boundary = self.desk.apply_application({
            "borrower_id": "JIA", "branch_id": "B-SOUTH", "course_id": "C1",
            "material_version_id": self.mv["prior"], "class_date": "2026-12-13",
        }, as_of=AS_OF)
        self.assertTrue(boundary["accepted"], boundary.get("reason"))  # 2 <= 2

    def test_extreme_capacity_precision_stable_after_reopen(self) -> None:
        payload = {
            "borrower_id": "YI", "branch_id": "B-PREC", "course_id": "C1",
            "material_version_id": self.mv["near"], "class_date": "2026-12-12",
        }
        first = self.desk.apply_application(payload, as_of=AS_OF)
        self.assertEqual(first["status"], "risk_capacity_exceeded")  # 1 > 0.999...
        reopened = LendingDesk(self.root)
        self.assertEqual(
            reopened.get_branch("B-PREC")["risk_capacity"], Decimal("0.99999999999999999")
        )
        again = reopened.apply_application(payload, as_of=AS_OF)
        self.assertEqual(again["status"], "risk_capacity_exceeded")

    def test_single_classroom_slot_is_date_aware(self) -> None:
        ok = self.desk.apply_application({
            "borrower_id": "JIA", "branch_id": "B-CENTRAL", "course_id": "C1",
            "material_version_id": self.mv["one"], "class_date": "2026-12-10",
        }, as_of=AS_OF)
        self.assertTrue(ok["accepted"], ok.get("reason"))
        conflict = self.desk.apply_application({
            "borrower_id": "YI", "branch_id": "B-CENTRAL", "course_id": "C1",
            "material_version_id": self.mv["pair"], "class_date": "2026-12-10",
        }, as_of=AS_OF)
        self.assertEqual(conflict["status"], "classroom_capacity_occupied")
        # 不同办课日不冲突。
        other_day = self.desk.apply_application({
            "borrower_id": "YI", "branch_id": "B-CENTRAL", "course_id": "C1",
            "material_version_id": self.mv["pair"], "class_date": "2026-12-11",
        }, as_of=AS_OF)
        self.assertTrue(other_day["accepted"], other_day.get("reason"))

    # ----------------------------- 生命周期 ----------------------------- #
    def test_extend_return_and_default_lifecycle(self) -> None:
        loan = self.desk.apply_application({
            "borrower_id": "JIA", "branch_id": "B-CENTRAL", "course_id": "C1",
            "material_version_id": self.mv["one"], "class_date": "2026-12-10",
            "due_date": "2026-12-11",
        }, as_of=AS_OF)["loan"]

        extended = self.desk.extend_loan(loan["loan_id"], extra_days=3, reason="续用")
        self.assertEqual(extended["due_date"], "2026-12-14")

        returned = self.desk.return_loan(loan["loan_id"], note="归还")
        self.assertEqual(returned["loan"]["status"], "returned")
        self.assertEqual(returned["return_receipt"]["kind"], "loan_return")
        with self.assertRaises(LendingError):
            self.desk.return_loan(loan["loan_id"])

        overdue = self.desk.apply_application({
            "borrower_id": "JIA", "branch_id": "B-NORTH", "course_id": "C1",
            "material_version_id": self.mv["prior"],
            "class_date": "2026-11-25", "due_date": "2026-12-03",
        }, as_of=AS_OF)["loan"]
        overview = self.desk.due_overview(as_of=AS_OF)
        north = next(b for b in overview["branches"] if b["branch_id"] == "B-NORTH")
        self.assertEqual(north["counts"]["overdue"], 1)
        swept = self.desk.sweep_defaults(as_of=AS_OF)
        self.assertEqual([l["loan_id"] for l in swept], [overdue["loan_id"]])
        self.assertEqual(self.desk.get_loan(overdue["loan_id"])["status"], "defaulted")

    # ----------------------------- 借用范围 ----------------------------- #
    def test_published_scope_and_cross_branch_lendability(self) -> None:
        scope = self.desk.published_scope(as_of=AS_OF)
        self.assertEqual(len(scope["versions"]), 5)

        south = self.desk.published_scope(branch_id="B-SOUTH", as_of=AS_OF)
        self.assertEqual(
            {v["material_version_id"] for v in south["versions"]},
            {self.mv["one"], self.mv["near"], self.mv["prior"]},  # 1, 1, 2 <= 2；4.25/3 排除
        )

        all_entry = next(v for v in scope["versions"] if v["material_version_id"] == self.mv["all"])
        self.assertEqual(all_entry["capacity_fit_branches"], ["B-CENTRAL", "B-NORTH"])
        # LP-ALL 属于 C2，北馆未获准 C2 -> 课程+容量双满足的只有中心馆。
        self.assertEqual(all_entry["cross_lendable_branches"], ["B-CENTRAL"])
        self.assertEqual(
            [b["branch_id"] for b in self.desk.lendable_branches(self.mv["all"])],
            ["B-CENTRAL"],
        )
        self.assertEqual(self.desk.published_manifest()["entry_count"], 5)

        # 重新开台账后范围与精度仍在。
        reopened = LendingDesk(self.root)
        scope2 = reopened.published_scope(as_of=AS_OF)
        self.assertEqual(len(scope2["versions"]), 5)
        self.assertEqual(
            next(v for v in scope2["versions"] if v["material_version_id"] == self.mv["all"])
            ["profile"]["worst_loss"],
            Decimal("4.25"),
        )

    def test_facade_aliases_share_implementation(self) -> None:
        self.assertIs(LibraryRoom, LendingDesk)
        self.assertIsInstance(LibraryRoom(self.root), LendingDesk)


if __name__ == "__main__":
    unittest.main()
