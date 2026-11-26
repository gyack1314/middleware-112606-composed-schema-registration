"""契约坐标、字段类型语法与定义记录的校验/规范化。

身份模型
--------
* 类型族（family）= ``owner/name``，同名但 owner 不同的类型互不覆盖；
* 定义坐标（triple）= ``owner/name#rev``；
* 字段类型为内建 ``int`` / ``str`` / ``bool``，或外部类型 ``owner/name``；
* JSON 报文中记录字段编号以字符串形式作为对象键（``{"1": ...}``）。
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, List, Tuple

from .errors import RegistryError

PRIMITIVE_TYPES = ("int", "str", "bool")
DEFINITION_KINDS = ("record", "enum")

FAMILY_SEP = "/"
REV_SEP = "#"


# ---------------------------------------------------------------------------
# 坐标辅助
# ---------------------------------------------------------------------------

def family_key(owner: str, name: str) -> str:
    return f"{owner}{FAMILY_SEP}{name}"


def triple_key(owner: str, name: str, rev: int) -> str:
    return f"{owner}{FAMILY_SEP}{name}{REV_SEP}{rev}"


def split_family(fam: str) -> Tuple[str, str]:
    owner, name = fam.split(FAMILY_SEP, 1)
    return owner, name


def split_triple(triple: str) -> Tuple[str, str, int]:
    fam, rev_text = triple.split(REV_SEP, 1)
    owner, name = split_family(fam)
    return owner, name, int(rev_text)


def coord_triple(coord: Any) -> Tuple[str, str, int]:
    """把 JSONL 里的 root 三元组 ``[owner, name, rev]`` 规范化。"""
    if isinstance(coord, str):
        if REV_SEP in coord:
            return split_triple(coord)
        parts = coord.split(FAMILY_SEP)
        if len(parts) == 3:  # 形如 owner/name/1
            return parts[0], parts[1], require_rev(parts[2], "root.rev")
        raise RegistryError("invalid_coordinate", f"无法识别的三元组 {coord!r}")
    if not isinstance(coord, (list, tuple)) or len(coord) != 3:
        raise RegistryError(
            "invalid_coordinate", "root 必须是 [owner, name, rev] 三元组"
        )
    owner = require_identifier(coord[0], "owner")
    name = require_identifier(coord[1], "name")
    rev = require_rev(coord[2], "root.rev")
    return owner, name, rev


# ---------------------------------------------------------------------------
# 基础标量校验
# ---------------------------------------------------------------------------

def require_identifier(value: Any, what: str) -> str:
    if not isinstance(value, str) or not value:
        raise RegistryError("invalid_identifier", f"{what} 必须是非空字符串")
    if (
        FAMILY_SEP in value
        or REV_SEP in value
        or any(ch.isspace() for ch in value)
        or any(ord(ch) < 32 for ch in value)
    ):
        raise RegistryError(
            "invalid_identifier",
            f"{what}={value!r} 不能包含 '/'、'#'、空白或控制字符",
        )
    return value


def require_rev(value: Any, what: str = "rev") -> int:
    # bool 是 int 的子类，但 True/False 不是合法修订号。
    if type(value) is not int or value < 1:
        raise RegistryError("invalid_revision", f"{what} 必须是正整数，得到 {value!r}")
    return value


def require_positive_int(value: Any, what: str) -> int:
    if type(value) is not int or value < 1:
        raise RegistryError("invalid_integer", f"{what} 必须是正整数，得到 {value!r}")
    return value


def require_nonneg_int(value: Any, what: str) -> int:
    if type(value) is not int or value < 0:
        raise RegistryError("invalid_integer", f"{what} 必须是非负整数，得到 {value!r}")
    return value


def parse_field_type(type_text: Any) -> Tuple[str, str]:
    """返回 ``("primitive", "int")`` 或 ``("external", "owner/name")``。"""
    if not isinstance(type_text, str) or not type_text:
        raise RegistryError("invalid_field_type", f"字段类型必须是非空字符串: {type_text!r}")
    if type_text in PRIMITIVE_TYPES:
        return "primitive", type_text
    if type_text.count(FAMILY_SEP) != 1:
        raise RegistryError(
            "invalid_field_type",
            f"字段类型 {type_text!r} 必须是 int/str/bool 或 owner/name 形式",
        )
    owner, name = type_text.split(FAMILY_SEP)
    require_identifier(owner, "type.owner")
    require_identifier(name, "type.name")
    return "external", family_key(owner, name)


# ---------------------------------------------------------------------------
# definition 记录规范化
# ---------------------------------------------------------------------------

def normalize_ref(raw: Any) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        raise RegistryError("invalid_reference", f"refs 条目应为对象: {raw!r}")
    owner = require_identifier(raw.get("owner"), "refs.owner")
    name = require_identifier(raw.get("name"), "refs.name")
    lo = require_rev(raw.get("lo"), "refs.lo")
    hi = require_rev(raw.get("hi"), "refs.hi")
    if lo > hi:
        raise RegistryError(
            "invalid_reference_range",
            f"引用 {owner}/{name} 的区间非法：lo={lo} > hi={hi}",
        )
    return {"owner": owner, "name": name, "lo": lo, "hi": hi}


def normalize_field(raw: Any) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        raise RegistryError("invalid_field", f"field 条目应为对象: {raw!r}")
    field_id = require_positive_int(raw.get("id"), "field.id")
    kind, type_key = parse_field_type(raw.get("type"))
    required = raw.get("required")
    if type(required) is not bool:
        raise RegistryError(
            "invalid_field", f"字段 {field_id} 的 required 必须是布尔值"
        )
    field = {
        "id": field_id,
        "type": raw["type"] if kind == "primitive" else type_key,
        "type_kind": kind,
        "required": required,
    }
    # 名称是可选的展示信息：编号才是线上身份，名称允许变化。
    if "name" in raw and raw["name"] is not None:
        if not isinstance(raw["name"], str):
            raise RegistryError("invalid_field", f"字段 {field_id} 的 name 应为字符串")
        field["name"] = raw["name"]
    return field


def normalize_definition(record: Any) -> Dict[str, Any]:
    if not isinstance(record, dict):
        raise RegistryError("invalid_definition", "definition 的 record 应为对象")

    owner = require_identifier(record.get("owner"), "owner")
    name = require_identifier(record.get("name"), "name")
    rev = require_rev(record.get("rev"))

    kind = record.get("kind")
    if kind not in DEFINITION_KINDS:
        raise RegistryError(
            "invalid_definition", f"kind 必须是 {DEFINITION_KINDS} 之一，得到 {kind!r}"
        )

    raw_refs = record.get("refs", [])
    if not isinstance(raw_refs, list):
        raise RegistryError("invalid_definition", "refs 应为列表")
    refs = [normalize_ref(item) for item in raw_refs]

    definition: Dict[str, Any] = {
        "owner": owner,
        "name": name,
        "rev": rev,
        "kind": kind,
        "refs": refs,
    }

    if kind == "record":
        raw_fields = record.get("fields")
        if not isinstance(raw_fields, list) or not raw_fields:
            raise RegistryError("invalid_definition", "record 必须包含非空 fields 列表")
        fields = [normalize_field(item) for item in raw_fields]
        ids = [f["id"] for f in fields]
        if len(set(ids)) != len(ids):
            dupes = sorted({i for i in ids if ids.count(i) > 1})
            raise RegistryError(
                "duplicate_field_id",
                f"{owner}/{name}#{rev} 内字段编号重复: {dupes}",
            )
        definition["fields"] = fields
    else:
        symbols = record.get("symbols")
        if not isinstance(symbols, list) or not symbols:
            raise RegistryError("invalid_definition", "enum 必须包含非空 symbols 列表")
        if not all(isinstance(s, str) and s for s in symbols):
            raise RegistryError("invalid_definition", "enum symbols 必须是非空字符串列表")
        if len(set(symbols)) != len(symbols):
            dupes = sorted({s for s in symbols if symbols.count(s) > 1})
            raise RegistryError(
                "duplicate_enum_symbol",
                f"{owner}/{name}#{rev} 的 symbols 重复: {dupes}",
            )
        definition["symbols"] = list(symbols)

    return definition


def digest_definition(definition: Dict[str, Any]) -> str:
    """固定定义内容的 SHA-256 指纹，随 grant 保存用于审计。"""
    payload = json.dumps(
        definition, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(payload).hexdigest()[:16]


def field_map(definition: Dict[str, Any]) -> Dict[int, Dict[str, Any]]:
    return {f["id"]: f for f in definition.get("fields", [])}
