from contextlib import redirect_stderr, redirect_stdout
import importlib.util
from io import StringIO
import json
import os
from pathlib import Path
import subprocess as sp
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "skills/dev-triad/scripts/gate.py"
SPEC = importlib.util.spec_from_file_location("gate", SCRIPT)
gate = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(gate)


def finding(kind="implementation", cause="lost key"):
    return dict(kind=kind, rule="AC-1", trigger="retry", impact="duplicate",
                cause=cause, evidence="two rows", retest="one row after retry")


class Gate(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.p = self.root / "project"
        self.p.mkdir()
        (self.p / "app").write_text("a")
        (self.root / "request.md").write_text("feature")
        self.charter = self.root / "charter.md"
        self.charter.write_text("AC-1 alpha\nAC-2 beta\nP-1 one rule")
        self.new(1)
        self.env = dict(os.environ, PYTHONUTF8="1")

    def new(self, n):
        self.r = self.root / f"r{n:02d}"
        self.r.mkdir()
        self.declare("NONE")

    def declare(self, decisions, reviewed=None):
        (self.r / "design.md").write_text(f"ARCH {decisions}\nspec\nC-1 retry leaves one row")
        (self.r / "design-review.md").write_text(
            f"DESIGN_OK\nARCH {reviewed or decisions}\nchecked both paths")
        structure = "" if decisions == "NONE" else "\n结构复核 已核对"
        (self.r / "build.md").write_text(
            "C-1 PASS retry left one row\nCHECKS PASS tests.log" + structure, encoding="utf8")

    def gate(self, rc, verb="check"):
        args = [str(SCRIPT), verb, str(self.p), str(self.r)]
        if (self.p / ".git").exists():
            # Exercise the real CLI and Windows paths with a Git working tree.
            p = sp.run([sys.executable, "-B", *args], capture_output=True,
                       encoding="utf-8", env=self.env)
            code, out, err = p.returncode, p.stdout, p.stderr
        else:
            stdout, stderr = StringIO(), StringIO()
            with patch.object(sys, "argv", args), redirect_stdout(stdout), redirect_stderr(stderr):
                code = gate.cli()
            out, err = stdout.getvalue(), stderr.getvalue()
        self.assertEqual(code, rc, (out, err))
        return (err if rc == 3 else out).strip()

    def seal(self):
        self.gate(0, "freeze")
        self.candidate_id = self.gate(0, "seal")
        self.assertEqual(len(self.candidate_id), 64)

    def verdict(self, report="independent check", final=False, **kw):
        d = dict(
            candidate=self.candidate_id,
            decision="PASS" if final else "READY",
            verified={"AC-1": "test1", "AC-2": "test2", "P-1": "one owner"},
            independent="scenario", open={}, pending={}, closed={}, gaps={}, complete=True,
        )
        d.update(kw)
        md, js = ("final.md", "final.json") if final else ("review.md", "verdict.json")
        if final:
            report += "\n核对 原始要求和旧问题均已逐项对照"
        (self.r / md).write_text(report, encoding="utf-8")
        (self.r / js).write_text(json.dumps(d))

    def ready(self, stages=True, **kw):
        self.verdict(**kw)
        self.assertEqual(self.gate(4), "READY")
        if stages:
            self.expect()
            self.observe()

    def expect(self):
        (self.r / "expect.md").write_text("预期 重启重发同一请求只完成一次", encoding="utf8")
        self.gate(0, "expect")

    def observe(self):
        (self.r / "observe.md").write_text("风险 重发两次只有一行\n结构 一个入口判重", encoding="utf8")
        self.gate(0, "observe")

    def accept(self, **kw):
        self.ready(**kw)
        self.verdict(final=True, **kw)
        self.assertEqual(self.gate(0), "PASS")

    def test_design_before_build(self):
        self.gate(3, "seal")

    def test_self_tests_need_all_combinations_and_complete_checks(self):
        plan = self.r / "design.md"
        plan.write_text("ARCH NONE\nspec")
        self.assertIn("C-", self.gate(3, "freeze"))
        plan.write_text("ARCH NONE\nC-1 retry\nC-2 0/900/1000 with a second order")
        self.gate(0, "freeze")
        self.gate(3, "snapshot")
        for line in ("C-2 FAIL wrong amount", "C-2 PASS", "C-2 SKIP no data"):
            (self.r / "build.md").write_text("C-1 PASS retry\n" + line + "\nCHECKS PASS suite")
            self.gate(3, "seal")
        body = "C-1 PASS retry\nC-2 PASS second order fee 7 in all cases"
        (self.r / "build.md").write_text(body)
        self.gate(0, "snapshot")
        self.gate(3, "seal")
        (self.r / "build.md").write_text(body + "\nCHECKS PASS suite")
        self.candidate_id = self.gate(0, "seal")
        self.accept()

    def test_parallel_checks_cannot_sign_a_changed_source(self):
        self.gate(0, "freeze")
        self.gate(0, "snapshot")
        (self.p / "app").write_text("different")
        self.gate(3, "snapshot")
        self.assertIn("变化", self.gate(3, "seal"))

    def test_parallel_observation_survives_rebuild(self):
        self.gate(0, "freeze")
        self.gate(0, "snapshot")
        (self.r / "early.md").write_text("F-1 second item missing")
        (self.r / "block.md").write_text("candidate changed before full suite completed")
        (self.p / "app").write_text("fixed")
        self.new(2)
        self.seal()
        self.verdict()
        self.assertIn("F-1", self.gate(3))
        self.accept(closed={"F-1": "checked both orders"})

    def test_no_premature_expectations_or_receipt(self):
        self.seal()
        self.verdict()
        path = self.r / "expect.md"
        path.write_text("premature")
        self.gate(3)
        path.unlink()
        self.ready()
        self.verdict(final=True)
        (self.r / "delivery.json").write_text("{}")
        self.assertIn("交付", self.gate(3))
        self.assertFalse((self.r / "final.sha256").exists())

    def test_technical_change_cannot_reuse_old_approval(self):
        self.gate(0, "freeze")
        (self.r / "block.md").write_text("NEEDS_DESIGN missing restore path")
        self.new(2)
        plan = self.r / "design.md"
        plan.write_text(plan.read_text() + "\nnew recovery")
        self.assertIn("原样", self.gate(3, "freeze"))
        plan.write_text(plan.read_text() + "\nT-1 reuse original receipt")
        self.assertIn("技术", self.gate(3, "freeze"))
        approval = self.r / "design-review.md"
        approval.write_text(approval.read_text() + "\nT-1 restore verified")
        self.gate(0, "freeze")
        self.assertIn("结构复核", self.gate(3, "seal"))
        build = self.r / "build.md"
        build.write_text(build.read_text() + "\n结构复核 复用同一份原件", encoding="utf8")
        self.candidate_id = self.gate(0, "seal")
        self.accept()

    def test_no_technical_credit_for_missing_final_or_delivery_evidence(self):
        self.charter.write_text(self.charter.read_text() + "\nFA-1 independent replay\nD-1 PR\nS-1 desktop")
        self.seal()
        product = {"AC-1": "ok", "AC-2": "ok", "P-1": "owner"}
        final = dict(product, **{"FA-1": "independent replay matched"})
        self.verdict(verified=final)
        self.gate(3)
        self.ready(verified=product)
        self.gate(3, "delivery")
        self.verdict(final=True, verified=product)
        self.gate(3)
        self.verdict(final=True, verified=dict(final, **{"D-1": "later"}))
        self.gate(3)
        self.verdict(final=True, verified=final)
        self.gate(0)
        self.assertIn("D-1", self.gate(2, "delivery"))
        path = self.r / "delivery.json"
        def receipt(candidate, verified):
            path.write_text(json.dumps(dict(candidate=candidate, verified=verified)))
        receipt("old", {"D-1": "pushed"})
        self.gate(3, "delivery")
        receipt(self.candidate_id, {"D-1": "pushed"})
        self.assertIn("S-1", self.gate(2, "delivery"))
        receipt(self.candidate_id, {"D-1": "pushed", "S-1": "restored"})
        self.assertEqual(self.gate(0, "delivery"), "DELIVERED")
        (self.p / "app").write_text("changed")
        self.gate(3, "delivery")

    def test_staged_acceptance_does_not_allow_backfilling(self):
        self.seal()
        self.gate(3, "expect")
        self.ready(stages=False)
        self.gate(3, "observe")
        self.verdict(final=True)
        self.gate(3)
        self.gate(3, "expect")

    def test_independent_observations_locked_before_comparison(self):
        self.seal()
        self.ready(stages=False)
        self.expect()
        (self.r / "observe.md").write_text("风险 replayed", encoding="utf8")
        self.assertIn("结构", self.gate(3, "observe"))
        self.observe()
        self.verdict(final=True)
        (self.r / "final.md").write_text("pass")
        self.gate(3)
        self.verdict(final=True)
        self.gate(0)
        for name in ("expect.md", "observe.md", "expect.sha256", "observe.sha256"):
            path = self.r / name
            orig = path.read_bytes()
            path.write_bytes(orig + b"changed")
            self.gate(3)
            path.write_bytes(orig)
        self.assertEqual(self.gate(0, "delivery"), "DELIVERED")

    def test_design_rejection_blocks_freeze(self):
        for decision in ["BLOCKED\nno spec", "DESIGN_OK", "CHANGES_REQUIRED\nambiguous"]:
            (self.r / "design-review.md").write_text(decision)
            self.gate(3, "freeze")
        self.declare("NONE")
        self.gate(0, "freeze")
        self.gate(3, "freeze")
        (self.r / "build.md").unlink()
        self.gate(3, "seal")

    def test_independent_classification(self):
        self.declare("NONE", "A-1")
        self.gate(3, "freeze")
        self.declare("A-1", "NONE")
        self.gate(3, "freeze")
        self.declare("A-1")
        self.gate(3, "freeze")
        self.assertFalse((self.root / "scope.sha256").exists())
        self.assertFalse((self.r / "design.sha256").exists())

    def decision(self, text):
        (self.r / "architecture_decisions.md").write_text(text, encoding="utf-8")

    APPROVED = ("## A-1 已确认\n方案 本地导出\n适用范围 单机\n取舍 不支持多机\n"
                "用户依据 练习中的用户消息 2，选择本地导出\n重开条件 需要跨机\n")
    RETHINK = ("进展 同一请求重启后仍执行两次\n新依据 重启后内存记录丢失\n"
               "处理办法 删除入口缓存判断，复用持久记录\n验证办法 对比重启前后重复和新请求\n")

    def rethink(self, text=RETHINK):
        (self.r / "reassessment.md").write_text(text, encoding="utf-8")

    def test_material_choice_needs_confirmation_for_each_item(self):
        self.declare("A-1 A-2")
        second = self.APPROVED.replace("A-1", "A-2")
        for invalid in ["", self.APPROVED, second.replace("已确认", "已否决"),
                        second.replace("已确认", "待确认"), second.replace("已确认", "已替代"),
                        second.replace("用户依据", "评审建议")]:
            self.decision(self.APPROVED + invalid)
            self.gate(3, "freeze")
        self.decision(self.APPROVED + second)
        self.seal()
        self.accept()
        self.decision(self.APPROVED + second.replace("单机", "全公司"))
        self.gate(3)

    def test_decision_cannot_change_during_build(self):
        self.declare("A-1")
        self.decision(self.APPROVED)
        self.gate(0, "freeze")
        self.decision(self.APPROVED.replace("本地导出", "云端导出"))
        self.gate(3, "seal")
        self.decision(self.APPROVED)
        (self.r / "design.md").write_text("ARCH A-1\ndifferent spec")
        self.gate(3, "seal")

    def test_rework_carries_decisions_and_reopens_changed_choices(self):
        self.declare("A-1")
        self.decision(self.APPROVED)
        self.seal()
        self.verdict("F-1 bug", decision="CHANGES_REQUIRED", open={"F-1": finding()})
        self.gate(1)
        self.new(2)
        self.gate(3, "freeze")
        self.decision(self.APPROVED)
        self.gate(3, "freeze")
        self.declare("A-1")
        self.decision(self.APPROVED.replace("单机", "全公司"))
        self.assertIn("原编号", self.gate(3, "freeze"))
        self.decision(self.APPROVED)
        self.seal()
        self.verdict("F-2 design", decision="CHANGES_REQUIRED", open={"F-2": finding("design", "scope")},
                     closed={"F-1": "ok"})
        self.gate(1)
        self.new(3)
        self.declare("A-2")
        previous = self.APPROVED.replace("已确认", "已替代")
        revised = self.APPROVED.replace("A-1", "A-2").replace("本地导出", "云端导出")
        self.decision(revised)
        self.assertIn("遗漏历史", self.gate(3, "freeze"))
        self.decision(previous + revised)
        self.assertIn("变更依据", self.gate(3, "freeze"))
        previous += "变更依据 练习中的用户消息 4，决定改用 A-2\n"
        self.decision(previous + revised.replace("已确认", "待确认"))
        self.gate(3, "freeze")
        self.decision(previous + revised)
        self.seal()
        self.accept(closed={"F-1": "ok", "F-2": "ok"})

    def test_previous_choice_cannot_be_rewritten_after_review(self):
        self.declare("A-1")
        self.decision(self.APPROVED)
        self.seal()
        self.verdict("G-1 no environment", decision="BLOCKED", gaps={"G-1": "no environment"})
        self.gate(2)
        self.new(2)
        self.declare("A-1")
        self.decision(self.APPROVED)
        self.seal()
        self.ready(closed={"G-1": "replayed"})
        (self.root / "r01/architecture_decisions.md").write_text(
            self.APPROVED.replace("单机", "全公司"), encoding="utf-8")
        self.verdict(final=True, closed={"G-1": "replayed"})
        self.gate(3)

    def test_replacement_must_lead_to_a_confirmed_choice_and_keep_original(self):
        self.declare("A-1")
        self.decision(self.APPROVED)
        self.gate(0, "freeze")
        (self.r / "block.md").write_text("NEEDS_DESIGN new storage")
        self.new(2)
        old = self.APPROVED.replace("已确认", "已替代") + "变更依据 用户选择 A-2\n"
        new = self.APPROVED.replace("A-1", "A-2")
        for bad in (old, old.replace("A-2", "A-1"), old.replace("A-2", "其他"),
                    old + new.replace("已确认", "已否决"),
                    old + old.replace("A-1", "A-2").replace("选择 A-2", "选择 A-1")):
            self.decision(bad)
            self.gate(3, "freeze")
        self.declare("A-2")
        self.decision(old.replace("单机", "多机") + new)
        self.assertIn("原决定", self.gate(3, "freeze"))
        self.decision(old + new)
        self.gate(0, "freeze")
        (self.r / "block.md").write_text("NEEDS_DESIGN changed requirement")
        self.new(3)
        self.declare("A-3")
        self.decision(old + new.replace("已确认", "已替代") + "变更依据 用户改选 A-3\n"
                      + new.replace("A-2", "A-3"))
        self.seal()
        self.accept()

    def test_no_skipping_independent_acceptance(self):
        self.seal()
        self.gate(3)
        self.gate(3, "seal")
        self.verdict(decision="PASS")
        self.gate(3)
        self.verdict()
        self.verdict(final=True)
        self.gate(3)

    def test_false_ready(self):
        self.seal()
        for param in [
            dict(complete=False), dict(open={"F-1": finding()}),
            dict(gaps=["not run"]), dict(independent=" "),
            dict(verified={"AC-1": "ok", "AC-2": "ok"}),
            dict(verified={"P-1": "ok", "AC-2": "ok"}),
            dict(report="F-1 problem"), dict(candidate="wrong"),
            dict(report="- F-1 problem"), dict(report="  **F-1** bug"),
            dict(report="F-1: bug"), dict(report="1. F-1 bug"),
        ]:
            self.verdict(**param)
            self.gate(3)

    def test_evidence_before_rework(self):
        self.seal()
        for key in finding():
            defect = finding()
            del defect[key]
            self.verdict("F-1 bug", decision="CHANGES_REQUIRED", open={"F-1": defect})
            self.gate(3)
        self.verdict("F-1 bug", decision="CHANGES_REQUIRED", open={"F-1": finding()})
        self.assertEqual(self.gate(1), "CHANGES_REQUIRED")
        self.verdict(final=True, closed={"F-1": "unsupported"})
        self.gate(3)

    def test_pending_is_not_a_repeat_rejection_or_a_pass(self):
        self.seal()
        self.verdict("F-1 duplicate", decision="CHANGES_REQUIRED", open={"F-1": finding()})
        self.gate(1)
        self.new(2)
        (self.p / "app").write_text("fixed")
        self.seal()
        waiting = {"F-1": "need restart to verify fix"}
        for params in (dict(), dict(decision="BLOCKED", pending={"F-2": "unknown"}),
                       dict(decision="BLOCKED", closed={"F-1": "ok"}),
                       dict(report="F-1 still open", decision="CHANGES_REQUIRED", open={"F-1": finding()})):
            self.verdict(**dict({"pending": waiting}, **params))
            self.gate(3)
        self.verdict(decision="BLOCKED", pending=waiting, complete=False)
        self.assertEqual(self.gate(2), "BLOCKED")
        self.new(3)
        self.seal()
        self.verdict()
        self.gate(3)
        self.accept(closed={"F-1": "restart check passed"})

    def test_final_gap_cannot_disappear_or_become_pending_defect(self):
        self.seal()
        self.ready()
        self.verdict("G-1 replay", final=True, decision="BLOCKED",
                     complete=False, gaps={"G-1": "replay required"})
        self.gate(2)
        self.new(2)
        self.seal()
        self.verdict()
        self.gate(3)
        self.verdict(decision="BLOCKED", pending={"G-1": "not a fix"})
        self.gate(3)
        proof = {"G-1": "replay passed"}
        self.ready(closed=proof)
        self.verdict(final=True)
        self.gate(3)
        self.verdict(final=True, closed=proof)
        self.gate(0)

    def test_gaps_alongside_real_defects_and_interrupted_review(self):
        self.seal()
        self.archive("review.md", "G-1 missing input")
        self.verdict()
        self.gate(3)
        issue = dict(decision="CHANGES_REQUIRED", open={"F-1": finding()},
                     gaps={"G-1": "input unavailable"}, complete=False)
        self.verdict("F-1 bug", **issue)
        self.gate(3)
        self.verdict("F-1 bug\nG-1 input", **issue)
        self.gate(1)
        self.new(2)
        self.seal()
        self.verdict(closed={"F-1": "ok"})
        self.gate(3)
        self.accept(closed={"F-1": "ok", "G-1": "tested with real input"})

    def test_three_rounds_and_final_discovery(self):
        self.seal()
        self.verdict("F-1 bug", decision="CHANGES_REQUIRED", open={"F-1": finding()})
        self.gate(1)
        self.new(2)
        self.seal()
        self.ready(closed={"F-1": "retry"})
        self.verdict("F-2 bad spec", final=True, decision="CHANGES_REQUIRED",
                     open={"F-2": finding("design", "scope")}, closed={"F-1": "retry"})
        self.gate(1)
        self.new(3)
        self.seal()
        self.verdict(closed={"F-2": "new spec"})
        self.gate(3)
        self.accept(closed={"F-1": "retry", "F-2": "new spec"})
        (self.root / "r01/review.md").write_text("F-1 changed")
        self.gate(3)

    def test_frozen_scope_between_rounds(self):
        self.seal()
        self.verdict("G-1 no environment", decision="BLOCKED", verified={"AC-1": "ok"},
                     complete=False, gaps={"G-1": "no environment"})
        self.assertEqual(self.gate(2), "BLOCKED")
        self.new(2)
        for path, change in [(self.charter, "AC-1 alpha\nP-1 one rule"),
                             (self.charter, "AC-1 easier\nAC-2 beta\nP-1 one rule"),
                             (self.root / "request.md", "new goal")]:
            previous = path.read_bytes()
            path.write_text(change)
            self.gate(3, "seal")
            path.write_bytes(previous)
        self.seal()
        self.accept(closed={"G-1": "replayed"})

    def test_recurring_problem_requires_new_evidence(self):
        for n in (1, 2):
            self.seal()
            self.verdict("F-1 retry failed", decision="CHANGES_REQUIRED", open={"F-1": finding()})
            self.gate(1)
            self.new(n + 1)
        self.assertIn("reassessment.md", self.gate(3, "freeze"))
        note = self.r / "reassessment.md"
        note.write_text("Compare retry before and after restart")
        self.gate(3, "freeze")
        self.rethink()
        self.seal()
        self.accept(closed={"F-1": "only one completion in both cases"})
        note.write_text("replaced")
        self.gate(3)

    def test_three_different_rejections_do_not_automatically_pass(self):
        closed = {}
        for n in (1, 2, 3):
            self.seal()
            key = f"F-{n}"
            self.verdict(key + " defect", decision="CHANGES_REQUIRED",
                         open={key: finding(cause=key + " cause")}, closed=closed)
            self.gate(1)
            closed[key] = "retested"
            self.new(n + 1)
        self.assertIn("reassessment.md", self.gate(3, "freeze"))
        self.rethink()
        self.seal()
        self.gate(3)
        self.accept(closed=closed)

    def test_renumbering_final_findings_and_recycling_reassessment(self):
        closed = {}
        for n in (1, 2, 3):
            if n == 3:
                self.assertIn("reassessment", self.gate(3, "freeze"))
                self.rethink()
            self.seal()
            self.ready(closed=closed)
            key = f"F-{n}"
            self.verdict(key + " retry", final=True, decision="CHANGES_REQUIRED",
                         open={key: finding()}, closed=closed)
            self.gate(1)
            closed[key] = "replay"
            self.new(n + 1)
        self.rethink(self.RETHINK.replace("同一请求", "本轮请求").replace("内存", "内 存"))
        self.assertIn("重复", self.gate(3, "freeze"))
        self.rethink(self.RETHINK.replace("重启后内存记录丢失", "导入入口未写入持久记录"))
        self.seal()
        self.accept(closed=closed)

    def test_developer_design_returns_count_before_review(self):
        for n in (1, 2, 3):
            self.gate(0, "freeze")
            (self.r / "block.md").write_text(f"NEEDS_DESIGN: conflict {n}")
            self.new(n + 1)
        self.assertIn("reassessment", self.gate(3, "freeze"))
        self.rethink()
        self.seal()
        self.accept()

    def test_design_review_returns_before_first_freeze(self):
        for n in (1, 2):
            path = self.r / "retained" / str(n)
            path.mkdir(parents=True)
            (path / "design-review.md").write_text("CHANGES_REQUIRED\nsame reason")
        self.assertIn("reassessment", self.gate(3, "freeze"))
        self.assertFalse((self.root / "scope.sha256").exists())
        self.rethink()
        self.gate(0, "freeze")
        self.rethink(self.RETHINK.replace("入口", "外部"))
        self.gate(3, "seal")
        self.rethink()
        self.candidate_id = self.gate(0, "seal")
        self.accept()

    def test_pass_is_bound_to_rulings_and_cannot_be_reopened_by_default(self):
        path = self.root / "decisions.md"
        path.write_text("only X")
        self.seal()
        self.accept()
        path.write_text("allow Y")
        self.gate(3)
        self.new(2)
        self.assertIn("reassessment", self.gate(3, "freeze"))
        self.rethink()
        self.seal()
        self.accept()

    def archive(self, name, text):
        dest = self.r / "retained" / ("interrupted-" + Path(name).stem)
        dest.mkdir(parents=True)
        (dest / name).write_text(text, encoding="utf-8")

    def test_interrupted_same_candidate(self):
        self.seal()
        self.archive("review.md", "F-1 unfinished")
        self.verdict()
        self.gate(3)
        self.ready(closed={"F-1": "verified"})
        self.archive("final.md", "- F-2 overlooked")
        self.verdict(final=True, closed={"F-1": "verified"})
        self.gate(3)
        self.verdict(final=True, closed={"F-1": "verified", "F-2": "refuted"})
        self.gate(0)

    def test_empty_draft_does_not_count_as_review(self):
        self.seal()
        self.archive("review.md", "")
        self.gate(3)
        self.accept()

    def test_interrupted_new_candidate(self):
        self.seal()
        self.archive("review.md", "F-1 unfinished")
        (self.r / "block.md").write_text("version changed")
        (self.p / "app").write_text("b")
        self.new(2)
        self.seal()
        self.verdict()
        self.gate(3)
        self.accept(closed={"F-1": "verified"})

    def test_bom_and_lists(self):
        self.charter.write_text("\ufeffAC-1 alpha\n- AC-2 beta\n  P-1 policy", encoding="utf-8")
        self.seal()
        for missing in ("AC-1", "AC-2"):
            self.verdict(verified={missing: "ok", "P-1": "ok"})
            self.gate(3)
        self.accept()

    def test_invalid_id_line(self):
        self.charter.write_text("AC-1 example\nAC-2: missed\nP-1 principle")
        self.assertIn("charter.md:2", self.gate(3, "freeze"))

    def test_no_review_cycle(self):
        self.gate(0, "freeze")
        (self.r / "block.md").write_text("needs redesign")
        self.new(2)
        self.seal()
        self.accept()

    def test_change(self):
        self.seal()
        self.accept()
        for file in [
            self.p / "app", self.r / "design.md", self.r / "design-review.md",
            self.r / "build.md", self.charter, self.root / "request.md",
            self.r / "review.md", self.r / "verdict.json", self.r / "final.md",
            self.r / "final.json",
        ]:
            orig = file.read_bytes()
            file.write_bytes(orig + b" ")
            self.gate(3)
            file.write_bytes(orig)
        self.gate(0)

    def test_git(self):
        # Restrict Git's temporary ownership exception to this test repository.
        self.env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="safe.directory",
                        GIT_CONFIG_VALUE_0=self.p.resolve().as_posix())

        def git(*args):
            sp.run(["git", "-C", str(self.p), *args], env=self.env, check=True, capture_output=True)

        git("init", "-q")
        git("add", "app")
        (self.p / ".gitignore").write_text("cache/\n")
        self.seal()
        self.accept()
        (self.p / "cache").mkdir()
        (self.p / "cache/log").write_text("ignored")
        self.gate(0)
        new = self.p / "new doc 中文.txt"
        new.write_text("extra")
        self.gate(3)
        new.unlink()
        (self.p / "app").unlink()
        self.gate(3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
