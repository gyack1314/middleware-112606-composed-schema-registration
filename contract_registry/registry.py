"""本地契约注册中心的公共入口。

用法（可持续维护一个本地存储目录）::

    from contract_registry import Registry

    reg = Registry.open("./my-registry")
    reg.definition({"owner": "base", "name": "Mode", "rev": 1, ...}, at=0)
    reg.propose({"subject": "pose", "root": ["sim", "Pose", 1],
                 "grant": "old", "until": 40}, at=2)
    reg.protect({"subject": "pose", "grant": "old"}, at=3)
    reg.publish({"subject": "pose", "pos": 1, "grant": "old",
                 "body": {"1": "run"}}, at=4)

所有写操作立即原子落盘；返回 :class:`~contract_registry.outcome.Outcome`。
"""

from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

from .body import validate_body
from .compat import check_against_grant
from .errors import RegistryError
from .lineage import analyze_new_rev
from .model import (
    coord_triple,
    digest_definition,
    family_key,
    require_nonneg_int,
    require_positive_int,
    triple_key,
)
from .outcome import Outcome
from .resolver import (
    active_definition,
    describe_constraints,
    structural_resolve,
)
from .store import Store

DISPATCHED_KINDS = (
    "definition",
    "protect",
    "propose",
    "publish",
    "cancel",
    "forget",
    "remove",
    "inspect",
    "restart",
)


class Registry:
    def __init__(self, store: Store) -> None:
        self.store = store

    # ------------------------------------------------------------------ 基础

    @classmethod
    def open(cls, directory: str) -> "Registry":
        return cls(Store.open(directory))

    @property
    def state(self) -> Dict[str, Any]:
        return self.store.state

    def _save(self) -> None:
        self.store.save()

    @staticmethod
    def _now(at: Optional[int]) -> int:
        return int(time.time()) if at is None else at

    def dispatch(self, kind: str, record: Dict[str, Any], at: int) -> Outcome:
        if kind not in DISPATCHED_KINDS:
            return Outcome.failure("unknown_kind", f"未支持的消息种类 {kind!r}")
        handler = getattr(self, kind)
        try:
            return handler(record, at)
        except RegistryError as error:
            return Outcome.failure(error.code, error.message, error.details)

    # ------------------------------------------------------------ definition

    def definition(self, record: Dict[str, Any], at: Optional[int] = None) -> Outcome:
        at = self._now(at)
        normalized = _normalize_or_raise(record)
        key = triple_key(
            normalized["owner"], normalized["name"], normalized["rev"]
        )
        definitions = self.state["definitions"]
        digest = digest_definition(normalized)
        existing = definitions.get(key)

        if existing is not None:
            same_content = existing.get("digest") == digest
            if not same_content:
                return Outcome.failure(
                    "revision_conflict",
                    (
                        f"{key} 已经登记过不同内容；owner/name/rev 是不可变身份，"
                        "相同版本号不能承载不同字段含义"
                    ),
                    {"coordinate": key, "existing_digest": existing.get("digest"),
                     "incoming_digest": digest},
                )
            if existing.get("status") != "active":
                existing["status"] = "active"
                existing["definition"] = normalized
                existing["restored_at"] = at
                self._save()
                return Outcome.success(
                    "definition_restored",
                    f"{key} 内容与留档指纹一致，已恢复为可用",
                    coordinate=key,
                    idempotent=True,
                )
            return Outcome.success(
                "definition_duplicate",
                f"{key} 已登记且内容一致，幂等忽略",
                coordinate=key,
                idempotent=True,
            )

        family = family_key(normalized["owner"], normalized["name"])
        prior = [
            entry["definition"]
            for entry in definitions.values()
            if entry.get("definition")
            and family_key(entry["owner"], entry["name"]) == family
        ]
        lineage_errors = analyze_new_rev(normalized, prior)

        definitions[key] = {
            "owner": normalized["owner"],
            "name": normalized["name"],
            "rev": normalized["rev"],
            "status": "active",
            "definition": normalized,
            "digest": digest,
            "registered_at": at,
            "lineage_errors": lineage_errors,
        }
        self._save()

        if lineage_errors:
            return Outcome.success(
                "lineage_findings",
                f"{key} 已留档，但存在字段编号世系问题，相关修订不能获得签发",
                coordinate=key,
                lineage_errors=lineage_errors,
            )
        return Outcome.success(
            "definition_registered", f"已登记定义 {key}", coordinate=key
        )

    # --------------------------------------------------------------- protect

    def protect(self, record: Dict[str, Any], at: Optional[int] = None) -> Outcome:
        at = self._now(at)
        subject = _require_subject(record)
        grant_id = _require_grant_id(record)
        grant = self.state["grants"].get(grant_id)
        if grant is None:
            return Outcome.failure(
                "grant_not_found", f"无法保护：凭据 {grant_id} 尚未签发"
            )
        missing = self.grant_missing_triples(grant)
        if missing:
            return Outcome.failure(
                "grant_not_readable",
                f"凭据 {grant_id} 的已解析定义当前不完整，不能作为可读承诺保护",
                {"grant": grant_id, "missing": missing},
            )

        subj = self.store.subject(subject)
        if grant_id in subj["protected"]:
            return Outcome.success(
                "protect_duplicate",
                f"主题 {subject} 已保护凭据 {grant_id}",
                subject=subject,
                grant=grant_id,
                protected=list(subj["protected"]),
                idempotent=True,
            )
        subj["protected"].append(grant_id)
        self._save()
        return Outcome.success(
            "protected",
            f"主题 {subject} 现在保护 {len(subj['protected'])} 份在线契约",
            subject=subject,
            grant=grant_id,
            protected=list(subj["protected"]),
            protected_at=at,
        )

    # ------------------------------------------------------------------ plan

    def plan(
        self,
        record: Optional[Dict[str, Any]] = None,
        *,
        subject: Optional[str] = None,
        root: Any = None,
        at: Optional[int] = None,
    ) -> Outcome:
        """只试算、不签发：解析组合并核对当前全部读契约承诺。"""
        at = self._now(at)
        if record is not None:
            subject = record.get("subject", subject)
            root = record.get("root", root)
        if not isinstance(subject, str) or not subject:
            raise RegistryError("invalid_subject", "subject 必须是非空字符串")
        coord = coord_triple(root)
        definitions = self.state["definitions"]

        structured = structural_resolve(coord, definitions)
        if not structured["ok"]:
            error = structured["error"]
            return Outcome.failure(
                error["code"],
                "试算在结构解析阶段失败：" + error["message"],
                {"subject": subject, "root": list(coord), **error},
            )

        subj_state = self.state["subjects"].get(subject, {"protected": []})
        policy_grants: List[Dict[str, Any]] = [
            self.state["grants"][gid]
            for gid in subj_state.get("protected", [])
            if gid in self.state["grants"]
        ]

        # 受保护承诺自身不完整时必须 fail-closed，不能假装兼容。
        for grant in policy_grants:
            missing = self.grant_missing_triples(grant)
            if missing:
                return Outcome.failure(
                    "protected_contract_incomplete",
                    (
                        f"主题 {subject} 保护的凭据 {grant['id']} 已无法完整取回，"
                        "无法据此证明新组合兼容"
                    ),
                    {
                        "subject": subject,
                        "protected_grant": grant["id"],
                        "missing": missing,
                    },
                )

        attempts: List[Dict[str, Any]] = []
        acceptable_pins: Optional[Dict[str, int]] = None
        acceptable_checks: Optional[List[Dict[str, Any]]] = None

        for pins in structured["solutions"]:
            lineage_failures = self._lineage_failures(pins)
            checks = [
                check_against_grant(
                    pins,
                    structured["root_family"],
                    coord[2],
                    grant,
                    definitions,
                )
                for grant in policy_grants
            ]
            promise_ok = all(check["ok"] for check in checks)
            acceptable = not lineage_failures and promise_ok
            compat_failures = [
                dict(failure, against_grant=check["grant"])
                for check in checks
                for failure in check["failures"]
            ]
            attempts.append(
                {
                    "pins": dict(sorted(pins.items())),
                    "acceptable": acceptable,
                    "lineage_error_count": len(lineage_failures),
                    "promise_checks_full": checks,
                    "promise_checks": [
                        {
                            "grant": check["grant"],
                            "ok": check["ok"],
                            "failure_codes": [
                                f["code"] for f in check["failures"]
                            ],
                        }
                        for check in checks
                    ],
                    "lineage_errors": lineage_failures,
                    "compat_failures": compat_failures,
                }
            )
            if acceptable and acceptable_pins is None:
                acceptable_pins = pins
                acceptable_checks = checks

        constraints = describe_constraints(coord, acceptable_pins or structured["solutions"][0], definitions)

        if acceptable_pins is None:
            top = attempts[0]
            blocker_codes = sorted(
                {e["code"] for e in top["lineage_errors"]}
                | {f["code"] for f in top["compat_failures"]}
            )
            if top["compat_failures"]:
                code = "compatibility_failed"
                deps = sorted({f["dependency"] for f in top["compat_failures"]})
                message = (
                    "试算失败：实际解析组合不能满足主题 "
                    f"{subject} 当前保护的读契约；兼容问题依赖：{deps}。"
                    "不能只凭根定义未变就判定兼容"
                )
                if top["lineage_errors"]:
                    message += " 该路线同时存在字段编号世系问题。"
            else:
                code = "lineage_violation"
                message = (
                    "试算失败：候选修订违反字段编号世系约束，不能签发；"
                    "其它修订路线见 attempts"
                )
            return Outcome.failure(
                code,
                message,
                {
                    "subject": subject,
                    "root": list(coord),
                    "stage": "compatibility",
                    "blocker_codes": blocker_codes,
                    "pins": top["pins"],
                    "constraints": constraints,
                    "lineage_errors": top["lineage_errors"],
                    "promise_checks": top["promise_checks_full"],
                    "compat_failures": top["compat_failures"],
                    "attempts": self._compact_attempts(attempts),
                    "solutions_evaluated": len(attempts),
                },
            )

        return Outcome.success(
            "plan_ok",
            (
                f"试算通过：在 {len(attempts)} 个结构组合中选定 "
                f"{len(acceptable_pins)} 个类型修订，满足 "
                f"{len(policy_grants)} 份受保护承诺"
            ),
            subject=subject,
            root=list(coord),
            pins=dict(sorted(acceptable_pins.items())),
            constraints=constraints,
            promise_checks=acceptable_checks,
            protected_grants=[g["id"] for g in policy_grants],
            attempts=self._compact_attempts(attempts),
            solutions_evaluated=len(attempts),
            selection_policy="newest-first backtracking, first satisfying all promises",
        )

    @staticmethod
    def _compact_attempts(attempts: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        compact = []
        for attempt in attempts[:12]:
            compact.append(
                {
                    "pins": attempt["pins"],
                    "acceptable": attempt["acceptable"],
                    "lineage_error_count": attempt["lineage_error_count"],
                    "promise_checks": attempt["promise_checks"],
                    "first_blockers": [
                        e.get("code") for e in attempt["lineage_errors"][:3]
                    ]
                    + [f.get("code") for f in attempt["compat_failures"][:3]],
                }
            )
        return compact

    def _lineage_failures(self, pins: Dict[str, int]) -> List[Dict[str, Any]]:
        failures = []
        definitions = self.state["definitions"]
        for fam, rev in sorted(pins.items()):
            owner, name = fam.split("/", 1)
            entry = definitions.get(triple_key(owner, name, rev))
            if not entry:
                continue
            for problem in entry.get("lineage_errors", []):
                item = dict(problem)
                item["dependency"] = fam
                item["pinned_rev"] = rev
                failures.append(item)
        return failures

    # --------------------------------------------------------------- propose

    def propose(self, record: Dict[str, Any], at: Optional[int] = None) -> Outcome:
        at = self._now(at)
        subject = _require_subject(record)
        grant_id = _require_grant_id(record)
        until = require_positive_int(record.get("until"), "until")
        coord = coord_triple(record.get("root"))

        grants = self.state["grants"]
        if grant_id in grants:
            existing = grants[grant_id]
            same = (
                existing["subject"] == subject
                and tuple(existing["root"]) == coord
                and existing["until"] == until
            )
            if same:
                return Outcome.success(
                    "grant_already_issued",
                    f"凭据 {grant_id} 已签发且申请内容一致，返回原固定组合",
                    **self.grant_summary(existing, at=at),
                    idempotent=True,
                )
            return Outcome.failure(
                "grant_id_conflict",
                f"凭据名 {grant_id} 已被用于另一份申请；凭据名不能复用",
                {"grant": grant_id, "existing_root": existing["root"]},
            )

        trial = self.plan(
            subject=subject, root=list(coord), at=at
        )
        if not trial.ok:
            # 试算失败即签发失败；保留结构化原因并关联申请的凭据名。
            details = dict(trial.data)
            details["grant"] = grant_id
            return Outcome.failure(trial.code, trial.message, details)

        pins = trial.data["pins"]
        fingerprints = {}
        for fam, rev in pins.items():
            owner, name = fam.split("/", 1)
            entry = self.state["definitions"][triple_key(owner, name, rev)]
            fingerprints[triple_key(owner, name, rev)] = entry["digest"]

        grant = {
            "id": grant_id,
            "subject": subject,
            "root": list(coord),
            "until": until,
            "issued_at": at,
            "status": "issued",
            "cancelled_at": None,
            "pins": pins,
            "fingerprints": fingerprints,
            "resolution": {
                "constraints": trial.data["constraints"],
                "solutions_evaluated": trial.data["solutions_evaluated"],
                "attempts": trial.data["attempts"],
                "selection_policy": trial.data["selection_policy"],
            },
            "promises_at_issue": trial.data["protected_grants"],
            "promise_checks": trial.data["promise_checks"],
        }
        grants[grant_id] = grant
        self._save()

        return Outcome.success(
            "grant_issued",
            (
                f"已签发凭据 {grant_id}：根 {list(coord)}，"
                f"固定 {len(pins)} 个类型修订，兑现截止 until={until}"
            ),
            **self.grant_summary(grant, at=at),
            solutions_evaluated=trial.data["solutions_evaluated"],
            selection_policy=trial.data["selection_policy"],
            constraints=trial.data["constraints"],
            attempts=trial.data["attempts"],
        )

    # --------------------------------------------------------------- publish

    def publish(self, record: Dict[str, Any], at: Optional[int] = None) -> Outcome:
        at = self._now(at)
        subject = _require_subject(record)
        grant_id = _require_grant_id(record)
        pos = require_nonneg_int(record.get("pos"), "pos")
        if "body" not in record:
            raise RegistryError("invalid_body", "publish 记录必须包含 body")
        body = record["body"]

        grant = self.state["grants"].get(grant_id)
        if grant is None:
            return Outcome.failure("grant_not_found", f"凭据 {grant_id} 不存在")
        if grant["status"] == "cancelled":
            return Outcome.failure(
                "grant_cancelled",
                f"凭据 {grant_id} 已取消，暂停后续发布；历史事件仍可按它核验",
                {"grant": grant_id, "cancelled_at": grant.get("cancelled_at")},
            )
        if at > grant["until"]:
            return Outcome.failure(
                "grant_expired",
                f"凭据 {grant_id} 的兑现截止为 until={grant['until']}，"
                f"当前 at={at} 已过期，不能再发布",
                {"grant": grant_id, "until": grant["until"], "at": at},
            )
        if at < grant["issued_at"]:
            return Outcome.failure(
                "grant_not_yet_issued",
                f"凭据签发时刻为 at={grant['issued_at']}，不能在 at={at} 提前发布",
                {"grant": grant_id},
            )

        missing = self.grant_missing_triples(grant)
        if missing:
            return Outcome.failure(
                "grant_incomplete",
                f"凭据 {grant_id} 的解析定义已不完整，无法解释新 body，拒绝发布",
                {"grant": grant_id, "missing": missing},
            )

        root_fam = family_key(grant["root"][0], grant["root"][1])
        errors = validate_body(body, root_fam, grant["pins"], self.state["definitions"])
        if errors:
            return Outcome.failure(
                "body_invalid",
                f"body 不能由凭据 {grant_id} 固定的已解析定义解释（{len(errors)} 处）",
                {"grant": grant_id, "body_errors": errors},
            )

        events = self.state["events"].setdefault(subject, [])
        for event in events:
            if event["pos"] == pos:
                same_grant = event["grant"] == grant_id
                same_body = event["body"] == body
                if same_grant and same_body:
                    return Outcome.success(
                        "publish_duplicate",
                        f"{subject}#{pos} 已以相同内容登记，幂等返回",
                        subject=subject,
                        pos=pos,
                        grant=grant_id,
                        idempotent=True,
                    )
                return Outcome.failure(
                    "position_conflict",
                    f"位置 {subject}#{pos} 已存在不同事件；(subject,pos) 不可覆盖",
                    {"subject": subject, "pos": pos},
                )

        event = {
            "subject": subject,
            "pos": pos,
            "grant": grant_id,
            "at": at,
            "body": body,
        }
        events.append(event)
        events.sort(key=lambda e: e["pos"])
        self._save()
        return Outcome.success(
            "published",
            f"已登记历史事件 {subject}#{pos}，固定引用凭据 {grant_id}",
            subject=subject,
            pos=pos,
            grant=grant_id,
            at=at,
        )

    # ---------------------------------------------------------------- cancel

    def cancel(self, record: Dict[str, Any], at: Optional[int] = None) -> Outcome:
        at = self._now(at)
        grant_id = _require_grant_id(record)
        grant = self.state["grants"].get(grant_id)
        if grant is None:
            return Outcome.failure("grant_not_found", f"凭据 {grant_id} 不存在")
        if grant["status"] == "cancelled":
            return Outcome.success(
                "cancel_duplicate",
                f"凭据 {grant_id} 此前已取消",
                grant=grant_id,
                idempotent=True,
                cancelled_at=grant.get("cancelled_at"),
            )
        grant["status"] = "cancelled"
        grant["cancelled_at"] = at
        self._save()
        return Outcome.success(
            "cancelled",
            f"凭据 {grant_id} 已取消：不能再发布新事件；已登记历史仍可按它取回定义",
            grant=grant_id,
            cancelled_at=at,
        )

    # ---------------------------------------------------------------- forget

    def forget(self, record: Dict[str, Any], at: Optional[int] = None) -> Outcome:
        at = self._now(at)
        subject = _require_subject(record)
        through = record.get("through")
        through = require_nonneg_int(through, "through")

        subj = self.store.subject(subject)
        previous = int(subj.get("forgotten_through", -1))
        if through < previous:
            return Outcome.success(
                "forget_noop",
                f"{subject} 的保留水位已在 {previous}，不回退到 {through}",
                subject=subject,
                forgotten_through=previous,
                forgotten_positions=[],
            )

        events = self.state["events"].setdefault(subject, [])
        forgotten = [e["pos"] for e in events if e["pos"] <= through]
        retained = [e for e in events if e["pos"] > through]
        self.state["events"][subject] = retained
        subj["forgotten_through"] = through
        self._save()
        return Outcome.success(
            "forgotten",
            (
                f"主题 {subject} 位置 <= {through} 的 {len(forgotten)} 条事件"
                "不再需要保留历史定义，相关定义保留约束随之解除"
            ),
            subject=subject,
            through=through,
            forgotten_positions=forgotten,
            forgotten_through=through,
            retained_positions=[e["pos"] for e in retained],
        )

    # ---------------------------------------------------------------- remove

    def remove(self, record: Dict[str, Any], at: Optional[int] = None) -> Outcome:
        at = self._now(at)
        owner = record.get("owner")
        name = record.get("name")
        owner = owner if isinstance(owner, str) else None
        name = name if isinstance(name, str) else None
        if not owner or not name:
            raise RegistryError("invalid_coordinate", "remove 需要 owner/name")
        rev = record.get("rev")
        rev = rev if type(rev) is int else None
        if rev is None or rev < 1:
            raise RegistryError("invalid_revision", "remove 需要正整数 rev")
        hard = record.get("hard", False)
        if type(hard) is not bool:
            raise RegistryError("invalid_record", "hard 必须是布尔值")

        key = triple_key(owner, name, rev)
        entry = self.state["definitions"].get(key)
        if entry is None:
            return Outcome.failure(
                "definition_not_found", f"定义 {key} 未登记，无需删除"
            )
        fam = family_key(owner, name)

        inventory = self._reference_inventory(fam, rev, at)

        if hard:
            entry["status"] = "lost"
            entry["definition"] = None  # 上游已丢失，本地不再保有可取回正文
            entry["lost_at"] = at
            affected = sorted(
                {item["grant"] for item in inventory["all_pinned_grants"]}
            )
            self._save()
            return Outcome.success(
                "hard_removed_marked_lost",
                (
                    f"{key} 已按 hard 标记为彻底不可取得；"
                    f"{len(affected)} 份凭据的解析现在不完整：{affected}"
                ),
                coordinate=key,
                incomplete_grants=affected,
                **inventory,
            )

        # 规范明确要求核清的两类占用：仍有效的签发、未 forget 的保留历史。
        # 受保护的读契约承诺也一并盘点展示；若清理使其定义不可取，后续试算会
        # 以 protected_contract_incomplete 失败关闭。
        blockers = inventory["active_grants"] + inventory["retained_events"]
        if blockers:
            return Outcome.failure(
                "remove_blocked",
                (
                    f"暂不能清理 {key}：仍有 {len(inventory['active_grants'])} 份"
                    f"在兑现期内且未取消的签发、"
                    f"{len(inventory['retained_events'])} 个明确保留的历史位置"
                    f"（另有 {len(inventory['protected_promises'])} 项读契约保护"
                    "记录在案）"
                ),
                {"coordinate": key, **inventory},
            )

        entry["status"] = "removed"
        entry["removed_at"] = at
        warning = None
        if inventory["protected_promises"]:
            warning = (
                "该修订仍被读契约保护引用；清理后相关主题的新组合试算将因 "
                "protected_contract_incomplete 失败关闭，直到重新登记相同定义"
            )
        self._save()
        return Outcome.success(
            "removed",
            f"已清理 {key}：不存在仍有效的签发或保留历史引用它",
            coordinate=key,
            protected_promise_warning=warning,
            **inventory,
        )

    def _grant_is_active(self, grant: Dict[str, Any], at: int) -> bool:
        return grant["status"] != "cancelled" and at <= int(grant["until"])

    def _reference_inventory(
        self, fam: str, rev: int, at: int
    ) -> Dict[str, Any]:
        active_grants: List[Dict[str, Any]] = []
        inactive_grants: List[Dict[str, Any]] = []
        all_pinned: List[Dict[str, Any]] = []

        for gid, grant in self.state["grants"].items():
            if grant["pins"].get(fam) != rev:
                continue
            item = {
                "grant": gid,
                "subject": grant["subject"],
                "status": grant["status"],
                "until": grant["until"],
                "redeemable_now": self._grant_is_active(grant, at),
            }
            all_pinned.append(item)
            if self._grant_is_active(grant, at):
                active_grants.append(item)
            else:
                inactive_grants.append(item)

        protected_promises: List[Dict[str, Any]] = []
        for subject, subj in self.state["subjects"].items():
            for gid in subj.get("protected", []):
                grant = self.state["grants"].get(gid)
                if grant and grant["pins"].get(fam) == rev:
                    protected_promises.append(
                        {"subject": subject, "grant": gid}
                    )

        retained_events: List[Dict[str, Any]] = []
        for subject, events in self.state["events"].items():
            frontier = int(
                self.state["subjects"]
                .get(subject, {})
                .get("forgotten_through", -1)
            )
            for event in events:
                if event["pos"] <= frontier:
                    continue
                grant = self.state["grants"].get(event["grant"])
                if grant and grant["pins"].get(fam) == rev:
                    retained_events.append(
                        {
                            "subject": subject,
                            "pos": event["pos"],
                            "grant": event["grant"],
                        }
                    )

        return {
            "active_grants": active_grants,
            "inactive_pinned_grants": inactive_grants,
            "all_pinned_grants": all_pinned,
            "protected_promises": protected_promises,
            "retained_events": retained_events,
        }

    # --------------------------------------------------------------- inspect

    def grant_missing_triples(self, grant: Dict[str, Any]) -> List[Dict[str, Any]]:
        missing = []
        for fam, rev in sorted(grant["pins"].items()):
            if active_definition(self.state["definitions"], fam, rev) is not None:
                continue
            owner, name = fam.split("/", 1)
            entry = self.state["definitions"].get(triple_key(owner, name, rev))
            missing.append(
                {
                    "family": fam,
                    "rev": rev,
                    "triple": triple_key(owner, name, rev),
                    "status": entry.get("status") if entry else "unregistered",
                }
            )
        return missing

    def grant_summary(
        self, grant: Dict[str, Any], at: Optional[int] = None
    ) -> Dict[str, Any]:
        at = self._now(at)
        missing = self.grant_missing_triples(grant)
        complete = not missing
        return {
            "grant": grant["id"],
            "subject": grant["subject"],
            "root": grant["root"],
            "until": grant["until"],
            "issued_at": grant["issued_at"],
            "status": grant["status"],
            "redeemable_now": (
                grant["status"] != "cancelled"
                and at <= int(grant["until"])
                and complete
            ),
            "complete": complete,
            "missing": missing,
            "pins": dict(sorted(grant["pins"].items())),
        }

    def inspect_grant(
        self, grant_id: str, at: Optional[int] = None
    ) -> Outcome:
        at = self._now(at)
        grant = self.state["grants"].get(grant_id)
        if grant is None:
            return Outcome.failure(
                "grant_not_found", f"凭据 {grant_id} 不存在或未获签发"
            )

        summary = self.grant_summary(grant, at=at)
        definitions: Dict[str, Any] = {}
        for fam, rev in grant["pins"].items():
            definition = active_definition(self.state["definitions"], fam, rev)
            if definition is not None:
                owner, name = fam.split("/", 1)
                definitions[triple_key(owner, name, rev)] = definition

        code = "grant_complete" if summary["complete"] else "grant_incomplete"
        message = (
            f"凭据 {grant_id} 固定了 {len(grant['pins'])} 个类型修订，"
            + (
                "所有定义均可取回，解析结果与签发时一致"
                if summary["complete"]
                else f"但 {len(summary['missing'])} 个定义已无法取得："
                + ", ".join(m["triple"] for m in summary["missing"])
            )
        )
        return Outcome(
            True,
            code,
            message,
            {
                **summary,
                "definitions": definitions,
                "fingerprints": grant.get("fingerprints", {}),
                "resolution_report": grant.get("resolution", {}),
                "promises_at_issue": grant.get("promises_at_issue", []),
                "promise_checks": grant.get("promise_checks", []),
            },
        )

    def inspect_position(
        self, subject: str, pos: int, at: Optional[int] = None
    ) -> Outcome:
        at = self._now(at)
        subj = self.state["subjects"].get(subject, {})
        frontier = int(subj.get("forgotten_through", -1))
        if frontier >= 0 and pos <= frontier:
            return Outcome.success(
                "event_forgotten",
                f"{subject}#{pos} 已在 forget through={frontier} 中释放保留，"
                "注册中心不再保存其确切定义",
                subject=subject,
                pos=pos,
                retained=False,
                forgotten=True,
                forgotten_through=frontier,
            )

        event = None
        for candidate in self.state["events"].get(subject, []):
            if candidate["pos"] == pos:
                event = candidate
                break
        if event is None:
            return Outcome.failure(
                "event_not_found",
                f"没有找到历史事件 {subject}#{pos}（也可能从未发布）",
                {"subject": subject, "pos": pos, "retained": False},
            )

        grant = self.state["grants"].get(event["grant"])
        if grant is None:  # 理论上不会发生：grant 不可删除
            return Outcome.failure(
                "grant_not_found",
                f"事件引用的凭据 {event['grant']} 不存在",
                {"subject": subject, "pos": pos},
            )

        missing = self.grant_missing_triples(grant)
        definitions: Dict[str, Any] = {}
        if not missing:
            root_fam = family_key(grant["root"][0], grant["root"][1])
            body_errors = validate_body(
                event["body"], root_fam, grant["pins"], self.state["definitions"]
            )
            for fam, rev in grant["pins"].items():
                definition = active_definition(self.state["definitions"], fam, rev)
                if definition is not None:
                    owner, name = fam.split("/", 1)
                    definitions[triple_key(owner, name, rev)] = definition
            verified = not body_errors
        else:
            body_errors = []
            verified = False

        return Outcome(
            True,
            "history_verified" if verified else "history_incomplete",
            (
                f"历史事件 {subject}#{pos} 引用凭据 {grant['id']}："
                + (
                    "body 可由固定组合解释，确切定义可取回"
                    if verified
                    else "凭据解析不完整，无法完成历史校验："
                    + ", ".join(m["triple"] for m in missing)
                )
            ),
            {
                "subject": subject,
                "pos": pos,
                "retained": True,
                "verified": verified,
                "published_at": event["at"],
                "body": event["body"],
                "grant": grant["id"],
                "grant_status": grant["status"],
                "pins": dict(sorted(grant["pins"].items())),
                "complete": not missing,
                "missing": missing,
                "body_errors": body_errors,
                "definitions": definitions,
            },
        )

    def inspect_subject(self, subject: str, at: Optional[int] = None) -> Outcome:
        at = self._now(at)
        subj = self.state["subjects"].get(subject)
        events = self.state["events"].get(subject, [])
        frontier = int((subj or {}).get("forgotten_through", -1))
        protected = list((subj or {}).get("protected", []))
        positions = [
            {
                "pos": event["pos"],
                "grant": event["grant"],
                "at": event["at"],
                "retained": not (frontier >= 0 and event["pos"] <= frontier),
            }
            for event in events
        ]
        frontier_text = "尚未 forget" if frontier < 0 else str(frontier)
        return Outcome.success(
            "subject_overview",
            f"主题 {subject}：保护 {len(protected)} 份契约，"
            f"保留水位 {frontier_text}，现存事件位置 {[p['pos'] for p in positions]}",
            subject=subject,
            protected=protected,
            forgotten_through=frontier,
            positions=positions,
        )

    def inspect(self, record: Dict[str, Any], at: Optional[int] = None) -> Outcome:
        at = self._now(at)
        if record.get("grant") is not None:
            return self.inspect_grant(str(record["grant"]), at=at)
        subject = record.get("subject")
        if subject is None:
            raise RegistryError(
                "invalid_inspect", "inspect 需要 grant，或 subject(+pos)"
            )
        if record.get("pos") is not None:
            pos = require_nonneg_int(record.get("pos"), "pos")
            return self.inspect_position(str(subject), pos, at=at)
        return self.inspect_subject(str(subject), at=at)

    # --------------------------------------------------------------- restart

    def overview(self, at: Optional[int] = None) -> Outcome:
        """维护者总览：全部定义状态、全部凭据固定组合、主题承诺与水位。"""
        at = self._now(at)
        definitions = []
        for key, entry in sorted(self.state["definitions"].items()):
            definitions.append(
                {
                    "coordinate": key,
                    "owner": entry["owner"],
                    "name": entry["name"],
                    "rev": entry["rev"],
                    "status": entry.get("status"),
                    "digest": entry.get("digest"),
                    "lineage_problem_count": len(entry.get("lineage_errors", [])),
                }
            )
        grants = [
            self.grant_summary(grant, at=at)
            for grant in sorted(
                self.state["grants"].values(), key=lambda g: g["issued_at"]
            )
        ]
        subjects = {}
        subject_names = set(self.state["subjects"]) | set(self.state["events"])
        for name in sorted(subject_names):
            subj = self.state["subjects"].get(name, {})
            subjects[name] = {
                "protected": list(subj.get("protected", [])),
                "forgotten_through": subj.get("forgotten_through", -1),
                "retained_event_count": len(self.state["events"].get(name, [])),
            }
        return Outcome.success(
            "overview",
            (
                f"{len(definitions)} 个定义修订，{len(grants)} 份签发凭据，"
                f"{len(subjects)} 个主题"
            ),
            definitions=definitions,
            grants=grants,
            subjects=subjects,
        )

    def restart(self, record: Optional[Dict[str, Any]] = None, at: Optional[int] = None) -> Outcome:
        self.store.reload()
        counts = {
            "definitions": len(self.state["definitions"]),
            "grants": len(self.state["grants"]),
            "subjects": len(self.state["subjects"]),
            "events": sum(len(v) for v in self.state["events"].values()),
        }
        return Outcome.success(
            "restarted", "注册服务已从持久化状态重启，签发固定组合与历史均在", **counts
        )


# ---------------------------------------------------------------------------
# 记录解析小工具
# ---------------------------------------------------------------------------

def _normalize_or_raise(record: Any) -> Dict[str, Any]:
    # 延迟导入避免模块环。
    from .model import normalize_definition

    return normalize_definition(record)


def _require_subject(record: Dict[str, Any]) -> str:
    subject = record.get("subject")
    if not isinstance(subject, str) or not subject:
        raise RegistryError("invalid_subject", "record.subject 必须是非空字符串")
    return subject


def _require_grant_id(record: Dict[str, Any]) -> str:
    grant_id = record.get("grant")
    if not isinstance(grant_id, str) or not grant_id:
        raise RegistryError("invalid_grant", "record.grant 必须是非空字符串名")
    return grant_id
