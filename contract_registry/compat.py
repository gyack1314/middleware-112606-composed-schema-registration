"""新写入组合 → 受保护旧读者的前向兼容核对。

方向：**新端写出的合法 JSON 必须能被已上线的旧契约读者理解**。

逐字段编号对齐（编号是线上身份，改名不影响）：

* 旧端 required 的编号，在新定义里不能消失，也不能从 required 降级为
  optional——否则新数据可能遗漏旧端必填字段；
* 同一编号的类型必须仍是旧端可解释的类型；外部类型的 owner/name 改变
  视为旧端无法解释；
* 对齐到 enum 时，新枚举的合法符号集合必须是旧枚举集合的子集，否则
  新端可能写出旧端不认识的超范围枚举；
* 记录按编号递归，兼容失败会带上从根到具体依赖的路径。

新定义新增的编号旧读者会直接忽略，因此不构成失败。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from .model import field_map, parse_field_type
from .resolver import active_definition


class CompatChecker:
    def __init__(
        self,
        new_pins: Dict[str, int],
        old_pins: Dict[str, int],
        entries: Dict[str, Any],
    ) -> None:
        self.new_pins = new_pins
        self.old_pins = old_pins
        self.entries = entries
        self.failures: List[Dict[str, Any]] = []

    # -- 工具 --------------------------------------------------------------

    def _def(self, side: str, fam: str, rev: int) -> Optional[Dict[str, Any]]:
        definition = active_definition(self.entries, fam, rev)
        if definition is None:
            self.failures.append(
                {
                    "code": "definition_unavailable",
                    "dependency": fam,
                    "rev": rev,
                    "side": side,
                    "message": f"核对兼容所需的 {fam}#{rev} 在注册中心已不可用",
                }
            )
        return definition

    def _fail(
        self,
        code: str,
        dependency: str,
        path: List[str],
        message: str,
        **extra: Any,
    ) -> None:
        failure = {
            "code": code,
            "dependency": dependency,
            "path": path,
            "message": message,
        }
        failure.update(extra)
        self.failures.append(failure)

    # -- 类型对齐 ----------------------------------------------------------

    def compare_root(
        self,
        new_root_fam: str,
        new_root_rev: int,
        old_root_fam: str,
        old_root_rev: int,
    ) -> List[Dict[str, Any]]:
        if new_root_fam != old_root_fam:
            self._fail(
                "root_type_changed",
                old_root_fam,
                [f"{new_root_fam}#{new_root_rev}", f"{old_root_fam}#{old_root_rev}"],
                (
                    f"主题根类型从受保护契约的 {old_root_fam}#{old_root_rev} "
                    f"换成了 {new_root_fam}#{new_root_rev}，旧读者无法解释新事件"
                ),
                old_root=old_root_fam,
                new_root=new_root_fam,
            )
            return self.failures
        self.compare_node(
            new_root_fam,
            new_root_rev,
            old_root_fam,
            old_root_rev,
            [f"{new_root_fam}#{new_root_rev}"],
        )
        return self.failures

    def compare_types(
        self,
        new_type: str,
        old_type: str,
        path: List[str],
        field_id: int,
        container_fam: str = "$",
    ) -> None:
        new_kind, new_key = parse_field_type(new_type)
        old_kind, old_key = parse_field_type(old_type)
        field_path = path + [f"field#{field_id}"]

        if new_kind == "primitive" or old_kind == "primitive":
            if new_type != old_type:
                self._fail(
                    "field_type_changed",
                    container_fam,
                    field_path,
                    (
                        f"{container_fam} 字段编号 {field_id} 的类型从 "
                        f"{old_type} 变为 {new_type}，旧端无法按原意解释"
                    ),
                    field_id=field_id,
                    old_type=old_type,
                    new_type=new_type,
                )
            return

        # 两边都是外部类型。
        if new_key != old_key:
            self._fail(
                "uninterpretable_type",
                old_key,
                field_path + [f"new:{new_key}", f"old:{old_key}"],
                (
                    f"字段编号 {field_id} 的外部类型从 {old_key} 换成 {new_key}，"
                    "旧端没有可解释它的定义"
                ),
                field_id=field_id,
                old_type=old_key,
                new_type=new_key,
            )
            return

        fam = old_key
        new_rev = self.new_pins.get(fam)
        old_rev = self.old_pins.get(fam)
        if new_rev is None or old_rev is None:
            self._fail(
                "dependency_not_pinned",
                fam,
                field_path,
                f"依赖 {fam} 在两侧解析组合中缺少固定修订",
                field_id=field_id,
            )
            return
        self.compare_node(
            fam,
            new_rev,
            fam,
            old_rev,
            field_path + [f"{fam}#{new_rev}(新)↔{fam}#{old_rev}(旧)"],
        )

    def compare_node(
        self,
        new_fam: str,
        new_rev: int,
        old_fam: str,
        old_rev: int,
        path: List[str],
    ) -> None:
        new_def = self._def("new", new_fam, new_rev)
        old_def = self._def("old", old_fam, old_rev)
        if new_def is None or old_def is None:
            return

        if new_def["kind"] != old_def["kind"]:
            self._fail(
                "kind_mismatch",
                old_fam,
                path,
                (
                    f"{old_fam} 的种类从 {old_def['kind']} 变为 "
                    f"{new_def['kind']}，旧端无法解释"
                ),
                old_kind=old_def["kind"],
                new_kind=new_def["kind"],
            )
            return

        if old_def["kind"] == "enum":
            old_symbols = set(old_def["symbols"])
            new_symbols = set(new_def["symbols"])
            extra = sorted(new_symbols - old_symbols)
            if extra:
                self._fail(
                    "enum_out_of_range",
                    old_fam,
                    path,
                    (
                        f"依赖 {old_fam} 推出了受保护旧枚举不认识的符号 {extra}；"
                        "新组合下写出的这类值不能被旧读者理解"
                    ),
                    old_rev=old_rev,
                    new_rev=new_rev,
                    unknown_symbols=extra,
                    old_symbols=sorted(old_symbols),
                    new_symbols=sorted(new_symbols),
                )
            return

        # record：按编号对齐。
        old_fields = field_map(old_def)
        new_fields = field_map(new_def)
        for field_id, old_field in sorted(old_fields.items()):
            new_field = new_fields.get(field_id)
            if new_field is None:
                if old_field["required"]:
                    self._fail(
                        "required_field_missing",
                        old_fam,
                        path,
                        (
                            f"{old_fam} 的旧契约必填字段编号 {field_id} "
                            f"在新修订 rev{new_rev} 中已不存在，新数据会遗漏它"
                        ),
                        field_id=field_id,
                        old_rev=old_rev,
                        new_rev=new_rev,
                    )
                continue

            if old_field["required"] and not new_field["required"]:
                self._fail(
                    "required_field_may_be_omitted",
                    old_fam,
                    path,
                    (
                        f"{old_fam} 的字段编号 {field_id} 在旧契约中必填，"
                        "新契约把它降级为可选；新写合法数据可能遗漏该字段，"
                        "旧读者无法接受"
                    ),
                    field_id=field_id,
                    old_rev=old_rev,
                    new_rev=new_rev,
                )

            self.compare_types(
                new_field["type"], old_field["type"], path, field_id, old_fam
            )


def check_against_grant(
    new_pins: Dict[str, int],
    new_root_fam: str,
    new_root_rev: int,
    old_grant: Dict[str, Any],
    entries: Dict[str, Any],
) -> Dict[str, Any]:
    """把一个候选 pins 组合与一份受保护 grant 的固定组合做前向兼容核对。"""
    old_pins = old_grant["pins"]
    old_root = old_grant["root"]
    old_root_fam = f"{old_root[0]}/{old_root[1]}"
    old_root_rev = old_root[2]

    checker = CompatChecker(new_pins, old_pins, entries)
    failures = checker.compare_root(
        new_root_fam, new_root_rev, old_root_fam, old_root_rev
    )
    return {
        "grant": old_grant["id"],
        "subject": old_grant.get("subject"),
        "ok": not failures,
        "failures": failures,
    }
