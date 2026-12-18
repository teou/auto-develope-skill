import json
import os
from pathlib import Path
import subprocess as sp
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "skills/dev-triad/scripts/gate.py"


def finding(kind="implementation"):
    return dict(kind=kind, rule="AC-1", trigger="retry", impact="duplicate",
                cause="lost key", evidence="two rows", retest="one row after retry")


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
        (self.r / "design.md").write_text(f"ARCH {decisions}\nspec")
        (self.r / "design-review.md").write_text(
            f"DESIGN_OK\nARCH {reviewed or decisions}\nchecked both paths")
        (self.r / "build.md").write_text("tests")

    def gate(self, rc, verb="check"):
        p = sp.run(
            [sys.executable, "-B", str(SCRIPT), verb, str(self.p), str(self.r)],
            capture_output=True, encoding="utf-8", env=self.env,
        )
        self.assertEqual(p.returncode, rc, (p.stdout, p.stderr))
        return (p.stderr if rc == 3 else p.stdout).strip()

    def seal(self):
        self.gate(0, "freeze")
        self.candidate_id = self.gate(0, "seal")
        self.assertEqual(len(self.candidate_id), 64)

    def verdict(self, report="independent check", final=False, **kw):
        d = dict(
            candidate=self.candidate_id,
            decision="PASS" if final else "READY",
            verified={"AC-1": "test1", "AC-2": "test2", "P-1": "one owner"},
            independent="scenario", open={}, closed={}, gaps=[], complete=True,
        )
        d.update(kw)
        md, js = ("final.md", "final.json") if final else ("review.md", "verdict.json")
        (self.r / md).write_text(report, encoding="utf-8")
        (self.r / js).write_text(json.dumps(d))

    def ready(self, **kw):
        self.verdict(**kw)
        self.assertEqual(self.gate(4), "READY")

    def accept(self, **kw):
        self.ready(**kw)
        self.verdict(final=True, **kw)
        self.assertEqual(self.gate(0), "PASS")

    def test_design_before_build(self):
        self.gate(3, "seal")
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
        self.verdict("F-2 design", decision="CHANGES_REQUIRED", open={"F-2": finding("design")},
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
        self.verdict(decision="BLOCKED", gaps=["no environment"])
        self.gate(2)
        self.new(2)
        self.declare("A-1")
        self.decision(self.APPROVED)
        self.seal()
        self.ready()
        (self.root / "r01/architecture_decisions.md").write_text(
            self.APPROVED.replace("单机", "全公司"), encoding="utf-8")
        self.verdict(final=True)
        self.gate(3)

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

    def test_three_rounds_and_final_discovery(self):
        self.seal()
        self.verdict("F-1 bug", decision="CHANGES_REQUIRED", open={"F-1": finding()})
        self.gate(1)
        self.new(2)
        self.seal()
        self.ready(closed={"F-1": "retry"})
        self.verdict("F-2 bad spec", final=True, decision="CHANGES_REQUIRED",
                     open={"F-2": finding("design")}, closed={"F-1": "retry"})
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
        self.verdict(decision="BLOCKED", verified={"AC-1": "ok"},
                     complete=False, gaps=["no environment"])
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
        self.accept()

    def test_recurring_problem_requires_new_evidence(self):
        for n in (1, 2):
            self.seal()
            self.verdict("F-1 retry failed", decision="CHANGES_REQUIRED", open={"F-1": finding()})
            self.gate(1)
            self.new(n + 1)
        self.assertIn("reassessment.md", self.gate(3, "freeze"))
        note = self.r / "reassessment.md"
        note.write_text("Compare retry before and after restart")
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
                         open={key: finding()}, closed=closed)
            self.gate(1)
            closed[key] = "retested"
            self.new(n + 1)
        self.assertIn("reassessment.md", self.gate(3, "freeze"))
        (self.r / "reassessment.md").write_text("Compare each entry with the same source")
        self.seal()
        self.gate(3)
        self.accept(closed=closed)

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
