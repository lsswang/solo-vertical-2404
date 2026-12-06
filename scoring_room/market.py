from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any, Optional

from .canonical import D, canonical_text, sha256_text
from .errors import MarketError, ParseError
from .model import Bar, MarketVersion


def _number(obj: dict[str, Any], keys: tuple[str, ...], *, required: bool = True) -> Optional[Decimal]:
    for key in keys:
        if key in obj and obj[key] is not None:
            try:
                return D(obj[key])
            except Exception as exc:
                raise ParseError(f"字段 {key} 不是数值: {obj[key]!r}") from exc
    if required:
        raise ParseError(f"缺少必需行情字段，接受键名: {', '.join(keys)}")
    return None


def parse_timestamp(value: Any) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, Decimal) and not isinstance(value, bool):
        return float(value)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    text = str(value).strip()
    try:
        return float(text)
    except ValueError:
        pass
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return dt.timestamp()
    except ValueError:
        return None


def _resolve_bar_index(bar_id: str, bars: tuple[Bar, ...]) -> int:
    for i, bar in enumerate(bars):
        if bar.bar_id == bar_id:
            return i
    raise MarketError(f"行情版本中找不到棒号 {bar_id!r}")


def parse_market(payload: dict[str, Any]) -> MarketVersion:
    if not isinstance(payload, dict):
        raise ParseError("行情版本必须是 JSON 对象")

    raw_bars = payload.get("bars")
    if raw_bars is None:
        raw_bars = payload.get("candles") or payload.get("minute_bars")
    if not isinstance(raw_bars, list) or not raw_bars:
        raise ParseError("行情版本必须包含非空 bars 数组")

    supplied_id = payload.get("version_id") or payload.get("id")
    version_id = str(supplied_id) if supplied_id is not None else ""
    interval = _number(
        payload,
        ("interval_seconds", "bar_interval_seconds", "interval", "period_seconds"),
        required=False,
    )

    bars: list[Bar] = []
    seen_ids: set[str] = set()
    timestamps: list[Optional[float]] = []

    for idx, raw in enumerate(raw_bars):
        if not isinstance(raw, dict):
            raise ParseError(f"第 {idx + 1} 根棒不是对象")
        bar_id = str(raw.get("bar_id") or raw.get("id") or f"b{idx + 1}")
        if bar_id in seen_ids:
            raise ParseError(f"棒号重复: {bar_id}")
        seen_ids.add(bar_id)

        open_price = _number(raw, ("open", "o"))
        high = _number(raw, ("high", "h"))
        low = _number(raw, ("low", "l"))
        close = _number(raw, ("close", "c"))
        if high < max(open_price, close):
            raise ParseError(f"{bar_id}: high 必须不小于 open/close")
        if low > min(open_price, close):
            raise ParseError(f"{bar_id}: low 必须不大于 open/close")
        if high < low:
            raise ParseError(f"{bar_id}: high 小于 low")

        ts_raw = raw.get("timestamp") or raw.get("ts") or raw.get("time")
        ts = parse_timestamp(ts_raw)
        if ts_raw is not None and ts is None:
            raise ParseError(f"{bar_id}: 无法解析时间戳 {ts_raw!r}")
        timestamps.append(ts)

        gap_before = bool(raw.get("gap_before", raw.get("gap", False)))
        bars.append(
            Bar(
                bar_id=bar_id,
                open=open_price,
                high=high,
                low=low,
                close=close,
                timestamp=str(ts_raw) if ts_raw is not None else None,
                gap_before=gap_before,
            )
        )

    bar_tuple = tuple(bars)
    gap_before: set[int] = {i for i, bar in enumerate(bar_tuple) if bar.gap_before}

    # Explicit gap declarations.
    for gap in payload.get("gaps", []) or []:
        if isinstance(gap, str):
            gap_before.add(_resolve_bar_index(gap, bar_tuple))
            continue
        if not isinstance(gap, dict):
            raise ParseError("gaps 条目必须是对象或棒号字符串")
        if "before_index" in gap and gap["before_index"] is not None:
            gap_before.add(int(gap["before_index"]))
        if "after_index" in gap and gap["after_index"] is not None:
            gap_before.add(int(gap["after_index"]) + 1)
        if gap.get("before_bar_id"):
            gap_before.add(_resolve_bar_index(str(gap["before_bar_id"]), bar_tuple))
        if gap.get("after_bar_id"):
            after = _resolve_bar_index(str(gap["after_bar_id"]), bar_tuple)
            gap_before.add(after + 1)

    # Detect missing minute bars from a regular timestamp grid.
    if interval is not None and interval > 0 and all(t is not None for t in timestamps):
        interval_f = float(interval)
        for i in range(1, len(bar_tuple)):
            delta = timestamps[i] - timestamps[i - 1]  # type: ignore[operator]
            if delta < -1e-9:
                raise ParseError(f"棒 {bar_tuple[i].bar_id} 的时间戳早于前一根")
            if delta > interval_f + 1e-6:
                gap_before.add(i)

    normalized = {
        "version_id": version_id or None,
        "interval_seconds": format(interval, "f") if interval is not None else None,
        "note": payload.get("note"),
        "gap_before_indices": sorted(gap_before),
        "bars": [
            {
                "bar_id": b.bar_id,
                "open": format(b.open, "f"),
                "high": format(b.high, "f"),
                "low": format(b.low, "f"),
                "close": format(b.close, "f"),
                "timestamp": b.timestamp,
            }
            for b in bar_tuple
        ],
    }
    content_hash = sha256_text(canonical_text(normalized))
    if not version_id:
        version_id = f"mv_{content_hash[:12]}"

    return MarketVersion(
        version_id=version_id,
        bars=bar_tuple,
        content_hash=content_hash,
        gap_before=frozenset(gap_before),
        interval_seconds=interval,
        note=payload.get("note"),
    )


def market_to_dict(market: MarketVersion) -> dict[str, Any]:
    return {
        "schema": "score-room-market/v1",
        "version_id": market.version_id,
        "content_hash": market.content_hash,
        "interval_seconds": market.interval_seconds,
        "note": market.note,
        "gap_before_indices": sorted(market.gap_before),
        "bars": [
            {
                "bar_id": b.bar_id,
                "open": b.open,
                "high": b.high,
                "low": b.low,
                "close": b.close,
                "timestamp": b.timestamp,
                "gap_before": b.gap_before,
            }
            for b in market.bars
        ],
    }


def market_from_dict(data: dict[str, Any]) -> MarketVersion:
    if "market" in data and isinstance(data["market"], dict):
        data = data["market"]
    bars: list[Bar] = []
    for raw in data.get("bars", []):
        bars.append(
            Bar(
                bar_id=str(raw["bar_id"]),
                open=D(raw["open"]),
                high=D(raw["high"]),
                low=D(raw["low"]),
                close=D(raw["close"]),
                timestamp=raw.get("timestamp"),
                gap_before=bool(raw.get("gap_before", False)),
            )
        )
    gap_indices = set(data.get("gap_before_indices", []))
    # Keep per-bar flags and persisted gap indices consistent.
    for i, bar in enumerate(bars):
        if bar.gap_before:
            gap_indices.add(i)
    return MarketVersion(
        version_id=str(data["version_id"]),
        bars=tuple(bars),
        content_hash=str(data.get("content_hash") or sha256_text(canonical_text(data))),
        gap_before=frozenset(gap_indices),
        interval_seconds=D(data["interval_seconds"]) if data.get("interval_seconds") is not None else None,
        note=data.get("note"),
    )


def bar_index(market: MarketVersion, bar_id: str) -> int:
    for i, bar in enumerate(market.bars):
        if bar.bar_id == bar_id:
            return i
    raise MarketError(f"行情版本 {market.version_id} 中找不到棒号 {bar_id!r}")
