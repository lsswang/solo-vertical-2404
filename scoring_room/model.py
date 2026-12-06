from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Optional

from .canonical import D, now_iso


@dataclass(frozen=True)
class Bar:
    bar_id: str
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    timestamp: Optional[str] = None
    gap_before: bool = False


@dataclass(frozen=True)
class MarketVersion:
    version_id: str
    bars: tuple[Bar, ...]
    content_hash: str
    gap_before: frozenset[int]
    interval_seconds: Optional[Decimal] = None
    note: Optional[str] = None


@dataclass(frozen=True)
class OrderDeclaration:
    order_id: str
    market_version_id: str
    start_bar_id: str
    upper: Decimal
    lower: Decimal
    prob_up: Decimal
    weight: Decimal = field(default_factory=lambda: Decimal("1"))
    submitted_at: str = field(default_factory=now_iso)
    declaration_hash: str = ""
    deadline_bar_id: Optional[str] = None
    note: Optional[str] = None


@dataclass(frozen=True)
class BatchSelection:
    order_id: str
    weight: Optional[Decimal] = None


@dataclass(frozen=True)
class ReviewBatch:
    batch_id: str
    market_version_id: str
    budget: Decimal
    selections: tuple[BatchSelection, ...]
    source_hash: str
    note: Optional[str] = None


@dataclass(frozen=True)
class BarHit:
    bar_id: str
    orientation: int
    side: str  # "upper" or "lower"
    outcome: int  # 1 = upper first, 0 = lower first
    level: Decimal
    segment_index: int
    from_name: str
    to_name: str
    from_price: Decimal
    to_price: Decimal
    local_t: Decimal


@dataclass(frozen=True)
class Classification:
    status: str  # "hit" or "undetermined"
    reason: Optional[str] = None
    decision_index: Optional[int] = None
    decision_bar_id: Optional[str] = None
    ambiguous: bool = False
    fixed_outcome: Optional[int] = None
    hits: dict[int, BarHit] = field(default_factory=dict)
    gap_before_bar_id: Optional[str] = None
    last_checked_bar_id: Optional[str] = None


@dataclass(frozen=True)
class OrderRouteResult:
    order_id: str
    status: str
    outcome: Optional[int] = None
    hit: Optional[BarHit] = None
    reason: Optional[str] = None
    bar_id: Optional[str] = None
