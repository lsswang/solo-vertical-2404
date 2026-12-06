from __future__ import annotations

import argparse
import json
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any, Optional, Sequence

from .canonical import json_safe, read_json
from .errors import ScoringRoomError
from .lending_cli import LENDING_TOP_COMMANDS, add_lending_parsers, dispatch_lending
from .room import ScoringRoom


def fmt(value: Any) -> str:
    if value is None:
        return "-"
    if isinstance(value, Decimal):
        text = format(value, "f")
        if "." in text:
            text = text.rstrip("0").rstrip(".")
        return text or "0"
    if isinstance(value, float):
        return ("%.12g" % value)
    return str(value)


def print_json(obj: Any) -> None:
    print(json.dumps(json_safe(obj), ensure_ascii=False, indent=2))


def _add_store(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--store", default="scoring_room_data", help="记分室数据目录")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m scoring_room",
        description="离线障碍预测记分室：版本化行情、共享棒先后、整组最坏情形与可回放成绩。",
    )
    common = argparse.ArgumentParser(add_help=False)
    _add_store(common)

    sub = parser.add_subparsers(dest="command", required=True)

    market = sub.add_parser("market", parents=[common], help="行情版本管理")
    market_sub = market.add_subparsers(dest="market_command", required=True)
    m_add = market_sub.add_parser("add", parents=[common], help="录入一份原始行情版本 JSON")
    m_add.add_argument("file")
    m_show = market_sub.add_parser("show", parents=[common], help="读回行情版本原始录入")
    m_show.add_argument("market_version_id")
    market_sub.add_parser("list", parents=[common], help="列出行情版本")

    decl = sub.add_parser("declaration", parents=[common], help="原申报管理")
    decl_sub = decl.add_subparsers(dest="declaration_command", required=True)
    d_add = decl_sub.add_parser("add", parents=[common], help="录入一笔申报 JSON（或申报数组）")
    d_add.add_argument("file")
    d_show = decl_sub.add_parser("show", parents=[common], help="读回原申报")
    d_show.add_argument("order_id")
    d_show.add_argument("--normalized", action="store_true", help="输出规范化后的记分字段")
    decl_sub.add_parser("list", parents=[common], help="列出原申报")

    index = sub.add_parser("index", parents=[common], help="行情版本可复用索引")
    index_sub = index.add_subparsers(dest="index_command", required=True)
    i_build = index_sub.add_parser("build", parents=[common], help="建立/复用行情路线索引")
    i_build.add_argument("market_version_id")
    i_build.add_argument("--force", action="store_true")
    i_show = index_sub.add_parser("show", parents=[common], help="查看索引摘要")
    i_show.add_argument("market_version_id")

    review = sub.add_parser("review", parents=[common], help="批次评议与成绩核对")
    review_sub = review.add_subparsers(dest="review_command", required=True)
    r_run = review_sub.add_parser("run", parents=[common], help="按入围批次复评并保存成绩")
    r_run.add_argument("batch_file")
    r_run.add_argument("--mode", choices=["index", "direct", "auto"], default="index")
    r_run.add_argument("--json", action="store_true", help="输出完整 JSON")
    r_show = review_sub.add_parser("show", parents=[common], help="读回成绩记录")
    r_show.add_argument("review_id")
    r_show.add_argument("--json", action="store_true")
    r_verify = review_sub.add_parser("verify", parents=[common], help="用原申报和行情重算核对")
    r_verify.add_argument("review_id")
    review_sub.add_parser("list", parents=[common], help="列出成绩记录")

    reeval = sub.add_parser("reevaluate", parents=[common], help="以旧成绩为 lineage，用同批或新批次复评")
    reeval.add_argument("review_id")
    reeval.add_argument("--batch", help="新批次 JSON；缺省重跑旧批次名单")
    reeval.add_argument("--mode", choices=["index", "direct", "auto"], default="index")
    reeval.add_argument("--json", action="store_true")

    routes = sub.add_parser("routes", parents=[common], help="按版本检索各可行走法与逐单结果")
    routes.add_argument("market_version_id")
    routes.add_argument("--order", action="append", help="可重复；只查这些单号")
    routes.add_argument("--limit", type=int, default=100)
    routes.add_argument("--json", action="store_true")

    # 教案审批台 / 分馆借阅端（生产端风险档 + 借阅端申请/预约/生命周期/借用范围）。
    add_lending_parsers(sub, common)

    # 同一套借阅台命令也挂在 `lending`（别名 library/desk）命名空间下，
    # 便于 `python -m scoring_room lending loan apply ...` 这类入口调用。
    lending_root = sub.add_parser(
        "lending",
        aliases=["library", "desk"],
        parents=[common],
        help="教案审批台/分馆借阅端（其下子命令与顶层 loan/branch/plan/scope 等相同）",
    )
    lending_root_sub = lending_root.add_subparsers(dest="lending_command", required=True)
    add_lending_parsers(lending_root_sub, common)

    return parser


def format_review(record: dict[str, Any]) -> str:
    result = record.get("result", {})
    refs = record.get("input_refs", {})
    lines: list[str] = []
    lines.append(f"成绩记录: {record.get('review_id')}")
    lines.append(f"创建时间: {record.get('created_at')}    求解方式: {record.get('evaluation_mode')}")
    if record.get("based_on_review_id"):
        lines.append(f"复评自: {record['based_on_review_id']}")
    lines.append(
        f"行情版本: {refs.get('market_version_id')}  内容哈希: {str(refs.get('market_version_hash'))[:16]}…"
    )
    if refs.get("index"):
        lines.append(f"复用索引: {refs['index'].get('index_id')}  路线总数: {refs['index'].get('route_count')}")

    batch = result.get("batch", {})
    lines.append(f"批次: {batch.get('batch_id')}    预算: {fmt(result.get('budget', batch.get('budget')))}")
    lines.append(f"结论: {result.get('decision')}    签本期成绩: {'是' if result.get('signed') else '否'}")

    if result.get("status") == "undetermined":
        lines.append("未定件（单列，不拼组成绩）:")
        for item in result.get("undetermined_orders", []):
            lines.append(
                f"  - {item['order_id']}: {item['reason']} @ {item.get('bar_id') or item.get('last_checked_bar_id')}；{item.get('message')}"
            )
        return "\n".join(lines)

    lines.append(
        f"整组最坏加权平方误差: {fmt(result.get('worst_loss'))}    "
        f"预算余量: {fmt(result.get('budget_margin'))}    "
        f"最好情形: {fmt(result.get('best_loss'))}"
    )
    worst = result.get("worst_case", {})
    route = worst.get("route", {})
    lines.append(f"可回放最坏共享走法: {route.get('route_id')}  bits={route.get('bits')}（1=OHLC先高，0=OLHC先低）")

    lines.append("同棒共享先后决策:")
    for decision in result.get("shared_bar_decisions", []):
        lines.append(
            f"  - {decision['bar_id']} [{decision['bar_index']}]: "
            f"若该棒先高组损失={fmt(decision['aggregate_loss_if_high_first'])}，"
            f"若先低组损失={fmt(decision['aggregate_loss_if_low_first'])} -> "
            f"{decision['worst_orientation_code']}（tie={decision['tie']}）"
        )

    lines.append("最坏整条路线下逐单成绩:")
    for item in worst.get("per_order", []):
        lines.append(
            f"  - {item['order_id']}: p={fmt(item['prob_up'])} w={fmt(item['effective_weight'])} "
            f"实际={item['worst_route_outcome']}({item['outcome_label']}) "
            f"命中棒={item['decision_bar_id']} 边界={item['hit_evidence'].get('side')} "
            f"SE={fmt(item['squared_error'])} 加权损失={fmt(item['weighted_loss'])}"
        )

    cross = result.get("exhaustive_crosscheck", {})
    if cross.get("performed"):
        ids = cross.get("worst_route_ids", [])
        shown = ", ".join(ids[:8]) + (" …" if len(ids) > 8 else "")
        lines.append(
            f"穷举核对: {cross.get('route_count')} 条全程，最坏={fmt(cross.get('exhaustive_worst_loss'))}，"
            f"与解析上界一致={cross.get('matching_optimization')}；最坏路线 {len(ids)} 条: {shown}"
        )
    else:
        lines.append(f"穷举核对: 未全枚举（{cross.get('route_count')} 条），使用共享棒变量精确求上界并重放所选路线。")
    return "\n".join(lines)


def format_routes(payload: dict[str, Any]) -> str:
    lines = [
        f"行情 {payload['market_version_id']} hash={payload['market_version_hash'][:16]}…",
        f"棒数={payload['bar_count']} 可行全程总数={payload['route_count']} 返回={payload['returned_route_count']}",
    ]
    for route in payload["routes"]:
        lines.append(f"路线 {route['route_id']} bits={route['bits']}")
        for order in route["orders"]:
            if order["status"] == "hit":
                lines.append(
                    f"  {order['order_id']}: y={order['outcome']} {order['outcome_label']} "
                    f"棒={order['bar_id']} 边界={order['hit'].get('side')} @ {order['hit'].get('boundary_price')}"
                )
            else:
                lines.append(f"  {order['order_id']}: 未定 {order['reason']} @ {order.get('bar_id')}")
    return "\n".join(lines)


def _load_file(path: str) -> Any:
    return read_json(path)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    room = ScoringRoom(args.store)

    try:
        if args.command in LENDING_TOP_COMMANDS or args.command in {"lending", "library", "desk"}:
            # `scoring_room lending|library|desk <group> ...` 嵌套命名空间归一化。
            if args.command in {"lending", "library", "desk"}:
                args.command = args.lending_command
            return dispatch_lending(args)

        if args.command == "market":
            if args.market_command == "add":
                payload = _load_file(args.file)
                market = room.add_market(payload)
                print(f"行情版本已保存: {market.version_id}")
                print(f"content_hash={market.content_hash}  bars={len(market.bars)}  gaps={sorted(market.gap_before)}")
            elif args.market_command == "show":
                record = room.get_market_record(args.market_version_id)
                print_json(record.get("original_payload", record.get("market")))
            elif args.market_command == "list":
                print_json(room.list_markets())
            return 0

        if args.command == "declaration":
            if args.declaration_command == "add":
                payload = _load_file(args.file)
                payloads = payload if isinstance(payload, list) else [payload]
                orders = room.add_declarations(payloads)
                for order in orders:
                    print(f"原申报已读回保存: {order.order_id} hash={order.declaration_hash[:16]}…")
            elif args.declaration_command == "show":
                record = room.get_declaration_record(args.order_id)
                if args.normalized:
                    order = room.order_from_dict(record)
                    print_json(room.order_dict(order))
                else:
                    print_json(record.get("original_payload", record.get("declaration")))
            elif args.declaration_command == "list":
                print_json(room.list_declarations())
            return 0

        if args.command == "index":
            if args.index_command == "build":
                index = room.build_index(args.market_version_id, force=args.force)
                print_json({"index": {k: v for k, v in index.items() if k != "route_catalog"}})
                print(f"索引已建立/复用: {index['index_id']}，路线数={index['route_count']}")
            elif args.index_command == "show":
                index = room.get_index(args.market_version_id)
                print_json({k: v for k, v in index.items() if k != "route_catalog"})
            return 0

        if args.command == "review":
            if args.review_command == "run":
                record = room.review_file(args.batch_file, mode=args.mode)
                if args.json:
                    print_json(record)
                else:
                    print(format_review(record))
                    print(f"\n成绩记录文件: {Path(args.store) / 'reviews' / (record['review_id'] + '.json')}")
            elif args.review_command == "show":
                record = room.get_review(args.review_id)
                if args.json:
                    print_json(record)
                else:
                    print(format_review(record))
            elif args.review_command == "verify":
                verification = room.verify_review(args.review_id)
                print_json(verification)
                if not verification["ok"]:
                    return 2
            elif args.review_command == "list":
                print_json(room.list_reviews())
            return 0

        if args.command == "reevaluate":
            old = room.get_review(args.review_id)
            if args.batch:
                payload = _load_file(args.batch)
            else:
                payload = old["result"]["batch"]
            record = room.review_batch(
                payload,
                mode=args.mode,
                based_on_review_id=args.review_id,
            )
            if args.json:
                print_json(record)
            else:
                print(format_review(record))
                print(f"\n新成绩记录文件: {Path(args.store) / 'reviews' / (record['review_id'] + '.json')}")
            return 0

        if args.command == "routes":
            payload = room.query_routes(
                args.market_version_id,
                order_ids=args.order or None,
                limit=args.limit,
            )
            if args.json:
                print_json(payload)
            else:
                print(format_routes(payload))
            return 0

        parser.error(f"未实现命令: {args.command}")
    except ScoringRoomError as exc:
        print(f"错误: {exc}", file=sys.stderr)
        return 1
    except FileNotFoundError as exc:
        print(f"文件不存在: {exc.filename}", file=sys.stderr)
        return 1
    except KeyError as exc:
        print(f"缺少对象: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
