#!/usr/bin/env python3
"""教案审批台 / 分馆借阅端：端到端验收（甲留料、乙周末办课、两笔越权/篡改、
延期/退料/失约、已发表借用范围查询，以及 D1 预算重开精度例）。

全部断言通过时退出码 0；任何一步不符立即 AssertionError 并打印原因。
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scoring_room.canonical import read_json  # noqa: E402
from scoring_room.lending import LendingDesk, LendingError  # noqa: E402
from scoring_room.room import ScoringRoom  # noqa: E402

AS_OF = "2026-12-06"  # 与题目日期一致的固定当期，保证场景可复现


def load(rel: str):
    return read_json(ROOT / rel)


def check(name: str, actual, expected) -> None:
    if actual != expected:
        raise AssertionError(f"{name}: expected {expected!r}, got {actual!r}")
    print(f"PASS {name}: {actual}")


def check_true(name: str, value: bool, detail: str = "") -> None:
    if not value:
        raise AssertionError(f"{name}: 期望为真 {detail}")
    print(f"PASS {name}")


def build_scoring_store(root: Path) -> dict[str, str]:
    """用随仓的三个评分基准跑出“实际完成的评分批次”，返回 review_id 表。"""
    room = ScoringRoom(root)
    room.add_market(load("examples/one_bar/market.json"))
    room.add_declarations(load("examples/one_bar/declarations.json"))
    r_one = room.review_batch(load("examples/one_bar/batch_budget_1.json"), mode="index")

    # 随附预算重开例：门槛 0.99999999999999999 < 最坏 1，首次判退；落盘复查必须仍判退。
    near_batch = {
        "batch_id": "near-one-lending-precision",
        "market_version_id": "mv-one-bar-oh",
        "budget": "0.99999999999999999",
        "selections": ["OB-UP-1", "OB-DOWN-0"],
        "note": "预算压在 1 以下 1e-17，任何 float 往返都会把门槛抹成 1.0",
    }
    r_near = room.review_batch(near_batch, mode="direct")
    check("near-one first decision rejected", r_near["result"]["signed"], False)
    check(
        "near-one exact budget in memory",
        r_near["result"]["budget"],
        Decimal("0.99999999999999999"),
    )
    verify_near = room.verify_review(r_near["review_id"])
    check_true("near-one review verifies after persistence", verify_near["ok"], json.dumps(verify_near, ensure_ascii=False))

    room.add_market(load("examples/prior_bar/market.json"))
    room.add_declarations(load("examples/prior_bar/declarations.json"))
    r_prior = room.review_batch(load("examples/prior_bar/batch.json"), mode="index")

    room.add_market(load("examples/cross_bar_three/market.json"))
    room.add_declarations(load("examples/cross_bar_three/declarations.json"))
    r_all = room.review_batch(load("examples/cross_bar_three/batch_list_1_all.json"), mode="index")
    r_pair = room.review_batch(load("examples/cross_bar_three/batch_list_2_pair.json"), mode="index")
    r_weights = room.review_batch(
        load("examples/cross_bar_three/batch_list_4_review_weights.json"), mode="direct"
    )
    return {
        "one": r_one["review_id"],
        "near": r_near["review_id"],
        "prior": r_prior["review_id"],
        "all": r_all["review_id"],
        "pair": r_pair["review_id"],
        "weights": r_weights["review_id"],
    }


def configure_world(desk: LendingDesk) -> None:
    desk.add_course({"course_id": "COURSE-PROB-101", "title": "概率预测入门：纸面下注与模拟授课"})
    desk.add_course({"course_id": "COURSE-WEEKEND-LAB", "title": "周末障碍预测实操课"})
    desk.add_branch({
        "branch_id": "BR-CENTRAL", "name": "中心分馆（教案审批台直属）",
        "approved_courses": ["COURSE-PROB-101", "COURSE-WEEKEND-LAB"],
        "risk_capacity": "5", "classroom_slots": 1,
    })
    desk.add_branch({
        "branch_id": "BR-NORTH", "name": "北港分馆",
        "approved_courses": ["COURSE-PROB-101"],
        "risk_capacity": "10", "classroom_slots": 1,
    })
    desk.add_branch({
        "branch_id": "BR-SOUTH", "name": "南屿分馆",
        "approved_courses": ["COURSE-PROB-101", "COURSE-WEEKEND-LAB"],
        "risk_capacity": "2", "classroom_slots": 1,
    })
    desk.add_branch({
        "branch_id": "BR-PRECISION", "name": "精度分馆",
        "approved_courses": ["COURSE-PROB-101"],
        "risk_capacity": "0.99999999999999999", "classroom_slots": 1,
    })
    desk.add_borrower({"borrower_id": "B-JIA", "name": "甲老师"})
    desk.add_borrower({"borrower_id": "B-YI", "name": "乙老师"})


def publish_materials(desk: LendingDesk, ids: dict[str, str]) -> dict[str, str]:
    pubs = {}
    specs = [
        ("LP-ONE-BAR", "v1", "同棒反向预报基准教案", "COURSE-PROB-101", "one",
         {"objectives": ["识别同一根棒共享先后"], "outline": [{"section": "一、开高低收两种走法", "minutes": 25}]}),
        ("LP-NEAR", "v1", "临界预算精度教案", "COURSE-PROB-101", "near",
         {"objectives": ["门槛相等可签、差 1e-17 必退"], "outline": [{"section": "精度与复查", "minutes": 20}]}),
        ("LP-PRIOR", "v1", "前棒先上与当前棒先下共线教案", "COURSE-PROB-101", "prior",
         {"objectives": ["两单必须落在同一条两棒路线"], "outline": [{"section": "R-10 共同路线", "minutes": 30}]}),
        ("LP-CROSS-PAIR", "v1", "b1 同棒两单权重教案", "COURSE-PROB-101", "pair",
         {"objectives": ["边界预算 3 可签"], "outline": [{"section": "同棒整组损失", "minutes": 20}]}),
        ("LP-CROSS-ALL", "v1", "三笔跨棒权重综合教案", "COURSE-WEEKEND-LAB", "all",
         {"objectives": ["权重 2/3/5 全名单最坏 4.25"], "outline": [{"section": "跨棒续查与拼路线", "minutes": 40}]}),
        ("LP-WEIGHTS", "v1", "评议席等权复评教案", "COURSE-PROB-101", "weights",
         {"objectives": ["改用 1/1/1 权重最坏 1.25"], "outline": [{"section": "权重覆盖", "minutes": 15}]}),
    ]
    for material_id, version, title, course, key, content in specs:
        result = desk.publish_material_version({
            "material_id": material_id, "version": version, "title": title,
            "course_id": course, "review_id": ids[key], "content": content,
        })
        mvid = result["material"]["material_version_id"]
        pubs[key] = mvid
        profile = result["profile"]
        print(f"  发表 {mvid}: 档={profile['risk_tier']} 最坏={format(profile['worst_loss'], 'f')} "
              f"门槛={format(profile['budget_at_review'], 'f') if profile.get('budget_at_review') is not None else '-'} "
              f"路线={profile['shared_route']['route_id']}")
    return pubs


def run() -> int:
    with tempfile.TemporaryDirectory(prefix="lending-accept-") as tmp:
        root = Path(tmp) / "store"
        ids = build_scoring_store(root)
        desk = LendingDesk(root)
        configure_world(desk)
        mv = publish_materials(desk, ids)

        # ---- 生产端精确风险档断言（同棒共用最坏损失 + 当时门槛） ----
        profile_by_mv = {m["material_version_id"]: desk.get_profile(m["profile_id"]) for m in desk.list_material_versions()}
        check("LP-ONE-BAR worst exact", profile_by_mv[mv["one"]]["worst_loss"], Decimal("1"))
        check("LP-ONE-BAR tier R1", profile_by_mv[mv["one"]]["risk_tier"], "R1")
        check("LP-NEAR keeps original threshold", profile_by_mv[mv["near"]]["budget_at_review"], Decimal("0.99999999999999999"))
        check("LP-NEAR review stayed rejected", profile_by_mv[mv["near"]]["review_signed"], False)
        check("LP-PRIOR worst 2", profile_by_mv[mv["prior"]]["worst_loss"], Decimal("2"))
        check("LP-PRIOR common route R-10", profile_by_mv[mv["prior"]]["shared_route"]["bits"], "10")
        check("LP-PRIOR tier R2", profile_by_mv[mv["prior"]]["risk_tier"], "R2")
        check("LP-CROSS-PAIR worst 3", profile_by_mv[mv["pair"]]["worst_loss"], Decimal("3"))
        check("LP-CROSS-PAIR tier R3", profile_by_mv[mv["pair"]]["risk_tier"], "R3")
        check("LP-CROSS-ALL worst 4.25", profile_by_mv[mv["all"]]["worst_loss"], Decimal("4.25"))
        check("LP-CROSS-ALL tier R4", profile_by_mv[mv["all"]]["risk_tier"], "R4")
        check("LP-WEIGHTS worst 1.25", profile_by_mv[mv["weights"]]["worst_loss"], Decimal("1.25"))
        check("LP-WEIGHTS tier R2", profile_by_mv[mv["weights"]]["risk_tier"], "R2")

        # ---- 甲：材料留到本周（hold 预约）-> 经正常入口转当期正常单，实交教案+回执 ----
        rsv_jia = desk.create_reservation({
            "reservation_id": "RSV-JIA-HOLD", "kind": "hold",
            "borrower_id": "B-JIA", "branch_id": "BR-CENTRAL",
            "course_id": "COURSE-PROB-101", "material_version_id": mv["one"],
            "class_date": "2026-12-10", "hold_until": "2026-12-11",
            "note": "一份材料已经给甲留到本周",
        }, as_of=AS_OF)
        check("jia hold reservation established", rsv_jia["status"], "reserved")

        conv_jia = desk.convert_reservation("RSV-JIA-HOLD", {"due_date": "2026-12-11"}, as_of=AS_OF)
        check_true("jia hold converts to normal loan", conv_jia["accepted"], conv_jia.get("status"))
        loan_jia = conv_jia["loan"]
        receipt_jia = conv_jia["receipt"]
        check("jia loan status active", loan_jia["status"], "active")
        check("jia loan class date", loan_jia["class_date"], "2026-12-10")
        check("jia loan due", loan_jia["due_date"], "2026-12-11")
        check("jia loan tier snapshot", loan_jia["risk"]["risk_tier"], "R1")
        check("jia loan worst snapshot", loan_jia["risk"]["worst_loss"], Decimal("1"))
        check("jia loan capacity snapshot", loan_jia["risk_capacity_snapshot"], Decimal("5"))
        check_true("jia receipt carries lesson content", bool(receipt_jia["material"]["content"]["outline"]))
        claimed = desk.claim_loan(loan_jia["loan_id"], loan_jia["claim_token"])
        check_true("jia claim delivers material", claimed["material"]["material_version_id"] == mv["one"])
        try:
            desk.claim_loan(loan_jia["loan_id"], "wrong-token")
            raise AssertionError("错误领取令牌应当被拒绝")
        except LendingError:
            print("PASS jia wrong claim token rejected")

        # ---- 唯一课堂风险容量位：甲 12-10 占用同日 -> 同日正常申请被拒 ----
        conflict = desk.apply_application({
            "borrower_id": "B-YI", "branch_id": "BR-CENTRAL",
            "course_id": "COURSE-PROB-101", "material_version_id": mv["pair"],
            "class_date": "2026-12-10",
        }, as_of=AS_OF)
        check("same-day slot conflict status", conflict["status"], "classroom_capacity_occupied")
        check("same-day conflict no loan", conflict["loan_id"], None)

        # ---- 乙路线 B：接件前重新核准当期场景与容量，周末当期正常单 ----
        yi_direct = desk.apply_application({
            "borrower_id": "B-YI", "branch_id": "BR-CENTRAL",
            "course_id": "COURSE-WEEKEND-LAB", "material_version_id": mv["all"],
            "class_date": "2026-12-12", "reverify": True,
            "note": "乙承诺周末办课；接件前重新核准场景与容量",
        }, as_of=AS_OF)
        check_true("yi weekend reverify application accepted", yi_direct["accepted"], yi_direct.get("reason"))
        check("yi weekend status", yi_direct["status"], "loan_issued")
        check("yi weekend scenario check ok",
              next(c for c in yi_direct["checks"] if c["check"] == "scenario_reverified")["ok"], True)
        check("yi weekend capacity check ok",
              next(c for c in yi_direct["checks"] if c["check"] == "risk_capacity_fit")["ok"], True)
        check_true("yi weekend receipt delivered", bool(yi_direct["receipt"]["claim_token"]))

        # ---- 乙路线 A：符合条件的风险档先保下一次借料权（next_right 预约）-> 转正常单 ----
        rsv_yi_next = desk.create_reservation({
            "reservation_id": "RSV-YI-NEXT", "kind": "next_right",
            "borrower_id": "B-YI", "branch_id": "BR-CENTRAL",
            "course_id": "COURSE-PROB-101", "material_version_id": mv["weights"],
            "class_date": "2026-12-19", "hold_until": "2026-12-20",
            "note": "先用符合容量的 R2 风险档保下一次借料权",
        }, as_of=AS_OF)
        check("yi next-right reservation", rsv_yi_next["status"], "reserved")
        conv_yi = desk.convert_reservation("RSV-YI-NEXT", {}, as_of=AS_OF)
        check_true("yi next-right converts to current normal loan", conv_yi["accepted"], conv_yi.get("reason"))
        check("yi next loan tier", conv_yi["loan"]["risk"]["risk_tier"], "R2")

        # ---- 两笔越界交易都从同一个正常申请入口看结果 ----
        tamper = desk.apply_application({
            "borrower_id": "B-YI", "branch_id": "BR-CENTRAL",
            "course_id": "COURSE-PROB-101", "material_version_id": mv["one"],
            "class_date": "2026-12-20", "risk_tier": "R5", "worst_loss": "999",
            "note": "固定借阅人试图把风险档改成高档",
        }, as_of=AS_OF)
        check("tamper accepted flag", tamper["accepted"], False)
        check("tamper normal-entry status", tamper["status"], "risk_tier_mismatch")
        check("tamper creates no loan", tamper["loan_id"], None)
        tamper_check = next(c for c in tamper["checks"] if c["check"] == "risk_tier_unaltered")
        check("tamper check failed", tamper_check["ok"], False)
        check("tamper detail authoritative tier", tamper_check["detail"]["authoritative_risk_tier"], "R1")

        tamper_swap = desk.apply_application({
            "borrower_id": "B-YI", "branch_id": "BR-CENTRAL",
            "course_id": "COURSE-PROB-101", "material_version_id": mv["one"],
            "class_date": "2026-12-21",
            "risk_profile_id": profile_by_mv[mv["all"]]["profile_id"],
        }, as_of=AS_OF)
        check("profile swap also rejected", tamper_swap["status"], "risk_tier_mismatch")

        wrong_branch = desk.apply_application({
            "borrower_id": "B-YI", "branch_id": "BR-NORTH",
            "course_id": "COURSE-WEEKEND-LAB", "material_version_id": mv["pair"],
            "class_date": "2026-12-12",
            "note": "拿同一风险档换到没获准周末课的北港分馆",
        }, as_of=AS_OF)
        check("wrong branch accepted flag", wrong_branch["accepted"], False)
        check("wrong branch normal-entry status", wrong_branch["status"], "course_not_approved_for_branch")
        check("wrong branch creates no loan", wrong_branch["loan_id"], None)
        course_check = next(c for c in wrong_branch["checks"] if c["check"] == "course_approved")
        check("wrong branch course check failed", course_check["ok"], False)
        check("wrong branch still capacity-fit",
              next(c for c in wrong_branch["checks"] if c["check"] == "risk_capacity_fit")["ok"], True)

        # ---- 容量门槛：超限拒、边界相等可 ----
        over_cap = desk.apply_application({
            "borrower_id": "B-YI", "branch_id": "BR-SOUTH",
            "course_id": "COURSE-WEEKEND-LAB", "material_version_id": mv["all"],
            "class_date": "2026-12-12",
        }, as_of=AS_OF)
        check("over capacity status", over_cap["status"], "risk_capacity_exceeded")
        boundary = desk.apply_application({
            "borrower_id": "B-JIA", "branch_id": "BR-SOUTH",
            "course_id": "COURSE-PROB-101", "material_version_id": mv["prior"],
            "class_date": "2026-12-13",
        }, as_of=AS_OF)
        check("boundary equality (2<=2) accepted", boundary["accepted"], True)
        check("boundary loan status", boundary["status"], "loan_issued")

        # ---- 两个账面精度：极端容量门槛落盘重开仍按原门槛拒 ----
        precision_payload = {
            "borrower_id": "B-YI", "branch_id": "BR-PRECISION",
            "course_id": "COURSE-PROB-101", "material_version_id": mv["near"],
            "class_date": "2026-12-12",
        }
        prec = desk.apply_application(precision_payload, as_of=AS_OF)
        check("precision capacity rejection", prec["status"], "risk_capacity_exceeded")
        desk_reopened = LendingDesk(root)
        check("precision capacity reopens exact", desk_reopened.get_branch("BR-PRECISION")["risk_capacity"],
              Decimal("0.99999999999999999"))
        prec_again = desk_reopened.apply_application(precision_payload, as_of=AS_OF)
        check("precision rejection stable after reopen", prec_again["status"], "risk_capacity_exceeded")

        # ---- 生命周期：甲延期 -> 退料 ----
        extended = desk.extend_loan(loan_jia["loan_id"], extra_days=3, reason="甲的课堂需要续用三天", as_of=AS_OF)
        check("jia extended due", extended["due_date"], "2026-12-14")
        returned = desk.return_loan(loan_jia["loan_id"], note="课后完好归还", condition="完好")
        check("jia returned status", returned["loan"]["status"], "returned")
        check("return receipt kind", returned["return_receipt"]["kind"], "loan_return")
        try:
            desk.extend_loan(loan_jia["loan_id"], extra_days=1)
            raise AssertionError("已退料单不应再延期")
        except LendingError:
            print("PASS returned loan cannot be extended")

        # ---- 失约：过期未退 -> 到期数可见 -> sweep 登记失约 ----
        default_loan = desk.apply_application({
            "borrower_id": "B-JIA", "branch_id": "BR-NORTH",
            "course_id": "COURSE-PROB-101", "material_version_id": mv["prior"],
            "class_date": "2026-11-25", "due_date": "2026-12-03",
        }, as_of=AS_OF)
        check("past-due loan issued", default_loan["accepted"], True)
        overview_before = desk.due_overview(as_of=AS_OF)
        north_before = next(b for b in overview_before["branches"] if b["branch_id"] == "BR-NORTH")
        check("north overdue count before sweep", north_before["counts"]["overdue"], 1)
        check("overdue list contains loan", north_before["overdue"][0]["loan_id"], default_loan["loan_id"])
        swept = desk.sweep_defaults(as_of=AS_OF)
        check("sweep marks the overdue loan", [l["loan_id"] for l in swept], [default_loan["loan_id"]])
        overview_after = desk.due_overview(as_of=AS_OF)
        north_after = next(b for b in overview_after["branches"] if b["branch_id"] == "BR-NORTH")
        check("north defaulted count after sweep", north_after["counts"]["defaulted"], 1)

        # ---- 已发表借用范围查询 ----
        scope = desk.published_scope(as_of=AS_OF)
        check("published version count", len(scope["versions"]), 6)
        central_scope = desk.published_scope(branch_id="BR-CENTRAL", as_of=AS_OF)
        central_ids = {v["material_version_id"] for v in central_scope["versions"]}
        check("central can lend all six (cap 5)", central_ids == set(mv.values()), True)
        south_scope = desk.published_scope(branch_id="BR-SOUTH", as_of=AS_OF)
        south_ids = {v["material_version_id"] for v in south_scope["versions"]}
        check("south exact capacity set", south_ids, {mv["one"], mv["near"], mv["weights"], mv["prior"]})
        all_entry = next(v for v in scope["versions"] if v["material_version_id"] == mv["all"])
        check("cross-all capacity-fit branches", all_entry["capacity_fit_branches"],
              ["BR-CENTRAL", "BR-NORTH"])
        check("cross-all course+capacity cross-lendable", all_entry["cross_lendable_branches"],
              ["BR-CENTRAL"])
        check("lendable_branches API for cross-all",
              [b["branch_id"] for b in desk.lendable_branches(mv["all"])], ["BR-CENTRAL"])
        check("lendable_versions south ids",
              {item["material"]["material_version_id"] for item in desk.lendable_versions("BR-SOUTH")},
              {mv["one"], mv["near"], mv["weights"], mv["prior"]})
        manifest = desk.published_manifest()
        check("scope manifest entries", manifest["entry_count"], 6)

        # ---- 落盘重开：台账状态与精度一致；申请审计可查 ----
        desk3 = LendingDesk(root)
        check("reopen jia loan returned", desk3.get_loan(loan_jia["loan_id"])["status"], "returned")
        check("reopen cross-all worst", desk3.get_profile(
            profile_by_mv[mv["all"]]["profile_id"])["worst_loss"], Decimal("4.25"))
        app_statuses = [a["status"] for a in desk3.list_applications()]
        check_true("audit contains tamper result", "risk_tier_mismatch" in app_statuses)
        check_true("audit contains wrong-branch result", "course_not_approved_for_branch" in app_statuses)

        # ---- CLI 正常入口（子进程）：两笔交易与 scope 查询都走命令行 ----
        cli_tamper = root / "cli_tamper.json"
        cli_tamper.write_text(json.dumps({
            "borrower_id": "B-YI", "branch_id": "BR-CENTRAL",
            "course_id": "COURSE-PROB-101", "material_version_id": mv["one"],
            "class_date": "2026-12-22", "risk_tier": "R9",
        }, ensure_ascii=False), encoding="utf-8")
        proc = subprocess.run(
            [sys.executable, "-B", "-m", "scoring_room", "loan", "apply",
             str(cli_tamper), "--store", str(root), "--json"],
            cwd=ROOT, capture_output=True, text=True,
        )
        check("cli tamper exit code", proc.returncode, 0)
        cli_result = json.loads(proc.stdout)
        check("cli tamper result status", cli_result["status"], "risk_tier_mismatch")
        check("cli tamper accepted false", cli_result["accepted"], False)

        proc_scope = subprocess.run(
            [sys.executable, "-B", "-m", "scoring_room", "scope",
             "--branch", "BR-SOUTH", "--store", str(root), "--json"],
            cwd=ROOT, capture_output=True, text=True,
        )
        check("cli scope exit code", proc_scope.returncode, 0, )
        cli_scope = json.loads(proc_scope.stdout)
        check("cli scope south count", len(cli_scope["versions"]), 4)

        proc_scope_text = subprocess.run(
            [sys.executable, "-B", "-m", "scoring_room", "scope",
             "--store", str(root)],
            cwd=ROOT, capture_output=True, text=True,
        )
        check("cli scope text exit", proc_scope_text.returncode, 0)
        check_true("cli scope text mentions published scope", "已发表借用范围" in proc_scope_text.stdout)

        # ---- 随附 D1 预算重开例仍然通过（旧起点工作树之外的当前代码） ----
        d1 = subprocess.run(
            [sys.executable, str(ROOT / "known_issues" / "rounding.py")],
            cwd=ROOT, capture_output=True, text=True,
        )
        check("D1 reopen reproducer exit", d1.returncode, 0)
        check_true("D1 control line printed", "Control: online calculation" in d1.stdout)

    print("\nLENDING ACCEPTANCE OK: 风险档生产、甲/乙当期正常单、两笔入口拒退、"
          "延期/退料/失约与借用范围查询全部通过。")
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
