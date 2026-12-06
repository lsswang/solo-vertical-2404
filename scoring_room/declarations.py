from __future__ import annotations

from typing import Any, Optional

from .canonical import D, now_iso, sha256_json
from .errors import DeclarationError, ParseError, ReviewError
from .market import bar_index
from .model import BatchSelection, OrderDeclaration, ReviewBatch


def parse_order(payload: dict[str, Any], market=None) -> OrderDeclaration:
    if not isinstance(payload, dict):
        raise DeclarationError("申报必须是 JSON 对象")

    order_id = payload.get("order_id") or payload.get("id")
    if not order_id:
        raise DeclarationError("申报缺少 order_id")
    order_id = str(order_id)

    market_version_id = payload.get("market_version_id") or payload.get("version_id")
    if not market_version_id:
        raise DeclarationError(f"{order_id}: 缺少 market_version_id")
    market_version_id = str(market_version_id)

    start_bar_id = payload.get("start_bar_id") or payload.get("start_bar") or payload.get("bar_id")
    if not start_bar_id:
        raise DeclarationError(f"{order_id}: 缺少 start_bar_id（开棒前对应的棒）")
    start_bar_id = str(start_bar_id)

    prob_raw = payload.get("prob_up")
    if prob_raw is None:
        prob_raw = payload.get("probability_up")
    if prob_raw is None:
        prob_raw = payload.get("p_up")
    try:
        upper = D(payload.get("upper"))
        lower = D(payload.get("lower"))
        prob_up = D(prob_raw)
    except Exception as exc:
        raise DeclarationError(f"{order_id}: 界价或概率不是数值") from exc

    if upper <= lower:
        raise DeclarationError(f"{order_id}: 上界必须严格大于下界")
    if prob_up < 0 or prob_up > 1:
        raise DeclarationError(f"{order_id}: 预报概率必须在 [0, 1]")

    try:
        weight = D(payload.get("weight", 1))
    except Exception as exc:
        raise DeclarationError(f"{order_id}: 权重不是数值") from exc
    if weight <= 0:
        raise DeclarationError(f"{order_id}: 权重必须为正数")

    deadline_bar_id = payload.get("deadline_bar_id") or payload.get("deadline_bar")
    if deadline_bar_id is not None:
        deadline_bar_id = str(deadline_bar_id)

    submitted_at = str(payload.get("submitted_at") or now_iso())
    declaration_hash = sha256_json(payload)

    order = OrderDeclaration(
        order_id=order_id,
        market_version_id=market_version_id,
        start_bar_id=start_bar_id,
        upper=upper,
        lower=lower,
        prob_up=prob_up,
        weight=weight,
        submitted_at=submitted_at,
        declaration_hash=declaration_hash,
        deadline_bar_id=deadline_bar_id,
        note=payload.get("note"),
    )

    if market is not None:
        validate_order_against_market(order, market)
    return order


def validate_order_against_market(order: OrderDeclaration, market) -> None:
    if market.version_id != order.market_version_id:
        raise DeclarationError(
            f"{order.order_id}: 申报版本 {order.market_version_id} 与行情版本 {market.version_id} 不一致"
        )
    start_idx = bar_index(market, order.start_bar_id)
    start_bar = market.bars[start_idx]
    if not (order.lower < start_bar.open < order.upper):
        raise DeclarationError(
            f"{order.order_id}: 起始棒 {start_bar.bar_id} 开盘 {start_bar.open} "
            f"不在两界 ({order.lower}, {order.upper}) 之间"
        )
    if order.deadline_bar_id is not None:
        deadline_idx = bar_index(market, order.deadline_bar_id)
        if deadline_idx < start_idx:
            raise DeclarationError(f"{order.order_id}: deadline 早于 start_bar")


def order_to_dict(order: OrderDeclaration) -> dict[str, Any]:
    return {
        "schema": "score-room-declaration/v1",
        "order_id": order.order_id,
        "market_version_id": order.market_version_id,
        "start_bar_id": order.start_bar_id,
        "upper": order.upper,
        "lower": order.lower,
        "prob_up": order.prob_up,
        "weight": order.weight,
        "submitted_at": order.submitted_at,
        "declaration_hash": order.declaration_hash,
        "deadline_bar_id": order.deadline_bar_id,
        "note": order.note,
    }


def parse_batch(payload: dict[str, Any]) -> ReviewBatch:
    if not isinstance(payload, dict):
        raise ReviewError("复评批次必须是 JSON 对象")

    market_version_id = payload.get("market_version_id") or payload.get("version_id")
    if not market_version_id:
        raise ReviewError("批次缺少 market_version_id")
    market_version_id = str(market_version_id)

    if payload.get("budget") is None:
        raise ReviewError("批次缺少损失预算 budget")
    try:
        budget = D(payload["budget"])
    except Exception as exc:
        raise ReviewError("budget 必须是数值") from exc
    if budget < 0:
        raise ReviewError("budget 不能为负")

    raw_selections: list[Any] = []
    if isinstance(payload.get("selections"), list):
        raw_selections.extend(payload["selections"])
    if isinstance(payload.get("orders"), list):
        raw_selections.extend(payload["orders"])
    if isinstance(payload.get("order_ids"), list):
        raw_selections.extend(payload["order_ids"])

    weights_map = payload.get("weights") or {}
    if weights_map is None:
        weights_map = {}
    if not isinstance(weights_map, dict):
        raise ReviewError("weights 必须是 order_id -> 权重 的对象")

    selections: list[BatchSelection] = []
    seen: set[str] = set()
    for item in raw_selections:
        if isinstance(item, str):
            order_id = item
            raw_weight = weights_map.get(order_id)
        elif isinstance(item, dict):
            order_id = item.get("order_id") or item.get("id")
            if not order_id:
                raise ReviewError("入围单条目缺少 order_id")
            order_id = str(order_id)
            raw_weight = item.get("weight", weights_map.get(order_id))
        else:
            raise ReviewError("入围单条目必须是单号字符串或对象")

        if order_id in seen:
            raise ReviewError(f"批次中单号重复: {order_id}")
        seen.add(order_id)

        weight = None
        if raw_weight is not None:
            try:
                weight = D(raw_weight)
            except Exception as exc:
                raise ReviewError(f"{order_id}: 批次权重不是数值") from exc
            if weight <= 0:
                raise ReviewError(f"{order_id}: 批次权重必须为正数")
        selections.append(BatchSelection(order_id=order_id, weight=weight))

    if not selections:
        raise ReviewError("批次至少需要一个入围单号")

    batch_id = payload.get("batch_id") or payload.get("id")
    batch_id = str(batch_id) if batch_id else f"batch_{sha256_json(payload)[:12]}"

    return ReviewBatch(
        batch_id=batch_id,
        market_version_id=market_version_id,
        budget=budget,
        selections=tuple(selections),
        source_hash=sha256_json(payload),
        note=payload.get("note"),
    )


def batch_to_dict(batch: ReviewBatch) -> dict[str, Any]:
    return {
        "batch_id": batch.batch_id,
        "market_version_id": batch.market_version_id,
        "budget": batch.budget,
        "note": batch.note,
        "source_hash": batch.source_hash,
        "selections": [
            {"order_id": s.order_id, "weight": s.weight} for s in batch.selections
        ],
    }
