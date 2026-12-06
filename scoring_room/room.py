from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any, Optional

from . import REVIEW_SCHEMA
from .canonical import D, now_iso, read_json, sha256_json, write_json
from .declarations import parse_batch, parse_order
from .engine import evaluate_review, query_routes
from .errors import StorageError
from .index import build_market_index, index_id_for_market, index_summary
from .market import market_from_dict, parse_market
from .model import BatchSelection, OrderDeclaration, ReviewBatch
from .paths import build_market_replay, simulate_order_route


class ScoringRoom:
    def __init__(self, root: str | Path = "./scoring_room_data"):
        self.root = Path(root)
        self.markets_dir = self.root / "markets"
        self.declarations_dir = self.root / "declarations"
        self.indexes_dir = self.root / "indexes"
        self.reviews_dir = self.root / "reviews"
        for directory in (
            self.markets_dir,
            self.declarations_dir,
            self.indexes_dir,
            self.reviews_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)

    # ----------------------------- market versions -----------------------------
    def add_market(self, payload: dict[str, Any]) -> Any:
        market = parse_market(payload)
        path = self.markets_dir / f"{market.version_id}.json"
        if path.exists():
            existing = read_json(path)
            existing_market = market_from_dict(existing)
            if existing_market.content_hash != market.content_hash:
                raise StorageError(
                    f"行情版本号 {market.version_id} 已对应另一份原始棒内容；"
                    "请使用新的 version_id 或内容哈希版本。"
                )
            return existing_market
        write_json(
            path,
            {
                "schema": "score-room-market-record/v1",
                "market": self._market_dict(market),
                "original_payload": payload,
            },
        )
        return market

    def get_market_record(self, version_id: str) -> dict[str, Any]:
        path = self.markets_dir / f"{version_id}.json"
        if not path.exists():
            raise StorageError(f"找不到行情版本 {version_id}，请先 ingest market")
        return read_json(path)

    @staticmethod
    def _market_dict(market) -> dict[str, Any]:
        from .market import market_to_dict

        return market_to_dict(market)

    def get_market(self, version_id: str):
        path = self.markets_dir / f"{version_id}.json"
        if not path.exists():
            raise StorageError(f"找不到行情版本 {version_id}，请先 ingest market")
        return market_from_dict(read_json(path))

    def list_markets(self) -> list[dict[str, Any]]:
        result = []
        for path in sorted(self.markets_dir.glob("*.json")):
            data = read_json(path)
            market = market_from_dict(data)
            result.append(
                {
                    "version_id": market.version_id,
                    "content_hash": market.content_hash,
                    "bar_count": len(market.bars),
                    "gap_before_indices": sorted(market.gap_before),
                    "note": market.note,
                }
            )
        return result

    # ----------------------------- declarations -----------------------------
    def add_declaration(self, payload: dict[str, Any]) -> OrderDeclaration:
        market = None
        version_id = payload.get("market_version_id") or payload.get("version_id")
        if version_id:
            try:
                market = self.get_market(str(version_id))
            except StorageError:
                market = None
        order = parse_order(payload, market=market)
        path = self.declarations_dir / f"{order.order_id}.json"
        if path.exists():
            existing = read_json(path)
            existing_order = self.order_from_dict(existing)
            if existing_order.declaration_hash != order.declaration_hash:
                raise StorageError(f"单号 {order.order_id} 的原申报已存在且内容不同；原申报不可覆盖。")
            return existing_order

        write_json(
            path,
            {
                "schema": "score-room-declaration-record/v1",
                "original_payload": payload,
                "declaration": self.order_dict(order),
            },
        )
        return order

    def add_declarations(self, payloads: list[dict[str, Any]]) -> list[OrderDeclaration]:
        return [self.add_declaration(payload) for payload in payloads]

    def get_declaration(self, order_id: str) -> OrderDeclaration:
        return self.order_from_dict(self.get_declaration_record(order_id))

    def get_declaration_record(self, order_id: str) -> dict[str, Any]:
        path = self.declarations_dir / f"{order_id}.json"
        if not path.exists():
            raise StorageError(f"找不到原申报 {order_id}")
        return read_json(path)

    def list_declarations(self) -> list[dict[str, Any]]:
        result = []
        for path in sorted(self.declarations_dir.glob("*.json")):
            record = read_json(path)
            order = self.order_from_dict(record)
            result.append(
                {
                    "order_id": order.order_id,
                    "market_version_id": order.market_version_id,
                    "start_bar_id": order.start_bar_id,
                    "prob_up": order.prob_up,
                    "weight": order.weight,
                    "declaration_hash": order.declaration_hash,
                    "submitted_at": order.submitted_at,
                }
            )
        return result

    @staticmethod
    def order_dict(order: OrderDeclaration) -> dict[str, Any]:
        from .declarations import order_to_dict

        return order_to_dict(order)

    @staticmethod
    def order_from_dict(record: dict[str, Any]) -> OrderDeclaration:
        data = record.get("declaration", record)
        return OrderDeclaration(
            order_id=str(data["order_id"]),
            market_version_id=str(data["market_version_id"]),
            start_bar_id=str(data["start_bar_id"]),
            upper=D(data["upper"]),
            lower=D(data["lower"]),
            prob_up=D(data["prob_up"]),
            weight=D(data.get("weight", 1)),
            submitted_at=str(data.get("submitted_at", "")),
            declaration_hash=str(data.get("declaration_hash", "")),
            deadline_bar_id=data.get("deadline_bar_id"),
            note=data.get("note"),
        )

    # ----------------------------- reusable index -----------------------------
    def build_index(self, market_version_id: str, *, force: bool = False) -> dict[str, Any]:
        market = self.get_market(market_version_id)
        index_id = index_id_for_market(market)
        directory = self.indexes_dir / market_version_id
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{index_id}.json"
        if path.exists() and not force:
            return read_json(path)
        index = build_market_index(market)
        write_json(path, index)
        return index

    def get_index(self, market_version_id: str) -> dict[str, Any]:
        directory = self.indexes_dir / market_version_id
        files = sorted(directory.glob("idx_*.json")) if directory.exists() else []
        if not files:
            raise StorageError(f"行情版本 {market_version_id} 尚未建立可复用索引")
        return read_json(files[-1])

    # ----------------------------- review records -----------------------------
    def review_batch(
        self,
        payload: dict[str, Any],
        *,
        mode: str = "index",
        based_on_review_id: Optional[str] = None,
    ) -> dict[str, Any]:
        if mode not in {"index", "direct", "auto"}:
            raise ValueError("mode 必须是 index、direct 或 auto")
        batch = parse_batch(payload)
        market = self.get_market(batch.market_version_id)
        orders_by_id = {
            selection.order_id: self.get_declaration(selection.order_id)
            for selection in batch.selections
        }

        index_record = None
        if mode == "index":
            index_record = self.build_index(batch.market_version_id)
        elif mode == "auto":
            try:
                index_record = self.get_index(batch.market_version_id)
            except StorageError:
                index_record = None

        result = evaluate_review(market, orders_by_id, batch)
        review_id = "rev_" + uuid.uuid4().hex[:12]
        record = {
            "schema": REVIEW_SCHEMA,
            "review_id": review_id,
            "created_at": now_iso(),
            "evaluation_mode": mode,
            "based_on_review_id": based_on_review_id,
            "input_refs": {
                "batch_source_hash": batch.source_hash,
                "market_version_id": market.version_id,
                "market_version_hash": market.content_hash,
                "declaration_hashes": {
                    oid: order.declaration_hash for oid, order in orders_by_id.items()
                },
                "index": index_summary(index_record) if index_record else None,
            },
            "result": result,
        }
        write_json(self.reviews_dir / f"{review_id}.json", record)
        return record

    def review_file(self, path: str | Path, *, mode: str = "index", based_on_review_id=None) -> dict[str, Any]:
        payload = read_json(path)
        return self.review_batch(payload, mode=mode, based_on_review_id=based_on_review_id)

    def get_review(self, review_id: str) -> dict[str, Any]:
        path = self.reviews_dir / f"{review_id}.json"
        if not path.exists():
            raise StorageError(f"找不到成绩记录 {review_id}")
        return read_json(path)

    def list_reviews(self) -> list[dict[str, Any]]:
        rows = []
        for path in sorted(self.reviews_dir.glob("rev_*.json")):
            record = read_json(path)
            result = record.get("result", {})
            rows.append(
                {
                    "review_id": record["review_id"],
                    "created_at": record["created_at"],
                    "batch_id": result.get("batch", {}).get("batch_id"),
                    "market_version_id": record.get("input_refs", {}).get("market_version_id"),
                    "status": result.get("status"),
                    "signed": result.get("signed"),
                    "worst_loss": result.get("worst_loss"),
                    "budget": result.get("budget"),
                    "mode": record.get("evaluation_mode"),
                }
            )
        return rows

    def verify_review(self, review_id: str) -> dict[str, Any]:
        record = self.get_review(review_id)
        result = record["result"]
        refs = record["input_refs"]
        market = self.get_market(refs["market_version_id"])
        checks = []

        def add_check(name: str, ok: bool, detail: Any = None) -> None:
            checks.append({"check": name, "ok": bool(ok), "detail": detail})

        add_check("market_version_hash", market.content_hash == refs["market_version_hash"], {
            "stored": refs["market_version_hash"],
            "current": market.content_hash,
        })

        batch_data = result["batch"]
        batch = ReviewBatch(
            batch_id=batch_data["batch_id"],
            market_version_id=batch_data["market_version_id"],
            budget=D(batch_data["budget"]),
            selections=tuple(
                BatchSelection(
                    order_id=s["order_id"],
                    weight=D(s["weight"]) if s.get("weight") is not None else None,
                )
                for s in batch_data["selections"]
            ),
            source_hash=batch_data.get("source_hash", ""),
            note=batch_data.get("note"),
        )
        orders_by_id = {}
        for selection in batch.selections:
            order = self.get_declaration(selection.order_id)
            orders_by_id[order.order_id] = order
            expected_hash = refs["declaration_hashes"].get(order.order_id)
            add_check(
                f"declaration_hash:{order.order_id}",
                order.declaration_hash == expected_hash,
                {"stored": expected_hash, "current": order.declaration_hash},
            )

        recomputed = evaluate_review(market, orders_by_id, batch)
        add_check("decision", recomputed["decision"] == result["decision"], {
            "stored": result["decision"],
            "recomputed": recomputed["decision"],
        })
        add_check("status", recomputed["status"] == result["status"], {
            "stored": result["status"],
            "recomputed": recomputed["status"],
        })

        if result["status"] == "undetermined":
            stored_ids = [x["order_id"] for x in result.get("undetermined_orders", [])]
            new_ids = [x["order_id"] for x in recomputed.get("undetermined_orders", [])]
            add_check("undetermined_list", stored_ids == new_ids, {"stored": stored_ids, "recomputed": new_ids})
        else:
            stored_worst = D(result["worst_loss"])
            new_worst = recomputed["worst_loss"]
            add_check(
                "worst_loss",
                abs(stored_worst - new_worst) <= Decimal_tolerance(),
                {"stored": format(stored_worst, "f"), "recomputed": format(new_worst, "f")},
            )
            stored_route_bits = result["worst_case"]["route"]["bits"]
            replay = build_market_replay(market, tuple(int(c) for c in stored_route_bits))
            add_check(
                "replay_route",
                replay["route_id"] == result["worst_case"]["route"]["route_id"],
                {"route_id": replay["route_id"], "bits": replay["bits"]},
            )
            for stored_order in result["worst_case"]["per_order"]:
                order = orders_by_id[stored_order["order_id"]]
                route_result = simulate_order_route(order, market, replay["orientation_bits"])
                add_check(
                    f"route_outcome:{order.order_id}",
                    route_result.outcome == stored_order["worst_route_outcome"],
                    {
                        "stored": stored_order["worst_route_outcome"],
                        "replayed": route_result.outcome,
                        "bar_id": route_result.bar_id,
                    },
                )

        if refs.get("index"):
            index_record = self.get_index(refs["market_version_id"])
            add_check(
                "reusable_index",
                index_record["index_id"] == refs["index"]["index_id"]
                and index_record["market_version_hash"] == market.content_hash,
                {"index_id": index_record["index_id"]},
            )

        ok = all(check["ok"] for check in checks)
        return {"review_id": review_id, "ok": ok, "checks": checks}

    def query_routes(self, market_version_id: str, order_ids: Optional[list[str]] = None, limit: int = 100):
        market = self.get_market(market_version_id)
        if order_ids:
            orders = [self.get_declaration(oid) for oid in order_ids]
        else:
            orders = [
                self.order_from_dict(read_json(path))
                for path in sorted(self.declarations_dir.glob("*.json"))
            ]
            orders = [o for o in orders if o.market_version_id == market_version_id]
        return query_routes(market, orders, limit=limit)

    def lending_desk(self, **kwargs: Any):
        """返回与本记分室共用同一离线根目录的教案审批台/借阅端门面。

        延迟导入以避免 ``lending`` 与 ``room`` 之间的循环导入。
        """
        from .lending import LendingDesk

        return LendingDesk(self.root, scoring=self, **kwargs)


def Decimal_tolerance():
    from decimal import Decimal

    return Decimal("0.000000001")
