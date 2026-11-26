#!/usr/bin/env python3
"""常规入口别名：``python3 main.py examples/xxx.jsonl``。

实际实现见 :mod:`contract_registry.cli` 与根模块 :mod:`registry`。
"""

from registry import main

if __name__ == "__main__":
    raise SystemExit(main())
