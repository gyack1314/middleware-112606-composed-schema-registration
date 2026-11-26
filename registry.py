#!/usr/bin/env python3
"""注册中心的根目录便捷入口。

等价用法::

    python3 registry.py scenario examples/shared-definition-upgrade-vs-compatibility.jsonl
    python3 -m contract_registry scenario examples/shared-definition-upgrade-vs-compatibility.jsonl

不带子命令、直接给一个 ``.jsonl`` 文件路径时，等同于 ``scenario <文件>``。
也支持从标准输入读 JSONL：

    cat examples/x.jsonl | python3 registry.py

在 Python 中可以直接::

    from registry import Registry, ContractRegistry
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List

from contract_registry import Outcome, Registry, RegistryError, run_scenario_file
from contract_registry.cli import main as cli_main
from contract_registry.runner import run_messages

# 常见命名别名，方便不同调用习惯。
ContractRegistry = Registry
RegistryCenter = Registry

__all__ = [
    "Registry",
    "ContractRegistry",
    "RegistryCenter",
    "RegistryError",
    "Outcome",
    "run_scenario_file",
    "main",
]

_SUBCOMMANDS = {
    "scenario",
    "definition",
    "protect",
    "plan",
    "propose",
    "publish",
    "cancel",
    "forget",
    "remove",
    "inspect",
    "grant",
    "verify",
    "list",
}


def _run_stdin_jsonl() -> int:
    """从 stdin 读取 JSONL 信封，输出 JSON 报告（使用临时持久化目录）。"""
    lines = sys.stdin.read().splitlines()
    envelopes: List[Dict[str, Any]] = []
    for line_number, raw in enumerate(lines, 1):
        raw = raw.strip()
        if not raw:
            continue
        row = json.loads(raw)
        if not isinstance(row, dict):
            raise SystemExit(f"第 {line_number} 行不是 JSON 对象")
        envelopes.append(row)

    registry = Registry.open(tempfile.mkdtemp(prefix="contract-registry-stdin-"))
    report = run_messages(registry, envelopes)
    report["store"] = str(registry.store.directory)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)

    if not args:
        # 管道输入（CI / 评测脚本常用）：直接处理 stdin JSONL。
        if not sys.stdin.isatty():
            return _run_stdin_jsonl()
        return cli_main(["--help"])

    # 便捷简写：python3 registry.py path/to/scenario.jsonl [...]
    if args[0] not in _SUBCOMMANDS and not args[0].startswith("-"):
        first = Path(args[0])
        if first.suffix == ".jsonl" or first.exists():
            args = ["scenario", *args]
    return cli_main(args)


if __name__ == "__main__":
    raise SystemExit(main())
