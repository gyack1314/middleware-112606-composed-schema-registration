"""所有维护者入口的统一返回类型。

``ok`` 表示该次操作是否被注册中心接受；``code`` 是稳定的机器可读代号
（``"ok"`` 或具体失败代号）；``message`` 是给维护者看的中文说明；
``data`` 携带可序列化为 JSON 的结构化细节（固定版本组合、牵制路径、
兼容失败依赖等）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict


@dataclass
class Outcome:
    ok: bool
    code: str = "ok"
    message: str = ""
    data: Dict[str, Any] = field(default_factory=dict)

    @classmethod
    def success(cls, code: str = "ok", message: str = "", **data: Any) -> "Outcome":
        return cls(True, code, message, data)

    @classmethod
    def failure(
        cls, code: str, message: str, details: Dict[str, Any] | None = None
    ) -> "Outcome":
        return cls(False, code, message, dict(details or {}))

    def to_dict(self) -> Dict[str, Any]:
        result: Dict[str, Any] = {"ok": self.ok, "code": self.code}
        if self.message:
            result["message"] = self.message
        # 结构化细节展开到顶层，方便演练报告与 grep。
        for key, value in self.data.items():
            result[key] = value
        return result
