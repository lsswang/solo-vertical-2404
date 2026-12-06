"""教案审批台 / 分馆借阅端。

两条账面精度之一的“模拟授课”台账：

* 生产端 :class:`LendingDesk.publish_material_version` 只从**实际完成并落盘的
  评分批次**（``reviews/rev_*.json``）建立精确风险档。风险值直接取评分引擎在
  同一条完整共享路线下求出的 ``worst_loss``（Decimal，绝不经过 float），并按
  精确档表给出风险档；当时的损失预算作为 ``budget_at_review`` 原样保留，使原
  评审日后仍能按当时门槛复查。
* 借阅端 :meth:`LendingDesk.apply_application` 是唯一的正常申请入口：分馆课程
  授权、风险档防篡改、当期场景复核、分馆唯一课堂风险容量（精确损失上限 + 同日
  课堂位）全部在这里出结果；受理后实交可领取的教案正文与回执。
* 预约（留料 / 保下一次借料权）、延期、退料、失约与“已发表借用范围”查询都在
  同一台账内完成。

所有持久化沿用 :mod:`scoring_room.canonical` 的精确 Decimal JSON 编解码。
"""

from __future__ import annotations

import re
import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Optional, Sequence

from .canonical import D, now_iso, read_json, sha256_json, sha256_text, write_json
from .errors import ScoringRoomError
from .room import ScoringRoom

LENDING_SCHEMA = "library-lending/v1"
BRANCH_SCHEMA = "library-branch/v1"
BORROWER_SCHEMA = "library-borrower/v1"
COURSE_SCHEMA = "library-course/v1"
MATERIAL_SCHEMA = "library-material-version/v1"
PROFILE_SCHEMA = "library-risk-profile/v1"
APPLICATION_SCHEMA = "library-application/v1"
LOAN_SCHEMA = "library-loan/v1"
RECEIPT_SCHEMA = "library-receipt/v1"
RESERVATION_SCHEMA = "library-reservation/v1"
EVENT_SCHEMA = "library-lending-event/v1"
SCOPE_SCHEMA = "library-published-scope/v1"

#: 默认精确风险档表：档界是“该档可承载的最大最坏损失（含边界）”。
#: 与记分规则一致，``worst_loss == cap`` 视为满足。
DEFAULT_TIER_LADDER: tuple[dict[str, Any], ...] = (
    {"tier": "R1", "label": "低风险档", "cap": Decimal("1")},
    {"tier": "R2", "label": "较低风险档", "cap": Decimal("2")},
    {"tier": "R3", "label": "中风险档", "cap": Decimal("4")},
    {"tier": "R4", "label": "较高风险档", "cap": Decimal("8")},
    {"tier": "R5", "label": "高风险档", "cap": None},
)

#: 申请检查项 -> 业务拒绝状态码（正常入口返回结构化结果，不抛异常）。
CHECK_STATUS = {
    "borrower_registered": "borrower_not_registered",
    "branch_registered": "branch_not_registered",
    "course_approved": "course_not_approved_for_branch",
    "material_published": "material_not_published",
    "risk_profile_bound": "risk_profile_missing",
    "risk_tier_unaltered": "risk_tier_mismatch",
    "scenario_reverified": "scenario_reverify_failed",
    "risk_capacity_fit": "risk_capacity_exceeded",
    "classroom_slot_available": "classroom_capacity_occupied",
}

STATUS_MESSAGE = {
    "loan_issued": "申请受理：教案与回执已交付。",
    "borrower_not_registered": "借阅人未在借阅端登记，不能从正常申请入口借料。",
    "branch_not_registered": "分馆未在借阅端登记。",
    "course_not_approved_for_branch": "该分馆未获准举办此课程（课堂用途），同一风险档也不能跨馆换用。",
    "material_not_published": "教案版本尚未发表，不在已发表借用范围内。",
    "risk_profile_missing": "教案版本没有绑定已完成评分批次的风险档。",
    "risk_tier_mismatch": "申请单携带的风险档/风险值与生产端发表的权威风险档不一致；风险档只能由评分批次生成，借阅人不得改动。",
    "scenario_reverify_failed": "接件前重新核准当期场景未通过：原评分批次复查不一致。",
    "risk_capacity_exceeded": "精确最坏损失超过该分馆仅有的一项课堂风险容量；边界相等才可借。",
    "classroom_capacity_occupied": "该分馆同一办课日的课堂风险容量位已被占用，可改用预约保下一次借料权或改期。",
    "application_invalid": "申请单缺少必要字段。",
}


class LendingError(ScoringRoomError):
    """借阅台账操作错误（配置/生命周期状态等硬错误）。"""


# --------------------------------------------------------------------------- #
# 小工具
# --------------------------------------------------------------------------- #

def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _safe_name(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", str(value))


def first_key(payload: dict[str, Any], keys: Sequence[str]) -> Any:
    for key in keys:
        if key in payload and payload[key] is not None:
            return payload[key]
    return None


def parse_date(value: Any, field: str = "日期") -> Optional[date]:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip()[:10])
    except ValueError as exc:
        raise LendingError(f"{field}必须是 YYYY-MM-DD 日期，收到 {value!r}") from exc


def iso_date(value: Optional[date]) -> Optional[str]:
    return value.isoformat() if isinstance(value, date) else None


def windows_overlap(start_a: date, end_a: date, start_b: date, end_b: date) -> bool:
    return start_a <= end_b and start_b <= end_a


def normalize_ladder(ladder: Optional[Sequence[dict[str, Any]]]) -> tuple[dict[str, Any], ...]:
    if not ladder:
        return DEFAULT_TIER_LADDER
    normalized: list[dict[str, Any]] = []
    for item in ladder:
        if isinstance(item, str):
            normalized.append({"tier": item, "label": item, "cap": None})
            continue
        tier = str(first_key(item, ("tier", "risk_tier", "level", "code")) or f"R{len(normalized) + 1}")
        label = str(first_key(item, ("label", "name", "name_zh")) or tier)
        cap_raw = first_key(item, ("max_loss", "cap", "capacity", "ceiling", "upper"))
        cap = None if cap_raw is None else D(cap_raw)
        normalized.append({"tier": tier, "label": label, "cap": cap})
    if not normalized:
        return DEFAULT_TIER_LADDER
    # 最后一档若没有上界，补成开放档；否则保持调用方给定的精确档界。
    if normalized[-1]["cap"] is not None:
        normalized.append({"tier": f"R{len(normalized) + 1}", "label": "超出档表", "cap": None})
    return tuple(normalized)


def tier_for_loss(loss: Decimal, ladder: Sequence[dict[str, Any]]) -> tuple[str, Optional[Decimal]]:
    """返回 ``(档号, 该档精确上界)``；按档表顺序取第一个 ``loss <= cap`` 的档。"""
    for band in ladder:
        cap = band["cap"]
        if cap is None or loss <= cap:
            return band["tier"], cap
    last = ladder[-1]
    return last["tier"], last["cap"]


def normalize_application_request(payload: dict[str, Any]) -> dict[str, Any]:
    """把宽松别名的申请单归一化为内部请求（不做业务裁决）。"""
    if not isinstance(payload, dict):
        raise LendingError("借阅申请必须是 JSON 对象")

    borrower_id = first_key(payload, ("borrower_id", "borrower", "reader_id", "patron_id", "user_id", "借阅人", "借阅人编号"))
    branch_id = first_key(payload, ("branch_id", "branch", "library_id", "分馆", "分馆编号", "图书馆"))
    course_id = first_key(payload, ("course_id", "course", "purpose", "class_purpose", "usage", "课堂用途", "课程", "课程编号"))

    mvid = first_key(payload, ("material_version_id", "material_version", "plan_version_id", "lesson_plan_version_id", "教案版本", "教案版本号"))
    material_id = first_key(payload, ("material_id", "material", "plan_id", "lesson_plan_id", "教案", "教案编号"))
    version = first_key(payload, ("version", "material_version_label", "plan_version", "版本"))
    if mvid is None and material_id is not None:
        mvid = f"{material_id}@{version or 'v1'}"

    profile_assert = first_key(payload, ("risk_profile_id", "profile_id", "risk_profile"))
    tier_assert = first_key(payload, ("risk_tier", "tier", "risk_level", "risk_grade", "风险档", "风险等级"))
    loss_assert_raw = first_key(payload, ("worst_loss", "risk_loss", "max_loss", "worst_case_loss", "最坏损失"))
    loss_assert = None if loss_assert_raw is None else D(loss_assert_raw)

    class_date = parse_date(first_key(payload, ("class_date", "session_date", "usage_date", "date", "办课日期", "上课日期")), "办课日期")
    usage_end = parse_date(first_key(payload, ("usage_end_date", "session_end_date", "usage_end", "用课截止日")), "用课截止日期")
    due_date = parse_date(first_key(payload, ("due_date", "due_at", "return_due_date", "到期日", "应还日期", "到期")), "到期日")
    loan_days_raw = first_key(payload, ("loan_days", "duration_days", "borrow_days", "借期天数"))
    loan_days = None if loan_days_raw is None else int(loan_days_raw)

    reverify_raw = first_key(payload, ("reverify", "recheck_scenario", "verify_scenario", "reverify_on_intake", "重新核准", "接件复核"))
    if isinstance(reverify_raw, str):
        reverify = reverify_raw.strip().lower() in {"1", "true", "yes", "y", "是", "真"}
    else:
        reverify = None if reverify_raw is None else bool(reverify_raw)

    reservation_id = first_key(payload, ("reservation_id", "hold_id", "reserve_id", "预约编号"))
    purpose_note = first_key(payload, ("note", "reason", "remark", "备注"))

    return {
        "borrower_id": str(borrower_id) if borrower_id is not None else None,
        "branch_id": str(branch_id) if branch_id is not None else None,
        "course_id": str(course_id) if course_id is not None else None,
        "material_version_id": str(mvid) if mvid is not None else None,
        "material_id": str(material_id) if material_id is not None else None,
        "version": str(version) if version is not None else None,
        "profile_id_assert": str(profile_assert) if profile_assert is not None else None,
        "risk_tier_assert": str(tier_assert) if tier_assert is not None else None,
        "worst_loss_assert": loss_assert,
        "class_date": class_date,
        "usage_end_date": usage_end,
        "due_date": due_date,
        "loan_days": loan_days,
        "reverify": reverify,
        "reservation_id": str(reservation_id) if reservation_id is not None else None,
        "note": str(purpose_note) if purpose_note is not None else None,
    }


# --------------------------------------------------------------------------- #
# 台账门面
# --------------------------------------------------------------------------- #

class LendingDesk:
    """教案审批台 + 分馆借阅端的离线台账门面。

    与 :class:`scoring_room.room.ScoringRoom` 共用同一个 ``--store`` 根目录：
    评分成绩在 ``<root>/reviews``，借阅台账在 ``<root>/lending``。
    """

    def __init__(
        self,
        root: str | Path = "./scoring_room_data",
        *,
        scoring: Optional[ScoringRoom] = None,
        tier_ladder: Optional[Sequence[dict[str, Any]]] = None,
        reverify_on_intake: bool = True,
    ) -> None:
        self.root = Path(root)
        self.dir = self.root / "lending"
        for sub in (
            "branches",
            "borrowers",
            "courses",
            "materials",
            "profiles",
            "reservations",
            "applications",
            "loans",
            "receipts",
            "events",
            "scope",
        ):
            (self.dir / sub).mkdir(parents=True, exist_ok=True)
        self.scoring = scoring or ScoringRoom(self.root)
        self.tier_ladder = normalize_ladder(tier_ladder)
        self.reverify_on_intake = bool(reverify_on_intake)

    # ----------------------------- 基础存储 ----------------------------- #
    def _path(self, sub: str, entity_id: str) -> Path:
        return self.dir / sub / f"{_safe_name(entity_id)}.json"

    def _write(self, sub: str, record: dict[str, Any], entity_id: str) -> dict[str, Any]:
        write_json(self._path(sub, entity_id), record)
        return record

    def _read(self, sub: str, entity_id: str) -> dict[str, Any]:
        path = self._path(sub, entity_id)
        if not path.exists():
            raise LendingError(f"借阅台账中找不到 {sub.strip('s')} 记录: {entity_id}")
        return read_json(path)

    def _scan(self, sub: str) -> list[dict[str, Any]]:
        return [read_json(path) for path in sorted((self.dir / sub).glob("*.json"))]

    def _safe_read(self, sub: str, entity_id: Optional[str]) -> Optional[dict[str, Any]]:
        if not entity_id:
            return None
        path = self._path(sub, entity_id)
        return read_json(path) if path.exists() else None

    def _today(self, as_of: Any = None) -> date:
        if as_of is None:
            return datetime.now().date()
        return parse_date(as_of, "as_of")

    # ----------------------------- 分馆 / 借阅人 / 课程 ----------------------------- #
    def add_branch(self, payload: dict[str, Any]) -> dict[str, Any]:
        branch_id = first_key(payload, ("branch_id", "branch", "library_id", "id", "分馆编号", "分馆"))
        if not branch_id:
            raise LendingError("分馆配置缺少 branch_id")
        branch_id = str(branch_id)
        capacity_raw = first_key(
            payload,
            ("risk_capacity", "classroom_risk_capacity", "capacity", "risk_budget", "课堂风险容量"),
        )
        if capacity_raw is None:
            raise LendingError(f"分馆 {branch_id} 必须给出仅有的一项课堂风险容量 risk_capacity")
        capacity = D(capacity_raw)
        if capacity < 0:
            raise LendingError(f"分馆 {branch_id} 风险容量不能为负")
        slots_raw = first_key(payload, ("classroom_slots", "slots", "concurrent_sessions", "课堂容量位"))
        slots = int(slots_raw or 1)
        if slots < 1:
            raise LendingError(f"分馆 {branch_id} 课堂容量位至少为 1")
        courses = first_key(payload, ("approved_courses", "courses", "course_ids", "获准课程")) or []
        if isinstance(courses, str):
            courses = [courses]
        record = {
            "schema": BRANCH_SCHEMA,
            "branch_id": branch_id,
            "name": str(first_key(payload, ("name", "branch_name", "分馆名称")) or branch_id),
            "approved_courses": [str(c) for c in courses],
            "risk_capacity": capacity,
            "classroom_slots": slots,
            "note": payload.get("note") or payload.get("备注"),
            "created_at": now_iso(),
            "updated_at": now_iso(),
        }
        path = self._path("branches", branch_id)
        if path.exists():
            existing = read_json(path)
            same = (
                existing.get("name") == record["name"]
                and list(existing.get("approved_courses", [])) == record["approved_courses"]
                and D(existing.get("risk_capacity")) == capacity
                and int(existing.get("classroom_slots", 1)) == slots
            )
            if same:
                return existing
            raise LendingError(
                f"分馆 {branch_id} 已存在且配置不同；分馆容量/授权变更请调用 update_branch。"
            )
        return self._write("branches", record, branch_id)

    def update_branch(self, branch_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        record = self.get_branch(branch_id)
        if "name" in patch:
            record["name"] = str(patch["name"])
        if patch.get("approved_courses") is not None or patch.get("courses") is not None:
            courses = patch.get("approved_courses") or patch.get("courses")
            if isinstance(courses, str):
                courses = [courses]
            record["approved_courses"] = [str(c) for c in courses]
        cap_raw = patch.get("risk_capacity") or patch.get("capacity")
        if cap_raw is not None:
            cap = D(cap_raw)
            if cap < 0:
                raise LendingError("风险容量不能为负")
            record["risk_capacity"] = cap
        if patch.get("classroom_slots") is not None:
            slots = int(patch["classroom_slots"])
            if slots < 1:
                raise LendingError("课堂容量位至少为 1")
            record["classroom_slots"] = slots
        if patch.get("note") is not None:
            record["note"] = patch["note"]
        record["updated_at"] = now_iso()
        return self._write("branches", record, branch_id)

    def get_branch(self, branch_id: str) -> dict[str, Any]:
        return self._read("branches", branch_id)

    def list_branches(self) -> list[dict[str, Any]]:
        return self._scan("branches")

    def add_borrower(self, payload: dict[str, Any]) -> dict[str, Any]:
        borrower_id = first_key(payload, ("borrower_id", "borrower", "reader_id", "patron_id", "user_id", "借阅人编号", "借阅人"))
        if not borrower_id:
            raise LendingError("借阅人登记缺少 borrower_id")
        borrower_id = str(borrower_id)
        record = {
            "schema": BORROWER_SCHEMA,
            "borrower_id": borrower_id,
            "name": str(first_key(payload, ("name", "borrower_name", "reader_name", "姓名")) or borrower_id),
            "home_branch_id": (
                str(first_key(payload, ("home_branch_id", "branch_id", "所属分馆")))
                if first_key(payload, ("home_branch_id", "branch_id", "所属分馆")) is not None
                else None
            ),
            "note": payload.get("note") or payload.get("备注"),
            "registered_at": now_iso(),
        }
        path = self._path("borrowers", borrower_id)
        if path.exists():
            return read_json(path)
        return self._write("borrowers", record, borrower_id)

    def get_borrower(self, borrower_id: str) -> dict[str, Any]:
        return self._read("borrowers", borrower_id)

    def list_borrowers(self) -> list[dict[str, Any]]:
        return self._scan("borrowers")

    def add_course(self, payload: dict[str, Any]) -> dict[str, Any]:
        course_id = first_key(payload, ("course_id", "course", "id", "课程编号", "课程"))
        if not course_id:
            raise LendingError("课程登记缺少 course_id")
        course_id = str(course_id)
        record = {
            "schema": COURSE_SCHEMA,
            "course_id": course_id,
            "title": str(first_key(payload, ("title", "name", "course_name", "课程名称")) or course_id),
            "note": payload.get("note"),
            "registered_at": now_iso(),
        }
        return self._write("courses", record, course_id)

    def list_courses(self) -> list[dict[str, Any]]:
        return self._scan("courses")

    # ----------------------------- 生产端：风险档与教案版本 ----------------------------- #
    def build_profile_from_review(
        self,
        *,
        material_version_id: str,
        material_id: str,
        version: str,
        review_id: str,
        tier_ladder: Optional[Sequence[dict[str, Any]]] = None,
    ) -> dict[str, Any]:
        """从一条实际完成并落盘的评分批次成绩建立精确风险档。"""
        review = self.scoring.get_review(review_id)
        result = review.get("result", {})
        if result.get("status") == "undetermined" or "worst_loss" not in result:
            raise LendingError(
                f"评分批次 {review_id} 含断档/截止未定件，未形成整组最坏损失；"
                "只有实际完成的评分批次才能建立教学风险档。"
            )
        worst_loss = D(result["worst_loss"])
        budget = D(result.get("budget") if result.get("budget") is not None else result.get("batch", {}).get("budget"))
        ladder = normalize_ladder(tier_ladder) if tier_ladder is not None else self.tier_ladder
        tier, tier_cap = tier_for_loss(worst_loss, ladder)
        route = result.get("worst_case", {}).get("route", {}) or {}
        refs = review.get("input_refs", {})
        profile_id = "rp_" + sha256_text(
            f"{material_version_id}|{review_id}|{format(worst_loss, 'f')}|{tier}"
        )[:16]
        profile = {
            "schema": PROFILE_SCHEMA,
            "profile_id": profile_id,
            "material_version_id": material_version_id,
            "material_id": material_id,
            "version": version,
            "basis": "completed_scoring_batch",
            "review_id": review_id,
            "batch_id": result.get("batch", {}).get("batch_id"),
            "evaluation_mode": review.get("evaluation_mode"),
            "market_version_id": refs.get("market_version_id", result.get("market_version_id")),
            "market_version_hash": refs.get("market_version_hash", result.get("market_version_hash")),
            "worst_loss": worst_loss,
            "budget_at_review": budget,
            "budget_margin": (
                D(result["budget_margin"]) if result.get("budget_margin") is not None else budget - worst_loss
            ),
            "review_decision": result.get("decision"),
            "review_status": result.get("status"),
            "review_signed": bool(result.get("signed")),
            "shared_route": {
                "route_id": route.get("route_id"),
                "bits": route.get("bits"),
                "rule": "同一条完整可行路线、同一根棒内所有订单共享同一先后位",
            },
            "exhaustive_worst_route_ids": (
                result.get("exhaustive_crosscheck", {}) or {}
            ).get("worst_route_ids", []),
            "tier_ladder": list(ladder),
            "risk_tier": tier,
            "tier_cap": tier_cap,
            "created_at": now_iso(),
        }
        return self._write("profiles", profile, profile_id)

    def build_inline_profile(
        self,
        *,
        material_version_id: str,
        material_id: str,
        version: str,
        payload: dict[str, Any],
        tier_ladder: Optional[Sequence[dict[str, Any]]] = None,
    ) -> dict[str, Any]:
        """为已在外部完成评估的材料直接登记精确风险档（仍要求精确数值）。"""
        worst_raw = first_key(payload, ("worst_loss", "risk_loss", "max_loss", "最坏损失"))
        if worst_raw is None:
            raise LendingError(f"教案版本 {material_version_id} 缺少精确 worst_loss，无法建立风险档")
        worst_loss = D(worst_raw)
        ladder = normalize_ladder(tier_ladder) if tier_ladder is not None else self.tier_ladder
        tier, tier_cap = tier_for_loss(worst_loss, ladder)
        asserted_tier = first_key(payload, ("risk_tier", "tier", "risk_level", "风险档"))
        if asserted_tier is not None:
            tier = str(asserted_tier)
        budget_raw = first_key(payload, ("budget", "budget_at_review", "threshold", "当时门槛"))
        budget = D(budget_raw) if budget_raw is not None else None
        review_id = payload.get("review_id") or payload.get("review")
        profile_id = "rp_" + sha256_text(
            f"{material_version_id}|inline|{format(worst_loss, 'f')}|{tier}"
        )[:16]
        profile = {
            "schema": PROFILE_SCHEMA,
            "profile_id": profile_id,
            "material_version_id": material_version_id,
            "material_id": material_id,
            "version": version,
            "basis": "inline_completed_assessment",
            "review_id": str(review_id) if review_id else None,
            "batch_id": payload.get("batch_id"),
            "market_version_id": payload.get("market_version_id"),
            "market_version_hash": payload.get("market_version_hash"),
            "evaluation_mode": payload.get("evaluation_mode"),
            "worst_loss": worst_loss,
            "budget_at_review": budget,
            "budget_margin": (budget - worst_loss) if budget is not None else None,
            "review_decision": payload.get("decision"),
            "review_status": payload.get("status"),
            "review_signed": bool(payload.get("signed")) if payload.get("signed") is not None else None,
            "shared_route": {
                "route_id": payload.get("route_id"),
                "bits": payload.get("bits"),
                "rule": "同一条完整可行路线、同一根棒内所有订单共享同一先后位",
            },
            "exhaustive_worst_route_ids": payload.get("worst_route_ids", []),
            "tier_ladder": list(ladder),
            "risk_tier": tier,
            "tier_cap": tier_cap,
            "created_at": now_iso(),
        }
        return self._write("profiles", profile, profile_id)

    def publish_material_version(self, payload: dict[str, Any]) -> dict[str, Any]:
        """生产端发表一个教案版本，并为其绑定精确风险档（进入已发表借用范围）。

        典型 payload::

            {"material_id": "LP-WEEKEND", "version": "v1",
             "title": "周末概率公开课", "course_id": "COURSE-WEEKEND-LAB",
             "content": {"outline": [...]}, "review_id": "rev_..."}
        """
        if not isinstance(payload, dict):
            raise LendingError("教案发表载荷必须是 JSON 对象")
        material_id = first_key(payload, ("material_id", "material", "plan_id", "lesson_plan_id", "教案编号"))
        if not material_id:
            raise LendingError("教案发表缺少 material_id")
        material_id = str(material_id)
        version = str(first_key(payload, ("version", "material_version_label", "plan_version", "版本")) or "v1")
        mvid = str(
            first_key(payload, ("material_version_id", "material_version", "教案版本号"))
            or f"{material_id}@{version}"
        )
        title = str(first_key(payload, ("title", "name", "教案标题")) or material_id)
        course_id = first_key(payload, ("course_id", "course", "课程"))
        course_id = str(course_id) if course_id is not None else None
        content = payload.get("content")
        if content is None:
            content = {
                "title": title,
                "objectives": payload.get("objectives", []),
                "outline": payload.get("outline", []),
                "sections": payload.get("sections", []),
            }

        review_id = first_key(payload, ("review_id", "review", "review_ref", "评分批次"))
        ladder = payload.get("tier_ladder") or payload.get("risk_tier_ladder")
        if review_id:
            profile = self.build_profile_from_review(
                material_version_id=mvid,
                material_id=material_id,
                version=version,
                review_id=str(review_id),
                tier_ladder=ladder,
            )
        else:
            profile = self.build_inline_profile(
                material_version_id=mvid,
                material_id=material_id,
                version=version,
                payload=payload,
                tier_ladder=ladder,
            )

        published = bool(payload.get("published", True))
        record = {
            "schema": MATERIAL_SCHEMA,
            "material_id": material_id,
            "version": version,
            "material_version_id": mvid,
            "title": title,
            "course_id": course_id,
            "content": content,
            "profile_id": profile["profile_id"],
            "review_id": profile.get("review_id"),
            "published": published,
            "publisher": str(first_key(payload, ("publisher", "published_by", "审批人")) or "lesson-plan-production"),
            "created_at": now_iso(),
            "published_at": now_iso() if published else None,
            "material_hash": sha256_text(
                f"{mvid}|{sha256_json({'title': title, 'course_id': course_id, 'content': content})}"
            ),
        }
        self._write("materials", record, mvid)
        if published:
            self._rebuild_scope_manifest()
        return {"material": record, "profile": profile}

    def get_material_version(self, material_version_id: str) -> dict[str, Any]:
        record = self._safe_read("materials", material_version_id)
        if record is None:
            # 兼容文件名转义差异：按 material_version_id 扫描。
            for candidate in self._scan("materials"):
                if candidate.get("material_version_id") == material_version_id:
                    return candidate
            raise LendingError(f"找不到教案版本 {material_version_id}")
        return record

    def list_material_versions(self, *, published_only: bool = False) -> list[dict[str, Any]]:
        records = self._scan("materials")
        if published_only:
            records = [m for m in records if m.get("published")]
        return sorted(records, key=lambda m: (m.get("material_id", ""), m.get("version", "")))

    def get_profile(self, profile_id: str) -> dict[str, Any]:
        return self._read("profiles", profile_id)

    def list_profiles(self) -> list[dict[str, Any]]:
        return self._scan("profiles")

    # ----------------------------- 已发表借用范围 ----------------------------- #
    def _rebuild_scope_manifest(self) -> dict[str, Any]:
        entries = []
        for material in self.list_material_versions(published_only=True):
            profile = self._safe_read("profiles", material["profile_id"])
            entries.append(
                {
                    "material_version_id": material["material_version_id"],
                    "material_id": material["material_id"],
                    "version": material["version"],
                    "title": material.get("title"),
                    "course_id": material.get("course_id"),
                    "profile_id": material["profile_id"],
                    "risk_tier": profile.get("risk_tier") if profile else None,
                    "worst_loss": profile.get("worst_loss") if profile else None,
                    "review_id": material.get("review_id"),
                    "published_at": material.get("published_at"),
                }
            )
        manifest = {
            "schema": SCOPE_SCHEMA,
            "scope_name": "已发表教案借用范围",
            "updated_at": now_iso(),
            "entry_count": len(entries),
            "entries": entries,
        }
        write_json(self.dir / "scope" / "published.json", manifest)
        return manifest

    def published_manifest(self) -> dict[str, Any]:
        path = self.dir / "scope" / "published.json"
        if not path.exists():
            return self._rebuild_scope_manifest()
        return read_json(path)

    def published_scope(
        self,
        branch_id: Optional[str] = None,
        course_id: Optional[str] = None,
        as_of: Any = None,
    ) -> dict[str, Any]:
        """已发表借用范围：发表版本 + 精确风险档 + 各分馆可借性 + 当前借用足迹。"""
        as_of_date = self._today(as_of)
        branches = self.list_branches()
        branch_by_id = {b["branch_id"]: b for b in branches}
        versions: list[dict[str, Any]] = []
        for material in self.list_material_versions(published_only=True):
            profile = self.get_profile(material["profile_id"])
            fit_branches = [
                b["branch_id"]
                for b in branches
                if profile["worst_loss"] <= D(b["risk_capacity"])
            ]
            course_branches = [
                b["branch_id"]
                for b in branches
                if not material.get("course_id") or material["course_id"] in b.get("approved_courses", [])
            ]
            cross_lendable = sorted(set(fit_branches) & set(course_branches))
            entry = {
                "material_version_id": material["material_version_id"],
                "material_id": material["material_id"],
                "version": material["version"],
                "title": material.get("title"),
                "course_id": material.get("course_id"),
                "published_at": material.get("published_at"),
                "profile": {
                    "profile_id": profile["profile_id"],
                    "risk_tier": profile["risk_tier"],
                    "tier_label": next(
                        (b.get("label") for b in profile.get("tier_ladder", []) if b.get("tier") == profile["risk_tier"]),
                        None,
                    ),
                    "worst_loss": profile["worst_loss"],
                    "budget_at_review": profile.get("budget_at_review"),
                    "review_signed": profile.get("review_signed"),
                    "review_id": profile.get("review_id"),
                    "shared_route": profile.get("shared_route"),
                },
                "capacity_fit_branches": fit_branches,
                "course_approved_branches": course_branches,
                "cross_lendable_branches": cross_lendable,
            }
            versions.append(entry)

        scope = {
            "schema": SCOPE_SCHEMA,
            "generated_at": now_iso(),
            "as_of": iso_date(as_of_date),
            "rule": (
                "正式跨馆借出须同时满足：教案版本已发表并绑定已完成评分批次的精确风险档；"
                "profile.worst_loss <= 分馆 risk_capacity（边界相等可借）；申请课程在分馆 "
                "approved_courses 内；同一分馆同一办课日的课堂容量位不重叠。"
            ),
            "tier_ladder": list(self.tier_ladder),
            "branches": branches,
            "versions": versions,
            "active_loans": [self._loan_summary(loan) for loan in self.list_loans(status="active")],
            "reserved": [
                {
                    "reservation_id": r["reservation_id"],
                    "kind": r.get("kind"),
                    "borrower_id": r["borrower_id"],
                    "branch_id": r["branch_id"],
                    "material_version_id": r["material_version_id"],
                    "course_id": r.get("course_id"),
                    "class_date": r.get("class_date"),
                    "hold_until": r.get("hold_until"),
                    "status": r["status"],
                }
                for r in self.list_reservations(status="reserved")
            ],
        }
        if branch_id is not None:
            if branch_id not in branch_by_id:
                raise LendingError(f"分馆 {branch_id} 未登记")
            scope["branches"] = [branch_by_id[branch_id]]
            scope["versions"] = [
                v
                for v in versions
                if branch_id in v["capacity_fit_branches"]
                and (course_id is None or course_id in branch_by_id[branch_id].get("approved_courses", []))
            ]
            scope["query"] = {"branch_id": branch_id, "course_id": course_id}
        elif course_id is not None:
            scope["versions"] = [v for v in versions if v.get("course_id") == course_id]
            scope["query"] = {"course_id": course_id}
        return scope

    def lendable_versions(self, branch_id: str, *, course_id: Optional[str] = None) -> list[dict[str, Any]]:
        """某分馆当前可正式借出的全部教案版本（精确容量判定，可选课程授权）。"""
        branch = self.get_branch(branch_id)
        result = []
        for material in self.list_material_versions(published_only=True):
            if course_id is not None and course_id not in branch.get("approved_courses", []):
                continue
            profile = self.get_profile(material["profile_id"])
            if profile["worst_loss"] <= D(branch["risk_capacity"]):
                result.append({"material": material, "profile": profile})
        return result

    def lendable_branches(self, material_version_id: str) -> list[dict[str, Any]]:
        """某教案版本按各分馆唯一课堂风险容量仍可合法跨馆借出的分馆清单。"""
        material = self.get_material_version(material_version_id)
        profile = self.get_profile(material["profile_id"])
        return [
            branch
            for branch in self.list_branches()
            if profile["worst_loss"] <= D(branch["risk_capacity"])
            and (not material.get("course_id") or material["course_id"] in branch.get("approved_courses", []))
        ]

    # ----------------------------- 正常申请入口 ----------------------------- #
    def _evaluate(self, req: dict[str, Any], as_of_date: date) -> tuple[bool, str, str, list[dict[str, Any]], dict[str, Any]]:
        checks: list[dict[str, Any]] = []

        def check(name: str, ok: bool, detail: Any = None) -> None:
            checks.append({"check": name, "ok": bool(ok), "detail": detail})

        borrower = self._safe_read("borrowers", req["borrower_id"])
        check(
            "borrower_registered",
            borrower is not None,
            {"borrower_id": req["borrower_id"], "registered": borrower is not None},
        )

        branch = self._safe_read("branches", req["branch_id"])
        check(
            "branch_registered",
            branch is not None,
            {"branch_id": req["branch_id"], "registered": branch is not None},
        )

        course_approved = bool(
            req["course_id"] and branch and req["course_id"] in branch.get("approved_courses", [])
        )
        check(
            "course_approved",
            course_approved,
            {
                "course_id": req["course_id"],
                "approved_courses": branch.get("approved_courses", []) if branch else [],
            },
        )

        material = self._safe_read("materials", req["material_version_id"]) if req["material_version_id"] else None
        if material is None and req["material_version_id"]:
            for candidate in self._scan("materials"):
                if candidate.get("material_version_id") == req["material_version_id"]:
                    material = candidate
                    break
        check(
            "material_published",
            material is not None and bool(material.get("published")),
            {"material_version_id": req["material_version_id"],
             "published": bool(material and material.get("published"))},
        )

        profile = self._safe_read("profiles", material["profile_id"]) if material else None
        check(
            "risk_profile_bound",
            profile is not None,
            {"profile_id": material.get("profile_id") if material else None},
        )

        # 防篡改：申请单若自带风险档/风险值/档案号，必须与生产端权威档完全一致。
        tier_detail: dict[str, Any] = {
            "authoritative_profile_id": profile.get("profile_id") if profile else None,
            "authoritative_risk_tier": profile.get("risk_tier") if profile else None,
            "authoritative_worst_loss": format(D(profile["worst_loss"]), "f") if profile else None,
            "submitted_profile_id": req["profile_id_assert"],
            "submitted_risk_tier": req["risk_tier_assert"],
            "submitted_worst_loss": format(req["worst_loss_assert"], "f") if req["worst_loss_assert"] is not None else None,
        }
        tier_ok = True
        if profile is not None:
            if req["profile_id_assert"] and req["profile_id_assert"] != profile["profile_id"]:
                tier_ok = False
            if req["risk_tier_assert"] and str(req["risk_tier_assert"]).upper() != str(profile["risk_tier"]).upper():
                tier_ok = False
            if req["worst_loss_assert"] is not None and req["worst_loss_assert"] != profile["worst_loss"]:
                tier_ok = False
        check("risk_tier_unaltered", tier_ok, tier_detail)

        # 接件前重新核准当期场景：重算原评分批次并比对风险档所引数值。
        reverify = self.reverify_on_intake if req["reverify"] is None else req["reverify"]
        scenario_detail: dict[str, Any] = {"reverify": reverify, "review_id": profile.get("review_id") if profile else None}
        scenario_ok = True
        if reverify and profile is not None and profile.get("review_id"):
            try:
                verification = self.scoring.verify_review(profile["review_id"])
                scenario_detail["verification_ok"] = bool(verification.get("ok"))
                if not verification.get("ok"):
                    scenario_ok = False
                    scenario_detail["failed_checks"] = [
                        c["check"] for c in verification.get("checks", []) if not c["ok"]
                    ]
                else:
                    review = self.scoring.get_review(profile["review_id"])
                    recomputed_worst = D(review["result"]["worst_loss"])
                    if recomputed_worst != profile["worst_loss"]:
                        scenario_ok = False
                        scenario_detail["worst_loss_mismatch"] = {
                            "profile": format(profile["worst_loss"], "f"),
                            "recomputed": format(recomputed_worst, "f"),
                        }
            except Exception as exc:  # 场景不可复查即不得接件
                scenario_ok = False
                scenario_detail["error"] = str(exc)
        check("scenario_reverified", scenario_ok, scenario_detail)

        capacity_ok = False
        capacity_detail: dict[str, Any] = {}
        if profile is not None and branch is not None:
            capacity = D(branch["risk_capacity"])
            worst = D(profile["worst_loss"])
            capacity_ok = worst <= capacity
            capacity_detail = {
                "worst_loss": format(worst, "f"),
                "risk_capacity": format(capacity, "f"),
                "comparison": f"{format(worst, 'f')} <= {format(capacity, 'f')}",
                "boundary_equal_allowed": True,
            }
        check("risk_capacity_fit", capacity_ok, capacity_detail)

        # 唯一课堂风险容量位：同一分馆同一办课日（或用课窗口）不得重叠占用。
        slot_detail: dict[str, Any] = {}
        slot_ok = True
        if branch is not None:
            class_date = req["class_date"] or as_of_date
            window_end = req["usage_end_date"] or class_date
            overlapping: list[str] = []
            for loan in self.list_loans(branch_id=branch["branch_id"], status="active"):
                loan_start = parse_date(loan.get("class_date"), "loan.class_date") or as_of_date
                loan_end = parse_date(loan.get("usage_end_date") or loan.get("class_date"), "loan.usage_end_date") or loan_start
                if windows_overlap(class_date, window_end, loan_start, loan_end):
                    overlapping.append(loan["loan_id"])
            slots = int(branch.get("classroom_slots", 1))
            slot_ok = len(overlapping) < slots
            slot_detail = {
                "class_date": iso_date(class_date),
                "usage_end_date": iso_date(window_end),
                "classroom_slots": slots,
                "overlapping_active_loans": overlapping,
            }
        check("classroom_slot_available", slot_ok, slot_detail)

        accepted = all(c["ok"] for c in checks)
        first_failed = next((c for c in checks if not c["ok"]), None)
        if accepted:
            status = "loan_issued"
        elif req["borrower_id"] is None or req["branch_id"] is None or req["course_id"] is None or req["material_version_id"] is None:
            status = "application_invalid"
        else:
            status = CHECK_STATUS.get(first_failed["check"] if first_failed else "", "application_rejected")
        reason = STATUS_MESSAGE.get(status, "申请未通过正常入口核验。")
        resolved = {"borrower": borrower, "branch": branch, "material": material, "profile": profile}
        return accepted, status, reason, checks, resolved

    def apply_application(self, payload: dict[str, Any], *, as_of: Any = None) -> dict[str, Any]:
        """正常申请入口：受理并出结果（业务拒绝也是结构化结果，不落异常）。"""
        as_of_date = self._today(as_of)
        req = normalize_application_request(payload)
        application_id = _new_id("app")
        accepted, status, reason, checks, resolved = self._evaluate(req, as_of_date)

        record: dict[str, Any] = {
            "schema": APPLICATION_SCHEMA,
            "application_id": application_id,
            "created_at": now_iso(),
            "as_of": iso_date(as_of_date),
            "entry": "normal_application",
            "request": payload,
            "normalized_request": {
                k: (iso_date(v) if isinstance(v, date) else (format(v, "f") if isinstance(v, Decimal) else v))
                for k, v in req.items()
            },
            "accepted": accepted,
            "decision": "accept" if accepted else "reject",
            "status": status,
            "reason": reason,
            "checks": checks,
            "loan_id": None,
            "receipt_id": None,
        }

        loan = receipt = None
        if accepted:
            loan, receipt = self._issue_loan(application_id, req, resolved, as_of_date)
            record["loan_id"] = loan["loan_id"]
            record["receipt_id"] = receipt["receipt_id"]

        self._write("applications", record, application_id)
        record["loan"] = loan
        record["receipt"] = receipt
        if accepted:
            record["delivery"] = {"material": resolved["material"], "receipt": receipt}
        return record

    def _issue_loan(
        self,
        application_id: str,
        req: dict[str, Any],
        resolved: dict[str, Any],
        as_of_date: date,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        borrower = resolved["borrower"]
        branch = resolved["branch"]
        material = resolved["material"]
        profile = resolved["profile"]
        now = now_iso()
        loan_id = _new_id("loan")
        receipt_id = _new_id("rcpt")
        claim_token = "clm_" + uuid.uuid4().hex

        class_date = req["class_date"] or as_of_date
        usage_end = req["usage_end_date"] or class_date
        if req["due_date"] is not None:
            due_date = req["due_date"]
        else:
            due_days = req["loan_days"] if req["loan_days"] is not None else 7
            due_date = as_of_date + timedelta(days=due_days)

        loan = {
            "schema": LOAN_SCHEMA,
            "loan_id": loan_id,
            "application_id": application_id,
            "borrower": {"borrower_id": borrower["borrower_id"], "name": borrower.get("name", borrower["borrower_id"])},
            "branch": {"branch_id": branch["branch_id"], "name": branch.get("name", branch["branch_id"])},
            "course_id": req["course_id"],
            "purpose": req["note"],
            "material": {
                "material_id": material["material_id"],
                "version": material["version"],
                "material_version_id": material["material_version_id"],
                "title": material.get("title"),
            },
            "risk": {
                "profile_id": profile["profile_id"],
                "risk_tier": profile["risk_tier"],
                "worst_loss": D(profile["worst_loss"]),
                "tier_cap": profile.get("tier_cap"),
                "budget_at_review": profile.get("budget_at_review"),
                "review_id": profile.get("review_id"),
                "route_id": profile.get("shared_route", {}).get("route_id"),
                "bits": profile.get("shared_route", {}).get("bits"),
                "market_version_id": profile.get("market_version_id"),
            },
            "risk_capacity_snapshot": D(branch["risk_capacity"]),
            "class_date": iso_date(class_date),
            "usage_end_date": iso_date(usage_end),
            "due_date": iso_date(due_date),
            "loan_days": (due_date - as_of_date).days,
            "status": "active",
            "issued_at": now,
            "claimed_at": None,
            "claim_token": claim_token,
            "receipt_id": receipt_id,
            "reservation_id": req.get("reservation_id"),
            "history": [
                {
                    "at": now,
                    "action": "issued",
                    "detail": "经正常申请入口核验：课程授权、权威风险档、当期场景、风险容量与课堂位全部通过；教案与回执已交付。",
                }
            ],
        }
        self._write("loans", loan, loan_id)

        receipt = {
            "schema": RECEIPT_SCHEMA,
            "receipt_id": receipt_id,
            "kind": "loan_issue",
            "loan_id": loan_id,
            "application_id": application_id,
            "issued_at": now,
            "borrower": loan["borrower"],
            "branch": loan["branch"],
            "course_id": req["course_id"],
            "material": {
                "material_id": material["material_id"],
                "version": material["version"],
                "material_version_id": material["material_version_id"],
                "title": material.get("title"),
                "course_id": material.get("course_id"),
                "content": material.get("content"),
            },
            "risk": {
                "profile_id": profile["profile_id"],
                "risk_tier": profile["risk_tier"],
                "worst_loss": D(profile["worst_loss"]),
                "risk_capacity": D(branch["risk_capacity"]),
                "fit": D(profile["worst_loss"]) <= D(branch["risk_capacity"]),
                "review_id": profile.get("review_id"),
                "route_id": profile.get("shared_route", {}).get("route_id"),
            },
            "dates": {
                "class_date": iso_date(class_date),
                "usage_end_date": iso_date(usage_end),
                "due_date": iso_date(due_date),
            },
            "claim_token": claim_token,
            "statement": (
                "本回执是教案正式借出凭证。凭 loan_id 与 claim_token 可领取/调阅对应教案正文；"
                "风险档由已完成评分批次的同棒共用最坏损失精确生成，借阅人不得改写。"
            ),
        }
        self._write("receipts", receipt, receipt_id)
        return loan, receipt

    def get_application(self, application_id: str) -> dict[str, Any]:
        return self._read("applications", application_id)

    def list_applications(self) -> list[dict[str, Any]]:
        return self._scan("applications")

    def get_loan(self, loan_id: str) -> dict[str, Any]:
        return self._read("loans", loan_id)

    def list_loans(
        self,
        *,
        branch_id: Optional[str] = None,
        borrower_id: Optional[str] = None,
        status: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        loans = self._scan("loans")
        if branch_id:
            loans = [l for l in loans if l.get("branch", {}).get("branch_id") == branch_id]
        if borrower_id:
            loans = [l for l in loans if l.get("borrower", {}).get("borrower_id") == borrower_id]
        if status:
            loans = [l for l in loans if l.get("status") == status]
        return sorted(loans, key=lambda l: (l.get("issued_at", ""), l.get("loan_id", "")))

    def _loan_summary(self, loan: dict[str, Any]) -> dict[str, Any]:
        return {
            "loan_id": loan["loan_id"],
            "borrower_id": loan.get("borrower", {}).get("borrower_id"),
            "branch_id": loan.get("branch", {}).get("branch_id"),
            "course_id": loan.get("course_id"),
            "material_version_id": loan.get("material", {}).get("material_version_id"),
            "risk_tier": loan.get("risk", {}).get("risk_tier"),
            "worst_loss": loan.get("risk", {}).get("worst_loss"),
            "class_date": loan.get("class_date"),
            "due_date": loan.get("due_date"),
            "status": loan.get("status"),
        }

    def get_receipt(self, receipt_id: str) -> dict[str, Any]:
        return self._read("receipts", receipt_id)

    def list_receipts(self) -> list[dict[str, Any]]:
        return self._scan("receipts")

    def claim_loan(self, loan_id: str, claim_token: Optional[str] = None) -> dict[str, Any]:
        """实交可领取的教案：校验领取令牌，回交回执与教案正文。"""
        loan = self.get_loan(loan_id)
        if claim_token is not None and claim_token != loan.get("claim_token"):
            raise LendingError(f"借阅单 {loan_id} 领取令牌不符")
        if loan.get("claimed_at") is None:
            loan["claimed_at"] = now_iso()
            loan["history"].append({"at": loan["claimed_at"], "action": "claimed", "detail": "借阅人凭回执令牌领取教案正文。"})
            self._write("loans", loan, loan_id)
        receipt = self.get_receipt(loan["receipt_id"])
        material = self.get_material_version(loan["material"]["material_version_id"])
        return {"loan": loan, "receipt": receipt, "material": {"material_version_id": material["material_version_id"], "title": material.get("title"), "content": material.get("content")}}

    # ----------------------------- 预约：留料 / 保下一次借料权 ----------------------------- #
    def create_reservation(self, payload: dict[str, Any], *, as_of: Any = None) -> dict[str, Any]:
        """为符合条件的风险档建立预约（``hold`` 留料给某人 / ``next_right`` 保下一次借料权）。"""
        as_of_date = self._today(as_of)
        req = normalize_application_request(payload)
        kind = str(first_key(payload, ("kind", "reservation_kind", "type", "预约类型")) or "hold")
        if kind not in {"hold", "next_right"}:
            raise LendingError("预约 kind 必须是 hold（留料）或 next_right（保下一次借料权）")
        # 预约同样先走完整的资格核验（但不占用同日课堂位，转换为正式借阅单时再核容量位）。
        eval_payload = dict(payload)
        eval_payload.setdefault("reverify", True)
        accepted, status, reason, checks, resolved = self._evaluate(
            normalize_application_request(eval_payload), as_of_date
        )
        # 预约阶段只要求“资格类”检查通过；课堂位冲突留给转换时裁决。
        blocking = {"classroom_slot_available"}
        qualification_ok = all(c["ok"] for c in checks if c["check"] not in blocking)
        if not qualification_ok:
            record = {
                "schema": RESERVATION_SCHEMA,
                "reservation_id": _new_id("rsv"),
                "created_at": now_iso(),
                "kind": kind,
                "request": payload,
                "accepted": False,
                "status": status,
                "reason": reason,
                "checks": checks,
            }
            self._write("reservations", record, record["reservation_id"])
            record["result"] = {"accepted": False, "status": status, "reason": reason, "checks": checks}
            return record

        reservation_id = str(first_key(payload, ("reservation_id", "hold_id", "预约编号")) or _new_id("rsv"))
        hold_until = parse_date(
            first_key(payload, ("hold_until", "valid_until", "expires_at", "hold_to", "留到", "有效期至")),
            "预约截止日",
        ) or (as_of_date + timedelta(days=7))
        record = {
            "schema": RESERVATION_SCHEMA,
            "reservation_id": reservation_id,
            "created_at": now_iso(),
            "accepted": True,
            "kind": kind,
            "status": "reserved",
            "borrower_id": req["borrower_id"],
            "branch_id": req["branch_id"],
            "course_id": req["course_id"],
            "material_version_id": req["material_version_id"],
            "risk_tier": resolved["profile"]["risk_tier"],
            "worst_loss": D(resolved["profile"]["worst_loss"]),
            "review_id": resolved["profile"].get("review_id"),
            "class_date": iso_date(req["class_date"] or as_of_date),
            "hold_until": iso_date(hold_until),
            "note": req["note"],
            "checks": checks,
            "converted_loan_id": None,
            "converted_at": None,
            "history": [
                {"at": now_iso(), "action": "reserved",
                 "detail": "风险档符合分馆课堂风险容量与课程授权，已为借阅人保下本次留料/下一次借料权。"}
            ],
        }
        self._write("reservations", record, reservation_id)
        return record

    def get_reservation(self, reservation_id: str) -> dict[str, Any]:
        return self._read("reservations", reservation_id)

    def list_reservations(self, *, branch_id: Optional[str] = None, status: Optional[str] = None) -> list[dict[str, Any]]:
        rows = self._scan("reservations")
        if branch_id:
            rows = [r for r in rows if r.get("branch_id") == branch_id]
        if status:
            rows = [r for r in rows if r.get("status") == status]
        return sorted(rows, key=lambda r: (r.get("created_at", ""), r.get("reservation_id", "")))

    def convert_reservation(
        self,
        reservation_id: str,
        overrides: Optional[dict[str, Any]] = None,
        *,
        as_of: Any = None,
    ) -> dict[str, Any]:
        """把预约经正常申请入口转成当期正常借阅单（转换时重新核准场景与容量位）。"""
        reservation = self.get_reservation(reservation_id)
        if reservation.get("status") != "reserved":
            raise LendingError(
                f"预约 {reservation_id} 当前状态为 {reservation.get('status')}，不能转换为借阅单"
            )
        payload = {
            "borrower_id": reservation["borrower_id"],
            "branch_id": reservation["branch_id"],
            "course_id": reservation.get("course_id"),
            "material_version_id": reservation["material_version_id"],
            "class_date": reservation.get("class_date"),
            "reservation_id": reservation_id,
            "note": reservation.get("note"),
            "reverify": True,
        }
        if overrides:
            payload.update(overrides)
        result = self.apply_application(payload, as_of=as_of)
        if result["accepted"]:
            reservation["status"] = "converted"
            reservation["converted_loan_id"] = result["loan_id"]
            reservation["converted_at"] = now_iso()
            reservation["history"].append(
                {"at": reservation["converted_at"], "action": "converted", "detail": f"已转正常借阅单 {result['loan_id']}"}
            )
            self._write("reservations", reservation, reservation_id)
            result["reservation"] = reservation
        return result

    def cancel_reservation(self, reservation_id: str, reason: Optional[str] = None) -> dict[str, Any]:
        reservation = self.get_reservation(reservation_id)
        if reservation.get("status") != "reserved":
            raise LendingError(f"预约 {reservation_id} 状态 {reservation.get('status')}，不能取消")
        reservation["status"] = "cancelled"
        reservation["cancelled_at"] = now_iso()
        reservation["cancel_reason"] = reason
        reservation["history"].append({"at": reservation["cancelled_at"], "action": "cancelled", "detail": reason or "借阅人取消"})
        self._write("reservations", reservation, reservation_id)
        return reservation

    # ----------------------------- 生命周期：延期 / 退料 / 失约 ----------------------------- #
    def _append_event(self, kind: str, loan_id: str, detail: dict[str, Any]) -> dict[str, Any]:
        event = {
            "schema": EVENT_SCHEMA,
            "event_id": _new_id("evt"),
            "kind": kind,
            "loan_id": loan_id,
            "at": now_iso(),
            "detail": detail,
        }
        return self._write("events", event, event["event_id"])

    def extend_loan(
        self,
        loan_id: str,
        *,
        extra_days: Optional[int] = None,
        new_due_date: Any = None,
        reason: Optional[str] = None,
        as_of: Any = None,
    ) -> dict[str, Any]:
        loan = self.get_loan(loan_id)
        if loan.get("status") != "active":
            raise LendingError(f"借阅单 {loan_id} 当前状态为 {loan.get('status')}，只有在借单可以延期")
        old_due = parse_date(loan["due_date"], "原到期日")
        if new_due_date is not None:
            new_due = parse_date(new_due_date, "新到期日")
        else:
            days = int(extra_days if extra_days is not None else 3)
            if days <= 0:
                raise LendingError("延期天数必须为正")
            new_due = old_due + timedelta(days=days)
        if new_due <= old_due:
            raise LendingError("延期后的到期日必须晚于原到期日")
        loan["due_date"] = iso_date(new_due)
        loan["loan_days"] = (new_due - parse_date(loan.get("class_date") or loan["issued_at"][:10])).days
        loan["history"].append(
            {"at": now_iso(), "action": "extended",
             "detail": {"old_due_date": iso_date(old_due), "new_due_date": iso_date(new_due),
                         "extra_days": (new_due - old_due).days, "reason": reason}}
        )
        self._write("loans", loan, loan_id)
        self._append_event("extension", loan_id, {
            "old_due_date": iso_date(old_due), "new_due_date": iso_date(new_due),
            "reason": reason, "as_of": iso_date(self._today(as_of)),
        })
        return loan

    def return_loan(self, loan_id: str, *, note: Optional[str] = None, condition: Optional[str] = None) -> dict[str, Any]:
        loan = self.get_loan(loan_id)
        if loan.get("status") != "active":
            raise LendingError(f"借阅单 {loan_id} 当前状态为 {loan.get('status')}，不能退料")
        returned_at = now_iso()
        loan["status"] = "returned"
        loan["returned_at"] = returned_at
        loan["return_note"] = note
        loan["material_condition"] = condition
        loan["history"].append({"at": returned_at, "action": "returned", "detail": note or "教案已退回归档"})
        self._write("loans", loan, loan_id)
        receipt = {
            "schema": RECEIPT_SCHEMA,
            "receipt_id": _new_id("rcpt"),
            "kind": "loan_return",
            "loan_id": loan_id,
            "issued_at": returned_at,
            "borrower": loan["borrower"],
            "branch": loan["branch"],
            "material": loan["material"],
            "due_date": loan.get("due_date"),
            "returned_at": returned_at,
            "condition": condition,
            "statement": "退料回执：该教案版本已收回，分馆课堂风险容量位随之释放。",
        }
        self._write("receipts", receipt, receipt["receipt_id"])
        self._append_event("return", loan_id, {"note": note, "condition": condition, "return_receipt_id": receipt["receipt_id"]})
        return {"loan": loan, "return_receipt": receipt}

    def declare_default(self, loan_id: str, *, reason: Optional[str] = None, as_of: Any = None) -> dict[str, Any]:
        loan = self.get_loan(loan_id)
        if loan.get("status") != "active":
            raise LendingError(f"借阅单 {loan_id} 当前状态为 {loan.get('status')}，不能登记失约")
        defaulted_at = now_iso()
        loan["status"] = "defaulted"
        loan["defaulted_at"] = defaulted_at
        loan["default_reason"] = reason or "到期/承诺办课未履行且未退料"
        loan["history"].append({"at": defaulted_at, "action": "defaulted", "detail": loan["default_reason"]})
        self._write("loans", loan, loan_id)
        self._append_event("default", loan_id, {"reason": loan["default_reason"], "as_of": iso_date(self._today(as_of))})
        return loan

    def sweep_defaults(self, *, as_of: Any = None) -> list[dict[str, Any]]:
        """把到期日已过仍在借的单子批量登记为失约。"""
        today = self._today(as_of)
        defaults = []
        for loan in self.list_loans(status="active"):
            due = parse_date(loan.get("due_date"), "due_date")
            if due is not None and due < today:
                defaults.append(self.declare_default(
                    loan["loan_id"],
                    reason=f"截至 {today.isoformat()} 已过到期日 {due.isoformat()} 仍未退料",
                    as_of=today,
                ))
        return defaults

    # ----------------------------- 到期数 / 台账概览 ----------------------------- #
    def due_overview(self, *, branch_id: Optional[str] = None, as_of: Any = None, within_days: int = 7) -> dict[str, Any]:
        today = self._today(as_of)
        branches = [b for b in self.list_branches() if branch_id is None or b["branch_id"] == branch_id]
        per_branch = []
        for branch in branches:
            loans = self.list_loans(branch_id=branch["branch_id"])
            active = [l for l in loans if l["status"] == "active"]
            due_today, due_soon, overdue = [], [], []
            for loan in active:
                due = parse_date(loan.get("due_date"), "due_date")
                if due is None:
                    continue
                delta = (due - today).days
                item = self._loan_summary(loan)
                item["days_until_due"] = delta
                if delta < 0:
                    overdue.append(item)
                elif delta == 0:
                    due_today.append(item)
                elif delta <= within_days:
                    due_soon.append(item)
            per_branch.append({
                "branch_id": branch["branch_id"],
                "branch_name": branch.get("name"),
                "risk_capacity": D(branch["risk_capacity"]),
                "classroom_slots": int(branch.get("classroom_slots", 1)),
                "counts": {
                    "active": len(active),
                    "due_today": len(due_today),
                    "due_within_%d_days" % within_days: len(due_soon),
                    "overdue": len(overdue),
                    "returned": len([l for l in loans if l["status"] == "returned"]),
                    "defaulted": len([l for l in loans if l["status"] == "defaulted"]),
                    "reservations_reserved": len(self.list_reservations(branch_id=branch["branch_id"], status="reserved")),
                },
                "due_today": due_today,
                "due_soon": due_soon,
                "overdue": overdue,
            })
        totals = {
            key: sum(row["counts"][key] for row in per_branch)
            for key in (
                "active", "due_today", f"due_within_{within_days}_days",
                "overdue", "returned", "defaulted", "reservations_reserved",
            )
        }
        return {"as_of": today.isoformat(), "within_days": within_days, "totals": totals, "branches": per_branch}


# 便于以不同命名习惯导入的门面别名。
LibraryRoom = LendingDesk
LendingRoom = LendingDesk
Library = LendingDesk
LibraryDesk = LendingDesk
LoanDesk = LendingDesk
ApprovalDesk = LendingDesk
LessonPlanDesk = LendingDesk
LessonPlanLibrary = LendingDesk
BorrowingDesk = LendingDesk

# 方法名别名：同一套正常入口/生命周期/范围查询，兼容不同调用习惯。
LendingDesk.apply_loan = LendingDesk.apply_application
LendingDesk.add_loan = LendingDesk.apply_application
LendingDesk.create_loan = LendingDesk.apply_application
LendingDesk.issue_loan = LendingDesk.apply_application
LendingDesk.apply = LendingDesk.apply_application
LendingDesk.lend = LendingDesk.apply_application
LendingDesk.borrow = LendingDesk.apply_application
LendingDesk.register_branch = LendingDesk.add_branch
LendingDesk.register_borrower = LendingDesk.add_borrower
LendingDesk.register_course = LendingDesk.add_course
LendingDesk.publish_plan = LendingDesk.publish_material_version
LendingDesk.add_material = LendingDesk.publish_material_version
LendingDesk.add_material_version = LendingDesk.publish_material_version
LendingDesk.publish_risk_profile = LendingDesk.publish_material_version
LendingDesk.reserve = LendingDesk.create_reservation
LendingDesk.add_reservation = LendingDesk.create_reservation
LendingDesk.reserve_material = LendingDesk.create_reservation
LendingDesk.create_hold = LendingDesk.create_reservation
LendingDesk.claim = LendingDesk.claim_loan
LendingDesk.deliver = LendingDesk.claim_loan
LendingDesk.extend = LendingDesk.extend_loan
LendingDesk.extend_loan_period = LendingDesk.extend_loan
LendingDesk.return_material = LendingDesk.return_loan
LendingDesk.return_book = LendingDesk.return_loan
LendingDesk.mark_default = LendingDesk.declare_default
LendingDesk.record_default = LendingDesk.declare_default
LendingDesk.default_loan = LendingDesk.declare_default
LendingDesk.scope = LendingDesk.published_scope
LendingDesk.list_scope = LendingDesk.published_scope
LendingDesk.get_scope = LendingDesk.published_scope
LendingDesk.query_scope = LendingDesk.published_scope
LendingDesk.borrowing_scope = LendingDesk.published_scope
LendingDesk.catalog = LendingDesk.published_scope
LendingDesk.due_list = LendingDesk.due_overview
LendingDesk.due_counts = LendingDesk.due_overview


if __name__ == "__main__":  # pragma: no cover - 模块直跑入口
    from .lending_cli import main

    raise SystemExit(main())
