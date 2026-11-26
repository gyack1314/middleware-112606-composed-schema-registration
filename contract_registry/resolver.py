"""完整契约组合的结构解析。

一个 propose 给出根三元组以及每条 refs 的闭区间约束。解析器要：

1. 沿每个已选中修订的 refs 传递约束；
2. 对同一类型族从多条路径收到的区间求交集，交集中必须存在当前可用修订；
3. 以 owner/name 为类型身份，不同 owner 下的同名类型分别解析；
4. 检出引用循环、缺引用、交集为空，并给出牵制路径。

由于区间内不同修订的传递依赖可能不同，这里用一个小型回溯搜索枚举
有限的具体修订组合（训练沙箱的图都很小），再由 compatibility 层挑选
满足读契约承诺的组合。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from .model import family_key, split_family, triple_key

MAX_SOLUTIONS = 64
MAX_SEEN_STATES = 5000


# ---------------------------------------------------------------------------
# 目录访问
# ---------------------------------------------------------------------------

def active_definition(
    entries: Dict[str, Any], fam: str, rev: int
) -> Optional[Dict[str, Any]]:
    owner, name = split_family(fam)
    entry = entries.get(triple_key(owner, name, rev))
    if entry and entry.get("status") == "active" and entry.get("definition"):
        return entry["definition"]
    return None


def known_revisions(entries: Dict[str, Any], fam: str) -> List[Dict[str, Any]]:
    owner, name = split_family(fam)
    prefix = family_key(owner, name) + "#"
    rows = []
    for key, entry in entries.items():
        if key.startswith(prefix):
            rows.append(
                {
                    "rev": entry["rev"],
                    "status": entry.get("status"),
                    "available": entry.get("status") == "active"
                    and bool(entry.get("definition")),
                }
            )
    return sorted(rows, key=lambda r: r["rev"], reverse=True)


def candidate_revisions(
    entries: Dict[str, Any], fam: str, lo: int, hi: int
) -> List[int]:
    return [
        row["rev"]
        for row in known_revisions(entries, fam)
        if row["available"] and lo <= row["rev"] <= hi
    ]


# ---------------------------------------------------------------------------
# 约束收集与图工具
# ---------------------------------------------------------------------------

def _graph(pins: Dict[str, int], entries: Dict[str, Any]) -> Dict[str, List[str]]:
    graph: Dict[str, List[str]] = {}
    for fam, rev in pins.items():
        definition = active_definition(entries, fam, rev)
        if definition is None:
            graph[fam] = []
            continue
        graph[fam] = [family_key(r["owner"], r["name"]) for r in definition["refs"]]
    return graph


def _shortest_path(
    graph: Dict[str, List[str]], root_fam: str, target_fam: str
) -> List[str]:
    """返回 root -> target 的最短族路径；不可达时退化为 [target]。"""
    if root_fam == target_fam:
        return [root_fam]
    queue: List[List[str]] = [[root_fam]]
    seen = {root_fam}
    while queue:
        path = queue.pop(0)
        node = path[-1]
        for nxt in graph.get(node, []):
            if nxt == target_fam:
                return path + [nxt]
            if nxt not in seen:
                seen.add(nxt)
                queue.append(path + [nxt])
    return [target_fam]


def _depth_map(
    root_fam: str, graph: Dict[str, List[str]]
) -> Dict[str, int]:
    depths = {root_fam: 0}
    queue = [root_fam]
    while queue:
        node = queue.pop(0)
        for nxt in graph.get(node, []):
            if nxt not in depths:
                depths[nxt] = depths[node] + 1
                queue.append(nxt)
    return depths


def _find_cycle(graph: Dict[str, List[str]]) -> Optional[List[str]]:
    """在当前已固定节点构成的诱导图里找一条循环，返回带闭合端点的族序列。"""
    color: Dict[str, int] = {}
    stack: List[str] = []

    def dfs(node: str) -> Optional[List[str]]:
        color[node] = 1
        stack.append(node)
        for nxt in graph.get(node, []):
            if nxt not in graph:
                continue  # 尚未固定的节点不可能构成已闭合循环
            if color.get(nxt, 0) == 1:
                idx = stack.index(nxt)
                return stack[idx:] + [nxt]
            if color.get(nxt, 0) == 0:
                found = dfs(nxt)
                if found:
                    return found
        stack.pop()
        color[node] = 2
        return None

    for node in sorted(graph):
        if color.get(node, 0) == 0:
            found = dfs(node)
            if found:
                return found
    return None


def _render_path(fams: List[str], pins: Dict[str, int]) -> List[str]:
    rendered = []
    for fam in fams:
        if fam in pins:
            rendered.append(f"{fam}#{pins[fam]}")
        else:
            rendered.append(fam)
    return rendered


def _constraint_rows(
    root_fam: str,
    root_rev: int,
    groups: Dict[str, List[Dict[str, Any]]],
    pins: Dict[str, int],
    entries: Dict[str, Any],
) -> List[Dict[str, Any]]:
    graph = _graph(pins, entries)
    rows: List[Dict[str, Any]] = []
    for target in sorted(groups):
        for raw in groups[target]:
            source = raw["source_fam"]
            if source is None:
                fam_path = [root_fam]
                source_triple = None
            else:
                fam_path = _shortest_path(graph, root_fam, source)
                source_triple = (
                    f"{source}#{pins[source]}" if source in pins else source
                )
            path_triples = _render_path(fam_path, pins)
            owner, name = split_family(target)
            lo, hi = raw["lo"], raw["hi"]
            if source_triple is None:
                text = f"{path_triples[0]}（根）要求 {target} 固定为 rev{root_rev}"
            else:
                text = (
                    " → ".join(path_triples)
                    + f" 的 refs 要求 {target}[{lo},{hi}]"
                )
            rows.append(
                {
                    "target": target,
                    "owner": owner,
                    "name": name,
                    "lo": lo,
                    "hi": hi,
                    "source": source_triple,
                    "path": path_triples,
                    "constraint_text": text,
                }
            )
    return rows


# ---------------------------------------------------------------------------
# 状态评估
# ---------------------------------------------------------------------------

def _evaluate(
    root_fam: str, root_rev: int, pins: Dict[str, int], entries: Dict[str, Any]
) -> Tuple[str, Any]:
    groups: Dict[str, List[Dict[str, Any]]] = {}
    groups.setdefault(root_fam, []).append(
        {"lo": root_rev, "hi": root_rev, "source_fam": None}
    )

    for fam, rev in pins.items():
        definition = active_definition(entries, fam, rev)
        if definition is None:
            return "missing_pinned", fam, rev
        for ref in definition["refs"]:
            target = family_key(ref["owner"], ref["name"])
            groups.setdefault(target, []).append(
                {"lo": ref["lo"], "hi": ref["hi"], "source_fam": fam}
            )

    intervals: Dict[str, Tuple[int, int]] = {}
    for target, constraints in groups.items():
        lo = max(c["lo"] for c in constraints)
        hi = min(c["hi"] for c in constraints)
        intervals[target] = (lo, hi)
        if lo > hi:
            return "empty", target, groups, pins

    for fam, rev in pins.items():
        lo, hi = intervals[fam]
        if not (lo <= rev <= hi):
            return "pin_conflict", fam, lo, hi, groups

    graph = _graph(pins, entries)
    cycle = _find_cycle(graph)
    if cycle:
        return "cycle", cycle, pins

    unpinned = [target for target in intervals if target not in pins]
    depths = _depth_map(root_fam, graph)
    return "ok", intervals, unpinned, groups, depths


# ---------------------------------------------------------------------------
# 诊断构造
# ---------------------------------------------------------------------------

def _empty_diagnostic(
    root_fam: str,
    root_rev: int,
    target: str,
    groups: Dict[str, List[Dict[str, Any]]],
    pins: Dict[str, int],
    entries: Dict[str, Any],
) -> Dict[str, Any]:
    rows = _constraint_rows(root_fam, root_rev, groups, pins, entries)
    target_rows = [r for r in rows if r["target"] == target]
    lo = max(c["lo"] for c in groups[target])
    hi = min(c["hi"] for c in groups[target])
    chains = [r["constraint_text"] for r in target_rows]
    return {
        "code": "interval_intersection_empty",
        "stage": "resolution",
        "target": target,
        "wanted_lo": lo,
        "wanted_hi": hi,
        "constraints": target_rows,
        "known_revisions": known_revisions(entries, target),
        "message": (
            f"类型 {target} 被多条依赖路径同时约束，修订区间交集为空"
            f"（各区间无法同时满足）。相牵制的路径：" + " ｜ ".join(chains)
        ),
    }


def _missing_diagnostic(
    root_fam: str,
    root_rev: int,
    target: str,
    lo: int,
    hi: int,
    groups: Dict[str, List[Dict[str, Any]]],
    pins: Dict[str, int],
    entries: Dict[str, Any],
) -> Dict[str, Any]:
    rows = _constraint_rows(root_fam, root_rev, groups, pins, entries)
    target_rows = [r for r in rows if r["target"] == target]
    chains = [r["constraint_text"] for r in target_rows]
    known = known_revisions(entries, target)
    if known:
        avail = [r["rev"] for r in known if r["available"]]
        reason = (
            f"区间 [{lo},{hi}] 内没有可用修订（当前可用修订 {avail}，"
            "旧修订可能已被 remove/hard 清理）"
        )
    else:
        reason = "注册中心从未登记过该类型族"
    return {
        "code": "missing_reference",
        "stage": "resolution",
        "target": target,
        "lo": lo,
        "hi": hi,
        "constraints": target_rows,
        "known_revisions": known,
        "message": f"缺少可兑现的外部类型 {target}：{reason}。引用路径："
        + " ｜ ".join(chains),
    }


def _cycle_diagnostic(
    cycle_fams: List[str], pins: Dict[str, int]
) -> Dict[str, Any]:
    path = _render_path(cycle_fams, pins)
    chain = " → ".join(path)
    return {
        "code": "cycle_detected",
        "stage": "resolution",
        "cycle": path,
        "cycle_families": cycle_fams,
        "message": f"检测到 refs 引用循环，循环上的定义互相牵制：{chain}",
    }


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------

def structural_resolve(
    root_coord: Tuple[str, str, int], entries: Dict[str, Any]
) -> Dict[str, Any]:
    """枚举根三元组下所有结构合法的具体修订组合。

    返回 ``{"ok": True, "root_family", "root_rev", "solutions": [pins,...]}``
    或 ``{"ok": False, "error": <诊断 dict>}``。
    """
    owner, name, root_rev = root_coord
    root_fam = family_key(owner, name)

    if active_definition(entries, root_fam, root_rev) is None:
        known = known_revisions(entries, root_fam)
        root_groups = {
            root_fam: [{"lo": root_rev, "hi": root_rev, "source_fam": None}]
        }
        diag = _missing_diagnostic(
            root_fam,
            root_rev,
            root_fam,
            root_rev,
            root_rev,
            root_groups,
            {},
            entries,
        )
        diag["message"] = f"根定义 {root_fam}#{root_rev} 当前不可用。" + diag["message"]
        return {"ok": False, "error": diag, "solutions": []}

    solutions: List[Dict[str, int]] = []
    branch_errors: List[Dict[str, Any]] = []
    seen = set()

    def remember_error(diag: Dict[str, Any]) -> None:
        signature = (
            diag["code"],
            diag.get("target"),
            tuple(diag.get("cycle", [])),
        )
        if not any(
            (e["code"], e.get("target"), tuple(e.get("cycle", []))) == signature
            for e in branch_errors
        ):
            branch_errors.append(diag)

    def dfs(pins: Dict[str, int]) -> None:
        if len(solutions) >= MAX_SOLUTIONS or len(seen) >= MAX_SEEN_STATES:
            return
        signature = tuple(sorted(pins.items()))
        if signature in seen:
            return
        seen.add(signature)

        result = _evaluate(root_fam, root_rev, pins, entries)
        status = result[0]

        if status == "empty":
            _, target, groups, current_pins = result
            remember_error(
                _empty_diagnostic(
                    root_fam, root_rev, target, groups, current_pins, entries
                )
            )
            return

        if status == "missing_pinned":
            _, fam, rev = result
            remember_error(
                {
                    "code": "missing_reference",
                    "stage": "resolution",
                    "target": fam,
                    "rev": rev,
                    "message": f"已选中的定义 {fam}#{rev} 已不可用（可能被 hard 清理）",
                }
            )
            return

        if status == "cycle":
            _, cycle_fams, current_pins = result
            remember_error(_cycle_diagnostic(cycle_fams, current_pins))
            return

        if status == "pin_conflict":
            _, fam, lo, hi, groups = result
            revs = candidate_revisions(entries, fam, lo, hi)
            if not revs:
                remember_error(
                    _missing_diagnostic(
                        root_fam, root_rev, fam, lo, hi, groups, pins, entries
                    )
                )
                return
            for candidate_rev in revs:  # 修订号从新到旧
                nxt = dict(pins)
                nxt[fam] = candidate_rev
                dfs(nxt)
            return

        _, intervals, unpinned, groups, depths = result

        if not unpinned:
            # 结构区间都已固定后，还要保证每个 record 字段用到的外部类型
            # 确实落在某个 refs 约束里并因此被固定到具体修订。
            unconstrained = []
            for fam, rev in pins.items():
                definition = active_definition(entries, fam, rev)
                if not definition or definition["kind"] != "record":
                    continue
                for field in definition["fields"]:
                    if field.get("type_kind") == "external":
                        type_fam = field["type"]
                        if type_fam not in pins:
                            unconstrained.append(
                                {
                                    "source": fam,
                                    "rev": rev,
                                    "field_id": field["id"],
                                    "target": type_fam,
                                }
                            )
            if unconstrained:
                first = unconstrained[0]
                target = first["target"]
                remember_error(
                    {
                        "code": "missing_reference",
                        "reason": "field_type_without_ref",
                        "stage": "resolution",
                        "target": target,
                        "field": first,
                        "unconstrained_fields": unconstrained,
                        "message": (
                            f"{first['source']}#{first['rev']} 的字段编号 "
                            f"{first['field_id']} 使用外部类型 {target}，"
                            "但 refs 没有给出任何获准修订区间，无法选定可兑现修订"
                        ),
                    }
                )
                return
            solutions.append(dict(pins))
            return

        target = sorted(unpinned, key=lambda f: (depths.get(f, 10**9), f))[0]
        lo, hi = intervals[target]
        revs = candidate_revisions(entries, target, lo, hi)
        if not revs:
            remember_error(
                _missing_diagnostic(
                    root_fam, root_rev, target, lo, hi, groups, pins, entries
                )
            )
            return
        for candidate_rev in revs:  # 修订号从新到旧，优先尝试最新可兑现修订
            nxt = dict(pins)
            nxt[target] = candidate_rev
            dfs(nxt)

    dfs({root_fam: root_rev})

    if solutions:
        union_fams = sorted({fam for sol in solutions for fam in sol})
        ranked = sorted(
            solutions,
            key=lambda sol: tuple(sol.get(fam, 0) for fam in union_fams),
            reverse=True,
        )
        return {
            "ok": True,
            "root_family": root_fam,
            "root_rev": root_rev,
            "solutions": ranked,
            "states_explored": len(seen),
        }

    # 没有结构解：按可维护性挑选一个最具体的诊断。
    priority = {
        "interval_intersection_empty": 0,
        "missing_reference": 1,
        "cycle_detected": 2,
    }
    error = sorted(
        branch_errors, key=lambda e: priority.get(e["code"], 9)
    )[0] if branch_errors else {
        "code": "unresolvable",
        "stage": "resolution",
        "message": "无法解析该组合，且注册中心未能给出更具体的原因",
    }
    return {"ok": False, "error": error, "solutions": []}


def describe_constraints(
    root_coord: Tuple[str, str, int],
    pins: Dict[str, int],
    entries: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """为最终选中的组合生成带来源路径的完整约束清单（审计用）。"""
    owner, name, root_rev = root_coord
    root_fam = family_key(owner, name)
    result = _evaluate(root_fam, root_rev, pins, entries)
    if result[0] != "ok":
        return []
    _, intervals, _unpinned, groups, _depths = result
    rows = _constraint_rows(root_fam, root_rev, groups, pins, entries)
    for row in rows:
        row["intersection"] = list(intervals[row["target"]])
        row["pinned_rev"] = pins.get(row["target"])
    return rows
