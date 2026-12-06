from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Iterable, Optional, Sequence

from .model import Bar, BarHit, Classification, OrderDeclaration, OrderRouteResult, MarketVersion

HIGH_FIRST = 1   # O -> H -> L -> C；在两界之间出发时，该棒的共享先后为“先高后低”
LOW_FIRST = 0    # O -> L -> H -> C；共享先后为“先低后高”

ORIENTATION_CODE = {HIGH_FIRST: "OHLC", LOW_FIRST: "OLHC"}
ORIENTATION_NAME = {HIGH_FIRST: "high_first", LOW_FIRST: "low_first"}


@dataclass(frozen=True)
class Segment:
    index: int
    from_name: str
    to_name: str
    from_price: Decimal
    to_price: Decimal


def segments_for_bar(bar: Bar, orientation: int) -> tuple[Segment, ...]:
    if orientation == HIGH_FIRST:
        names = ("open", "high", "low", "close")
    elif orientation == LOW_FIRST:
        names = ("open", "low", "high", "close")
    else:
        raise ValueError(f"未知棒内走法: {orientation}")
    prices = {"open": bar.open, "high": bar.high, "low": bar.low, "close": bar.close}
    return tuple(
        Segment(i, names[i], names[i + 1], prices[names[i]], prices[names[i + 1]])
        for i in range(3)
    )


def _level_parameter(start: Decimal, end: Decimal, level: Decimal) -> Optional[Decimal]:
    """Parameter t in [0,1] where the straight segment reaches level."""
    if start == end:
        return Decimal(0) if level == start else None
    t = (level - start) / (end - start)
    if Decimal(0) <= t <= Decimal(1):
        return t
    return None


def find_bar_hit(
    bar: Bar, orientation: int, upper: Decimal, lower: Decimal
) -> Optional[BarHit]:
    """Return the first barrier touched while walking one allowed bar route."""
    for segment in segments_for_bar(bar, orientation):
        candidates: list[tuple[Decimal, int, str, Decimal]] = []
        for side, level in (("upper", upper), ("lower", lower)):
            t = _level_parameter(segment.from_price, segment.to_price, level)
            if t is not None:
                # Same t is impossible for distinct barriers on a non-degenerate segment.
                candidates.append((t, 0 if side == "upper" else 1, side, level))
        if candidates:
            t, _, side, level = min(candidates, key=lambda item: (item[0], item[1]))
            return BarHit(
                bar_id=bar.bar_id,
                orientation=orientation,
                side=side,
                outcome=1 if side == "upper" else 0,
                level=level,
                segment_index=segment.index,
                from_name=segment.from_name,
                to_name=segment.to_name,
                from_price=segment.from_price,
                to_price=segment.to_price,
                local_t=t,
            )
    return None


def start_and_deadline_indices(order: OrderDeclaration, market: MarketVersion) -> tuple[int, int]:
    start_idx = next(i for i, b in enumerate(market.bars) if b.bar_id == order.start_bar_id)
    if order.deadline_bar_id is None:
        deadline_idx = len(market.bars) - 1
    else:
        deadline_idx = next(i for i, b in enumerate(market.bars) if b.bar_id == order.deadline_bar_id)
    if deadline_idx < start_idx:
        raise ValueError(f"{order.order_id}: deadline 早于起始棒")
    return start_idx, deadline_idx


def _gap_before_active_bar(market: MarketVersion, bar_index: int, start_idx: int) -> bool:
    # A gap before the order's own starting bar predates the order and is irrelevant.
    return bar_index > start_idx and bar_index in market.gap_before


def classify_order(order: OrderDeclaration, market: MarketVersion) -> Classification:
    start_idx, deadline_idx = start_and_deadline_indices(order, market)

    if not (order.lower < market.bars[start_idx].open < order.upper):
        return Classification(
            status="undetermined",
            reason="start_price_not_between_barriers",
            decision_index=start_idx,
            decision_bar_id=market.bars[start_idx].bar_id,
        )

    for i in range(start_idx, deadline_idx + 1):
        bar = market.bars[i]
        if _gap_before_active_bar(market, i, start_idx):
            return Classification(
                status="undetermined",
                reason="raw_market_gap",
                decision_index=i,
                gap_before_bar_id=bar.bar_id,
                last_checked_bar_id=market.bars[i - 1].bar_id,
            )

        # Reachability by bar extremes is orientation-independent once O is between bounds.
        reaches_upper_extreme = bar.high >= order.upper
        reaches_lower_extreme = bar.low <= order.lower
        if not reaches_upper_extreme and not reaches_lower_extreme:
            continue

        high_first_hit = find_bar_hit(bar, HIGH_FIRST, order.upper, order.lower)
        low_first_hit = find_bar_hit(bar, LOW_FIRST, order.upper, order.lower)
        if high_first_hit is None or low_first_hit is None:
            raise RuntimeError(
                f"{order.order_id} / {bar.bar_id}: 极端值已越界但路径未产生命中"
            )

        ambiguous = high_first_hit.outcome != low_first_hit.outcome
        if ambiguous:
            return Classification(
                status="hit",
                decision_index=i,
                decision_bar_id=bar.bar_id,
                ambiguous=True,
                hits={HIGH_FIRST: high_first_hit, LOW_FIRST: low_first_hit},
            )
        return Classification(
            status="hit",
            decision_index=i,
            decision_bar_id=bar.bar_id,
            ambiguous=False,
            fixed_outcome=high_first_hit.outcome,
            hits={HIGH_FIRST: high_first_hit, LOW_FIRST: low_first_hit},
        )

    return Classification(
        status="undetermined",
        reason="deadline_without_touch",
        decision_index=deadline_idx,
        last_checked_bar_id=market.bars[deadline_idx].bar_id,
    )


def simulate_order_route(
    order: OrderDeclaration,
    market: MarketVersion,
    orientations: Sequence[int],
) -> OrderRouteResult:
    start_idx, deadline_idx = start_and_deadline_indices(order, market)
    if len(orientations) != len(market.bars):
        raise ValueError("orientation vector length does not match market bars")

    for i in range(start_idx, deadline_idx + 1):
        bar = market.bars[i]
        if _gap_before_active_bar(market, i, start_idx):
            return OrderRouteResult(
                order_id=order.order_id,
                status="undetermined",
                reason="raw_market_gap",
                bar_id=bar.bar_id,
            )
        hit = find_bar_hit(bar, int(orientations[i]), order.upper, order.lower)
        if hit is not None:
            return OrderRouteResult(
                order_id=order.order_id,
                status="hit",
                outcome=hit.outcome,
                hit=hit,
                bar_id=bar.bar_id,
            )

    return OrderRouteResult(
        order_id=order.order_id,
        status="undetermined",
        reason="deadline_without_touch",
        bar_id=market.bars[deadline_idx].bar_id,
    )


def bits_to_string(bits: Sequence[int]) -> str:
    return "".join("1" if int(b) == HIGH_FIRST else "0" for b in bits)


def route_id_for_bits(bits: Sequence[int]) -> str:
    # The bit string is itself the replayable shared choice: one bit per raw bar.
    return f"R-{bits_to_string(bits)}"


def iter_route_bits(bar_count: int) -> Iterable[tuple[int, ...]]:
    for mask in range(1 << bar_count):
        yield tuple((mask >> (bar_count - 1 - i)) & 1 for i in range(bar_count))


def build_market_replay(market: MarketVersion, orientations: Sequence[int]) -> dict:
    if len(orientations) != len(market.bars):
        raise ValueError("orientation vector length does not match market bars")

    bars_replay = []
    precedence = []
    full_path_points = []
    for i, bar in enumerate(market.bars):
        orientation = int(orientations[i])
        segments = segments_for_bar(bar, orientation)
        leg_order = [segments[0].from_name] + [seg.to_name for seg in segments]
        first_extreme = "high" if orientation == HIGH_FIRST else "low"
        second_extreme = "low" if orientation == HIGH_FIRST else "high"

        segment_data = [
            {
                "leg_index": seg.index,
                "from": seg.from_name,
                "to": seg.to_name,
                "from_price": seg.from_price,
                "to_price": seg.to_price,
                "direction": "up" if seg.to_price > seg.from_price else (
                    "down" if seg.to_price < seg.from_price else "flat"
                ),
            }
            for seg in segments
        ]
        bars_replay.append(
            {
                "bar_index": i,
                "bar_id": bar.bar_id,
                "orientation": orientation,
                "orientation_code": ORIENTATION_CODE[orientation],
                "orientation_name": ORIENTATION_NAME[orientation],
                "leg_order": leg_order,
                "segments": segment_data,
            }
        )
        precedence.append(
            {
                "bar_index": i,
                "bar_id": bar.bar_id,
                "orientation": orientation,
                "shared_precedence": [first_extreme, second_extreme],
                "leg_order": leg_order,
            }
        )
        for point_name, price in (
            ("open", bar.open),
            (leg_order[1], getattr(bar, leg_order[1])),
            (leg_order[2], getattr(bar, leg_order[2])),
            ("close", bar.close),
        ):
            full_path_points.append(
                {"bar_index": i, "bar_id": bar.bar_id, "point": point_name, "price": price}
            )

    bits = tuple(int(x) for x in orientations)
    return {
        "route_id": route_id_for_bits(bits),
        "bits": bits_to_string(bits),
        "orientation_bits": list(bits),
        "bar_replays": bars_replay,
        "shared_hit_precedence": precedence,
        "full_path_points": full_path_points,
    }
