"""基于单个 JSON 状态文件的本地持久化。

所有变更都通过临时文件 + ``os.replace`` 原子落盘；``restart`` 消息对应
关闭后重新 :meth:`Store.reload`，以此证明 grant 固定组合、承诺、历史事件
与清理水位在服务重启后仍然存在。
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any, Dict


def fresh_state() -> Dict[str, Any]:
    return {
        "version": 1,
        # triple("owner/name#rev") -> 定义条目（含 status / 世系结论）
        "definitions": {},
        # grant 名 -> 凭据（含 pins 与签发时核对报告）
        "grants": {},
        # subject -> {"protected": [grant...], "forgotten_through": int}
        "subjects": {},
        # subject -> [event...]，每个 event 含 pos/grant/body/at
        "events": {},
    }


class Store:
    def __init__(self, directory: str | os.PathLike[str]) -> None:
        self.directory = Path(directory)
        self.path = self.directory / "registry-state.json"
        self.state: Dict[str, Any] = fresh_state()

    # -- 生命周期 ----------------------------------------------------------

    @classmethod
    def open(cls, directory: str | os.PathLike[str]) -> "Store":
        store = cls(directory)
        store.directory.mkdir(parents=True, exist_ok=True)
        store.reload()
        return store

    def reload(self) -> Dict[str, Any]:
        if self.path.exists():
            with self.path.open("r", encoding="utf-8") as source:
                loaded = json.load(source)
            if not isinstance(loaded, dict) or loaded.get("version") != 1:
                raise ValueError(f"状态文件 {self.path} 格式不受支持")
            state = fresh_state()
            state.update(loaded)
            self.state = state
        else:
            self.state = fresh_state()
            self.save()
        return self.state

    def save(self) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=".registry-state.", suffix=".tmp", dir=str(self.directory)
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as target:
                json.dump(self.state, target, ensure_ascii=False, indent=2, sort_keys=True)
                target.flush()
                os.fsync(target.fileno())
            os.replace(tmp_name, self.path)
        except BaseException:
            try:
                os.unlink(tmp_name)
            except FileNotFoundError:
                pass
            raise

    def reset(self) -> None:
        self.state = fresh_state()
        self.save()

    # -- subject 辅助 ------------------------------------------------------

    def subject(self, name: str) -> Dict[str, Any]:
        subjects = self.state["subjects"]
        if name not in subjects:
            # -1 表示尚未 forget 过任何位置，因此 pos=0 也会被保留。
            subjects[name] = {"protected": [], "forgotten_through": -1}
        return subjects[name]
