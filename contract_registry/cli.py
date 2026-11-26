"""命令行入口：场景回放 + 九类维护者操作。

示例
----
回放演练资料（每个文件独立临时存储，加 --store 可持久化/重启续用）::

    python -m contract_registry scenario examples/shared-definition-upgrade-vs-compatibility.jsonl -v

把单条 definition 登记进本地持续存储::

    python -m contract_registry definition \\
        --record '{"owner":"base","name":"Mode","rev":1,"kind":"enum", ...}'

试算（不签发）::

    python -m contract_registry plan --record '{"subject":"pose","root":["sim","Pose",2]}'
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from .outcome import Outcome
from .registry import Registry
from .runner import run_scenario_file

DEFAULT_STORE = os.environ.get("CONTRACT_REGISTRY_STORE", ".contract-registry")

RECORD_COMMANDS = (
    "definition",
    "protect",
    "plan",
    "propose",
    "publish",
    "cancel",
    "forget",
    "remove",
    "inspect",
)


# ---------------------------------------------------------------------------
# 输出渲染
# ---------------------------------------------------------------------------

def _attention(outcome: Outcome) -> bool:
    """查询类操作虽然被成功处理，但 complete/verified=False 仍应警示。"""
    if not outcome.ok:
        return True
    if outcome.data.get("complete") is False:
        return True
    if outcome.data.get("verified") is False:
        return True
    return False


def print_outcome(outcome: Outcome, as_json: bool, verbose: bool) -> None:
    if as_json:
        print(json.dumps(outcome.to_dict(), ensure_ascii=False, indent=2))
        return
    mark = "❌" if _attention(outcome) else "✅"
    print(f"{mark} [{outcome.code}] {outcome.message}")
    if verbose and outcome.data:
        print(json.dumps(outcome.data, ensure_ascii=False, indent=2))


def _print_scenario_report(report: Dict[str, Any], as_json: bool, verbose: bool) -> None:
    if as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return

    print(f"\n=== 场景 {Path(report['scenario']).name} ===")
    for row in report["results"]:
        message = row.get("message", "")
        attention = (not row["ok"]) or row.get("complete") is False or row.get("verified") is False
        mark = "❌" if attention else "✅"
        print(
            f"行{row['line']:>2} at={row['at']:<3} {row['kind']:<11} "
            f"{mark} [{row['code']}] {message}"
        )
        if verbose:
            extra = {
                k: v
                for k, v in row.items()
                if k not in {"line", "at", "kind", "ok", "code", "message"}
            }
            if extra:
                print(json.dumps(extra, ensure_ascii=False, indent=2))
    print(
        f"-- 合计 {report['total']} 条，接受 {report['accepted']}，"
        f"拒绝/告警 {report['rejected']}；代号统计 {report['codes']}"
    )
    print(f"-- 持久化目录：{report['store']}")


# ---------------------------------------------------------------------------
# 参数解析
# ---------------------------------------------------------------------------

def _add_record_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--record", help="record 对象的 JSON 字符串")
    parser.add_argument("--record-file", help="包含 record JSON 的文件")
    parser.add_argument("--at", type=int, default=None, help="中间件收到时刻（整数秒）")
    parser.add_argument("--store", default=DEFAULT_STORE, help="注册状态目录")
    parser.add_argument("--json", action="store_true", help="只输出 JSON 结果")
    parser.add_argument("-v", "--verbose", action="store_true", help="打印完整结构化细节")


def _read_record(args: argparse.Namespace) -> Dict[str, Any]:
    if args.record_file:
        raw = Path(args.record_file).read_text(encoding="utf-8")
    elif args.record:
        raw = args.record
    else:
        raise SystemExit("必须提供 --record 或 --record-file")
    try:
        record = json.loads(raw)
    except json.JSONDecodeError as error:
        raise SystemExit(f"record 不是合法 JSON：{error}") from error
    if not isinstance(record, dict):
        raise SystemExit("record 必须是 JSON 对象")
    return record


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="contract_registry",
        description="本地事件契约组合注册中心：解析、承诺核对、签发固定与历史校验",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    scenario = sub.add_parser("scenario", help="回放一个或多个 JSONL 场景文件")
    scenario.add_argument("files", nargs="+", type=Path)
    scenario.add_argument("--store", default=None, help="状态目录（多文件时作为根目录）")
    scenario.add_argument("--fresh", action="store_true", help="使用前清空状态")
    scenario.add_argument("--report", type=Path, default=None, help="把 JSON 报告写入文件")
    scenario.add_argument("--json", action="store_true")
    scenario.add_argument("-v", "--verbose", action="store_true")

    for name in RECORD_COMMANDS:
        command = sub.add_parser(name, help=f"{name} 操作")
        _add_record_args(command)

    grant = sub.add_parser("grant", help="取回凭据固定的解析结果")
    grant.add_argument("grant_id")
    grant.add_argument("--at", type=int, default=None)
    grant.add_argument("--store", default=DEFAULT_STORE)
    grant.add_argument("--json", action="store_true")
    grant.add_argument("-v", "--verbose", action="store_true")

    verify = sub.add_parser("verify", help="校验一条历史事件")
    verify.add_argument("subject")
    verify.add_argument("pos", type=int)
    verify.add_argument("--at", type=int, default=None)
    verify.add_argument("--store", default=DEFAULT_STORE)
    verify.add_argument("--json", action="store_true")
    verify.add_argument("-v", "--verbose", action="store_true")

    list_cmd = sub.add_parser("list", help="总览定义、凭据固定组合与主题承诺")
    list_cmd.add_argument("--at", type=int, default=None)
    list_cmd.add_argument("--store", default=DEFAULT_STORE)
    list_cmd.add_argument("--json", action="store_true")
    list_cmd.add_argument("-v", "--verbose", action="store_true")

    return parser


# ---------------------------------------------------------------------------
# 执行
# ---------------------------------------------------------------------------

def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "scenario":
        reports = []
        multiple = len(args.files) > 1
        for path in args.files:
            if args.store is None:
                store_dir = None  # 每个场景独立临时目录
            elif multiple:
                store_dir = Path(args.store) / path.stem
            else:
                store_dir = args.store
            report = run_scenario_file(path, store_dir=store_dir, fresh=args.fresh)
            reports.append(report)

        if args.report:
            args.report.write_text(
                json.dumps(reports if multiple else reports[0], ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

        if args.json:
            print(json.dumps(reports if multiple else reports[0], ensure_ascii=False, indent=2))
        else:
            for report in reports:
                _print_scenario_report(report, as_json=False, verbose=args.verbose)
        return 0

    registry = Registry.open(args.store)

    if args.command == "grant":
        outcome = registry.inspect_grant(args.grant_id, at=args.at)
        print_outcome(outcome, args.json, args.verbose)
        if not outcome.ok:
            return 2
        return 0 if outcome.data.get("complete", True) else 4

    if args.command == "verify":
        outcome = registry.inspect_position(args.subject, args.pos, at=args.at)
        print_outcome(outcome, args.json, args.verbose)
        if not outcome.ok:
            return 2
        return 0 if outcome.data.get("verified", False) else 3

    if args.command == "list":
        outcome = registry.overview(at=args.at)
        if args.json:
            print(json.dumps(outcome.to_dict(), ensure_ascii=False, indent=2))
        else:
            print(f"📋 {outcome.message}")
            for grant in outcome.data["grants"]:
                flag = "可兑现" if grant["redeemable_now"] else (
                    "不完整" if not grant["complete"] else "已停用/过期"
                )
                print(
                    f"  grant {grant['grant']:<10} subject={grant['subject']:<8} "
                    f"root={grant['root'][0]}/{grant['root'][1]}#{grant['root'][2]} "
                    f"status={grant['status']} complete={grant['complete']} ({flag})"
                )
            if args.verbose:
                print(json.dumps(outcome.data, ensure_ascii=False, indent=2))
        return 0

    record = _read_record(args)
    handler = getattr(registry, args.command)
    try:
        outcome: Outcome = handler(record, at=args.at)
    except Exception as error:  # 记录格式/参数错误也要给出机器可读结果
        from .errors import RegistryError

        if isinstance(error, RegistryError):
            outcome = Outcome.failure(error.code, error.message, error.details)
        else:
            outcome = Outcome.failure(
                "internal_error",
                f"{type(error).__name__}: {error}",
                {"exception_type": type(error).__name__},
            )
    print_outcome(outcome, args.json, args.verbose)
    return 0 if outcome.ok else 2


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
