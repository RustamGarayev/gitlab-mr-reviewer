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


class TestBuildPrompt(unittest.TestCase):
    MR = {"iid": 7, "title": "Add thing", "target_branch": "develop"}

    def test_core_sections_present(self):
        p = mr_reviewer.build_prompt(self.MR, "RUBRIC_BODY")
        self.assertIn("merge request !7", p)
        self.assertIn("git diff origin/develop...HEAD", p)
        self.assertIn("--- REVIEW RUBRIC ---", p)
        self.assertIn("RUBRIC_BODY", p)

    def test_empty_knowledge_and_overlay_omit_sections(self):
        p = mr_reviewer.build_prompt(self.MR, "RUBRIC_BODY")
        self.assertNotIn("REPO-SPECIFIC GUIDANCE", p)
        self.assertNotIn("BEFORE reviewing", p)

    def test_knowledge_precedes_rubric(self):
        p = mr_reviewer.build_prompt(self.MR, "RUBRIC_BODY", knowledge="KNOW_BLOCK\n")
        self.assertIn("KNOW_BLOCK", p)
        self.assertLess(p.index("KNOW_BLOCK"), p.index("--- REVIEW RUBRIC ---"))

    def test_overlay_follows_rubric(self):
        p = mr_reviewer.build_prompt(self.MR, "RUBRIC_BODY", overlay="OVER_BLOCK")
        self.assertIn("--- REPO-SPECIFIC GUIDANCE ---", p)
        self.assertGreater(p.index("OVER_BLOCK"), p.index("--- REVIEW RUBRIC ---"))

    def test_emits_json_contract_after_rubric(self):
        p = mr_reviewer.build_prompt(self.MR, "RUBRIC_BODY", overlay="OVER")
        self.assertIn('"findings"', p)
        self.assertIn('"severity"', p)
        self.assertIn('"verdict"', p)
        # contract is the FINAL instruction (after rubric and overlay)
        self.assertGreater(p.index('"findings"'), p.index("RUBRIC_BODY"))
        self.assertGreater(p.index('"findings"'), p.index("OVER"))
        self.assertNotIn("GitLab-flavored markdown", p)   # old instruction gone


class _FakeGL:
    """Records post_note / mark_todo_done so we can assert todo lifecycle."""
    def __init__(self, head_sha, author="someone"):
        self.head_sha = head_sha
        self.author = author
        self.posted = []
        self.marked_done = []

    def merge_request(self, project_id, iid):
        return {"iid": iid,
                "title": "Fix a bug",
                "target_branch": "develop",
                "author": {"username": self.author},
                "diff_refs": {"head_sha": self.head_sha},
                "sha": self.head_sha}

    def post_note(self, project_id, iid, body):
        self.posted.append(body)

    def mark_todo_done(self, todo_id):
        self.marked_done.append(todo_id)


class TestReReviewOnNewCommits(unittest.TestCase):
    """Re-review must fire when the author pushes a new head. That requires the
    pending todo to SURVIVE a review of an open MR — clearing it removes the only
    signal the poll loop has, and GitLab does not re-create it on a plain push.
    Regression guard for that exact bug."""

    CONFIG = {"gitlab_url": "https://gitlab.example", "skip_own_mrs": False}

    def setUp(self):
        # Stub the heavy I/O so process_todo's review path runs without git/claude/disk.
        self._orig = {n: getattr(mr_reviewer, n) for n in
                      ("ensure_repo", "checkout_mr", "run_claude_review", "save_state")}
        mr_reviewer.ensure_repo = lambda *a, **k: Path("/nonexistent-repo")
        mr_reviewer.checkout_mr = lambda *a, **k: None
        mr_reviewer.run_claude_review = lambda *a, **k: "REVIEW BODY"
        mr_reviewer.save_state = lambda state: None

    def tearDown(self):
        for name, fn in self._orig.items():
            setattr(mr_reviewer, name, fn)

    def _todo(self, state="opened"):
        return {"id": 42,
                "project": {"id": 55, "path_with_namespace": "grp/sub/repo"},
                "target": {"iid": 9, "state": state},
                "action_name": "review_requested"}

    def _run(self, gl, state, todo_state="opened"):
        mr_reviewer.process_todo(self._todo(todo_state), gl, self.CONFIG,
                                 "me", state, "tok", False)

    def test_first_review_keeps_todo_pending(self):
        gl, state = _FakeGL("sha1"), {}
        self._run(gl, state)
        self.assertEqual(len(gl.posted), 1)      # reviewed once
        self.assertEqual(gl.marked_done, [])     # todo NOT cleared -> can re-fire
        self.assertEqual(state["55:9"], "sha1")  # head recorded

    def test_same_head_skips_without_clearing_todo(self):
        gl, state = _FakeGL("sha1"), {"55:9": "sha1"}
        self._run(gl, state)
        self.assertEqual(gl.posted, [])          # no duplicate review
        self.assertEqual(gl.marked_done, [])     # still pending -> keeps watching

    def test_new_head_triggers_re_review(self):
        gl, state = _FakeGL("sha2"), {"55:9": "sha1"}   # author pushed a fix
        self._run(gl, state)
        self.assertEqual(len(gl.posted), 1)      # re-reviewed at the new head
        self.assertEqual(state["55:9"], "sha2")  # head advanced
        self.assertEqual(gl.marked_done, [])

    def test_merged_mr_clears_todo(self):
        gl, state = _FakeGL("sha1"), {}
        self._run(gl, state, todo_state="merged")
        self.assertEqual(gl.posted, [])          # not reviewed
        self.assertEqual(gl.marked_done, [42])   # terminal -> todo cleaned up


class TestParseReview(unittest.TestCase):
    def test_clean_json(self):
        raw = '{"verdict": "✅", "summary": "s", "findings": []}'
        self.assertEqual(mr_reviewer.parse_review(raw)["verdict"], "✅")

    def test_fenced_json(self):
        raw = '```json\n{"summary": "s", "findings": [{"severity": "high"}]}\n```'
        self.assertEqual(len(mr_reviewer.parse_review(raw)["findings"]), 1)

    def test_prose_around_json(self):
        raw = 'Here is the review:\n{"summary": "s", "findings": []}\nThanks!'
        self.assertIsNotNone(mr_reviewer.parse_review(raw))

    def test_malformed_returns_none(self):
        self.assertIsNone(mr_reviewer.parse_review("not json at all"))

    def test_missing_findings_returns_none(self):
        self.assertIsNone(mr_reviewer.parse_review('{"summary": "s"}'))


class TestFindingsLogic(unittest.TestCase):
    FINDINGS = [
        {"severity": "blocker", "file": "a.py", "line": 1, "body": "boom"},
        {"severity": "high", "file": "b.py", "line": 2, "body": "risk"},
        {"severity": "high", "file": None, "line": None, "body": "general risk"},
        {"severity": "medium", "file": "c.py", "line": 3, "body": "nit"},
        {"severity": "minor", "file": None, "line": None, "body": "tiny"},
        {"severity": "question", "file": None, "line": None, "body": "why?"},
    ]

    def test_partition(self):
        inline, summary = mr_reviewer.partition_findings(self.FINDINGS)
        self.assertEqual([f["file"] for f in inline], ["a.py", "b.py"])   # blk/high w/ line
        self.assertEqual(len(summary), 4)                                 # the rest

    def test_counts(self):
        c = mr_reviewer.count_findings(self.FINDINGS)
        self.assertEqual((c["blocker"], c["high"], c["suggestions"], c["question"]), (1, 2, 2, 1))

    def test_counts_line(self):
        line = mr_reviewer.counts_line(mr_reviewer.count_findings(self.FINDINGS))
        self.assertEqual(line, "1 blockers · 2 high · 2 suggestions · 1 questions")

    def test_build_position(self):
        dr = {"base_sha": "b", "start_sha": "s", "head_sha": "h"}
        p = mr_reviewer.build_position(dr, "a.py", 42)
        self.assertEqual(p, {"base_sha": "b", "start_sha": "s", "head_sha": "h",
                             "position_type": "text", "new_path": "a.py", "new_line": 42})

    def test_inline_body_has_severity_prefix(self):
        b = mr_reviewer.inline_body({"severity": "high", "body": "risk"})
        self.assertTrue(b.startswith("🟠 **High**"))
        self.assertIn("risk", b)

    def test_summary_note_has_counts_and_sections(self):
        _, summary = mr_reviewer.partition_findings(self.FINDINGS)
        note = mr_reviewer.render_summary_note(
            {"verdict": "⚠️ changes needed", "summary": "ov", "findings": self.FINDINGS}, summary, 2)
        self.assertIn("2 suggestions", note)
        self.assertIn("posted inline", note)
        self.assertIn("## 🟡 Suggestions", note)
        self.assertIn("## ❓ Questions", note)
        self.assertIn("not anchored", note.lower())      # the null-line high
        self.assertNotIn("boom", note)                   # inline blocker not in summary

    def test_single_note_lists_all(self):
        note = mr_reviewer.render_single_note(
            {"verdict": "❌", "summary": "ov", "findings": self.FINDINGS})
        self.assertIn("## 🔴 Blockers", note)
        self.assertIn("boom", note)                      # everything present in one note
        self.assertIn("why?", note)

    def test_miscased_severity_is_categorized(self):
        # Model may emit "Blocker" (the rubric capitalizes names) — must not vanish.
        f = {"severity": "Blocker", "file": "x.py", "line": 5, "body": "b"}
        inline, _ = mr_reviewer.partition_findings([f])
        self.assertEqual(len(inline), 1)                 # "Blocker" -> blocker -> inline
        self.assertEqual(mr_reviewer.count_findings([f])["blocker"], 1)

    def test_unknown_severity_not_dropped(self):
        f = {"severity": "critical", "file": None, "line": None, "body": "novel"}
        c = mr_reviewer.count_findings([f])
        self.assertEqual(sum(c.values()), 1)             # counted, never lost
        note = mr_reviewer.render_single_note(
            {"verdict": "x", "summary": "s", "findings": [f]})
        self.assertIn("novel", note)                     # and visible in the note


class _FakeGL2:
    def __init__(self, fail_lines=()):
        self.notes, self.discussions = [], []
        self.fail_lines = set(fail_lines)   # new_line values that should raise

    def post_note(self, pid, iid, body):
        self.notes.append(body)

    def post_discussion(self, pid, iid, body, position):
        if position["new_line"] in self.fail_lines:
            raise RuntimeError("400 line not in diff")
        self.discussions.append((body, position))


class TestPostReview(unittest.TestCase):
    MR = {"diff_refs": {"base_sha": "b", "start_sha": "s", "head_sha": "h"}}
    REVIEW = ('{"verdict": "⚠️", "summary": "ov", "findings": ['
              '{"severity": "blocker", "file": "a.py", "line": 1, "body": "boom"},'
              '{"severity": "high", "file": "b.py", "line": 2, "body": "risk"},'
              '{"severity": "medium", "file": "c.py", "line": 3, "body": "nit"},'
              '{"severity": "question", "file": null, "line": null, "body": "why?"}]}')

    def test_inline_for_blocker_high_summary_for_rest(self):
        gl = _FakeGL2()
        mr_reviewer.post_review(gl, 1, 9, self.MR, self.REVIEW, {"inline_comments": True})
        self.assertEqual(len(gl.discussions), 2)                 # blocker + high inline
        self.assertEqual(len(gl.notes), 1)                       # one summary note
        note = gl.notes[0]
        self.assertIn("nit", note); self.assertIn("why?", note)  # suggestion + question in summary
        self.assertNotIn("boom", note)                           # inline finding not in summary

    def test_failed_inline_falls_back_to_summary(self):
        gl = _FakeGL2(fail_lines=(2,))                           # the "high" line is rejected
        mr_reviewer.post_review(gl, 1, 9, self.MR, self.REVIEW, {"inline_comments": True})
        self.assertEqual(len(gl.discussions), 1)                 # only the blocker anchored
        self.assertIn("risk", gl.notes[0])                       # the high folded into summary

    def test_inline_disabled_posts_single_note(self):
        gl = _FakeGL2()
        mr_reviewer.post_review(gl, 1, 9, self.MR, self.REVIEW, {"inline_comments": False})
        self.assertEqual(gl.discussions, [])
        self.assertEqual(len(gl.notes), 1)
        self.assertIn("boom", gl.notes[0])                       # everything in one note

    def test_unparseable_posts_raw_single_note(self):
        gl = _FakeGL2()
        mr_reviewer.post_review(gl, 1, 9, self.MR, "not json", {"inline_comments": True})
        self.assertEqual(gl.discussions, [])
        self.assertEqual(gl.notes, ["not json" + mr_reviewer.FOOTER])


if __name__ == "__main__":
    unittest.main()
