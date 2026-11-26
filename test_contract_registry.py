"""契约注册中心的完整行为测试。

运行：``python3 -m unittest discover -v``
覆盖：示例演练、结构解析（交集/循环/缺引用/命名空间）、前向兼容、
字段世系、body 解释、凭据生命周期、清理保留约束、hard 丢失与持久化。
"""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from contract_registry import Registry, run_scenario_file
from contract_registry.cli import main as cli_main

ROOT = Path(__file__).parent
EXAMPLES = ROOT / "examples"


def open_registry() -> tuple[Registry, tempfile.TemporaryDirectory]:
    tmp = tempfile.TemporaryDirectory()
    return Registry.open(tmp.name), tmp


def def_enum(owner, name, rev, symbols):
    return {
        "owner": owner,
        "name": name,
        "rev": rev,
        "kind": "enum",
        "symbols": symbols,
        "refs": [],
    }


def def_record(owner, name, rev, fields, refs=None):
    return {
        "owner": owner,
        "name": name,
        "rev": rev,
        "kind": "record",
        "fields": fields,
        "refs": refs or [],
    }


def f(field_id, type_text, required=True, name=None):
    field = {"id": field_id, "type": type_text, "required": required}
    if name:
        field["name"] = name
    return field


def outcomes_by_kind(report, kind):
    return [r for r in report["results"] if r["kind"] == kind]


class ProvidedScenarioTests(unittest.TestCase):
    def run_example(self, filename):
        tmp = tempfile.mkdtemp()
        return run_scenario_file(EXAMPLES / filename, store_dir=tmp)

    def test_upgrade_scenario_pins_compatible_revision(self):
        report = self.run_example("shared-definition-upgrade-vs-compatibility.jsonl")
        rows = report["results"]

        old = next(r for r in rows if r["kind"] == "propose" and r.get("grant") == "old")
        fits = next(r for r in rows if r["kind"] == "propose" and r.get("grant") == "fits")
        blocked = next(
            r for r in rows if r["kind"] == "propose" and not r["ok"]
        )

        self.assertEqual(old["code"], "grant_issued")
        self.assertEqual(old["pins"], {"base/Mode": 1, "sim/Pose": 1})

        # 区间 [1,2] 下注册中心主动选择仍满足旧读者的 Mode#1，而不是最新 #2。
        self.assertEqual(fits["code"], "grant_issued")
        self.assertEqual(fits["pins"]["base/Mode"], 1)
        self.assertEqual(fits["pins"]["sim/Pose"], 2)
        # 试算报告保留了“最新组合不合格”的候选路线。
        self.assertGreaterEqual(fits["solutions_evaluated"], 1)

        self.assertEqual(blocked["code"], "compatibility_failed")
        failure = blocked["compat_failures"][0]
        self.assertEqual(failure["code"], "enum_out_of_range")
        self.assertEqual(failure["dependency"], "base/Mode")
        self.assertIn("idle", failure["unknown_symbols"])
        self.assertTrue(failure["path"])

        inspect_grant = next(r for r in rows if r["kind"] == "inspect" and r.get("grant") == "fits")
        self.assertTrue(inspect_grant["complete"])
        self.assertEqual(inspect_grant["pins"]["base/Mode"], 1)

        inspect_event = next(r for r in rows if r["kind"] == "inspect" and r.get("pos") == 1)
        self.assertEqual(inspect_event["code"], "history_verified")
        self.assertTrue(inspect_event["verified"])
        self.assertIn("base/Mode#1", inspect_event["definitions"])

    def test_diamond_conflict_and_history_hold_release(self):
        report = self.run_example("dependency-diamond-and-historical-pin.jsonl")
        rows = report["results"]

        conflict = next(r for r in rows if r["kind"] == "propose" and not r["ok"])
        self.assertEqual(conflict["code"], "interval_intersection_empty")
        paths_text = json.dumps(conflict["constraints"], ensure_ascii=False)
        self.assertIn("a/A#1", paths_text)
        self.assertIn("b/B#1", paths_text)
        self.assertEqual(len(conflict["constraints"]), 2)

        blocked_remove = next(r for r in rows if r["kind"] == "remove" and not r["ok"])
        self.assertEqual(blocked_remove["code"], "remove_blocked")
        self.assertEqual(len(blocked_remove["retained_events"]), 1)
        self.assertEqual(blocked_remove["retained_events"][0]["subject"], "a")

        verified = next(r for r in rows if r["code"] == "history_verified")
        self.assertTrue(verified["verified"])

        removed = next(r for r in rows if r["kind"] == "remove" and r["code"] == "removed")
        self.assertTrue(removed["ok"])

    def test_every_example_report_is_json_serializable(self):
        for path in sorted(EXAMPLES.glob("*.jsonl")):
            report = self.run_example(path.name)
            json.dumps(report, ensure_ascii=False)  # 不抛异常即可


class ResolutionTests(unittest.TestCase):
    def setUp(self):
        self.reg, self.tmp = open_registry()

    def tearDown(self):
        self.tmp.cleanup()

    def test_exact_revision_and_transitive_closure(self):
        reg = self.reg
        reg.definition(def_enum("base", "M", 1, ["a"]), at=0)
        reg.definition(
            def_record("mid", "R", 1, [f(1, "base/M")],
                        [{"owner": "base", "name": "M", "lo": 1, "hi": 1}]),
            at=1,
        )
        out = reg.propose(
            {"subject": "s", "root": ["mid", "R", 1], "grant": "g", "until": 9},
            at=2,
        )
        self.assertTrue(out.ok, out.message)
        self.assertEqual(out.data["pins"], {"mid/R": 1, "base/M": 1})

    def test_diamond_empty_intersection_reports_both_paths(self):
        reg = self.reg
        reg.definition(def_enum("base", "M", 1, ["a"]), at=0)
        reg.definition(def_enum("base", "M", 2, ["a", "b"]), at=0)
        reg.definition(
            def_record("a", "A", 1, [f(1, "base/M")],
                        [{"owner": "base", "name": "M", "lo": 1, "hi": 1}]), at=1)
        reg.definition(
            def_record("b", "B", 1, [f(1, "base/M")],
                        [{"owner": "base", "name": "M", "lo": 2, "hi": 2}]), at=1)
        reg.definition(
            def_record("sim", "P", 1, [f(1, "a/A"), f(2, "b/B")], [
                {"owner": "a", "name": "A", "lo": 1, "hi": 1},
                {"owner": "b", "name": "B", "lo": 1, "hi": 1},
            ]), at=2)
        out = reg.propose(
            {"subject": "p", "root": ["sim", "P", 1], "grant": "x", "until": 9}, at=3
        )
        self.assertFalse(out.ok)
        self.assertEqual(out.code, "interval_intersection_empty")
        chain = out.data["message"]
        self.assertIn("a/A#1", chain)
        self.assertIn("b/B#1", chain)

    def test_missing_reference_reports_path(self):
        reg = self.reg
        reg.definition(
            def_record("m", "H", 1, [f(1, "ghost/G")],
                        [{"owner": "ghost", "name": "G", "lo": 1, "hi": 2}]), at=0)
        out = reg.plan({"subject": "s", "root": ["m", "H", 1]}, at=1)
        self.assertEqual(out.code, "missing_reference")
        self.assertEqual(out.data["target"], "ghost/G")
        self.assertIn("m/H#1", out.data["message"])

    def test_field_type_without_ref_interval_is_missing_reference(self):
        reg = self.reg
        reg.definition(
            def_record("m", "H", 1, [f(1, "ext/E")], refs=[]), at=0)
        out = reg.plan({"subject": "s", "root": ["m", "H", 1]}, at=1)
        self.assertEqual(out.code, "missing_reference")
        self.assertEqual(out.data["reason"], "field_type_without_ref")
        self.assertEqual(out.data["target"], "ext/E")

    def test_cycle_reports_loop_path(self):
        reg = self.reg
        reg.definition(
            def_record("c", "A", 1, [f(1, "c/B")],
                        [{"owner": "c", "name": "B", "lo": 1, "hi": 1}]), at=0)
        reg.definition(
            def_record("c", "B", 1, [f(1, "c/A")],
                        [{"owner": "c", "name": "A", "lo": 1, "hi": 1}]), at=1)
        out = reg.plan({"subject": "s", "root": ["c", "A", 1]}, at=2)
        self.assertEqual(out.code, "cycle_detected")
        self.assertEqual(out.data["cycle_families"], ["c/A", "c/B", "c/A"])
        self.assertEqual(out.data["cycle"], ["c/A#1", "c/B#1", "c/A#1"])

    def test_speculative_high_rev_is_repinned_by_later_path(self):
        reg = self.reg
        reg.definition(def_enum("x", "X", 1, ["a"]), at=0)
        reg.definition(def_enum("x", "X", 2, ["a", "b"]), at=0)
        reg.definition(
            def_record("y", "Y", 1, [f(1, "x/X")],
                        [{"owner": "x", "name": "X", "lo": 1, "hi": 1}]), at=1)
        reg.definition(
            def_record("z", "R", 1, [f(1, "x/X"), f(2, "y/Y")], [
                {"owner": "x", "name": "X", "lo": 1, "hi": 2},
                {"owner": "y", "name": "Y", "lo": 1, "hi": 1},
            ]), at=2)
        out = reg.plan({"subject": "s", "root": ["z", "R", 1]}, at=3)
        self.assertTrue(out.ok, out.message)
        # 先尝试 X#2，被 Y#1 的精确 [1,1] 约束收窄后回溯到 X#1。
        self.assertEqual(out.data["pins"]["x/X"], 1)

    def test_same_name_different_owner_do_not_collide(self):
        reg = self.reg
        reg.definition(def_enum("base", "Mode", 1, ["run"]), at=0)
        reg.definition(def_enum("vendor", "Mode", 1, ["fast"]), at=0)
        reg.definition(
            def_record("t", "R", 1, [f(1, "base/Mode"), f(2, "vendor/Mode")], [
                {"owner": "base", "name": "Mode", "lo": 1, "hi": 1},
                {"owner": "vendor", "name": "Mode", "lo": 1, "hi": 1},
            ]), at=1)
        out = reg.propose(
            {"subject": "r", "root": ["t", "R", 1], "grant": "g", "until": 9}, at=2
        )
        self.assertTrue(out.ok, out.message)
        self.assertEqual(out.data["pins"]["base/Mode"], 1)
        self.assertEqual(out.data["pins"]["vendor/Mode"], 1)
        pub = reg.publish(
            {"subject": "r", "pos": 1, "grant": "g",
             "body": {"1": "run", "2": "fast"}}, at=3)
        self.assertTrue(pub.ok, pub.message)


class ImmutabilityTests(unittest.TestCase):
    def setUp(self):
        self.reg, self.tmp = open_registry()

    def tearDown(self):
        self.tmp.cleanup()

    def test_same_revision_different_content_is_rejected(self):
        reg = self.reg
        first = reg.definition(def_record("o", "T", 1, [f(1, "str")]), at=0)
        self.assertTrue(first.ok)
        clash = reg.definition(def_record("o", "T", 1, [f(1, "int")]), at=1)
        self.assertFalse(clash.ok)
        self.assertEqual(clash.code, "revision_conflict")
        # 原内容没有被覆盖。
        stored = reg.state["definitions"]["o/T#1"]["definition"]
        self.assertEqual(stored["fields"][0]["type"], "str")

    def test_later_shared_revision_does_not_change_issued_grant(self):
        reg = self.reg
        reg.definition(def_enum("b", "M", 1, ["x"]), at=0)
        reg.definition(
            def_record("s", "R", 1, [f(1, "b/M")],
                        [{"owner": "b", "name": "M", "lo": 1, "hi": 2}]), at=1)
        g1 = reg.propose(
            {"subject": "r", "root": ["s", "R", 1], "grant": "g1", "until": 9}, at=2)
        self.assertEqual(g1.data["pins"]["b/M"], 1)

        reg.definition(def_enum("b", "M", 2, ["x", "y"]), at=3)
        inspect1 = reg.inspect_grant("g1", at=4)
        self.assertEqual(inspect1.data["pins"]["b/M"], 1)
        self.assertEqual(
            inspect1.data["definitions"]["b/M#1"]["symbols"], ["x"]
        )

    def test_repropose_same_root_rechecks_and_falls_back_to_compatible_rev(self):
        reg = self.reg
        reg.definition(def_enum("b", "M", 1, ["x"]), at=0)
        reg.definition(
            def_record("s", "R", 1, [f(1, "b/M")],
                        [{"owner": "b", "name": "M", "lo": 1, "hi": 2}]), at=1)
        reg.propose(
            {"subject": "r", "root": ["s", "R", 1], "grant": "g1", "until": 50}, at=2)
        reg.protect({"subject": "r", "grant": "g1"}, at=3)
        reg.definition(def_enum("b", "M", 2, ["x", "y"]), at=4)

        # 根定义三元组完全没变，但必须重新解析+核对，不能直接判兼容。
        trial = reg.plan({"subject": "r", "root": ["s", "R", 1]}, at=5)
        self.assertTrue(trial.ok, trial.message)
        self.assertEqual(trial.data["pins"]["b/M"], 1)
        self.assertGreaterEqual(trial.data["solutions_evaluated"], 2)
        bad_newest = trial.data["attempts"][0]
        self.assertFalse(bad_newest["acceptable"])
        self.assertIn(
            "enum_out_of_range",
            bad_newest["promise_checks"][0]["failure_codes"],
        )

        g2 = reg.propose(
            {"subject": "r", "root": ["s", "R", 1], "grant": "g2", "until": 50}, at=5)
        self.assertTrue(g2.ok)
        self.assertEqual(g2.data["pins"]["b/M"], 1)
        # 原凭据仍是原结果。
        self.assertEqual(reg.inspect_grant("g1", at=5).data["pins"]["b/M"], 1)


class CompatibilityTests(unittest.TestCase):
    def setUp(self):
        self.reg, self.tmp = open_registry()
        reg = self.reg
        reg.definition(def_enum("b", "M", 1, ["x"]), at=0)
        reg.definition(
            def_record("s", "E", 1, [f(1, "b/M", required=True)],
                        [{"owner": "b", "name": "M", "lo": 1, "hi": 1}]), at=1)
        reg.propose(
            {"subject": "e", "root": ["s", "E", 1], "grant": "old", "until": 100}, at=2)
        reg.protect({"subject": "e", "grant": "old"}, at=3)

    def tearDown(self):
        self.tmp.cleanup()

    def propose_v2(self, fields, refs, grant="new"):
        self.reg.definition(def_record("s", "E", 2, fields, refs), at=4)
        return self.reg.propose(
            {"subject": "e", "root": ["s", "E", 2], "grant": grant, "until": 100}, at=5)

    def test_dropped_required_field_fails_with_dependency(self):
        out = self.propose_v2([f(2, "str")], [])
        self.assertEqual(out.code, "compatibility_failed")
        failure = out.data["compat_failures"][0]
        self.assertEqual(failure["code"], "required_field_missing")
        self.assertEqual(failure["field_id"], 1)
        self.assertEqual(failure["dependency"], "s/E")

    def test_required_downgraded_to_optional_fails(self):
        out = self.propose_v2([f(1, "b/M", required=False)], [
            {"owner": "b", "name": "M", "lo": 1, "hi": 1}])
        codes = [x["code"] for x in out.data["compat_failures"]]
        self.assertIn("required_field_may_be_omitted", codes)

    def test_enum_extension_fails_at_shared_dependency(self):
        self.reg.definition(def_enum("b", "M", 2, ["x", "y"]), at=4)
        out = self.propose_v2(
            [f(1, "b/M")],
            [{"owner": "b", "name": "M", "lo": 2, "hi": 2}],
        )
        self.assertEqual(out.code, "compatibility_failed")
        failure = next(
            x for x in out.data["compat_failures"] if x["code"] == "enum_out_of_range"
        )
        self.assertEqual(failure["dependency"], "b/M")
        self.assertEqual(failure["unknown_symbols"], ["y"])

    def test_field_type_change_is_uninterpretable(self):
        out = self.propose_v2([f(1, "int")], [])
        codes = [x["code"] for x in out.data["compat_failures"]]
        self.assertIn("field_type_changed", codes)

    def test_adding_optional_field_is_compatible(self):
        out = self.propose_v2(
            [f(1, "b/M"), f(7, "str", required=False)],
            [{"owner": "b", "name": "M", "lo": 1, "hi": 1}],
        )
        self.assertTrue(out.ok, out.message)

    def test_renaming_field_keeps_id_identity_and_compatibility(self):
        # 编号 1 与类型不变，只改展示名：名称可变，兼容且无世系问题。
        self.reg.definition(
            def_record("s", "E", 2, [
                f(1, "b/M", name="a-brand-new-name"),
            ], [{"owner": "b", "name": "M", "lo": 1, "hi": 1}]),
            at=4,
        )
        lineage = self.reg.state["definitions"]["s/E#2"].get("lineage_errors")
        self.assertEqual(lineage, [])
        out = self.reg.propose(
            {"subject": "e", "root": ["s", "E", 2], "grant": "renamed", "until": 100},
            at=5,
        )
        self.assertTrue(out.ok, out.message)

    def test_nested_shared_record_type_change_attributes_dependency(self):
        reg = self.reg
        reg.definition(def_record("n", "Addr", 1, [f(1, "str")]), at=0)
        reg.definition(def_record("n", "Addr", 2, [f(1, "int")]), at=0)
        reg.definition(
            def_record("n", "Visit", 1, [f(1, "n/Addr")],
                        [{"owner": "n", "name": "Addr", "lo": 1, "hi": 1}]), at=1)
        reg.definition(
            def_record("n", "Visit", 2, [f(1, "n/Addr")],
                        [{"owner": "n", "name": "Addr", "lo": 2, "hi": 2}]), at=2)
        first = reg.propose(
            {"subject": "v", "root": ["n", "Visit", 1], "grant": "v1", "until": 99}, at=3)
        self.assertTrue(first.ok, first.message)
        reg.protect({"subject": "v", "grant": "v1"}, at=4)
        out = reg.propose(
            {"subject": "v", "root": ["n", "Visit", 2], "grant": "v2", "until": 99}, at=5)
        self.assertEqual(out.code, "compatibility_failed")
        change = next(
            x for x in out.data["compat_failures"] if x["code"] == "field_type_changed"
        )
        # 失败定位在真正失配的共享记录依赖 n/Addr，且路径穿过 n/Visit 字段 1。
        self.assertEqual(change["dependency"], "n/Addr")
        self.assertTrue(any("n/Visit#2" in seg for seg in change["path"]))
        self.assertIn("field#1", change["path"])

    def test_position_zero_is_accepted(self):
        self.reg.definition(def_record("z", "Z", 1, [f(1, "str")]), at=0)
        self.reg.propose(
            {"subject": "z", "root": ["z", "Z", 1], "grant": "gz", "until": 9}, at=1)
        out = self.reg.publish(
            {"subject": "z", "pos": 0, "grant": "gz", "body": {"1": "x"}}, at=2)
        self.assertTrue(out.ok, out.message)
        view = self.reg.inspect_position("z", 0, at=3)
        self.assertTrue(view.data["verified"])

    def test_multiple_protected_grants_intersect(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        reg = Registry.open(tmp.name)
        # 两份早已上线、修订选择不同的同根契约，都先于保护动作签发。
        reg.definition(def_enum("b", "M", 1, ["x"]), at=0)
        reg.definition(def_enum("b", "M", 2, ["x", "y"]), at=0)
        reg.definition(
            def_record("s", "Evt", 1, [f(1, "b/M")],
                        [{"owner": "b", "name": "M", "lo": 1, "hi": 1}]), at=1)
        reg.definition(
            def_record("s", "Evt", 2, [f(1, "b/M")],
                        [{"owner": "b", "name": "M", "lo": 2, "hi": 2}]), at=2)
        low = reg.propose(
            {"subject": "e", "root": ["s", "Evt", 1], "grant": "old", "until": 100}, at=3)
        self.assertTrue(low.ok, low.message)
        wide = reg.propose(
            {"subject": "e", "root": ["s", "Evt", 2], "grant": "wide", "until": 100},
            at=4,
        )
        self.assertTrue(wide.ok, wide.message)
        reg.protect({"subject": "e", "grant": "old"}, at=5)
        reg.protect({"subject": "e", "grant": "wide"}, at=6)

        reg.definition(def_enum("b", "M", 3, ["x", "y", "z"]), at=7)
        reg.definition(
            def_record("s", "Evt", 3, [f(1, "b/M")],
                        [{"owner": "b", "name": "M", "lo": 1, "hi": 3}]), at=8)
        trial = reg.plan({"subject": "e", "root": ["s", "Evt", 3]}, at=9)
        self.assertTrue(trial.ok, trial.message)
        # 同时被 x-only 的 old 与 x/y 的 wide 约束，交集选择 M#1。
        self.assertEqual(trial.data["pins"]["b/M"], 1)

        reg.definition(
            def_record("s", "Evt", 4, [f(1, "b/M")],
                        [{"owner": "b", "name": "M", "lo": 3, "hi": 3}]), at=10)
        blocked = reg.plan({"subject": "e", "root": ["s", "Evt", 4]}, at=11)
        self.assertEqual(blocked.code, "compatibility_failed")
        # attempts[0] 的 promise_checks 带每个 grant 的代号。
        top_attempt = blocked.data["attempts"][0]
        bad_grants = set()
        for check in top_attempt["promise_checks"]:
            if not check["ok"]:
                bad_grants.add(check["grant"])
        self.assertEqual(bad_grants, {"old", "wide"})


class LineageTests(unittest.TestCase):
    def setUp(self):
        self.reg, self.tmp = open_registry()

    def tearDown(self):
        self.tmp.cleanup()

    def test_changed_meaning_and_reused_tombstoned_id_block_issuance(self):
        reg = self.reg
        reg.definition(def_record("w", "W", 1, [f(1, "str")]), at=0)
        reg.definition(def_record("w", "W", 2, [f(2, "str")]), at=1)  # 删 1
        third = reg.definition(
            def_record("w", "W", 3, [f(1, "int")]), at=2
        )
        self.assertEqual(third.code, "lineage_findings")
        codes = {p["code"] for p in third.data["lineage_errors"]}
        self.assertIn("field_meaning_changed", codes)
        self.assertIn("field_id_reused_after_delete", codes)

        out = reg.propose(
            {"subject": "w", "root": ["w", "W", 3], "grant": "bad", "until": 9}, at=3
        )
        self.assertEqual(out.code, "lineage_violation")
        self.assertTrue(out.data["lineage_errors"])

        # 从未复用编号的 rev2 仍可正常签发。
        ok = reg.propose(
            {"subject": "w2", "root": ["w", "W", 2], "grant": "good", "until": 9}, at=3
        )
        self.assertTrue(ok.ok, ok.message)


class BodyValidationTests(unittest.TestCase):
    def setUp(self):
        self.reg, self.tmp = open_registry()
        reg = self.reg
        reg.definition(def_enum("b", "M", 1, ["a", "b"]), at=0)
        reg.definition(
            def_record(
                "e", "E", 1,
                [f(1, "int"), f(2, "b/M"), f(3, "bool", required=False),
                 f(4, "str", required=False)],
                [{"owner": "b", "name": "M", "lo": 1, "hi": 1}],
            ),
            at=1,
        )
        reg.propose(
            {"subject": "e", "root": ["e", "E", 1], "grant": "g", "until": 100}, at=2)

    def tearDown(self):
        self.tmp.cleanup()

    def publish(self, body, pos=1):
        return self.reg.publish(
            {"subject": "e", "pos": pos, "grant": "g", "body": body}, at=3
        )

    def test_valid_body(self):
        self.assertTrue(self.publish({"1": 7, "2": "a", "3": True}).ok)

    def test_int_field_rejects_bool(self):
        out = self.publish({"1": True, "2": "a"})
        self.assertEqual(out.code, "body_invalid")
        self.assertIn("$.1", out.data["body_errors"][0]["path"])

    def test_missing_required_enum_field(self):
        out = self.publish({"1": 1})
        codes = [e["code"] for e in out.data["body_errors"]]
        self.assertIn("missing_required_field", codes)

    def test_enum_out_of_range(self):
        out = self.publish({"1": 1, "2": "zzz"})
        self.assertTrue(
            any(e["code"] == "enum_value_out_of_range" for e in out.data["body_errors"])
        )

    def test_unknown_field_id_rejected(self):
        out = self.publish({"1": 1, "2": "a", "99": "x"})
        self.assertTrue(
            any(e["code"] == "unknown_field" for e in out.data["body_errors"])
        )

    def test_nested_record_validation(self):
        reg = self.reg
        reg.definition(
            def_record("n", "Inner", 1, [f(1, "str")]), at=4)
        reg.definition(
            def_record("n", "Outer", 1, [f(1, "n/Inner")],
                        [{"owner": "n", "name": "Inner", "lo": 1, "hi": 1}]), at=5)
        reg.propose(
            {"subject": "n", "root": ["n", "Outer", 1], "grant": "ng", "until": 100},
            at=6)
        ok = reg.publish(
            {"subject": "n", "pos": 1, "grant": "ng", "body": {"1": {"1": "hi"}}}, at=7)
        self.assertTrue(ok.ok, ok.message)
        bad = reg.publish(
            {"subject": "n", "pos": 2, "grant": "ng", "body": {"1": {"1": 5}}}, at=7)
        self.assertEqual(bad.code, "body_invalid")
        self.assertIn("$.1.1", bad.data["body_errors"][0]["path"])


class GrantLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.reg, self.tmp = open_registry()
        self.reg.definition(def_record("o", "T", 1, [f(1, "str")]), at=0)
        self.reg.propose(
            {"subject": "s", "root": ["o", "T", 1], "grant": "g", "until": 10}, at=1)

    def tearDown(self):
        self.tmp.cleanup()

    def test_deadline_is_inclusive_then_expires(self):
        at_deadline = self.reg.publish(
            {"subject": "s", "pos": 1, "grant": "g", "body": {"1": "a"}}, at=10)
        self.assertTrue(at_deadline.ok)
        expired = self.reg.publish(
            {"subject": "s", "pos": 2, "grant": "g", "body": {"1": "b"}}, at=11)
        self.assertEqual(expired.code, "grant_expired")

    def test_cancel_blocks_new_publishes_but_keeps_history(self):
        self.reg.publish(
            {"subject": "s", "pos": 1, "grant": "g", "body": {"1": "a"}}, at=2)
        cancelled = self.reg.cancel({"grant": "g"}, at=3)
        self.assertEqual(cancelled.code, "cancelled")
        blocked = self.reg.publish(
            {"subject": "s", "pos": 2, "grant": "g", "body": {"1": "b"}}, at=4)
        self.assertEqual(blocked.code, "grant_cancelled")
        inspect = self.reg.inspect_position("s", 1, at=5)
        self.assertTrue(inspect.data["verified"])

    def test_position_conflict_and_idempotent_replay(self):
        body = {"1": "a"}
        self.reg.publish({"subject": "s", "pos": 1, "grant": "g", "body": body}, at=2)
        same = self.reg.publish(
            {"subject": "s", "pos": 1, "grant": "g", "body": body}, at=3)
        self.assertEqual(same.code, "publish_duplicate")
        clash = self.reg.publish(
            {"subject": "s", "pos": 1, "grant": "g", "body": {"1": "different"}}, at=3)
        self.assertEqual(clash.code, "position_conflict")


class RemovalAndRetentionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store_dir = self.tmp.name
        self.reg = Registry.open(self.store_dir)
        self.reg.definition(def_record("o", "T", 1, [f(1, "str")]), at=0)

    def tearDown(self):
        self.tmp.cleanup()

    def test_active_grant_blocks_soft_remove(self):
        self.reg.propose(
            {"subject": "s", "root": ["o", "T", 1], "grant": "g", "until": 50}, at=1)
        out = self.reg.remove({"owner": "o", "name": "T", "rev": 1, "hard": False}, at=2)
        self.assertEqual(out.code, "remove_blocked")
        self.assertEqual(len(out.data["active_grants"]), 1)

    def test_cancelled_grant_without_history_can_be_cleaned(self):
        self.reg.propose(
            {"subject": "s", "root": ["o", "T", 1], "grant": "g", "until": 50}, at=1)
        self.reg.cancel({"grant": "g"}, at=2)
        out = self.reg.remove({"owner": "o", "name": "T", "rev": 1, "hard": False}, at=3)
        self.assertEqual(out.code, "removed")

    def test_expired_grant_without_history_does_not_hold(self):
        self.reg.propose(
            {"subject": "s", "root": ["o", "T", 1], "grant": "g", "until": 5}, at=1)
        out = self.reg.remove({"owner": "o", "name": "T", "rev": 1, "hard": False}, at=6)
        self.assertEqual(out.code, "removed")

    def test_protected_promise_is_inventoried_and_fails_closed_after_cleanup(self):
        # until=5：清理时刻 at=9 时签发已过期，且没有历史事件。按规范的两类
        # 占用（有效签发 + 保留历史）都为空，可以清理；但保护承诺必须被盘点。
        self.reg.propose(
            {"subject": "s", "root": ["o", "T", 1], "grant": "g", "until": 5}, at=1)
        self.reg.protect({"subject": "s", "grant": "g"}, at=2)
        out = self.reg.remove({"owner": "o", "name": "T", "rev": 1, "hard": False}, at=9)
        self.assertEqual(out.code, "removed")
        self.assertEqual(
            out.data["protected_promises"], [{"subject": "s", "grant": "g"}]
        )
        self.assertTrue(out.data["protected_promise_warning"])

        # 根自身已清理：试算在结构解析阶段指出根缺失，凭据检查显示不完整。
        trial = self.reg.plan({"subject": "s", "root": ["o", "T", 1]}, at=10)
        self.assertEqual(trial.code, "missing_reference")
        grant_view = self.reg.inspect_grant("g", at=10)
        self.assertEqual(grant_view.code, "grant_incomplete")

    def test_protected_missing_dependency_blocks_even_when_new_root_resolves(self):
        reg = self.reg
        reg.definition(def_enum("b", "M", 1, ["x"]), at=0)
        reg.definition(def_enum("b", "M", 2, ["x", "y"]), at=0)
        reg.definition(
            def_record("s", "Old", 1, [f(1, "b/M")],
                        [{"owner": "b", "name": "M", "lo": 1, "hi": 1}]), at=1)
        reg.definition(
            def_record("s", "New", 1, [f(1, "b/M")],
                        [{"owner": "b", "name": "M", "lo": 1, "hi": 2}]), at=2)
        reg.propose(
            {"subject": "e", "root": ["s", "Old", 1], "grant": "old", "until": 5}, at=3)
        reg.protect({"subject": "e", "grant": "old"}, at=4)
        # 过期且无历史：M#1 可被普通清理，保护关系被盘点但不阻断。
        removed = reg.remove(
            {"owner": "b", "name": "M", "rev": 1, "hard": False}, at=9)
        self.assertEqual(removed.code, "removed")
        # 新根仍可结构解析到 M#2，但旧承诺固定的 M#1 已不可取 -> 失败关闭。
        trial = reg.plan({"subject": "e", "root": ["s", "New", 1]}, at=10)
        self.assertEqual(trial.code, "protected_contract_incomplete")
        self.assertEqual(trial.data["protected_grant"], "old")
        self.assertEqual(trial.data["missing"][0]["triple"], "b/M#1")

    def test_forget_releases_history_hold(self):
        self.reg.propose(
            {"subject": "s", "root": ["o", "T", 1], "grant": "g", "until": 50}, at=1)
        self.reg.publish(
            {"subject": "s", "pos": 7, "grant": "g", "body": {"1": "a"}}, at=2)
        self.reg.cancel({"grant": "g"}, at=3)
        blocked = self.reg.remove(
            {"owner": "o", "name": "T", "rev": 1, "hard": False}, at=4)
        self.assertEqual(blocked.code, "remove_blocked")
        self.assertEqual(blocked.data["retained_events"][0]["pos"], 7)

        self.reg.forget({"subject": "s", "through": 7}, at=5)
        inspect = self.reg.inspect_position("s", 7, at=6)
        self.assertEqual(inspect.code, "event_forgotten")
        self.assertFalse(inspect.data["retained"])

        removed = self.reg.remove(
            {"owner": "o", "name": "T", "rev": 1, "hard": False}, at=6)
        self.assertEqual(removed.code, "removed")

    def test_hard_remove_attributes_incomplete_grant(self):
        self.reg.propose(
            {"subject": "s", "root": ["o", "T", 1], "grant": "g", "until": 50}, at=1)
        self.reg.publish(
            {"subject": "s", "pos": 1, "grant": "g", "body": {"1": "a"}}, at=2)
        hard = self.reg.remove(
            {"owner": "o", "name": "T", "rev": 1, "hard": True}, at=3)
        self.assertEqual(hard.code, "hard_removed_marked_lost")
        self.assertEqual(hard.data["incomplete_grants"], ["g"])

        grant_view = self.reg.inspect_grant("g", at=4)
        self.assertEqual(grant_view.code, "grant_incomplete")
        self.assertFalse(grant_view.data["complete"])
        self.assertEqual(grant_view.data["missing"][0]["triple"], "o/T#1")

        history = self.reg.inspect_position("s", 1, at=4)
        self.assertEqual(history.code, "history_incomplete")
        self.assertFalse(history.data["verified"])

        republish = self.reg.publish(
            {"subject": "s", "pos": 2, "grant": "g", "body": {"1": "b"}}, at=4)
        self.assertEqual(republish.code, "grant_incomplete")

    def test_restart_reloads_pins_protection_and_events(self):
        self.reg.propose(
            {"subject": "s", "root": ["o", "T", 1], "grant": "g", "until": 50}, at=1)
        self.reg.protect({"subject": "s", "grant": "g"}, at=2)
        self.reg.publish(
            {"subject": "s", "pos": 1, "grant": "g", "body": {"1": "a"}}, at=3)

        reopened = Registry.open(self.store_dir)
        grant = reopened.inspect_grant("g", at=4)
        self.assertTrue(grant.data["complete"])
        self.assertEqual(grant.data["pins"], {"o/T": 1})
        event = reopened.inspect_position("s", 1, at=4)
        self.assertTrue(event.data["verified"])
        self.assertIn("g", reopened.state["subjects"]["s"]["protected"])

        restarted = reopened.restart({}, at=5)
        self.assertEqual(restarted.code, "restarted")
        self.assertEqual(restarted.data["grants"], 1)


class CliTests(unittest.TestCase):
    def test_scenario_cli_and_direct_commands(self):
        with tempfile.TemporaryDirectory() as directory:
            buf = io.StringIO()
            with redirect_stdout(buf):
                code = cli_main([
                    "scenario",
                    str(EXAMPLES / "dependency-diamond-and-historical-pin.jsonl"),
                    "--store", directory,
                ])
                self.assertEqual(code, 0)
                self.assertIn("interval_intersection_empty", buf.getvalue())

                record = json.dumps(def_record("c", "X", 1, [f(1, "str")]))
                code = cli_main([
                    "definition", "--store", directory, "--at", "0",
                    "--record", record, "--json",
                ])
                self.assertEqual(code, 0)

                code = cli_main([
                    "propose", "--store", directory, "--at", "1", "--json",
                    "--record", json.dumps({
                        "subject": "c", "root": ["c", "X", 1],
                        "grant": "cx", "until": 9,
                    }),
                ])
                self.assertEqual(code, 0)

                code = cli_main(["grant", "cx", "--store", directory])
            self.assertEqual(code, 0)
            self.assertIn("grant_complete", buf.getvalue())

    def test_rejected_command_returns_nonzero(self):
        with tempfile.TemporaryDirectory() as directory:
            record = json.dumps({
                "subject": "x", "root": ["nope", "Missing", 9],
                "grant": "g", "until": 1,
            })
            with redirect_stdout(io.StringIO()):
                code = cli_main([
                    "propose", "--store", directory, "--record", record,
                ])
            self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
