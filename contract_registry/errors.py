"""注册中心的可预期错误。

领域规则被违反时抛出 :class:`RegistryError`，由 ``Registry`` 的公共入口
统一转换成 :class:`~contract_registry.outcome.Outcome`，这样批量回放
JSONL 场景时单行失败不会中断整个演练。
"""

from __future__ import annotations

from typing import Any, Dict, Optional


class RegistryError(Exception):
    """带稳定机器可读代号与结构化细节的注册中心错误。"""

    def __init__(
        self,
        code: str,
        message: str,
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details: Dict[str, Any] = details or {}

    def __str__(self) -> str:  # pragma: no cover - 调试用
        return f"[{self.code}] {self.message}"
