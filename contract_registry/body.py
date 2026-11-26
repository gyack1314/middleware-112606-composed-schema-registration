"""按 grant 固定的已解析定义核对历史事件 body。

记录在 JSON 中是对象，键为字段编号的十进制字符串（``{"1": ...}``）。
校验是严格的：必填编号必须出现、未知编号无法由该凭据解释、标量类型与
枚举符号必须合法、嵌套记录递归核对。
"""

from __future__ import annotations

from typing import Any, Dict, List

from .model import PRIMITIVE_TYPES, field_map, parse_field_type
from .resolver import active_definition


def _type_name(value: Any) -> str:
    if value is None:
        return "null"
    if type(value) is bool:
        return "bool"
    if type(value) is int:
        return "int"
    if type(value) is str:
        return "str"
    if type(value) is list:
        return "list"
    if type(value) is dict:
        return "object"
    return type(value).__name__


def _parse_field_key(raw_key: Any) -> tuple[int | None, str | None]:
    """JSON 约定用十进制字符串键；直接调 API 时也容忍正整数键。"""
    if type(raw_key) is int and raw_key >= 1:
        return raw_key, str(raw_key)
    if isinstance(raw_key, str) and raw_key.isdigit() and int(raw_key) >= 1:
        field_id = int(raw_key)
        return field_id, raw_key
    return None, None


def validate_body(
    body: Any,
    root_fam: str,
    pins: Dict[str, int],
    entries: Dict[str, Any],
) -> List[Dict[str, Any]]:
    errors: List[Dict[str, Any]] = []

    def add(path: str, code: str, message: str) -> None:
        errors.append({"path": path, "code": code, "message": message})

    def validate_value(
        value: Any, type_text: str, path: str
    ) -> None:
        kind, key = parse_field_type(type_text)

        if kind == "primitive":
            if key == "int":
                if type(value) is not int:
                    add(path, "type_mismatch", f"应为 int，得到 {_type_name(value)}")
            elif key == "str":
                if type(value) is not str:
                    add(path, "type_mismatch", f"应为 str，得到 {_type_name(value)}")
            elif key == "bool":
                if type(value) is not bool:
                    add(path, "type_mismatch", f"应为 bool，得到 {_type_name(value)}")
            return

        fam = key
        rev = pins.get(fam)
        if rev is None:
            add(path, "dependency_not_pinned", f"外部类型 {fam} 不在凭据解析组合中")
            return
        definition = active_definition(entries, fam, rev)
        if definition is None:
            add(path, "definition_unavailable", f"{fam}#{rev} 当前不可取")
            return

        if definition["kind"] == "enum":
            if type(value) is not str:
                add(path, "type_mismatch", f"枚举 {fam} 应以符号字符串表示")
                return
            if value not in definition["symbols"]:
                add(
                    path,
                    "enum_value_out_of_range",
                    f"{value!r} 不是 {fam}#{rev} 的合法符号 {definition['symbols']}",
                )
            return

        # 嵌套 record
        if not isinstance(value, dict):
            add(path, "type_mismatch", f"{fam} 记录应为 JSON 对象")
            return

        fields = field_map(definition)
        seen_ids = set()
        for raw_key, raw_value in value.items():
            field_id, key_text = _parse_field_key(raw_key)
            if field_id is None:
                add(
                    f"{path}.{raw_key!r}",
                    "bad_field_key",
                    "记录键必须是字段编号的十进制字符串",
                )
                continue
            seen_ids.add(field_id)
            field = fields.get(field_id)
            if field is None:
                add(
                    f"{path}.{key_text}",
                    "unknown_field",
                    f"字段编号 {field_id} 不在 {fam}#{rev} 的定义中，无法解释",
                )
                continue
            validate_value(raw_value, field["type"], f"{path}.{key_text}")

        for field_id, field in fields.items():
            if field["required"] and field_id not in seen_ids:
                add(
                    path,
                    "missing_required_field",
                    f"缺少必填字段编号 {field_id}（{fam}#{rev}）",
                )

    root_rev = pins.get(root_fam)
    if root_rev is None:
        add("$", "root_not_pinned", f"根类型 {root_fam} 不在凭据组合中")
        return errors
    root_def = active_definition(entries, root_fam, root_rev)
    if root_def is None:
        add("$", "definition_unavailable", f"根定义 {root_fam}#{root_rev} 当前不可取")
        return errors

    if root_def["kind"] == "enum":
        validate_value(body, root_fam, "$")
    else:
        # 根是 record：直接走对象校验，但类型名用 root_fam。
        if not isinstance(body, dict):
            add("$", "type_mismatch", "事件 body 应为以字段编号为键的 JSON 对象")
            return errors
        fields = field_map(root_def)
        seen_ids = set()
        for raw_key, raw_value in body.items():
            field_id, key_text = _parse_field_key(raw_key)
            if field_id is None:
                add(
                    f"$.{raw_key!r}",
                    "bad_field_key",
                    "记录键必须是字段编号的十进制字符串",
                )
                continue
            seen_ids.add(field_id)
            field = fields.get(field_id)
            if field is None:
                add(
                    f"$.{key_text}",
                    "unknown_field",
                    f"字段编号 {field_id} 不在根定义 {root_fam}#{root_rev} 中",
                )
                continue
            validate_value(raw_value, field["type"], f"$.{key_text}")
        for field_id, field in fields.items():
            if field["required"] and field_id not in seen_ids:
                add(
                    "$",
                    "missing_required_field",
                    f"事件缺少根定义必填字段编号 {field_id}",
                )

    return errors
