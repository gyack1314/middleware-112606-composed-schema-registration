"""本地事件契约组合注册中心。

公共入口：

* :class:`Registry` —— 定义登记 / 承诺 / 试算签发 / 发布 / 取消 / 清理 / 核验；
* :func:`run_scenario_file` —— 按 JSONL 演练消息逐行回放并产出报告；
* :class:`Outcome` / :class:`RegistryError` —— 统一结果与错误类型。
"""

from .errors import RegistryError
from .outcome import Outcome
from .registry import Registry
from .runner import run_scenario_file, run_messages

__all__ = [
    "Registry",
    "RegistryError",
    "Outcome",
    "run_scenario_file",
    "run_messages",
]

__version__ = "1.0.0"
