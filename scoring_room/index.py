from __future__ import annotations

from typing import Any

from . import INDEX_SCHEMA
from .canonical import now_iso, sha256_text
from .market import MarketVersion
from .paths import (
    HIGH_FIRST,
    LOW_FIRST,
    ORIENTATION_CODE,
    build_market_replay,
    iter_route_bits,
    route_id_for_bits,
    segments_for_bar,
)


def index_id_for_market(market: MarketVersion) -> str:
    return "idx_" + sha256_text(market.content_hash + "|" + INDEX_SCHEMA)[:16]


def build_market_index(market: MarketVersion, max_catalog_routes: int = 4096) -> dict[str, Any]:
    """Build the reusable market-version index.

    The expensive, version-wide work is normalized raw bars plus both legal
    per-bar routes and their shared precedence. The full Cartesian catalog is
    materialized only for small bar counts; larger versions still have a
    deterministic route encoding and can replay/query any route on demand.
    """
    n = len(market.bars)
    route_count = 1 << n
    enumerated = route_count <= max_catalog_routes

    route_catalog: list[dict[str, Any]] = []
    if enumerated:
        for bits in iter_route_bits(n):
            route_catalog.append(
                {
                    "route_id": route_id_for_bits(bits),
                    "bits": "".join(str(b) for b in bits),
                    "orientation_codes": [ORIENTATION_CODE[b] for b in bits],
                }
            )

    bar_templates = []
    for i, bar in enumerate(market.bars):
        candidates = {}
        for orientation in (HIGH_FIRST, LOW_FIRST):
            segments = segments_for_bar(bar, orientation)
            candidates[str(orientation)] = {
                "code": ORIENTATION_CODE[orientation],
                "leg_order": [segments[0].from_name] + [s.to_name for s in segments],
                "segments": [
                    {
                        "leg_index": seg.index,
                        "from": seg.from_name,
                        "to": seg.to_name,
                        "from_price": seg.from_price,
                        "to_price": seg.to_price,
                    }
                    for seg in segments
                ],
            }
        bar_templates.append(
            {
                "bar_index": i,
                "bar_id": bar.bar_id,
                "raw": {
                    "open": bar.open,
                    "high": bar.high,
                    "low": bar.low,
                    "close": bar.close,
                    "timestamp": bar.timestamp,
                    "gap_before": bar.gap_before,
                },
                "candidate_routes": candidates,
            }
        )

    index_id = index_id_for_market(market)
    return {
        "schema": INDEX_SCHEMA,
        "index_id": index_id,
        "market_version_id": market.version_id,
        "market_version_hash": market.content_hash,
        "built_at": now_iso(),
        "bar_count": n,
        "route_count": route_count,
        "enumerated_catalog": enumerated,
        "max_catalog_routes": max_catalog_routes,
        "route_catalog_size": len(route_catalog),
        "route_catalog": route_catalog,
        "bar_templates": bar_templates,
        "shared_precedence_rules": {
            str(HIGH_FIRST): {
                "code": ORIENTATION_CODE[HIGH_FIRST],
                "first_extreme": "high",
                "second_extreme": "low",
            },
            str(LOW_FIRST): {
                "code": ORIENTATION_CODE[LOW_FIRST],
                "first_extreme": "low",
                "second_extreme": "high",
            },
        },
    }


def index_summary(index: dict[str, Any]) -> dict[str, Any]:
    return {
        "index_id": index["index_id"],
        "market_version_id": index["market_version_id"],
        "market_version_hash": index["market_version_hash"],
        "bar_count": index["bar_count"],
        "route_count": index["route_count"],
        "enumerated_catalog": index["enumerated_catalog"],
        "route_catalog_size": index["route_catalog_size"],
        "built_at": index["built_at"],
    }


def replay_index_route(market: MarketVersion, index: dict[str, Any], bits: str | tuple[int, ...]):
    if isinstance(bits, str):
        if len(bits) != len(market.bars) or any(ch not in "01" for ch in bits):
            raise ValueError("route bits must be a 0/1 string with one bit per bar")
        orientations = tuple(int(ch) for ch in bits)
    else:
        orientations = tuple(int(x) for x in bits)
    if index.get("market_version_hash") != market.content_hash:
        raise ValueError("index belongs to another market version")
    return build_market_replay(market, orientations)
