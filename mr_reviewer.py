#!/usr/bin/env python3
"""
GitLab MR review agent — fully local, zero-dependency (Python stdlib only).

One pass: poll your pending GitLab Todos, find MRs where you were assigned or
@-mentioned in selected repos, run Claude Code (headless) to review the diff,
post the review as an MR comment, and mark the todo done so it never re-fires.

Designed to be run once per invocation by launchd/cron (see the .plist template).

Usage:
    GITLAB_TOKEN=glpat-xxxx python3 mr_reviewer.py [--dry-run] [--once]

Config:
    config.json   (copy from config.example.json) — repos allowlist + behaviour
    .env          (optional) — GITLAB_TOKEN=... ; auto-loaded if present
    review_prompt.md — the review rubric ("review as I like"); edit freely
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CONFIG_PATH = SCRIPT_DIR / "config.json"
CONFIG_EXAMPLE_PATH = SCRIPT_DIR / "config.example.json"
PROMPT_PATH = SCRIPT_DIR / "review_prompt.md"
PROMPT_EXAMPLE_PATH = SCRIPT_DIR / "review_prompt.example.md"
REVIEW_PROMPTS_DIR = SCRIPT_DIR / "review_prompts"
STATE_PATH = SCRIPT_DIR / "state" / "reviewed.json"
CLONES_DIR = SCRIPT_DIR / "clones"


def log(msg: str) -> None:
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{ts}] {msg}", flush=True)


# --------------------------------------------------------------------------- #
# Config / secrets
# --------------------------------------------------------------------------- #
def load_dotenv() -> None:
    """Load KEY=VALUE pairs from a local .env into os.environ (no overwrite)."""
    env_path = SCRIPT_DIR / ".env"
    if not env_path.exists():
        return
    for line in env_path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def load_config() -> dict:
    path = CONFIG_PATH if CONFIG_PATH.exists() else CONFIG_EXAMPLE_PATH
    if path == CONFIG_EXAMPLE_PATH:
        log("WARNING: config.json not found, falling back to config.example.json")
    config = json.loads(path.read_text())
    return config


def load_rubric() -> str:
    """Use the local tailored rubric if present, else the shipped example."""
    path = PROMPT_PATH if PROMPT_PATH.exists() else PROMPT_EXAMPLE_PATH
    if path == PROMPT_EXAMPLE_PATH:
        log("WARNING: review_prompt.md not found, using review_prompt.example.md")
    return path.read_text()


def detect_repo_knowledge(repo_dir: Path) -> str:
    """Point Claude at the repo's own docs when they exist (else '')."""
    lines = []
    if (repo_dir / "CLAUDE.md").exists():
        lines.append("- Read `./CLAUDE.md` for build, test, and architecture guidance.")
    if (repo_dir / ".agents" / "wiki" / "index.md").exists():
        lines.append(
            "- Open `.agents/wiki/index.md` and drill into pages relevant to the "
            "diff (deprecations, gotchas, domain rules). If the diff touches "
            "anything the wiki flags as deprecated or constrained, call it out."
        )
    if not lines:
        return ""
    return (
        "This repository documents its own conventions. BEFORE reviewing:\n"
        + "\n".join(lines)
        + "\nGround your findings in that knowledge.\n\n"
    )


def load_overlay(project: dict) -> str:
    """Optional per-repo guidance appended to the base rubric ('' if none)."""
    name = project.get("path_with_namespace", "").split("/")[-1]
    if not name:
        return ""
    path = REVIEW_PROMPTS_DIR / f"{name}.md"
    if path.exists():
        log(f"    repo overlay: review_prompts/{name}.md")
        return path.read_text()
    return ""


def require_token() -> str:
    token = os.environ.get("GITLAB_TOKEN", "").strip()
    if not token:
        log("ERROR: GITLAB_TOKEN is not set (env or .env). Aborting.")
        sys.exit(1)
    return token


# --------------------------------------------------------------------------- #
# GitLab API
# --------------------------------------------------------------------------- #
class GitLab:
    def __init__(self, base_url: str, token: str):
        self.api = base_url.rstrip("/") + "/api/v4"
        self.token = token

    def _request(self, method: str, path: str, body: dict | None = None) -> object:
        url = self.api + path
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("PRIVATE-TOKEN", self.token)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        with urllib.request.urlopen(req, timeout=30) as resp:
            payload = resp.read()
        return json.loads(payload) if payload else None

    def get(self, path: str) -> object:
        return self._request("GET", path)

    def post(self, path: str, body: dict | None = None) -> object:
        return self._request("POST", path, body or {})

    def current_user(self) -> dict:
        return self.get("/user")

    def pending_mr_todos(self) -> list[dict]:
        # type=MergeRequest filters server-side; action filtering is done locally
        return self.get("/todos?state=pending&type=MergeRequest&per_page=100") or []

    def merge_request(self, project_id: int, iid: int) -> dict:
        return self.get(f"/projects/{project_id}/merge_requests/{iid}")

    def post_note(self, project_id: int, iid: int, body: str) -> dict:
        return self.post(
            f"/projects/{project_id}/merge_requests/{iid}/notes", {"body": body}
        )

    def post_discussion(self, project_id: int, iid: int, body: str, position: dict) -> dict:
        return self.post(
            f"/projects/{project_id}/merge_requests/{iid}/discussions",
            {"body": body, "position": position},
        )

    def mark_todo_done(self, todo_id: int) -> None:
        self.post(f"/todos/{todo_id}/mark_as_done")


# --------------------------------------------------------------------------- #
# State (idempotency: review each MR once per head sha)
# --------------------------------------------------------------------------- #
def load_state() -> dict:
    if STATE_PATH.exists():
        return json.loads(STATE_PATH.read_text())
    return {}


def save_state(state: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(state, indent=2))


def mr_key(project_id: int, iid: int) -> str:
    return f"{project_id}:{iid}"


# --------------------------------------------------------------------------- #
# Git: clone / fetch the MR branch locally so Claude has full repo context
# --------------------------------------------------------------------------- #
def run_git(args: list[str], cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git"] + args, cwd=cwd, capture_output=True, text=True, timeout=300
    )


def ensure_repo(gitlab_url: str, token: str, project: dict) -> Path:
    """Clone the repo if missing (token-authenticated HTTPS), else reuse it."""
    project_id = project["id"]
    path_with_ns = project["path_with_namespace"]
    repo_dir = CLONES_DIR / str(project_id)
    host = urllib.parse.urlparse(gitlab_url).netloc
    clone_url = f"https://oauth2:{token}@{host}/{path_with_ns}.git"

    if not (repo_dir / ".git").exists():
        log(f"Cloning {path_with_ns} ...")
        CLONES_DIR.mkdir(parents=True, exist_ok=True)
        res = subprocess.run(
            ["git", "clone", "--filter=blob:none", clone_url, str(repo_dir)],
            capture_output=True, text=True, timeout=600,
        )
        if res.returncode != 0:
            raise RuntimeError(f"git clone failed: {res.stderr.strip()}")
    else:
        # Refresh the credentialed remote URL in case the token rotated.
        run_git(["remote", "set-url", "origin", clone_url], repo_dir)
    return repo_dir


def checkout_mr(repo_dir: Path, iid: int, target_branch: str) -> None:
    """Fetch the MR head ref and the target branch; checkout the MR head."""
    fetch = run_git(
        ["fetch", "--force", "origin",
         f"refs/merge-requests/{iid}/head:refs/remotes/origin/mr-{iid}",
         f"{target_branch}:refs/remotes/origin/{target_branch}"],
        repo_dir,
    )
    if fetch.returncode != 0:
        raise RuntimeError(f"git fetch failed: {fetch.stderr.strip()}")
    co = run_git(["checkout", "-B", f"mr-{iid}", f"refs/remotes/origin/mr-{iid}"], repo_dir)
    if co.returncode != 0:
        raise RuntimeError(f"git checkout failed: {co.stderr.strip()}")


# --------------------------------------------------------------------------- #
# Claude Code (headless review)
# --------------------------------------------------------------------------- #
JSON_CONTRACT = (
    "\n--- OUTPUT CONTRACT (overrides any format in the rubric) ---\n"
    "Output ONLY a single JSON object, no prose and no code fences, with exactly:\n"
    '{"verdict": "❌ blockers | ⚠️ changes needed | ✅ looks good",\n'
    ' "summary": "1-2 sentence overview",\n'
    ' "findings": [{"severity": "blocker|high|medium|minor|question",\n'
    '   "file": "path/from/repo/root or null if not tied to one line",\n'
    '   "line": <new-version line number> or null,\n'
    '   "body": "markdown: the problem, why it matters, and the fix"}]}\n'
    "Give file+line for blocker/high findings that point at a specific changed "
    "line (they become inline comments); use null for general findings. Keep the "
    "same severity rules and exhaustiveness from the rubric. Emit valid JSON.\n"
)


def build_prompt(mr: dict, rubric: str, knowledge: str = "", overlay: str = "") -> str:
    target = mr["target_branch"]
    parts = [
        f"You are reviewing GitLab merge request !{mr['iid']}: {mr['title']!r}.\n"
        f"The MR changes are on the current git branch versus the target branch "
        f"`origin/{target}`.\n\n"
        f"First run `git diff origin/{target}...HEAD` to see exactly what changed, "
        f"then explore the surrounding code as needed to understand impact.\n\n"
    ]
    if knowledge:
        parts.append(knowledge)
    parts.append(f"Produce a focused code review following the rubric below.\n\n"
                 f"--- REVIEW RUBRIC ---\n{rubric}\n")
    if overlay:
        parts.append(f"\n--- REPO-SPECIFIC GUIDANCE ---\n{overlay}\n")
    parts.append(JSON_CONTRACT)
    return "".join(parts)


def parse_review(raw: str) -> dict | None:
    """Parse claude's JSON review output; None if unparseable/invalid."""
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\n", "", text)
        text = re.sub(r"\n```$", "", text.strip())
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        obj = json.loads(text[start:end + 1])
    except (json.JSONDecodeError, ValueError):
        return None
    if not isinstance(obj, dict) or not isinstance(obj.get("findings"), list):
        return None
    return obj


SEVERITY_LABELS = {
    "blocker": "🔴 **Blocker**", "high": "🟠 **High**",
    "medium": "🟡 **Medium**", "minor": "🟡 **Minor**", "question": "❓ **Question**",
}


def _category(f: dict) -> str:
    """Normalize a finding's severity into exactly one of: blocker, high,
    suggestion, question. Mis-cased (e.g. "Blocker"), unknown, or empty
    severities fall back to 'suggestion' so a finding is never dropped or
    rendered as an invisible clean review."""
    s = (f.get("severity") or "").strip().lower()
    if s in ("blocker", "high", "question"):
        return s
    return "suggestion"   # medium, minor, unknown, or empty


def _category_group(findings: list, cat: str) -> list:
    return [f for f in findings if _category(f) == cat]


def partition_findings(findings: list) -> tuple[list, list]:
    """(inline, summary): inline = blocker/high with a concrete new-side line."""
    inline, summary = [], []
    for f in findings:
        if _category(f) in ("blocker", "high") and f.get("file") and f.get("line"):
            inline.append(f)
        else:
            summary.append(f)
    return inline, summary


def count_findings(findings: list) -> dict:
    c = {"blocker": 0, "high": 0, "suggestions": 0, "question": 0}
    for f in findings:
        cat = _category(f)
        c["suggestions" if cat == "suggestion" else cat] += 1
    return c


def counts_line(c: dict) -> str:
    return (f"{c['blocker']} blockers · {c['high']} high · "
            f"{c['suggestions']} suggestions · {c['question']} questions")


def build_position(diff_refs: dict, file: str, line: int) -> dict:
    return {"base_sha": diff_refs["base_sha"], "start_sha": diff_refs["start_sha"],
            "head_sha": diff_refs["head_sha"], "position_type": "text",
            "new_path": file, "new_line": line}


def inline_body(f: dict) -> str:
    label = SEVERITY_LABELS.get(_category(f), (f.get("severity") or "").title())
    return f"{label} — {(f.get('body') or '').strip()}"


def _finding_bullet(f: dict) -> str:
    loc = f"`{f['file']}:{f['line']}` — " if f.get("file") and f.get("line") else ""
    return f"- {loc}{(f.get('body') or '').strip()}"


def render_summary_note(parsed: dict, summary_findings: list, n_inline: int) -> str:
    out = ["## Summary",
           f"{parsed.get('verdict', '')} — {(parsed.get('summary') or '').strip()}",
           f"Counts: {counts_line(count_findings(parsed.get('findings', [])))}"]
    if n_inline:
        out.append(f"\n_{n_inline} blocker/high finding(s) posted inline on the diff._")
    unanchored = (_category_group(summary_findings, "blocker")
                  + _category_group(summary_findings, "high"))
    if unanchored:
        out.append("\n## 🔴 Blockers / 🟠 High — not anchored to a line")
        out += [_finding_bullet(f) for f in unanchored]
    sugg = _category_group(summary_findings, "suggestion")
    if sugg:
        out.append("\n## 🟡 Suggestions")
        out += [_finding_bullet(f) for f in sugg]
    ques = _category_group(summary_findings, "question")
    if ques:
        out.append("\n## ❓ Questions")
        out += [_finding_bullet(f) for f in ques]
    return "\n".join(out)


def render_single_note(parsed: dict) -> str:
    findings = parsed.get("findings", [])
    out = ["## Summary",
           f"{parsed.get('verdict', '')} — {(parsed.get('summary') or '').strip()}",
           f"Counts: {counts_line(count_findings(findings))}"]
    for cat, heading in (("blocker", "## 🔴 Blockers (must fix before merge)"),
                         ("high", "## 🟠 High (should fix)")):
        items = _category_group(findings, cat)
        if items:
            out.append("\n" + heading)
            out += [_finding_bullet(f) for f in items]
    sugg = _category_group(findings, "suggestion")
    if sugg:
        out.append("\n## 🟡 Suggestions")
        out += [_finding_bullet(f) for f in sugg]
    ques = _category_group(findings, "question")
    if ques:
        out.append("\n## ❓ Questions")
        out += [_finding_bullet(f) for f in ques]
    return "\n".join(out)


def post_review(gl, project_id: int, iid: int, mr: dict, review: str, config: dict) -> None:
    """Post the review: inline threads for blocker/high, a lean summary note for the rest."""
    parsed = parse_review(review)
    if parsed is None:
        log("    review not structured JSON — posting raw as a single note")
        gl.post_note(project_id, iid, review + FOOTER)
        return
    if not config.get("inline_comments", True):
        gl.post_note(project_id, iid, render_single_note(parsed) + FOOTER)
        return
    diff_refs = mr.get("diff_refs") or {}
    inline, summary_items = partition_findings(parsed["findings"])
    posted, failed = [], []
    for f in inline:
        try:
            gl.post_discussion(project_id, iid, inline_body(f),
                               build_position(diff_refs, f["file"], f["line"]))
            posted.append(f)
        except Exception as exc:  # noqa: BLE001 — un-anchorable finding falls back to summary
            log(f"    inline failed {f.get('file')}:{f.get('line')} ({exc}); moving to summary")
            failed.append(f)
    note = render_summary_note(parsed, summary_items + failed, len(posted))
    gl.post_note(project_id, iid, note + FOOTER)
    log(f"    posted {len(posted)} inline comment(s) + summary note")


def run_claude_review(repo_dir: Path, prompt: str, config: dict) -> str:
    cmd = [config.get("claude_cmd", "claude"), "-p", prompt]
    cmd += config.get("claude_args", [])
    timeout = config.get("claude_timeout_seconds", 600)
    res = subprocess.run(
        cmd, cwd=repo_dir, capture_output=True, text=True, timeout=timeout
    )
    if res.returncode != 0:
        raise RuntimeError(
            f"claude exited {res.returncode}: {res.stderr.strip() or res.stdout.strip()}"
        )
    review = res.stdout.strip()
    if not review:
        raise RuntimeError("claude returned an empty review")
    return review


# --------------------------------------------------------------------------- #
# Main loop (one pass)
# --------------------------------------------------------------------------- #
FOOTER = "\n\n---\n*🤖 Automated review by Claude Code. Reply to this comment with corrections.*"


def process_todo(todo: dict, gl: GitLab, config: dict, me: str, state: dict,
                 token: str, dry_run: bool) -> None:
    project = todo["project"]
    target = todo["target"]
    iid = target["iid"]
    project_id = project["id"]
    path_with_ns = project["path_with_namespace"]
    key = mr_key(project_id, iid)

    # Cheap open-MR filter: the todo's target already carries the MR state, so we
    # skip merged/closed MRs (and clear their todos) without spending a
    # merge_request() API call on each one.
    if target.get("state") != "opened":
        log(f"  {path_with_ns}!{iid}: not open ({target.get('state')}), marking todo done")
        if not dry_run:
            gl.mark_todo_done(todo["id"])
        return

    mr = gl.merge_request(project_id, iid)

    if config.get("skip_own_mrs", True) and mr.get("author", {}).get("username") == me:
        log(f"  {path_with_ns}!{iid}: authored by you, skipping (marking todo done)")
        if not dry_run:
            gl.mark_todo_done(todo["id"])
        return

    head_sha = (mr.get("diff_refs") or {}).get("head_sha") or mr.get("sha")
    if state.get(key) == head_sha:
        # Already reviewed at this head. Leave the todo PENDING so that when the
        # author pushes a fix (new head SHA), the next poll re-reviews. GitLab does
        # not create a fresh todo on a plain push, so this persistent todo is our
        # only signal — clearing it here would permanently stop re-review.
        log(f"  {path_with_ns}!{iid}: already reviewed at {head_sha[:8]}, up to date")
        return

    log(f"  {path_with_ns}!{iid}: reviewing ({todo['action_name']}) @ {head_sha[:8]}")
    if dry_run:
        log("    [dry-run] would clone, run claude, post comment, mark done")
        return

    repo_dir = ensure_repo(config["gitlab_url"], token, project)
    checkout_mr(repo_dir, iid, mr["target_branch"])

    rubric = load_rubric()
    knowledge = detect_repo_knowledge(repo_dir)
    overlay = load_overlay(project)
    if knowledge:
        log("    repo knowledge: consulting in-repo CLAUDE.md / .agents/wiki")
    prompt = build_prompt(mr, rubric, knowledge, overlay)
    log(f"    running claude review (timeout {config.get('claude_timeout_seconds', 600)}s)...")
    review = run_claude_review(repo_dir, prompt, config)

    post_review(gl, project_id, iid, mr, review, config)

    # Record the reviewed head but DO NOT mark the todo done: keep it pending so a
    # later push (new head SHA) re-triggers a review on the next poll. GitLab clears
    # the todo automatically when the MR is merged/closed (and the not-open branch
    # above is a fallback), so pending todos don't leak.
    state[key] = head_sha
    save_state(state)


def main() -> int:
    parser = argparse.ArgumentParser(description="Local GitLab MR review agent")
    parser.add_argument("--dry-run", action="store_true",
                        help="show what would happen, make no changes")
    parser.add_argument("--once", action="store_true",
                        help="(default) run a single pass; kept for clarity")
    args = parser.parse_args()

    load_dotenv()
    config = load_config()
    token = require_token()
    dry_run = args.dry_run or config.get("dry_run", False)

    gl = GitLab(config["gitlab_url"], token)
    me = gl.current_user()["username"]
    allow = set(config.get("repos", []))
    actions = set(config.get("review_actions",
                  ["assigned", "review_requested", "directly_addressed", "mentioned"]))

    log(f"Polling todos as @{me} | repos={len(allow)} | dry_run={dry_run}")
    todos = gl.pending_mr_todos()

    relevant = [
        t for t in todos
        if t.get("target_type") == "MergeRequest"
        and t.get("project", {}).get("path_with_namespace") in allow
        and t.get("action_name") in actions
    ]
    open_count = sum(1 for t in relevant if (t.get("target") or {}).get("state") == "opened")
    log(f"{len(todos)} pending MR todos, {len(relevant)} match repos+actions, {open_count} open")

    state = load_state()
    for todo in relevant:
        try:
            process_todo(todo, gl, config, me, state, token, dry_run)
        except Exception as exc:  # noqa: BLE001 — one bad MR must not kill the pass
            pwns = todo.get("project", {}).get("path_with_namespace", "?")
            iid = todo.get("target", {}).get("iid", "?")
            log(f"  ERROR on {pwns}!{iid}: {exc}")

    log("Pass complete.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
