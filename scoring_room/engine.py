from __future__ import annotations

from decimal import Decimal
from typing import Any, Optional, Sequence

from .canonical import D
from .declarations import batch_to_dict
from .model import OrderDeclaration, ReviewBatch
from .paths import (
    HIGH_FIRST,
    LOW_FIRST,
    build_market_replay,
    classify_order,
    iter_route_bits,
    route_id_for_bits,
    simulate_order_route,
)

EXHAUSTIVE_LIMIT = 4096


def _weighted_squared_error(prob_up: Decimal, outcome: int, weight: Decimal) -> Decimal:
    return weight * (prob_up - D(outcome)) ** 2


def _hit_evidence(hit: Any) -> dict[str, Any]:
    if hit is None:
        return {}
    return {
        "bar_id": hit.bar_id,
        "orientation": hit.orientation,
        "side": hit.side,
        "outcome": hit.outcome,
        "boundary_price": hit.level,
        "segment_index": hit.segment_index,
        "segment": f"{hit.from_name}->{hit.to_name}",
        "from_price": hit.from_price,
        "to_price": hit.to_price,
        "local_parameter": hit.local_t,
    }


def query_routes(
    market,
    orders: Sequence[OrderDeclaration],
    *,
    limit: Optional[int] = 100,
) -> dict[str, Any]:
    """List every legal complete route (up to limit) and each order's result."""
    n = len(market.bars)
    total = 1 << n
    rows = []
    for bits in iter_route_bits(n):
        route_id = route_id_for_bits(bits)
        order_results = []
        for order in orders:
            result = simulate_order_route(order, market, bits)
            order_results.append(
                {
                    "order_id": order.order_id,
                    "status": result.status,
                    "outcome": result.outcome,
                    "outcome_label": "upper_first" if result.outcome == 1 else (
                        "lower_first" if result.outcome == 0 else None
                    ),
                    "bar_id": result.bar_id,
                    "reason": result.reason,
                    "hit": _hit_evidence(result.hit),
                }
            )
        rows.append({"route_id": route_id, "bits": "".join(map(str, bits)), "orders": order_results})
        if limit is not None and len(rows) >= limit:
            break
    return {
        "market_version_id": market.version_id,
        "market_version_hash": market.content_hash,
        "bar_count": n,
        "route_count": total,
        "returned_route_count": len(rows),
        "truncated": limit is not None and total > len(rows),
        "routes": rows,
    }


def evaluate_review(
    market,
    orders_by_id: dict[str, OrderDeclaration],
    batch: ReviewBatch,
    *,
    exhaustive_limit: int = EXHAUSTIVE_LIMIT,
) -> dict[str, Any]:
    if batch.market_version_id != market.version_id:
        raise ValueError("批次行情版本与传入行情版本不一致")

    rows = []
    undetermined = []
    for selection in batch.selections:
        if selection.order_id not in orders_by_id:
            raise KeyError(f"缺少原申报: {selection.order_id}")
        order = orders_by_id[selection.order_id]
        if order.market_version_id != market.version_id:
            raise ValueError(
                f"{order.order_id} 属于 {order.market_version_id}，"
                f"不能在 {market.version_id} 的同一组行情中评分"
            )
        weight = selection.weight if selection.weight is not None else order.weight
        classification = classify_order(order, market)
        row = {
            "order": order,
            "effective_weight": weight,
            "classification": classification,
        }
        rows.append(row)
        if classification.status != "hit":
            undetermined.append(
                {
                    "order_id": order.order_id,
                    "prob_up": order.prob_up,
                    "weight": weight,
                    "reason": classification.reason,
                    "decision_bar_id": classification.decision_bar_id,
                    "gap_before_bar_id": classification.gap_before_bar_id,
                    "last_checked_bar_id": classification.last_checked_bar_id,
                    "message": (
                        "原始行情断档，委托在断档前未命中，后续棒不能补证"
                        if classification.reason == "raw_market_gap"
                        else "截止时仍未触及任一边界"
                        if classification.reason == "deadline_without_touch"
                        else "起始开盘不在两界之间"
                    ),
                }
            )

    if undetermined:
        return {
            "status": "undetermined",
            "signed": False,
            "decision": "do_not_sign_undetermined",
            "batch": batch_to_dict(batch),
            "market_version_id": market.version_id,
            "market_version_hash": market.content_hash,
            "budget": batch.budget,
            "undetermined_orders": undetermined,
            "selected_order_ids": [s.order_id for s in batch.selections],
            "note": "存在断档或截止未触及件；本组不形成本期成绩，未定件单独列示。",
        }

    fixed_loss = Decimal("0")
    terms_by_bar: dict[int, list[dict[str, Any]]] = {}

    for row in rows:
        order: OrderDeclaration = row["order"]
        weight: Decimal = row["effective_weight"]
        cls = row["classification"]
        if cls.ambiguous and cls.decision_index is not None:
            terms_by_bar.setdefault(cls.decision_index, []).append(
                {
                    "order_id": order.order_id,
                    "prob_up": order.prob_up,
                    "weight": weight,
                    "loss_if_high_first": _weighted_squared_error(order.prob_up, 1, weight),
                    "loss_if_low_first": _weighted_squared_error(order.prob_up, 0, weight),
                }
            )
        else:
            assert cls.fixed_outcome is not None
            fixed_loss += _weighted_squared_error(order.prob_up, cls.fixed_outcome, weight)

    orientations = [HIGH_FIRST] * len(market.bars)
    bar_decisions = []
    variable_worst = Decimal("0")
    variable_best = Decimal("0")

    for bar_index, terms in sorted(terms_by_bar.items()):
        bar = market.bars[bar_index]
        high_total = sum((t["loss_if_high_first"] for t in terms), Decimal("0"))
        low_total = sum((t["loss_if_low_first"] for t in terms), Decimal("0"))

        worst_choice = HIGH_FIRST if high_total >= low_total else LOW_FIRST
        worst_total = high_total if worst_choice == HIGH_FIRST else low_total
        best_choice = LOW_FIRST if high_total >= low_total else HIGH_FIRST
        best_total = low_total if best_choice == LOW_FIRST else high_total

        orientations[bar_index] = worst_choice
        variable_worst += worst_total
        variable_best += best_total

        bar_decisions.append(
            {
                "bar_index": bar_index,
                "bar_id": bar.bar_id,
                "shared_choice": {
                    "high_first_orientation": HIGH_FIRST,
                    "low_first_orientation": LOW_FIRST,
                },
                "aggregate_loss_if_high_first": high_total,
                "aggregate_loss_if_low_first": low_total,
                "worst_orientation": worst_choice,
                "worst_orientation_code": "OHLC" if worst_choice == HIGH_FIRST else "OLHC",
                "worst_aggregate_loss": worst_total,
                "tie": high_total == low_total,
                "terms": terms,
                "rule": "同一棒内所有未定方向单共享同一个棒内先后；整组只选一次该棒走法。",
            }
        )

    worst_loss = fixed_loss + variable_worst
    best_loss = fixed_loss + variable_best
    canonical_route = build_market_replay(market, orientations)

    per_order = []
    recomputed_worst = Decimal("0")
    for row in rows:
        order: OrderDeclaration = row["order"]
        weight: Decimal = row["effective_weight"]
        cls = row["classification"]
        route_result = simulate_order_route(order, market, orientations)
        if route_result.status != "hit" or route_result.outcome is None:
            raise RuntimeError(f"最坏走法重放时 {order.order_id} 未命中")
        y = route_result.outcome
        squared_error = (order.prob_up - D(y)) ** 2
        weighted_loss = weight * squared_error
        recomputed_worst += weighted_loss
        per_order.append(
            {
                "order_id": order.order_id,
                "declaration_hash": order.declaration_hash,
                "prob_up": order.prob_up,
                "effective_weight": weight,
                "start_bar_id": order.start_bar_id,
                "upper": order.upper,
                "lower": order.lower,
                "decision_bar_id": cls.decision_bar_id,
                "orientation_ambiguous_at_decision_bar": cls.ambiguous,
                "worst_route_outcome": y,
                "outcome_label": "upper_first" if y == 1 else "lower_first",
                "squared_error": squared_error,
                "weighted_loss": weighted_loss,
                "hit_evidence": _hit_evidence(route_result.hit),
            }
        )

    if recomputed_worst != worst_loss:
        raise RuntimeError(
            f"优化上界与整条走法重放不一致: {worst_loss} != {recomputed_worst}"
        )

    exhaustive = None
    exhaustive_worst_route_ids: list[str] = []
    exhaustive_max = None
    route_count = 1 << len(market.bars)
    if route_count <= exhaustive_limit:
        exhaustive_max = Decimal("-1")
        for bits in iter_route_bits(len(market.bars)):
            total = Decimal("0")
            for row in rows:
                order = row["order"]
                result = simulate_order_route(order, market, bits)
                if result.status != "hit" or result.outcome is None:
                    raise RuntimeError("穷举路线中出现未命中，与分类结果矛盾")
                total += row["effective_weight"] * (order.prob_up - D(result.outcome)) ** 2
            if total > exhaustive_max:
                exhaustive_max = total
                exhaustive_worst_route_ids = [route_id_for_bits(bits)]
            elif total == exhaustive_max:
                exhaustive_worst_route_ids.append(route_id_for_bits(bits))
        exhaustive = {
            "performed": True,
            "route_count": route_count,
            "exhaustive_worst_loss": exhaustive_max,
            "matching_optimization": exhaustive_max == worst_loss,
            "worst_route_ids": exhaustive_worst_route_ids,
        }
    else:
        exhaustive = {
            "performed": False,
            "route_count": route_count,
            "reason": f"route_count > {exhaustive_limit}; 使用共享棒变量精确求上界，并用所选整条路线重放",
        }

    signed = worst_loss <= batch.budget
    return {
        "status": "signed" if signed else "rejected_budget",
        "signed": signed,
        "decision": "sign_current_period" if signed else "do_not_sign_over_budget",
        "batch": batch_to_dict(batch),
        "market_version_id": market.version_id,
        "market_version_hash": market.content_hash,
        "budget": batch.budget,
        "fixed_loss_orders": fixed_loss,
        "worst_loss": worst_loss,
        "best_loss": best_loss,
        "budget_margin": batch.budget - worst_loss,
        "budget_rule": "worst_loss <= budget 才签；预算边界相等视为可签。",
        "shared_bar_decisions": bar_decisions,
        "worst_case": {
            "route": canonical_route,
            "per_order": per_order,
            "total_weighted_squared_error": recomputed_worst,
            "replay_description": (
                "route_id 的 0/1 位按原始棒顺序给出每棒唯一合法走法："
                "1=开-高-低-收（先高后低），0=开-低-高-收（先低后高）。"
            ),
        },
        "exhaustive_crosscheck": exhaustive,
        "undetermined_orders": [],
        "guardrail": (
            "最坏值由同一条完整行情路线上的共享棒先后算出；"
            "没有把不同单在不同走法下的个体最坏值拼接成组成绩。"
        ),
    }
