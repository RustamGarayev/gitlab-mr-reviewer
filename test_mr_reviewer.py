"""Unit tests for the pure prompt-assembly helpers (stdlib unittest, no deps)."""
import tempfile
import unittest
from pathlib import Path

import mr_reviewer


class TestDetectRepoKnowledge(unittest.TestCase):
    def _mk(self, files: dict) -> Path:
        d = Path(tempfile.mkdtemp())
        for rel, content in files.items():
            p = d / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content)
        return d

    def test_neither_returns_empty(self):
        self.assertEqual(mr_reviewer.detect_repo_knowledge(self._mk({})), "")

    def test_claude_md_only(self):
        out = mr_reviewer.detect_repo_knowledge(self._mk({"CLAUDE.md": "x"}))
        self.assertIn("./CLAUDE.md", out)
        self.assertNotIn(".agents/wiki", out)

    def test_wiki_only(self):
        out = mr_reviewer.detect_repo_knowledge(
            self._mk({".agents/wiki/index.md": "x"})
        )
        self.assertIn(".agents/wiki/index.md", out)
        self.assertNotIn("./CLAUDE.md", out)

    def test_both_present(self):
        out = mr_reviewer.detect_repo_knowledge(
            self._mk({"CLAUDE.md": "x", ".agents/wiki/index.md": "x"})
        )
        self.assertIn("./CLAUDE.md", out)
        self.assertIn(".agents/wiki/index.md", out)


class TestLoadOverlay(unittest.TestCase):
    def setUp(self):
        self._orig = mr_reviewer.REVIEW_PROMPTS_DIR
        self.tmp = Path(tempfile.mkdtemp())
        mr_reviewer.REVIEW_PROMPTS_DIR = self.tmp

    def tearDown(self):
        mr_reviewer.REVIEW_PROMPTS_DIR = self._orig

    def test_missing_returns_empty(self):
        proj = {"path_with_namespace": "grp/sub/repo-a"}
        self.assertEqual(mr_reviewer.load_overlay(proj), "")

    def test_present_returns_content(self):
        (self.tmp / "repo-a.md").write_text("focus on X")
        proj = {"path_with_namespace": "grp/sub/repo-a"}
        self.assertEqual(mr_reviewer.load_overlay(proj), "focus on X")

    def test_keys_on_last_path_segment(self):
        (self.tmp / "repo-a.md").write_text("hit")
        proj = {"path_with_namespace": "other-group/repo-a"}
        self.assertEqual(mr_reviewer.load_overlay(proj), "hit")

    def test_missing_path_returns_empty(self):
        self.assertEqual(mr_reviewer.load_overlay({}), "")


if __name__ == "__main__":
    unittest.main()
