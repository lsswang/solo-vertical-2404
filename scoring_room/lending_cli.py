"""教案审批台 / 借阅端命令行。

既可作为 ``python -m scoring_room loan apply ...`` 挂在记分室主 CLI 下，
也可通过 ``python -m scoring_room.lending ...`` 独立运行。
"""

from __future__ import annotations

import argparse
import json
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any, Optional, Sequence

from .canonical import json_dumps_exact, read_json
from .errors import ScoringRoomError
from .lending import LendingDesk


def print_exact_json(obj: Any) -> None:
    print(json_dumps_exact(obj, indent=2))


def _load_payload(path: str) -> Any:
    return read_json(path)


def _as_list(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if isinstance(payload, dict):
        return [payload]
    raise argparse.ArgumentTypeError("JSON 载荷必须是对象或对象数组")


# --------------------------------------------------------------------------- #
# 解析器
# --------------------------------------------------------------------------- #

def add_lending_parsers(top_sub: argparse._SubParsersAction, common: argparse.ArgumentParser) -> None:
    branch = top_sub.add_parser("branch", parents=[common], help="分馆配置：课堂用途授权与唯一课堂风险容量")
    branch_sub = branch.add_subparsers(dest="branch_command", required=True)
    b_add = branch_sub.add_parser("add", parents=[common], help="登记/幂等写入一个或多个分馆")
    b_add.add_argument("file")
    b_add.add_argument("--json", action="store_true")
    branch_sub.add_parser("list", parents=[common], help="列出分馆")
    b_show = branch_sub.add_parser("show", parents=[common], help="查看分馆配置")
    b_show.add_argument("branch_id")

    borrower = top_sub.add_parser("borrower", parents=[common], help="借阅人登记")
    borrower_sub = borrower.add_subparsers(dest="borrower_command", required=True)
    bo_add = borrower_sub.add_parser("add", parents=[common], help="登记一个或多个借阅人")
    bo_add.add_argument("file")
    bo_add.add_argument("--json", action="store_true")
    borrower_sub.add_parser("list", parents=[common], help="列出借阅人")

    course = top_sub.add_parser("course", parents=[common], help="课程/课堂用途登记")
    course_sub = course.add_subparsers(dest="course_command", required=True)
    c_add = course_sub.add_parser("add", parents=[common], help="登记课程")
    c_add.add_argument("file")
    c_add.add_argument("--json", action="store_true")
    course_sub.add_parser("list", parents=[common], help="列出课程")

    plan = top_sub.add_parser("plan", parents=[common], help="教案生产端：从已完成评分批次发表风险档与教案版本")
    plan_sub = plan.add_subparsers(dest="plan_command", required=True)
    p_pub = plan_sub.add_parser("publish", parents=[common], help="发表教案版本并绑定精确风险档")
    p_pub.add_argument("file")
    p_pub.add_argument("--json", action="store_true")
    plan_sub.add_parser("list", parents=[common], help="列出教案版本")
    p_show = plan_sub.add_parser("show", parents=[common], help="查看教案版本与风险档")
    p_show.add_argument("material_version_id")
    p_show.add_argument("--json", action="store_true")

    loan = top_sub.add_parser("loan", parents=[common], help="借阅端正常申请入口与借阅单生命周期")
    loan_sub = loan.add_subparsers(dest="loan_command", required=True)
    l_apply = loan_sub.add_parser("apply", parents=[common], help="正常申请入口（受理/拒退都返回结构化结果）")
    l_apply.add_argument("file")
    l_apply.add_argument("--json", action="store_true", help="输出完整 JSON 结果")

    l_list = loan_sub.add_parser("list", parents=[common], help="列出借阅单")
    l_list.add_argument("--branch")
    l_list.add_argument("--borrower")
    l_list.add_argument("--status")
    l_list.add_argument("--json", action="store_true")

    l_show = loan_sub.add_parser("show", parents=[common], help="查看借阅单")
    l_show.add_argument("loan_id")
    l_show.add_argument("--json", action="store_true")

    l_claim = loan_sub.add_parser("claim", parents=[common], help="凭令牌领取可交付教案与回执")
    l_claim.add_argument("loan_id")
    l_claim.add_argument("--token")
    l_claim.add_argument("--json", action="store_true")

    l_ext = loan_sub.add_parser("extend", parents=[common], help="延期")
    l_ext.add_argument("loan_id")
    ext_group = l_ext.add_mutually_exclusive_group()
    ext_group.add_argument("--days", type=int, help="在原到期日上顺延天数")
    ext_group.add_argument("--due", help="新到期日 YYYY-MM-DD")
    l_ext.add_argument("--reason")
    l_ext.add_argument("--as-of")
    l_ext.add_argument("--json", action="store_true")

    l_ret = loan_sub.add_parser("return", parents=[common], help="退料并出具退料回执")
    l_ret.add_argument("loan_id")
    l_ret.add_argument("--note")
    l_ret.add_argument("--condition")
    l_ret.add_argument("--json", action="store_true")

    l_def = loan_sub.add_parser("default", parents=[common], help="登记失约")
    l_def.add_argument("loan_id")
    l_def.add_argument("--reason")
    l_def.add_argument("--as-of")
    l_def.add_argument("--json", action="store_true")

    l_sweep = loan_sub.add_parser("sweep-defaults", parents=[common], help="把过到期日仍在借的单子批量登记失约")
    l_sweep.add_argument("--as-of")
    l_sweep.add_argument("--json", action="store_true")

    l_due = loan_sub.add_parser("due", parents=[common], help="到期数/到期清单概览")
    l_due.add_argument("--branch")
    l_due.add_argument("--as-of")
    l_due.add_argument("--within", type=int, default=7)
    l_due.add_argument("--json", action="store_true")

    reservation = top_sub.add_parser("reservation", parents=[common], help="预约留料 / 保下一次借料权")
    r_sub = reservation.add_subparsers(dest="reservation_command", required=True)
    r_create = r_sub.add_parser("create", parents=[common], help="建立预约")
    r_create.add_argument("file")
    r_create.add_argument("--as-of")
    r_create.add_argument("--json", action="store_true")
    r_list = r_sub.add_parser("list", parents=[common], help="列出预约")
    r_list.add_argument("--branch")
    r_list.add_argument("--status")
    r_list.add_argument("--json", action="store_true")
    r_conv = r_sub.add_parser("convert", parents=[common], help="预约经正常入口转当期正常借阅单")
    r_conv.add_argument("reservation_id")
    r_conv.add_argument("--file", help="转换时覆盖的申请字段 JSON")
    r_conv.add_argument("--as-of")
    r_conv.add_argument("--json", action="store_true")
    r_cancel = r_sub.add_parser("cancel", parents=[common], help="取消预约")
    r_cancel.add_argument("reservation_id")
    r_cancel.add_argument("--reason")
    r_cancel.add_argument("--json", action="store_true")

    scope = top_sub.add_parser("scope", parents=[common], help="查询已发表的借用范围（哪些教案/版本可跨馆借给谁）")
    scope.add_argument("--branch")
    scope.add_argument("--course")
    scope.add_argument("--as-of")
    scope.add_argument("--json", action="store_true")


LENDING_TOP_COMMANDS = {"branch", "borrower", "course", "plan", "loan", "reservation", "scope"}


def build_lending_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m scoring_room.lending",
        description="教案审批台/分馆借阅端：精确风险档、正常申请入口、预约、借阅回执与借用范围。",
    )
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--store", default="scoring_room_data", help="离线数据目录（与记分室共用）")
    sub = parser.add_subparsers(dest="command", required=True)
    add_lending_parsers(sub, common)
    return parser


# --------------------------------------------------------------------------- #
# 人类可读输出
# --------------------------------------------------------------------------- #

def _fmt_decimal(value: Any) -> str:
    if value is None:
        return "-"
    if isinstance(value, Decimal):
        return format(value, "f")
    return str(value)


def format_application(result: dict[str, Any]) -> str:
    lines = [f"申请单: {result['application_id']}    入口: {result.get('entry', 'normal_application')}"]
    lines.append(f"结果: {'受理（accepted）' if result['accepted'] else '拒退（rejected）'}    状态码: {result['status']}")
    lines.append(f"说明: {result.get('reason', '')}")
    failed = [c for c in result.get("checks", []) if not c["ok"]]
    if failed:
        lines.append("未通过核验:")
        for check in failed:
            lines.append(f"  - {check['check']}: {json.dumps(check.get('detail'), ensure_ascii=False) if check.get('detail') is not None else ''}")
    loan = result.get("loan")
    if loan:
        risk = loan.get("risk", {})
        lines.append(
            f"借阅单: {loan['loan_id']}    回执: {loan['receipt_id']}    领取令牌: {loan['claim_token']}"
        )
        lines.append(
            f"借阅人: {loan['borrower']['name']}({loan['borrower']['borrower_id']}) -> "
            f"{loan['branch']['name']}({loan['branch']['branch_id']})    课程用途: {loan.get('course_id')}"
        )
        lines.append(
            f"教案: {loan['material']['title']} {loan['material']['material_version_id']}    "
            f"风险档: {risk.get('risk_tier')}  最坏损失: {_fmt_decimal(risk.get('worst_loss'))}  "
            f"容量: {_fmt_decimal(loan.get('risk_capacity_snapshot'))}  路线: {risk.get('route_id')}"
        )
        lines.append(f"办课日: {loan.get('class_date')}    到期日: {loan.get('due_date')}")
        lines.append("教案正文与回执已随结果交付；可用 `loan claim <loan_id> --token <token>` 领取。")
    return "\n".join(lines)


def format_scope(scope: dict[str, Any]) -> str:
    lines = [f"已发表借用范围（as_of={scope.get('as_of')}）"]
    ladder = " / ".join(f"{b['tier']}:≤{_fmt_decimal(b['cap']) if b.get('cap') is not None else '∞'}" for b in scope.get("tier_ladder", []))
    lines.append(f"风险档表: {ladder}")
    lines.append("分馆:")
    for b in scope.get("branches", []):
        lines.append(
            f"  - {b['branch_id']} {b.get('name', '')}  容量={_fmt_decimal(b.get('risk_capacity'))}  "
            f"课堂位={b.get('classroom_slots')}  获准课程={', '.join(b.get('approved_courses', [])) or '（无）'}"
        )
    lines.append("已发表教案版本与跨馆可借性:")
    for v in scope.get("versions", []):
        p = v.get("profile", {})
        lines.append(
            f"  - {v['material_version_id']} 《{v.get('title')}》 课程={v.get('course_id') or '-'} "
            f"风险档={p.get('risk_tier')} 最坏损失={_fmt_decimal(p.get('worst_loss'))} "
            f"评审签={p.get('review_signed')} 路线={p.get('shared_route', {}).get('route_id')}"
        )
        lines.append(f"      容量可借分馆: {', '.join(v.get('capacity_fit_branches', [])) or '（无）'}")
        lines.append(f"      课程+容量均可跨馆借出: {', '.join(v.get('cross_lendable_branches', [])) or '（无）'}")
    if scope.get("active_loans"):
        lines.append("当前在借:")
        for loan in scope["active_loans"]:
            lines.append(
                f"  - {loan['loan_id']} {loan['material_version_id']} {loan['borrower_id']}@{loan['branch_id']} "
                f"办课 {loan.get('class_date')} 到期 {loan.get('due_date')} [{loan['status']}]"
            )
    if scope.get("reserved"):
        lines.append("预约:")
        for r in scope["reserved"]:
            lines.append(
                f"  - {r['reservation_id']} ({r['kind']}) {r['material_version_id']} "
                f"{r['borrower_id']}@{r['branch_id']} 留至 {r.get('hold_until')} [{r['status']}]"
            )
    return "\n".join(lines)


def format_due(overview: dict[str, Any]) -> str:
    lines = [f"到期概览（as_of={overview['as_of']}，{overview['within_days']} 天内）"]
    lines.append(f"合计: {json.dumps(overview['totals'], ensure_ascii=False)}")
    for row in overview["branches"]:
        lines.append(f"  - {row['branch_id']} {row.get('branch_name', '')}: {json.dumps(row['counts'], ensure_ascii=False)}")
        for item in row["overdue"]:
            lines.append(f"      逾期 {item['loan_id']} {item['material_version_id']} 到期 {item['due_date']}（{-item['days_until_due']} 天）")
        for item in row["due_today"]:
            lines.append(f"      今日到期 {item['loan_id']} {item['material_version_id']}")
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# 分发
# --------------------------------------------------------------------------- #

def dispatch_lending(args: argparse.Namespace) -> int:
    desk = LendingDesk(args.store)
    command = args.command

    if command == "branch":
        if args.branch_command == "add":
            records = [desk.add_branch(item) for item in _as_list(_load_payload(args.file))]
            if args.json:
                print_exact_json(records if len(records) != 1 else records[0])
            else:
                for record in records:
                    print(f"分馆已登记: {record['branch_id']} 容量={format(record['risk_capacity'], 'f')} 课程={','.join(record['approved_courses'])}")
            return 0
        if args.branch_command == "list":
            rows = desk.list_branches()
            print_exact_json(rows) if args.json else print("\n".join(
                f"{b['branch_id']}\t{b.get('name','')}\tcapacity={format(b['risk_capacity'], 'f')}\tcourses={','.join(b['approved_courses'])}"
                for b in rows) or "（暂无分馆）")
            return 0
        if args.branch_command == "show":
            record = desk.get_branch(args.branch_id)
            print_exact_json(record)
            return 0

    if command == "borrower":
        if args.borrower_command == "add":
            records = [desk.add_borrower(item) for item in _as_list(_load_payload(args.file))]
            if args.json:
                print_exact_json(records if len(records) != 1 else records[0])
            else:
                for record in records:
                    print(f"借阅人已登记: {record['borrower_id']} {record.get('name','')}")
            return 0
        if args.borrower_command == "list":
            rows = desk.list_borrowers()
            print_exact_json(rows) if args.json else print("\n".join(
                f"{b['borrower_id']}\t{b.get('name','')}" for b in rows) or "（暂无借阅人）")
            return 0

    if command == "course":
        if args.course_command == "add":
            records = [desk.add_course(item) for item in _as_list(_load_payload(args.file))]
            if args.json:
                print_exact_json(records if len(records) != 1 else records[0])
            else:
                for record in records:
                    print(f"课程已登记: {record['course_id']} {record.get('title','')}")
            return 0
        if args.course_command == "list":
            rows = desk.list_courses()
            print_exact_json(rows) if args.json else print("\n".join(f"{c['course_id']}\t{c.get('title','')}" for c in rows) or "（暂无课程）")
            return 0

    if command == "plan":
        if args.plan_command == "publish":
            result = desk.publish_material_version(_load_payload(args.file))
            if args.json:
                print_exact_json(result)
            else:
                m, p = result["material"], result["profile"]
                print(f"教案版本已发表: {m['material_version_id']} 《{m.get('title','')}》")
                print(f"风险档: {p['risk_tier']} 最坏损失={format(p['worst_loss'], 'f')} "
                      f"当时预算门槛={format(p['budget_at_review'], 'f') if p.get('budget_at_review') is not None else '-'} "
                      f"路线={p.get('shared_route', {}).get('route_id')} 来源批次={p.get('review_id')}")
            return 0
        if args.plan_command == "list":
            rows = desk.list_material_versions()
            if args.json:
                print_exact_json(rows)
            else:
                for m in rows:
                    print(f"{m['material_version_id']}\t{m.get('title','')}\tprofile={m['profile_id']}\tpublished={m['published']}")
            return 0
        if args.plan_command == "show":
            material = desk.get_material_version(args.material_version_id)
            profile = desk.get_profile(material["profile_id"])
            print_exact_json({"material": material, "profile": profile})
            return 0

    if command == "loan":
        if args.loan_command == "apply":
            result = desk.apply_application(_load_payload(args.file))
            if args.json:
                print_exact_json(result)
            else:
                print(format_application(result))
            return 0
        if args.loan_command == "list":
            rows = desk.list_loans(branch_id=args.branch, borrower_id=args.borrower, status=args.status)
            if args.json:
                print_exact_json(rows)
            else:
                for loan in rows:
                    print(f"{loan['loan_id']}\t{loan['material']['material_version_id']}\t"
                          f"{loan['borrower']['borrower_id']}@{loan['branch']['branch_id']}\t{loan['status']}\t"
                          f"class={loan.get('class_date')}\tdue={loan.get('due_date')}")
            return 0
        if args.loan_command == "show":
            loan = desk.get_loan(args.loan_id)
            print_exact_json(loan)
            return 0
        if args.loan_command == "claim":
            delivery = desk.claim_loan(args.loan_id, args.token)
            print_exact_json(delivery) if args.json else print(
                f"已交付 {delivery['material']['material_version_id']} 《{delivery['material'].get('title','')}》；"
                f"回执 {delivery['receipt']['receipt_id']}")
            return 0
        if args.loan_command == "extend":
            loan = desk.extend_loan(
                args.loan_id, extra_days=args.days, new_due_date=args.due,
                reason=args.reason, as_of=args.as_of,
            )
            print_exact_json(loan) if args.json else print(f"已延期: {loan['loan_id']} 新到期日={loan['due_date']}")
            return 0
        if args.loan_command == "return":
            result = desk.return_loan(args.loan_id, note=args.note, condition=args.condition)
            print_exact_json(result) if args.json else print(
                f"已退料: {result['loan']['loan_id']} 退料回执={result['return_receipt']['receipt_id']}")
            return 0
        if args.loan_command == "default":
            loan = desk.declare_default(args.loan_id, reason=args.reason, as_of=args.as_of)
            print_exact_json(loan) if args.json else print(f"已登记失约: {loan['loan_id']}")
            return 0
        if args.loan_command == "sweep-defaults":
            rows = desk.sweep_defaults(as_of=args.as_of)
            print_exact_json(rows) if args.json else print(f"批量登记失约 {len(rows)} 单: {', '.join(l['loan_id'] for l in rows) or '无'}")
            return 0
        if args.loan_command == "due":
            overview = desk.due_overview(branch_id=args.branch, as_of=args.as_of, within_days=args.within)
            print_exact_json(overview) if args.json else print(format_due(overview))
            return 0

    if command == "reservation":
        if args.reservation_command == "create":
            record = desk.create_reservation(_load_payload(args.file), as_of=args.as_of)
            if args.json:
                print_exact_json(record)
            elif record.get("accepted") is False:
                print(f"预约未成立: {record['status']} — {record.get('reason')}")
            else:
                print(f"预约已建立: {record['reservation_id']} kind={record['kind']} "
                      f"{record['material_version_id']} {record['borrower_id']}@{record['branch_id']} 留至 {record['hold_until']}")
            return 0
        if args.reservation_command == "list":
            rows = desk.list_reservations(branch_id=args.branch, status=args.status)
            print_exact_json(rows) if args.json else print("\n".join(
                f"{r['reservation_id']}\t{r.get('kind')}\t{r['material_version_id']}\t"
                f"{r['borrower_id']}@{r['branch_id']}\t{r['status']}\tuntil={r.get('hold_until')}"
                for r in rows) or "（暂无预约）")
            return 0
        if args.reservation_command == "convert":
            overrides = _load_payload(args.file) if args.file else None
            result = desk.convert_reservation(args.reservation_id, overrides, as_of=args.as_of)
            if args.json:
                print_exact_json(result)
            else:
                print(format_application(result))
            return 0
        if args.reservation_command == "cancel":
            record = desk.cancel_reservation(args.reservation_id, reason=args.reason)
            print_exact_json(record) if args.json else print(f"预约已取消: {record['reservation_id']}")
            return 0

    if command == "scope":
        scope = desk.published_scope(branch_id=args.branch, course_id=args.course, as_of=args.as_of)
        print_exact_json(scope) if args.json else print(format_scope(scope))
        return 0

    raise argparse.ArgumentError(None, f"未实现的借阅台子命令: {command}")


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_lending_parser()
    args = parser.parse_args(argv)
    try:
        return dispatch_lending(args)
    except ScoringRoomError as exc:
        print(f"错误: {exc}", file=sys.stderr)
        return 1
    except FileNotFoundError as exc:
        print(f"文件不存在: {exc.filename}", file=sys.stderr)
        return 1
    except KeyError as exc:
        print(f"缺少对象: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
