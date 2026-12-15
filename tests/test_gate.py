import subprocess as sp
import json
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "skills/dev-triad/scripts/gate.py"


class Gate(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.p = self.root / "project"
        self.p.mkdir()
        (self.p / "app").write_text("a")
        (self.root / "request.md").write_text("feature")
        (self.root / "charter.md").write_text("AC-1 alpha\nAC-2 beta")
        self.new(1)

    def new(self, n):
        self.r = self.root / f"r{n:02d}"
        self.r.mkdir()
        (self.r / "design.md").write_text("spec")
        (self.r / "build.md").write_text("tests")

    def gate(self, rc, verb="check"):
        p = sp.run(
            [sys.executable, str(SCRIPT), verb, str(self.p), str(self.r)],
            capture_output=True,
            text=True,
        )
        self.assertEqual(p.returncode, rc, (p.stdout, p.stderr))
        return p.stdout.strip()

    def seal(self):
        self.candidate_id = self.gate(0, "seal")
        self.assertEqual(len(self.candidate_id), 64)

    def verdict(self, report="independent check", **kw):
        d = dict(
            candidate=self.candidate_id,
            decision="PASS",
            verified={"AC-1": "test1", "AC-2": "test2"},
            independent="scenario",
            open=[],
            closed={},
            gaps=[],
            complete=True,
        )
        d.update(kw)
        (self.r / "review.md").write_text(report)
        (self.r / "verdict.json").write_text(json.dumps(d))

    def test_pass(self):
        self.seal()
        self.verdict()
        self.assertEqual(self.gate(0), "PASS")

    def test_unreviewed(self):
        self.seal()
        self.gate(3)
        self.gate(3, "seal")

    def test_false_pass(self):
        self.seal()
        for param in [
            dict(complete=False),
            dict(open=["F-1"]),
            dict(gaps=["not run"]),
            dict(independent=" "),
            dict(verified={"AC-2": "test"}),
            dict(report="F-1 problem"),
            dict(candidate="wrong"),
        ]:
            self.verdict(**param)
            self.gate(3)

    def test_roundtrip(self):
        self.seal()
        self.verdict(
            "F-1 bug\nF-2 also", decision="CHANGES_REQUIRED", open=["F-1", "F-2"]
        )
        self.assertEqual(self.gate(1), "CHANGES_REQUIRED")
        self.new(2)
        self.seal()
        self.verdict(closed={"F-1": "ok"})
        self.gate(3)
        self.verdict(closed={"F-1": "ok", "F-2": "ok"})
        self.gate(0)
        (self.root / "r01/review.md").write_text("F-1 bad\nF-2 also")
        self.gate(3)

    def test_block(self):
        self.seal()
        self.verdict(decision="BLOCKED", complete=False, gaps=["no environment"])
        self.assertEqual(self.gate(2), "BLOCKED")

    def test_no_review_cycle(self):
        (self.r / "block.md").write_text("needs redesign")
        self.new(2)
        self.seal()
        self.verdict()
        self.gate(0)

    def test_change(self):
        self.seal()
        self.verdict()
        for file in [
            self.p / "app",
            self.r / "design.md",
            self.r / "build.md",
            self.root / "charter.md",
            self.root / "request.md",
        ]:
            orig = file.read_bytes()
            file.write_bytes(orig + b" drift")
            self.gate(3)
            file.write_bytes(orig)
        self.gate(0)

    def test_git(self):
        def git(*args):
            sp.run(["git", "-C", str(self.p), *args], check=True, capture_output=True)

        git("init", "-q")
        git("add", "app")
        (self.p / ".gitignore").write_text("cache/\n")
        self.seal()
        self.verdict()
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
