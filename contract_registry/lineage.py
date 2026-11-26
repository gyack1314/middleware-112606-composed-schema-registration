"""字段编号世系规则。

字段以定义（owner/name）下的编号为稳定身份：

* 名称（如果登记了 name）可以改变，不影响线上含义；
* 同一编号一旦承载了某个类型/原意，就不能在后续修订中改成别的类型；
* 编号从某版中删除后即成为墓碑，之后任何修订都不得再次启用该编号。

检查在新定义登记时执行并把结论固化在条目上；签发试算时，组合实际选中的
修订若带世系问题，会阻止 grant 签发。定义本身仍然留档，便于复盘
“哪条版本路线为什么不能用”。
"""

from __future__ import annotations

from typing import Any, Dict, List

from .model import field_map


def analyze_new_rev(
    new_def: Dict[str, Any], prior_defs: List[Dict[str, Any]]
) -> List[Dict[str, Any]]:
    """对照同类型族此前已登记的修订，返回新修订的世系问题列表。"""
    if new_def["kind"] != "record":
        return []

    rev = new_def["rev"]
    prior_records = sorted(
        (d for d in prior_defs if d["kind"] == "record" and d["rev"] < rev),
        key=lambda d: d["rev"],
    )
    if not prior_records:
        return []

    fields_at: Dict[int, Dict[int, Dict[str, Any]]] = {
        d["rev"]: field_map(d) for d in prior_records
    }
    prior_revs = sorted(fields_at)
    new_fields = field_map(new_def)

    problems: List[Dict[str, Any]] = []

    for field_id, field in sorted(new_fields.items()):
        appearances = [r for r in prior_revs if field_id in fields_at[r]]
        if not appearances:
            continue  # 全新编号，合法

        first_rev = appearances[0]
        original = fields_at[first_rev][field_id]

        # 1) 同一编号的类型（原意）不得改变。
        if original["type"] != field["type"]:
            problems.append(
                {
                    "code": "field_meaning_changed",
                    "field_id": field_id,
                    "first_rev": first_rev,
                    "rev": rev,
                    "original_type": original["type"],
                    "new_type": field["type"],
                    "message": (
                        f"字段编号 {field_id} 最初在 rev{first_rev} 定义为 "
                        f"{original['type']}，rev{rev} 改成了 {field['type']}；"
                        "编号代表的原意不能改变后复用"
                    ),
                }
            )

        # 2) 编号曾在某个较早修订出现、又在之后的修订中消失（删除），
        #    那么在本修订重新出现即属于“删后复用”。
        seen = False
        deleted_before_reuse = False
        for prior_rev in prior_revs:
            present = field_id in fields_at[prior_rev]
            if present:
                seen = True
            elif seen:
                deleted_before_reuse = True
                break
        if deleted_before_reuse:
            problems.append(
                {
                    "code": "field_id_reused_after_delete",
                    "field_id": field_id,
                    "rev": rev,
                    "message": (
                        f"字段编号 {field_id} 曾被删除，rev{rev} 又重新启用；"
                        "已退役的编号不能删后复用"
                    ),
                }
            )

    return problems
