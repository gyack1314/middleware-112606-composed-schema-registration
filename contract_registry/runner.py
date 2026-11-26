"""把 JSONL 演练消息回放成一份可复核的决策报告。

信封格式与根目录 ``scenario_reader.py`` 保持一致：每行恰好包含
``at`` / ``kind`` / ``record``，``at`` 为非负整数且不得倒退，同秒按行序。
每一行输入都会得到一个 :class:`~contract_registry.outcome.Outcome`，
包括被拒绝的申请及其结构化原因（牵制路径、兼容失败依赖等）。
"""

from __future__ import annotations

import json
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional, Set

from .outcome import Outcome
from .registry import DISPATCHED_KINDS, Registry

SUPPORTED_KINDS: Set[str] = set(DISPATCHED_KINDS)


def iter_envelopes(path: Path | str, supported: Set[str] = SUPPORTED_KINDS) -> Iterator[Dict[str, Any]]:
    """读取并校验 JSONL 信封；错误信息带文件名与行号。"""
    path = Path(path)
    previous = -1
    with path.open("r", encoding="utf-8") as source:
        for line_number, raw in enumerate(source, 1):
            try:
                row = json.loads(raw)
                if not isinstance(row, dict) or set(row) != {"at", "kind", "record"}:
                    raise ValueError("消息需要 at、kind 和 record 字段")
                timestamp = row["at"]
                if (
                    type(timestamp) is not int
                    or timestamp < 0
                    or timestamp < previous
                ):
                    raise ValueError("到达秒点必须为非负整数，且不能倒退")
                if not isinstance(row["kind"], str) or row["kind"] not in supported:
                    raise ValueError(f"未登记的消息名称：{row.get('kind')!r}")
                if not isinstance(row["record"], dict):
                    raise ValueError("record 应为对象")
            except ValueError as error:
                raise ValueError(f"{path.name} 第 {line_number} 行：{error}") from error
            previous = timestamp
            yield row


def run_messages(registry: Registry, messages: Iterable[Dict[str, Any]]) -> Dict[str, Any]:
    results: List[Dict[str, Any]] = []
    code_counts: Counter[str] = Counter()
    ok_count = 0

    for index, envelope in enumerate(messages, 1):
        try:
            outcome = registry.dispatch(
                envelope["kind"], envelope["record"], envelope["at"]
            )
        except Exception as error:  # 单行意外不应中断整个演练回放
            outcome = Outcome.failure(
                "internal_error",
                f"处理第 {index} 行时注册中心出现未预期错误："
                f"{type(error).__name__}: {error}",
                {"exception_type": type(error).__name__},
            )
        row: Dict[str, Any] = {
            "line": index,
            "at": envelope.get("at"),
            "kind": envelope.get("kind"),
            **outcome.to_dict(),
        }
        results.append(row)
        code_counts[outcome.code] += 1
        if outcome.ok:
            ok_count += 1

    return {
        "total": len(results),
        "accepted": ok_count,
        "rejected": len(results) - ok_count,
        "codes": dict(sorted(code_counts.items())),
        "results": results,
    }


def run_scenario_file(
    path: Path | str,
    store_dir: Optional[Path | str] = None,
    fresh: bool = False,
) -> Dict[str, Any]:
    """回放单个 JSONL 场景。

    ``store_dir`` 为 None 时使用全新的临时目录（路径会写进报告）；
    显式给出目录时可在多次调用/进程间持续维护同一份注册状态。
    """
    path = Path(path)
    if store_dir is None:
        directory = Path(tempfile.mkdtemp(prefix="contract-registry-"))
    else:
        directory = Path(store_dir)
        directory.mkdir(parents=True, exist_ok=True)

    registry = Registry.open(directory)
    if fresh:
        registry.store.reset()

    summary = run_messages(registry, iter_envelopes(path))
    summary["scenario"] = str(path)
    summary["store"] = str(directory)
    summary["state_file"] = str(registry.store.path)
    return summary
