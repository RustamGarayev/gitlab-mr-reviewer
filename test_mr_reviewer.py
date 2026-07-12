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


if __name__ == "__main__":
    unittest.main()
